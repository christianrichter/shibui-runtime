"""Stand-ins for RabbitMQ, S3, git and `claude` in the factory worker's tests (worker A1 to A18): no network. Also the
helpers the worker's test modules share: one worker run (`run`, from M9 also through `run_worker`, which installs the
SIGTERM's handler), a real SIGTERM to it (`sigterm`, worker A26), real git in a temporary repo, the fixture workspace's
repos.toml read apart from the loader. And the orchestrator's Kubernetes client and RabbitMQ's management API
(orchestrator A16 to A18)."""

from __future__ import annotations

import asyncio
import contextlib
import dataclasses
import io
import json
import os
import signal
import stat
import subprocess
import sys
import threading
import time
import tomllib
from collections.abc import Callable
from collections.abc import Mapping
from collections.abc import Sequence
from datetime import UTC
from datetime import datetime
from pathlib import Path
from typing import Any
from uuid import UUID
from uuid import uuid4

import httpx
import pytest
from botocore.exceptions import ClientError
from pydantic import BaseModel

from shibui_runtime.factory import contracts as c
from shibui_runtime.factory.management import ManagementClient
from shibui_runtime.factory.orchestrator.core import JobRefusedError
from shibui_runtime.factory.orchestrator.k8s import factory_job
from shibui_runtime.factory.proc import CmdResult
from shibui_runtime.factory.proc import Runner
from shibui_runtime.factory.redact import Redactor
from shibui_runtime.factory.storage import Storage
from shibui_runtime.factory.worker import job as job_module
from shibui_runtime.factory.worker.config import Config
from shibui_runtime.factory.worker.job import Paths
from shibui_runtime.factory.worker.job import Worker
from shibui_runtime.factory.worker.main import run_worker

NOW = datetime(2026, 11, 2, 9, 0, tzinfo=UTC)
COMMIT = '3e1f2a9c0d4b5e6f708192a3b4c5d6e7f8091a2b'
RESULT_SCHEMA = {
    'type': 'object',
    'properties': {'code_word': {'type': 'string'}},
    'required': ['code_word'],
    'additionalProperties': False,
}
FIXTURES = Path(__file__).parent / 'fixtures' / 'factory'
# the image's file, in the tests; its trailing blank line is the worker's to strip (R31)
WORKSPACE_TEXT = "# The factory's workspace\n\nA fresh clone, in a container.\n\n"
# the workspace's rules, the fixture workspace's file, which follows the image's (worker R31, D35); its trailing blank
# line is the worker's to strip too
WORKSPACE_RULES_TEXT = (FIXTURES / 'conf' / 'workspace.md').read_text()
# long enough that a cut through it leaves a recognisable part (R19's redaction before the cut)
LONG_TOKEN = 'glpat-ABCDEFGHIJKLMNOP'  # noqa: S105 (a fake)
NO_SECRETS = Redactor(())  # for the calls whose test isn't about the redaction
# R14's `--settings` value of a job without effort and without context repos (D14)
NO_HOOKS_SETTINGS = json.dumps({'disableAllHooks': True})
# R35's command in the job's clone, written out apart from the code (D37's and D38's patterns, in order)
SPARSE_CHECKOUT = [
    'git',
    'sparse-checkout',
    'set',
    '--no-cone',
    '/*',
    '!/.mcp.json',
    '!**/.claude',
    '**/.claude/rules',
    '**/.claude/CLAUDE.md',
    '!**/.claude/*/**/.claude/rules',
    '!**/.claude/*/**/.claude/CLAUDE.md',
]


def job_spec(**overrides: Any) -> dict[str, Any]:
    spec: dict[str, Any] = {
        'job_id': str(uuid4()),
        'task_id': str(uuid4()),
        'attempt': 1,
        'repo': 'alpha',
        'ref': 'master',
        'session': {'mode': 'new', 'session_id': str(uuid4())},
        'prompt': 'Read note.txt and report the code word.',
        'result_schema': RESULT_SCHEMA,
        'limits': {'timeout_s': 60},
        'created_at': NOW.isoformat(),
    }
    spec.update(overrides)
    return spec


def make_job(**overrides: Any) -> c.ClaudeJob:
    return c.ClaudeJob.model_validate(job_spec(**overrides))


JOB_FILE = '/opt/factory/job/job.json'  # where the operator mounts a worker's job file (operator R9)


