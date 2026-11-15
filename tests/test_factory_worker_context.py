"""Worker A11: the workspace rules (R31, R10), A14: the context repos (R33, D30), and A15: the MCP servers' line in
the workspace file (R31, R34, D31), with the fake runner and the stub `claude`."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any
from uuid import UUID

import pytest

from shibui_runtime.factory import contracts as c
from shibui_runtime.factory.repos import REPO_URLS
from shibui_runtime.factory.worker.job import EXIT_FAILED
from shibui_runtime.factory.worker.job import EXIT_FINISHED
from tests.factory_fakes import COMMIT
from tests.factory_fakes import NO_HOOKS_SETTINGS
from tests.factory_fakes import SHA
from tests.factory_fakes import SHARED
from tests.factory_fakes import WORKSPACE_TEXT
from tests.factory_fakes import FakeRunner
from tests.factory_fakes import config
from tests.factory_fakes import final
from tests.factory_fakes import job_spec
from tests.factory_fakes import recorded
from tests.factory_fakes import run
from tests.factory_fakes import success
from tests.factory_fakes import workspace_spec

# --- A11: the workspace rules (R31, R10) ---


async def test_the_workspace_file_is_written_above_the_repo(tmp_path: Path) -> None:
    spec = workspace_spec()
    runner = FakeRunner(files={f'{SHA}:rules/SHARED.md': SHARED})
    code, _, s3, runner = await run(tmp_path, spec, runner=runner, lines=success(spec['session']['session_id']))
    assert code == EXIT_FINISHED
    work = tmp_path / 'work' / 'shibui'
    assert (work / 'CLAUDE.md').read_text() == WORKSPACE_TEXT.rstrip() + '\n\n' + SHARED
    clones = [(args, cwd) for args, cwd in runner.calls if args[:2] == ['git', 'clone']]
    assert clones[0][0][-1] == str(work / 'runtime')
    shibuihq = Path(clones[1][0][-1])
    assert clones[1][0][:-1] == ['git', 'clone', '--filter=blob:none', '--no-checkout', REPO_URLS['shibuihq']]
    assert work not in shibuihq.parents  # outside the work root
    assert not shibuihq.parent.exists()  # removed
    shows = [(args, cwd) for args, cwd in runner.calls if args[:2] == ['git', 'show']]
    assert shows == [(['git', 'show', f'{SHA}:rules/SHARED.md'], shibuihq)]
    commands = [' '.join(args[:2]) for args, _ in runner.calls]
    assert commands.index('git show') < commands.index('make init')
    context = json.loads(s3.objects[c.artifact_key(UUID(spec['task_id']), UUID(spec['job_id']), 'context.json')])
    assert context['workspace'] == {'commit': SHA, 'path': 'rules/SHARED.md'}


async def test_r10_accepts_only_the_factorys_file(tmp_path: Path) -> None:
    spec = workspace_spec()
    runner = FakeRunner(files={f'{SHA}:rules/SHARED.md': SHARED})
    (tmp_path / 'work').mkdir(parents=True)
    (tmp_path / 'work' / 'CLAUDE.local.md').write_text('a rule above the repo')
    code, broker, _, _ = await run(tmp_path, spec, runner=runner, lines=success(spec['session']['session_id']))
    failed = final(broker)
    assert (code, failed.reason) == (EXIT_FAILED, 'setup')
    assert 'CLAUDE.local.md exists' in failed.detail


async def test_a_workspace_failure_fails_the_setup(tmp_path: Path) -> None:
    spec = workspace_spec()
    code, broker, _, runner = await run(tmp_path, spec, runner=FakeRunner(), lines=success('x'))
    failed = final(broker)
    assert (code, failed.reason) == (EXIT_FAILED, 'setup')
    assert 'the workspace rules' in failed.detail
    assert ['make', 'init'] not in runner.commands()
    assert not (tmp_path / 'work' / 'shibui' / 'CLAUDE.md').exists()


async def test_without_a_workspace_nothing_is_cloned_or_written(tmp_path: Path) -> None:
    """A11, R31; A9, R9, D9: the job's repo only, a full clone from the map's URL at the host's path."""
    spec = job_spec()
    code, _, _, runner = await run(tmp_path, spec, lines=success(spec['session']['session_id']))
    assert code == EXIT_FINISHED
    assert [args for args in runner.commands() if args[:2] == ['git', 'clone']] == [
        ['git', 'clone', '--no-checkout', REPO_URLS['runtime'], str(tmp_path / 'work' / 'shibui' / 'runtime')]
    ]
    assert not (tmp_path / 'work' / 'shibui' / 'CLAUDE.md').exists()


