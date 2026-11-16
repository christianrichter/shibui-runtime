"""The Linear adapter's configuration and endpoint (docs/specs/linear.md A1: R1, R3 to R6, and R18b's hand-off of a
repeated `prompted` delivery, D22), against Christian's three redacted payloads: a mention's `created` and a held
reply's `prompted` (Nov 8 2026) and the spike's stop (Nov 5 2026), with Christian's, his organization's, the app
user's and the OAuth client's IDs replaced by the fakes of `tests/factory_linear.py`."""

from __future__ import annotations

import json
import logging
from collections.abc import AsyncIterator
from dataclasses import dataclass
from dataclasses import field
from datetime import UTC
from datetime import datetime
from datetime import timedelta
from typing import Any
from uuid import uuid4

import httpx
import pytest

from shibui_runtime.factory.linear.main import REQUIRED
from shibui_runtime.factory.linear.main import Config
from shibui_runtime.factory.linear.record import MemoryLinearRecord
from shibui_runtime.factory.linear.webhook import MAX_BODY
from shibui_runtime.factory.linear.webhook import create_app
from shibui_runtime.factory.store import StoreUnavailableError
from tests.factory_http import API_TOKEN
from tests.factory_linear import APP_USER
from tests.factory_linear import HELD_REPLY
from tests.factory_linear import MENTION
from tests.factory_linear import OAUTH_CLIENT
from tests.factory_linear import ORGANIZATION
from tests.factory_linear import OWNER
from tests.factory_linear import STOP
from tests.factory_linear import WEBHOOK_SECRET
from tests.factory_linear import FakeApi
from tests.factory_linear import deliver
from tests.factory_linear import delivery
from tests.factory_linear import ignore
from tests.factory_linear import job_view
from tests.factory_linear import load_payload
from tests.factory_linear import message_view
from tests.factory_linear import sign
from tests.factory_linear import timeline

NOW = datetime(2026, 11, 8, 21, 40, tzinfo=UTC)
FIXTURES = (MENTION, HELD_REPLY, STOP)


class Fixed:
    """A clock that stands still until a test moves it: the 60 seconds of R4 to the millisecond."""

    def __init__(self, at: datetime) -> None:
        self.at = at

    def __call__(self) -> datetime:
        return self.at

    def advance(self, seconds: float) -> None:
        self.at += timedelta(seconds=seconds)


ENV = {
    'DATABASE_URL': 'postgresql://factory:factory@postgres/factory',
    'FACTORY_API_URL': 'http://api:8000',
    'LINEAR_CLIENT_ID': 'client-id-7f1d2c',
    'LINEAR_CLIENT_SECRET': 'client-secret-b8a3e09c',
    'LINEAR_WEBHOOK_SECRET': WEBHOOK_SECRET,
    'LINEAR_OWNER_ID': OWNER,
    'FACTORY_API_TOKEN': API_TOKEN,  # R1, R48 (M5)
}


# --- R1: the configuration ---


@pytest.mark.parametrize('name', REQUIRED)
def test_each_missing_variable_exits_and_names_it(name: str) -> None:
    for env in ({k: v for k, v in ENV.items() if k != name}, ENV | {name: ''}):
        with pytest.raises(SystemExit) as stopped:
            Config.from_env(env)
        assert stopped.value.code == f'missing configuration: {name}'


def test_the_defaults_and_their_values() -> None:
    config = Config.from_env(ENV)
    assert (config.port, config.poll_s, config.sweep_s) == (8010, 5.0, 60.0)
    assert (config.api_url, config.owner_id, config.webhook_secret) == ('http://api:8000', OWNER, WEBHOOK_SECRET)
    shown = repr(config)
    for secret in (ENV['LINEAR_CLIENT_ID'], ENV['LINEAR_CLIENT_SECRET'], WEBHOOK_SECRET, OWNER, ENV['DATABASE_URL']):
        assert secret not in shown
    assert config.api_token == API_TOKEN
    assert API_TOKEN not in shown  # R48 (M5)
    set_ = {'FACTORY_LINEAR_PORT': '8011', 'FACTORY_LINEAR_POLL_S': '0.5', 'FACTORY_LINEAR_SWEEP_S': '120'}
    config = Config.from_env(ENV | set_)
    assert (config.port, config.poll_s, config.sweep_s) == (8011, 0.5, 120.0)


