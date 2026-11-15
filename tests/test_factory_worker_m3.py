"""The worker's M3 part (docs/specs/worker.md): the cancel (A10, R30), the workspace rules (A11, R31, R10), a job
without credentials (A12, R32, R9's full clone), and the image's files and no plugin (R23, A13)."""

from __future__ import annotations

import asyncio
import gc
import json
import re
import subprocess
import time
from datetime import UTC
from datetime import datetime
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock
from unittest.mock import MagicMock
from uuid import UUID
from uuid import uuid4

import aiormq
import pytest
from aio_pika.robust_channel import RobustChannel

from shibui_runtime.factory import contracts as c
from shibui_runtime.factory.playbooks import PLAYBOOKS_DIR
from shibui_runtime.factory.worker import repo as repo_module
from shibui_runtime.factory.worker.broker import AmqpBroker
from shibui_runtime.factory.worker.job import EXIT_FAILED
from shibui_runtime.factory.worker.job import EXIT_FINISHED
from shibui_runtime.factory.worker.repo import REPO_URLS
from shibui_runtime.factory.worker.repo import WORKSPACE_FILE
from shibui_runtime.factory.worker.repo import CmdResult
from shibui_runtime.factory.worker.repo import Runner
from shibui_runtime.factory.worker.repo import SetupError
from shibui_runtime.factory.worker.repo import check_no_git_token
from shibui_runtime.factory.worker.repo import clone_repo
from shibui_runtime.factory.worker.repo import configure_git
from tests.factory_fakes import ENV
from tests.factory_fakes import WORKSPACE_TEXT
from tests.factory_fakes import FakeBroker
from tests.factory_fakes import FakeRunner
from tests.factory_fakes import ended
from tests.factory_fakes import init_event
from tests.factory_fakes import job_spec
from tests.factory_fakes import kill_if_alive
from tests.factory_fakes import result_event
from tests.test_factory_worker_job import final
from tests.test_factory_worker_job import run
from tests.test_factory_worker_job import success
from tests.test_factory_worker_repo import GIT_ENV
from tests.test_factory_worker_repo import TOKENS
from tests.test_factory_worker_repo import GlobalGit
from tests.test_factory_worker_repo import commit
from tests.test_factory_worker_repo import git

ROOT = Path(__file__).resolve().parents[1]
SHA = 'a' * 40
NOW = datetime(2026, 11, 3, 9, 0, tzinfo=UTC)


def status(task_id: str | UUID, state: c.TaskState, seq: int = 3) -> c.TaskStatus:
    return c.TaskStatus(task_id=UUID(str(task_id)), seq=seq, sent_at=NOW, state=state)


async def until(check: Any, within_s: float = 10.0) -> None:
    deadline = time.monotonic() + within_s
    while not check():
        assert time.monotonic() < deadline, 'timed out waiting'
        await asyncio.sleep(0.02)


# --- A10: the cancel (R30) ---


async def test_the_status_queue_is_bound_before_started(tmp_path: Path) -> None:
    spec = job_spec()
    broker = FakeBroker()
    code, broker, _, _ = await run(tmp_path, spec, broker=broker, lines=success(spec['session']['session_id']))
    assert code == EXIT_FINISHED
    assert broker.log.index('watch') < broker.log.index('confirmed started')
    assert [task for task, _ in broker.watchers] == [UUID(spec['task_id'])]


async def test_a_watch_that_fails_leaves_the_job_running(tmp_path: Path) -> None:
    """R30: a failure to declare or bind is logged, and the job runs to its end, as one whose cancel was missed."""
    spec = job_spec()
    broker = FakeBroker()
    broker.watch_fails = True
    code, broker, _, _ = await run(tmp_path, spec, broker=broker, lines=success(spec['session']['session_id']))
    assert code == EXIT_FINISHED
    assert broker.log[:3] == ['get', 'watch failed', 'confirmed started']


