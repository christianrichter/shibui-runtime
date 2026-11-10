"""The starter (docs/specs/starter.md A1 to A4), with a fake Docker and a stubbed management API; the Docker CLI's
calls through a stub `docker` on PATH."""

from __future__ import annotations

import asyncio
import json
import os
import sys
import time
from datetime import UTC
from datetime import datetime
from datetime import timedelta
from pathlib import Path
from typing import Any

import httpx
import pytest
import yaml

from shibui_runtime.factory import contracts as c
from shibui_runtime.factory.management import ManagementClient
from shibui_runtime.factory.management import split_credentials
from shibui_runtime.factory.starter.docker import Container
from shibui_runtime.factory.starter.docker import DockerCli
from shibui_runtime.factory.starter.docker import config_command
from shibui_runtime.factory.starter.docker import parse_time
from shibui_runtime.factory.starter.docker import run_command
from shibui_runtime.factory.starter.main import Config
from shibui_runtime.factory.starter.main import Starter

ROOT = Path(__file__).resolve().parents[1]
NOW = datetime(2026, 11, 2, 12, 0, tzinfo=UTC)
WORKER_CREDENTIALS = ('factory-worker', 'its-password')
COMPOSE_FILE = '/home/richter/work/shibui/runtime/docker/docker-compose.yml'


class FakeDocker:
    """Containers by name; a launched worker runs until the test ends it with `exit(name, code)`."""

    def __init__(self) -> None:
        self.containers: dict[str, Container] = {}
        self.calls: list[str] = []
        self.exits: dict[str, asyncio.Future[int]] = {}
        self.lines: dict[str, list[str]] = {}

    def add(self, name: str, status: str = 'running', age_s: float = 10) -> None:
        self.containers[name] = Container(f'id-{name}', name, status, NOW - timedelta(seconds=age_s))

    async def workers(self) -> list[Container]:
        return list(self.containers.values())

    async def launch(self, name: str, on_line: Any) -> int:
        self.calls.append(f'launch {name}')
        self.add(name, age_s=0)
        for line in self.lines.get(name, ['taking one job']):
            on_line(line)
        self.exits[name] = asyncio.get_running_loop().create_future()
        code = await self.exits[name]
        del self.containers[name]
        return code

    def exit(self, name: str, code: int) -> None:
        self.exits[name].set_result(code)

    async def stop(self, container: str) -> None:
        self.calls.append(f'stop {container}')

    async def remove(self, container: str) -> None:
        self.calls.append(f'remove {container}')
        self.containers = {n: ct for n, ct in self.containers.items() if ct.id != container}


class Clock:
    def __init__(self) -> None:
        self.t = 1000.0

    def __call__(self) -> float:
        return self.t


class Harness:
    def __init__(self, ready: int | None = 0, *, max_containers: int = 3, deadline_s: float = 16_200) -> None:
        self.ready = ready  # None: the queue doesn't exist
        self.down = False
        self.puts_fail = False
        self.puts: list[tuple[str, dict[str, Any]]] = []
        self.docker = FakeDocker()
        self.clock = Clock()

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
            self.docker,
            ManagementClient(config.management_url, transport=httpx.MockTransport(handler)),
            clock=self.clock,
            utcnow=lambda: NOW,
        )

    async def poll(self) -> int:
        started = await self.starter.poll()
        await asyncio.sleep(0)  # the launches begin
        return started

    def launched(self) -> list[str]:
        return [call.split()[1] for call in self.docker.calls if call.startswith('launch')]


# --- A1: the launches (R3) ---


@pytest.mark.parametrize(
    ('ready', 'running', 'maximum', 'expected'),
    [(0, 0, 3, 0), (1, 0, 3, 1), (5, 0, 3, 3), (5, 2, 3, 1), (5, 3, 3, 0), (2, 1, 5, 2), (1, 4, 3, 0)],
)
async def test_the_launches_never_pass_the_maximum(ready: int, running: int, maximum: int, expected: int) -> None:
    h = Harness(ready, max_containers=maximum)
    for i in range(running):
        h.docker.add(f'factory-worker-other{i}')  # taken over: started by someone else (R8)
    assert await h.poll() == expected
    assert len(h.launched()) == expected