@pytest.mark.parametrize(
    ('name', 'value'),
    [
        ('FACTORY_LINEAR_PORT', '0'),
        ('FACTORY_LINEAR_PORT', '-1'),
        ('FACTORY_LINEAR_PORT', '80.5'),
        ('FACTORY_LINEAR_PORT', 'http'),
        ('FACTORY_LINEAR_POLL_S', '0'),
        ('FACTORY_LINEAR_POLL_S', 'soon'),
        ('FACTORY_LINEAR_POLL_S', 'nan'),
        ('FACTORY_LINEAR_SWEEP_S', '-60'),
        ('FACTORY_LINEAR_SWEEP_S', 'inf'),
    ],
)
def test_a_bad_port_or_interval_exits_and_names_it(name: str, value: str) -> None:
    with pytest.raises(SystemExit) as stopped:
        Config.from_env(ENV | {name: value})
    assert str(stopped.value.code).startswith(f'{name} must be a positive')
    assert value not in str(stopped.value.code)


# --- the fixtures: Christian's payloads ---


def at(payload: dict[str, Any], path: str) -> Any:
    node: Any = payload
    for name in path.split('.'):
        node = node[int(name)] if isinstance(node, list) else node[name]
    return node


R6_PATHS = (
    'agentActivity.id',
    'agentActivity.createdAt',
    'agentActivity.userId',
    'agentActivity.signal',
    'agentActivity.content.body',
    'agentSession.id',
    'agentSession.url',
    'agentSession.creatorId',
    'agentSession.issue.id',
    'agentSession.issue.identifier',
)


@pytest.mark.parametrize('name', FIXTURES)
def test_the_fixtures_hold_r6s_fields_at_t16s_paths(name: str) -> None:
    payload = load_payload(name)
    assert payload['type'] == 'AgentSessionEvent'
    for path in R6_PATHS:
        value = at(payload, path)
        assert value is None or isinstance(value, str), path
        if path != 'agentActivity.signal':
            assert value, path


@pytest.mark.parametrize('name', FIXTURES)
def test_the_fixtures_ids_are_the_fakes(name: str) -> None:
    """Christian's user ID, the organization, the app user and the OAuth client are fakes wherever they stood;
    nothing but the fakes stands in their place."""
    payload = load_payload(name)
    owner_paths = [
        'agentSession.creatorId',
        'agentSession.creator.id',
        'agentActivity.userId',
        'agentActivity.user.id',
    ]
    if name != STOP:  # the stop's comment carries no userId, as it came
        owner_paths += ['agentSession.comment.userId']
    for path in owner_paths:
        assert at(payload, path) == OWNER, path
    for path in ('organizationId', 'agentSession.organizationId'):
        assert at(payload, path) == ORGANIZATION
    for path in ('appUserId', 'agentSession.appUserId'):
        assert at(payload, path) == APP_USER
    assert payload['oauthClientId'] == OAUTH_CLIENT
    for comment in payload.get('previousComments', []):
        assert comment['userId'] == OWNER


def test_what_the_fixtures_show() -> None:
    """Christian's notes on the payloads (Nov 8 2026)."""
    mention, held, stop = (load_payload(name) for name in FIXTURES)
    assert mention['action'] == 'created'
    assert at(mention, 'agentActivity.content.body').startswith('@factory ')
    assert held['action'] == 'prompted'
    assert at(held, 'agentActivity.createdAt') == '2026-11-08T21:36:55.505Z'
    assert at(held, 'agentActivity.sentAt') == '2026-11-08T21:39:35.494Z'  # when Linear released it (O5)
    assert at(held, 'agentSession.status') == 'pending'
    assert at(stop, 'agentSession.status') == 'stopping'
    assert (at(stop, 'agentActivity.signal'), at(stop, 'agentActivity.content.body')) == ('stop', 'stop')


def test_the_fake_apis_timelines_are_the_apis_shape() -> None:
    """The fake API's timelines validate as the API's `TaskDetail`, the jobs and messages included."""
    question = message_view('question', approves_job_id=job_view('shape')['id'])
    data = timeline(
        state='waiting', spec='the spec', jobs=[job_view('shape', result={'reply': 'r'})], messages=[question]
    )
    assert data['state'] == 'waiting'
    assert data['messages'][0]['kind'] == 'question'
    assert timeline(state='done')['ended_at'] is not None
    api = FakeApi()
    task_id = api.add(data)
    assert api.ops() == []
    assert api.names[task_id] == 't1'


