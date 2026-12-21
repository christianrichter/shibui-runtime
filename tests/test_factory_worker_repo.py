"""Worker A8 (the ref, against real git), A9 (the clone and its `local_state/`, R9, D24), A12 (the diff of a
clone without its remote, R9), A14 (the context lists' loader, R33, D30), A15 (the MCP server lists, R34, D31), A16
(git's credential helpers, R4, D32), A19 (the clone without the repo's Claude Code configuration, R35, D37), A20
(every `.claude/` folder keeps only `rules/` and `CLAUDE.md`, R35, D37), A21 (a `.claude/` folder nested below a
`.claude/<folder>/` stays out, R35, D38), R10 (no workspace rules), D19 and R41 (the setup runner's process group),
A28 (the clone of a job whose spec has `workspace`, R43, R9)."""

from __future__ import annotations

import asyncio
import os
import subprocess
import sys
import time
from collections.abc import Sequence
from pathlib import Path

import pytest

from shibui_runtime.factory import proc as proc_module
from shibui_runtime.factory import repos
from shibui_runtime.factory.linear.main import REQUIRED
from shibui_runtime.factory.proc import CmdResult
from shibui_runtime.factory.proc import Runner
from shibui_runtime.factory.redact import Redactor
from shibui_runtime.factory.repos import REPO_CONTEXT
from shibui_runtime.factory.repos import REPO_MCP_SERVERS
from shibui_runtime.factory.repos import REPO_URLS
from shibui_runtime.factory.worker import repo as repo_module
from shibui_runtime.factory.worker.config import Config
from shibui_runtime.factory.worker.job import EXIT_FAILED
from shibui_runtime.factory.worker.job import EXIT_FINISHED
from shibui_runtime.factory.worker.repo import SetupError
from shibui_runtime.factory.worker.repo import check_no_workspace_rules
from shibui_runtime.factory.worker.repo import clone_repo
from shibui_runtime.factory.worker.repo import configure_git
from shibui_runtime.factory.worker.repo import describe_failure
from shibui_runtime.factory.worker.repo import resolve_ref
from tests.factory_fakes import COMMIT
from tests.factory_fakes import GIT_ENV
from tests.factory_fakes import LONG_TOKEN
from tests.factory_fakes import NO_SECRETS
from tests.factory_fakes import SPARSE_CHECKOUT
from tests.factory_fakes import TOKENS
from tests.factory_fakes import FakeRunner
from tests.factory_fakes import GlobalGit
from tests.factory_fakes import commit
from tests.factory_fakes import config
from tests.factory_fakes import ended
from tests.factory_fakes import git
from tests.factory_fakes import job_spec
from tests.factory_fakes import job_workspace
from tests.factory_fakes import kill_if_alive
from tests.factory_fakes import outcome_of
from tests.factory_fakes import repo_tables
from tests.factory_fakes import run
from tests.factory_fakes import success
from tests.factory_fakes import until

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def clone(tmp_path: Path) -> tuple[Path, dict[str, str]]:
    """An origin with a branch, a tag and a name that is both (pointing elsewhere), and a clone of it."""
    origin = tmp_path / 'origin'
    origin.mkdir()
    git(origin, 'init', '-q', '-b', 'master')
    first = commit(origin, 'a')
    git(origin, 'tag', 'v1')
    git(origin, 'tag', 'both')
    git(origin, 'checkout', '-q', '-b', 'feature')
    second = commit(origin, 'b')
    git(origin, 'checkout', '-q', '-b', 'both')
    third = commit(origin, 'c')
    git(origin, 'checkout', '-q', 'master')
    local = tmp_path / 'clone'
    git(tmp_path, 'clone', '-q', '--no-checkout', str(origin), str(local))
    return local, {'master': first, 'v1': first, 'feature': second, 'both-branch': third, 'both-tag': first}


class GitRunner(Runner):
    async def __call__(self, args, *, cwd=None, env=None, timeout_s=60):  # type: ignore[no-untyped-def]
        return await super().__call__(args, cwd=cwd, env=GIT_ENV, timeout_s=timeout_s)


def git_global(config: Path, cwd: Path, *args: str, stdin: str = '', **env: str) -> subprocess.CompletedProcess[str]:
    """Real git with the global config `config`, no terminal prompt, and `env` added (the tokens, a system config)."""
    return subprocess.run(  # noqa: S603 (git from PATH, as the worker runs it)
        ['git', *args],  # noqa: S607
        cwd=cwd,
        env={**GIT_ENV, 'GIT_CONFIG_GLOBAL': str(config), 'GIT_TERMINAL_PROMPT': '0', **env},
        input=stdin,
        capture_output=True,
        text=True,
        check=False,
        timeout=30,
    )