def config(**overrides: Any) -> Config:
    values: dict[str, Any] = {
        'amqp_url': 'amqp://test/',
        'job_file': JOB_FILE,
        'bucket': 'factory-test',
        'region': 'eu-central-1',
        'github_token': 'gh-secret',
        'gitlab_token': 'gl-secret',
        'credential': ('CLAUDE_CODE_OAUTH_TOKEN', 'oauth-secret'),
        'heartbeat_s': 60,
        'stop_grace_s': 1,
        'worker_name': 'factory-worker-test',
        'git_name': 'Claude',
        'git_email': 'claude@localhost',
        'result_dir': None,  # worker R39: no handover unless a test gives the directory
    }
    values.update(overrides)
    return Config(**values)


ENV = {
    'AMQP_URL': 'amqp://test/',
    'FACTORY_JOB_FILE': JOB_FILE,
    'FACTORY_S3_BUCKET': 'factory-test',
    'GITHUB_TOKEN': 'gh-secret',
    'GITLAB_TOKEN': 'gl-secret',
    'CLAUDE_CODE_OAUTH_TOKEN': 'oauth-secret',
}


# --- RabbitMQ ---


class FakeBroker:
    """Records the watch of the task's status events in `log`, and the job's events in `events`, in order."""

    def __init__(self) -> None:
        self.log: list[str] = []
        self.events: list[tuple[str, BaseModel]] = []
        self.closed = False
        self.watchers: list[tuple[UUID, Callable[[bytes], None]]] = []  # R30: the task's status events
        self.watch_fails = False

    async def publish_event(self, event: BaseModel, routing_key: str) -> None:
        self.events.append((routing_key, event))

    async def watch_task(self, task_id: UUID, job_id: UUID, on_event: Callable[[bytes], None]) -> None:
        if self.watch_fails:
            self.log.append('watch failed')
            raise ConnectionError('the broker went away')
        self.log.append('watch')
        self.watchers.append((task_id, on_event))

    def deliver_status(self, body: bytes | BaseModel) -> None:
        """A status event on the task's routing key, to every watcher of its task (contracts R4)."""
        raw = body.model_dump_json().encode() if isinstance(body, BaseModel) else body
        for _, on_event in self.watchers:
            on_event(raw)

    async def close(self) -> None:
        self.closed = True


# --- S3 ---


class FakeS3Error(ClientError):
    """What boto3's client raises for an S3 error answer (clients D11: the restore wraps ClientError), with a short
    text."""

    def __init__(self, code: str) -> None:
        super().__init__({'Error': {'Code': code}}, 'FakeS3')
        self.code = code

    def __str__(self) -> str:
        return f'An error occurred ({self.code})'


class FakeS3:
    """The boto3 S3 client calls the worker and the API make, over a dict of keys."""

    def __init__(self, objects: Mapping[str, bytes] | None = None) -> None:
        self.objects: dict[str, bytes] = dict(objects or {})
        self.head_fails = False
        self.list_fails = False  # every listing fails with a 500
        self.failing_uploads: set[str] = set()
        self.failing_downloads: set[str] = set()  # keys whose download fails with a 500
        self.failing_gets: dict[str, int] = {}  # a key's next gets that fail with a 500, counted down
        self.held_gets: threading.Event | None = None  # when set, every get waits for it (at most 10 s)
        self.put_threads: list[int] = []  # the thread of each put_object (inputs R6: never the event loop's)
        self.calls: list[tuple[str, ...]] = []

    def head_bucket(self, Bucket: str) -> dict:  # noqa: N803 (boto3's names)
        self.calls.append(('head_bucket', Bucket))
        if self.head_fails:
            raise FakeS3Error('403')
        return {}

    def get_object(self, Bucket: str, Key: str) -> dict:  # noqa: N803
        self.calls.append(('get_object', Key))
        if self.held_gets is not None:
            self.held_gets.wait(10)
        if self.failing_gets.get(Key):
            self.failing_gets[Key] -= 1
            raise FakeS3Error('500')
        if Key not in self.objects:
            raise FakeS3Error('NoSuchKey')
        return {'Body': io.BytesIO(self.objects[Key])}

    def download_file(self, bucket: str, key: str, filename: str) -> None:
        self.calls.append(('download_file', key, filename))
        if key in self.failing_downloads:
            raise FakeS3Error('500')
        if key not in self.objects:
            raise FakeS3Error('404')
        Path(filename).write_bytes(self.objects[key])

    def list_objects_v2(self, Bucket: str, Prefix: str, ContinuationToken: str | None = None) -> dict:  # noqa: N803
        self.calls.append(('list_objects_v2', Prefix))
        if self.list_fails:
            raise FakeS3Error('500')
        keys = sorted(k for k in self.objects if k.startswith(Prefix))
        return {'Contents': [{'Key': k, 'Size': len(self.objects[k])} for k in keys], 'IsTruncated': False}

    def upload_file(self, filename: str, bucket: str, key: str) -> None:
        self.calls.append(('upload_file', filename, key))
        if key in self.failing_uploads:
            raise FakeS3Error('500')
        self.objects[key] = Path(filename).read_bytes()

    def put_object(self, Bucket: str, Key: str, Body: bytes) -> dict:  # noqa: N803
        self.calls.append(('put_object', Key))
        self.put_threads.append(threading.get_ident())
        if Key in self.failing_uploads:
            raise FakeS3Error('500')
        self.objects[Key] = bytes(Body)
        return {}

    def uploaded(self) -> list[str]:
        return [call[2] for call in self.calls if call[0] == 'upload_file']