# --- R3 to R6: the endpoint ---


@dataclass
class Hook:
    record: MemoryLinearRecord
    clock: Fixed
    woken: list[bool]
    client: httpx.AsyncClient
    released: list[str] = field(default_factory=list)  # R18b: the IDs the app handed over, with `releasing`

    async def send(self, name_or_payload: str | dict[str, Any], **fields: Any) -> httpx.Response:
        payload = load_payload(name_or_payload) if isinstance(name_or_payload, str) else name_or_payload
        return await deliver(self.client, delivery(payload, self.clock.at), **fields)


@pytest.fixture
async def hook() -> AsyncIterator[Hook]:
    record = MemoryLinearRecord()
    clock = Fixed(NOW)
    woken: list[bool] = []
    app = create_app(record, lambda: woken.append(True), clock, WEBHOOK_SECRET, released=ignore)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://linear') as client:
        yield Hook(record, clock, woken, client)


@pytest.fixture
async def releasing() -> AsyncIterator[Hook]:
    """The app with R18b's hand-off, which records the IDs it is given."""
    record = MemoryLinearRecord()
    clock = Fixed(NOW)
    woken: list[bool] = []
    released: list[str] = []
    app = create_app(record, lambda: woken.append(True), clock, WEBHOOK_SECRET, released=released.append)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://linear') as client:
        yield Hook(record, clock, woken, client, released)


@pytest.mark.parametrize('name', FIXTURES)
async def test_a_valid_delivery_is_stored_and_answered_200_without_linear_or_the_api(hook: Hook, name: str) -> None:
    """R6, A1: the prompt stored with R6's fields from their paths in the payload, the worker woken, 200; nothing
    calls Linear or the API (the app holds neither)."""
    payload = load_payload(name)
    response = await hook.send(name)
    assert response.status_code == 200
    [row] = hook.record.tables.prompts.values()
    assert row.id == at(payload, 'agentActivity.id')
    assert row.created_at == datetime.fromisoformat(at(payload, 'agentActivity.createdAt'))
    assert row.created_at.tzinfo is not None
    assert row.user_id == OWNER
    assert row.signal == at(payload, 'agentActivity.signal')
    assert row.body == at(payload, 'agentActivity.content.body')
    assert row.session_id == at(payload, 'agentSession.id')
    assert row.session_url == at(payload, 'agentSession.url')
    assert row.session_creator_id == OWNER
    assert (row.issue_id, row.issue_identifier) == ('7a8cb2db-9fa3-4037-a5f6-114d2714fa58', 'GAM-223')
    assert (row.came_by, row.arrived_at, row.handled_at, row.outcome) == ('webhook', hook.clock.at, None, None)
    assert hook.woken == [True]


async def test_the_held_reply_is_stored_with_its_createdat_not_its_sentat(hook: Hook) -> None:
    """R6, O5: a reply Linear held and released later is judged by when it was written (R18a)."""
    await hook.send(HELD_REPLY)
    [row] = hook.record.tables.prompts.values()
    assert row.created_at == datetime(2026, 11, 8, 21, 36, 55, 505000, tzinfo=UTC)
    assert row.body == "hey, what's up"


async def test_the_stop_is_stored_with_its_signal(hook: Hook) -> None:
    """R6: a stop is told by the activity's `signal`, not by the session's `status` (`stopping`)."""
    await hook.send(STOP)
    [row] = hook.record.tables.prompts.values()
    assert (row.signal, row.body) == ('stop', 'stop')


async def test_a_wrong_missing_or_body_altered_signature_is_401(hook: Hook) -> None:
    """R4: 401, with nothing parsed or stored."""
    body = delivery(load_payload(MENTION), hook.clock.at)
    for signature in (
        sign(body, 'another secret'),
        sign(body, WEBHOOK_SECRET.removeprefix('lin_wh_')),  # the key is the secret as Linear shows it
        '',
        sign(body).upper(),
        sign(body)[:-1],
    ):
        assert (await deliver(hook.client, body, signature=signature)).status_code == 401
    altered = body.replace(b'O4 test', b'O5 test')
    assert (await deliver(hook.client, altered, signature=sign(body))).status_code == 401
    response = await hook.client.post('/hooks/linear', content=body)  # no Linear-Signature
    assert response.status_code == 401
    assert hook.record.tables.prompts == {}
    assert hook.woken == []