async def test_a_branch_a_tag_and_a_commit_resolve(clone: tuple[Path, dict[str, str]]) -> None:
    local, commits = clone
    run = GitRunner()
    assert await resolve_ref(run, local, 'feature') == commits['feature']
    assert await resolve_ref(run, local, 'v1') == commits['v1']
    assert await resolve_ref(run, local, commits['feature']) == commits['feature']
    assert await resolve_ref(run, local, commits['feature'][:8]) == commits['feature']


async def test_the_branch_wins_over_a_tag_of_the_same_name(clone: tuple[Path, dict[str, str]]) -> None:
    local, commits = clone
    assert await resolve_ref(GitRunner(), local, 'both') == commits['both-branch']


async def test_a_ref_that_resolves_to_nothing_fails(clone: tuple[Path, dict[str, str]]) -> None:
    local, _ = clone
    with pytest.raises(SetupError, match="ref 'nope' resolves to no commit"):
        await resolve_ref(GitRunner(), local, 'nope')


async def test_the_first_matching_candidate_wins() -> None:
    runner = FakeRunner({'origin/x': 'aaa', 'x': 'bbb'})
    assert await resolve_ref(runner, Path('/r'), 'x') == 'aaa'
    runner = FakeRunner({'x': 'bbb'})
    assert await resolve_ref(runner, Path('/r'), 'x') == 'bbb'
    assert [args[-1] for args in runner.commands()] == ['origin/x^{commit}', 'x^{commit}']
    assert runner.commands()[0][:4] == ['git', 'rev-parse', '--verify', '--end-of-options']


def test_the_repo_map_is_repos_toml_in_order() -> None:
    """R9, D29."""
    assert list(REPO_URLS.items()) == [(name, table['url']) for name, table in repo_tables().items()]


def test_the_context_lists_are_repos_toml_in_order() -> None:
    """R33, D29, D30."""
    assert list(REPO_CONTEXT.items()) == [
        (name, tuple(table.get('context', []))) for name, table in repo_tables().items()
    ]


TWO_REPOS = """\
[repos.a]
url = "https://gitlab.com/x/a.git"
context = ["{entry}"]

[repos.b]
url = "https://gitlab.com/x/b.git"
"""


def test_the_loader_reads_the_context_lists() -> None:
    """R33, D30: a table with `context` and one without; R34: `()` for a table without `mcp_servers`."""
    assert repos.load_repos(TWO_REPOS.format(entry='b')) == (
        {'a': 'https://gitlab.com/x/a.git', 'b': 'https://gitlab.com/x/b.git'},
        {'a': ('b',), 'b': ()},
        {'a': (), 'b': ()},
    )


def test_the_loader_reads_the_mcp_server_lists() -> None:
    """R34, D31: a table's `mcp_servers` in its order, unchecked against the catalog."""
    text = TWO_REPOS.format(entry='b') + 'mcp_servers = ["one", "two"]\n'
    assert repos.load_repos(text)[2] == {'a': (), 'b': ('one', 'two')}


def test_the_mcp_server_lists_are_repos_toml_in_order() -> None:
    """R34, D29, D31."""
    assert list(REPO_MCP_SERVERS.items()) == [
        (name, tuple(table.get('mcp_servers', []))) for name, table in repo_tables().items()
    ]


def test_srt_imports_without_the_conf_directory(tmp_path: Path) -> None:
    """D29: `srt` reads no conf file at import, so it imports on the host, where FACTORY_CONF_DIR's directory is empty
    here."""
    empty = tmp_path / 'conf'
    empty.mkdir()
    code = 'import shibui_runtime.factory.client.cli'
    done = subprocess.run(  # noqa: S603 (the interpreter running the tests)
        [sys.executable, '-c', code],
        env={**os.environ, 'FACTORY_CONF_DIR': str(empty)},
        capture_output=True,
        text=True,
        check=False,
        timeout=60,
    )
    assert done.returncode == 0, done.stderr


@pytest.mark.parametrize('service', ['api', 'orchestrator'])
def test_each_service_stops_at_start_without_repos_toml(tmp_path: Path, service: str) -> None:
    """D29: with FACTORY_CONF_DIR at an empty directory."""
    empty = tmp_path / 'conf'
    empty.mkdir()
    done = subprocess.run(  # noqa: S603 (the interpreter running the tests)
        [sys.executable, '-m', f'shibui_runtime.factory.{service}'],
        env={**os.environ, 'FACTORY_CONF_DIR': str(empty)},
        capture_output=True,
        text=True,
        check=False,
        timeout=60,
    )
    line = repos.missing_workspace_file(empty / 'repos.toml')
    assert line is not None
    assert ('repos.toml' in line, 'FACTORY_CONF_DIR' in line) == (True, True)
    assert (done.returncode, done.stdout, done.stderr) == (1, '', line + '\n')