# --- git, make and `claude --version` ---


class FakeRunner:
    """Answers setup commands like a working git and make; `refs` maps a rev-parse candidate to its commit."""

    def __init__(
        self,
        refs: Mapping[str, str] | None = None,
        delay_s: float = 0.0,
    ) -> None:
        self.refs = dict(refs if refs is not None else {'origin/master': COMMIT})
        self.delay_s = delay_s
        self.make_delay_s = 0.0  # a `make init` that takes this long (R30's cancel during the setup)
        self.calls: list[tuple[list[str], Path | None]] = []
        self.envs: list[Mapping[str, str] | None] = []  # each call's env, in the order of `calls`
        self.failing: set[str] = set()  # e.g. {'clone', 'make', 'config', 'remote'}
        self.failing_clones: set[str] = set()  # a `git clone` whose URL or target path is in it fails (worker R33)
        # rev-parse answers of a clone by its directory's name (a context repo's own commit, R33); others use `refs`
        self.repo_refs: dict[str, dict[str, str]] = {}
        self.log: list[str] | None = None  # a shared log, to order setup against broker actions
        # opt-in, empty by default: what `git checkout` leaves in the clone (the fake clone is a fresh directory, so a
        # test can't place anything there before), a file by its relative path and text, or a symlink by its target
        self.checkout_files: dict[str, str] = {}
        self.checkout_links: dict[str, str] = {}
        # at each `make init`: whether `<cwd>/local_state` was a directory, not a symlink (worker R9, D24)
        self.local_state_at_init: list[bool] = []
        self.at_make_init: Callable[[Path], None] | None = None  # what the repo's `make init` does to its clone
        # (inputs R13: it runs the repo's code after the worker made `local_state`)

    async def __call__(
        self,
        args: Sequence[str],
        *,
        cwd: Path | None = None,
        env: Mapping[str, str] | None = None,
        timeout_s: float = 0,
    ) -> CmdResult:
        args = list(args)
        self.calls.append((args, cwd))
        self.envs.append(env)
        if self.log is not None:
            self.log.append(' '.join(args[:2]))
        if args[:2] == ['git', 'clone'] and self.delay_s:
            await asyncio.sleep(self.delay_s)
        if args[:2] == ['make', 'init'] and self.make_delay_s:
            await asyncio.sleep(self.make_delay_s)
        if args[:2] == ['make', 'init'] and cwd is not None:
            local_state = cwd / 'local_state'
            self.local_state_at_init.append(local_state.is_dir() and not local_state.is_symlink())
            if self.at_make_init is not None:
                self.at_make_init(cwd)
        name = args[1] if args[0] == 'git' else args[0]
        if name in self.failing:
            return CmdResult(1, '', f'{name} failed with gl-secret in the output')
        if args[:2] == ['git', 'clone'] and self.failing_clones & set(args[-2:]):
            return CmdResult(128, '', 'fatal: clone failed with gl-secret in the output')
        if args[:2] == ['git', 'clone']:
            Path(args[-1]).mkdir(parents=True)
            (Path(args[-1]) / '.git').mkdir()
        elif args[:2] == ['git', 'checkout'] and cwd is not None:
            for relative, text in self.checkout_files.items():
                (cwd / relative).parent.mkdir(parents=True, exist_ok=True)
                (cwd / relative).write_text(text)
            for relative, target in self.checkout_links.items():
                (cwd / relative).parent.mkdir(parents=True, exist_ok=True)
                (cwd / relative).symlink_to(target)
        elif args[:2] == ['git', 'rev-parse']:
            candidate = args[-1].removesuffix('^{commit}')
            refs = self.repo_refs.get(cwd.name, self.refs) if cwd is not None else self.refs
            if candidate in refs:
                return CmdResult(0, refs[candidate] + '\n', '')
            return CmdResult(128, '', 'fatal: Needed a single revision')
        elif Path(args[0]).name == 'claude':  # R2's `claude --version`, also of the stub's path (`run`'s `start`)
            return CmdResult(0, '2.1.316 (Claude Code)\n', '')
        return CmdResult(0, '', '')

    def commands(self) -> list[list[str]]:
        return [args for args, _ in self.calls]