async def test_a_starting_container_counts_against_the_queue_for_60_seconds() -> None:
    h = Harness(2, max_containers=6)
    assert await h.poll() == 2
    assert await h.poll() == 0  # the two messages are theirs until they take them
    h.ready = 3
    assert await h.poll() == 1  # one more message, and room for one
    h.clock.t += 59
    assert await h.poll() == 0  # still starting
    h.clock.t += 2
    # past 60 s the three count as running only (D3): the three messages still ready get three more
    assert await h.poll() == 3
    for name in h.launched():
        h.docker.exit(name, 0)
    await asyncio.sleep(0)
    assert h.starter.launches == {}


async def test_its_own_workers_count_before_docker_lists_them() -> None:
    h = Harness(5)
    assert await h.poll() == 3
    h.docker.containers.clear()  # not visible yet
    h.clock.t += 61
    assert await h.poll() == 0


# --- A2: the pause, the deadline, the takeover (R6 to R8) ---


async def test_an_exit_with_3_pauses_the_launches_for_60_seconds(caplog: pytest.LogCaptureFixture) -> None:
    h = Harness(1)
    assert await h.poll() == 1
    [name] = h.launched()
    h.docker.exit(name, 3)
    await asyncio.sleep(0)
    assert 'the configuration check failed' in caplog.text
    h.clock.t += 59
    assert await h.poll() == 0  # the job is still in the queue
    h.clock.t += 2
    assert await h.poll() == 1


async def test_exit_codes_are_logged_with_their_meaning(caplog: pytest.LogCaptureFixture) -> None:
    import logging

    caplog.set_level(logging.INFO)
    h = Harness(1)
    await h.poll()
    [name] = h.launched()
    h.docker.exit(name, 1)
    await asyncio.sleep(0)
    assert f'{name} | taking one job' in caplog.text  # R5: its output, prefixed
    assert f'{name} exited 1 (`failed` sent, or `docker compose` itself failed' in caplog.text


async def test_a_worker_past_the_deadline_is_stopped_once() -> None:
    h = Harness(0, deadline_s=60)
    h.docker.add('factory-worker-old', age_s=61)
    h.docker.add('factory-worker-young', age_s=30)
    await h.poll()
    await h.poll()
    assert h.docker.calls == ['stop id-factory-worker-old']


async def test_the_takeover_counts_running_workers_and_removes_exited_ones() -> None:
    h = Harness(3)
    h.docker.add('factory-worker-a')
    h.docker.add('factory-worker-b', status='exited')
    h.docker.add('factory-worker-c', status='created')
    assert await h.poll() == 2
    assert 'remove id-factory-worker-b' in h.docker.calls
    assert 'remove id-factory-worker-c' not in h.docker.calls


async def test_its_own_exited_launch_is_left_to_its_compose_run() -> None:
    """D5: an exited container whose `docker compose run` hasn't returned yet is its own launch's, which `--rm`
    removes; only one left behind by another starter is removed."""
    h = Harness(1)
    assert await h.poll() == 1
    [name] = h.launched()
    h.docker.add(name, status='exited')  # the worker exited; its compose client hasn't returned yet
    h.ready = 0
    await h.poll()
    assert f'remove id-{name}' not in h.docker.calls
    h.docker.exit(name, 0)
    await asyncio.sleep(0)
    h.docker.add(name, status='exited')  # left behind after its compose client went
    await h.poll()
    assert f'remove id-{name}' in h.docker.calls


# --- A3: the management API (R2) ---


async def test_a_missing_queue_counts_0(caplog: pytest.LogCaptureFixture) -> None:
    h = Harness(None)
    assert await h.starter.ready() == 0  # not None: the management API answered
    assert await h.poll() == 0
    assert 'nothing starts this poll' not in caplog.text
    h.down = True
    assert await h.starter.ready() is None


async def test_a_management_api_that_does_not_answer_starts_nothing(caplog: pytest.LogCaptureFixture) -> None:
    h = Harness(5)
    h.down = True
    assert await h.poll() == 0
    assert 'does not answer' in caplog.text
    h.down = False
    assert await h.poll() == 3


# --- A4: the command line and the Compose file (R4, R10) ---


def test_the_command_line() -> None:
    assert run_command(COMPOSE_FILE, 'factory-worker-0a1b2c3d') == [
        'docker',
        'compose',
        '-f',
        COMPOSE_FILE,
        'run',
        '--rm',
        '--no-deps',
        '--name',
        'factory-worker-0a1b2c3d',
        'factory-worker',
    ]


