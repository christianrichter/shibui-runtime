"""The starter's k8s backend (docs/specs/starter.md R12 to R17, A6; k8s D8, D10), through a stub `kubectl` on PATH
(tests/factory_starter.py), which answers as k8s would; no cluster. The shared loop's rules on both backends are in
test_factory_starter.py."""

from __future__ import annotations

import asyncio
import copy
import logging
import re
import socket
import time
from collections.abc import AsyncIterator
from dataclasses import replace
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest

from shibui_runtime.factory.starter import main as starter_main
from shibui_runtime.factory.starter.backend import LaunchEnd
from shibui_runtime.factory.starter.backend import Worker
from shibui_runtime.factory.starter.docker import LINE_LIMIT
from shibui_runtime.factory.starter.docker import DockerCli
from shibui_runtime.factory.starter.k8s import STOPPED
from shibui_runtime.factory.starter.k8s import K8sCli
from shibui_runtime.factory.starter.main import Config
from shibui_runtime.factory.starter.main import Starter
from shibui_runtime.factory.starter.main import make_backend
from shibui_runtime.factory.starter.main import run
from tests.factory_starter import COMPOSE_FILE
from tests.factory_starter import IMAGE
from tests.factory_starter import NAMESPACE
from tests.factory_starter import NOW
from tests.factory_starter import TEMPLATE
from tests.factory_starter import Harness
from tests.factory_starter import K8sFleet
from tests.factory_starter import StubKubectl
from tests.factory_starter import condition
from tests.factory_starter import harness
from tests.factory_starter import job_object
from tests.factory_starter import k8s_backend
from tests.factory_starter import pod_object
from tests.factory_starter import running
from tests.factory_starter import settle
from tests.factory_starter import terminated
from tests.factory_starter import until
from tests.factory_starter import waiting
from tests.factory_starter import write_template

NAME = 'factory-worker-0a1b2c3d'
SELECTOR = ['-l', 'app.kubernetes.io/name=factory-worker', '-o', 'json']


