"""The API (docs/specs/api.md A1 to A6): requests through httpx's ASGI transport, the event streams through uvicorn on
127.0.0.1:0, with the in-memory store, a fake broker and a stubbed management API."""

from __future__ import annotations

import asyncio
import json
import signal
import sys
from pathlib import Path
from typing import Any
from uuid import UUID
from uuid import uuid4

import httpx
import pytest
import yaml
from aio_pika.tools import CallbackCollection

from shibui_runtime.factory import contracts as c
from shibui_runtime.factory.api.app import Deps
from shibui_runtime.factory.api.app import create_app
from shibui_runtime.factory.api.broker import AmqpApiBroker
from shibui_runtime.factory.api.events import OVERFLOW
from shibui_runtime.factory.api.events import STREAM_BUFFER
from shibui_runtime.factory.api.events import EventHub
from shibui_runtime.factory.api.events import Item
from shibui_runtime.factory.api.events import Stream
from shibui_runtime.factory.api.main import SHUTDOWN_S
from shibui_runtime.factory.api.outbox import Outbox
from shibui_runtime.factory.management import ManagementClient
from shibui_runtime.factory.store import MemoryStore
from shibui_runtime.factory.store import OutboxRow
from shibui_runtime.factory.store import StoreUnavailableError
from tests.factory_http import Events
from tests.factory_http import serve
from tests.factory_rows import TEMPLATE
from tests.factory_rows import Clock
from tests.factory_rows import job_row
from tests.factory_rows import outbox_row
from tests.factory_rows import task_row

ROOT = Path(__file__).resolve().parents[1]
M1_I1_JOB: dict[str, Any] = {  # local_state/factory-design/mr-b/jobs/i1-new.json, M1's I1 (api's stops)
    'repo': 'runtime',
    'ref': 'master',
    'session': {'mode': 'new'},
    'prompt': 'Read the file docs/specs/README.md with the Read tool and report the text of its first heading.',
    'result_schema': {
        'type': 'object',
        'properties': {'heading': {'type': 'string'}, 'code_word': {'type': 'string'}},
        'required': ['heading', 'code_word'],
        'additionalProperties': False,
    },
    'tools': {'allowed_tools': ['Read']},
    'model': 'haiku',
    'limits': {'timeout_s': 600, 'max_turns': 20, 'max_budget_usd': 0.5},
}


class FakeApiBroker:
    def __init__(self, log: list[str]) -> None:
        self.log = log
        self.connected = True
        self.published: list[OutboxRow] = []
        self.failing: set[UUID] = set()  # tasks whose commands go unconfirmed

    async def publish_command(self, row: OutboxRow) -> None:
        if row.task_id in self.failing:
            self.log.append(f'unconfirmed {row.type}')
            raise RuntimeError('no confirm')
        self.log.append(f'published {row.type}')
        self.published.append(row)

    async def bind(self, task_id: UUID) -> None:
        self.log.append(f'bind {task_id}')

    async def unbind(self, task_id: UUID) -> None:
        self.log.append(f'unbind {task_id}')