# --- A14: the context repos (R33, D30) ---

# gamble-infra's context repos (repos.toml), each at a master commit of its own
CONTEXT = ('gamble2sql', 'runtime', 'caddy-jsonrpc-matcher')
COMMITS = {name: str(i) * 40 for i, name in enumerate(CONTEXT, 1)}
REV_PARSE_MASTER = ['git', 'rev-parse', '--verify', '--end-of-options', 'origin/master^{commit}']
SET_PUSH_URL = ['git', 'remote', 'set-url', '--push', 'origin', '/dev/null/context-repo-read-only']


def context_runner() -> FakeRunner:
    runner = FakeRunner(files={f'{SHA}:rules/SHARED.md': SHARED})
    runner.repo_refs = {name: {'origin/master': COMMITS[name]} for name in CONTEXT}
    return runner


def work(tmp_path: Path) -> Path:
    return tmp_path / 'work' / 'shibui'


def settings_of(argv: list[str]) -> Any:
    return json.loads(argv[argv.index('--settings') + 1])


@pytest.mark.parametrize('credentials', [True, False], ids=['credentials', 'no credentials'])
async def test_the_context_repos_are_cloned_in_order_before_the_credentials_go(
    tmp_path: Path, credentials: bool
) -> None:
    """A14, R33 and its setup environment (D18), R32; A12, R9, D9, D32: a gamble-infra job with `workspace`, with and
    without credentials."""
    tools = {} if credentials else {'tools': {'credentials': False}}
    spec = workspace_spec(repo='gamble-infra', **tools)
    code, _, _, runner = await run(
        tmp_path, spec, runner=context_runner(), lines=success(spec['session']['session_id'])
    )
    assert code == EXIT_FINISHED
    own = work(tmp_path) / 'gamble-infra'
    expected: list[tuple[list[str], Path | None]] = [
        (['git', 'clone', '--no-checkout', REPO_URLS['gamble-infra'], str(own)], None),
        (REV_PARSE_MASTER, own),
        (['git', 'checkout', '--detach', COMMIT], own),
    ]
    for name in CONTEXT:
        path = work(tmp_path) / name
        expected += [
            (['git', 'clone', '--no-checkout', REPO_URLS[name], str(path)], None),
            (REV_PARSE_MASTER, path),
            (['git', 'checkout', '--detach', COMMITS[name]], path),
            (SET_PUSH_URL, path),
        ]
    assert runner.calls[: len(expected)] == expected
    envs = runner.envs[: len(expected)]  # R33: all in the setup environment, the job's own clone's
    assert envs == [envs[0]] * len(expected)
    rest = [args[:2] for args, _ in runner.calls[len(expected) :]]
    assert rest == [['git', 'clone'], ['git', 'show'], ['make', 'init']]
    tokens = (config().github_token, config().gitlab_token)
    for args, env in zip(runner.commands(), runner.envs, strict=True):
        assert env is not None
        with_tokens = args[0] == 'git' or credentials  # R9's git commands always; `make init` only with them (R32)
        assert (env.get('GITHUB_TOKEN'), env.get('GITLAB_TOKEN')) == (tokens if with_tokens else (None, None)), args


async def test_the_context_repos_get_no_setup(tmp_path: Path) -> None:
    """A14, R33, R9, D24."""
    spec = job_spec(repo='gamble-infra')
    code, _, _, runner = await run(
        tmp_path, spec, runner=context_runner(), lines=success(spec['session']['session_id'])
    )
    assert code == EXIT_FINISHED
    assert [cwd for args, cwd in runner.calls if args[:2] == ['make', 'init']] == [work(tmp_path) / 'gamble-infra']
    assert runner.local_state_at_init == [True]
    for name in CONTEXT:
        assert (work(tmp_path) / name / '.git').is_dir()
        assert not (work(tmp_path) / name / 'local_state').exists()