def test_the_project_name_is_composes() -> None:
    """R3: Compose's own view of the file names the project, without the services' env files (`.env.docker`); the
    project's `.env`, if there is one, is read, as `run` reads it."""
    assert config_command(COMPOSE_FILE) == [
        'docker',
        'compose',
        '-f',
        COMPOSE_FILE,
        'config',
        '--no-env-resolution',
        '--format',
        'json',
    ]


async def test_a_launch_is_named_with_8_hex_digits() -> None:
    h = Harness(1)
    await h.poll()
    [name] = h.launched()
    assert name.startswith('factory-worker-')
    assert len(name.removeprefix('factory-worker-')) == 8
    int(name.removeprefix('factory-worker-'), 16)


def test_dockers_times() -> None:
    assert parse_time('2026-11-02T16:34:46.123456789Z') == datetime(2026, 11, 2, 16, 34, 46, 123456, tzinfo=UTC)
    assert parse_time('0001-01-01T00:00:00Z') is None


def test_the_configuration_from_the_environment() -> None:
    config = Config.from_env(
        {
            'RABBITMQ_MANAGEMENT_URL': 'http://admin:admin@rabbitmq:15672',
            'FACTORY_WORKER_AMQP_URL': 'amqp://factory-worker:its-password@rabbitmq/',
            'FACTORY_STARTER_MAX_CONTAINERS': '5',
            'FACTORY_STARTER_DEADLINE_S': '60',
        }
    )
    assert (config.max_containers, config.deadline_s, config.poll_s, config.pool) == (5, 60, 2, 'default')
    assert config.compose_file == COMPOSE_FILE
    assert config.worker_credentials == WORKER_CREDENTIALS
    management = {'RABBITMQ_MANAGEMENT_URL': 'http://admin:admin@rabbitmq:15672'}
    for env in ({}, management, {**management, 'FACTORY_WORKER_AMQP_URL': 'amqp://rabbitmq/'}):
        with pytest.raises(SystemExit):
            Config.from_env(env)


def compose() -> dict[str, Any]:
    return yaml.safe_load((ROOT / 'docker' / 'docker-compose.yml').read_text())


def test_only_the_starter_mounts_the_socket() -> None:
    services = compose()['services']
    with_socket = [name for name, s in services.items() if 'docker.sock' in str(s)]  # a volume in any syntax
    assert with_socket == ['starter']
    starter = services['starter']
    assert '/var/run/docker.sock:/var/run/docker.sock' in starter['volumes']
    assert starter['init'] is True
    assert starter['restart'] == 'unless-stopped'
    assert starter['group_add'] == ['${DOCKER_GID:-987}']
    assert starter['entrypoint'] == ['python3', '-m', 'shibui_runtime.factory.starter']
    assert './:/home/richter/work/shibui/runtime/docker:ro' in starter['volumes']
    assert '../.env.docker:/home/richter/work/shibui/runtime/.env.docker:ro' in starter['volumes']
    assert starter['depends_on'] == {'rabbitmq': {'condition': 'service_healthy'}}


def test_the_worker_service() -> None:
    worker = compose()['services']['factory-worker']
    assert worker['profiles'] == ['worker']
    assert 'volumes' not in worker
    assert not any('DATABASE_URL' in item for item in worker['environment'])  # worker R25
    assert worker['entrypoint'] == ['python3', '-m', 'shibui_runtime.factory.worker']
    assert worker['init'] is True


def test_the_workers_reach_the_broker_and_nothing_else_of_the_factory() -> None:
    """Contracts R5a, worker R24."""
    file = compose()
    assert file['networks'] == {'workers': {'name': 'factory-workers'}}
    on_workers = [name for name, s in file['services'].items() if 'workers' in s.get('networks', [])]
    assert on_workers == ['rabbitmq', 'factory-worker']
    assert file['services']['factory-worker']['networks'] == ['workers']
    assert file['services']['rabbitmq']['networks'] == ['default', 'workers']


