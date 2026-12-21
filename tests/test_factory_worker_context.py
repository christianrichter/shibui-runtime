"""Worker A11: the workspace file (R31, R10), A14: the context repos (R33, D30), A15: the MCP servers' line in the
workspace file (R31, R34, D31), and A28: a job whose spec has `workspace`, its context repos and its rules (R43, D54),
with the fake runner and the stub `claude`."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any
from uuid import UUID
from uuid import uuid4

import pytest

from shibui_runtime.factory import contracts as c
from shibui_runtime.factory import repos
from shibui_runtime.factory.repos import REPO_URLS
from shibui_runtime.factory.worker.job import EXIT_FAILED
from shibui_runtime.factory.worker.job import EXIT_FINISHED
from tests.factory_fakes import COMMIT
from tests.factory_fakes import NO_HOOKS_SETTINGS
from tests.factory_fakes import SPARSE_CHECKOUT
from tests.factory_fakes import WORKSPACE_RULES_TEXT
from tests.factory_fakes import WORKSPACE_TEXT
from tests.factory_fakes import FakeRunner
from tests.factory_fakes import FakeS3
from tests.factory_fakes import config
from tests.factory_fakes import job_spec
from tests.factory_fakes import job_workspace
from tests.factory_fakes import outcome_of
from tests.factory_fakes import recorded
from tests.factory_fakes import run
from tests.factory_fakes import success

# R31, D35: the file without the context repos' and the servers' lines, the image's text and then the workspace's rules
WRITTEN = WORKSPACE_TEXT.rstrip() + '\n' + WORKSPACE_RULES_TEXT.rstrip() + '\n'

# --- A11: the workspace file (R31, R10) ---


async def test_the_workspace_file_is_written_above_the_repo(tmp_path: Path) -> None:
    """A11, R31, D35: every job's file, the image's file and the workspace's rules alone for alpha (no context repos, no
    MCP servers); A9, R9, D9: the job's repo is the only clone, a full one from the map's URL at its path under the
    work root."""
    spec = job_spec()
    code, s3, runner = await run(tmp_path, spec, lines=success(spec['session']['session_id']))
    assert code == EXIT_FINISHED
    work = tmp_path / 'work' / 'shibui'
    assert (work / 'CLAUDE.md').read_text() == WRITTEN
    assert [args for args in runner.commands() if args[:2] == ['git', 'clone']] == [
        ['git', 'clone', '--no-checkout', REPO_URLS['alpha'], str(work / 'alpha')]
    ]
    context = json.loads(s3.objects[c.artifact_key(UUID(spec['task_id']), UUID(spec['job_id']), 'context.json')])
    assert 'workspace' not in context


async def test_a_resumed_job_gets_the_workspace_file_too(tmp_path: Path) -> None:
    """A11, R31: every job, whatever its session mode."""
    source = uuid4()
    s3 = FakeS3({c.session_key(source): b'{"type":"user"}\n'})
    spec = job_spec(session={'mode': 'resume', 'source_session_id': str(source)})
    code, _, _ = await run(tmp_path, spec, s3=s3, lines=success(source), write_transcript=False)
    assert code == EXIT_FINISHED
    assert (tmp_path / 'work' / 'shibui' / 'CLAUDE.md').read_text() == WRITTEN


async def test_r10_accepts_only_the_factorys_file(tmp_path: Path) -> None:
    spec = job_spec()
    (tmp_path / 'work').mkdir(parents=True)
    (tmp_path / 'work' / 'CLAUDE.local.md').write_text('a rule above the repo')
    code, _, _ = await run(tmp_path, spec, lines=success(spec['session']['session_id']))
    failed = outcome_of(tmp_path)
    assert (code, failed.reason) == (EXIT_FAILED, 'setup')
    assert 'CLAUDE.local.md exists' in failed.detail


async def test_a_workspace_file_that_cant_be_written_fails_the_setup(tmp_path: Path) -> None:
    """A11, R31: a directory where the file goes fails the job with `setup`, before `make init`."""
    (tmp_path / 'work' / 'shibui' / 'CLAUDE.md').mkdir(parents=True)
    code, _, runner = await run(tmp_path, job_spec(), lines=success('x'))
    failed = outcome_of(tmp_path)
    assert (code, failed.reason) == (EXIT_FAILED, 'setup')
    assert "the factory's workspace file" in failed.detail
    assert ['make', 'init'] not in runner.commands()


async def test_a_missing_image_file_fails_the_setup(tmp_path: Path) -> None:
    """A11, R31: without the image's file the job fails with `setup` before `make init`, and nothing is written."""
    code, _, runner = await run(tmp_path, job_spec(), workspace=False, lines=success('x'))
    failed = outcome_of(tmp_path)
    assert (code, failed.reason) == (EXIT_FAILED, 'setup')
    assert "the factory's workspace file" in failed.detail
    assert ['make', 'init'] not in runner.commands()
    assert not (tmp_path / 'work' / 'shibui' / 'CLAUDE.md').exists()