@pytest.fixture
def stub(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> StubKubectl:
    return StubKubectl(tmp_path / 'k8s', monkeypatch)


@pytest.fixture
def template(tmp_path: Path) -> Path:
    return write_template(tmp_path / 'worker-job.yaml')


@pytest.fixture
async def k8s(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[Harness]:
    """The shared loop on the k8s backend."""
    h = await harness('stub-kubectl', tmp_path / 'fleet', monkeypatch, 0)
    yield h
    await h.close()


def fleet_of(h: Harness) -> K8sFleet:
    assert isinstance(h.fleet, K8sFleet)
    return h.fleet


def stub_of(h: Harness) -> StubKubectl:
    return fleet_of(h).stub


def env(**extra: str) -> dict[str, str]:
    return {
        'RABBITMQ_MANAGEMENT_URL': 'http://admin:admin@rabbitmq:15672',
        'FACTORY_WORKER_AMQP_URL': 'amqp://factory-worker:its-password@rabbitmq/',
        **extra,
    }


class Launched:
    """A launch of the backend's own, its lines and its task."""

    def __init__(self, backend: K8sCli, name: str = NAME) -> None:
        self.backend = backend
        self.name = name
        self.lines: list[str] = []
        self.task: asyncio.Task[LaunchEnd] = asyncio.create_task(backend.launch(name, self.lines.append))

    async def created(self, stub: StubKubectl) -> None:
        await until(lambda: self.name in stub.names() or self.task.done())

    async def end(self) -> LaunchEnd:
        await settle(self.backend, self.task)
        return self.task.result()

    async def cancel(self) -> None:
        self.task.cancel()
        await asyncio.wait({self.task})


async def launched(stub: StubKubectl, backend: K8sCli, state: dict[str, Any] | None = None) -> Launched:
    """A launch whose Job is made, with its pod in `state` (none: no pod yet)."""
    launch = Launched(backend)
    await launch.created(stub)
    if state is not None:
        stub.put_pod(pod_object(NAME, NOW, state))
    return launch


def log_calls(stub: StubKubectl) -> list[list[str]]:
    return [call for call in stub.calls() if call[2:3] == ['logs']]


def follow_command(since: str | None = None) -> list[str]:
    command = ['-n', NAMESPACE, 'logs', '-f', '--timestamps', '--tail=-1', '-l', f'batch.kubernetes.io/job-name={NAME}']
    return [*command, f'--since-time={since}'] if since else command


# --- R12: the backend's choice and its start ---


async def test_the_backend_is_chosen_by_the_environment(stub: StubKubectl, template: Path) -> None:
    """R12: `FACTORY_COMPOSE_FILE` isn't read with k8s; R13: the image of its own pod, by its host name."""
    config = Config.from_env(
        env(
            FACTORY_STARTER_BACKEND='k8s',
            FACTORY_K8S_JOB_TEMPLATE=str(template),
            FACTORY_K8S_NAMESPACE=NAMESPACE,
            FACTORY_COMPOSE_FILE='/elsewhere/docker-compose.yml',
        )
    )
    assert (config.backend, config.k8s_job_template, config.k8s_namespace) == ('k8s', str(template), NAMESPACE)
    assert config.compose_file == COMPOSE_FILE
    backend = await make_backend(config)
    assert isinstance(backend, K8sCli)
    assert backend.image == IMAGE
    assert stub.calls() == [['-n', NAMESPACE, 'get', 'pod', socket.gethostname(), '-o', 'json']]
    compose = Config.from_env(
        env(FACTORY_COMPOSE_FILE='/elsewhere/docker-compose.yml', FACTORY_K8S_JOB_TEMPLATE=str(template))
    )
    assert (compose.backend, compose.compose_file, compose.k8s_job_template) == (
        'compose',
        '/elsewhere/docker-compose.yml',
        '',
    )
    assert isinstance(await make_backend(compose), DockerCli)
    assert len(stub.calls()) == 1  # Compose's backend asks nothing at its start


@pytest.mark.parametrize('backend', ['none', 'kubernetes', 'Compose', 'k8s'])
def test_an_unknown_backend_or_k8s_without_a_template_fails_the_start(backend: str) -> None:
    """R12; `none` is k8s I12's way to make the starter fail at its start."""
    with pytest.raises(SystemExit, match='FACTORY_STARTER_BACKEND'):
        Config.from_env(env(FACTORY_STARTER_BACKEND=backend))


def without_containers(job: dict[str, Any]) -> None:
    del job['spec']['template']['spec']['containers']


def empty_containers(job: dict[str, Any]) -> None:
    job['spec']['template']['spec']['containers'] = []


def a_deployment(job: dict[str, Any]) -> None:
    job['kind'] = 'Deployment'


@pytest.mark.parametrize(
    'text',
    [
        pytest.param(None, id='missing'),
        pytest.param('two', id='two documents'),
        pytest.param('- kind: Job\n', id='a list'),
        pytest.param('kind: [Job\n', id='not yaml'),
        pytest.param('', id='empty'),
        pytest.param(a_deployment, id='a Deployment'),
        pytest.param(without_containers, id='no containers'),
        pytest.param(empty_containers, id='empty containers'),
    ],
)
async def test_a_template_that_is_not_one_job_fails_the_start(stub: StubKubectl, tmp_path: Path, text: Any) -> None:
    """R12: the start fails, naming the file, and asks nothing of the cluster."""
    path = tmp_path / 'worker-job.yaml'
    if text == 'two':
        write_template(path)
        path.write_text(f'{path.read_text()}---\n{path.read_text()}')
    elif callable(text):
        job = copy.deepcopy(TEMPLATE)
        text(job)
        write_template(path, job)
    elif text is not None:
        path.write_text(text)
    with pytest.raises(SystemExit, match=re.escape(str(path))):
        await K8sCli(str(path), namespace=NAMESPACE, deadline_s=60).start()
    assert stub.calls() == []


async def test_a_template_with_one_document_after_a_separator_is_one_job(stub: StubKubectl, tmp_path: Path) -> None:
    path = write_template(tmp_path / 'worker-job.yaml')
    path.write_text(f'---\n{path.read_text()}---\n')
    backend = await k8s_backend(stub, path)
    assert backend.template == TEMPLATE


@pytest.mark.parametrize(
    'value', [pytest.param('missing', id='missing'), True, 'false', 0, None, pytest.param('on the Job', id='job')]
)
async def test_a_template_without_automount_false_fails_the_start(
    stub: StubKubectl, tmp_path: Path, value: Any
) -> None:
    """R12, k8s D8: no ServiceAccount token in any pod but the starter's; exactly `false`, in the pod's spec."""
    job = copy.deepcopy(TEMPLATE)
    pod = job['spec']['template']['spec']
    del pod['automountServiceAccountToken']
    if value == 'on the Job':
        job['spec']['automountServiceAccountToken'] = False
    elif value != 'missing':
        pod['automountServiceAccountToken'] = value
    path = write_template(tmp_path / 'worker-job.yaml', job)
    with pytest.raises(SystemExit, match='automountServiceAccountToken: false'):
        await K8sCli(str(path), namespace=NAMESPACE, deadline_s=60).start()


async def test_the_namespace_from_the_environment_or_the_service_accounts_file(
    stub: StubKubectl, template: Path, tmp_path: Path
) -> None:
    """R12: `FACTORY_K8S_NAMESPACE`, or else the pod's own, from its ServiceAccount's `namespace` file."""
    namespace_file = tmp_path / 'namespace'
    namespace_file.write_text('factory-x\n')
    own = K8sCli(str(template), namespace_file=str(namespace_file), pod_name='starter-0', deadline_s=60)
    await own.start()
    assert own.namespace == 'factory-x'
    assert stub.calls()[-1] == ['-n', 'factory-x', 'get', 'pod', 'starter-0', '-o', 'json']
    missing = str(tmp_path / 'missing')
    given = K8sCli(str(template), namespace='factory', namespace_file=missing, pod_name='starter-0', deadline_s=60)
    await given.start()
    assert given.namespace == 'factory'
    config = Config.from_env(env(FACTORY_STARTER_BACKEND='k8s', FACTORY_K8S_JOB_TEMPLATE=str(template)))
    assert config.k8s_namespace == ''
    without = K8sCli(str(template), namespace_file=missing, deadline_s=60)
    with pytest.raises(SystemExit, match='FACTORY_K8S_NAMESPACE'):
        await without.start()


@pytest.mark.parametrize('control', [{'pod_code': 1}, {'image': ''}])
async def test_a_failing_get_pod_or_an_empty_image_fails_the_start(
    stub: StubKubectl, template: Path, control: dict[str, Any]
) -> None:
    """R13."""
    stub.set(**control)
    with pytest.raises(SystemExit, match="the starter's own"):
        await k8s_backend(stub, template)


async def test_run_exits_non_zero_when_the_k8s_start_fails(
    stub: StubKubectl, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """R12: before the management API is asked anything; R19: no ready file."""
    ready = tmp_path / 'ready'
    monkeypatch.setattr(starter_main, 'READY_FILE', ready)
    job = copy.deepcopy(TEMPLATE)
    job['spec']['template']['spec']['automountServiceAccountToken'] = True
    path = write_template(tmp_path / 'worker-job.yaml', job)
    with pytest.raises(SystemExit) as failed:
        await run(env(FACTORY_STARTER_BACKEND='k8s', FACTORY_K8S_JOB_TEMPLATE=str(path), FACTORY_K8S_NAMESPACE='f'))
    assert failed.value.code not in (0, None)
    assert not ready.exists()


@pytest.mark.parametrize('first', ['raises', 'returns'])
async def test_the_ready_file_once_the_first_poll_has_returned(
    stub: StubKubectl, template: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, first: str
) -> None:
    """R19, k8s D29: the file is written once the first poll has returned, whatever it found, and not when an exception
    escapes it."""
    ready = tmp_path / 'ready'
    monkeypatch.setattr(starter_main, 'READY_FILE', ready)
    seen: list[bool] = []

    async def poll(self: Starter) -> int:
        seen.append(ready.exists())
        if first == 'raises' or len(seen) == 2:
            raise RuntimeError('the test ends the run here')
        return 0

    monkeypatch.setattr(Starter, 'poll', poll)
    variables = env(
        FACTORY_STARTER_BACKEND='k8s',
        FACTORY_K8S_JOB_TEMPLATE=str(template),
        FACTORY_K8S_NAMESPACE=NAMESPACE,
        FACTORY_STARTER_POLL_S='0.01',
    )
    with pytest.raises(RuntimeError, match='ends the run here'):
        await run(variables)
    assert seen == ([False] if first == 'raises' else [False, True])
    assert ready.exists() == (first == 'returns')


async def test_the_template_is_read_once(stub: StubKubectl, template: Path) -> None:
    """R12: a change to the template takes effect at the starter's restart."""
    backend = await k8s_backend(stub, template)
    template.write_text('kind: Deployment\n')
    launch = Launched(backend)
    await launch.created(stub)
    assert stub.created()[0]['kind'] == 'Job'
    await launch.cancel()


# --- R14: the Job, the launch, the log ---


async def test_the_job_of_a_launch(stub: StubKubectl, template: Path) -> None:
    """R14: R4's name, both labels on the Job and on its pod (the template's own kept), R13's image in every Job, and
    the deadline plus 300 seconds (D8), created with `kubectl create -f -`."""
    backend = await k8s_backend(stub, template, deadline_s=16_200.5)
    launches = [Launched(backend, name) for name in (NAME, 'factory-worker-4e5f6a7b')]
    for launch in launches:
        await launch.created(stub)
    jobs = {job['metadata']['name']: job for job in stub.created()}
    assert sorted(jobs) == sorted(launch.name for launch in launches)
    labels = {
        'app.kubernetes.io/component': 'worker',
        'app.kubernetes.io/name': 'factory-worker',
        'app.kubernetes.io/part-of': 'factory',
    }
    for name, job in jobs.items():
        expected = copy.deepcopy(TEMPLATE)
        expected['metadata'] = {'name': name, 'labels': labels}
        expected['spec']['template']['metadata'] = {'labels': labels}
        expected['spec']['template']['spec']['containers'][0]['image'] = IMAGE
        expected['spec']['activeDeadlineSeconds'] = 16_201 + 300
        assert job == expected
    creates = [call for call in stub.calls() if 'create' in call]
    assert creates == [['-n', NAMESPACE, 'create', '-f', '-']] * 2
    for launch in launches:
        await launch.cancel()


async def test_every_call_names_the_namespace_and_no_context(stub: StubKubectl, template: Path) -> None:
    """R12: the pod's in-cluster configuration, in the namespace."""
    backend = await k8s_backend(stub, template)
    launch = await launched(stub, backend, running(NOW))
    stub.log(NAME, 'taking one job')
    await until(lambda: launch.lines == ['taking one job'], backend=backend)
    [worker] = await backend.workers()
    await backend.stop(worker)
    assert await launch.end() == LaunchEnd(143)
    stub.put_job(job_object('factory-worker-done', NOW, conditions=[condition('Complete')]))
    await backend.remove(Worker('factory-worker-done', NOW, NOW, True))
    calls = stub.calls()
    assert {tuple(call[2:4]) for call in calls} == {
        ('get', 'pod'),
        ('get', 'jobs'),
        ('get', 'pods'),
        ('create', '-f'),
        ('logs', '-f'),
        ('delete', 'job'),
    }
    for call in calls:
        assert call[:2] == ['-n', NAMESPACE]
        assert not any(arg.startswith(('--context', '--kubeconfig', '--server', '--token')) for arg in call)


async def test_a_kubectl_call_that_hangs_is_cut_off(stub: StubKubectl, template: Path) -> None:
    """R12: within the Docker backend's time limit; one that times out fails, as R3 says of a listing."""
    backend = await k8s_backend(stub, template, timeout_s=0.5)
    stub.set(get_s=60)
    started = time.monotonic()
    with pytest.raises(RuntimeError, match='did not return within'):
        await backend.workers()
    assert time.monotonic() - started < 10


async def test_the_launch_makes_no_reads_of_its_own(stub: StubKubectl, template: Path) -> None:
    """R14: its worker's state only from the poll's listing; of its own, the log alone."""
    backend = await k8s_backend(stub, template)
    launch = await launched(stub, backend, running(NOW))
    stub.log(NAME, 'taking one job')
    listings = 0
    for _ in range(3):
        await backend.workers()
        listings += 1
        await asyncio.sleep(0.05)
    stub.put_pod(pod_object(NAME, NOW, terminated(0, NOW)))
    listings += await settle(backend, launch.task)
    assert launch.task.result() == LaunchEnd(0)
    calls = stub.calls()
    assert [call[2:] for call in calls if call[2] == 'get'] == [
        ['get', 'pod', 'starter-0', '-o', 'json'],
        *[['get', kind, *SELECTOR] for _ in range(listings) for kind in ('jobs', 'pods')],
    ]
    assert {call[2] for call in calls} == {'get', 'create', 'logs'}


async def test_the_log_is_followed_once_the_listing_shows_the_container_started(
    stub: StubKubectl, template: Path
) -> None:
    """R14, R5: not before; then with `--tail=-1` (Christian, Nov 10 2026), the pod found by its Job's label."""
    backend = await k8s_backend(stub, template)
    launch = await launched(stub, backend, waiting('ContainerCreating'))
    await backend.workers()
    await asyncio.sleep(0.1)
    assert log_calls(stub) == []
    stub.log(NAME, 'taking one job', 'running claude')
    stub.put_pod(pod_object(NAME, NOW, running(NOW)))
    await until(lambda: launch.lines == ['taking one job', 'running claude'], backend=backend)
    assert log_calls(stub) == [follow_command()]
    assert not launch.task.done()
    stub.put_pod(pod_object(NAME, NOW, terminated(0, NOW)))
    assert await launch.end() == LaunchEnd(0)
    assert launch.lines == ['taking one job', 'running claude']


async def test_a_log_followed_late_gets_every_line(stub: StubKubectl, template: Path) -> None:
    """With a selector kubectl gives only the last 10 lines unless `--tail` says otherwise (Christian, Nov 10 2026:
    `--tail=-1`)."""
    backend = await k8s_backend(stub, template)
    texts = [f'line {i}' for i in range(15)]
    stub.log(NAME, *texts)
    launch = await launched(stub, backend, running(NOW))
    await until(lambda: len(launch.lines) == 15, backend=backend)
    assert launch.lines == texts
    await launch.cancel()


async def test_a_stream_that_ends_early_is_followed_again_with_since_time_and_no_line_twice(
    stub: StubKubectl, template: Path
) -> None:
    """R14: from the time of the last line, which k8s answers with that whole second again; a line of the same text
    at another time is a line of its own."""
    backend = await k8s_backend(stub, template)
    stamps = stub.log(NAME, 'one', 'two')
    stub.flag(NAME, 'drop')
    launch = await launched(stub, backend, running(NOW))
    await until(lambda: launch.lines == ['one', 'two'], backend=backend)
    stub.log(NAME, 'three', 'two')
    await until(lambda: len(launch.lines) == 4, backend=backend)
    assert launch.lines == ['one', 'two', 'three', 'two']
    assert log_calls(stub) == [follow_command(), follow_command(since=stamps[1])]
    stub.put_pod(pod_object(NAME, NOW, terminated(0, NOW)))
    assert await launch.end() == LaunchEnd(0)
    assert launch.lines == ['one', 'two', 'three', 'two']


async def test_a_failed_log_stream_is_tried_again_without_ending_the_launch(
    stub: StubKubectl, template: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """R14: logged, and tried again at the next listing; a log that can't be read loses only its lines."""
    backend = await k8s_backend(stub, template)
    stub.flag(NAME, 'fail')
    stub.log(NAME, 'taking one job')
    launch = await launched(stub, backend, running(NOW))
    await until(lambda: launch.lines == ['taking one job'], backend=backend)
    assert f'{NAME}: following its log exited 1: Error from server (BadRequest)' in caplog.text
    assert len(log_calls(stub)) == 2
    assert not launch.task.done()
    stub.put_pod(pod_object(NAME, NOW, terminated(4, NOW)))
    assert await launch.end() == LaunchEnd(4)


async def test_the_last_lines_are_read_after_the_container_terminated(stub: StubKubectl, template: Path) -> None:
    """R14: a container that ended before a listing showed it running: its whole log, then its exit code from the
    pod's status (a configuration check's reason before an exit with 3)."""
    backend = await k8s_backend(stub, template)
    stub.log(NAME, 'the configuration check failed:', 'FACTORY_S3_BUCKET: no such bucket')
    launch = await launched(stub, backend, terminated(3, NOW))
    assert await launch.end() == LaunchEnd(3)
    assert launch.lines == ['the configuration check failed:', 'FACTORY_S3_BUCKET: no such bucket']
    assert log_calls(stub) == [follow_command()]


async def test_the_rest_of_the_log_is_read_at_most_30_seconds(
    stub: StubKubectl, template: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """R14: a stream that doesn't end after the container terminated costs the launch at most 30 s (here 0.5), and
    not its exit code."""
    assert K8sCli(str(template), deadline_s=60).log_rest_s == 30
    backend = await k8s_backend(stub, template, log_rest_s=0.5)
    stub.flag(NAME, 'hang')
    stub.log(NAME, 'taking one job')
    launch = await launched(stub, backend, running(NOW))
    await until(lambda: launch.lines == ['taking one job'], backend=backend)
    stub.put_pod(pod_object(NAME, NOW, terminated(2, NOW)))
    started = time.monotonic()
    assert await launch.end() == LaunchEnd(2)
    assert time.monotonic() - started < 5
    assert f'{NAME}: its log did not end within' in caplog.text


async def test_a_line_above_1_mib_fares_as_on_docker(stub: StubKubectl, template: Path) -> None:
    """R14: through the Docker backend's line reader; the rest of the long line, without its time, as it comes."""
    backend = await k8s_backend(stub, template)
    stub.log(NAME, 'before', 'x' * (LINE_LIMIT + 10), 'after')
    launch = await launched(stub, backend, terminated(0, NOW))
    assert await launch.end() == LaunchEnd(0)
    assert launch.lines[0] == 'before'
    assert launch.lines[-1] == 'after'
    assert all(set(line) == {'x'} for line in launch.lines[1:-1])


async def test_a_stopped_workers_143_is_read_while_its_pod_is_deleted(stub: StubKubectl, template: Path) -> None:
    """R14, R16: the Job stays, being deleted and running, until its pod is gone; the exit code R7's stop gave."""
    backend = await k8s_backend(stub, template)
    launch = await launched(stub, backend, running(NOW))
    [worker] = await backend.workers()
    await backend.stop(worker)
    deletes = [call for call in stub.calls() if call[2:3] == ['delete']]
    assert deletes == [['-n', NAMESPACE, 'delete', 'job', NAME, '--cascade=foreground', '--wait=false']]
    [listed] = await backend.workers()
    assert (listed.finished, listed.exit_code) == (False, 143)
    job = stub.job(NAME)
    assert job is not None
    assert 'deletionTimestamp' in job['metadata']
    assert await launch.end() == LaunchEnd(143)


async def test_a_job_gone_before_any_code_is_logged_with_the_starters_own_stop(
    k8s: Harness, caplog: pytest.LogCaptureFixture
) -> None:
    """R14, R5 (D8): the deadline's stop deleted the Job and its pod before a listing gave a code."""
    k8s.starter.config = replace(k8s.starter.config, deadline_s=60)
    k8s.ready = 1
    stub_of(k8s).set(delete_removes=True)
    assert await k8s.poll() == 1
    [name] = k8s.launched()
    task = k8s.task(name)
    k8s.clock.t += 60
    k8s.ready = 0
    await k8s.poll()
    assert k8s.fleet.stopped() == [name]
    await k8s.fleet.settle(task)
    assert f'{name} ended without an exit code: {STOPPED}' in caplog.text
    assert STOPPED == 'stopped by the starter (deadline or not started)'


async def test_a_job_ended_by_k8s_is_logged_with_deadline_exceeded(
    k8s: Harness, caplog: pytest.LogCaptureFixture
) -> None:
    """R14 (D8's backstop): k8s ended the Job and deleted its pod; the launch pauses nothing."""
    k8s.ready = 1
    assert await k8s.poll() == 1
    [name] = k8s.launched()
    task = k8s.task(name)
    stub = stub_of(k8s)
    job = stub.job(name)
    assert job is not None
    job['status']['conditions'] = [condition('FailureTarget', 'DeadlineExceeded')]
    stub.put_job(job)
    for _ in range(3):  # listed with its pod still there, being ended
        await fleet_of(k8s).backend.workers()
        await asyncio.sleep(0.05)
    assert not task.done()
    job['status']['conditions'].append(condition('Failed', 'DeadlineExceeded'))
    stub.put_job(job)
    for pod in stub.pods(name):
        (stub.root / 'pods' / f'{pod["metadata"]["name"]}.json').unlink()
    await k8s.fleet.settle(task)
    assert f'{name} ended without an exit code: k8s ended the Job (DeadlineExceeded)' in caplog.text
    assert await k8s.poll() == 1  # no pause; the finished Job removed
    assert k8s.fleet.removed() == [name]


@pytest.mark.parametrize('statuses', ['none', 'waiting'])
async def test_a_job_that_failed_before_its_container_started_ends_its_launch(
    k8s: Harness, caplog: pytest.LogCaptureFixture, statuses: str
) -> None:
    """R14, R15, R3: the kubelet rejected the pod before its container started (OutOfcpu), and with `backoffLimit: 0`
    the Job failed, its pod still listed, without an exit code: the launch ends without one, logged with the Job's
    reason, so that the finished Job is removed (R8, D5) and its slot freed."""
    k8s.ready = 1
    k8s.fleet.unstarted_launches()
    assert await k8s.poll() == 1
    [name] = k8s.launched()
    task = k8s.task(name)
    stub = stub_of(k8s)
    [pod] = stub.pods(name)
    pod['status'].update(phase='Failed', reason='OutOfcpu', message="Pod was rejected: Node didn't have enough cpu")
    if statuses == 'none':
        del pod['status']['containerStatuses']
    stub.put_pod(pod)
    job = stub.job(name)
    assert job is not None
    job['status']['conditions'] = [condition('Failed', 'BackoffLimitExceeded')]
    stub.put_job(job)
    await k8s.fleet.settle(task)
    assert f'{name} ended without an exit code: k8s ended the Job (BackoffLimitExceeded)' in caplog.text
    assert await k8s.poll() == 1  # no pause; the finished Job removed, its slot free
    assert k8s.fleet.removed() == [name]


@pytest.mark.parametrize('finished', [condition('Complete'), condition('Failed')])
async def test_a_job_that_finished_without_a_code_or_a_reason_is_not_called_gone(
    stub: StubKubectl, template: Path, finished: dict[str, str]
) -> None:
    """R14: the reason the starter knows. The Job and its pod are still listed, so not "the Job or its pod is gone"."""
    backend = await k8s_backend(stub, template)
    launch = await launched(stub, backend, waiting('ContainerCreating'))
    job = stub.job(NAME)
    assert job is not None
    job['status']['conditions'] = [finished]
    stub.put_job(job)
    assert await launch.end() == LaunchEnd(None, "the Job finished without its container's exit code")


async def test_a_failed_create_is_logged_and_ends_the_launch(k8s: Harness, caplog: pytest.LogCaptureFixture) -> None:
    """R14, R6: a failed `kubectl create` ends the launch with an error, logged, and pauses the launches for 60 s."""
    k8s.ready = 1
    stub_of(k8s).set(create_code=1)
    assert await k8s.poll() == 1
    await until(lambda: not k8s.starter.launches)
    assert ': the launch failed: RuntimeError(' in caplog.text
    assert 'jobs.batch is forbidden' in caplog.text
    assert ': no launch for 60 s' in caplog.text
    stub_of(k8s).set(create_code=0)
    assert await k8s.poll() == 0  # the job is still ready; the launches wait
    k8s.clock.t += 59
    assert await k8s.poll() == 0
    k8s.clock.t += 1
    assert await k8s.poll() == 1
    assert len(k8s.launched()) == 1


# --- R15 to R17: the listing, the stop, the reasons ---


async def test_the_listing(stub: StubKubectl, template: Path) -> None:
    """R15: two calls; a worker per Job, with its creation, its worker container's start, whether it has finished and
    its exit code; a pending pod and a Job being deleted running; the newest pod of a Job."""
    backend = await k8s_backend(stub, template)
    created = NOW - timedelta(seconds=30)
    started = NOW - timedelta(seconds=20)
    stub.put_job(job_object('factory-worker-nopod', created))
    stub.put_job(job_object('factory-worker-pending', created))
    stub.put_pod(pod_object('factory-worker-pending', created, unscheduled=True))
    stub.put_job(job_object('factory-worker-pull', created))
    stub.put_pod(pod_object('factory-worker-pull', created, waiting('ErrImagePull')))
    stub.put_job(job_object('factory-worker-running', created))
    stub.put_pod(pod_object('factory-worker-running', created, running(started)))
    stub.put_job(job_object('factory-worker-done', created, conditions=[condition('Complete')]))
    stub.put_pod(pod_object('factory-worker-done', created, terminated(0, started)))
    stub.put_job(job_object('factory-worker-failed', created, conditions=[condition('Failed', 'BackoffLimitExceeded')]))
    stub.put_pod(pod_object('factory-worker-failed', created, terminated(3, started)))
    stub.put_job(job_object('factory-worker-deleting', created, deleting=True))
    stub.put_pod(pod_object('factory-worker-deleting', created, terminated(143, started), deleting=True))
    stub.put_job(job_object('factory-worker-twice', created))
    stub.put_pod(pod_object('factory-worker-twice', created, terminated(1, started), suffix='older'))
    stub.put_pod(pod_object('factory-worker-twice', NOW, running(NOW), suffix='newer'))
    workers = {worker.name.removeprefix('factory-worker-'): worker for worker in await backend.workers()}
    assert stub.calls()[-2:] == [
        ['-n', NAMESPACE, 'get', 'jobs', *SELECTOR],
        ['-n', NAMESPACE, 'get', 'pods', *SELECTOR],
    ]
    assert workers == {
        'nopod': Worker('factory-worker-nopod', created, None, False, None, 'no pod'),
        'pending': Worker('factory-worker-pending', created, None, False, None, 'Unschedulable'),
        'pull': Worker('factory-worker-pull', created, None, False, None, 'ErrImagePull'),
        'running': Worker('factory-worker-running', created, started, False),
        'done': Worker('factory-worker-done', created, started, True, 0),
        'failed': Worker('factory-worker-failed', created, started, True, 3),
        'deleting': Worker('factory-worker-deleting', created, started, False, 143),
        'twice': Worker('factory-worker-twice', created, NOW, False),
    }


async def test_a_pending_pod_and_a_job_being_deleted_hold_their_slots(k8s: Harness) -> None:
    """R15, R3: a Job that hasn't finished is running, its pod pending or the Job being deleted, until it is gone."""
    stub = stub_of(k8s)
    created = k8s.clock.utcnow() - timedelta(seconds=10)
    stub.put_job(job_object('factory-worker-pending', created))
    stub.put_pod(pod_object('factory-worker-pending', created, unscheduled=True))
    stub.put_job(job_object('factory-worker-deleting', created, deleting=True))
    stub.put_pod(pod_object('factory-worker-deleting', created, terminated(143, created), deleting=True))
    stub.put_job(job_object('factory-worker-running', created))
    stub.put_pod(pod_object('factory-worker-running', created, running(created)))
    k8s.ready = 5
    assert await k8s.poll() == 0
    stub.gone('factory-worker-deleting')
    assert await k8s.poll() == 1


async def test_stop_deletes_in_the_foreground_and_remove_deletes_a_finished_job(
    stub: StubKubectl, template: Path
) -> None:
    """R16: k8s sends SIGTERM, and the Job stays, being deleted, until its pod is gone; R8, D5: a finished Job goes."""
    backend = await k8s_backend(stub, template)
    stub.put_job(job_object('factory-worker-a', NOW))
    stub.put_pod(pod_object('factory-worker-a', NOW, running(NOW)))
    stub.put_job(job_object('factory-worker-b', NOW, conditions=[condition('Complete')]))
    stub.put_pod(pod_object('factory-worker-b', NOW, terminated(0, NOW)))
    workers = {worker.name: worker for worker in await backend.workers()}
    await backend.stop(workers['factory-worker-a'])
    await backend.remove(workers['factory-worker-b'])
    assert stub.calls()[-2:] == [
        ['-n', NAMESPACE, 'delete', 'job', 'factory-worker-a', '--cascade=foreground', '--wait=false'],
        ['-n', NAMESPACE, 'delete', 'job', 'factory-worker-b', '--wait=false'],
    ]
    assert stub.job('factory-worker-b') is None
    job = stub.job('factory-worker-a')
    assert job is not None
    assert 'deletionTimestamp' in job['metadata']


async def test_r17s_reasons_in_the_starters_log(k8s: Harness, caplog: pytest.LogCaptureFixture) -> None:
    """R17: the worker container's waiting reason; for a pod not yet scheduled, its PodScheduled condition's; "no pod"
    for a Job without one. Taken over, each is stopped and pauses nothing."""
    caplog.set_level(logging.ERROR)
    stub = stub_of(k8s)
    created = k8s.clock.utcnow() - timedelta(seconds=300)
    stub.put_job(job_object('factory-worker-unscheduled', created))
    stub.put_pod(pod_object('factory-worker-unscheduled', created, unscheduled=True))
    stub.put_job(job_object('factory-worker-pull', created))
    stub.put_pod(pod_object('factory-worker-pull', created, waiting('ImagePullBackOff')))
    stub.put_job(job_object('factory-worker-nopod', created))
    await k8s.poll()
    reasons = {'unscheduled': 'Unschedulable', 'pull': 'ImagePullBackOff', 'nopod': 'no pod'}
    for name, reason in reasons.items():
        assert f'factory-worker-{name}, taken over, has not started 300 s after its creation ({reason})' in caplog.text
    assert sorted(k8s.fleet.stopped()) == sorted(f'factory-worker-{name}' for name in reasons)
    assert k8s.starter.paused_until == 0