def test_the_worker_has_its_own_account_and_no_admin_password() -> None:
    """Contracts R5a: the same account in the worker's URL and in the starter's, and the admin password only from
    docker/.env, which no image and no job gets."""
    services = compose()['services']
    worker = dict(item.split('=', 1) for item in services['factory-worker']['environment'])
    starter = dict(item.split('=', 1) for item in services['starter']['environment'])
    assert worker['AMQP_URL'] == starter['FACTORY_WORKER_AMQP_URL'] == 'amqp://factory-worker:factory-worker@rabbitmq/'
    assert 'FACTORY_RABBITMQ_PASSWORD' not in str(services['factory-worker'])
    # M5 (store R23, api R24): neither Postgres's password nor the API's token, and no DATABASE_URL (worker R25)
    for name in ('FACTORY_POSTGRES_PASSWORD', 'FACTORY_API_TOKEN', 'DATABASE_URL'):
        assert name not in str(services['factory-worker']), name
    text = (ROOT / 'docker' / 'docker-compose.yml').read_text()
    assert 'admin:admin' not in text
    assert 'RABBITMQ_DEFAULT_PASS=${FACTORY_RABBITMQ_PASSWORD:?' in text
    assert 'docker/.env*' in (ROOT / '.dockerignore').read_text().splitlines()


def test_a_job_can_not_sniff_a_worker_or_guess_the_brokers_cookie() -> None:
    """Worker R24, contracts R5a: jobs share a bridge and have sudo, and the broker's distribution port is on it."""
    services = compose()['services']
    assert services['factory-worker']['cap_drop'] == ['NET_RAW']
    broker = dict(item.split('=', 1) for item in services['rabbitmq']['environment'])
    for name in ('RABBITMQ_SERVER_ADDITIONAL_ERL_ARGS', 'RABBITMQ_CTL_ERL_ARGS'):
        assert broker[name].startswith('-setcookie ${FACTORY_RABBITMQ_PASSWORD:?')


def test_the_image_has_the_docker_cli_and_its_compose_plugin() -> None:
    """R11: from Docker's apt repository, installed with the other apt packages."""
    dockerfile = (ROOT / 'Dockerfile').read_text()
    assert 'https://download.docker.com/linux/ubuntu' in dockerfile
    install = dockerfile[dockerfile.index('apt-get install -y --no-install-recommends \\') :]
    packages = install[: install.index('apt-get clean')].split()
    assert 'docker-ce-cli' in packages
    assert 'docker-compose-plugin' in packages


# --- A4, R3 to R8: the Docker CLI as DockerCli calls it, through a stub `docker` on PATH ---

STUB_DOCKER = """#!{python}
import json, os, sys, time
state = json.load(open(os.environ['STUB_STATE']))
with open(os.environ['STUB_LOG'], 'a') as log:
    log.write(json.dumps(sys.argv[1:]) + '\\n')
args = sys.argv[1:]
if args[0] == 'ps':
    if state.get('ps_code'):
        print('Cannot connect to the Docker daemon', file=sys.stderr)
        sys.exit(state['ps_code'])
    print('\\n'.join(state.get('ps', [])))
elif args[0] == 'inspect':
    print(json.dumps([state['inspect'][i] for i in args[1:] if i in state['inspect']]))
    missing = [i for i in args[1:] if i not in state['inspect']]
    for i in missing:  # inspect_errors: a line per ID, '' for none
        line = state.get('inspect_errors', {}).get(i, state.get('inspect_error') or 'error: no such object: ' + i)
        if line:
            print(line, file=sys.stderr)
    if missing:
        sys.exit(1)
elif args[:1] == ['compose'] and 'config' in args:
    if state.get('config_code'):
        print('no configuration file provided: not found', file=sys.stderr)
        sys.exit(state['config_code'])
    if 'config_out' in state:  # what Compose printed, as is
        print(state['config_out'])
    else:
        print(json.dumps({'name': state.get('project', 'factory'), 'services': {}}))
elif args[0] == 'compose':
    for line in state.get('lines', []):
        print(line, flush=True)
    sys.exit(state.get('code', 0))
elif args[0] == 'stop':
    time.sleep(state.get('stop_s', 0))
"""


