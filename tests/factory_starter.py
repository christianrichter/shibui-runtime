"""The starter's test helpers (docs/specs/starter.md A1 to A6): its fake Docker, an in-memory backend; a stub `kubectl`
on PATH, which answers from a state directory as k8s would (Jobs, pods, logs), and the real k8s backend over it; the
harness that runs the shared loop on either, with a stubbed management API and a clock. No cluster, no Docker."""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import sys
import time
from collections.abc import Callable
from collections.abc import Mapping
from datetime import UTC
from datetime import datetime
from datetime import timedelta
from pathlib import Path
from typing import Any
from typing import Protocol

import httpx
import pytest
import yaml

from shibui_runtime.factory import contracts as c
from shibui_runtime.factory.management import ManagementClient
from shibui_runtime.factory.starter.backend import Backend
from shibui_runtime.factory.starter.backend import LaunchEnd
from shibui_runtime.factory.starter.backend import Worker
from shibui_runtime.factory.starter.k8s import GONE
from shibui_runtime.factory.starter.k8s import JOB_NAME_LABEL
from shibui_runtime.factory.starter.k8s import LABELS
from shibui_runtime.factory.starter.k8s import K8sCli
from shibui_runtime.factory.starter.main import Config
from shibui_runtime.factory.starter.main import Launch
from shibui_runtime.factory.starter.main import Starter

NOW = datetime(2026, 11, 2, 12, 0, tzinfo=UTC)
WORKER_CREDENTIALS = ('factory-worker', 'its-password')
COMPOSE_FILE = '/home/richter/work/shibui/runtime/docker/docker-compose.yml'
NAMESPACE = 'factory'
STARTER_POD = 'starter-0'
IMAGE = 'registry.matheplus.ninja/stock2market/runtime:0a1b2c3d'
NOT_STARTED = 'its container never started (`created`)'  # the fake Docker's R17 reason, as the Compose backend's
WAIT_S = 10.0  # the longest any helper waits for a launch

# The worker's Job template as the tests have it (k8s R4's is k8s/base/worker-job.yaml, which test_factory_k8s.py
# checks): labels of its own, but not R14's two
TEMPLATE: dict[str, Any] = {
    'apiVersion': 'batch/v1',
    'kind': 'Job',
    'metadata': {'generateName': 'factory-worker-', 'labels': {'app.kubernetes.io/component': 'worker'}},
    'spec': {
        'backoffLimit': 0,
        'template': {
            'metadata': {'labels': {'app.kubernetes.io/component': 'worker'}},
            'spec': {
                'automountServiceAccountToken': False,
                'enableServiceLinks': False,
                'restartPolicy': 'Never',
                'containers': [
                    {
                        'name': 'worker',
                        'command': ['tini', '--', 'python3', '-m', 'shibui_runtime.factory.worker'],
                        'envFrom': [{'secretRef': {'name': 'factory-env-docker'}}],
                    }
                ],
            },
        },
    },
}


def write_template(path: Path, template: Mapping[str, Any] = TEMPLATE) -> Path:
    path.write_text(yaml.safe_dump(dict(template), sort_keys=False))
    return path


def stamp(at: datetime) -> str:
    """k8s's times: UTC, to the second."""
    return at.astimezone(UTC).strftime('%Y-%m-%dT%H:%M:%SZ')


class Clock:
    """The monotonic clock of the pauses, and the UTC time of the listings, which moves with it."""

    def __init__(self) -> None:
        self.t = 1000.0

    def __call__(self) -> float:
        return self.t

    def utcnow(self) -> datetime:
        return NOW + timedelta(seconds=self.t - 1000)


async def until(condition: Callable[[], bool], *, backend: K8sCli | None = None, timeout_s: float = WAIT_S) -> None:
    """Waits for `condition`, listing at each turn when given the k8s backend, as the starter's poll would."""
    deadline = time.monotonic() + timeout_s
    while not condition():
        assert time.monotonic() < deadline, 'timed out'
        if backend is not None:
            with contextlib.suppress(RuntimeError):
                await backend.workers()
        await asyncio.sleep(0.02)