class Management:
    """A stub of RabbitMQ's management API."""

    def __init__(self) -> None:
        self.down = False
        self.queues: dict[str, dict[str, int]] = {
            c.jobs_queue(): {'messages_ready': 2, 'messages_unacknowledged': 0, 'consumers': 0},
            c.COMMANDS_QUEUE: {'messages_ready': 0, 'messages_unacknowledged': 1, 'consumers': 1},
            c.RESULTS_QUEUE: {'messages_ready': 0, 'messages_unacknowledged': 0, 'consumers': 1},
        }
        self.requests: list[httpx.Request] = []

    def handler(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        if self.down:
            raise httpx.ConnectError('connection refused', request=request)
        name = request.url.raw_path.decode().removeprefix('/api/queues/%2F/')
        if name in self.queues:
            return httpx.Response(200, json=self.queues[name] | {'name': name})
        return httpx.Response(404, json={'error': 'Object Not Found'})


class Api:
    def __init__(self) -> None:
        self.log: list[str] = []
        self.store = MemoryStore()
        self.store.log = self.log
        self.clock = Clock()
        self.broker = FakeApiBroker(self.log)
        self.hub = EventHub(self.broker.bind, self.broker.unbind)
        self.stub = Management()
        self.management = ManagementClient(
            'http://admin:admin@rabbitmq:15672', transport=httpx.MockTransport(self.stub.handler)
        )
        self.outbox = Outbox(self.store, self.broker, self.clock)
        self.app = create_app(
            Deps(self.store, self.broker, self.hub, self.management, self.outbox, self.clock), start_outbox=False
        )
        self.client = httpx.AsyncClient(transport=httpx.ASGITransport(app=self.app), base_url='http://api')

    async def task(self, **fields: Any) -> UUID:
        row = task_row(self.clock(), **fields)
        async with self.store.transaction() as tx:
            await tx.insert_task(row)
        return row.id

    async def job(self, task_id: UUID, **fields: Any) -> None:
        async with self.store.transaction() as tx:
            await tx.insert_job(job_row(task_id, self.clock(), **fields))

    async def outbox_rows(self) -> list[OutboxRow]:
        async with self.store.transaction() as tx:
            return await tx.unpublished_commands()


@pytest.fixture
async def api() -> Api:
    return Api()


# --- A1: a new task (R4 to R6) ---


async def test_a_valid_template_gives_201_and_one_transaction(api: Api) -> None:
    response = await api.client.post('/tasks', json=TEMPLATE | {'source': 'tui'})
    assert response.status_code == 201
    task_id = UUID(response.json()['id'])
    assert api.log == ['commit']  # the task, its message and its command together (store R13)
    async with api.store.transaction() as tx:
        task = await tx.get_task(task_id)
        assert task is not None
        assert (task.state, task.repo, task.ref, task.source) == ('running', 'runtime', 'master', 'tui')
        assert task.template['prompt'] == TEMPLATE['prompt']
        [message] = await tx.messages_of_task(task_id)
        assert (message.kind, message.text, message.source) == ('prompt', TEMPLATE['prompt'], 'tui')
    [row] = await api.outbox_rows()
    command = c.TaskCreated.model_validate(row.body)
    assert (row.type, command.task_id, command.source) == ('task_created', task_id, 'tui')


async def test_m1s_job_spec_serves_as_a_template(api: Api) -> None:
    response = await api.client.post('/tasks', json=M1_I1_JOB)
    assert response.status_code == 201
    async with api.store.transaction() as tx:
        task = await tx.get_task(UUID(response.json()['id']))
    assert task is not None
    assert 'session' not in task.template
    assert task.template['limits']['max_budget_usd'] == 0.5


@pytest.mark.parametrize(
    ('change', 'reason'),
    [
        ({'repo': 'elsewhere'}, 'is not one the worker knows'),
        ({'pool': '5950x'}, "only 'default'"),
        ({'limits': {'timeout_s': 10_801}}, 'above 10800'),
        ({'prompt': 'x' * (1024 * 1024)}, 'above 1 MiB'),
        ({'result_schema': {'type': 'string'}}, 'does not validate'),
    ],
)
async def test_each_check_gives_422(api: Api, change: dict[str, Any], reason: str) -> None:
    response = await api.client.post('/tasks', json=TEMPLATE | change)
    assert response.status_code == 422
    assert reason in response.json()['detail']
    assert api.log == []


@pytest.mark.parametrize(
    'change',
    [{'tools': {'permission_mode': 'bypassPermissions'}}, {'ref': '--upload-pack=x'}, {'limits': {'timeout_s': 0}}],
)
async def test_the_contracts_models_validate_the_template(api: Api, change: dict[str, Any]) -> None:
    assert (await api.client.post('/tasks', json=TEMPLATE | change)).status_code == 422


async def test_a_timeout_of_three_hours_is_taken(api: Api) -> None:
    response = await api.client.post('/tasks', json=TEMPLATE | {'limits': {'timeout_s': 10_800}})
    assert response.status_code == 201


# --- A2: replies, approvals, cancels (R9 to R12) ---


@pytest.mark.parametrize(
    ('state', 'jobs', 'status'),
    [
        ('done', [{'state': 'finished'}], 202),
        ('failed', [{'state': 'failed'}], 202),
        ('failed', [{'state': 'lost'}], 202),
        ('waiting', [{'state': 'finished'}], 202),
        ('running', [{'state': 'running'}], 409),
        ('running', [{'state': 'queued'}], 409),
        ('cancelled', [{'state': 'finished'}], 409),
        ('done', [{'state': 'finished'}, {'state': 'queued'}], 409),
        ('waiting', [{'state': 'finished', 'second_worker': 'w2'}], 409),
        ('waiting', [{'state': 'finished', 'second_worker': 'w2', 'second_run_ended': True}], 202),
    ],
)
async def test_a_reply_for_each_task_and_job_state(
    api: Api, state: str, jobs: list[dict[str, Any]], status: int
) -> None:
    task_id = await api.task(state=state)
    for fields in jobs:
        await api.job(task_id, **fields)
    api.log.clear()
    response = await api.client.post(f'/tasks/{task_id}/messages', json={'text': 'go on', 'source': 'tui'})
    assert response.status_code == status, response.text
    if status != 202:
        assert await api.outbox_rows() == []
        return
    assert api.log == ['commit']
    message_id = UUID(response.json()['id'])
    [row] = await api.outbox_rows()
    command = c.UserMessage.model_validate(row.body)
    assert (command.user_message_id, command.source) == (message_id, 'tui')
    async with api.store.transaction() as tx:
        message = await tx.get_message(message_id)
    assert message is not None
    assert (message.kind, message.text) == ('reply', 'go on')


async def test_a_reply_that_makes_a_spec_above_1_mib_gives_422(api: Api) -> None:
    task_id = await api.task(state='done')
    response = await api.client.post(f'/tasks/{task_id}/messages', json={'text': 'x' * (1024 * 1024)})
    assert response.status_code == 422
    assert 'above 1 MiB' in response.json()['detail']


@pytest.mark.parametrize(('state', 'status'), [('running', 202), ('waiting', 202), ('done', 202), ('cancelled', 409)])
async def test_approvals_and_cancels_for_each_task_state(api: Api, state: str, status: int) -> None:
    task_id = await api.task(state=state)
    approval = await api.client.post(f'/tasks/{task_id}/approvals', json={'approved': False, 'text': 'not yet'})
    assert approval.status_code == status
    cancel = await api.client.post(f'/tasks/{task_id}/cancel', json={'reason': 'not needed'})
    assert cancel.status_code == status
    if status == 202:
        types = [row.type for row in await api.outbox_rows()]
        assert types == ['approval', 'cancel']
        approved = c.Approval.model_validate((await api.outbox_rows())[0].body)
        assert approved.approved is False
        async with api.store.transaction() as tx:
            kinds = [(m.kind, m.text, m.approved) for m in await tx.messages_of_task(task_id)]
        assert kinds == [('approval', 'not yet', False), ('cancel', 'not needed', None)]


async def test_texts_above_64_kib_give_422(api: Api) -> None:
    task_id = await api.task()
    big = 'ä' * (32 * 1024 + 1)  # 64 KiB and 2 bytes of UTF-8
    assert (
        await api.client.post(f'/tasks/{task_id}/approvals', json={'approved': True, 'text': big})
    ).status_code == 422
    assert (await api.client.post(f'/tasks/{task_id}/cancel', json={'reason': big})).status_code == 422
    fits = 'a' * (64 * 1024)
    assert (await api.client.post(f'/tasks/{task_id}/cancel', json={'reason': fits})).status_code == 202


async def test_commands_for_an_unknown_task_give_404(api: Api) -> None:
    unknown = uuid4()
    assert (await api.client.post(f'/tasks/{unknown}/messages', json={'text': 'hi'})).status_code == 404
    assert (await api.client.post(f'/tasks/{unknown}/approvals', json={'approved': True})).status_code == 404
    assert (await api.client.post(f'/tasks/{unknown}/cancel', json={})).status_code == 404
    assert (await api.client.get(f'/tasks/{unknown}')).status_code == 404
    assert (await api.client.get(f'/tasks/{unknown}/events')).status_code == 404


# --- R7, R8: reading tasks ---


async def test_the_task_list_and_the_timeline(api: Api) -> None:
    first = await api.task(id=UUID('abcd0000-0000-4000-8000-000000000001'), state='done', cost_usd=0.5)
    second = await api.task(id=UUID('abce0000-0000-4000-8000-000000000002'))
    await api.job(first, state='finished', attempt=1, reported_session_id=uuid4(), result={'answer': '42'})
    listed = (await api.client.get('/tasks')).json()
    assert [t['id'] for t in listed] == [str(second), str(first)]
    assert listed[1]['latest_job']['state'] == 'finished'
    assert listed[0]['latest_job'] is None
    assert [t['id'] for t in (await api.client.get('/tasks?state=done')).json()] == [str(first)]
    assert [t['id'] for t in (await api.client.get('/tasks?id_prefix=abcd')).json()] == [str(first)]
    assert len((await api.client.get('/tasks?limit=1')).json()) == 1
    assert (await api.client.get('/tasks?limit=501')).status_code == 422
    assert (await api.client.get('/tasks?id_prefix=a%25')).status_code == 422
    detail = (await api.client.get(f'/tasks/{first}')).json()
    assert detail['template']['repo'] == 'runtime'
    assert detail['cost_usd'] == 0.5
    [job] = detail['jobs']
    assert job['result'] == {'answer': '42'}
    assert job['reported_session_id'] is not None
    assert 'spec' not in job
    assert detail['messages'] == []


# --- A3: the outbox (R13) ---


async def test_the_outbox_publishes_oldest_first_each_recorded_after_its_confirm(api: Api) -> None:
    task_id = await api.task()
    rows = [outbox_row(task_id, api.clock(), type=t) for t in ('task_created', 'message', 'cancel')]
    async with api.store.transaction() as tx:
        for row in reversed(rows):
            await tx.insert_outbox(row.model_copy(update={'body': {}}))
    api.log.clear()
    assert await api.outbox.publish_round() == 3
    assert api.log == [
        'commit',  # the read
        'published task_created',
        'commit',
        'published message',
        'commit',
        'published cancel',
        'commit',
    ]
    assert await api.outbox_rows() == []


async def test_a_failed_publish_holds_back_its_tasks_later_commands_only(api: Api) -> None:
    held, other = await api.task(), await api.task()
    async with api.store.transaction() as tx:
        await tx.insert_outbox(outbox_row(held, api.clock(), type='task_created'))
        await tx.insert_outbox(outbox_row(other, api.clock(), type='task_created'))
        await tx.insert_outbox(outbox_row(held, api.clock(), type='cancel'))
        await tx.insert_outbox(outbox_row(other, api.clock(), type='cancel'))
    api.broker.failing.add(held)
    assert await api.outbox.publish_round() == 2
    assert [(r.task_id, r.type) for r in api.broker.published] == [(other, 'task_created'), (other, 'cancel')]
    assert [r.type for r in await api.outbox_rows()] == ['task_created', 'cancel']
    api.broker.failing.clear()
    api.log.clear()
    assert await api.outbox.publish_round() == 2
    assert [entry for entry in api.log if entry != 'commit'] == ['published task_created', 'published cancel']


async def test_what_is_left_goes_out_at_start(api: Api) -> None:
    await api.client.post('/tasks', json=TEMPLATE)
    runner = asyncio.create_task(api.outbox.run())
    try:
        for _ in range(100):
            if api.broker.published:
                break
            await asyncio.sleep(0.01)
    finally:
        runner.cancel()
    assert [r.type for r in api.broker.published] == ['task_created']


async def test_a_new_command_wakes_the_outbox() -> None:
    api = Api()
    api.outbox.interval_s = 60
    runner = asyncio.create_task(api.outbox.run())
    try:
        await asyncio.sleep(0.05)
        await api.client.post('/tasks', json=TEMPLATE)
        for _ in range(100):
            if api.broker.published:
                break
            await asyncio.sleep(0.01)
    finally:
        runner.cancel()
    assert len(api.broker.published) == 1


# --- A4: the event streams (R15 to R20) ---


def text_delta(task_id: UUID, seq: int, text: str = 'hi') -> bytes:
    event = c.TextDelta(task_id=task_id, job_id=uuid4(), attempt=1, seq=seq, sent_at=c.datetime.now(), text=text)
    return event.model_dump_json().encode()


def task_status(task_id: UUID, seq: int, state: c.TaskState = 'done') -> bytes:
    return c.TaskStatus(task_id=task_id, seq=seq, sent_at=c.datetime.now(), state=state).model_dump_json().encode()


async def wait_for(condition: Any, timeout_s: float = 3.0) -> None:
    for _ in range(int(timeout_s / 0.01)):
        if condition():
            return
        await asyncio.sleep(0.01)
    raise AssertionError('the condition did not hold in time')


async def test_two_streams_of_one_task(api: Api) -> None:
    task_id = await api.task(status_seq=3)
    api.log.clear()
    async with serve(api.app) as base, httpx.AsyncClient(base_url=base, timeout=5) as client:
        async with client.stream('GET', f'/tasks/{task_id}/events') as first:
            assert first.status_code == 200
            assert first.headers['content-type'].startswith('text/event-stream')
            one = Events(first.aiter_lines())
            event, data = await one.next()
            assert (event, json.loads(data)['status_seq']) == ('state', 3)
            assert api.log == ['commit', f'bind {task_id}', 'commit']  # the 404 check, the binding, the state's read
            async with client.stream('GET', f'/tasks/{task_id}/events') as second:
                two = Events(second.aiter_lines())
                assert (await two.next())[0] == 'state'
                assert api.log.count(f'bind {task_id}') == 1  # one binding per task
                api.hub.dispatch(text_delta(task_id, 0))
                api.hub.dispatch(b'{"kind": "text"}')  # R20: dropped
                api.hub.dispatch(text_delta(uuid4(), 0))  # another task's
                api.hub.dispatch(task_status(task_id, 3))
                for events in (one, two):
                    kind, data = await events.next()
                    assert (kind, json.loads(data)['text']) == ('text', 'hi')
                    kind, data = await events.next()
                    assert (kind, json.loads(data)['seq']) == ('task_status', 3)
                api.hub.restored()  # R19
                assert (await one.next())[0] == 'state'
                assert (await two.next())[0] == 'state'
            await wait_for(lambda: len(api.hub.streams.get(task_id, ())) == 1)
            assert f'unbind {task_id}' not in api.log
            api.hub.dispatch(text_delta(task_id, 1, 'still'))
            assert json.loads((await one.next())[1])['text'] == 'still'
        await wait_for(lambda: f'unbind {task_id}' in api.log)  # R18: after the task's last stream
        await api.hub.wait_unbound()
        assert task_id not in api.hub.streams


async def test_a_state_shows_the_timeline(api: Api) -> None:
    task_id = await api.task(state='running')
    await api.job(task_id, state='running', lease_until=api.clock(), worker='w1')
    async with serve(api.app) as base, httpx.AsyncClient(base_url=base, timeout=5) as client:
        async with client.stream('GET', f'/tasks/{task_id}/events') as response:
            _event, data = await Events(response.aiter_lines()).next()
    state = json.loads(data)
    assert state['jobs'][0]['state'] == 'running'
    assert state['jobs'][0]['lease_until'] is not None


async def test_no_replay_no_ids_and_last_event_id_ignored(api: Api) -> None:
    """R16: a reconnecting client's `Last-Event-ID` changes nothing (a new `state`, then the live stream), and no
    event carries an `id:`."""
    task_id = await api.task(status_seq=3)
    async with serve(api.app) as base, httpx.AsyncClient(base_url=base, timeout=5) as client:
        headers = {'Last-Event-ID': '2'}
        async with client.stream('GET', f'/tasks/{task_id}/events', headers=headers) as response:
            lines: list[str] = []

            async def until_text() -> None:
                async for line in response.aiter_lines():
                    lines.append(line)
                    if line == 'event: state':
                        api.hub.dispatch(text_delta(task_id, 0))
                    if line.startswith('data: ') and '"kind":"text"' in line.replace(' ', ''):
                        return

            await asyncio.wait_for(until_text(), 5)
    events = [line for line in lines if line.startswith('event: ')]
    assert events == ['event: state', 'event: text']
    assert not [line for line in lines if line.startswith('id:')]


async def test_sigterm_cuts_the_open_streams() -> None:
    """An event stream never ends on its own (R20): with a stream open, the API's server exits within SHUTDOWN_S of a
    SIGTERM (`docker compose stop`), not at Docker's kill 10 seconds later. In its own process (factory_api_server):
    served in the test's, uvicorn doesn't wait for the test's connection, and the test would pass without the limit."""
    server = await asyncio.create_subprocess_exec(
        sys.executable, '-m', 'tests.factory_api_server', cwd=ROOT, stdout=asyncio.subprocess.PIPE
    )
    try:
        assert server.stdout is not None
        port, task_id = (await asyncio.wait_for(server.stdout.readline(), 30)).decode().split()
        async with httpx.AsyncClient(base_url=f'http://127.0.0.1:{port}', timeout=5) as client:
            async with client.stream('GET', f'/tasks/{task_id}/events') as response:
                events = Events(response.aiter_lines())  # kept: a collected reader closes the response
                assert (await events.next())[0] == 'state'
                server.send_signal(signal.SIGTERM)
                await asyncio.wait_for(server.wait(), SHUTDOWN_S + 4)
                with pytest.raises(httpx.RemoteProtocolError):  # cut by the server, mid-stream
                    await events.next()
    finally:
        if server.returncode is None:
            server.kill()
            await server.wait()


async def test_a_lost_and_restored_broker_connection() -> None:
    """R3: `/health` names the broker while its connection is lost; R19: once it is back, the streams get a new
    `state` (`on_restored`, the hub's `restored`)."""

    class Connection:
        is_closed = False

        def __init__(self) -> None:
            self.close_callbacks = CallbackCollection(self)
            self.reconnect_callbacks = CallbackCollection(self)

    connection = Connection()
    broker = AmqpApiBroker(connection)  # type: ignore[arg-type]
    restored: list[bool] = []
    broker.on_restored = lambda: restored.append(True)
    broker.watch()
    await connection.close_callbacks(ConnectionError('gone'))
    assert not broker.connected
    assert restored == []
    await connection.reconnect_callbacks()
    assert broker.connected
    assert restored == [True]


async def test_an_overflowing_stream_is_cut_off(api: Api) -> None:
    task_id = await api.task()
    async with serve(api.app) as base, httpx.AsyncClient(base_url=base, timeout=5) as client:
        async with client.stream('GET', f'/tasks/{task_id}/events') as response:
            events = Events(response.aiter_lines())
            assert (await events.next())[0] == 'state'
            [stream] = api.hub.streams[task_id]
            for i in range(STREAM_BUFFER + 1):  # faster than any client: nothing is sent in between
                stream.put(Item('text', text_delta(task_id, i).decode()))
            assert (await events.next())[0] == 'overflow'
            with pytest.raises(EOFError):
                await events.next()
        await wait_for(lambda: f'unbind {task_id}' in api.log)


async def test_a_slow_stream_does_not_hold_up_another() -> None:
    task_id = uuid4()
    log: list[str] = []
    broker = FakeApiBroker(log)
    hub = EventHub(broker.bind, broker.unbind)
    slow, fast = await hub.open(task_id), await hub.open(task_id)
    received = []

    async def drain(stream: Stream) -> None:
        while True:
            received.append(await stream.queue.get())

    reader = asyncio.create_task(drain(fast))
    for i in range(STREAM_BUFFER + 10):
        hub.dispatch(text_delta(task_id, i))
        if i % 100 == 0:
            await asyncio.sleep(0)
    await asyncio.sleep(0.01)
    reader.cancel()
    assert len(received) == STREAM_BUFFER + 10
    assert slow.closed
    assert slow.queue.get_nowait() is OVERFLOW
    assert slow.queue.empty()


async def test_the_comment_keeps_an_idle_stream_open(api: Api, monkeypatch: pytest.MonkeyPatch) -> None:
    import fastapi.routing

    monkeypatch.setattr(fastapi.routing, '_PING_INTERVAL', 0.1)
    task_id = await api.task()
    async with serve(api.app) as base, httpx.AsyncClient(base_url=base, timeout=5) as client:
        async with client.stream('GET', f'/tasks/{task_id}/events') as response:
            events = Events(response.aiter_lines(), comments=True)
            assert (await events.next())[0] == 'state'
            assert await events.next() == ('', 'ping')


# --- A5: health and queues (R3, R14) ---


async def test_health(api: Api) -> None:
    response = await api.client.get('/health')
    assert (response.status_code, response.json()['down']) == (200, [])
    api.store.unavailable = StoreUnavailableError('down')
    api.broker.connected = False
    response = await api.client.get('/health')
    assert (response.status_code, response.json()['down']) == (503, ['postgres', 'rabbitmq'])
    api.store.unavailable = None
    assert (await api.client.get('/health')).json()['down'] == ['rabbitmq']


async def test_queues(api: Api) -> None:
    response = await api.client.get('/queues')
    assert response.status_code == 200
    queues = {q['name']: q for q in response.json()['queues']}
    assert list(queues) == [c.jobs_queue(), c.COMMANDS_QUEUE, c.RESULTS_QUEUE, c.DEAD_LETTER_QUEUE]
    assert queues[c.jobs_queue()]['messages_ready'] == 2
    assert queues[c.COMMANDS_QUEUE]['messages_unacknowledged'] == 1
    assert queues[c.DEAD_LETTER_QUEUE]['exists'] is False
    assert api.stub.requests[0].headers['authorization'].startswith('Basic ')
    assert api.stub.requests[0].url.host == 'rabbitmq'
    api.stub.down = True
    assert (await api.client.get('/queues')).status_code == 503


# --- A6: the Compose file (R21, R22) ---


def compose() -> dict[str, Any]:
    return yaml.safe_load((ROOT / 'docker' / 'docker-compose.yml').read_text())


def test_every_published_port_is_on_localhost() -> None:
    ports = {name: s.get('ports', []) for name, s in compose()['services'].items()}
    published = [p for service in ports.values() for p in service]
    assert published, 'no ports'
    for port in published:
        assert str(port).startswith('127.0.0.1:'), port
    assert ports['api'] == ['127.0.0.1:8000:8000']
    assert ports['rabbitscout'] == ['127.0.0.1:3001:3000']
    assert ports['postgres'] == ['127.0.0.1:5433:5432']
    assert sorted(ports['rabbitmq']) == ['127.0.0.1:15672:15672', '127.0.0.1:5672:5672']


def test_the_api_and_the_orchestrator_services() -> None:
    services = compose()['services']
    for name in ('api', 'orchestrator'):
        service = services[name]
        assert 'env_file' not in service, name  # D9
        assert service['entrypoint'] == ['python3', '-m', f'shibui_runtime.factory.{name}']
        assert service['restart'] == 'unless-stopped'
        assert service['depends_on'] == {
            'postgres': {'condition': 'service_healthy'},
            'rabbitmq': {'condition': 'service_healthy'},
        }
        env = dict(item.split('=', 1) for item in service['environment'])
        assert env['DATABASE_URL'] == 'postgresql://factory:factory@postgres/factory'
    assert 'healthcheck' in services['api']
    assert 'ports' not in services['orchestrator']
    assert 'rabbitmq-diagnostics' in services['rabbitmq']['healthcheck']['test']
    assert services['rabbitmq']['restart'] == 'unless-stopped'
    assert 'pg_isready' in services['postgres']['healthcheck']['test'][1]
    assert services['postgres']['volumes'] == ['factory-pgdata:/var/lib/postgresql/data']


def test_the_project_its_containers_and_volumes_have_fixed_names() -> None:
    """R22, D13: the names come from the file, not from its directory (`docker`); RabbitMQ's fixed hostname lets a
    recreated container find its queues, and its named volume keeps them across a `down`."""
    file = compose()
    assert file['name'] == 'factory'
    services = file['services']
    for name, service in services.items():
        if name == 'factory-worker':
            assert 'container_name' not in service  # the starter names each worker's container (starter R4)
        else:
            assert service['container_name'] == f'factory-{name}', name
    assert file['volumes'] == {
        'factory-pgdata': {'name': 'factory-pgdata'},
        'factory-rabbitmq': {'name': 'factory-rabbitmq'},
    }
    assert services['rabbitmq']['hostname'] == 'rabbitmq'
    assert services['rabbitmq']['volumes'] == ['factory-rabbitmq:/var/lib/rabbitmq']
