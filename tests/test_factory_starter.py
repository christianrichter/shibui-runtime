"""The starter (docs/specs/starter.md A1 to A6), with a stubbed management API. The shared loop's rules (A1 to A3, A5,
A6's) run on both backends: the fake Docker and the k8s backend over a stub `kubectl` (tests/factory_starter.py). The
Compose backend's calls (A4, R18) go through a stub `docker` on PATH; the k8s backend's own are in
test_factory_starter_k8s.py."""

from __future__ import annotations

import json
import logging
import os
import sys
import time
from collections.abc import AsyncIterator
from collections.abc import Awaitable
from collections.abc import Callable
from datetime import UTC
from datetime import datetime
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest
import yaml

from shibui_runtime.factory import contracts as c
from shibui_runtime.factory.management import split_credentials
from shibui_runtime.factory.starter.backend import LaunchEnd
from shibui_runtime.factory.starter.backend import Worker
from shibui_runtime.factory.starter.docker import DockerCli
from shibui_runtime.factory.starter.docker import config_command
from shibui_runtime.factory.starter.docker import parse_time
from shibui_runtime.factory.starter.docker import run_command
from shibui_runtime.factory.starter.main import Config
from tests.factory_starter import COMPOSE_FILE
from tests.factory_starter import NOW
from tests.factory_starter import WORKER_CREDENTIALS
from tests.factory_starter import Harness
from tests.factory_starter import harness

ROOT = Path(__file__).resolve().parents[1]

Make = Callable[..., Awaitable[Harness]]