async def test_a_cancel_during_the_setup_kills_it_and_claude_never_starts(tmp_path: Path) -> None:
    spec = job_spec()
    broker = FakeBroker()
    runner = FakeRunner()
    runner.make_delay_s = 30
    started = time.monotonic()
    worker = asyncio.create_task(run(tmp_path, spec, broker=broker, runner=runner, lines=success('x')))
    await until(lambda: ['make', 'init'] in runner.commands())
    broker.deliver_status(status(spec['task_id'], 'cancelled'))
    code, broker, s3, _ = await worker
    assert time.monotonic() - started < 10
    assert code == EXIT_FAILED
    failed = final(broker)
    assert (failed.reason, failed.session_id) == ('cancelled', None)
    assert 'during the preparation' in failed.detail
    assert not (tmp_path / 'record.json').exists()  # claude never started
    assert c.artifact_key(UUID(spec['task_id']), UUID(spec['job_id']), 'context.json') in s3.objects


async def test_the_runner_kills_its_process_group_when_cancelled(tmp_path: Path) -> None:
    """R30 with D19's runner: the setup command that runs is killed with what it started."""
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


async def test_a_cancel_during_the_run_stops_it_as_at_the_limit(tmp_path: Path) -> None:
    spec = job_spec(limits={'timeout_s': 60})
    session = spec['session']['session_id']
    broker = FakeBroker()
    started = time.monotonic()
    worker = asyncio.create_task(
        run(
            tmp_path,
            spec,
            broker=broker,
            lines=[init_event(session)],
            sleep_s=30,
            on_stop=[result_event(session, 'error_during_execution')],
            stop_exit_code=0,
        )
    )
    await until(lambda: (tmp_path / 'record.json').exists())
    await asyncio.sleep(0.2)
    broker.deliver_status(status(spec['task_id'], 'cancelled'))
    code, broker, s3, _ = await worker
    assert time.monotonic() - started < 15
    assert code == EXIT_FAILED
    failed = final(broker)
    assert failed.reason == 'cancelled'
    assert "stopped on the task's cancel" in failed.detail
    assert failed.session_id == UUID(session)  # its transcript was written and uploaded
    assert c.session_key(UUID(session)) in s3.objects
    signals = (tmp_path / 'record.json.signals').read_text().split()
    assert signals[0] == '2'  # SIGINT first (R18)


async def test_a_success_before_the_stop_stays_finished(tmp_path: Path) -> None:
    spec = job_spec()
    session = spec['session']['session_id']
    broker = FakeBroker()
    worker = asyncio.create_task(run(tmp_path, spec, broker=broker, lines=success(session), sleep_s=30))
    await until(lambda: (tmp_path / 'record.json').exists())
    await asyncio.sleep(0.3)
    broker.deliver_status(status(spec['task_id'], 'cancelled'))
    code, broker, _, _ = await worker
    assert code == EXIT_FINISHED
    assert isinstance(final(broker), c.JobFinished)


async def test_other_states_and_invalid_events_change_nothing(tmp_path: Path) -> None:
    spec = job_spec()
    session = spec['session']['session_id']
    broker = FakeBroker()
    worker = asyncio.create_task(run(tmp_path, spec, broker=broker, lines=[init_event(session)], sleep_s=1.5))
    await until(lambda: (tmp_path / 'record.json').exists())
    broker.deliver_status(status(spec['task_id'], 'running'))
    broker.deliver_status(status(spec['task_id'], 'waiting'))
    broker.deliver_status(status(uuid4(), 'cancelled'))  # another task's
    broker.deliver_status(b'{"kind": "task_status", "state": "cancelled"}')  # doesn't validate
    broker.deliver_status(b'not json')
    code, broker, _, _ = await worker
    failed = final(broker)
    assert (code, failed.reason) == (EXIT_FAILED, 'claude_error')  # no result event: not a cancel
    assert not (tmp_path / 'record.json.signals').exists()