# --- a stub `claude` ---

STUB = """\
import json, os, signal, sys, time
scenario = json.load(open(os.environ['STUB_SCENARIO']))
record = {'argv': sys.argv[1:], 'env': dict(os.environ), 'cwd': os.getcwd()}
record['stdin'] = sys.stdin.read()
json.dump(record, open(scenario['record'], 'w'))
def emit(lines):
    for line in lines:
        sys.stdout.write((line if isinstance(line, str) else json.dumps(line)) + '\\n')
        sys.stdout.flush()
def on_signal(signum, frame):
    with open(scenario['record'] + '.signals', 'a') as f:
        f.write(f'{signum}\\n')
    if scenario.get('ignore_signals'):
        return
    # os.write, not emit: the handler can run inside sys.stdout's flush, where a write raises (a reentrant call)
    for line in scenario.get('on_stop', []):
        os.write(1, ((line if isinstance(line, str) else json.dumps(line)) + '\\n').encode())
    sys.exit(scenario.get('stop_exit_code', 130))
signal.signal(signal.SIGINT, on_signal)
signal.signal(signal.SIGTERM, on_signal)
for path, content in scenario.get('write_files', {}).items():
    os.makedirs(os.path.dirname(path), exist_ok=True)
    open(path, 'w').write(content)
if 'spawn' in scenario:  # a tool claude started: in its process group, or with own_session outside it
    import subprocess
    spawn = scenario['spawn']
    child = subprocess.Popen(
        spawn['cmd'],
        stdin=subprocess.DEVNULL,
        stdout=None if spawn.get('hold_stdout') else subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=spawn.get('own_session', False),
    )
    open(spawn['pid_file'], 'w').write(str(child.pid))
sys.stderr.write(scenario.get('stderr', ''))
sys.stderr.flush()
emit(scenario.get('lines', []))
end = time.monotonic() + scenario.get('sleep_s', 0)
while time.monotonic() < end:
    time.sleep(0.05)
sys.exit(scenario.get('exit_code', 0))
"""


def stub_claude(tmp_path: Path) -> Path:
    path = tmp_path / 'bin' / 'claude'
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f'#!{sys.executable}\n' + STUB)
    path.chmod(path.stat().st_mode | stat.S_IEXEC)
    return path


def scenario_env(tmp_path: Path, **scenario: Any) -> dict[str, str]:
    """The worker's environment for one stub run; the stub records its argv, env, cwd and stdin."""
    scenario.setdefault('record', str(tmp_path / 'record.json'))
    path = tmp_path / 'scenario.json'
    path.write_text(json.dumps(scenario))
    return {**ENV, 'PATH': os.environ.get('PATH', ''), 'STUB_SCENARIO': str(path)}


def recorded(tmp_path: Path) -> dict[str, Any]:
    return json.loads((tmp_path / 'record.json').read_text())


def alive(pid: int) -> bool:
    """Whether the process runs; a zombie (killed, not reaped yet) doesn't, nor one reaped while its stat is read
    (ESRCH)."""
    try:
        stat_line = Path(f'/proc/{pid}/stat').read_text()
    except (FileNotFoundError, ProcessLookupError):
        return False
    return stat_line.rsplit(')', 1)[1].split()[0] != 'Z'