async def settle(backend: K8sCli, task: asyncio.Task[Any]) -> int:
    """Lists until the launch's task is done, as the starter's polls would; returns the listings it made."""
    listings = 0
    deadline = time.monotonic() + WAIT_S
    while not task.done():
        assert time.monotonic() < deadline, 'the launch did not end'
        with contextlib.suppress(RuntimeError):
            await backend.workers()
            listings += 1
        await asyncio.wait({task}, timeout=0.05)
    return listings


# --- the k8s objects the stub serves ---


def condition(kind: str, reason: str = '') -> dict[str, str]:
    return {'type': kind, 'status': 'True', 'reason': reason}


def job_object(
    name: str, created: datetime, *, conditions: list[dict[str, str]] | None = None, deleting: bool = False
) -> dict[str, Any]:
    metadata: dict[str, Any] = {
        'name': name,
        'namespace': NAMESPACE,
        'creationTimestamp': stamp(created),
        'labels': dict(LABELS),
    }
    if deleting:
        metadata['deletionTimestamp'] = stamp(created)
        metadata['finalizers'] = ['foregroundDeletion']
    return {'apiVersion': 'batch/v1', 'kind': 'Job', 'metadata': metadata, 'status': {'conditions': conditions or []}}


def pod_object(
    job: str,
    created: datetime,
    state: dict[str, Any] | None = None,
    *,
    suffix: str = 'abcde',
    unscheduled: bool = False,
    deleting: bool = False,
) -> dict[str, Any]:
    scheduled = {'type': 'PodScheduled', 'status': 'True'}
    if unscheduled:
        scheduled = {
            'type': 'PodScheduled',
            'status': 'False',
            'reason': 'Unschedulable',
            'message': '0/3 nodes are available: 3 Insufficient memory.',
        }
    status: dict[str, Any] = {'phase': 'Pending', 'conditions': [scheduled]}
    if state is not None:
        status['containerStatuses'] = [{'name': 'worker', 'state': state}]
    metadata: dict[str, Any] = {
        'name': f'{job}-{suffix}',
        'creationTimestamp': stamp(created),
        'labels': {**LABELS, JOB_NAME_LABEL: job, 'job-name': job},
    }
    if deleting:
        metadata['deletionTimestamp'] = stamp(created)
    return {'apiVersion': 'v1', 'kind': 'Pod', 'metadata': metadata, 'status': status}


def running(started: datetime) -> dict[str, Any]:
    return {'running': {'startedAt': stamp(started)}}


def waiting(reason: str) -> dict[str, Any]:
    return {'waiting': {'reason': reason, 'message': f'{reason}: the worker image'}}


def terminated(code: int, started: datetime, finished: datetime | None = None) -> dict[str, Any]:
    return {
        'terminated': {
            'exitCode': code,
            'reason': 'Completed' if code == 0 else 'Error',
            'startedAt': stamp(started),
            'finishedAt': stamp(finished or started),
        }
    }


# --- the stub kubectl ---