async def test_the_status_queue_is_declared_bound_and_consumed_again_after_a_reconnect() -> None:
    """R30, D23: an exclusive, auto-delete queue of the worker's own name, bound to the task's status key; aio-pika's
    robust channel declares, binds and consumes it again once the connection is back (after a garbage collection, as
    a long outage would)."""
    underlay = MagicMock()
    underlay.basic_qos = AsyncMock()
    underlay.queue_declare = AsyncMock(side_effect=lambda queue, **_: aiormq.spec.Queue.DeclareOk(queue=queue))
    underlay.queue_bind = AsyncMock(return_value=aiormq.spec.Queue.BindOk())
    underlay.basic_consume = AsyncMock(return_value=aiormq.spec.Basic.ConsumeOk(consumer_tag='ctag'))
    channel = RobustChannel(MagicMock(spec=[]))
    channel.ready = AsyncMock()  # type: ignore[method-assign]
    channel.get_underlay_channel = AsyncMock(return_value=underlay)  # type: ignore[method-assign]
    broker = AmqpBroker(MagicMock(), 'default')
    broker._event_channel = channel
    task_id, job_id = uuid4(), uuid4()
    bodies: list[bytes] = []
    await broker.watch_task(task_id, job_id, bodies.append)
    gc.collect()
    await channel._on_open()  # what aio-pika runs on the channel once the connection is back
    declared = [call.kwargs for call in underlay.queue_declare.await_args_list]
    assert len(declared) == 2
    assert declared[0] == declared[1]
    assert re.fullmatch(rf'factory\.worker\.{str(job_id)[:8]}\.[0-9a-f]{{8}}', declared[0]['queue'])
    assert (declared[0]['exclusive'], declared[0]['auto_delete'], declared[0]['durable']) == (True, True, False)
    bound = [call.kwargs for call in underlay.queue_bind.await_args_list]
    assert [(b['exchange'], b['routing_key']) for b in bound] == [(c.EVENTS_EXCHANGE, c.task_status_key(task_id))] * 2
    assert [call.kwargs['queue'] for call in underlay.basic_consume.await_args_list] == [declared[0]['queue']] * 2


# --- A11: the workspace rules (R31, R10) ---

SHARED = '# Shared rules\n\nShowcase queries: $5-10B.\n'


def workspace_spec(**overrides: Any) -> dict[str, Any]:
    return job_spec(workspace={'commit': SHA, 'path': 'rules/SHARED.md'}, **overrides)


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
    spec = job_spec()
    code, _, _, runner = await run(tmp_path, spec, lines=success(spec['session']['session_id']))
    assert code == EXIT_FINISHED
    assert [args for args in runner.commands() if args[:2] == ['git', 'clone']] == [
        [
            'git',
            'clone',
            '--filter=blob:none',
            '--no-checkout',
            REPO_URLS['runtime'],
            str(tmp_path / 'work' / 'shibui' / 'runtime'),
        ]
    ]
    assert not (tmp_path / 'work' / 'shibui' / 'CLAUDE.md').exists()


# --- A12: a job without credentials (R32) ---

GUARD = ['git', 'config', '--global', '--list']  # R32's guard