def ended(pid: int, within_s: float = 2.0) -> bool:
    """Whether the process ends within `within_s`: a killed process closes its files (which ends the pipes it held) a
    moment before it is a zombie."""
    deadline = time.monotonic() + within_s
    while alive(pid):
        if time.monotonic() > deadline:
            return False
        time.sleep(0.01)
    return True


def kill_if_alive(pid_file: Path) -> None:
    if pid_file.exists():
        with contextlib.suppress(ProcessLookupError):
            os.kill(int(pid_file.read_text()), signal.SIGKILL)


def init_event(session_id: object) -> dict[str, Any]:
    return {'type': 'system', 'subtype': 'init', 'session_id': str(session_id), 'cwd': '/home/factory/work/x'}


def result_event(session_id: object, subtype: str = 'success', **fields: Any) -> dict[str, Any]:
    event = {
        'type': 'result',
        'subtype': subtype,
        'is_error': subtype != 'success',
        'duration_ms': 4200,
        'num_turns': 3,
        'session_id': str(session_id),
        'total_cost_usd': 0.0062,
        'result': '',
    }
    if subtype == 'success':
        event['structured_output'] = {'code_word': 'heron'}
    event.update(fields)
    return event


TERMINATION_LOG = 'termination-log'  # the worker's termination file in a test's `tmp_path` (`paths`)


def paths(
    tmp_path: Path, catalog: Mapping[str, Any] | None = None, workspace: bool = True, workspace_rules: bool = True
) -> Paths:
    catalog_path = tmp_path / 'mcp-servers.json'
    catalog_path.write_text(json.dumps({'mcpServers': dict(catalog or {})}))
    scratch = tmp_path / 'scratch'
    scratch.mkdir(exist_ok=True)
    workspace_file = tmp_path / 'workspace.md'
    if workspace:  # False: the image's file is missing (worker R31)
        workspace_file.write_text(WORKSPACE_TEXT)
    rules = tmp_path / 'conf' / 'workspace.md'
    if workspace_rules:  # False: conf's file is missing (worker R31)
        rules.parent.mkdir(exist_ok=True)
        rules.write_text(WORKSPACE_RULES_TEXT)
    return Paths(
        work_root=tmp_path / 'work' / 'shibui',
        claude_home=tmp_path / 'home' / '.claude',
        mcp_catalog=catalog_path,
        scratch=scratch,
        workspace_file=workspace_file,
        workspace_rules=rules,
        # worker R36 to R38: never the real /dev/termination-log, /tmp/factory-alive or /tmp/factory-ready
        termination_log=tmp_path / TERMINATION_LOG,
        alive_file=tmp_path / 'factory-alive',
        ready_file=tmp_path / 'factory-ready',
    )


def project_dir(p: Paths, repo: str = 'alpha') -> Path:
    return p.claude_home / 'projects' / c.project_dir_name(str(p.work_root / repo))


async def until(check: Any, within_s: float = 10.0) -> None:
    deadline = time.monotonic() + within_s
    while not check():
        assert time.monotonic() < deadline, 'timed out waiting'
        await asyncio.sleep(0.02)


# --- one worker run ---