STUB_KUBECTL = r"""#!{python} -S
import json, os, sys, time

root = os.environ['STUB_KUBECTL_STATE']
args = sys.argv[1:]
with open(os.path.join(root, 'calls.jsonl'), 'a') as calls:
    calls.write(json.dumps(args) + '\n')
if args[:1] == ['-n']:
    args = args[2:]


def path(*parts):
    return os.path.join(root, *parts)


def read(name, default=None):
    try:
        with open(name) as f:
            return json.load(f)
    except FileNotFoundError:
        return default


def write(name, value):
    temporary = name + '.' + str(os.getpid())
    with open(temporary, 'w') as f:
        json.dump(value, f)
    os.replace(temporary, name)


def remove(name):
    try:
        os.remove(name)
    except FileNotFoundError:
        pass


def items(kind):
    found = []
    for name in sorted(os.listdir(path(kind))):
        if name.endswith('.json'):
            item = read(path(kind, name))
            if item is not None:
                found.append(item)
    return found


def pods_of(job):
    return [pod for pod in items('pods') if pod['metadata']['labels'].get('batch.kubernetes.io/job-name') == job]


def runs(job):
    return any(
        'running' in status['state']
        for pod in pods_of(job)
        for status in pod['status'].get('containerStatuses', [])
    )


control = read(path('control.json'), {})


def fail(key, message):
    if control.get(key):
        print(message, file=sys.stderr)
        sys.exit(control[key])


if args[:2] == ['get', 'pod']:
    fail('pod_code', 'Error from server (NotFound): pods "%s" not found' % args[2])
    image = control.get('image', '')
    print(json.dumps({'metadata': {'name': args[2]}, 'spec': {'containers': [{'name': 'starter', 'image': image}]}}))
elif args[:2] in (['get', 'jobs'], ['get', 'pods']):
    time.sleep(control.get('get_s', 0))
    fail(args[1] + '_code', 'The connection to the server 10.152.183.1:443 was refused')
    print(json.dumps({'apiVersion': 'v1', 'kind': 'List', 'items': items(args[1])}))
elif args[:1] == ['create']:
    job = json.load(sys.stdin)
    while os.path.exists(path('hold')):
        time.sleep(0.02)
    fail('create_code', 'Error from server (Forbidden): jobs.batch is forbidden')
    name = job['metadata']['name']
    made = dict(job, metadata=dict(job['metadata'], creationTimestamp=control['now'], uid=name), status={})
    write(path('jobs', name + '.json'), made)
    with open(path('created.jsonl'), 'a') as created:
        created.write(json.dumps(job) + '\n')
    print('job.batch/%s created' % name)
elif args[:2] == ['delete', 'job']:
    name = args[2]
    job = read(path('jobs', name + '.json'))
    if job is None:
        print('Error from server (NotFound): jobs.batch "%s" not found' % name, file=sys.stderr)
        sys.exit(1)
    pods = pods_of(name)
    if '--cascade=foreground' in args and pods and not control.get('delete_removes'):
        job['metadata']['deletionTimestamp'] = control['now']
        job['metadata']['finalizers'] = ['foregroundDeletion']
        write(path('jobs', name + '.json'), job)
        for pod in pods:
            pod['metadata']['deletionTimestamp'] = control['now']
            for status in pod['status'].get('containerStatuses', []):
                started = status['state'].get('running', {}).get('startedAt')
                if started:  # the kubelet's SIGTERM
                    status['state'] = {
                        'terminated': {'exitCode': 143, 'reason': 'Error', 'startedAt': started,
                                       'finishedAt': control['now']}
                    }
            write(path('pods', pod['metadata']['name'] + '.json'), pod)
    else:
        remove(path('jobs', name + '.json'))
        for pod in pods:
            remove(path('pods', pod['metadata']['name'] + '.json'))
    print('job.batch "%s" deleted' % name)
elif args[:1] == ['logs']:
    job = next(a.split('=', 1)[1] for a in args if a.startswith('batch.kubernetes.io/job-name='))
    if os.path.exists(path('logs', job + '.fail')):  # this stream fails, once
        remove(path('logs', job + '.fail'))
        print('Error from server (BadRequest): container "worker" is waiting to start', file=sys.stderr)
        sys.exit(1)
    since = next((a.split('=', 1)[1] for a in args if a.startswith('--since-time=')), None)
    tail = next((a.split('=', 1)[1] for a in args if a.startswith('--tail=')), None)

    def lines():
        return read(path('logs', job + '.json'), [])

    def show(line):
        sys.stdout.write((line[0] + ' ' + line[1] if '--timestamps' in args else line[1]) + '\n')
        sys.stdout.flush()

    every = lines()
    first = [line for line in every if since is None or line[0][:19] >= since[:19]]  # the whole second again
    if tail is None and '-l' in args:
        first = first[-10:]  # kubectl's default with a selector
    elif tail not in (None, '-1'):
        first = first[-int(tail):] if int(tail) else []
    for line in first:
        show(line)
    shown = len(every)
    if '-f' in args:
        if os.path.exists(path('logs', job + '.drop')):  # this stream ends early, once
            remove(path('logs', job + '.drop'))
            sys.exit(0)
        while True:
            done = not runs(job) and not os.path.exists(path('logs', job + '.hang'))
            every = lines()
            for line in every[shown:]:
                show(line)
            shown = len(every)
            if done:
                break
            time.sleep(0.02)
else:
    print('stub kubectl: an unknown call: %s' % args, file=sys.stderr)
    sys.exit(2)
"""


def _write_json(path: Path, value: Any) -> None:
    temporary = path.with_name(f'{path.name}.{os.getpid()}')
    temporary.write_text(json.dumps(value))
    os.replace(temporary, path)