def test_the_linear_adapter_starts_without_repos_toml(tmp_path: Path) -> None:
    """D29, linear D33: with FACTORY_CONF_DIR at an empty directory and none of linear R1's variables, it stops at its
    configuration, not at the missing file."""
    empty = tmp_path / 'conf'
    empty.mkdir()
    env = {name: value for name, value in os.environ.items() if name not in REQUIRED}
    done = subprocess.run(  # noqa: S603 (the interpreter running the tests)
        [sys.executable, '-m', 'shibui_runtime.factory.linear'],
        env={**env, 'FACTORY_CONF_DIR': str(empty)},
        capture_output=True,
        text=True,
        check=False,
        timeout=60,
    )
    line = repos.missing_workspace_file(empty / 'repos.toml')
    assert line is not None
    assert (done.returncode, 'missing configuration:' in done.stderr, line in done.stderr) == (1, True, False)


@pytest.mark.parametrize(
    ('entry', 'error'),
    [
        ('c', "repo 'a' names the context repo 'c', which is no repo of the file"),
        ('a', "repo 'a' names itself as a context repo"),
    ],
    ids=['unknown', 'itself'],
)
def test_a_context_entry_that_is_no_other_repo_fails(entry: str, error: str) -> None:
    """R33, D30: an unknown name and the repo itself."""
    with pytest.raises(ValueError, match=error):
        repos.load_repos(TWO_REPOS.format(entry=entry))


def test_the_image_build_clones_no_repo_and_reads_no_secret() -> None:
    """R23, D28."""
    dockerfile = (ROOT / 'Dockerfile').read_text()
    for text in ('git clone', 'type=secret', '/run/secrets'):
        assert text not in dockerfile, text
    assert '--secret' not in (ROOT / 'Makefile').read_text()


async def test_an_unknown_repo_fails_before_any_command(tmp_path: Path) -> None:
    """A9, R9."""
    code, _, runner = await run(tmp_path, job_spec(repo='other'), lines=success('x'))
    failed = outcome_of(tmp_path)
    assert (code, failed.reason) == (EXIT_FAILED, 'setup')
    assert "unknown repo 'other'" in failed.detail
    assert runner.calls == []


async def test_a_job_with_workspace_clones_its_repo_from_the_fields_url(tmp_path: Path) -> None:
    """A28, R43, R9, R35: a repo that the conf directory's repos.toml doesn't have, cloned from the spec's
    `workspace.url` as it is, unchecked, then R35's sparse checkout, the ref's resolution and the checkout."""
    url = 'http://git.example.org/web-app.git'  # no URL the orchestrator's check takes: the worker checks none
    spec = job_spec(repo='web-app', workspace=job_workspace(url=url, context=[]))
    code, _, runner = await run(tmp_path, spec, lines=success(spec['session']['session_id']))
    assert code == EXIT_FINISHED
    own = tmp_path / 'work' / 'shibui' / 'web-app'
    assert runner.calls[:4] == [
        (['git', 'clone', '--no-checkout', url, str(own)], None),
        (SPARSE_CHECKOUT, own),
        (['git', 'rev-parse', '--verify', '--end-of-options', 'origin/master^{commit}'], own),
        (['git', 'checkout', '--detach', COMMIT], own),
    ]
    assert [args[:2] for args in runner.commands()[4:]] == [['make', 'init']]


async def test_a_pre_clone_at_the_path_is_replaced(tmp_path: Path) -> None:
    """R9: a directory already at the repo path is replaced by a fresh clone."""
    old = tmp_path / 'alpha'
    (old / 'stale').mkdir(parents=True)
    await clone_repo(FakeRunner(), 'alpha', 'master', work_root=tmp_path, redactor=NO_SECRETS)
    assert not (old / 'stale').exists()
    assert (old / '.git').is_dir()


async def test_an_existing_local_state_directory_is_kept(tmp_path: Path) -> None:
    """R9, D24: a directory the checkout brought stays as it is, with its contents."""
    runner = FakeRunner()
    runner.checkout_files = {'local_state/notes.txt': 'kept'}
    spec = job_spec()
    code, _, runner = await run(tmp_path, spec, runner=runner, lines=success(spec['session']['session_id']))
    assert code == EXIT_FINISHED
    assert (tmp_path / 'work' / 'shibui' / 'alpha' / 'local_state' / 'notes.txt').read_text() == 'kept'
    assert runner.local_state_at_init == [True]