async def test_a_job_without_credentials(tmp_path: Path) -> None:
    """A12, R32, R9, D32."""
    spec = workspace_spec(tools={'credentials': False})
    runner = FakeRunner(files={f'{SHA}:rules/SHARED.md': SHARED})
    code, _, s3, runner = await run(tmp_path, spec, runner=runner, lines=success(spec['session']['session_id']))
    assert code == EXIT_FINISHED
    # A12, R31: the workspace file as with the credentials, the factory's file and then the shared text
    assert (tmp_path / 'work' / 'shibui' / 'CLAUDE.md').read_text() == WORKSPACE_TEXT.rstrip() + '\n\n' + SHARED
    commands = runner.commands()
    clone = commands[0]
    assert clone[:3] == ['git', 'clone', '--no-checkout']  # a full clone: no --filter
    assert '--filter=blob:none' not in clone
    assert commands.count(GUARD) == 1
    show = commands.index(['git', 'show', f'{SHA}:rules/SHARED.md'])
    assert commands.index(GUARD) == show + 1
    assert commands.index(['make', 'init']) == show + 2
    for args, env in zip(runner.commands(), runner.envs, strict=True):
        if args == ['make', 'init']:
            assert env is not None
            assert 'GITHUB_TOKEN' not in env
            assert 'GITLAB_TOKEN' not in env
        elif args != GUARD:  # R9: every git command of the setup gets both tokens
            assert env is not None
            assert (env['GITHUB_TOKEN'], env['GITLAB_TOKEN']) == (ENV['GITHUB_TOKEN'], ENV['GITLAB_TOKEN'])
        if args != GUARD:  # D18: no setup command gets the OAuth token, R31's clone and `git show` included
            assert env is not None
            assert 'CLAUDE_CODE_OAUTH_TOKEN' not in env
    claude_env = json.loads((tmp_path / 'record.json').read_text())['env']
    assert 'GITHUB_TOKEN' not in claude_env
    assert 'GITLAB_TOKEN' not in claude_env
    assert claude_env['CLAUDE_CODE_OAUTH_TOKEN'] == ENV['CLAUDE_CODE_OAUTH_TOKEN']  # R15
    context = json.loads(s3.objects[c.artifact_key(UUID(spec['task_id']), UUID(spec['job_id']), 'context.json')])
    assert context['credentials'] is False


async def test_by_default_the_clone_is_partial_and_the_tokens_stay(tmp_path: Path) -> None:
    """A12, R32."""
    spec = job_spec()
    code, _, _, runner = await run(tmp_path, spec, lines=success(spec['session']['session_id']))
    assert code == EXIT_FINISHED
    assert runner.commands()[0][:3] == ['git', 'clone', '--filter=blob:none']
    assert not [args for args in runner.commands() if args[:2] == ['git', 'config']]
    claude_env = json.loads((tmp_path / 'record.json').read_text())['env']
    assert (claude_env['GITHUB_TOKEN'], claude_env['GITLAB_TOKEN']) == (ENV['GITHUB_TOKEN'], ENV['GITLAB_TOKEN'])


@pytest.mark.parametrize(
    ('answer', 'error'),
    [
        (
            CmdResult(0, 'url.https://oauth2:gl-secret@gitlab.com/.insteadof=https://gitlab.com/\n', ''),
            'checking the global git config: a token is in it',
        ),
        (
            CmdResult(0, 'user.name=Claude\n', 'warning: bad config line 3 in file: gh-secret\n'),
            'checking the global git config: a token is in it',
        ),
        (
            CmdResult(2, '', 'error: could not read gl-secret'),
            'checking the global git config: `git config --global --list` exited 2: error: could not read ***',
        ),
    ],
    ids=['a token in the answer', 'a token on stderr', 'the command fails'],
)
async def test_a_token_in_the_global_git_config_fails_the_setup(tmp_path: Path, answer: CmdResult, error: str) -> None:
    """A12, R32."""

    class Guarded(FakeRunner):
        async def __call__(self, args, *, cwd=None, env=None, timeout_s=0):  # type: ignore[no-untyped-def]
            result = await super().__call__(args, cwd=cwd, env=env, timeout_s=timeout_s)
            return answer if list(args) == GUARD else result

    spec = job_spec(tools={'credentials': False})
    code, broker, _, runner = await run(tmp_path, spec, runner=Guarded(), lines=success('x'))
    failed = final(broker)
    assert (code, failed.reason) == (EXIT_FAILED, 'setup')
    assert failed.detail == error
    assert ['make', 'init'] not in runner.commands()