async def test_a_stale_and_a_future_timestamp_are_400(hook: Hook) -> None:
    """R4: `webhookTimestamp`, the send time in milliseconds, within 60 seconds of now; a genuine retry passes."""
    payload = load_payload(MENTION)
    for seconds in (-61, 61, -3600):
        body = delivery(payload, hook.clock.at + timedelta(seconds=seconds))
        assert (await deliver(hook.client, body)).status_code == 400
    for body in (b'[1, 2]', b'{"webhookTimestamp": "1794173751156"}', b'{"type": "AgentSessionEvent"}', b'not json'):
        assert (await deliver(hook.client, body)).status_code == 400
    assert hook.record.tables.prompts == {}
    for seconds in (-60, 60):
        body = delivery(payload, hook.clock.at + timedelta(seconds=seconds))
        assert (await deliver(hook.client, body)).status_code == 200


async def test_above_1_mib_is_413(hook: Hook) -> None:
    """R4: at most 1 MiB; refused by its Content-Length before reading, and while reading a body without one."""
    payload = load_payload(MENTION)
    body = delivery(payload, hook.clock.at)
    exactly = body + b' ' * (MAX_BODY - len(body))
    assert (await deliver(hook.client, exactly)).status_code == 200  # 1 MiB is taken
    above = exactly + b' '
    assert (await deliver(hook.client, above)).status_code == 413
    claimed = await hook.client.post(
        '/hooks/linear', content=b'{}', headers={'Content-Length': str(MAX_BODY + 1), 'Linear-Signature': sign(b'{}')}
    )
    assert claimed.status_code == 413

    async def chunks() -> AsyncIterator[bytes]:
        for _ in range(17):
            yield b' ' * 65536

    streamed = await hook.client.post('/hooks/linear', content=chunks(), headers={'Linear-Signature': 'x'})
    assert streamed.status_code == 413
    assert 'content-length' not in streamed.request.headers
    assert len(hook.record.tables.prompts) == 1


async def test_a_repeat_with_another_linear_delivery_stores_nothing_new(hook: Hook) -> None:
    """R6: the activity's ID is the key, whatever the delivery's `Linear-Delivery`."""
    first = await hook.send(MENTION, delivery_id='a6d3a0f2-0000-4000-8000-000000000001')
    hook.clock.advance(30)
    again = await hook.send(MENTION, delivery_id='a6d3a0f2-0000-4000-8000-000000000002')
    assert (first.status_code, again.status_code) == (200, 200)
    [row] = hook.record.tables.prompts.values()
    assert row.arrived_at == NOW  # the first's
    assert hook.woken == [True]


@pytest.mark.parametrize('name', [HELD_REPLY, STOP])
async def test_a_repeated_prompted_delivery_hands_its_id_over(releasing: Hook, name: str) -> None:
    """R6, R18b, D22: a `prompted` delivery of a prompt stored already stores nothing new and is answered 200, and its
    activity's ID goes to the worker, each time it comes; the first delivery, which stored it, hands nothing over."""
    payload = load_payload(name)
    assert payload['action'] == 'prompted'
    activity_id = at(payload, 'agentActivity.id')
    assert (await releasing.send(name)).status_code == 200
    assert (releasing.woken, releasing.released) == ([True], [])
    releasing.clock.advance(30)
    assert (await releasing.send(name, delivery_id=str(uuid4()))).status_code == 200
    assert (await releasing.send(name, delivery_id=str(uuid4()))).status_code == 200
    [row] = releasing.record.tables.prompts.values()
    assert row.arrived_at == NOW  # the first's
    assert releasing.released == [activity_id, activity_id]
    assert releasing.woken == [True]  # R6: woken for the store; the worker's `released` wakes it for the rest


async def test_a_repeated_created_delivery_hands_nothing_over(releasing: Hook) -> None:
    """R18b, D22: a `created` delivery stored already changes nothing."""
    assert load_payload(MENTION)['action'] == 'created'
    for _ in range(2):
        assert (await releasing.send(MENTION)).status_code == 200
    assert (releasing.woken, releasing.released) == ([True], [])
    assert len(releasing.record.tables.prompts) == 1