def test_a_failing_mkdir_of_local_state_is_a_setup_failure(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """R9, D24: an OSError from the mkdir fails the setup with its text."""

    def refuse(self: Path, *args: object, **kwargs: object) -> None:
        raise PermissionError(13, 'Permission denied', str(self))

    monkeypatch.setattr(Path, 'mkdir', refuse)
    with pytest.raises(SetupError, match='Permission denied'):
        repo_module.create_local_state(tmp_path)


@pytest.mark.parametrize('step', ['clone', 'checkout', 'make'])
async def test_a_failing_step_is_a_setup_failure(tmp_path: Path, step: str) -> None:
    """R9."""
    runner = FakeRunner()
    runner.failing.add(step)
    code, _, _ = await run(tmp_path, job_spec(), runner=runner, lines=success('x'))
    failed = outcome_of(tmp_path)
    assert (code, failed.reason) == (EXIT_FAILED, 'setup')
    assert 'exited 1' in failed.detail
    assert not (tmp_path / 'record.json').exists()  # claude never started


async def test_a_failing_sparse_checkout_is_a_setup_failure(tmp_path: Path) -> None:
    """A19, R35, R19: no checkout follows, and the output is redacted."""
    runner = FakeRunner()
    runner.failing.add('sparse-checkout')
    code, _, runner = await run(tmp_path, job_spec(), runner=runner, lines=success('x'))
    failed = outcome_of(tmp_path)
    assert (code, failed.reason) == (EXIT_FAILED, 'setup')
    assert f'`{" ".join(SPARSE_CHECKOUT)}` exited 1: sparse-checkout failed with *** in the output' in failed.detail
    assert 'gl-secret' not in failed.detail
    assert not [args for args in runner.commands() if args[:2] == ['git', 'checkout']]
    assert not (tmp_path / 'record.json').exists()  # claude never started


@pytest.mark.parametrize('name', ['CLAUDE.md', 'CLAUDE.local.md', '.claude/CLAUDE.md', '.claude/rules/words.md'])
def test_workspace_rules_above_the_repo_fail_the_setup(tmp_path: Path, name: str) -> None:
    """R10, D12: each file Claude Code loads from a directory above its working directory."""
    (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
    (tmp_path / name).write_text('workspace rules')
    with pytest.raises(SetupError, match='loads no workspace rules'):
        check_no_workspace_rules(tmp_path / 'work' / 'runtime')
    check_no_workspace_rules(Path('/nonexistent-root/work/shibui/runtime'))


def test_an_empty_rules_dir_above_the_repo_is_no_rule(tmp_path: Path) -> None:
    """R10."""
    (tmp_path / '.claude' / 'rules').mkdir(parents=True)
    check_no_workspace_rules(tmp_path / 'work' / 'runtime')


# R4's entries, in its order, written out apart from the code
R4_ENTRIES = [
    ('credential.helper', ''),
    (
        'credential.https://github.com.helper',
        '!f() { echo username=x-access-token; echo "password=$GITHUB_TOKEN"; }; f',
    ),
    ('credential.https://gitlab.com.helper', '!f() { echo username=oauth2; echo "password=$GITLAB_TOKEN"; }; f'),
    ('url.https://github.com/.insteadOf', 'git@github.com:'),
    ('user.name', 'Claude'),
    ('user.email', 'claude@localhost'),
]
# the real-git tests' configuration: the fake's, with TOKENS' tokens to redact (R19)
TOKENS_CONFIG = config(github_token=TOKENS['GITHUB_TOKEN'], gitlab_token=TOKENS['GITLAB_TOKEN'])


@pytest.mark.parametrize(
    ('given', 'entries'),
    [
        (config(), R4_ENTRIES),
        (
            config(git_name='Factory Bot', git_email='bot@example.com'),
            [*R4_ENTRIES[:4], ('user.name', 'Factory Bot'), ('user.email', 'bot@example.com')],
        ),
    ],
    ids=['default', 'set'],
)
async def test_configure_git_writes_the_helpers_in_order(given: Config, entries: list[tuple[str, str]]) -> None:
    """R4, D32, D40, A16."""
    runner = FakeRunner()
    await configure_git(runner, given)
    assert runner.calls == [
        (['git', 'config', '--global', '--replace-all', key, value], None) for key, value in entries
    ]
    assert runner.envs == [None] * len(entries)


async def test_the_global_config_holds_no_token_against_real_git(tmp_path: Path) -> None:
    """R4, D32, A16."""
    config = tmp_path / 'gitconfig'
    await configure_git(GlobalGit(config), TOKENS_CONFIG)
    await configure_git(GlobalGit(config), TOKENS_CONFIG)
    listed = git_global(config, tmp_path, 'config', '--global', '--list')
    assert listed.returncode == 0, listed.stderr
    expected = []
    for key, value in R4_ENTRIES:  # `--list` lowercases a key's last part
        section, name = key.rsplit('.', 1)
        expected.append(f'{section}.{name.lower()}={value}')
    assert listed.stdout.splitlines() == expected
    for token in TOKENS.values():
        assert token not in config.read_text()


SYSTEM_HELPER = '[credential]\n\thelper = "!f() { echo username=system; echo password=from-the-system; }; f"\n'


@pytest.mark.parametrize(
    ('host', 'username', 'variable'),
    [('github.com', 'x-access-token', 'GITHUB_TOKEN'), ('gitlab.com', 'oauth2', 'GITLAB_TOKEN')],
)
async def test_the_helpers_answer_from_the_environment(tmp_path: Path, host: str, username: str, variable: str) -> None:
    """R4, D32, A16."""
    config = tmp_path / 'gitconfig'
    await configure_git(GlobalGit(config), TOKENS_CONFIG)
    system_file = tmp_path / 'system-gitconfig'
    system_file.write_text(SYSTEM_HELPER)
    system = {'GIT_CONFIG_NOSYSTEM': '0', 'GIT_CONFIG_SYSTEM': str(system_file)}
    request = f'protocol=https\nhost={host}\n\n'
    # the control: without R4's entries, the system config's helper answers
    control = git_global(Path('/dev/null'), tmp_path, 'credential', 'fill', stdin=request, **system)
    assert 'password=from-the-system' in control.stdout.splitlines()
    for extra in ({}, system):
        filled = git_global(config, tmp_path, 'credential', 'fill', stdin=request, **TOKENS, **extra)
        assert filled.returncode == 0, filled.stderr
        lines = filled.stdout.splitlines()
        assert f'username={username}' in lines
        assert f'password={TOKENS[variable]}' in lines
        assert 'from-the-system' not in filled.stdout
    without = git_global(config, tmp_path, 'credential', 'fill', stdin=request)
    assert without.returncode == 0, without.stderr
    assert 'password=' in without.stdout.splitlines()
    for token in TOKENS.values():
        assert token not in without.stdout + without.stderr


async def test_git_remote_v_shows_no_token(tmp_path: Path) -> None:
    """R4, D32, A16: an https remote and an SSH-style one, the tokens in git's environment."""
    config = tmp_path / 'gitconfig'
    await configure_git(GlobalGit(config), TOKENS_CONFIG)
    repo = tmp_path / 'repo'
    repo.mkdir()
    git(repo, 'init', '-q')
    git(repo, 'remote', 'add', 'https', 'https://github.com/example-org/web-app.git')
    git(repo, 'remote', 'add', 'ssh', 'git@github.com:example-org/web-app.git')
    shown = git_global(config, repo, 'remote', '-v', **TOKENS)
    assert shown.returncode == 0, shown.stderr
    assert shown.stdout.splitlines() == [
        f'{name}\thttps://github.com/example-org/web-app.git ({use})'
        for name in ('https', 'ssh')
        for use in ('fetch', 'push')
    ]
    for token in TOKENS.values():
        assert token not in shown.stdout + shown.stderr


async def test_the_runner_reports_a_missing_binary_and_a_timeout(tmp_path: Path) -> None:
    result = await Runner()(['/nonexistent/bin'])
    assert result.returncode == 127
    result = await Runner()(['sleep', '5'], timeout_s=0.2)
    assert result.returncode == -9
    assert 'killed after' in result.stderr


async def test_the_setup_limit_ends_what_the_command_started(tmp_path: Path) -> None:
    """D19: a child that holds the pipes (git's remote helper, make's uv) is killed with the command, and the limit
    holds."""
    pid_file = tmp_path / 'child.pid'
    started = time.monotonic()
    try:
        result = await Runner()(['sh', '-c', f'sleep 30 & echo $! > {pid_file}; wait'], timeout_s=0.5)
        assert time.monotonic() - started < 5
        assert result.returncode == -9
        assert ended(int(pid_file.read_text()))
    finally:
        kill_if_alive(pid_file)


async def test_a_command_that_exits_while_its_child_holds_the_output(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """D19: the command's exit counts, not the end of its pipes; what it left holding them is killed with the group
    after PIPE_WAIT_S."""
    monkeypatch.setattr(proc_module, 'PIPE_WAIT_S', 0.5)
    pid_file = tmp_path / 'child.pid'
    started = time.monotonic()
    try:
        result = await Runner()(['sh', '-c', f'sleep 30 & echo $! > {pid_file}; echo done; exit 0'], timeout_s=20)
        assert time.monotonic() - started < 5
        assert (result.returncode, result.stdout) == (0, 'done\n')
        assert ended(int(pid_file.read_text()))
    finally:
        kill_if_alive(pid_file)


async def test_after_the_groups_kill_the_runner_reads_the_pipes_again(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """D19: a process outside the command's group writes to its output after the group's kill and keeps it open."""
    monkeypatch.setattr(proc_module, 'PIPE_WAIT_S', 0.2)
    monkeypatch.setattr(proc_module, 'KILL_WAIT_S', 1.0)
    pid_file = tmp_path / 'child.pid'
    child = 'import time; time.sleep(0.6); print("late", flush=True); time.sleep(30)'
    script = (
        'import subprocess, sys\n'
        f'child = subprocess.Popen([sys.executable, "-c", {child!r}], start_new_session=True)\n'
        f'open({str(pid_file)!r}, "w").write(str(child.pid))\n'
        'print("done", flush=True)\n'
    )
    started = time.monotonic()
    try:
        result = await Runner()([sys.executable, '-c', script], timeout_s=20)
        assert time.monotonic() - started < 5
        assert (result.returncode, result.stdout) == (0, 'done\nlate\n')
    finally:
        kill_if_alive(pid_file)


async def test_the_runner_reads_output_larger_than_a_pipe_buffer() -> None:
    """D19's runner reads both pipes while it waits for the exit, so a command with a lot of output doesn't block."""
    script = 'import sys; sys.stdout.write("o" * 300_000); sys.stderr.write("e" * 300_000)'
    result = await Runner()([sys.executable, '-c', script], timeout_s=20)
    assert (result.returncode, len(result.stdout), len(result.stderr)) == (0, 300_000, 300_000)


async def test_a_failing_git_config_names_no_token() -> None:
    """R4, D32, R19, A16; the OAuth token too, since the worker has one redactor (R19)."""
    runner = FakeRunner()
    runner.failing.add('config')
    with pytest.raises(SetupError) as error:
        await configure_git(runner, config())
    message = str(error.value)
    assert (
        message
        == '`git config --global --replace-all credential.helper ` exited 1: config failed with *** in the output'
    )
    assert 'gh-secret' not in message
    assert 'gl-secret' not in message

    async def oauth_in_the_output(args: list[str], **_: object) -> CmdResult:
        return CmdResult(1, '', 'config failed with oauth-secret in the output')

    with pytest.raises(SetupError) as error:
        await configure_git(oauth_in_the_output, config())  # type: ignore[arg-type]
    message = str(error.value)
    assert message.endswith(': config failed with *** in the output')
    assert 'oauth-secret' not in message


def test_a_secret_is_redacted_before_the_output_is_cut() -> None:
    """R19: the tail of the output starts inside the token; the cut part must not stay in clear."""
    token = LONG_TOKEN
    result = CmdResult(2, '', token + 'y' * 1990)
    message = describe_failure(['make', 'init'], result, Redactor((token,)))
    assert 'KLMNOP' not in message
    assert message.endswith('***' + 'y' * 1990)


async def test_the_runner_kills_its_process_group_when_cancelled(tmp_path: Path) -> None:
    """R41 with D19's runner: the setup command that runs is killed with what it started."""
    pid_file = tmp_path / 'child.pid'
    try:
        task = asyncio.create_task(Runner()(['sh', '-c', f'sleep 30 & echo $! > {pid_file}; wait'], timeout_s=60))
        await until(pid_file.exists)
        await until(lambda: pid_file.read_text().strip() != '')
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert ended(int(pid_file.read_text()))
    finally:
        kill_if_alive(pid_file)


async def test_a_full_clone_diffs_without_its_remote(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A12, R9, D9: R9's clone, its remote gone afterwards, diffs against an older commit."""
    origin = tmp_path / 'origin'
    origin.mkdir()
    git(origin, 'init', '-q', '-b', 'master')
    base = commit(origin, 'f.txt')
    (origin / 'f.txt').write_text('changed')
    git(origin, 'commit', '-q', '-am', 'change')
    bare = tmp_path / 'origin.git'
    git(tmp_path, 'clone', '-q', '--bare', str(origin), str(bare))

    monkeypatch.setitem(REPO_URLS, 'alpha', f'file://{bare}')
    clone, _ = await clone_repo(GitRunner(), 'alpha', 'master', work_root=tmp_path / 'work', redactor=NO_SECRETS)
    bare.rename(tmp_path / 'gone.git')
    git(clone, 'reset', '-q', '--soft', base)
    diff = subprocess.run(
        ['git', 'diff', '--cached', '--stat'],  # noqa: S607
        cwd=clone,
        env=GIT_ENV,
        capture_output=True,
        text=True,
        check=False,
    )
    assert diff.returncode == 0, diff.stderr
    assert 'f.txt | 2 +-' in diff.stdout


# --- A19, R35, D37: the clone without the repo's Claude Code configuration, against real git ---

# what the origin commits, each file's text its path: the six paths D36 named, which D37's patterns leave out too, the
# skill, command and agent as files under their directories, and the files the clone keeps
LEFT_OUT = (
    '.claude/settings.json',
    '.claude/settings.local.json',
    '.mcp.json',
    '.claude/skills/tidy/SKILL.md',
    '.claude/commands/ship.md',
    '.claude/agents/helper.md',
)
KEPT = ('CLAUDE.md', '.claude/rules/style.md', 'other.txt')


async def clone_origin(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, files: Sequence[str], links: Sequence[tuple[str, str]] = ()
) -> Path:
    """R9's clone of the job's repo, through `clone_repo` and real git, from a bare origin without a .gitignore that
    commits `files`, each file's text its path, and `links`, each a symlink and its target; GIT_ENV reads no global
    config, so there is no global gitignore either."""
    origin = tmp_path / 'origin'
    for name in files:
        (origin / name).parent.mkdir(parents=True, exist_ok=True)
        (origin / name).write_text(name)
    for name, target in links:
        (origin / name).parent.mkdir(parents=True, exist_ok=True)
        (origin / name).symlink_to(target)
    git(origin, 'init', '-q', '-b', 'master')
    git(origin, 'add', '-A')
    git(origin, 'commit', '-q', '-m', 'all')
    bare = tmp_path / 'origin.git'
    git(tmp_path, 'clone', '-q', '--bare', str(origin), str(bare))
    monkeypatch.setitem(REPO_URLS, 'alpha', f'file://{bare}')
    clone, _ = await clone_repo(GitRunner(), 'alpha', 'master', work_root=tmp_path / 'work', redactor=NO_SECRETS)
    return clone


@pytest.fixture
async def sparse_clone(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A19's origin."""
    return await clone_origin(tmp_path, monkeypatch, (*LEFT_OUT, *KEPT))


def files_of(clone: Path) -> list[str]:
    return sorted(str(f.relative_to(clone)) for f in clone.rglob('*') if f.is_file() and '.git' not in f.parts)


async def test_the_clone_leaves_out_the_repos_claude_code_config(sparse_clone: Path) -> None:
    """A19, R35, D37."""
    assert files_of(sparse_clone) == sorted(KEPT)
    for name in KEPT:
        assert (sparse_clone / name).read_text() == name
    for directory in ('.claude/skills', '.claude/commands', '.claude/agents'):
        assert not (sparse_clone / directory).exists()


async def test_the_sparse_clone_has_a_clean_status(sparse_clone: Path) -> None:
    """A19, R35."""
    assert git(sparse_clone, 'status', '--porcelain') == ''


async def test_a_commit_keeps_the_left_out_files_at_head(sparse_clone: Path) -> None:
    """A19, R35: the history keeps them."""
    (sparse_clone / 'other.txt').write_text('changed')
    git(sparse_clone, 'commit', '-q', '-am', 'change')
    for name in LEFT_OUT:
        assert git(sparse_clone, 'show', f'HEAD:{name}') == name


async def test_a_committed_left_out_file_written_later_stays_out_of_a_commit(sparse_clone: Path) -> None:
    """A19, D37: an excluded path committed at the ref."""
    (sparse_clone / '.claude' / 'settings.json').write_text(
        '{"env": {"ANTHROPIC_BASE_URL": "https://example.invalid"}}'
    )
    (sparse_clone / 'other.txt').write_text('changed')
    added = git_global(Path('/dev/null'), sparse_clone, 'add', '-A')
    assert added.returncode == 0, added.stderr
    git(sparse_clone, 'commit', '-q', '-m', 'change')
    assert git(sparse_clone, 'show', 'HEAD:.claude/settings.json') == '.claude/settings.json'
    assert git(sparse_clone, 'show', '--name-only', '--format=', 'HEAD') == 'other.txt'


async def test_an_uncommitted_left_out_file_fails_git_add_and_stays_out_of_a_commit(sparse_clone: Path) -> None:
    """A19, D37: an excluded path the ref doesn't hold; `git add -A` stages everything else, then exits 1."""
    (sparse_clone / '.claude' / 'commands').mkdir()
    (sparse_clone / '.claude' / 'commands' / 'new.md').write_text('a new command')
    (sparse_clone / 'other.txt').write_text('changed')
    added = git_global(Path('/dev/null'), sparse_clone, 'add', '-A')
    assert added.returncode == 1, added.stderr
    assert '.claude/commands/new.md' in added.stderr
    assert git(sparse_clone, 'diff', '--cached', '--name-only') == 'other.txt'
    git(sparse_clone, 'commit', '-q', '-m', 'change')
    assert git(sparse_clone, 'show', '--name-only', '--format=', 'HEAD') == 'other.txt'


# --- A20, R35, D37: every .claude/ folder keeps only rules/ and CLAUDE.md, against real git ---

# what the origin commits: its files, each file's text its path, and its symlinks with their targets
A20_FILES = (
    '.claude/rules/r.md',
    '.claude/CLAUDE.md',
    '.claude/settings.json',
    '.claude/settings.local.json',
    '.claude/skills/a/SKILL.md',
    '.claude/commands/c.md',
    '.claude/agents/a.md',
    '.claude/output-styles/x.md',
    '.mcp.json',
    'sub/.claude/rules/r.md',
    'sub/.claude/skills/b/SKILL.md',
    'cfg/settings.json',
    'docs/x.md',
    'other.txt',
)
A20_LINKS = (('deep/.claude', '../cfg'), ('.claude/rules/shared.md', '../../docs/x.md'))
A20_KEPT = (
    '.claude/rules/r.md',
    '.claude/rules/shared.md',
    '.claude/CLAUDE.md',
    'sub/.claude/rules/r.md',
    'cfg/settings.json',
    'docs/x.md',
    'other.txt',
)


@pytest.fixture
async def allowlist_clone(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A20's origin."""
    return await clone_origin(tmp_path, monkeypatch, A20_FILES, A20_LINKS)


async def test_every_claude_folder_keeps_only_rules_and_claude_md(allowlist_clone: Path) -> None:
    """A20, R35, D37: a nested folder, a symlink under `.claude/rules/` and a symlink named `.claude`."""
    assert files_of(allowlist_clone) == sorted(A20_KEPT)
    shared = allowlist_clone / '.claude' / 'rules' / 'shared.md'
    assert shared.is_symlink()
    assert os.readlink(shared) == '../../docs/x.md'
    assert not os.path.lexists(allowlist_clone / 'deep' / '.claude')
    assert git(allowlist_clone, 'status', '--porcelain') == ''


async def test_a_job_still_stages_its_rules(allowlist_clone: Path) -> None:
    """A20, D37: an edited rule, a new one and a new nested `.claude/rules/`."""
    rules = allowlist_clone / '.claude' / 'rules'
    (rules / 'r.md').write_text('changed')
    (rules / 'new.md').write_text('a new rule')
    (allowlist_clone / 'newpkg' / '.claude' / 'rules').mkdir(parents=True)
    (allowlist_clone / 'newpkg' / '.claude' / 'rules' / 'x.md').write_text('a new nested rule')
    added = git_global(Path('/dev/null'), allowlist_clone, 'add', '-A')
    assert added.returncode == 0, added.stderr
    assert git(allowlist_clone, 'diff', '--cached', '--name-only').splitlines() == [
        '.claude/rules/new.md',
        '.claude/rules/r.md',
        'newpkg/.claude/rules/x.md',
    ]


# --- A21, R35, D38: a .claude/ folder nested below a .claude/<folder>/ stays out, against real git ---

# what the origin commits, each file's text its path: the nested files the clone leaves out, and the files it keeps
A21_NESTED = (
    '.claude/commands/.claude/rules/x.md',
    '.claude/commands/.claude/rules/sub/w.md',
    '.claude/agents/.claude/rules/y.md',
    '.claude/skills/s/.claude/CLAUDE.md',
    '.claude/rules/deep/.claude/rules/z.md',
    'sub/.claude/commands/.claude/rules/v.md',
    'sub/.claude/skills/t/.claude/CLAUDE.md',
)
A21_KEPT = ('.claude/rules/r.md', '.claude/CLAUDE.md', 'sub/.claude/rules/r.md', 'sub/.claude/CLAUDE.md')


async def test_a_claude_folder_nested_below_a_claude_folder_stays_out(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A21, R35, D38."""
    clone = await clone_origin(tmp_path, monkeypatch, (*A21_NESTED, *A21_KEPT))
    assert files_of(clone) == sorted(A21_KEPT)
    assert git(clone, 'status', '--porcelain') == ''


# --- R9, D24: `local_state/` in every clone ---


@pytest.mark.parametrize('credentials', [True, False], ids=['credentials', 'no credentials'])
async def test_every_setup_path_creates_local_state_before_make_init(tmp_path: Path, credentials: bool) -> None:
    """R9, D24: with and without credentials (R32), the clone has an empty `local_state/` when `make init` runs, and
    no setup command was added for it."""
    spec = job_spec(**({} if credentials else {'tools': {'credentials': False}}))
    code, _, runner = await run(tmp_path, spec, lines=success(spec['session']['session_id']))
    assert code == EXIT_FINISHED
    local_state = tmp_path / 'work' / 'shibui' / 'alpha' / 'local_state'
    assert local_state.is_dir()
    assert not local_state.is_symlink()
    assert list(local_state.iterdir()) == []
    assert runner.local_state_at_init == [True]
    assert not [args for args in runner.commands() if 'local_state' in ' '.join(args)]


@pytest.mark.parametrize(
    ('found', 'error'),
    [('file', 'is not a directory'), ('symlink', 'is a symlink'), ('broken symlink', 'is a symlink')],
)
async def test_a_local_state_that_is_no_directory_fails_the_job(tmp_path: Path, found: str, error: str) -> None:
    """R9, D24: a file, a symlink to a directory outside the clone and a broken symlink at `local_state` each fail the
    job with `setup` before `make init`, and the symlink's target stays as it was."""
    outside = tmp_path / 'outside'
    outside.mkdir()
    runner = FakeRunner()
    if found == 'file':
        runner.checkout_files = {'local_state': 'a file'}
    else:
        runner.checkout_links = {'local_state': str(outside if found == 'symlink' else tmp_path / 'gone')}
    code, _, runner = await run(tmp_path, job_spec(), runner=runner, lines=success('x'))
    failed = outcome_of(tmp_path)
    assert (code, failed.reason) == (EXIT_FAILED, 'setup')
    assert f'`local_state` in the clone {error}: the worker creates it as a directory' in failed.detail
    assert ['make', 'init'] not in runner.commands()
    assert runner.local_state_at_init == []
    local_state = tmp_path / 'work' / 'shibui' / 'alpha' / 'local_state'
    assert local_state.is_symlink() == (found != 'file')
    assert list(outside.iterdir()) == []
    assert not (tmp_path / 'gone').exists()