async def test_the_guard_against_real_git(tmp_path: Path) -> None:
    """A12, R32, R4."""
    config = tmp_path / 'gitconfig'
    await configure_git(GlobalGit(config), *TOKENS.values())
    await check_no_git_token(GlobalGit(config), *TOKENS.values())
    git(
        tmp_path,
        'config',
        '--file',
        str(config),
        'url.https://x:gh-token-1@github.com/.insteadOf',
        'https://github.com/',
    )
    with pytest.raises(SetupError) as error:
        await check_no_git_token(GlobalGit(config), *TOKENS.values())
    assert str(error.value) == 'checking the global git config: a token is in it'


async def test_a_full_clone_diffs_without_its_remote(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A12, R9: a blob-less clone fetches older blobs from its remote for a diff; once the remote is gone (the review
    job has no credentials), only a full clone can diff against an older commit."""
    origin = tmp_path / 'origin'
    origin.mkdir()
    git(origin, 'init', '-q', '-b', 'master')
    base = commit(origin, 'f.txt')
    (origin / 'f.txt').write_text('changed')
    git(origin, 'commit', '-q', '-am', 'change')
    bare = tmp_path / 'origin.git'
    git(tmp_path, 'clone', '-q', '--bare', str(origin), str(bare))
    git(bare, 'config', 'uploadpack.allowFilter', 'true')

    class Local(Runner):
        async def __call__(self, args, *, cwd=None, env=None, timeout_s=60):  # type: ignore[no-untyped-def]
            return await super().__call__(args, cwd=cwd, env=GIT_ENV, timeout_s=timeout_s)

    monkeypatch.setitem(REPO_URLS, 'runtime', f'file://{bare}')
    full, _ = await clone_repo(Local(), 'runtime', 'master', work_root=tmp_path / 'full', full=True)
    partial, _ = await clone_repo(Local(), 'runtime', 'master', work_root=tmp_path / 'partial')
    bare.rename(tmp_path / 'gone.git')

    def diff(path: Path) -> subprocess.CompletedProcess[str]:
        git(path, 'reset', '-q', '--soft', base)
        return subprocess.run(
            ['git', 'diff', '--cached', '--stat'],  # noqa: S607
            cwd=path,
            env=GIT_ENV,
            capture_output=True,
            text=True,
            check=False,
        )

    assert diff(full).returncode == 0
    assert 'f.txt | 2 +-' in diff(full).stdout
    assert diff(partial).returncode != 0  # the check of Nov 3 2026: `could not fetch … from promisor remote`


# --- R9, D24: `local_state/` in every clone ---


@pytest.mark.parametrize('credentials', [True, False], ids=['credentials', 'no credentials'])
@pytest.mark.parametrize('workspace', [True, False], ids=['workspace', 'no workspace'])
async def test_every_setup_path_creates_local_state_before_make_init(
    tmp_path: Path, credentials: bool, workspace: bool
) -> None:
    """R9, D24: with and without credentials (R32's full clone), with and without `workspace` (R31), the clone has an
    empty `local_state/` when `make init` runs, and no setup command was added for it."""
    tools = {} if credentials else {'tools': {'credentials': False}}
    spec = workspace_spec(**tools) if workspace else job_spec(**tools)
    runner = FakeRunner(files={f'{SHA}:rules/SHARED.md': SHARED})
    code, _, _, runner = await run(tmp_path, spec, runner=runner, lines=success(spec['session']['session_id']))
    assert code == EXIT_FINISHED
    local_state = tmp_path / 'work' / 'shibui' / 'runtime' / 'local_state'
    assert local_state.is_dir()
    assert not local_state.is_symlink()
    assert runner.local_state_at_init == [True]
    assert not [args for args in runner.commands() if 'local_state' in ' '.join(args)]


@pytest.mark.parametrize('found', ['file', 'symlink'])
async def test_a_local_state_that_is_no_directory_fails_the_job(tmp_path: Path, found: str) -> None:
    """R9, D24: a file, or a symlink to a directory outside the clone, at `local_state` fails the job with `setup`, and
    `make init` doesn't run."""
    outside = tmp_path / 'outside'
    outside.mkdir()
    runner = FakeRunner()
    if found == 'file':
        runner.checkout_files = {'local_state': 'a file'}
    else:
        runner.checkout_links = {'local_state': str(outside)}
    code, broker, _, runner = await run(tmp_path, job_spec(), runner=runner, lines=success('x'))
    failed = final(broker)
    assert (code, failed.reason) == (EXIT_FAILED, 'setup')
    assert '`local_state` in the clone is' in failed.detail
    assert ['make', 'init'] not in runner.commands()
    assert list(outside.iterdir()) == []


# --- R23: the image holds the playbooks and the workspace file ---


def test_the_image_holds_the_playbooks_and_the_workspace_file() -> None:
    """R23, R31, D27."""
    dockerfile = (ROOT / 'Dockerfile').read_text()
    assert f'COPY --chown=richter:richter playbooks {PLAYBOOKS_DIR}\n' in dockerfile
    assert f'COPY --chown=richter:richter docker/workspace.md {WORKSPACE_FILE}\n' in dockerfile
    allowed = (ROOT / '.dockerignore').read_text().splitlines()
    assert '!playbooks' in allowed
    assert '!docker' in allowed
    assert (ROOT / 'docker' / 'workspace.md').is_file()
    text = (ROOT / 'docker' / 'workspace.md').read_text()
    for point in ('fresh clone', 'local_state/', '.local/', 'No memory', 'schema', 'proposal'):
        assert point in text
    assert 'The worker creates an empty `local_state/` in the clone' in ' '.join(text.split())  # R9, D24
    flat = ' '.join(text.split())
    # R31, R33: "this file" is the image's part, which the context repos' line follows, before the shared rules
    clause = 'no other repo of the workspace is there but the context repos named at the end of this file, when the job'
    assert f'{clause} has any.' in flat
    for sentence in (
        '- **Build the least that meets the spec.**',
        "No behaviour the spec doesn't ask for.",
        'Remove or narrow code before adding any.',
        'When a requirement can be met by not doing something (staying silent, refusing), do that.',
    ):
        assert flat.count(sentence) == 1, sentence


def test_the_image_installs_no_plugin() -> None:
    """A13, R23, D26."""
    dockerfile = (ROOT / 'Dockerfile').read_text()
    assert 'claude plugin install' not in dockerfile
    added = re.findall(r'claude plugin marketplace add (\S+)', dockerfile)
    assert added == ['anthropics/claude-plugins-official', 'anthropics/knowledge-work-plugins']
    assert 'shibui-workflow' not in dockerfile


def test_the_image_installs_the_locked_dependencies() -> None:
    """A13, R23, D28: the dependencies at uv.lock's versions, exported with their hashes, then the package without its
    own; no install from pyproject.toml alone, and no uv cache in the layer."""
    dockerfile = (ROOT / 'Dockerfile').read_text().replace('\\\n', ' ')
    assert 'COPY --chown=richter:richter pyproject.toml README.md uv.lock /tmp/runtime-pkg/\n' in dockerfile
    calls = [call.strip() for call in re.findall(r'\buv (?:export|pip install)\b[^&\n]*', dockerfile)]
    [export] = [call.split() for call in calls if call.startswith('uv export')]
    for flag in ('--frozen', '--no-dev', '--no-emit-project'):
        assert flag in export, flag
    assert export[export.index('-o') + 1] == '/tmp/runtime-pkg/requirements.txt'
    assert '--no-hashes' not in export
    installs = [call for call in calls if call.startswith('uv pip install')]
    assert len(installs) == 2
    assert installs[0].endswith('-r /tmp/runtime-pkg/requirements.txt')
    assert installs[1].endswith('--no-deps /tmp/runtime-pkg/')
    for call in calls:
        assert '--no-cache' in call.split(), call
    assert '!uv.lock' in (ROOT / '.dockerignore').read_text().splitlines()


def test_the_workspace_repo_is_in_the_map() -> None:
    assert repo_module.WORKSPACE_REPO in REPO_URLS