async def test_the_jobs_local_state_comes_before_the_context_clones(tmp_path: Path) -> None:
    """A14, R33, R9, D24: a `local_state` symlink in the job's checkout fails the job before any context clone."""
    outside = tmp_path / 'outside'
    outside.mkdir()
    runner = context_runner()
    runner.checkout_links = {'local_state': str(outside)}
    code, broker, _, runner = await run(tmp_path, job_spec(repo='gamble-infra'), runner=runner, lines=success('x'))
    failed = final(broker)
    assert (code, failed.reason) == (EXIT_FAILED, 'setup')
    assert '`local_state` in the clone is a symlink' in failed.detail
    assert [args[-1] for args in runner.commands() if args[:2] == ['git', 'clone']] == [
        str(work(tmp_path) / 'gamble-infra')
    ]


@pytest.mark.parametrize(
    ('failure', 'repo'),
    [
        ('clone by path', 'runtime'),
        ('clone by URL', 'caddy-jsonrpc-matcher'),
        ('no master', 'runtime'),
        ('push URL', 'gamble2sql'),
    ],
)
async def test_a_failing_context_setup_fails_the_job(tmp_path: Path, failure: str, repo: str) -> None:
    """A14, R33, R19: each failure in a gamble-infra job."""
    runner = context_runner()
    if failure == 'clone by path':
        runner.failing_clones = {str(work(tmp_path) / repo)}
    elif failure == 'clone by URL':
        runner.failing_clones = {REPO_URLS[repo]}
    elif failure == 'no master':
        runner.repo_refs[repo] = {}
    else:
        runner.failing.add('remote')
    code, broker, _, runner = await run(tmp_path, job_spec(repo='gamble-infra'), runner=runner, lines=success('x'))
    failed = final(broker)
    assert (code, failed.reason) == (EXIT_FAILED, 'setup')
    assert f'context repo {repo}: ' in failed.detail
    assert 'gl-secret' not in failed.detail
    assert ['make', 'init'] not in runner.commands()
    assert not (tmp_path / 'record.json').exists()  # claude never started


async def test_context_json_records_the_context_commits(tmp_path: Path) -> None:
    """A14, R13, R33."""
    spec = job_spec(repo='gamble-infra')
    code, _, s3, _ = await run(tmp_path, spec, runner=context_runner(), lines=success(spec['session']['session_id']))
    assert code == EXIT_FINISHED
    context = json.loads(s3.objects[c.artifact_key(UUID(spec['task_id']), UUID(spec['job_id']), 'context.json')])
    assert list(context['context'].items()) == list(COMMITS.items())


async def test_claude_gets_the_context_repos_in_its_settings(tmp_path: Path) -> None:
    """A14, R14, R33, D30: a gamble-infra job without `workspace`."""
    spec = job_spec(repo='gamble-infra')
    code, _, _, _ = await run(tmp_path, spec, runner=context_runner(), lines=success(spec['session']['session_id']))
    assert code == EXIT_FINISHED
    argv = recorded(tmp_path)['argv']
    assert '--add-dir' not in argv
    paths = [str(work(tmp_path) / name) for name in CONTEXT]
    assert settings_of(argv) == {
        'disableAllHooks': True,
        'permissions': {'additionalDirectories': paths, 'deny': [f'Edit(/{path}/**)' for path in paths]},
    }
    assert not (work(tmp_path) / 'CLAUDE.md').exists()


async def test_the_workspace_file_names_the_context_repos(tmp_path: Path) -> None:
    """A14, R31, R33."""
    spec = workspace_spec(repo='gamble-infra')
    code, _, _, _ = await run(tmp_path, spec, runner=context_runner(), lines=success(spec['session']['session_id']))
    assert code == EXIT_FINISHED
    w = work(tmp_path)
    line = (
        "- **Context repos, read-only.** Beside the repo, at master's commit when the job started: "
        f'`gamble2sql` (`{w}/gamble2sql`), `runtime` (`{w}/runtime`), '
        f'`caddy-jsonrpc-matcher` (`{w}/caddy-jsonrpc-matcher`). '
        "Read their code, docs and history; don't change them: edits there are denied and they have no push URL."
    )
    assert (w / 'CLAUDE.md').read_text() == WORKSPACE_TEXT.rstrip() + '\n' + line + '\n\n' + SHARED