@pytest.fixture(params=['fake-docker', 'stub-kubectl'])
async def make(request: pytest.FixtureRequest, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[Make]:
    """The shared loop on either backend (starter D8: one set of rules)."""
    made: list[Harness] = []

    async def make_(ready: int | None = 0, *, max_containers: int = 3, deadline_s: float = 16_200) -> Harness:
        h = await harness(
            request.param,
            tmp_path / f'k8s-{len(made)}',
            monkeypatch,
            ready,
            max_containers=max_containers,
            deadline_s=deadline_s,
        )
        made.append(h)
        return h

    yield make_
    for h in made:
        await h.close()


# --- A1: the launches (R3) ---


@pytest.mark.parametrize(
    ('ready', 'running', 'maximum', 'expected'),
    [(0, 0, 3, 0), (1, 0, 3, 1), (5, 0, 3, 3), (5, 2, 3, 1), (5, 3, 3, 0), (2, 1, 5, 2), (1, 4, 3, 0)],
)
async def test_the_launches_never_pass_the_maximum(
    make: Make, ready: int, running: int, maximum: int, expected: int
) -> None:
    h = await make(ready, max_containers=maximum)
    for i in range(running):
        h.fleet.add(f'factory-worker-other{i}')  # taken over: started by someone else (R8)
    assert await h.poll() == expected
    assert len(h.launched()) == expected


async def test_a_starting_container_counts_against_the_queue_for_60_seconds(make: Make) -> None:
    h = await make(2, max_containers=6)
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
        await h.exit(name, 0)
    assert h.starter.launches == {}


async def test_its_own_workers_count_before_they_are_listed(make: Make) -> None:
    """R3 (M5, D8): its own launches not listed yet count as running and starting, without a time limit."""
    h = await make(5)
    h.fleet.hold_launches()  # not listed yet (on k8s: their `kubectl create` hasn't returned)
    assert await h.poll() == 3
    h.clock.t += 61
    assert await h.poll() == 0


async def test_a_launch_not_listed_yet_counts_as_starting_without_a_time_limit(make: Make) -> None:
    """R3 (M5, D8): its own launches whose names aren't listed yet count as starting, however long ago they began."""
    h = await make(2, max_containers=6)
    h.fleet.hold_launches()
    assert await h.poll() == 2
    h.clock.t += 120
    assert await h.poll() == 0  # still starting: the two messages are theirs
    h.ready = 3
    assert await h.poll() == 1
    await h.release_launches()
    assert len(h.launched()) == 3
    assert await h.poll() == 0  # listed now, started at their release: starting for 60 s more


async def test_a_listed_worker_without_a_start_counts_as_starting_own_or_taken_over(make: Make) -> None:
    """R3 (M5, D8): a worker whose container hasn't started counts as starting, whoever launched it."""
    h = await make(1, max_containers=6)
    h.fleet.add('factory-worker-pulling', created_age_s=120, started_age_s=None, reason='ContainerCreating')
    assert await h.poll() == 0  # taken over, without a start: the message is its
    h.ready = 2
    h.fleet.unstarted_launches()
    assert await h.poll() == 1
    h.clock.t += 120
    assert await h.poll() == 0  # its own, listed without a start 120 s after its launch: still starting


async def test_a_worker_started_60_seconds_ago_no_longer_counts_as_starting(make: Make) -> None:
    """R3 (M5, D8): by the start the backend lists."""
    h = await make(1, max_containers=6)
    h.fleet.add('factory-worker-a', created_age_s=70, started_age_s=59)
    assert await h.poll() == 0
    h.clock.t += 1
    assert await h.poll() == 1


# --- A2: the pause, the deadline, the takeover (R6 to R8, R17) ---


async def test_an_exit_with_3_pauses_the_launches_for_60_seconds(make: Make, caplog: pytest.LogCaptureFixture) -> None:
    h = await make(1)
    assert await h.poll() == 1
    [name] = h.launched()
    await h.exit(name, 3)
    assert 'the configuration check failed' in caplog.text
    h.clock.t += 59
    assert await h.poll() == 0  # the job is still in the queue
    h.clock.t += 2
    assert await h.poll() == 1


async def test_exit_codes_are_logged_with_their_meaning(make: Make, caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.INFO)
    h = await make(1)
    await h.poll()
    [name] = h.launched()
    await h.exit(name, 1)
    assert f'{name} | taking one job' in caplog.text  # R5: its output, prefixed
    assert f'{name} exited 1 (`failed` sent, or `docker compose` itself failed' in caplog.text


async def test_a_worker_past_the_deadline_is_stopped_once(make: Make) -> None:
    """R7 (M5, D8): the seconds count from the worker's creation."""
    h = await make(0, deadline_s=60)
    h.fleet.add('factory-worker-old', created_age_s=61, started_age_s=60)
    h.fleet.add('factory-worker-young', created_age_s=30, started_age_s=29)
    await h.poll()
    await h.poll()
    assert h.fleet.stopped() == ['factory-worker-old']


async def test_the_deadline_counts_from_the_creation_a_worker_without_a_start_included(
    make: Make, caplog: pytest.LogCaptureFixture
) -> None:
    """R7 (M5, D8): a worker stuck before its start is stopped at the deadline too, and R7's stop pauses nothing."""
    h = await make(3, max_containers=6, deadline_s=60)
    h.fleet.add('factory-worker-late', created_age_s=61, started_age_s=10)
    h.fleet.add('factory-worker-stuck', created_age_s=61, started_age_s=None, reason='ErrImagePull')
    h.fleet.add('factory-worker-young', created_age_s=59, started_age_s=None, reason='ErrImagePull')
    assert await h.poll() == 0  # all three starting, and listed until they are gone: the messages are theirs
    assert sorted(h.fleet.stopped()) == ['factory-worker-late', 'factory-worker-stuck']
    assert 'factory-worker-stuck was created 61 s ago, past the deadline of 60 s' in caplog.text
    assert 'has not started' not in caplog.text
    h.ready = 4
    assert await h.poll() == 1  # no pause


async def test_a_worker_not_started_after_5_minutes_is_stopped_and_its_own_launch_pauses(
    make: Make, caplog: pytest.LogCaptureFixture
) -> None:
    """R17, D9: its message stays queued, and launches pause for 60 s, as after an exit with 3."""
    h = await make(1)
    h.fleet.unstarted_launches()
    assert await h.poll() == 1
    [name] = h.launched()
    h.clock.t += 299
    assert await h.poll() == 0  # starting: the message is its
    assert h.fleet.stopped() == []
    h.clock.t += 1
    h.ready = 2
    assert await h.poll() == 0  # R17's stop, and the pause from this poll on
    assert h.fleet.stopped() == [name]
    assert f'{name} has not started 300 s after its creation (' in caplog.text
    assert 'no launch for 60 s' in caplog.text
    await h.gone(name)
    h.clock.t += 59
    assert await h.poll() == 0
    h.clock.t += 2
    assert await h.poll() == 2


async def test_a_failed_r17_stop_is_tried_again_and_pauses_the_launches_once(
    make: Make, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """R17: launches pause for 60 s; a stop that fails is logged and tried again at the next poll (as R7's), and the
    retry doesn't move the pause."""
    h = await make(1)
    h.fleet.unstarted_launches()
    assert await h.poll() == 1
    [name] = h.launched()

    async def failing(worker: Worker) -> None:
        raise RuntimeError('`kubectl delete job` exited 1: the server is currently unable to handle the request')

    monkeypatch.setattr(h.starter.backend, 'stop', failing)
    h.clock.t += 300
    await h.poll()
    paused_until = h.clock() + 60
    assert h.starter.paused_until == paused_until
    h.clock.t += 2
    await h.poll()
    assert caplog.text.count(f'stopping {name} failed') == 2
    assert caplog.text.count('no launch for 60 s') == 1
    assert f'{name} has not started 302 s after its creation (' in caplog.text
    assert 'stopping it again' in caplog.text
    assert h.starter.paused_until == paused_until


async def test_a_taken_over_worker_not_started_is_stopped_without_a_pause(
    make: Make, caplog: pytest.LogCaptureFixture
) -> None:
    """R17, D6: a worker taken over at a restart is stopped the same way, and pauses nothing."""
    h = await make(2)
    h.fleet.add('factory-worker-pulling', created_age_s=300, started_age_s=None, reason='ImagePullBackOff')
    assert await h.poll() == 1  # stopped, still listed until it is gone, and no pause
    assert h.fleet.stopped() == ['factory-worker-pulling']
    assert (
        'factory-worker-pulling, taken over, has not started 300 s after its creation (ImagePullBackOff)' in caplog.text
    )
    await h.poll()
    assert h.fleet.stopped() == ['factory-worker-pulling']  # once


async def test_a_launch_without_an_exit_code_is_logged_with_its_reason_and_pauses_nothing(
    make: Make, caplog: pytest.LogCaptureFixture
) -> None:
    """R5 (M5, D8)."""
    h = await make(1)
    assert await h.poll() == 1
    [name] = h.launched()
    await h.gone(name)
    assert f'{name} ended without an exit code: the Job or its pod is gone' in caplog.text
    assert await h.poll() == 1


async def test_the_takeover_counts_running_workers_and_removes_exited_ones(make: Make) -> None:
    """R8, D5; R3 (M5, D8) and R18: a worker without a start (Compose: `created`) counts as running and starting."""
    h = await make(3)
    h.fleet.add('factory-worker-a')
    h.fleet.add('factory-worker-b', finished=True)
    h.fleet.add('factory-worker-c', started_age_s=None)
    assert await h.poll() == 1
    assert 'factory-worker-b' in h.fleet.removed()
    assert 'factory-worker-c' not in h.fleet.removed()


async def test_its_own_exited_launch_is_left_to_its_launch(make: Make) -> None:
    """D5: a finished worker whose launch hasn't returned yet is its own launch's (Compose: `--rm` removes it); only
    one left behind is removed."""
    h = await make(1)
    assert await h.poll() == 1
    [name] = h.launched()
    h.fleet.finish(name)  # the worker exited; its launch hasn't returned yet
    h.ready = 0
    await h.poll()
    assert name not in h.fleet.removed()
    await h.release(name)  # its launch returned, the worker left behind
    await h.poll()
    assert name in h.fleet.removed()


# --- A3: the management API (R2) ---


async def test_a_missing_queue_counts_0(make: Make, caplog: pytest.LogCaptureFixture) -> None:
    h = await make(None)
    assert await h.starter.ready() == 0  # not None: the management API answered
    assert await h.poll() == 0
    assert 'nothing starts this poll' not in caplog.text
    h.down = True
    assert await h.starter.ready() is None


async def test_a_management_api_that_does_not_answer_starts_nothing(
    make: Make, caplog: pytest.LogCaptureFixture
) -> None:
    h = await make(5)
    h.down = True
    assert await h.poll() == 0
    assert 'does not answer' in caplog.text
    h.down = False
    assert await h.poll() == 3


async def test_a_failed_listing_starts_nothing(make: Make, caplog: pytest.LogCaptureFixture) -> None:
    """R3: a listing that fails (a failing `docker compose config` among its causes on Compose) starts nothing that
    poll and is logged; the next poll asks again."""
    h = await make(3)
    h.fleet.fail_listing()
    assert await h.poll() == 0
    assert h.launched() == []
    assert 'listing the worker containers failed' in caplog.text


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


async def test_a_launch_is_named_with_8_hex_digits(make: Make) -> None:
    h = await make(1)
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
    assert config.backend == 'compose'  # R12: the default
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


# --- A4, R3 to R8, R18: the Docker CLI as DockerCli calls it, through a stub `docker` on PATH ---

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


CREATED = '2026-11-02T16:34:45.987654321Z'
STARTED = '2026-11-02T16:34:46.123456789Z'
NEVER = '0001-01-01T00:00:00Z'  # Docker's StartedAt for a container that never started


def inspected(
    name: str, status: str, started: str = STARTED, *, created: str = CREATED, code: int = 0
) -> dict[str, Any]:
    return {
        'Id': f'id-{name}',
        'Name': f'/{name}',
        'Created': created,
        'State': {'Status': status, 'StartedAt': started, 'ExitCode': code},
    }


def docker_time(at: datetime) -> str:
    return at.strftime('%Y-%m-%dT%H:%M:%S.000000000Z')


@pytest.fixture
def stub(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> StubDocker:
    return StubDocker(tmp_path, monkeypatch)


async def test_the_workers_by_composes_labels(stub: StubDocker) -> None:
    """R3, R8: every container of the service, by Compose's labels for the compose file's project; R18: its creation,
    its start, whether it has finished, its exit code once it has."""
    stub.set(
        ps=['id-factory-worker-a', 'id-factory-worker-b'],
        inspect={
            'id-factory-worker-a': inspected('factory-worker-a', 'running'),
            'id-factory-worker-b': inspected('factory-worker-b', 'exited', code=4),
        },
    )
    workers = await DockerCli(COMPOSE_FILE).workers()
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
    created = datetime(2026, 11, 2, 16, 34, 45, 987654, tzinfo=UTC)
    started = datetime(2026, 11, 2, 16, 34, 46, 123456, tzinfo=UTC)
    assert workers == [
        Worker('factory-worker-a', created, started, False, None, '', 'id-factory-worker-a'),
        Worker('factory-worker-b', created, started, True, 4, '', 'id-factory-worker-b'),
    ]


async def test_dockers_states_as_r18_counts_them(stub: StubDocker) -> None:
    """R18: `exited`, `dead` and `removing` have finished; `created`, `running`, `paused` and `restarting` haven't. A
    container that never started has no start, and the reason R17 logs."""
    states = {
        'created': inspected('factory-worker-created', 'created', NEVER),
        'running': inspected('factory-worker-running', 'running'),
        'paused': inspected('factory-worker-paused', 'paused'),
        'restarting': inspected('factory-worker-restarting', 'restarting'),
        'exited': inspected('factory-worker-exited', 'exited', code=3),
        'dead': inspected('factory-worker-dead', 'dead', code=137),
        'removing': inspected('factory-worker-removing', 'removing', code=143),
    }
    stub.set(ps=[data['Id'] for data in states.values()], inspect={data['Id']: data for data in states.values()})
    listed = await DockerCli(COMPOSE_FILE).workers()
    workers = {worker.name.removeprefix('factory-worker-'): worker for worker in listed}
    assert {name for name, worker in workers.items() if worker.finished} == {'exited', 'dead', 'removing'}
    assert {name: worker.exit_code for name, worker in workers.items() if worker.exit_code is not None} == {
        'exited': 3,
        'dead': 137,
        'removing': 143,
    }
    assert workers['created'].started is None
    assert workers['created'].reason == 'its container never started (`created`)'
    others = [worker for name, worker in workers.items() if name != 'created']
    assert all(worker.started is not None and worker.reason == '' for worker in others)


async def test_a_container_without_a_creation_time_fails_the_listing(stub: StubDocker) -> None:
    """R18: the deadline counts from the creation (R7), so a listing without one counts nothing (R3)."""
    data = inspected('factory-worker-a', 'running', created='')
    stub.set(ps=['id-factory-worker-a'], inspect={'id-factory-worker-a': data})
    with pytest.raises(RuntimeError, match='no creation time'):
        await DockerCli(COMPOSE_FILE).workers()


async def test_a_container_left_in_created_is_removed_with_rm_f_after_5_minutes(
    stub: StubDocker, caplog: pytest.LogCaptureFixture
) -> None:
    """R17, R18: `docker stop` would leave it where it is; taken over, it pauses nothing."""
    h = Harness(DockerCli(COMPOSE_FILE))
    created = docker_time(h.clock.utcnow() - timedelta(seconds=299))
    data = inspected('factory-worker-a', 'created', NEVER, created=created)
    stub.set(ps=['id-factory-worker-a'], inspect={'id-factory-worker-a': data})
    await h.poll()
    assert ['rm', '-f', 'id-factory-worker-a'] not in stub.calls()
    h.clock.t += 1
    await h.poll()
    h.clock.t += 2
    await h.poll()  # still listed, as the stub doesn't remove it: stopped once
    assert stub.calls().count(['rm', '-f', 'id-factory-worker-a']) == 1
    assert ['stop', 'id-factory-worker-a'] not in stub.calls()
    assert (
        'factory-worker-a, taken over, has not started 300 s after its creation '
        '(its container never started (`created`))' in caplog.text
    )
    assert h.starter.paused_until == 0
    await h.close()


async def test_r7_on_a_container_left_in_created_is_rm_f_once(stub: StubDocker) -> None:
    """R7, R18 (Christian, Nov 10 2026): with a deadline under 5 minutes, R7 stops it first, with `docker rm -f`."""
    h = Harness(DockerCli(COMPOSE_FILE), deadline_s=60)
    created = docker_time(h.clock.utcnow() - timedelta(seconds=61))
    data = inspected('factory-worker-a', 'created', NEVER, created=created)
    stub.set(ps=['id-factory-worker-a'], inspect={'id-factory-worker-a': data})
    await h.poll()
    await h.poll()
    assert [call for call in stub.calls() if call[0] in ('rm', 'stop')] == [['rm', '-f', 'id-factory-worker-a']]
    await h.close()


async def test_a_started_containers_stop_is_still_docker_stop(stub: StubDocker) -> None:
    """R7: a container that started is stopped with `docker stop`, so the worker gets SIGTERM first."""
    h = Harness(DockerCli(COMPOSE_FILE), deadline_s=60)
    created = docker_time(h.clock.utcnow() - timedelta(seconds=61))
    data = inspected('factory-worker-a', 'running', created=created)
    stub.set(ps=['id-factory-worker-a'], inspect={'id-factory-worker-a': data})
    await h.poll()
    assert [call for call in stub.calls() if call[0] in ('rm', 'stop')] == [['stop', 'id-factory-worker-a']]
    await h.close()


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
    assert await DockerCli(COMPOSE_FILE).launch('factory-worker-0a1b2c3d', lines.append) == LaunchEnd(4)
    assert lines == ['taking one job', 'done']
    assert stub.calls() == [run_command(COMPOSE_FILE, 'factory-worker-0a1b2c3d')[1:]]


def listed(name: str, *, started: bool = True) -> Worker:
    return Worker(name, NOW, NOW if started else None, False, id=f'id-{name}')


async def test_stop_and_remove(stub: StubDocker) -> None:
    """R7, R17, R18, R8."""
    cli = DockerCli(COMPOSE_FILE)
    await cli.stop(listed('factory-worker-a'))
    await cli.stop(listed('factory-worker-c', started=False))
    await cli.remove(listed('factory-worker-b'))
    assert stub.calls() == [
        ['stop', 'id-factory-worker-a'],
        ['rm', '-f', 'id-factory-worker-c'],
        ['rm', 'id-factory-worker-b'],
    ]


async def test_a_docker_call_that_hangs_is_cut_off(stub: StubDocker) -> None:
    """R7, R8 work only while the poll does: a `docker stop` that doesn't return is killed after the time limit."""
    stub.set(stop_s=60)
    cli = DockerCli(COMPOSE_FILE, timeout_s=0.5)
    started = time.monotonic()
    with pytest.raises(RuntimeError, match='did not return within'):
        await cli.stop(listed('factory-worker-a'))
    assert time.monotonic() - started < 10


# --- A5: the workers' broker account (R9a) ---


async def test_the_account_is_made_before_every_launch(make: Make) -> None:
    h = await make(1)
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


async def test_no_job_no_account(make: Make) -> None:
    h = await make(0)
    assert await h.poll() == 0
    assert h.puts == []


async def test_a_failure_starts_nothing_and_is_asked_again(make: Make, caplog: pytest.LogCaptureFixture) -> None:
    h = await make(1)
    h.puts_fail = True
    with caplog.at_level('WARNING'):
        assert await h.poll() == 0
    assert 'the worker account' in caplog.text
    assert h.launched() == []
    h.puts_fail = False
    assert await h.poll() == 1
    assert len(h.puts) == 3


async def test_an_exit_with_3_during_the_accounts_calls_still_pauses(
    make: Make, monkeypatch: pytest.MonkeyPatch
) -> None:
    """R6: the calls are the one wait between the pause's check and the launches."""
    h = await make(1)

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