async def test_a_missing_workspace_rules_file_fails_the_setup(tmp_path: Path) -> None:
    """A11, R31, D35: without conf's workspace.md the job fails with `setup` before `make init`, the detail naming the
    file, and nothing is written."""
    code, _, runner = await run(tmp_path, job_spec(), workspace_rules=False, lines=success('x'))
    failed = outcome_of(tmp_path)
    assert (code, failed.reason) == (EXIT_FAILED, 'setup')
    assert failed.detail == repos.missing_workspace_file(tmp_path / 'conf' / 'workspace.md')
    assert ['make', 'init'] not in runner.commands()
    assert not (tmp_path / 'work' / 'shibui' / 'CLAUDE.md').exists()


async def test_a_missing_repos_toml_fails_the_setup(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """D29: without repos.toml in the conf directory."""
    monkeypatch.setattr(repos, 'CONF_DIR', tmp_path / 'empty')
    code, _, runner = await run(tmp_path, job_spec(), lines=success('x'))
    failed = outcome_of(tmp_path)
    line = repos.missing_workspace_file(tmp_path / 'empty' / 'repos.toml')
    assert line is not None
    assert (code, failed.reason, failed.detail) == (EXIT_FAILED, 'setup', line)
    assert [args for args in runner.commands() if args[:2] == ['git', 'clone']] == []


# --- A14: the context repos (R33, D30) ---

# delta's context repos (the fixture's repos.toml), each at a master commit of its own
CONTEXT = ('alpha', 'beta', 'gamma')
COMMITS = {name: str(i) * 40 for i, name in enumerate(CONTEXT, 1)}
REV_PARSE_MASTER = ['git', 'rev-parse', '--verify', '--end-of-options', 'origin/master^{commit}']
SET_PUSH_URL = ['git', 'remote', 'set-url', '--push', 'origin', '/dev/null/context-repo-read-only']


def context_runner() -> FakeRunner:
    runner = FakeRunner()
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
    """A14, R33 and its setup environment (D18), R32; A12, R9, D9, D32; A19, R35: a delta job, with and without
    credentials."""
    tools = {} if credentials else {'tools': {'credentials': False}}
    spec = job_spec(repo='delta', **tools)
    code, _, runner = await run(tmp_path, spec, runner=context_runner(), lines=success(spec['session']['session_id']))
    assert code == EXIT_FINISHED
    own = work(tmp_path) / 'delta'
    expected: list[tuple[list[str], Path | None]] = [
        (['git', 'clone', '--no-checkout', REPO_URLS['delta'], str(own)], None),
        (SPARSE_CHECKOUT, own),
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
    assert rest == [['make', 'init']]
    tokens = (config().github_token, config().gitlab_token)
    for args, env in zip(runner.commands(), runner.envs, strict=True):
        assert env is not None
        with_tokens = args[0] == 'git' or credentials  # R9's git commands always; `make init` only with them (R32)
        assert (env.get('GITHUB_TOKEN'), env.get('GITLAB_TOKEN')) == (tokens if with_tokens else (None, None)), args


async def test_the_context_repos_get_no_setup(tmp_path: Path) -> None:
    """A14, R33, R9, D24."""
    spec = job_spec(repo='delta')
    code, _, runner = await run(tmp_path, spec, runner=context_runner(), lines=success(spec['session']['session_id']))
    assert code == EXIT_FINISHED
    assert [cwd for args, cwd in runner.calls if args[:2] == ['make', 'init']] == [work(tmp_path) / 'delta']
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
    code, _, runner = await run(tmp_path, job_spec(repo='delta'), runner=runner, lines=success('x'))
    failed = outcome_of(tmp_path)
    assert (code, failed.reason) == (EXIT_FAILED, 'setup')
    assert '`local_state` in the clone is a symlink' in failed.detail
    assert [args[-1] for args in runner.commands() if args[:2] == ['git', 'clone']] == [str(work(tmp_path) / 'delta')]


@pytest.mark.parametrize(
    ('failure', 'repo'),
    [
        ('clone by path', 'beta'),
        ('clone by URL', 'gamma'),
        ('no master', 'beta'),
        ('push URL', 'alpha'),
    ],
)
async def test_a_failing_context_setup_fails_the_job(tmp_path: Path, failure: str, repo: str) -> None:
    """A14, R33, R19: each failure in a delta job."""
    runner = context_runner()
    if failure == 'clone by path':
        runner.failing_clones = {str(work(tmp_path) / repo)}
    elif failure == 'clone by URL':
        runner.failing_clones = {REPO_URLS[repo]}
    elif failure == 'no master':
        runner.repo_refs[repo] = {}
    else:
        runner.failing.add('remote')
    code, _, runner = await run(tmp_path, job_spec(repo='delta'), runner=runner, lines=success('x'))
    failed = outcome_of(tmp_path)
    assert (code, failed.reason) == (EXIT_FAILED, 'setup')
    assert f'context repo {repo}: ' in failed.detail
    assert 'gl-secret' not in failed.detail
    assert ['make', 'init'] not in runner.commands()
    assert not (work(tmp_path) / 'CLAUDE.md').exists()  # R9: the workspace file comes after the context repos
    assert not (tmp_path / 'record.json').exists()  # claude never started


async def test_context_json_records_the_context_commits(tmp_path: Path) -> None:
    """A14, R13, R33."""
    spec = job_spec(repo='delta')
    code, s3, _ = await run(tmp_path, spec, runner=context_runner(), lines=success(spec['session']['session_id']))
    assert code == EXIT_FINISHED
    context = json.loads(s3.objects[c.artifact_key(UUID(spec['task_id']), UUID(spec['job_id']), 'context.json')])
    assert list(context['context'].items()) == list(COMMITS.items())


async def test_claude_gets_the_context_repos_in_its_settings(tmp_path: Path) -> None:
    """A14, R14, R33, D30: a delta job."""
    spec = job_spec(repo='delta')
    code, _, _ = await run(tmp_path, spec, runner=context_runner(), lines=success(spec['session']['session_id']))
    assert code == EXIT_FINISHED
    argv = recorded(tmp_path)['argv']
    assert '--add-dir' not in argv
    paths = [str(work(tmp_path) / name) for name in CONTEXT]
    assert settings_of(argv) == {
        'disableAllHooks': True,
        'permissions': {'additionalDirectories': paths, 'deny': [f'Edit(/{path}/**)' for path in paths]},
    }


async def test_the_workspace_file_names_the_context_repos(tmp_path: Path) -> None:
    """A14, R31, R33."""
    spec = job_spec(repo='delta')
    code, _, _ = await run(tmp_path, spec, runner=context_runner(), lines=success(spec['session']['session_id']))
    assert code == EXIT_FINISHED
    w = work(tmp_path)
    line = (
        "- **Context repos, read-only.** Beside the repo, at master's commit when the job started: "
        f'`alpha` (`{w}/alpha`), `beta` (`{w}/beta`), `gamma` (`{w}/gamma`). '
        "Read their code, docs and history; don't change them: edits there are denied and they have no push URL."
    )
    assert (w / 'CLAUDE.md').read_text() == WRITTEN + line + '\n'


# --- A15: the MCP servers' line (R31, R34, D31) ---

CATALOG = {'example-mcp': {'type': 'http', 'url': 'https://mcp.example.com/mcp'}}


def mcp_line(task_id: str) -> str:
    return (
        '- **MCP servers.** This job has `example-mcp`. Start every `user_prompt` you pass to a tool of theirs with '
        f"`factory {task_id[:8]}: `, so the server's logs tell the factory's queries apart."
    )


async def test_the_workspace_file_names_the_mcp_servers(tmp_path: Path) -> None:
    """A15, R31, R34: an alpha job (no context repos) with `example-mcp`."""
    spec = job_spec(tools={'mcp_servers': ['example-mcp'], 'allowed_tools': ['mcp__example-mcp']})
    code, _, _ = await run(tmp_path, spec, catalog=CATALOG, lines=success(spec['session']['session_id']))
    assert code == EXIT_FINISHED
    text = (work(tmp_path) / 'CLAUDE.md').read_text()
    assert text == WRITTEN + mcp_line(spec['task_id']) + '\n'


async def test_the_mcp_line_follows_the_context_line(tmp_path: Path) -> None:
    """A15, R31, R33, R34, D35: a beta job, whose context repo is alpha: the file in R31's order, the image's text, the
    workspace's rules, the context repos' line, then the MCP servers' line."""
    spec = job_spec(repo='beta', tools={'mcp_servers': ['example-mcp']})
    code, _, _ = await run(tmp_path, spec, catalog=CATALOG, lines=success(spec['session']['session_id']))
    assert code == EXIT_FINISHED
    w = work(tmp_path)
    context = (
        "- **Context repos, read-only.** Beside the repo, at master's commit when the job started: "
        f"`alpha` (`{w}/alpha`). Read their code, docs and history; don't change them: edits there are denied and they "
        'have no push URL.'
    )
    own, rules = WORKSPACE_TEXT.rstrip(), WORKSPACE_RULES_TEXT.rstrip()
    expected = own + '\n' + rules + '\n' + context + '\n' + mcp_line(spec['task_id']) + '\n'
    assert (w / 'CLAUDE.md').read_text() == expected


async def test_a_job_without_context_runs_as_before(tmp_path: Path) -> None:
    """A14, R33: alpha, which has no context repos; A19, R35."""
    spec = job_spec()
    code, s3, runner = await run(tmp_path, spec, lines=success(spec['session']['session_id']))
    assert code == EXIT_FINISHED
    own = work(tmp_path) / 'alpha'
    assert runner.calls[:4] == [
        (['git', 'clone', '--no-checkout', REPO_URLS['alpha'], str(own)], None),
        (SPARSE_CHECKOUT, own),
        (REV_PARSE_MASTER, own),
        (['git', 'checkout', '--detach', COMMIT], own),
    ]
    assert [args[:2] for args in runner.commands()[4:]] == [['make', 'init']]
    argv = recorded(tmp_path)['argv']
    assert '--add-dir' not in argv
    assert argv[argv.index('--settings') + 1] == NO_HOOKS_SETTINGS
    assert (work(tmp_path) / 'CLAUDE.md').read_text() == WRITTEN
    context = json.loads(s3.objects[c.artifact_key(UUID(spec['task_id']), UUID(spec['job_id']), 'context.json')])
    assert context['context'] == {}


# --- A28: a job whose spec has `workspace` (R43, D54): its context repos, its settings and its rules ---

WORKSPACE_CONTEXT = {repo['name']: repo['url'] for repo in job_workspace()['context']}


def workspace_runner() -> FakeRunner:
    runner = FakeRunner()
    runner.repo_refs = {name: {'origin/master': str(i) * 40} for i, name in enumerate(WORKSPACE_CONTEXT, 1)}
    return runner


async def test_a_jobs_workspace_gives_its_context_repos_from_their_urls(tmp_path: Path) -> None:
    """A28, R43, R33, R13, R14: the field's context repos, which repos.toml doesn't have, in its order, each cloned from
    its URL at its path, at master, without a push URL; context.json's commits and the settings from their names."""
    spec = job_spec(repo='web-app', workspace=job_workspace())
    runner = workspace_runner()
    code, s3, runner = await run(tmp_path, spec, runner=runner, lines=success(spec['session']['session_id']))
    assert code == EXIT_FINISHED
    own = work(tmp_path) / 'web-app'
    expected: list[tuple[list[str], Path | None]] = [
        (['git', 'clone', '--no-checkout', job_workspace()['url'], str(own)], None),
        (SPARSE_CHECKOUT, own),
        (REV_PARSE_MASTER, own),
        (['git', 'checkout', '--detach', COMMIT], own),
    ]
    for name, url in WORKSPACE_CONTEXT.items():
        path = work(tmp_path) / name
        expected += [
            (['git', 'clone', '--no-checkout', url, str(path)], None),
            (REV_PARSE_MASTER, path),
            (['git', 'checkout', '--detach', runner.repo_refs[name]['origin/master']], path),
            (SET_PUSH_URL, path),
        ]
    assert runner.calls[: len(expected)] == expected
    context = json.loads(s3.objects[c.artifact_key(UUID(spec['task_id']), UUID(spec['job_id']), 'context.json')])
    assert context['context'] == {name: refs['origin/master'] for name, refs in runner.repo_refs.items()}
    paths = [str(work(tmp_path) / name) for name in WORKSPACE_CONTEXT]
    assert settings_of(recorded(tmp_path)['argv']) == {
        'disableAllHooks': True,
        'permissions': {'additionalDirectories': paths, 'deny': [f'Edit(/{path}/**)' for path in paths]},
    }


async def test_a_failing_context_clone_of_a_jobs_workspace_names_the_repo(tmp_path: Path) -> None:
    """A28, R43, R33, R19: as for a context repo of the map."""
    runner = workspace_runner()
    runner.failing_clones = {WORKSPACE_CONTEXT['style-guide']}
    code, _, _ = await run(tmp_path, job_spec(repo='web-app', workspace=job_workspace()), runner=runner)
    failed = outcome_of(tmp_path)
    assert (code, failed.reason) == (EXIT_FAILED, 'setup')
    assert failed.detail.startswith('context repo style-guide: ')
    assert 'gl-secret' not in failed.detail


async def test_a_jobs_workspace_gives_the_workspace_file_its_rules(tmp_path: Path) -> None:
    """A28, R43, R31: the field's rules in place of conf's workspace.md, their trailing white space cut and one newline
    added, then the context repos' line."""
    spec = job_spec(repo='web-app', workspace=job_workspace())
    code, _, _ = await run(tmp_path, spec, runner=workspace_runner(), lines=success(spec['session']['session_id']))
    assert code == EXIT_FINISHED
    w = work(tmp_path)
    context = (
        "- **Context repos, read-only.** Beside the repo, at master's commit when the job started: "
        f"`shared-lib` (`{w}/shared-lib`), `style-guide` (`{w}/style-guide`). Read their code, docs and history; don't "
        'change them: edits there are denied and they have no push URL.'
    )
    rules = "- **A workspace's rule.** From the job's spec,\n  not from conf's workspace.md."
    assert (w / 'CLAUDE.md').read_text() == WORKSPACE_TEXT.rstrip() + '\n' + rules + '\n' + context + '\n'


@pytest.mark.parametrize('rules', ['', '\n  \n'], ids=['empty', 'blank'])
async def test_a_jobs_workspace_without_rules_gives_what_an_empty_file_gave(tmp_path: Path, rules: str) -> None:
    """A28, R43, R31: an empty `rules`, the image's text and an empty line, as an empty workspace.md gave."""
    spec = job_spec(repo='web-app', workspace=job_workspace(context=[], rules=rules))
    code, _, _ = await run(tmp_path, spec, lines=success(spec['session']['session_id']))
    assert code == EXIT_FINISHED
    assert (work(tmp_path) / 'CLAUDE.md').read_text() == WORKSPACE_TEXT.rstrip() + '\n\n'