# --- A15: the MCP servers' line (R31, R34, D31) ---

CATALOG = {'shibui-finance': {'type': 'http', 'url': 'https://mcp.shibui.finance/mcp'}}


def mcp_line(task_id: str) -> str:
    return (
        '- **MCP servers.** This job has `shibui-finance`. Start every `user_prompt` you pass to a tool of theirs with '
        f"`factory {task_id[:8]}: `, so the server's logs tell the factory's queries apart."
    )


async def test_the_workspace_file_names_the_mcp_servers(tmp_path: Path) -> None:
    """A15, R31, R34: a runtime job (no context repos) with `shibui-finance`."""
    spec = workspace_spec(tools={'mcp_servers': ['shibui-finance'], 'allowed_tools': ['mcp__shibui-finance']})
    runner = FakeRunner(files={f'{SHA}:rules/SHARED.md': SHARED})
    code, _, _, _ = await run(
        tmp_path, spec, runner=runner, catalog=CATALOG, lines=success(spec['session']['session_id'])
    )
    assert code == EXIT_FINISHED
    text = (work(tmp_path) / 'CLAUDE.md').read_text()
    assert text == WORKSPACE_TEXT.rstrip() + '\n' + mcp_line(spec['task_id']) + '\n\n' + SHARED


async def test_the_mcp_line_follows_the_context_line(tmp_path: Path) -> None:
    """A15, R31, R33, R34: a gamble2sql job, whose context repo is gamble."""
    spec = workspace_spec(repo='gamble2sql', tools={'mcp_servers': ['shibui-finance']})
    runner = FakeRunner(files={f'{SHA}:rules/SHARED.md': SHARED})
    code, _, _, _ = await run(
        tmp_path, spec, runner=runner, catalog=CATALOG, lines=success(spec['session']['session_id'])
    )
    assert code == EXIT_FINISHED
    w = work(tmp_path)
    context = (
        "- **Context repos, read-only.** Beside the repo, at master's commit when the job started: "
        f"`gamble` (`{w}/gamble`). Read their code, docs and history; don't change them: edits there are denied and "
        'they have no push URL.'
    )
    expected = WORKSPACE_TEXT.rstrip() + '\n' + context + '\n' + mcp_line(spec['task_id']) + '\n\n' + SHARED
    assert (w / 'CLAUDE.md').read_text() == expected


async def test_a_job_without_context_runs_as_before(tmp_path: Path) -> None:
    """A14, R33: runtime, which has no context repos, with `workspace`."""
    spec = workspace_spec()
    runner = FakeRunner(files={f'{SHA}:rules/SHARED.md': SHARED})
    code, _, s3, runner = await run(tmp_path, spec, runner=runner, lines=success(spec['session']['session_id']))
    assert code == EXIT_FINISHED
    own = work(tmp_path) / 'runtime'
    assert runner.calls[:3] == [
        (['git', 'clone', '--no-checkout', REPO_URLS['runtime'], str(own)], None),
        (REV_PARSE_MASTER, own),
        (['git', 'checkout', '--detach', COMMIT], own),
    ]
    assert [args[:2] for args in runner.commands()[3:]] == [['git', 'clone'], ['git', 'show'], ['make', 'init']]
    argv = recorded(tmp_path)['argv']
    assert '--add-dir' not in argv
    assert argv[argv.index('--settings') + 1] == NO_HOOKS_SETTINGS
    assert (work(tmp_path) / 'CLAUDE.md').read_text() == WORKSPACE_TEXT.rstrip() + '\n\n' + SHARED
    context = json.loads(s3.objects[c.artifact_key(UUID(spec['task_id']), UUID(spec['job_id']), 'context.json')])
    assert context['context'] == {}