async def test_a_repeat_the_database_failed_hands_nothing_over(releasing: Hook) -> None:
    """R6, R18b: a repeat answered 503, the record down, hands nothing over; Linear retries it."""
    assert (await releasing.send(HELD_REPLY)).status_code == 200
    releasing.record.unavailable = StoreUnavailableError('down')
    assert (await releasing.send(HELD_REPLY)).status_code == 503
    assert releasing.released == []


async def test_a_permission_change_and_another_action_are_200_with_no_effect(hook: Hook) -> None:
    """R5: logged, 200, nothing else."""
    change = {'type': 'PermissionChange', 'action': 'teamAccessChanged', 'organizationId': ORGANIZATION}
    assert (await hook.send(change)).status_code == 200
    updated = load_payload(MENTION) | {'action': 'updated'}
    assert (await hook.send(updated)).status_code == 200
    assert hook.record.tables.prompts == {}
    assert hook.woken == []


async def test_missing_fields_are_200_with_a_warning_naming_them(hook: Hook, caplog: pytest.LogCaptureFixture) -> None:
    """R6: answered 200, so Linear counts no failure (the sweep finds the prompt); the fields named, not the body."""
    caplog.set_level(logging.DEBUG)
    payload = load_payload(MENTION)
    del payload['agentActivity']['userId']
    payload['agentActivity']['createdAt'] = 'yesterday'
    payload['agentSession']['issue'] = {'id': 'x'}
    assert (await hook.send(payload)).status_code == 200
    assert hook.record.tables.prompts == {}
    assert hook.woken == []
    [warning] = [r for r in caplog.records if r.levelno == logging.WARNING]
    message = warning.getMessage()
    for name in ('agentActivity.userId', 'agentActivity.createdAt', 'agentSession.issue'):
        assert name in message
    assert 'O4 test' not in caplog.text


async def test_a_payload_without_an_issue_and_a_null_url_is_stored(hook: Hook) -> None:
    """R6, A1: a session without an issue (a mention in a document), its URL null; R12 answers it."""
    payload = load_payload(MENTION)
    payload['agentSession']['issue'] = None
    payload['agentSession']['url'] = None
    assert (await hook.send(payload)).status_code == 200
    [row] = hook.record.tables.prompts.values()
    assert (row.issue_id, row.issue_identifier, row.session_url) == (None, None, None)


async def test_a_body_without_content_is_stored_empty(hook: Hook) -> None:
    payload = load_payload(MENTION)
    del payload['agentActivity']['content']['body']
    assert (await hook.send(payload)).status_code == 200
    [row] = hook.record.tables.prompts.values()
    assert row.body == ''


async def test_a_database_failure_is_503(hook: Hook) -> None:
    """R6: Linear retries after a minute, an hour and six hours."""
    hook.record.unavailable = StoreUnavailableError('down')
    response = await hook.send(MENTION)
    assert response.status_code == 503
    assert hook.woken == []
    hook.record.unavailable = None
    assert (await hook.send(MENTION)).status_code == 200
    assert hook.woken == [True]


async def test_health_with_postgres_up_and_down(hook: Hook) -> None:
    """R3: Postgres alone."""
    response = await hook.client.get('/health')
    assert (response.status_code, response.json()['down']) == (200, [])
    hook.record.unavailable = OSError('connection refused')
    response = await hook.client.get('/health')
    assert (response.status_code, response.json()['down']) == (503, ['postgres'])


async def test_funnels_headers_are_ignored_and_not_logged(hook: Hook, caplog: pytest.LogCaptureFixture) -> None:
    """R6: every header but the signature is ignored and never logged, Funnel's included."""
    caplog.set_level(logging.DEBUG)
    headers = {
        'Tailscale-Funnel-Request': '?1',
        'X-Forwarded-For': '203.0.113.77',
        'X-Forwarded-Host': 'tp2.tail-scale-example.ts.net',
        'X-Forwarded-Proto': 'https',
    }
    body = delivery(load_payload(MENTION), hook.clock.at)
    response = await deliver(hook.client, body, delivery_id='d3e1b7a0-0000-4000-8000-0000000000aa', headers=headers)
    assert response.status_code == 200
    assert len(hook.record.tables.prompts) == 1
    for value in [*list(headers.values())[1:], 'd3e1b7a0', sign(body)]:
        assert value not in caplog.text
    assert 'O4 test' not in caplog.text
    assert json.loads(body)['agentActivity']['id'] in caplog.text  # a prompt is named by its activity's ID
