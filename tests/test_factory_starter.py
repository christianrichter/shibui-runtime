"""The starter (docs/specs/starter.md A1 to A6), with a stubbed management API. The shared loop's rules (A1 to A3, A5,
A6's) run on the k8s backend over a stub `kubectl` (tests/factory_starter.py); the backend's own calls are in
test_factory_starter_k8s.py."""

from __future__ import annotations

import logging
from collections.abc import AsyncIterator
from collections.abc import Awaitable
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from shibui_runtime.factory import contracts as c
from shibui_runtime.factory.management import split_credentials
from shibui_runtime.factory.starter.backend import Worker
from shibui_runtime.factory.starter.main import Config
from tests.factory_starter import WORKER_CREDENTIALS
from tests.factory_starter import Harness
from tests.factory_starter import harness

TEMPLATE_PATH = '/home/richter/factory/k8s/worker-job.yaml'  # k8s R4's FACTORY_K8S_JOB_TEMPLATE

Make = Callable[..., Awaitable[Harness]]


@pytest.fixture
async def make(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[Make]:
    """The shared loop on the k8s backend (starter D8)."""
    made: list[Harness] = []

    async def make_(ready: int | None = 0, *, max_containers: int = 3, deadline_s: float = 16_200) -> Harness:
        h = await harness(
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
    assert f'{name} exited 1 (`failed` sent)' in caplog.text  # worker R22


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
    """R8, D5; R3 (M5, D8): a worker without a start (a Job without a pod) counts as running and starting."""
    h = await make(3)
    h.fleet.add('factory-worker-a')
    h.fleet.add('factory-worker-b', finished=True)
    h.fleet.add('factory-worker-c', started_age_s=None)
    assert await h.poll() == 1
    assert 'factory-worker-b' in h.fleet.removed()
    assert 'factory-worker-c' not in h.fleet.removed()


async def test_its_own_exited_launch_is_left_to_its_launch(make: Make) -> None:
    """D5: a finished worker whose launch hasn't returned yet is its own launch's; only one left behind is removed."""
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
    """R3, A4: a listing that fails starts nothing that poll and is logged; the next poll asks again."""
    h = await make(3)
    h.fleet.fail_listing()
    assert await h.poll() == 0
    assert h.launched() == []
    assert 'listing the worker containers failed' in caplog.text


# --- A4: the worker's name (R4); the configuration (R1, R12) ---


async def test_a_launch_is_named_with_8_hex_digits(make: Make) -> None:
    h = await make(1)
    await h.poll()
    [name] = h.launched()
    assert name.startswith('factory-worker-')
    assert len(name.removeprefix('factory-worker-')) == 8
    int(name.removeprefix('factory-worker-'), 16)


def test_the_configuration_from_the_environment() -> None:
    """R1, R12: the two URLs and the worker's Job template are required; a missing template fails the start, naming
    the variable."""
    management = {'RABBITMQ_MANAGEMENT_URL': 'http://admin:admin@rabbitmq:15672'}
    both = {**management, 'FACTORY_WORKER_AMQP_URL': 'amqp://factory-worker:its-password@rabbitmq/'}
    config = Config.from_env(
        {
            **both,
            'FACTORY_K8S_JOB_TEMPLATE': TEMPLATE_PATH,
            'FACTORY_STARTER_MAX_CONTAINERS': '5',
            'FACTORY_STARTER_DEADLINE_S': '60',
        }
    )
    assert (config.max_containers, config.deadline_s, config.poll_s, config.pool) == (5, 60, 2, 'default')
    assert (config.k8s_job_template, config.k8s_namespace) == (TEMPLATE_PATH, '')
    assert config.worker_credentials == WORKER_CREDENTIALS
    with pytest.raises(SystemExit, match=r'missing configuration: FACTORY_K8S_JOB_TEMPLATE$'):
        Config.from_env(both)
    no_password = {
        **management,
        'FACTORY_WORKER_AMQP_URL': 'amqp://rabbitmq/',
        'FACTORY_K8S_JOB_TEMPLATE': TEMPLATE_PATH,
    }
    for env in ({}, management, no_password):
        with pytest.raises(SystemExit):
            Config.from_env(env)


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
        'FACTORY_K8S_JOB_TEMPLATE': TEMPLATE_PATH,
    }
    assert Config.from_env(env).worker_credentials == ('factory-worker', 'p@ss')


@pytest.mark.parametrize(
    'url', ['amqp://factory-worker@rabbitmq/', 'amqp://monitor:other@rabbitmq/', 'amqp://admin:other@rabbitmq/']
)
def test_a_worker_url_without_a_password_or_with_a_privileged_user_is_refused(url: str) -> None:
    """R9a overwrites the user it names, so the management API's or the orchestrator's would lose its rights."""
    env = {
        'RABBITMQ_MANAGEMENT_URL': 'http://monitor:x@rabbitmq:15672',
        'FACTORY_WORKER_AMQP_URL': url,
        'FACTORY_K8S_JOB_TEMPLATE': TEMPLATE_PATH,
    }
    with pytest.raises(SystemExit, match='FACTORY_WORKER_AMQP_URL names'):
        Config.from_env(env)