class StubKubectl:
    """`kubectl` on PATH, serving the Jobs, pods and logs under its state directory, recording every call."""

    def __init__(self, root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        self.root = root
        for part in ('bin', 'jobs', 'pods', 'logs'):
            (root / part).mkdir(parents=True)
        kubectl = root / 'bin' / 'kubectl'
        kubectl.write_text(STUB_KUBECTL.replace('{python}', sys.executable))
        kubectl.chmod(0o755)
        monkeypatch.setenv('PATH', f'{kubectl.parent}:{os.environ["PATH"]}')
        monkeypatch.setenv('STUB_KUBECTL_STATE', str(root))
        self.control: dict[str, Any] = {'image': IMAGE, 'now': stamp(NOW)}
        self.stamps = 0
        self.set()

    def set(self, **control: Any) -> None:
        self.control.update(control)
        _write_json(self.root / 'control.json', self.control)

    def calls(self) -> list[list[str]]:
        path = self.root / 'calls.jsonl'
        return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []

    def created(self) -> list[dict[str, Any]]:
        """The Jobs created, as `kubectl create -f -` got them."""
        path = self.root / 'created.jsonl'
        return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []

    def names(self) -> list[str]:
        return [job['metadata']['name'] for job in self.created()]

    def job(self, name: str) -> dict[str, Any] | None:
        path = self.root / 'jobs' / f'{name}.json'
        return json.loads(path.read_text()) if path.exists() else None

    def put_job(self, job: dict[str, Any]) -> None:
        _write_json(self.root / 'jobs' / f'{job["metadata"]["name"]}.json', job)

    def pods(self, job: str) -> list[dict[str, Any]]:
        found = (json.loads(path.read_text()) for path in sorted((self.root / 'pods').glob('*.json')))
        return [pod for pod in found if pod['metadata']['labels'].get(JOB_NAME_LABEL) == job]

    def put_pod(self, pod: dict[str, Any]) -> None:
        _write_json(self.root / 'pods' / f'{pod["metadata"]["name"]}.json', pod)

    def gone(self, job: str) -> None:
        """The Job and its pods deleted."""
        for pod in self.pods(job):
            (self.root / 'pods' / f'{pod["metadata"]["name"]}.json').unlink()
        (self.root / 'jobs' / f'{job}.json').unlink(missing_ok=True)

    def log(self, job: str, *texts: str, at: datetime = NOW) -> list[str]:
        """Lines of the worker's log, each with its own time within `at`'s second; returns the times."""
        path = self.root / 'logs' / f'{job}.json'
        lines = json.loads(path.read_text()) if path.exists() else []
        stamps = []
        for text in texts:
            self.stamps += 1
            stamps.append(f'{at.astimezone(UTC):%Y-%m-%dT%H:%M:%S}.{self.stamps:09d}Z')
            lines.append([stamps[-1], text])
        _write_json(path, lines)
        return stamps

    def flag(self, job: str, flag: str, on: bool = True) -> None:
        """`fail`: its next log stream fails; `drop`: its next one ends early; `hang`: its streams don't end."""
        path = self.root / 'logs' / f'{job}.{flag}'
        if on:
            path.touch()
        else:
            path.unlink(missing_ok=True)

    def hold(self, on: bool) -> None:
        """While held, a `create` waits: its Job isn't there yet."""
        if on:
            (self.root / 'hold').touch()
        else:
            (self.root / 'hold').unlink(missing_ok=True)


async def k8s_backend(stub: StubKubectl, template: Path, *, deadline_s: float = 16_200.0, **options: Any) -> K8sCli:
    """The real k8s backend over the stub, started (R12, R13)."""
    if not template.exists():
        write_template(template)
    backend = K8sCli(str(template), namespace=NAMESPACE, pod_name=STARTER_POD, deadline_s=deadline_s, **options)
    await backend.start()
    return backend


# --- the fleets: the backend each shared test runs on, and what the test does to its workers ---


class Fleet(Protocol):
    backend: Backend

    def sync(self) -> None: ...
    def add(
        self,
        name: str,
        *,
        created_age_s: float = 600,
        started_age_s: float | None = 600,
        finished: bool = False,
        reason: str = '',
    ) -> None: ...
    def hold_launches(self, on: bool = True) -> None: ...
    def unstarted_launches(self) -> None: ...
    def fail_listing(self) -> None: ...
    async def made(self, launches: Mapping[str, Launch]) -> None: ...
    def launched(self) -> list[str]: ...
    def stopped(self) -> list[str]: ...
    def removed(self) -> list[str]: ...
    def exit(self, name: str, code: int) -> None: ...
    def finish(self, name: str, code: int = 0) -> None: ...
    def release(self, name: str) -> None: ...
    def gone(self, name: str) -> None: ...
    async def settle(self, task: asyncio.Task[Any]) -> None: ...


class FakeDocker:
    """The in-memory backend and its fleet: workers by name; a launched worker runs until the test ends it."""

    def __init__(self, clock: Clock) -> None:
        self.clock = clock
        self.backend: Backend = self
        self.listed: dict[str, Worker] = {}
        self.calls: list[str] = []
        self.ends: dict[str, asyncio.Future[LaunchEnd]] = {}
        self.lines: dict[str, list[str]] = {}
        self.listing_fails = False
        self.held: asyncio.Event | None = None
        self.start_launches = True

    async def workers(self) -> list[Worker]:
        if self.listing_fails:
            raise RuntimeError('`docker inspect` exited 1: failed to connect to the docker API')
        return list(self.listed.values())

    async def launch(self, name: str, on_line: Callable[[str], None]) -> LaunchEnd:
        self.calls.append(f'launch {name}')
        end = self.ends[name] = asyncio.get_running_loop().create_future()
        if self.held is not None:
            await self.held.wait()
        now = self.clock.utcnow()
        started = now if self.start_launches else None
        self.listed[name] = Worker(name, now, started, False, reason='' if started else NOT_STARTED, id=f'id-{name}')
        for line in self.lines.get(name, ['taking one job']):
            on_line(line)
        return await end

    async def stop(self, worker: Worker) -> None:
        self.calls.append(f'stop {worker.name}')

    async def remove(self, worker: Worker) -> None:
        self.calls.append(f'remove {worker.name}')
        self.listed.pop(worker.name, None)

    def sync(self) -> None:
        pass

    def add(
        self,
        name: str,
        *,
        created_age_s: float = 600,
        started_age_s: float | None = 600,
        finished: bool = False,
        reason: str = '',
    ) -> None:
        now = self.clock.utcnow()
        started = None if started_age_s is None else now - timedelta(seconds=started_age_s)
        self.listed[name] = Worker(
            name,
            now - timedelta(seconds=created_age_s),
            started,
            finished,
            exit_code=0 if finished else None,
            reason='' if started else (reason or NOT_STARTED),
            id=f'id-{name}',
        )

    def hold_launches(self, on: bool = True) -> None:
        if on:
            self.held = asyncio.Event()
        elif self.held is not None:
            self.held.set()
            self.held = None

    def unstarted_launches(self) -> None:
        self.start_launches = False

    def fail_listing(self) -> None:
        self.listing_fails = True

    async def made(self, launches: Mapping[str, Launch]) -> None:
        if self.held is not None:
            return
        for name, launch in list(launches.items()):
            assert launch.task is not None
            for _ in range(100):
                if name in self.listed or launch.task.done():
                    break
                await asyncio.sleep(0)

    def _names(self, verb: str) -> list[str]:
        return [call.split()[1] for call in self.calls if call.startswith(f'{verb} ')]

    def launched(self) -> list[str]:
        return self._names('launch')

    def stopped(self) -> list[str]:
        return self._names('stop')

    def removed(self) -> list[str]:
        return self._names('remove')

    def exit(self, name: str, code: int) -> None:
        """Its `docker compose run` returns with `code`, and `--rm` takes the container."""
        self.listed.pop(name, None)
        self.ends[name].set_result(LaunchEnd(code))

    def finish(self, name: str, code: int = 0) -> None:
        """Listed as exited, its `docker compose run` not returned yet."""
        worker = self.listed[name]
        self.listed[name] = Worker(worker.name, worker.created, worker.started, True, code, id=worker.id)

    def release(self, name: str) -> None:
        """Its `docker compose run` returns, the container left behind."""
        self.ends[name].set_result(LaunchEnd(self.listed[name].exit_code))

    def gone(self, name: str) -> None:
        self.listed.pop(name, None)
        self.ends[name].set_result(LaunchEnd(None, GONE))

    async def settle(self, task: asyncio.Task[Any]) -> None:
        await asyncio.wait({task}, timeout=WAIT_S)
        assert task.done(), 'the launch did not end'


class K8sFleet:
    """The real k8s backend over the stub `kubectl`: a launch's pod is made once its Job is (by the harness, as the
    Job controller would), running with the line `taking one job`, or not started."""

    def __init__(self, stub: StubKubectl, backend: K8sCli, clock: Clock) -> None:
        self.stub = stub
        self.backend: K8sCli = backend
        self.clock = clock
        self.start_launches = True
        self.held = False
        self.pods_made: set[str] = set()

    @classmethod
    async def make(cls, root: Path, monkeypatch: pytest.MonkeyPatch, clock: Clock, deadline_s: float) -> K8sFleet:
        stub = StubKubectl(root, monkeypatch)
        stub.set(now=stamp(clock.utcnow()))
        backend = await k8s_backend(stub, root / 'worker-job.yaml', deadline_s=deadline_s, log_rest_s=WAIT_S)
        return cls(stub, backend, clock)

    def sync(self) -> None:
        self.stub.set(now=stamp(self.clock.utcnow()))

    def add(
        self,
        name: str,
        *,
        created_age_s: float = 600,
        started_age_s: float | None = 600,
        finished: bool = False,
        reason: str = '',
    ) -> None:
        now = self.clock.utcnow()
        created = now - timedelta(seconds=created_age_s)
        self.stub.put_job(job_object(name, created, conditions=[condition('Complete')] if finished else None))
        if finished:
            self.stub.put_pod(pod_object(name, created, terminated(0, created)))
        elif started_age_s is not None:
            self.stub.put_pod(pod_object(name, created, running(now - timedelta(seconds=started_age_s))))
        elif reason:
            self.stub.put_pod(pod_object(name, created, waiting(reason)))
        # else: a Job without a pod

    def hold_launches(self, on: bool = True) -> None:
        self.held = on
        self.stub.hold(on)

    def unstarted_launches(self) -> None:
        self.start_launches = False

    def fail_listing(self) -> None:
        self.stub.set(jobs_code=1)

    async def made(self, launches: Mapping[str, Launch]) -> None:
        if self.held:
            return
        for name, launch in list(launches.items()):
            if name in self.pods_made:
                continue
            assert launch.task is not None
            task = launch.task
            await until(lambda name=name, task=task: name in self.stub.names() or task.done())
            if name not in self.stub.names():
                continue
            now = self.clock.utcnow()
            if self.start_launches:
                self.stub.log(name, 'taking one job', at=now)
                self.stub.put_pod(pod_object(name, now, running(now)))
            else:
                self.stub.put_pod(pod_object(name, now, waiting('ContainerCreating')))
            self.pods_made.add(name)

    def launched(self) -> list[str]:
        return self.stub.names()

    def _deleted(self, foreground: bool) -> list[str]:
        return [
            call[4]
            for call in self.stub.calls()
            if call[2:4] == ['delete', 'job'] and ('--cascade=foreground' in call) == foreground
        ]

    def stopped(self) -> list[str]:
        return self._deleted(True)

    def removed(self) -> list[str]:
        return self._deleted(False)

    def _terminate(self, name: str, code: int) -> None:
        now = self.clock.utcnow()
        for pod in self.stub.pods(name):
            state = pod['status']['containerStatuses'][0]['state']
            started = state.get('running', {}).get('startedAt') or stamp(now)
            pod['status']['containerStatuses'][0]['state'] = {
                'terminated': {'exitCode': code, 'startedAt': started, 'finishedAt': stamp(now)}
            }
            self.stub.put_pod(pod)
        job = self.stub.job(name)
        assert job is not None
        job['status']['conditions'] = [
            condition('Complete') if code == 0 else condition('Failed', 'BackoffLimitExceeded')
        ]
        self.stub.put_job(job)

    def exit(self, name: str, code: int) -> None:
        self._terminate(name, code)

    def finish(self, name: str, code: int = 0) -> None:
        """Its container terminated and its Job finished; its launch hasn't returned, its log not read to its end."""
        self.stub.flag(name, 'hang')
        self._terminate(name, code)

    def release(self, name: str) -> None:
        self.stub.flag(name, 'hang', on=False)

    def gone(self, name: str) -> None:
        self.stub.gone(name)

    async def settle(self, task: asyncio.Task[Any]) -> None:
        await settle(self.backend, task)


# --- the harness: the shared loop over a backend, with a stubbed management API ---


class Harness:
    def __init__(
        self,
        backend: Backend,
        ready: int | None = 0,
        *,
        max_containers: int = 3,
        deadline_s: float = 16_200,
        clock: Clock | None = None,
        fleet: Fleet | None = None,
    ) -> None:
        self.ready = ready  # None: the queue doesn't exist
        self.down = False
        self.puts_fail = False
        self.puts: list[tuple[str, dict[str, Any]]] = []
        self.clock = clock or Clock()
        self._fleet = fleet

        def handler(request: httpx.Request) -> httpx.Response:
            if self.down:
                raise httpx.ConnectError('refused', request=request)
            if request.method == 'PUT':
                if self.puts_fail:
                    return httpx.Response(500)
                self.puts.append((request.url.raw_path.decode(), json.loads(request.content)))
                return httpx.Response(204)
            assert request.url.raw_path.decode() == f'/api/queues/%2F/{c.jobs_queue()}'
            if self.ready is None:
                return httpx.Response(404)
            return httpx.Response(200, json={'messages_ready': self.ready, 'messages_unacknowledged': 0})

        config = Config(
            'http://admin:admin@rabbitmq:15672',
            WORKER_CREDENTIALS,
            max_containers=max_containers,
            deadline_s=deadline_s,
        )
        self.starter = Starter(
            config,
            backend,
            ManagementClient(config.management_url, transport=httpx.MockTransport(handler)),
            clock=self.clock,
            utcnow=self.clock.utcnow,
        )

    @property
    def fleet(self) -> Fleet:
        assert self._fleet is not None
        return self._fleet

    async def poll(self) -> int:
        """One poll; then each new launch's worker is listed (unless launches are held)."""
        if self._fleet is not None:
            self._fleet.sync()
        started = await self.starter.poll()
        await asyncio.sleep(0)  # the launches begin
        if self._fleet is not None:
            await self._fleet.made(self.starter.launches)
        return started

    def launched(self) -> list[str]:
        return self.fleet.launched()

    def task(self, name: str) -> asyncio.Task[None]:
        task = self.starter.launches[name].task
        assert task is not None
        return task

    async def exit(self, name: str, code: int) -> None:
        """Its worker exits with `code`, and its launch returns."""
        task = self.task(name)
        self.fleet.exit(name, code)
        await self.fleet.settle(task)

    async def release(self, name: str) -> None:
        task = self.task(name)
        self.fleet.release(name)
        await self.fleet.settle(task)

    async def gone(self, name: str) -> None:
        """Its worker goes from the listing before an exit code; its launch ends without one."""
        task = self.task(name)
        self.fleet.gone(name)
        await self.fleet.settle(task)

    async def release_launches(self) -> None:
        self.fleet.sync()
        self.fleet.hold_launches(False)
        await self.fleet.made(self.starter.launches)

    async def close(self) -> None:
        tasks = [launch.task for launch in self.starter.launches.values() if launch.task is not None]
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.wait(tasks)
        await self.starter.management.close()


async def harness(
    kind: str,
    root: Path,
    monkeypatch: pytest.MonkeyPatch,
    ready: int | None = 0,
    *,
    max_containers: int = 3,
    deadline_s: float = 16_200,
) -> Harness:
    """The shared loop on the fake Docker (`fake-docker`) or on the k8s backend over the stub (`stub-kubectl`)."""
    clock = Clock()
    fleet: Fleet
    if kind == 'fake-docker':
        fleet = FakeDocker(clock)
    else:
        fleet = await K8sFleet.make(root, monkeypatch, clock, deadline_s)
    return Harness(fleet.backend, ready, max_containers=max_containers, deadline_s=deadline_s, clock=clock, fleet=fleet)
