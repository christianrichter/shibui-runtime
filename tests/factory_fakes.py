"""Stand-ins for RabbitMQ, S3, git and `claude` in the factory worker's tests (worker A1 to A9): no network."""

from __future__ import annotations

import asyncio
import contextlib
import io
import json
import os
import signal
import stat
import sys
import time
from collections.abc import Callable
from collections.abc import Mapping
from collections.abc import Sequence
from datetime import UTC
from datetime import datetime
from pathlib import Path
from typing import Any
from uuid import UUID
from uuid import uuid4

from botocore.exceptions import ClientError
from pydantic import BaseModel

from shibui_runtime.factory import contracts as c
from shibui_runtime.factory.worker.broker import PublishFailedError
from shibui_runtime.factory.worker.config import Config
from shibui_runtime.factory.worker.job import Paths
from shibui_runtime.factory.worker.repo import CmdResult

NOW = datetime(2026, 11, 2, 9, 0, tzinfo=UTC)
COMMIT = '3e1f2a9c0d4b5e6f708192a3b4c5d6e7f8091a2b'
RESULT_SCHEMA = {
    'type': 'object',
    'properties': {'code_word': {'type': 'string'}},
    'required': ['code_word'],
    'additionalProperties': False,
}
FIXTURES = Path(__file__).parent / 'fixtures' / 'factory'
WORKSPACE_TEXT = "# The factory's workspace\n\nA fresh clone, in a container.\n"  # the image's file, in the tests
# long enough that a cut through it leaves a recognisable part (R19's redaction before the cut)
LONG_TOKEN = 'glpat-ABCDEFGHIJKLMNOP'  # noqa: S105 (a fake)


def job_spec(**overrides: Any) -> dict[str, Any]:
    spec: dict[str, Any] = {
        'job_id': str(uuid4()),
        'task_id': str(uuid4()),
        'attempt': 1,
        'repo': 'runtime',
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


def config(**overrides: Any) -> Config:
    values: dict[str, Any] = {
        'amqp_url': 'amqp://test/',
        'pool': 'default',
        'bucket': 'shibui-factory-test',
        'region': 'eu-central-1',
        'github_token': 'gh-secret',
        'gitlab_token': 'gl-secret',
        'oauth_token': 'oauth-secret',
        'heartbeat_s': 60,
        'stop_grace_s': 1,
        'worker_name': 'factory-worker-test',
    }
    values.update(overrides)
    return Config(**values)


ENV = {
    'AMQP_URL': 'amqp://test/',
    'FACTORY_S3_BUCKET': 'shibui-factory-test',
    'GITHUB_TOKEN': 'gh-secret',
    'GITLAB_TOKEN': 'gl-secret',
    'CLAUDE_CODE_OAUTH_TOKEN': 'oauth-secret',
}


# --- RabbitMQ ---


class FakeDelivery:
    def __init__(self, body: bytes, log: list[str]) -> None:
        self.body = body
        self.log = log

    async def ack(self) -> None:
        self.log.append('ack')

    async def reject(self, requeue: bool) -> None:
        self.log.append(f'reject requeue={requeue}')


class FakeBroker:
    """Records every action in `log`, in order; `fail` decides which result publishes go unconfirmed."""

    def __init__(self, *bodies: bytes, fail: Callable[[BaseModel], bool] | None = None) -> None:
        self.bodies = list(bodies)
        self.fail = fail or (lambda message: False)
        self.log: list[str] = []
        self.results: list[BaseModel] = []
        self.events: list[tuple[str, BaseModel]] = []
        self.result_times: list[tuple[float, str]] = []
        self.closed = False
        self.watchers: list[tuple[UUID, Callable[[bytes], None]]] = []  # R30: the task's status events
        self.watch_fails = False

    async def get_job(self) -> FakeDelivery | None:
        self.log.append('get')
        return FakeDelivery(self.bodies.pop(0), self.log) if self.bodies else None

    async def publish_result(self, message: BaseModel, *, timeout_s: float, retry: bool) -> None:
        kind = message.type  # type: ignore[attr-defined]
        deadline = time.monotonic() + timeout_s
        while self.fail(message):
            self.log.append(f'unconfirmed {kind}')
            if not retry or time.monotonic() + 0.01 > deadline:
                raise PublishFailedError(f'{kind} not confirmed')
            await asyncio.sleep(0.01)
        self.log.append(f'confirmed {kind}')
        self.results.append(message)
        self.result_times.append((time.monotonic(), kind))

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
    """The boto3 S3 client calls the worker makes, over a dict of keys."""

    def __init__(self, objects: Mapping[str, bytes] | None = None) -> None:
        self.objects: dict[str, bytes] = dict(objects or {})
        self.head_fails = False
        self.list_fails = False  # every listing fails with a 500
        self.failing_uploads: set[str] = set()
        self.failing_downloads: set[str] = set()  # keys whose download fails with a 500
        self.calls: list[tuple[str, ...]] = []

    def head_bucket(self, Bucket: str) -> dict:  # noqa: N803 (boto3's names)
        self.calls.append(('head_bucket', Bucket))
        if self.head_fails:
            raise FakeS3Error('403')
        return {}

    def get_object(self, Bucket: str, Key: str) -> dict:  # noqa: N803
        self.calls.append(('get_object', Key))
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
        return {'Contents': [{'Key': k} for k in keys], 'IsTruncated': False}

    def upload_file(self, filename: str, bucket: str, key: str) -> None:
        self.calls.append(('upload_file', filename, key))
        if key in self.failing_uploads:
            raise FakeS3Error('500')
        self.objects[key] = Path(filename).read_bytes()

    def uploaded(self) -> list[str]:
        return [call[2] for call in self.calls if call[0] == 'upload_file']


# --- git, make and `claude --version` ---


class FakeRunner:
    """Answers setup commands like a working git and make; `refs` maps a rev-parse candidate to its commit."""

    def __init__(
        self,
        refs: Mapping[str, str] | None = None,
        delay_s: float = 0.0,
        files: Mapping[str, str] | None = None,
    ) -> None:
        self.refs = dict(refs if refs is not None else {'origin/master': COMMIT})
        self.delay_s = delay_s
        self.files = dict(files or {})  # `git show <commit>:<path>` answers, R31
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
        elif args[:2] == ['git', 'show']:
            if args[2] in self.files:
                return CmdResult(0, self.files[args[2]], '')
            return CmdResult(128, '', f"fatal: path '{args[2]}' does not exist")
        elif args[0] == 'claude':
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
    emit(scenario.get('on_stop', []))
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
    return {'type': 'system', 'subtype': 'init', 'session_id': str(session_id), 'cwd': '/home/richter/work/shibui/x'}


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


def paths(tmp_path: Path, catalog: Mapping[str, Any] | None = None) -> Paths:
    catalog_path = tmp_path / 'mcp-servers.json'
    catalog_path.write_text(json.dumps({'mcpServers': dict(catalog or {})}))
    scratch = tmp_path / 'scratch'
    scratch.mkdir(exist_ok=True)
    workspace_file = tmp_path / 'workspace.md'
    workspace_file.write_text(WORKSPACE_TEXT)
    return Paths(
        work_root=tmp_path / 'work' / 'shibui',
        claude_home=tmp_path / 'home' / '.claude',
        mcp_catalog=catalog_path,
        scratch=scratch,
        workspace_file=workspace_file,
    )


def project_dir(p: Paths, repo: str = 'runtime') -> Path:
    return p.claude_home / 'projects' / c.project_dir_name(str(p.work_root / repo))