async def run(
    tmp_path: Path,
    spec: dict[str, Any] | bytes,
    *,
    lines: list[Any] | None = None,
    broker: FakeBroker | None = None,
    s3: FakeS3 | None = None,
    runner: FakeRunner | None = None,
    catalog: dict[str, Any] | None = None,
    workspace: bool = True,
    workspace_rules: bool = True,
    write_transcript: bool = True,
    cfg: Any = None,
    start: bool = False,
    **scenario: Any,
) -> tuple[int, FakeBroker, FakeS3, FakeRunner]:
    """One worker run on `spec`, its job file (worker R5, D42); the stub claude prints `lines` and does what `scenario`
    says (STUB). With `start`, through `run_worker` (R2's check with the fakes, then the job), which installs the
    SIGTERM's handler (R41): `cfg`'s grace and result directory go into its environment."""
    body = spec if isinstance(spec, bytes) else json.dumps(spec).encode()
    path = tmp_path / 'job.json'
    path.write_bytes(body)
    cfg = dataclasses.replace(cfg or config(), job_file=str(path))
    broker = broker or FakeBroker()
    s3 = s3 or FakeS3()
    runner = runner or FakeRunner()
    p = paths(tmp_path, catalog, workspace, workspace_rules)
    if write_transcript and isinstance(spec, dict):
        session = spec['session']
        own = session.get('session_id') or session.get('source_session_id')
        scenario.setdefault('write_files', {str(project_dir(p, spec['repo']) / f'{own}.jsonl'): '{"type":"user"}\n'})
    env = scenario_env(tmp_path, lines=lines or [], **scenario)
    storage = Storage(s3, 'factory-test', retry_pause_s=0)
    if start:
        given = {'FACTORY_JOB_FILE': str(path), 'FACTORY_STOP_GRACE_S': str(cfg.stop_grace_s)}
        if cfg.result_dir is not None:
            given['FACTORY_RESULT_DIR'] = str(cfg.result_dir)

        async def connect(_: Config) -> FakeBroker:
            return broker

        code = await run_worker(
            env | given,
            storage_factory=lambda _: storage,
            broker_factory=connect,
            runner=runner,  # type: ignore[arg-type]
            paths=p,
            claude_bin=str(stub_claude(tmp_path)),
        )
        return code, broker, s3, runner
    worker = Worker(
        cfg,
        broker,
        storage,
        claude_version='2.1.316',
        runner=runner,  # type: ignore[arg-type]
        paths=p,
        claude_bin=str(stub_claude(tmp_path)),
        env=env,
    )
    code = await worker.run()
    return code, broker, s3, runner


# --- a real SIGTERM to the worker (worker A26) ---


def sigterm(count: int = 1) -> None:
    """`count` real SIGTERMs to this process, which the handler `run_worker` installs takes (worker R41); without a
    handler the test fails here, instead of the test run ending."""
    assert signal.getsignal(signal.SIGTERM) not in (signal.SIG_DFL, None), 'no SIGTERM handler is installed'
    for _ in range(count):
        os.kill(os.getpid(), signal.SIGTERM)


def sigterm_at_the_uploads(monkeypatch: pytest.MonkeyPatch, count: int = 1) -> None:
    """`count` SIGTERMs as the end's uploads start (worker R20, R41)."""
    upload = job_module.JobRun.upload

    async def uploading(self: job_module.JobRun) -> tuple[list[str], list[str]]:
        sigterm(count)
        return await upload(self)

    monkeypatch.setattr(job_module.JobRun, 'upload', uploading)


def after_the_line(monkeypatch: pytest.MonkeyPatch, marker: bytes, then: Callable[[], None]) -> None:
    """`then()` right after the worker has handled the first stdout line that holds `marker` (worker R16)."""
    on_line = job_module.JobRun.on_line
    done = False

    async def reading(self: job_module.JobRun, line: Any, control: Any) -> None:
        nonlocal done
        await on_line(self, line, control)
        if not done and isinstance(line, bytes) and marker in line:
            done = True
            then()

    monkeypatch.setattr(job_module.JobRun, 'on_line', reading)


def success(session_id: object) -> list[Any]:
    return [init_event(session_id), result_event(session_id)]


def outcome_of(tmp_path: Path) -> c.JobOutcome:
    """The outcome `run` left in the termination file, as the operator reads it (worker R36, contracts D19); read
    without `paths`, which would write the workspace's files a test may have left out."""
    return c.JobOutcome.model_validate_json((tmp_path / TERMINATION_LOG).read_bytes())


def result_of(s3: FakeS3, spec: dict[str, Any]) -> Any:
    """The structured result of `spec`'s job: its `result.json`'s `structured_output` in S3, as the orchestrator reads
    it (worker R20, orchestrator R46)."""
    key = c.artifact_key(UUID(spec['task_id']), UUID(spec['job_id']), 'result.json')
    return json.loads(s3.objects[key])['structured_output']


# --- real git, and the fixture's repos.toml ---

REPOS_TOML = FIXTURES / 'conf' / 'repos.toml'  # the fixture workspace's (tests/__init__.py, worker D29)
TOKENS = {'GITHUB_TOKEN': 'gh-token-1', 'GITLAB_TOKEN': 'gl-token-2'}  # fakes