class StubDocker:
    def __init__(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        self.state_file = tmp_path / 'state.json'
        self.log_file = tmp_path / 'calls.jsonl'
        docker = tmp_path / 'bin' / 'docker'
        docker.parent.mkdir()
        docker.write_text(STUB_DOCKER.replace('{python}', sys.executable))
        docker.chmod(0o755)
        monkeypatch.setenv('PATH', f'{docker.parent}:{os.environ["PATH"]}')
        monkeypatch.setenv('STUB_STATE', str(self.state_file))
        monkeypatch.setenv('STUB_LOG', str(self.log_file))
        self.set()

    def set(self, **state: Any) -> None:
        self.state_file.write_text(json.dumps(state))

    def calls(self) -> list[list[str]]:
        if not self.log_file.exists():
            return []
        return [json.loads(line) for line in self.log_file.read_text().splitlines()]


def inspected(name: str, status: str, started: str = '2026-11-02T16:34:46.123456789Z') -> dict[str, Any]:
    return {'Id': f'id-{name}', 'Name': f'/{name}', 'State': {'Status': status, 'StartedAt': started}}


@pytest.fixture
def stub(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> StubDocker:
    return StubDocker(tmp_path, monkeypatch)


async def test_the_workers_by_composes_labels(stub: StubDocker) -> None:
    """R3, R8: every container of the service, by Compose's labels for the compose file's project."""
    stub.set(
        ps=['id-factory-worker-a', 'id-factory-worker-b'],
        inspect={
            'id-factory-worker-a': inspected('factory-worker-a', 'running'),
            'id-factory-worker-b': inspected('factory-worker-b', 'exited'),
        },
    )
    containers = await DockerCli(COMPOSE_FILE).workers()
    assert stub.calls() == [
        config_command(COMPOSE_FILE)[1:],
        [
            'ps',
            '--all',
            '--quiet',
            '--no-trunc',
            '--filter',
            'label=com.docker.compose.project=factory',
            '--filter',
            'label=com.docker.compose.service=factory-worker',
        ],
        ['inspect', 'id-factory-worker-a', 'id-factory-worker-b'],
    ]
    started = datetime(2026, 11, 2, 16, 34, 46, 123456, tzinfo=UTC)
    assert containers == [
        Container('id-factory-worker-a', 'factory-worker-a', 'running', started),
        Container('id-factory-worker-b', 'factory-worker-b', 'exited', started),
    ]


async def test_a_container_gone_before_its_inspect_is_left_out(stub: StubDocker) -> None:
    """A worker removed by `--rm` between `docker ps` and `docker inspect` doesn't cost the poll."""
    stub.set(
        ps=['id-factory-worker-a', 'id-gone'], inspect={'id-factory-worker-a': inspected('factory-worker-a', 'running')}
    )
    assert [ct.name for ct in await DockerCli(COMPOSE_FILE).workers()] == ['factory-worker-a']


async def test_a_daemon_error_in_inspect_fails_the_listing(stub: StubDocker) -> None:
    """`docker inspect` prints `[]` and exits 1 when dockerd doesn't answer (checked on the host's Docker 29.9.2), as
    it does for a gone container: only an error that names a missing object is taken, or running workers would go
    uncounted and the starter past its maximum (R3, D2)."""
    unreachable = (
        'failed to connect to the docker API at unix:///var/run/docker.sock; check if the path is correct and if the '
        'daemon is running: dial unix /var/run/docker.sock: connect: no such file or directory'
    )
    stub.set(ps=['id-factory-worker-a', 'id-factory-worker-b'], inspect={}, inspect_error=unreachable)
    with pytest.raises(RuntimeError, match='failed to connect to the docker API'):
        await DockerCli(COMPOSE_FILE).workers()
    stub.set(
        ps=['id-factory-worker-a', 'id-gone'],
        inspect={'id-factory-worker-a': inspected('factory-worker-a', 'running')},
        inspect_error='Error response from daemon: No such container: id-gone',
    )
    assert [ct.name for ct in await DockerCli(COMPOSE_FILE).workers()] == ['factory-worker-a']


async def test_an_inspect_error_is_taken_only_when_every_line_names_a_missing_object(stub: StubDocker) -> None:
    """dockerd fails on one container and answers NotFound for another: one line of each, and A uncounted would put
    the starter past its maximum (R3, D2); an exit 1 that says nothing proves no container gone either."""
    unreachable = 'failed to connect to the docker API at unix:///var/run/docker.sock: connect: connection refused'
    stub.set(
        ps=['id-factory-worker-a', 'id-gone'],
        inspect={},
        inspect_errors={'id-factory-worker-a': unreachable, 'id-gone': 'error: no such object: id-gone'},
    )
    with pytest.raises(RuntimeError, match='failed to connect'):
        await DockerCli(COMPOSE_FILE).workers()
    stub.set(
        ps=['id-factory-worker-a', 'id-gone'],
        inspect={'id-factory-worker-a': inspected('factory-worker-a', 'running')},
        inspect_errors={'id-gone': ''},
    )
    with pytest.raises(RuntimeError, match='exited 1'):
        await DockerCli(COMPOSE_FILE).workers()


async def test_a_failed_listing_starts_nothing(caplog: pytest.LogCaptureFixture) -> None:
    """R3: a listing that fails (a failing `docker compose config` among its causes) starts nothing that poll and is
    logged; the next poll asks again."""
    h = Harness(3)

    async def failing() -> list[Container]:
        raise RuntimeError('`docker inspect` exited 1: failed to connect to the docker API')

    h.docker.workers = failing  # type: ignore[method-assign]
    assert await h.poll() == 0
    assert h.launched() == []
    assert 'listing the worker containers failed' in caplog.text


async def test_no_workers_and_a_failing_docker(stub: StubDocker) -> None:
    cli = DockerCli(COMPOSE_FILE)
    assert await cli.workers() == []
    assert [call[0] for call in stub.calls()] == ['compose', 'ps']  # no inspect without containers
    stub.set(ps_code=1)
    with pytest.raises(RuntimeError, match='exited 1: Cannot connect to the Docker daemon'):
        await cli.workers()


async def test_the_project_is_asked_once_and_named_by_compose(stub: StubDocker) -> None:
    """R3: the label filter takes the name Compose gives (here not the directory's, `docker`), asked at the first
    listing only; a `docker compose config` that fails raises and keeps nothing (the poll logs it and starts nothing:
    test_a_failed_listing_starts_nothing), and the next listing asks again."""
    stub.set(project='factory-2')
    cli = DockerCli(COMPOSE_FILE)
    await cli.workers()
    await cli.workers()
    calls = stub.calls()
    assert [call[:2] for call in calls] == [['compose', '-f'], ['ps', '--all'], ['ps', '--all']]
    assert all('label=com.docker.compose.project=factory-2' in call for call in calls[1:])
    failing = DockerCli(COMPOSE_FILE)
    stub.set(config_code=1)
    with pytest.raises(RuntimeError, match='exited 1: no configuration file provided'):
        await failing.workers()
    stub.set()
    await failing.workers()
    assert sum(1 for call in stub.calls() if call[:1] == ['compose']) == 3


@pytest.mark.parametrize(
    ('printed', 'error'),
    [
        ('{}', 'names no project'),
        ('{"name": ""}', 'names no project'),
        ('{"name": null}', 'names no project'),
        ('[]', 'names no project'),
        ('WARN[0000] not json', 'printed no JSON'),
    ],
)
async def test_an_answer_that_names_no_project_raises_and_keeps_nothing(
    stub: StubDocker, printed: str, error: str
) -> None:
    """R3: no label filter without a name (`project=None` would match no worker and exit 0, R7 and R8 lost unseen)."""
    cli = DockerCli(COMPOSE_FILE)
    stub.set(config_out=printed)
    with pytest.raises(RuntimeError, match=error):
        await cli.workers()
    assert [call[0] for call in stub.calls()] == ['compose']  # no listing without a name
    stub.set()
    await cli.workers()
    assert 'label=com.docker.compose.project=factory' in stub.calls()[-1]


async def test_the_launch_runs_the_command_line_and_its_output(stub: StubDocker) -> None:
    """R4, R5: the command line exactly, each line of the output, the exit code."""
    stub.set(lines=['taking one job', 'done'], code=4)
    lines: list[str] = []
    assert await DockerCli(COMPOSE_FILE).launch('factory-worker-0a1b2c3d', lines.append) == 4
    assert lines == ['taking one job', 'done']
    assert stub.calls() == [run_command(COMPOSE_FILE, 'factory-worker-0a1b2c3d')[1:]]


async def test_stop_and_remove(stub: StubDocker) -> None:
    cli = DockerCli(COMPOSE_FILE)
    await cli.stop('id-factory-worker-a')
    await cli.remove('id-factory-worker-b')
    assert stub.calls() == [['stop', 'id-factory-worker-a'], ['rm', 'id-factory-worker-b']]


async def test_a_docker_call_that_hangs_is_cut_off(stub: StubDocker) -> None:
    """R7, R8 work only while the poll does: a `docker stop` that doesn't return is killed after the time limit."""
    stub.set(stop_s=60)
    cli = DockerCli(COMPOSE_FILE, timeout_s=0.5)
    started = time.monotonic()
    with pytest.raises(RuntimeError, match='did not return within'):
        await cli.stop('id-factory-worker-a')
    assert time.monotonic() - started < 10


# --- A5: the workers' broker account (R9a) ---


async def test_the_account_is_made_before_every_launch() -> None:
    h = Harness(1)
    assert await h.poll() == 1
    expected = [
        ('/api/users/factory-worker', {'password': 'its-password', 'tags': ''}),
        (
            '/api/topic-permissions/%2F/factory-worker',
            {'exchange': c.EVENTS_EXCHANGE, 'write': c.WORKER_TOPIC_WRITE, 'read': c.WORKER_TOPIC_READ},
        ),
        (  # last: an account with vhost permissions and no topic permissions may use every routing key
            '/api/permissions/%2F/factory-worker',
            {'configure': c.WORKER_CONFIGURE, 'write': c.WORKER_WRITE, 'read': c.WORKER_READ},
        ),
    ]
    assert h.puts == expected
    assert h.launched()
    h.clock.t += 61
    assert await h.poll() == 1
    assert h.puts == expected * 2


async def test_no_job_no_account() -> None:
    h = Harness(0)
    assert await h.poll() == 0
    assert h.puts == []


async def test_a_failure_starts_nothing_and_is_asked_again(caplog: pytest.LogCaptureFixture) -> None:
    h = Harness(1)
    h.puts_fail = True
    with caplog.at_level('WARNING'):
        assert await h.poll() == 0
    assert 'the worker account' in caplog.text
    assert h.launched() == []
    h.puts_fail = False
    assert await h.poll() == 1
    assert len(h.puts) == 3


async def test_an_exit_with_3_during_the_accounts_calls_still_pauses(monkeypatch: pytest.MonkeyPatch) -> None:
    """R6: the calls are the one wait between the pause's check and the launches."""
    h = Harness(1)

    async def exits_meanwhile(*_: Any) -> None:
        h.starter.paused_until = h.clock() + 60

    monkeypatch.setattr(h.starter.management, 'ensure_worker_user', exits_meanwhile)
    assert await h.poll() == 0
    assert h.launched() == []


@pytest.mark.parametrize('password', ['s3cret#rest', '123#rest', 's3cret/rest', 's3cret?rest'])
def test_a_url_with_a_bad_password_fails_without_quoting_it(password: str) -> None:
    """A `#`, `/` or `?` ends the URL's authority, so `urlsplit` would read the password's start as a port, and quote it
    in its error, or as part of a URL "without its credentials"."""
    with pytest.raises(ValueError, match='unencoded') as caught:
        split_credentials(f'amqp://admin:{password}@rabbitmq/')
    assert password[:3] not in str(caught.value)


def test_the_workers_credentials_are_decoded_as_its_client_decodes_them() -> None:
    """The worker logs in with the decoded password: the account has to have that one."""
    env = {
        'RABBITMQ_MANAGEMENT_URL': 'http://admin:admin@rabbitmq:15672',
        'FACTORY_WORKER_AMQP_URL': 'amqp://factory-worker:p%40ss@rabbitmq/',
    }
    assert Config.from_env(env).worker_credentials == ('factory-worker', 'p@ss')


@pytest.mark.parametrize(
    'url', ['amqp://factory-worker@rabbitmq/', 'amqp://monitor:other@rabbitmq/', 'amqp://admin:other@rabbitmq/']
)
def test_a_worker_url_without_a_password_or_with_a_privileged_user_is_refused(url: str) -> None:
    """R9a overwrites the user it names, so the management API's or the orchestrator's would lose its rights."""
    env = {'RABBITMQ_MANAGEMENT_URL': 'http://monitor:x@rabbitmq:15672', 'FACTORY_WORKER_AMQP_URL': url}
    with pytest.raises(SystemExit):
        Config.from_env(env)