GIT_ENV = {
    'GIT_AUTHOR_NAME': 't',
    'GIT_AUTHOR_EMAIL': 't@example.com',
    'GIT_COMMITTER_NAME': 't',
    'GIT_COMMITTER_EMAIL': 't@example.com',
    'GIT_CONFIG_GLOBAL': '/dev/null',
    'GIT_CONFIG_NOSYSTEM': '1',
    'HOME': '/nonexistent',
    'PATH': '/usr/bin:/bin:/usr/local/bin',
}


def repo_tables() -> dict[str, dict[str, Any]]:
    """The fixture workspace's repos.toml, read apart from the loader: its tables by repo name, in the file's order."""
    return tomllib.loads(REPOS_TOML.read_text())['repos']


def git(cwd: Path, *args: str) -> str:
    return subprocess.run(  # noqa: S603 (git from PATH, as the worker runs it)
        ['git', *args],  # noqa: S607
        cwd=cwd,
        env=GIT_ENV,
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()


def commit(repo: Path, name: str) -> str:
    (repo / name).write_text(name)
    git(repo, 'add', name)
    git(repo, 'commit', '-q', '-m', name)
    return git(repo, 'rev-parse', 'HEAD')


class GlobalGit(Runner):
    """Real git whose global config is the temporary file `config`, whatever environment the caller passes."""

    def __init__(self, config: Path) -> None:
        self.config = config

    async def __call__(self, args, *, cwd=None, env=None, timeout_s=60):  # type: ignore[no-untyped-def]
        env = {**GIT_ENV, 'GIT_CONFIG_GLOBAL': str(self.config)}
        return await super().__call__(args, cwd=cwd, env=env, timeout_s=timeout_s)


# --- the orchestrator's Kubernetes client and RabbitMQ's management API (orchestrator A16 to A18) ---


class FakeFactoryJobs:
    """The orchestrator's Kubernetes client (orchestrator D39): each `FactoryJob` as `factory_job` builds it, by name;
    a name created again counts as created, as the API server's 409 does (D35). `jobs` holds the job of each create
    that answered, in order. `refuse` makes the cluster refuse a job's `FactoryJob` with a message (a 400 or 422,
    R20), `refusal` every job's; `down` fails every create otherwise, `fail` the creates of the jobs it holds."""

    def __init__(self, log: list[str] | None = None) -> None:
        self.log = log if log is not None else []
        self.objects: dict[str, dict[str, Any]] = {}
        self.creates: list[str] = []  # the names, one per create that answered
        self.jobs: list[c.ClaudeJob] = []  # the jobs, one per create that answered
        self.refuse: dict[UUID, str] = {}
        self.refusal: str | None = None
        self.down = False
        self.fail: set[UUID] = set()

    async def create(self, job: c.ClaudeJob) -> None:
        if self.down or job.job_id in self.fail:
            self.log.append('factoryjob not created')
            raise httpx.ConnectTimeout('no answer')
        refusal = self.refuse.get(job.job_id, self.refusal)
        if refusal is not None:
            self.log.append(f'factoryjob refused {str(job.job_id)[:8]}')
            raise JobRefusedError(refusal)
        obj = factory_job(job)
        name = obj['metadata']['name']
        self.creates.append(name)
        self.jobs.append(job)
        self.objects.setdefault(name, obj)
        self.log.append(f'factoryjob {str(job.job_id)[:8]}')


class FakeManagement:
    """RabbitMQ's management API for the orchestrator's start (orchestrator R45): it records each request, and logs
    `<method> <path>` into `log`; `status` answers them, `down` refuses the connection. `client` stands in for
    `ManagementClient`'s constructor."""

    def __init__(self, log: list[str] | None = None) -> None:
        self.log = log if log is not None else []
        self.requests: list[tuple[str, str, Any]] = []
        self.status = 204
        self.down = False
        self.clients: list[ManagementClient] = []

    def handler(self, request: httpx.Request) -> httpx.Response:
        if self.down:
            raise httpx.ConnectError('connection refused', request=request)
        path = request.url.raw_path.decode()
        self.requests.append((request.method, path, json.loads(request.content) if request.content else None))
        self.log.append(f'{request.method} {path}')
        return httpx.Response(self.status)

    def client(self, url: str) -> ManagementClient:
        client = ManagementClient(url, transport=httpx.MockTransport(self.handler))
        self.clients.append(client)
        return client
