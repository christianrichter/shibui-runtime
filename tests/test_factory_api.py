"""The API (docs/specs/api.md A1 to A13): requests through httpx's ASGI transport, the event streams through uvicorn on
127.0.0.1:0, with the in-memory store, a fake broker, a stubbed management API, a fake cluster (`FakeCluster`, A12),
the checkout's playbooks and the fixture workspace's `sample` as a mounted folder; a few scenarios also over a `PgStore`
on the suites' Postgres connection (store I2), R30's read of `status_events` and R33's of the record's playbooks among
them. The status events and the playbooks' rows a test writes go into Postgres, as the orchestrator writes them
(`Api.status`, `record_playbook`), and the broker carries the job events alone (R30)."""

from __future__ import annotations

import asyncio
import base64
import copy
import json
import shutil
import signal
import sys
from datetime import datetime
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock
from unittest.mock import MagicMock
from uuid import UUID
from uuid import uuid4

import httpx
import pytest
from aio_pika.tools import CallbackCollection

from shibui_runtime.factory import contracts as c
from shibui_runtime.factory.api import events as events_module
from shibui_runtime.factory.api.app import Deps
from shibui_runtime.factory.api.app import create_app
from shibui_runtime.factory.api.broker import AmqpApiBroker
from shibui_runtime.factory.api.events import OVERFLOW
from shibui_runtime.factory.api.events import STATE
from shibui_runtime.factory.api.events import STREAM_BUFFER
from shibui_runtime.factory.api.events import EventHub
from shibui_runtime.factory.api.events import Item
from shibui_runtime.factory.api.events import Stream
from shibui_runtime.factory.api.k8s import API_VERSION
from shibui_runtime.factory.api.k8s import MESSAGES
from shibui_runtime.factory.api.k8s import RUN_LABEL
from shibui_runtime.factory.api.k8s import RUNS
from shibui_runtime.factory.api.k8s import ClusterError
from shibui_runtime.factory.api.k8s import ClusterRefusedError
from shibui_runtime.factory.api.k8s import K8sCluster
from shibui_runtime.factory.api.k8s import playbook_run
from shibui_runtime.factory.api.main import SHUTDOWN_S
from shibui_runtime.factory.management import ManagementClient
from shibui_runtime.factory.orchestrator.core import folder_files
from shibui_runtime.factory.playbooks import WORKSPACE_PLAYBOOKS_DIR
from shibui_runtime.factory.playbooks import Playbook
from shibui_runtime.factory.playbooks import load_playbook
from shibui_runtime.factory.playbooks import load_playbooks
from shibui_runtime.factory.playbooks.files import check_playbook_files
from shibui_runtime.factory.storage import Storage
from shibui_runtime.factory.store import MemoryStore
from shibui_runtime.factory.store import PlaybookRow
from shibui_runtime.factory.store import PlaybookVersionRow
from shibui_runtime.factory.store import StatusEventRow
from shibui_runtime.factory.store import Store
from shibui_runtime.factory.store import StoreUnavailableError
from shibui_runtime.factory.template import JobTemplate
from shibui_runtime.factory.testing import T0
from shibui_runtime.factory.testing import TEMPLATE
from shibui_runtime.factory.testing import Clock
from shibui_runtime.factory.testing import job_row
from shibui_runtime.factory.testing import message_row
from shibui_runtime.factory.testing import task_row
from tests.factory_fakes import FakeManagement
from tests.factory_fakes import FakeS3
from tests.factory_http import API_TOKEN
from tests.factory_http import AUTH
from tests.factory_http import Events
from tests.factory_http import serve
from tests.factory_pg import postgres_store
from tests.factory_rows import decision_row

ROOT = Path(__file__).resolve().parents[1]
BOOKS = load_playbooks(ROOT / 'playbooks')
MOUNTED = {'sample': load_playbook(WORKSPACE_PLAYBOOKS_DIR / 'sample')}  # the fixture workspace's (R2, R33)
JOB = TEMPLATE | {'playbook': 'job'}  # M2's template, through the playbook that runs a task's template (api R4)
M1_I1_JOB: dict[str, Any] = {  # M1's I1 job spec (api's stops)
    'repo': 'alpha',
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
START_ENV = {  # R1: what the start needs (M5: the token, R24; inputs R2: the bucket; M9: the workers' URL, R31)
    'DATABASE_URL': 'postgresql://x',
    'AMQP_URL': 'amqp://admin:amqp-pw@x/',
    'RABBITMQ_MANAGEMENT_URL': 'http://admin:mgmt-pw@x:15672',
    'FACTORY_API_TOKEN': API_TOKEN,
    'FACTORY_S3_BUCKET': 'factory-test',
    'FACTORY_WORKER_AMQP_URL': 'amqp://factory-worker:worker-pw@x/',
}
CREATED_AT = '2026-12-14T10:00:00Z'  # a resource's `creationTimestamp` in the fake cluster


class FakeCluster:
    """The API's Kubernetes client (R32, A12): the runs and the messages by their plural and name, each stored as the
    API server stores it, with a `uid` and a `creationTimestamp`, and a `status` a test sets (`set_status`). `calls`
    holds `create <plural>/<name>` and `get <plural>/<name>`, one per call. `refusal` refuses every create with its
    message (a 400 or 422); `down` fails every call; a name in `hidden` isn't found by its next `get` (a create still
    under way)."""

    def __init__(self) -> None:
        self.objects: dict[str, dict[str, dict[str, Any]]] = {RUNS: {}, MESSAGES: {}}
        self.calls: list[str] = []
        self.refusal: str | None = None
        self.down = False
        self.hidden: set[str] = set()

    async def create(self, plural: str, body: dict[str, Any]) -> bool:
        name = body['metadata']['name']
        self.calls.append(f'create {plural}/{name}')
        if self.down:
            raise ClusterError(f'the Kubernetes API: create {plural}/{name}: answered 503')
        if self.refusal is not None:
            raise ClusterRefusedError(self.refusal)
        if name in self.objects[plural]:
            return False
        stored = copy.deepcopy(body)
        stored['metadata'] |= {'uid': str(uuid4()), 'creationTimestamp': CREATED_AT}
        self.objects[plural][name] = stored
        return True

    async def get(self, plural: str, name: str) -> dict[str, Any] | None:
        self.calls.append(f'get {plural}/{name}')
        if self.down:
            raise ClusterError(f'the Kubernetes API: get {plural}/{name}: no answer: ReadTimeout')
        if name in self.hidden:
            self.hidden.discard(name)
            return None
        found = self.objects[plural].get(name)
        return copy.deepcopy(found) if found is not None else None

    def put(self, plural: str, body: dict[str, Any]) -> dict[str, Any]:
        """An object made by hand (`kubectl apply`), as the API server stores it."""
        stored = copy.deepcopy(body)
        stored['metadata'] |= {'uid': str(uuid4()), 'creationTimestamp': CREATED_AT}
        self.objects[plural][stored['metadata']['name']] = stored
        return stored

    def set_status(self, plural: str, name: UUID, **status: Any) -> None:
        """The operator's write of a status (operator R29)."""
        self.objects[plural][str(name)]['status'] = status

    def spec(self, plural: str, name: UUID) -> dict[str, Any]:
        return self.objects[plural][str(name)]['spec']


class FakeApiBroker:
    def __init__(self, log: list[str]) -> None:
        self.log = log
        self.connected = True
        self.fail_unbind = False  # the connection is down: every unbind fails

    async def listen(self) -> None:
        self.log.append('listen')

    async def bind(self, task_id: UUID) -> None:
        self.log.append(f'bind {task_id}')

    async def unbind(self, task_id: UUID) -> None:
        if self.fail_unbind:
            self.log.append(f'unbind failed {task_id}')
            raise RuntimeError('the connection is down')
        self.log.append(f'unbind {task_id}')


class Management:
    """A stub of RabbitMQ's management API."""

    def __init__(self) -> None:
        self.down = False
        self.queues: dict[str, dict[str, int]] = {}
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
    def __init__(
        self,
        default_playbook: str = 'question',
        store: Store | None = None,
        mounted: dict[str, Playbook] = MOUNTED,
    ) -> None:
        """The app over `store`, by default a `MemoryStore`, whose commits `log` records with the broker's actions;
        `cluster` is the fake cluster, which holds nothing at first; the checkout's built-in playbooks, and the fixture
        workspace's `sample` as a mounted folder (R2, R33)."""
        self.log: list[str] = []
        self.store: Any = MemoryStore() if store is None else store
        if isinstance(self.store, MemoryStore):
            self.store.log = self.log
        self.clock = Clock()
        self.broker = FakeApiBroker(self.log)
        self.hub = EventHub(self.broker.bind, self.broker.unbind)
        self.stub = Management()
        self.management = ManagementClient(
            'http://admin:admin@rabbitmq:15672', transport=httpx.MockTransport(self.stub.handler)
        )
        self.s3 = FakeS3()  # inputs R6: the bucket the API puts the files into
        self.cluster = FakeCluster()
        self.app = create_app(
            Deps(
                self.store,
                self.broker,
                self.hub,
                self.management,
                self.clock,
                BOOKS,
                default_playbook,
                storage=Storage(self.s3, 'factory-test', retry_pause_s=0),
                cluster=self.cluster,
                mounted=mounted,
            ),
            token=API_TOKEN,
        )
        # R24: the token by default; `bare` sends none
        self.client = httpx.AsyncClient(
            transport=httpx.ASGITransport(app=self.app), base_url='http://api', headers=AUTH
        )
        self.bare = httpx.AsyncClient(transport=httpx.ASGITransport(app=self.app), base_url='http://api')

    async def task(self, **fields: Any) -> UUID:
        row = task_row(self.clock(), **fields)
        async with self.store.transaction() as tx:
            await tx.insert_task(row)
        return row.id

    async def job(self, task_id: UUID, **fields: Any) -> UUID:
        row = job_row(task_id, self.clock(), **fields)
        async with self.store.transaction() as tx:
            await tx.insert_job(row)
        return row.id

    async def message(self, task_id: UUID, **fields: Any) -> UUID:
        row = message_row(task_id, self.clock(), **fields)
        async with self.store.transaction() as tx:
            await tx.insert_message(row)
        return row.id

    async def status(self, task_id: UUID, state: c.TaskState = 'running') -> int:
        """A task's status event as the orchestrator records it (orchestrator R54, store R34): its row, with the `seq`
        the task's `status_seq` gives, in one transaction; returns the `seq`."""
        async with self.store.transaction() as tx:
            seq = await tx.next_status_seq(task_id)
            event = c.TaskStatus(task_id=task_id, seq=seq, sent_at=self.clock(), state=state)
            await tx.insert_status_event(
                StatusEventRow(task_id=task_id, seq=seq, event=event.model_dump(mode='json'), created_at=self.clock())
            )
        return seq

    async def job_status(self, task_id: UUID) -> int:
        """A job's status event, recorded as `status` records a task's."""
        async with self.store.transaction() as tx:
            seq = await tx.next_status_seq(task_id)
            event = c.JobStatus(
                task_id=task_id, seq=seq, sent_at=self.clock(), job_id=uuid4(), attempt=1, state='running'
            )
            await tx.insert_status_event(
                StatusEventRow(task_id=task_id, seq=seq, event=event.model_dump(mode='json'), created_at=self.clock())
            )
        return seq

    async def record(self, task_id: UUID) -> None:
        """The orchestrator records a run (orchestrator R48): its task with the run's uid."""
        await self.task(id=task_id, playbook='question', template=None, run_uid=self.uid(task_id))

    def run(self, task_id: UUID | None = None, **spec: Any) -> UUID:
        """A `PlaybookRun` in the fake cluster, not yet recorded: a question task's spec unless `spec` says more."""
        task_id = task_id or uuid4()
        fields = {'playbook': 'question', 'repo': 'alpha', 'prompt': 'What is it?', 'source': 'tui'} | spec
        self.cluster.put(RUNS, playbook_run(task_id, fields))
        return task_id

    def uid(self, task_id: UUID) -> UUID:
        """The `metadata.uid` of the task's run in the fake cluster."""
        return UUID(self.cluster.objects[RUNS][str(task_id)]['metadata']['uid'])

    async def task_with_run(self, **fields: Any) -> UUID:
        """A task Postgres holds with its run's uid (store R35), and its run in the fake cluster."""
        task_id = self.run()
        return await self.task(id=task_id, run_uid=self.uid(task_id), **fields)


@pytest.fixture
async def api() -> Api:
    return Api()


# --- A1: a new task (R4, R5, R27) ---


async def test_a_valid_template_gives_201_and_one_run(api: Api) -> None:
    """R4, R27, D24: a `PlaybookRun` with the template, and no row, no transaction."""
    response = await api.client.post('/tasks', json=JOB | {'source': 'tui'})
    assert response.status_code == 201
    task_id = UUID(response.json()['id'])
    assert api.log == []
    assert api.cluster.calls == [f'create playbookruns/{task_id}']
    spec = api.cluster.spec(RUNS, task_id)
    assert (spec['playbook'], spec['repo'], spec['ref'], spec['source']) == ('job', 'alpha', 'master', 'tui')
    assert spec['template']['prompt'] == TEMPLATE['prompt']
    assert await written(api) == (0, 0, 0)


async def test_m1s_job_spec_serves_as_a_template(api: Api) -> None:
    response = await api.client.post('/tasks', json=M1_I1_JOB | {'playbook': 'job'})
    assert response.status_code == 201
    template = api.cluster.spec(RUNS, UUID(response.json()['id']))['template']
    assert 'session' not in template
    assert template['limits']['max_budget_usd'] == 0.5


@pytest.mark.parametrize(
    ('change', 'reason'),
    [
        ({'repo': 'elsewhere'}, 'is not one the worker knows'),
        ({'pool': 'remote'}, "only 'default'"),
        ({'limits': {'timeout_s': 10_801}}, 'limits.timeout_s: Input should be less than or equal to 10800'),
        ({'prompt': 'x' * (256 * 1024)}, 'above 256 KiB'),
        ({'result_schema': {'type': 'string'}}, 'does not validate'),
    ],
)
async def test_each_check_gives_422(api: Api, change: dict[str, Any], reason: str) -> None:
    response = await api.client.post('/tasks', json=JOB | change)
    assert response.status_code == 422
    assert reason in response.json()['detail']
    assert api.log == []
    assert api.cluster.calls == []


@pytest.mark.parametrize(
    'change',
    [{'tools': {'permission_mode': 'bypassPermissions'}}, {'ref': '--upload-pack=x'}, {'limits': {'timeout_s': 0}}],
)
async def test_the_contracts_models_validate_the_template(api: Api, change: dict[str, Any]) -> None:
    assert (await api.client.post('/tasks', json=JOB | change)).status_code == 422


async def test_a_timeout_of_three_hours_is_taken(api: Api) -> None:
    response = await api.client.post('/tasks', json=JOB | {'limits': {'timeout_s': 10_800}})
    assert response.status_code == 201


# --- A2: replies, approvals, cancels (R9 to R12, R28) ---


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
        ('done', [{'state': 'finished'}, {'state': 'running'}], 409),  # A2, R9: a running job, as a queued one
        ('waiting', [{'state': 'finished', 'second_worker': 'w2'}], 202),  # orchestrator R13: a reply goes on
    ],
)
async def test_a_reply_for_each_task_and_job_state(
    api: Api, state: str, jobs: list[dict[str, Any]], status: int
) -> None:
    task_id = await api.task_with_run(state=state)
    for fields in jobs:
        await api.job(task_id, **fields)
    before = await written(api)
    response = await api.client.post(f'/tasks/{task_id}/messages', json={'text': 'go on', 'source': 'tui'})
    assert response.status_code == status, response.text
    assert await written(api) == before  # R28: no row
    if status != 202:
        assert api.cluster.objects[MESSAGES] == {}
        return
    message_id = response.json()['id']
    assert api.cluster.spec(MESSAGES, UUID(message_id)) == {
        'run': str(task_id),
        'type': 'reply',
        'text': 'go on',
        'source': 'tui',
    }


async def test_a_reply_that_makes_a_spec_above_256_kib_gives_422(api: Api) -> None:
    """R5, R9, D22."""
    task_id = await api.task_with_run(state='done')
    response = await api.client.post(f'/tasks/{task_id}/messages', json={'text': 'x' * (256 * 1024)})
    assert response.status_code == 422
    assert 'above 256 KiB' in response.json()['detail']


@pytest.mark.parametrize(
    ('state', 'status'),
    [('running', 202), ('waiting', 202), ('done', 202), ('failed', 202), ('cancelled', 409)],  # A2, R11
)
async def test_cancels_for_each_task_state(api: Api, state: str, status: int) -> None:
    task_id = await api.task_with_run(state=state)
    cancel = await api.client.post(f'/tasks/{task_id}/cancel', json={'reason': 'not needed'})
    assert cancel.status_code == status
    if status == 202:
        spec = api.cluster.spec(MESSAGES, UUID(cancel.json()['id']))
        assert (spec['type'], spec['text']) == ('cancel', 'not needed')
    else:
        assert api.cluster.objects[MESSAGES] == {}


async def test_texts_above_64_kib_give_422(api: Api) -> None:
    task_id = await api.task_with_run()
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


ROUTES_28 = {  # each route of R9 to R11 and a body it takes
    'messages': {'text': 'And then?'},
    'approvals': {'approved': True, 'text': 'yes'},
    'cancel': {'reason': 'enough'},
}


@pytest.mark.parametrize('route', list(ROUTES_28))
@pytest.mark.parametrize('request_id', [False, True], ids=['fresh', 'request_id'])
async def test_an_input_to_a_task_without_a_run_gets_409_and_writes_nothing(
    api: Api, route: str, request_id: bool
) -> None:
    """R28, D24 (decision 7 of M9's cleanup): a reply, an approval or a cancel to a task Postgres holds without a
    `run_uid`, one made before runs, in a state that would take it and with a reply's files, gets 409 saying so after
    R25's lookup in Postgres, before R9 to R11's checks, any upload and any cluster call: no row, no file, no
    resource."""
    task_id, _ = await waiting_on(api, id=uuid4(), run_uid=None)
    body = ROUTES_28[route] | ({'request_id': str(uuid4())} if request_id else {})
    if route == 'messages':
        body |= {'files': [{'name': 'a.txt', 'content': base64.b64encode(b'abc').decode()}]}
    before = await written(api)
    response = await api.client.post(f'/tasks/{task_id}/{route}', json=body)
    assert (response.status_code, response.json()) == (
        409,
        {'detail': f'task {task_id} was made before runs: it takes no reply, approval or cancel'},
    )
    assert await written(api) == before
    assert api.s3.calls == []
    assert api.cluster.calls == []


async def test_a_repeat_of_a_write_the_old_api_took_gets_its_first_answer(api: Api) -> None:
    """R25 (decision 7 of M9's cleanup): a `request_id` that names a message the old API wrote for a task without a
    run is a repeat, answered 202 with its ID and nothing written or created; one of another kind is a 422."""
    task_id = await api.task(state='done')
    cancel = await api.message(task_id, kind='cancel', text='enough')
    before = await written(api)
    again = await api.client.post(f'/tasks/{task_id}/cancel', json={'reason': 'x', 'request_id': str(cancel)})
    assert (again.status_code, again.json()) == (202, {'id': str(cancel)})
    other = await api.client.post(f'/tasks/{task_id}/messages', json={'text': 'x', 'request_id': str(cancel)})
    assert other.status_code == 422
    assert await written(api) == before
    assert api.cluster.calls == []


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
    assert detail['template']['repo'] == 'alpha'
    assert detail['cost_usd'] == 0.5
    [job] = detail['jobs']
    assert job['result'] == {'answer': '42'}
    assert job['reported_session_id'] is not None
    assert 'spec' not in job
    assert detail['messages'] == []


async def test_the_timeline_is_read_in_a_read_only_transaction(api: Api, monkeypatch: pytest.MonkeyPatch) -> None:
    """R8, R15, store R27, D13: GET /tasks/{id} and the stream's `state` each read the task and its timeline in one
    read-only transaction."""
    task_id = await api.task()
    opened: list[bool] = []
    transaction = api.store.transaction

    def recording(*, read_only: bool = False) -> Any:
        opened.append(read_only)
        return transaction(read_only=read_only)

    monkeypatch.setattr(api.store, 'transaction', recording)
    assert (await api.client.get(f'/tasks/{task_id}')).status_code == 200
    assert opened == [True]
    async with serve(api.app) as base, httpx.AsyncClient(base_url=base, timeout=5, headers=AUTH) as client:
        async with client.stream('GET', f'/tasks/{task_id}/events') as response:
            assert (await Events(response.aiter_lines()).next())[0] == 'state'
    assert opened[1:][-1:] == [True]  # the stream's last transaction, its `state`'s read


# --- A4: the event streams (R15 to R20) ---


def text_delta(task_id: UUID, seq: int, text: str = 'hi') -> bytes:
    event = c.TextDelta(task_id=task_id, job_id=uuid4(), attempt=1, seq=seq, sent_at=c.datetime.now(), text=text)
    return event.model_dump_json().encode()


def task_status(task_id: UUID, seq: int, state: c.TaskState = 'done') -> bytes:
    return c.TaskStatus(task_id=task_id, seq=seq, sent_at=c.datetime.now(), state=state).model_dump_json().encode()


def job_status(task_id: UUID, seq: int) -> bytes:
    job_id = uuid4()
    return (
        c.JobStatus(task_id=task_id, seq=seq, sent_at=c.datetime.now(), job_id=job_id, attempt=1, state='running')
        .model_dump_json()
        .encode()
    )


async def wait_for(condition: Any, timeout_s: float = 3.0) -> None:
    for _ in range(int(timeout_s / 0.01)):
        if condition():
            return
        await asyncio.sleep(0.01)
    raise AssertionError('the condition did not hold in time')


@pytest.fixture
def poll_s(monkeypatch: pytest.MonkeyPatch) -> float:
    """R30's reads of the status events every 0.2 seconds, not every second: long beside a test's steps, which take
    milliseconds, so that a test's write before a new `state` is read only after that state."""
    monkeypatch.setattr(events_module, 'STATUS_POLL_S', 0.2)
    return 0.2


async def seqs(events: Events, count: int) -> list[tuple[str, int]]:
    """The next `count` events, each its kind and its `seq`."""
    found = []
    for _ in range(count):
        kind, data = await events.next()
        found.append((kind, json.loads(data)['seq']))
    return found


async def until_state(events: Events) -> tuple[list[int], dict[str, Any]]:
    """The `seq`s of the events before the next `state`, and that state."""
    before = []
    while True:
        kind, data = await events.next()
        if kind == 'state':
            return before, json.loads(data)
        before.append(json.loads(data)['seq'])


async def test_two_streams_of_one_task(api: Api, caplog: pytest.LogCaptureFixture, poll_s: float) -> None:
    """R15 to R20, R30: bound first, then the state, then the job events from the broker, and the status events from
    Postgres from the state's `status_seq` on, in order and each once, a row written right after the state included;
    every status event from the broker dropped and logged, whoever sent it; R19's new state moves each stream on to
    its `status_seq`; R18: the binding goes after the task's last stream."""
    task_id = await api.task()
    for _ in range(3):  # 0 to 2: in the state already
        await api.status(task_id)
    api.log.clear()
    async with serve(api.app) as base, httpx.AsyncClient(base_url=base, timeout=5, headers=AUTH) as client:
        async with client.stream('GET', f'/tasks/{task_id}/events') as first:
            assert first.status_code == 200
            assert first.headers['content-type'].startswith('text/event-stream')
            one = Events(first.aiter_lines())
            event, data = await one.next()
            assert (event, json.loads(data)['status_seq']) == ('state', 3)
            assert api.log[:3] == ['commit', f'bind {task_id}', 'commit']  # the 404 check, the binding, the state
            await api.status(task_id, 'waiting')  # 3, written right after the state
            assert await seqs(one, 1) == [('task_status', 3)]
            async with client.stream('GET', f'/tasks/{task_id}/events') as second:
                two = Events(second.aiter_lines())
                assert json.loads((await two.next())[1])['status_seq'] == 4
                assert api.log.count(f'bind {task_id}') == 1  # one binding per task
                api.hub.dispatch(text_delta(task_id, 0))
                api.hub.dispatch(b'{"kind": "text"}')  # R20: dropped
                api.hub.dispatch(text_delta(uuid4(), 0))  # another task's
                api.hub.dispatch(task_status(task_id, 4))  # R30: from the broker, dropped
                api.hub.dispatch(job_status(task_id, 4))
                dropped = [r.getMessage() for r in caplog.records if 'from the broker' in r.getMessage()]
                assert dropped == [  # R20, R30: each dropped status logged
                    'a task_status from the broker is dropped: the status events come from Postgres',
                    'a job_status from the broker is dropped: the status events come from Postgres',
                ]
                for events in (one, two):
                    kind, data = await events.next()
                    assert (kind, json.loads(data)['text']) == ('text', 'hi')
                await api.status(task_id, 'running')  # 4
                await api.job_status(task_id)  # 5
                for events in (one, two):
                    assert await seqs(events, 2) == [('task_status', 4), ('job_status', 5)]
                await api.status(task_id)  # 6 and 7, then the broker's connection back: in the new state
                await api.status(task_id)
                api.hub.restored()  # R19
                for events in (one, two):
                    before, state = await until_state(events)  # a read due before the state may have sent them
                    assert before in ([], [6], [6, 7])
                    assert state['status_seq'] == 8
                await api.status(task_id, 'done')  # 8: the next status event after the new state, on both
                for events in (one, two):
                    assert await seqs(events, 1) == [('task_status', 8)]
            await wait_for(lambda: len(api.hub.streams.get(task_id, ())) == 1)
            assert f'unbind {task_id}' not in api.log
            api.hub.dispatch(text_delta(task_id, 1, 'still'))
            assert json.loads((await one.next())[1])['text'] == 'still'
        await wait_for(lambda: f'unbind {task_id}' in api.log)  # R18: after the task's last stream
        await api.hub.wait_unbound()
        assert task_id not in api.hub.streams


async def test_an_invalid_status_row_is_dropped_and_skipped(
    api: Api, caplog: pytest.LogCaptureFixture, poll_s: float
) -> None:
    """R30, R20: each row is validated against the contracts' `Event` before it is sent; an invalid one is dropped,
    logged once, and the stream goes on after it: the next reads, while it is the task's last row, start after it."""
    task_id = await api.task()
    dropped = f'status event 0 of task {task_id} is invalid and dropped'
    async with serve(api.app) as base, httpx.AsyncClient(base_url=base, timeout=5, headers=AUTH) as client:
        async with client.stream('GET', f'/tasks/{task_id}/events') as response:
            events = Events(response.aiter_lines())
            assert (await events.next())[0] == 'state'
            async with api.store.transaction() as tx:
                seq = await tx.next_status_seq(task_id)
                await tx.insert_status_event(
                    StatusEventRow(task_id=task_id, seq=seq, event={'kind': 'task_status'}, created_at=api.clock())
                )
            await wait_for(lambda: dropped in caplog.text)
            await asyncio.sleep(3 * poll_s)  # three more reads, the invalid row still the last
            await api.status(task_id, 'done')
            assert await seqs(events, 1) == [('task_status', 1)]
    assert caplog.text.count(dropped) == 1


async def test_a_failed_read_is_retried_and_the_streams_stay_open(
    api: Api, caplog: pytest.LogCaptureFixture, poll_s: float
) -> None:
    """R30: a read of the rows, or of a run not yet recorded, that fails is logged and tried again; the streams stay
    open, and their job events go on meanwhile."""
    task_id = await api.task()
    unrecorded = api.run()
    async with serve(api.app) as base, httpx.AsyncClient(base_url=base, timeout=5, headers=AUTH) as client:
        async with (
            client.stream('GET', f'/tasks/{task_id}/events') as first,
            client.stream('GET', f'/tasks/{unrecorded}/events') as second,
        ):
            one, two = Events(first.aiter_lines()), Events(second.aiter_lines())
            assert ((await one.next())[0], (await two.next())[0]) == ('state', 'state')
            api.cluster.down = True
            await wait_for(lambda: caplog.text.count(f'the run of task {unrecorded} could not be read') >= 2)
            api.store.unavailable = StoreUnavailableError('down')
            await wait_for(lambda: caplog.text.count('the status events of task') >= 4)
            assert f'the status events of task {task_id} could not be read' in caplog.text
            assert f'the status events of task {unrecorded} could not be read' in caplog.text
            api.hub.dispatch(text_delta(task_id, 0))
            assert (await one.next())[0] == 'text'
            api.store.unavailable = None
            api.cluster.down = False
            await api.status(task_id)
            assert await seqs(one, 1) == [('task_status', 0)]
            await api.record(unrecorded)
            await api.status(unrecorded)
            assert await seqs(two, 1) == [('task_status', 0)]


async def test_a_failed_first_read_keeps_the_stream_of_a_recorded_task(
    api: Api, caplog: pytest.LogCaptureFixture, poll_s: float
) -> None:
    """R30: the first read of a task Postgres holds, without a run, fails right after its `state`: it is logged and
    tried again, and the stream stays open; the failure is no sign of a run refused or gone."""
    task_id = await api.task()
    real = api.store.transaction
    reads: list[bool] = []

    def transaction(*, read_only: bool = False) -> Any:
        if read_only:
            reads.append(True)
            if len(reads) == 2:  # the first read of the rows, right after the state's
                raise StoreUnavailableError('a blip')
        return real(read_only=read_only)

    api.store.transaction = transaction
    async with serve(api.app) as base, httpx.AsyncClient(base_url=base, timeout=5, headers=AUTH) as client:
        async with client.stream('GET', f'/tasks/{task_id}/events') as response:
            events = Events(response.aiter_lines())
            assert (await events.next())[0] == 'state'
            await wait_for(lambda: f'the status events of task {task_id} could not be read' in caplog.text)
            await api.status(task_id)
            assert await seqs(events, 1) == [('task_status', 0)]
    assert f'the run of task {task_id}' not in caplog.text


async def test_a_failed_read_keeps_the_stream_of_a_task_recorded_after_its_state(
    api: Api, caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch, poll_s: float
) -> None:
    """R30: a task recorded after its stream's `state`, which came from its run; then its reads of the rows fail and
    its run is gone."""
    task_id = api.run()
    real = api.store.transaction
    failing: list[bool] = []

    def transaction(*, read_only: bool = False) -> Any:
        if read_only and failing:
            raise StoreUnavailableError('down')
        return real(read_only=read_only)

    monkeypatch.setattr(api.store, 'transaction', transaction)
    failed = f'the status events of task {task_id} could not be read'
    async with serve(api.app) as base, httpx.AsyncClient(base_url=base, timeout=5, headers=AUTH) as client:
        async with client.stream('GET', f'/tasks/{task_id}/events') as response:
            events = Events(response.aiter_lines())
            assert (await events.next())[0] == 'state'
            failing.append(True)
            await api.record(task_id)
            del api.cluster.objects[RUNS][str(task_id)]
            await wait_for(lambda: caplog.text.count(failed) >= 3)  # three failed reads, the run gone
            assert task_id in api.hub.streams
            failing.clear()
            await api.status(task_id)
            assert await seqs(events, 1) == [('task_status', 0)]


@pytest.mark.parametrize('end', ['refused', 'gone'])
async def test_a_stream_of_a_run_not_yet_recorded(api: Api, end: str, poll_s: float) -> None:
    """R29, R30: a task not yet recorded opens with its run's `state`; once recorded, its status events come from
    `seq` 0 on; a stream of a run refused or gone closes, without a final event, and opening it again gets R29's
    404."""
    recorded = api.run()
    ending = api.run()
    async with serve(api.app) as base, httpx.AsyncClient(base_url=base, timeout=5, headers=AUTH) as client:
        async with client.stream('GET', f'/tasks/{recorded}/events') as response:
            events = Events(response.aiter_lines())
            event, data = await events.next()
            state = json.loads(data)
            assert (event, state['id'], state['status_seq'], state['jobs']) == ('state', str(recorded), 0, [])
            await api.record(recorded)
            await api.status(recorded)
            await api.status(recorded, 'waiting')
            assert await seqs(events, 2) == [('task_status', 0), ('task_status', 1)]
        async with client.stream('GET', f'/tasks/{ending}/events') as response:
            events = Events(response.aiter_lines())
            assert (await events.next())[0] == 'state'
            if end == 'refused':
                api.cluster.set_status(RUNS, ending, phase='Refused', reason='Refused', message='no playbook')
            else:
                del api.cluster.objects[RUNS][str(ending)]
            with pytest.raises(EOFError):
                await events.next()
        again = await client.get(f'/tasks/{ending}/events')
        assert again.status_code == 404
        assert again.json()['detail'] == (
            f'task {ending}: its run is refused: no playbook' if end == 'refused' else f'no task {ending}'
        )
        await wait_for(lambda: ending not in api.hub.streams)


async def test_the_binding_is_the_job_events_alone() -> None:
    """R30, contracts R4: the API's queue binds `task.<id>.job.#`, and no status key."""
    task_id = uuid4()
    broker = AmqpApiBroker(MagicMock())
    broker._queue = MagicMock(bind=AsyncMock(), unbind=AsyncMock())
    broker._exchange = MagicMock()
    await broker.bind(task_id)
    await broker.unbind(task_id)
    assert broker._queue.bind.call_args.kwargs['routing_key'] == f'task.{task_id}.job.#'
    assert broker._queue.unbind.call_args.kwargs['routing_key'] == f'task.{task_id}.job.#'
    assert c.events_key(task_id) == f'task.{task_id}.job.#'


async def test_a_state_shows_the_timeline(api: Api) -> None:
    task_id = await api.task(state='running')
    await api.job(task_id, state='running', started_at=api.clock(), worker='w1')
    async with serve(api.app) as base, httpx.AsyncClient(base_url=base, timeout=5, headers=AUTH) as client:
        async with client.stream('GET', f'/tasks/{task_id}/events') as response:
            _event, data = await Events(response.aiter_lines()).next()
    state = json.loads(data)
    assert (state['jobs'][0]['state'], state['jobs'][0]['worker']) == ('running', 'w1')
    assert not [key for key in state['jobs'][0] if 'lease' in key or 'heartbeat' in key]  # api R8 (store R33)


async def test_no_replay_no_ids_and_last_event_id_ignored(api: Api) -> None:
    """R16, contracts R17: a reconnecting client's `Last-Event-ID` changes nothing (a new `state`, then the live
    stream), and no event carries an `id:`: events are never replayed."""
    task_id = await api.task(status_seq=3)
    async with serve(api.app) as base, httpx.AsyncClient(base_url=base, timeout=5, headers=AUTH) as client:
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
    SIGTERM, not at the kill 10 seconds later (k8s R2's grace period). In its own process (factory_api_server):
    served in the test's, uvicorn doesn't wait for the test's connection, and the test would pass without the limit."""
    server = await asyncio.create_subprocess_exec(
        sys.executable, '-m', 'tests.factory_api_server', cwd=ROOT, stdout=asyncio.subprocess.PIPE
    )
    try:
        assert server.stdout is not None
        port, task_id = (await asyncio.wait_for(server.stdout.readline(), 30)).decode().split()
        async with httpx.AsyncClient(base_url=f'http://127.0.0.1:{port}', timeout=5, headers=AUTH) as client:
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


async def test_the_declarations_then_the_queue_and_the_body_reaches_the_hub(monkeypatch: pytest.MonkeyPatch) -> None:
    """R2: `connect` declares, and `listen` declares the API's own queue and consumes it; the wiring: each message's
    body reaches the hub (R30: whoever sent it, so no sender)."""
    declared = AsyncMock()
    monkeypatch.setattr('shibui_runtime.factory.api.broker.declare_api_topology', declared)
    queue = MagicMock(consume=AsyncMock())
    channel = MagicMock(get_exchange=AsyncMock(), declare_queue=AsyncMock(return_value=queue))
    broker = AmqpApiBroker(MagicMock(channel=AsyncMock(return_value=channel)))
    seen: list[bytes] = []
    broker.on_event = seen.append
    await broker.declare()
    assert declared.await_count == 1
    channel.declare_queue.assert_not_called()
    await broker.listen()
    assert channel.declare_queue.call_args.kwargs == {'exclusive': True, 'auto_delete': True}
    await queue.consume.call_args.args[0](MagicMock(body=b'x', user_id='factory-worker'))
    assert seen == [b'x']


async def test_an_overflowing_stream_is_cut_off(api: Api) -> None:
    task_id = await api.task()
    async with serve(api.app) as base, httpx.AsyncClient(base_url=base, timeout=5, headers=AUTH) as client:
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


async def test_an_unbind_that_failed_is_done_once_the_connection_is_back() -> None:
    """api R19."""
    log: list[str] = []
    broker = FakeApiBroker(log)
    hub = EventHub(broker.bind, broker.unbind)
    gone, back = uuid4(), uuid4()
    streams = [await hub.open(gone), await hub.open(back)]
    broker.fail_unbind = True
    for stream in streams:
        hub.close(stream)
    await hub.wait_unbound()
    assert hub.bound == {gone, back}
    reopened = await hub.open(back)
    assert log.count(f'bind {back}') == 1  # still bound: no second binding
    hub.restored()
    await hub.wait_unbound()
    assert log[-1] == f'unbind failed {gone}'
    assert hub.bound == {gone, back}
    broker.fail_unbind = False
    hub.restored()
    await hub.wait_unbound()
    assert log[-1] == f'unbind {gone}'
    assert f'unbind {back}' not in log
    assert hub.bound == {back}
    assert (reopened.queue.get_nowait(), reopened.queue.get_nowait()) == (STATE, STATE)


async def test_the_comment_keeps_an_idle_stream_open(api: Api, monkeypatch: pytest.MonkeyPatch) -> None:
    import fastapi.routing

    monkeypatch.setattr(fastapi.routing, '_PING_INTERVAL', 0.1)
    task_id = await api.task()
    async with serve(api.app) as base, httpx.AsyncClient(base_url=base, timeout=5, headers=AUTH) as client:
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
    """R14, D23: the jobs waiting to start counted from Postgres; the dead letters from the management API, missing
    or there, and no other queue."""
    task_id = await api.task()
    for state in ('queued', 'queued', 'running', 'finished'):
        await api.job(task_id, state=state)
    response = await api.client.get('/queues')
    assert response.status_code == 200
    queues = {q['name']: q for q in response.json()['queues']}
    assert list(queues) == ['jobs.default', c.DEAD_LETTER_QUEUE]
    assert queues['jobs.default'] == {
        'name': 'jobs.default',
        'exists': True,
        'messages_ready': 2,
        'messages_unacknowledged': 0,
        'consumers': 0,
    }
    asked = [r.url.raw_path.decode().removeprefix('/api/queues/%2F/') for r in api.stub.requests]
    assert asked == [c.DEAD_LETTER_QUEUE]  # never `jobs.default`
    assert queues[c.DEAD_LETTER_QUEUE]['exists'] is False
    api.stub.queues[c.DEAD_LETTER_QUEUE] = {'messages_ready': 3, 'messages_unacknowledged': 0, 'consumers': 0}
    dead = (await api.client.get('/queues')).json()['queues'][1]
    assert (dead['exists'], dead['messages_ready']) == (True, 3)
    assert api.stub.requests[0].headers['authorization'].startswith('Basic ')
    assert api.stub.requests[0].url.host == 'rabbitmq'
    api.stub.down = True
    assert (await api.client.get('/queues')).status_code == 503


async def test_the_management_client_opens_a_connection_per_call() -> None:
    """A5, D20."""
    clients: list[tuple[str, int]] = []

    async def app(scope: dict[str, Any], receive: Any, send: Any) -> None:
        assert scope['type'] == 'http'
        clients.append(scope['client'])
        name = scope['raw_path'].decode().removeprefix('/api/queues/%2F/')
        body = {'name': name, 'messages_ready': 0, 'messages_unacknowledged': 0, 'consumers': 0}
        await send({'type': 'http.response.start', 'status': 200, 'headers': [(b'content-type', b'application/json')]})
        await send({'type': 'http.response.body', 'body': json.dumps(body).encode()})

    async with serve(app) as base:
        management = ManagementClient(base)
        try:
            await management.queue(c.DEAD_LETTER_QUEUE)
            await management.queue(c.DEAD_LETTER_QUEUE)
        finally:
            await management.close()
    [(_, first), (_, second)] = clients
    assert first != second


# --- A7 (M3): a task's playbook, the approvals, the decisions (R4 to R10, R23) ---


async def test_a_question_task_with_a_repo_and_a_prompt_and_as_the_default(api: Api) -> None:
    """R4, R27: the run, with its repo, ref and prompt and no template, as for `job`."""
    for body in (
        {'repo': 'alpha', 'prompt': 'What does the operator do?'},
        {'playbook': 'question', 'repo': 'alpha', 'prompt': 'Why?'},
    ):
        response = await api.client.post('/tasks', json=body | {'ref': 'm3', 'source': 'tui'})
        assert response.status_code == 201, response.text
        assert api.cluster.spec(RUNS, UUID(response.json()['id'])) == {
            'playbook': 'question',
            'repo': 'alpha',
            'ref': 'm3',
            'prompt': body['prompt'],
            'source': 'tui',
        }


async def test_the_default_playbook_is_a_setting() -> None:
    api = Api(default_playbook='test-flow')
    response = await api.client.post('/tasks', json={'repo': 'alpha', 'prompt': 'Count.'})
    assert response.status_code == 201
    assert api.cluster.spec(RUNS, UUID(response.json()['id']))['playbook'] == 'test-flow'


@pytest.mark.parametrize(
    ('body', 'reason'),
    [
        (
            {'playbook': 'deploy'},
            "no playbook 'deploy': built-in: job, question, software-change, test-flow, test-guards; mounted folders: "
            'sample; recorded: none',
        ),
        ({'model': 'claude-opus-5-5'}, "playbook question declares its templates: model is a job template's field"),
        ({'result_schema': {'type': 'object'}, 'limits': {'timeout_s': 60}}, 'result_schema, limits is a job'),
        ({'prompt': 'ä' * (32 * 1024 + 1)}, 'the prompt is above 64 KiB of UTF-8'),
        ({'repo': 'elsewhere'}, 'is not one the worker knows'),
        ({'playbook': 'job', 'result_schema': None}, 'the job template does not validate'),
    ],
)
async def test_the_playbook_checks_give_422(api: Api, body: dict[str, Any], reason: str) -> None:
    """R5 (R33: the unknown name's reason names the built-ins, the mounted folders and the recorded names)."""
    response = await api.client.post('/tasks', json={'repo': 'alpha', 'prompt': 'Why?'} | body)
    assert response.status_code == 422
    assert reason in response.json()['detail']
    assert await written(api) == (0, 0, 0)
    assert api.cluster.calls == []


async def test_a_reply_above_64_kib_to_a_playbook_task_gives_422(api: Api) -> None:
    task_id = await api.task_with_run(state='done', playbook='question', template=None)
    big = await api.client.post(f'/tasks/{task_id}/messages', json={'text': 'ä' * (32 * 1024 + 1)})
    assert big.status_code == 422
    assert 'the reply is above 64 KiB' in big.json()['detail']
    assert (await api.client.post(f'/tasks/{task_id}/messages', json={'text': 'a' * (64 * 1024)})).status_code == 202


async def waiting_on(api: Api, approves: bool = True, **task: Any) -> tuple[UUID, UUID]:
    """A waiting task whose newest question names a job, or none; with a run (store R35) unless `task` gives its ID and
    its `run_uid`."""
    if 'id' not in task:
        run = api.run()
        task |= {'id': run, 'run_uid': api.uid(run)}
    task_id = await api.task(state='waiting', playbook='test-flow', template=None, **task)
    job_id = await api.job(task_id, template='count', state='finished')
    await api.message(task_id, kind='question', text='Approve?', source='factory', approves_job_id=job_id)
    if not approves:
        await api.message(task_id, kind='question', text='What now?', source='factory')
    return task_id, job_id


async def test_an_approval_of_a_question_that_names_a_job(api: Api) -> None:
    task_id, _job_id = await waiting_on(api)
    before = await written(api)
    response = await api.client.post(f'/tasks/{task_id}/approvals', json={'approved': False, 'text': 'not yet'})
    assert response.status_code == 202
    assert api.cluster.spec(MESSAGES, UUID(response.json()['id'])) == {
        'run': str(task_id),
        'type': 'approval',
        'text': 'not yet',
        'approved': False,
        'source': 'api',
    }
    assert await written(api) == before


@pytest.mark.parametrize(
    ('state', 'jobs', 'approves', 'detail'),
    [
        ('running', [], True, 'is running: an approval answers a question it waits on'),
        ('done', [], True, 'is done'),
        ('failed', [], True, 'is failed: an approval answers a question it waits on'),  # A7, R10
        ('cancelled', [], True, 'is cancelled'),
        ('waiting', [{'state': 'queued'}], True, 'is queued or running'),
        ('waiting', [{'state': 'running'}], True, 'is queued or running'),  # A7, R10: `running` too
        ('waiting', [], False, 'names no job to approve: reply to it instead'),
    ],
)
async def test_an_approval_is_refused(
    api: Api, state: str, jobs: list[dict[str, Any]], approves: bool, detail: str
) -> None:
    """R10, D15: 409 unless the task waits with nothing running and its newest question names a job; the detail of
    one that names none says to reply instead, also while an older question named one."""
    task_id, _ = await waiting_on(api, approves=approves)
    async with api.store.transaction() as tx:
        await tx.update_task(task_id, state=state)
    for fields in jobs:
        await api.job(task_id, **fields)
    response = await api.client.post(f'/tasks/{task_id}/approvals', json={'approved': True})
    assert response.status_code == 409
    assert detail in response.json()['detail']
    assert api.cluster.objects[MESSAGES] == {}


# --- A10: a write repeated with its request_id (R25, D19) ---

ROUTES_25 = ('tasks', 'messages', 'approvals', 'cancel')


async def write_of(api: Api, route: str) -> tuple[str, dict[str, Any], int, UUID | None]:
    """A route's path, a body it takes, its status, and the task with a run it writes to (none for a new task), with
    that task in a state that takes it."""
    if route == 'tasks':
        return '/tasks', JOB | {'source': 'tui'}, 201, None
    if route == 'messages':
        task_id = await api.task_with_run(state='done')
        return f'/tasks/{task_id}/messages', {'text': 'go on'}, 202, task_id
    if route == 'approvals':
        task_id, _ = await waiting_on(api)
        return f'/tasks/{task_id}/approvals', {'approved': True, 'text': 'yes'}, 202, task_id
    task_id = await api.task_with_run(state='running')
    return f'/tasks/{task_id}/cancel', {'reason': 'enough'}, 202, task_id


async def written(api: Api) -> tuple[int, int, int]:
    """The tasks, the messages and the inputs the store holds (D24: the API writes none of them)."""
    async with api.store.transaction(read_only=True) as tx:
        tasks = await tx.list_tasks(limit=500)
        messages = [m for t in tasks for m in await tx.messages_of_task(t.id)]
        inputs = [i for t in tasks for i in await tx.inputs_of_task(t.id)]
    return len(tasks), len(messages), len(inputs)


def created(api: Api) -> list[str]:
    """The creates the fake cluster took, as `create <plural>/<name>`."""
    return [call for call in api.cluster.calls if call.startswith('create')]


@pytest.mark.parametrize('route', ['messages', 'approvals', 'cancel'])
async def test_a_repeat_after_the_state_changed_gets_the_first_answer(api: Api, route: str) -> None:
    """A10, R25: the lookup comes before R9 to R11's checks: a reply repeated once its task runs, an approval once a
    newer question names no job, a cancel once its task is cancelled, each get the first 202."""
    path, body, _, task_id = await write_of(api, route)
    assert task_id is not None
    request_id = uuid4()
    assert (await api.client.post(path, json=body | {'request_id': str(request_id)})).status_code == 202
    if route == 'approvals':
        await api.message(task_id, kind='question', text='What now?', source='factory')
    else:
        async with api.store.transaction() as tx:
            await tx.update_task(task_id, state='running' if route == 'messages' else 'cancelled')
    before, creates = await written(api), created(api)
    again = await api.client.post(path, json=body | {'request_id': str(request_id)})
    assert (again.status_code, again.json()) == (202, {'id': str(request_id)})
    assert (await written(api), created(api)) == (before, creates)
    assert (await api.client.post(path, json=body)).status_code == 409  # a new request is judged by the state


async def test_a_request_id_naming_another_tasks_or_another_kinds_message_gets_422(api: Api) -> None:
    """A10, R25: a message route's `request_id` that names a message the record holds, of another task or of another
    kind than the route's, gets 422, and nothing is written or created."""
    task_id = await api.task_with_run(state='done')
    other = await api.task_with_run(state='done')
    reply_id = await api.message(task_id, kind='reply', text='go on')
    for path, body in (
        (f'/tasks/{other}/messages', {'text': 'go on'}),
        (f'/tasks/{task_id}/cancel', {'reason': 'enough'}),
        (f'/tasks/{task_id}/approvals', {'approved': True}),
    ):
        response = await api.client.post(path, json=body | {'request_id': str(reply_id)})
        assert response.status_code == 422, path
        assert f'request_id {reply_id} names a reply of task {task_id}' in response.json()['detail']
    assert created(api) == []


@pytest.mark.parametrize('route', ROUTES_25)
async def test_a_request_without_request_id_gets_a_fresh_id(api: Api, route: str) -> None:
    """A10, R25: without a `request_id` the API makes the ID, as before; the same body sent twice creates twice."""
    path, body, status, _ = await write_of(api, route)
    first = await api.client.post(path, json=body)
    second = await api.client.post(path, json=body)
    assert (first.status_code, second.status_code) == (status, status)
    assert first.json()['id'] != second.json()['id']
    assert len(created(api)) == 2


async def test_a_refused_first_request_leaves_nothing_and_its_repeat_is_judged_anew(api: Api) -> None:
    """A10, R25: only a request that was taken is remembered: a reply refused with 409 while its task runs created
    nothing, and the same request, once the task waits, is a new one and taken; a task refused with 422 the same."""
    task_id = await api.task_with_run(state='running')
    request_id = uuid4()
    body = {'text': 'go on', 'request_id': str(request_id)}
    assert (await api.client.post(f'/tasks/{task_id}/messages', json=body)).status_code == 409
    assert created(api) == []
    async with api.store.transaction() as tx:
        await tx.update_task(task_id, state='waiting')
    taken = await api.client.post(f'/tasks/{task_id}/messages', json=body)
    assert (taken.status_code, taken.json()) == (202, {'id': str(request_id)})
    assert created(api) == [f'create runmessages/{request_id}']
    task_request = uuid4()
    refused = await api.client.post('/tasks', json=JOB | {'repo': 'elsewhere', 'request_id': str(task_request)})
    assert refused.status_code == 422
    created_task = await api.client.post('/tasks', json=JOB | {'request_id': str(task_request)})
    assert (created_task.status_code, created_task.json()) == (201, {'id': str(task_request)})


async def test_the_repeats_order(api: Api) -> None:
    """A10, R25: R12's 404 for an unknown task comes first; then the lookup, before R5's checks and the 64 KiB
    checks; the repeat's body isn't compared."""
    request_id = uuid4()
    unknown = await api.client.post(f'/tasks/{uuid4()}/cancel', json={'reason': 'x', 'request_id': str(request_id)})
    assert unknown.status_code == 404
    task_id = await api.task_with_run(state='running')
    first = await api.client.post(f'/tasks/{task_id}/cancel', json={'reason': 'x', 'request_id': str(request_id)})
    assert first.status_code == 202
    big = 'a' * (64 * 1024 + 1)
    for body in ({'reason': big}, {'reason': 'something else'}):
        again = await api.client.post(f'/tasks/{task_id}/cancel', json=body | {'request_id': str(request_id)})
        assert (again.status_code, again.json()) == (202, {'id': str(request_id)})
    stranger, in_cluster = uuid4(), uuid4()  # an unknown task, and a RunMessage of its ID in the cluster (M9)
    api.cluster.put(MESSAGES, {'metadata': {'name': str(in_cluster)}, 'spec': {'run': str(stranger), 'type': 'cancel'}})
    held = await api.message(task_id, kind='cancel', text='y')  # a cancel Postgres holds
    for named in (held, in_cluster):  # both after R12's 404
        unknown = await api.client.post(f'/tasks/{stranger}/cancel', json={'reason': 'x', 'request_id': str(named)})
        assert (unknown.status_code, unknown.json()) == (404, {'detail': f'no task {stranger}'})
    task_request = uuid4()
    created_task = await api.client.post('/tasks', json=JOB | {'request_id': str(task_request)})
    assert created_task.status_code == 201
    for change in ({'playbook': 'no-such-playbook'}, {'repo': 'elsewhere'}, {'prompt': 'another'}):
        again = await api.client.post('/tasks', json=JOB | change | {'request_id': str(task_request)})
        assert (again.status_code, again.json()) == (201, {'id': str(task_request)})
    assert (await api.client.post('/tasks', json=JOB | {'request_id': 'not-a-uuid'})).status_code == 422
    template = api.cluster.spec(RUNS, task_request)['template']
    assert 'request_id' not in template
    assert api.cluster.spec(MESSAGES, request_id)['text'] == 'x'


async def test_the_timeline_and_the_decisions(api: Api) -> None:
    """R7, R8, R23 (M3): the playbook, the spec, the jobs' templates and params, the messages' `taken_at` and
    `approves_job_id`, the decisions without and with their inputs."""
    task_id = await api.task(state='waiting', playbook='test-guards', template=None, spec='S')
    job_id = await api.job(task_id, template='mr', state='finished', params={'title': 'T'}, result={'mr_title': 'T'})
    question_id = await api.message(task_id, kind='question', text='Approve?', source='factory', approves_job_id=job_id)
    await api.message(task_id, kind='approval', approved=True, approves_job_id=job_id, taken_at=api.clock())
    async with api.store.transaction() as tx:
        await tx.insert_decision(
            decision_row(
                task_id,
                api.clock(),
                action='start_job',
                reason='rule 1',
                output={'action': 'start_job', 'reason': 'rule 1', 'template': 'mr'},
                job_id=job_id,
                cost_usd=0.001,
            )
        )
        await tx.insert_decision(
            decision_row(
                task_id, api.clock(), call=2, failure='stopped', verdict='call: stopped', message_id=question_id
            )
        )
    [summary] = (await api.client.get('/tasks')).json()
    assert summary['playbook'] == 'test-guards'
    detail = (await api.client.get(f'/tasks/{task_id}')).json()
    assert (detail['playbook'], detail['spec']) == ('test-guards', 'S')
    assert 'workspace' not in detail
    [job] = detail['jobs']
    assert (job['template'], job['params']) == ('mr', {'title': 'T'})
    question, approval = detail['messages']
    assert (question['approves_job_id'], question['taken_at']) == (str(job_id), None)
    assert (approval['approves_job_id'], approval['taken_at'] is not None) == (str(job_id), True)
    first, second = detail['decisions']
    assert (first['call'], first['action'], first['template'], first['verdict'], first['job_id']) == (
        1,
        'start_job',
        'mr',
        'ok',
        str(job_id),
    )
    assert (first['model'], first['cost_usd'], first['claude_version']) == ('claude-haiku-5-5', 0.001, '2.1.316')
    assert (second['action'], second['template'], second['message_id']) == (None, None, str(question_id))
    assert 'input' not in first
    assert 'output' not in first
    full = (await api.client.get(f'/tasks/{task_id}/decisions')).json()
    assert [d['call'] for d in full] == [1, 2]
    assert full[0]['input'] == {'task': {'id': str(task_id)}}
    assert full[0]['output']['template'] == 'mr'
    assert (full[1]['failure'], full[1]['output']) == ('stopped', None)
    assert (full[0]['playbook_version'], full[0]['frame_version']) == ('a' * 64, 'b' * 64)
    assert (await api.client.get(f'/tasks/{uuid4()}/decisions')).status_code == 404


async def test_the_api_on_postgres() -> None:
    """A1, A2, A7, A10 (R8, R12, R23, R25, R28) over a `PgStore` on the suites' connection (store I2), one request after
    another: the timeline and the decisions read, an unknown task's 404, R25's lookup of a message the record holds
    and of a run, and a task without a run's 409, each writing nothing. That the API asks for a read-only transaction
    for the timeline: test_the_timeline_is_read_in_a_read_only_transaction, on the memory store; what one gives on a
    pool: the store suite's pool test. No test reads the API's timeline on a pool."""
    async with postgres_store() as pg:
        api = Api(store=pg)
        task_id = await api.task_with_run(state='done', source='tui')
        reply = await api.message(task_id, kind='reply', text='And then?', source='tui')
        async with api.store.transaction() as tx:
            await tx.insert_decision(decision_row(task_id, api.clock(), cost_usd=0.001))
        before = await written(api)
        again = await api.client.post(f'/tasks/{task_id}/messages', json={'text': 'x', 'request_id': str(reply)})
        assert (again.status_code, again.json()) == (202, {'id': str(reply)})
        repeated = await api.client.post('/tasks', json=JOB | {'request_id': str(task_id)})
        assert (repeated.status_code, repeated.json()) == (201, {'id': str(task_id)})
        detail = (await api.client.get(f'/tasks/{task_id}')).json()
        assert (detail['state'], detail['source'], detail['template']['repo'], detail['jobs']) == (
            'done',
            'tui',
            'alpha',
            [],
        )
        assert [(m['kind'], m['text']) for m in detail['messages']] == [('reply', 'And then?')]
        [decision] = detail['decisions']
        assert (decision['cost_usd'], 'input' in decision) == (0.001, False)
        assert (await api.client.get(f'/tasks/{uuid4()}')).status_code == 404
        [full] = (await api.client.get(f'/tasks/{task_id}/decisions')).json()
        assert full['input'] == {'task': {'id': str(task_id)}}
        plain = await api.task(state='done')
        refused = await api.client.post(f'/tasks/{plain}/cancel', json={'reason': 'enough'})
        assert refused.status_code == 409
        assert await written(api) == (before[0] + 1, before[1], before[2])  # `plain` alone, written by the test
        assert created(api) == []


def test_the_apis_start_refuses_a_bad_playbook_or_default(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """R2 (M3; playbooks R1, R5; M10, D31: the built-ins and the mounted folders apart): with the fixture workspace, a
    bad playbook, a bad default, a missing workspace directory and a built-in name copied into a workspace."""
    from shibui_runtime.factory.api import main as api_main
    from shibui_runtime.factory.api.main import Config
    from shibui_runtime.factory.api.main import playbooks_of

    env = START_ENV
    config = Config.from_env(env | {'FACTORY_PLAYBOOKS_DIR': str(ROOT / 'playbooks')})
    assert config.default_playbook == 'question'
    builtins, mounted = playbooks_of(config)
    assert (sorted(builtins), sorted(mounted)) == (sorted(BOOKS), ['sample'])
    with pytest.raises(SystemExit, match="FACTORY_DEFAULT_PLAYBOOK names 'deploy'"):
        playbooks_of(
            Config.from_env(
                env | {'FACTORY_PLAYBOOKS_DIR': str(ROOT / 'playbooks'), 'FACTORY_DEFAULT_PLAYBOOK': 'deploy'}
            )
        )
    (tmp_path / 'bad').mkdir()
    with pytest.raises(SystemExit, match='a playbook fails its checks'):
        playbooks_of(Config.from_env(env | {'FACTORY_PLAYBOOKS_DIR': str(tmp_path)}))
    workspace = tmp_path / 'conf' / 'playbooks'
    monkeypatch.setattr(api_main, 'WORKSPACE_PLAYBOOKS_DIR', workspace)
    builtins, mounted = playbooks_of(config)
    assert (sorted(builtins), mounted) == (sorted(BOOKS), {})
    shutil.copytree(ROOT / 'playbooks' / 'question', workspace / 'question')
    with pytest.raises(SystemExit, match='a playbook fails its checks') as raised:
        playbooks_of(config)
    assert str(workspace / 'question') in str(raised.value)
    assert str(ROOT / 'playbooks' / 'question') in str(raised.value)


# --- A8 (M4): a task's Linear issue and the source `linear` (R4, R5, R7, R8; linear R40, D13) ---


async def test_a_tasks_linear_issue_is_stored_and_returned(api: Api) -> None:
    """linear R40: named in the run as `linearIssue` (R27), given by GET /tasks/{id} from the run (R29) and, once the
    task is recorded, by GET /tasks and GET /tasks/{id}; null without one."""
    with_issue = await api.client.post(
        '/tasks',
        json={'playbook': 'software-change', 'repo': 'alpha', 'prompt': 'Fix it.', 'linear_issue': 'ENG-7'},
    )
    without = await api.client.post('/tasks', json={'playbook': 'software-change', 'repo': 'beta', 'prompt': 'Hi.'})
    assert (with_issue.status_code, without.status_code) == (201, 201)
    own, none = UUID(with_issue.json()['id']), UUID(without.json()['id'])
    assert api.cluster.spec(RUNS, own)['linearIssue'] == 'ENG-7'
    assert 'linearIssue' not in api.cluster.spec(RUNS, none)
    for recorded in (False, True):
        if recorded:  # as the orchestrator records them (orchestrator R48)
            for task_id, issue in ((own, 'ENG-7'), (none, None)):
                fields = {'playbook': 'software-change', 'template': None, 'linear_issue': issue}
                await api.task(id=task_id, run_uid=api.uid(task_id), **fields)
            listed = {t['id']: t['linear_issue'] for t in (await api.client.get('/tasks')).json()}
            assert listed == {str(own): 'ENG-7', str(none): None}
        assert (await api.client.get(f'/tasks/{own}')).json()['linear_issue'] == 'ENG-7'
        assert (await api.client.get(f'/tasks/{none}')).json()['linear_issue'] is None


async def test_a_job_task_takes_a_linear_issue_outside_its_template(api: Api) -> None:
    """linear R40: for every playbook, `job` included; the issue is the task's, not a field of its job template."""
    response = await api.client.post('/tasks', json=JOB | {'linear_issue': 'OPS-12'})
    assert response.status_code == 201, response.text
    spec = api.cluster.spec(RUNS, UUID(response.json()['id']))
    assert spec['linearIssue'] == 'OPS-12'
    assert 'linear_issue' not in spec['template']


@pytest.mark.parametrize(
    'issue', ['eng-7', 'Eng-7', 'ENG', 'ENG-', '-7', '7-7', '', ' ENG-7', 'ENG-7 ', 'ENG 7', 'ENG-7a']
)
async def test_a_bad_linear_issue_gives_422(api: Api, issue: str) -> None:
    """R5, linear R40: an issue that doesn't match `^[A-Z][A-Z0-9]*-[0-9]+$`, the empty string included, is refused,
    and nothing is written."""
    response = await api.client.post(
        '/tasks', json={'playbook': 'software-change', 'repo': 'alpha', 'prompt': 'Fix it.', 'linear_issue': issue}
    )
    assert response.status_code == 422
    assert [error['loc'] for error in response.json()['detail']] == [['body', 'linear_issue']]
    assert api.log == []
    assert api.cluster.calls == []


async def test_source_linear_on_tasks_messages_approvals_and_cancels(api: Api) -> None:
    """R4, R9 to R11, R27, R28, linear R40: each write takes the source `linear`, which its run or its message
    carries, a cancel of a task not yet recorded (R29) included; a source the contracts don't know is still a 422."""
    created_task = await api.client.post(
        '/tasks', json={'playbook': 'software-change', 'repo': 'alpha', 'prompt': 'Fix it.', 'source': 'linear'}
    )
    assert created_task.status_code == 201
    task_id = UUID(created_task.json()['id'])
    assert api.cluster.spec(RUNS, task_id)['source'] == 'linear'
    done = await api.task_with_run(state='done', playbook='question', template=None)
    waiting, _ = await waiting_on(api)
    answers = [
        await api.client.post(f'/tasks/{done}/messages', json={'text': 'And then?', 'source': 'linear'}),
        await api.client.post(f'/tasks/{waiting}/approvals', json={'approved': True, 'source': 'linear'}),
        await api.client.post(f'/tasks/{task_id}/cancel', json={'reason': 'Stopped in Linear', 'source': 'linear'}),
    ]
    assert [a.status_code for a in answers] == [202, 202, 202]
    specs = [api.cluster.spec(MESSAGES, UUID(a.json()['id'])) for a in answers]
    assert [(spec['type'], spec['source']) for spec in specs] == [
        ('reply', 'linear'),
        ('approval', 'linear'),
        ('cancel', 'linear'),
    ]
    refused = await api.client.post('/tasks', json={'repo': 'alpha', 'prompt': 'Hi.', 'source': 'slack'})
    assert refused.status_code == 422


# --- A9 (M5): the token (api R24, D16) ---

OTHER_TOKEN = 'other-token-' + 'y' * 32  # the tests' own
WRONG_HEADERS = {
    'no header': {},
    'another token': {'Authorization': f'Bearer {OTHER_TOKEN}'},
    'Basic': {'Authorization': f'Basic {API_TOKEN}'},
    'Token': {'Authorization': f'Token {API_TOKEN}'},
    'the token alone': {'Authorization': API_TOKEN},
}
ROUTES = [  # every route but GET /health (R24), FastAPI's own and an unknown path included
    ('POST', '/tasks', JOB),
    ('GET', '/tasks', None),
    ('GET', '/tasks/{task}', None),
    ('POST', '/tasks/{task}/messages', {'text': 'And then?'}),
    ('POST', '/tasks/{task}/approvals', {'approved': True}),
    ('POST', '/tasks/{task}/cancel', {'reason': 'enough'}),
    ('GET', '/tasks/{task}/decisions', None),
    ('GET', '/tasks/{task}/events', None),
    ('GET', '/queues', None),
    ('GET', '/sessions/{task}', None),
    ('GET', '/sessions/{task}/files/{task}.jsonl', None),
    ('GET', '/docs', None),
    ('GET', '/redoc', None),
    ('GET', '/openapi.json', None),
    ('GET', '/docs/oauth2-redirect', None),
    ('GET', '/nope', None),
    ('POST', '/health', None),
]


def assert_refused(response: httpx.Response) -> None:
    """R24: 401 with `WWW-Authenticate: Bearer`, its detail naming neither the token nor what the request sent."""
    assert response.status_code == 401
    assert response.headers['www-authenticate'] == 'Bearer'
    assert response.json() == {'detail': 'the API asks for its token'}
    for value in (API_TOKEN, OTHER_TOKEN, 'Basic', 'Token'):
        assert value not in response.text


async def nothing_happened(api: Api, tasks: int) -> None:
    """R24: a refused request reaches neither the store nor the cluster: no transaction, no task, no call."""
    assert api.log == []
    assert len(api.store.tables.tasks) == tasks
    assert api.cluster.calls == []
    assert api.s3.calls == []  # R26: nor S3


@pytest.mark.parametrize('headers', list(WRONG_HEADERS.values()), ids=list(WRONG_HEADERS))
@pytest.mark.parametrize(('method', 'path', 'body'), ROUTES, ids=[f'{m} {p}' for m, p, _ in ROUTES])
async def test_every_route_but_health_asks_for_the_token(
    api: Api, method: str, path: str, body: Any, headers: dict[str, str]
) -> None:
    """A9, R24: every route but GET /health answers 401 without the token, with another one or another scheme;
    nothing is written or created."""
    task_id, _ = await waiting_on(api)
    api.log.clear()
    api.cluster.calls.clear()
    response = await api.bare.request(method, path.format(task=task_id), json=body, headers=headers)
    assert_refused(response)
    await nothing_happened(api, tasks=1)


async def test_an_unknown_task_and_a_body_that_does_not_validate_get_401_not_404_or_422(api: Api) -> None:
    """A9, R24: the token comes before anything else is read or checked, the body included."""
    unknown = uuid4()
    for method, path, body in [
        ('GET', f'/tasks/{unknown}', None),
        ('POST', f'/tasks/{unknown}/cancel', {'reason': 'enough'}),
        ('GET', f'/tasks/{unknown}/events', None),
        ('POST', '/tasks', {'repo': 'elsewhere', 'playbook': 'deploy'}),
        ('POST', '/tasks', {'limits': 'not an object'}),
        ('GET', '/tasks/not-a-uuid', None),
        ('GET', f'/sessions/{unknown}', None),
        ('GET', '/sessions/not-a-uuid/files/x', None),
        ('GET', '/tasks?limit=0', None),
    ]:
        assert_refused(await api.bare.request(method, path, json=body))
        assert_refused(await api.bare.request(method, path, json=body, headers=WRONG_HEADERS['another token']))
    await nothing_happened(api, tasks=0)
    assert (await api.client.get(f'/tasks/{unknown}')).status_code == 404  # with the token, as before
    assert (await api.client.post('/tasks', json={'limits': 'not an object'})).status_code == 422


async def test_with_the_token_each_route_answers_as_before(api: Api) -> None:
    """A9, R24: with the token, each route answers as it did; GET /health needs none."""
    task_id, _ = await waiting_on(api)
    answers = {
        'POST /tasks': (await api.client.post('/tasks', json=JOB)).status_code,
        'GET /tasks': (await api.client.get('/tasks')).status_code,
        'GET /tasks/{id}': (await api.client.get(f'/tasks/{task_id}')).status_code,
        'POST messages': (await api.client.post(f'/tasks/{task_id}/messages', json={'text': 'Go.'})).status_code,
        'GET decisions': (await api.client.get(f'/tasks/{task_id}/decisions')).status_code,
        'GET /queues': (await api.client.get('/queues')).status_code,
        'GET /docs': (await api.client.get('/docs')).status_code,
        'GET /redoc': (await api.client.get('/redoc')).status_code,
        'GET /openapi.json': (await api.client.get('/openapi.json')).status_code,
        'GET /docs/oauth2-redirect': (await api.client.get('/docs/oauth2-redirect')).status_code,
        'GET /nope': (await api.client.get('/nope')).status_code,
        'POST /health': (await api.client.post('/health')).status_code,
        'POST cancel': (await api.client.post(f'/tasks/{task_id}/cancel', json={})).status_code,
    }
    assert answers == {
        'POST /tasks': 201,
        'GET /tasks': 200,
        'GET /tasks/{id}': 200,
        'POST messages': 202,
        'GET decisions': 200,
        'GET /queues': 200,
        'GET /docs': 200,
        'GET /redoc': 200,
        'GET /openapi.json': 200,
        'GET /docs/oauth2-redirect': 200,
        'GET /nope': 404,
        'POST /health': 405,
        'POST cancel': 202,
    }
    for headers in WRONG_HEADERS.values():  # R3, R24: /health stays open, whatever the request carries
        response = await api.bare.get('/health', headers=headers)
        assert (response.status_code, response.json()['down']) == (200, [])


@pytest.mark.parametrize(
    ('value', 'status'),
    [
        # what D17 lets pass: `Bearer`, one or more spaces (RFC 9110 11.4: 1*SP after the scheme), the token
        pytest.param(f'Bearer {API_TOKEN}', 200, id='one space'),
        pytest.param(f'Bearer  {API_TOKEN}', 200, id='two spaces after the scheme'),
        pytest.param(f'Bearer    {API_TOKEN}', 200, id='four spaces after the scheme'),
        # the scheme in any case (RFC 9110 11.1)
        pytest.param(f'bearer {API_TOKEN}', 200, id='lower case'),
        pytest.param(f'BEARER {API_TOKEN}', 200, id='upper case'),
        # spaces and tabs around the field's value aren't part of it (RFC 9110 5.5)
        pytest.param(f'Bearer {API_TOKEN} ', 200, id='trailing space'),
        pytest.param(f' Bearer {API_TOKEN}\t', 200, id='leading space, trailing tab'),
        pytest.param(f'\t Bearer {API_TOKEN} \t', 200, id='tab and space at both ends'),
        # each form D17 lists as refused: a tab between `Bearer` and the token, alone or with spaces
        pytest.param(f'Bearer\t{API_TOKEN}', 401, id='tab after the scheme'),
        pytest.param(f'Bearer \t{API_TOKEN}', 401, id='space then tab'),
        pytest.param(f'Bearer\t {API_TOKEN}', 401, id='tab then space'),
        pytest.param(f'Bearer \t {API_TOKEN}', 401, id='space, tab, space'),
        # `Bearer` with nothing after it
        pytest.param('Bearer', 401, id='Bearer alone'),
        pytest.param('Bearer   ', 401, id='Bearer and spaces'),
        # `Bearer` with the token right after it
        pytest.param(f'Bearer{API_TOKEN}', 401, id='no space'),
        # white space inside the token
        pytest.param(f'Bearer {API_TOKEN[:20]} {API_TOKEN[20:]}', 401, id='space inside the token'),
        pytest.param(f'Bearer {API_TOKEN[:20]}\t{API_TOKEN[20:]}', 401, id='tab inside the token'),
        # another token
        pytest.param(f'Bearer {API_TOKEN}x', 401, id='longer token'),
        pytest.param(f'Bearer {API_TOKEN[:-1]}', 401, id='shorter token'),
        # another white-space character at either end stays part of the value (RFC 9110 5.5: OWS is SP and HTAB)
        pytest.param(f'\x0bBearer {API_TOKEN}', 401, id='leading vertical tab'),
        pytest.param(f'Bearer {API_TOKEN}\x0c', 401, id='trailing form feed'),
        pytest.param(f'\x0cBearer {API_TOKEN}', 401, id='leading form feed'),
        pytest.param(f'Bearer {API_TOKEN}\x0b', 401, id='trailing vertical tab'),
    ],
)
async def test_the_header_is_read_as_rfc_9110_reads_credentials(api: Api, value: str, status: int) -> None:
    """A9, R24, D17: each case of api D17, a row: what it lets pass passes, and each form it refuses gets R24's whole
    401 (`assert_refused`)."""
    response = await api.bare.get('/tasks', headers={'Authorization': value})
    if status == 401:
        assert_refused(response)
    else:
        assert response.status_code == 200


@pytest.mark.parametrize('other', [f'Bearer {OTHER_TOKEN}', f'Basic {API_TOKEN}'], ids=['another token', 'Basic'])
async def test_only_the_first_authorization_header_is_read(api: Api, other: str) -> None:
    """A9, R24, D17: of two `Authorization` headers only the first is read: the token first gives 200, the token
    second 401."""
    ours = AUTH['Authorization']
    first = await api.bare.get('/tasks', headers=[('Authorization', ours), ('Authorization', other)])
    assert first.request.headers.get_list('authorization') == [ours, other]  # httpx sends both lines, in order
    assert first.status_code == 200
    second = await api.bare.get('/tasks', headers=[('Authorization', other), ('Authorization', ours)])
    assert second.request.headers.get_list('authorization') == [other, ours]
    assert_refused(second)


async def test_the_event_stream_asks_for_the_token(api: Api) -> None:
    """A9, R24, R15: through uvicorn, the stream answers 401 without the token and with another one, and opens with
    its `state` with the token."""
    task_id = await api.task(status_seq=3)
    async with serve(api.app) as base, httpx.AsyncClient(base_url=base, timeout=5) as client:
        for headers in WRONG_HEADERS.values():
            async with client.stream('GET', f'/tasks/{task_id}/events', headers=headers) as response:
                await response.aread()
                assert_refused(response)
        assert task_id not in api.hub.streams
        async with client.stream('GET', f'/tasks/{task_id}/events', headers=AUTH) as response:
            assert response.status_code == 200
            event, data = await Events(response.aiter_lines()).next()
            assert (event, json.loads(data)['status_seq']) == ('state', 3)


async def test_the_middleware_reads_no_body_and_passes_lifespan() -> None:
    """R24: a refused request is answered without `receive` being called, so no body is read; a scope
    that isn't `http` (the lifespan) and GET /health reach the app untouched; the app gets `send` as it is, so a stream
    isn't buffered."""
    from starlette.datastructures import Secret

    from shibui_runtime.factory.api.auth import TokenMiddleware

    reached: list[tuple[str, Any]] = []

    async def app(scope: Any, receive: Any, send: Any) -> None:
        reached.append((scope['type'], send))

    middleware = TokenMiddleware(app, Secret(API_TOKEN))
    received: list[str] = []
    sent: list[dict[str, Any]] = []

    async def receive() -> dict[str, Any]:
        received.append('receive')
        return {'type': 'http.request', 'body': b'{}', 'more_body': False}

    async def send(message: dict[str, Any]) -> None:
        sent.append(message)

    def scope(method: str, path: str, *headers: tuple[bytes, bytes]) -> dict[str, Any]:
        return {'type': 'http', 'method': method, 'path': path, 'headers': list(headers)}

    await middleware(scope('POST', '/tasks'), receive, send)
    assert received == []
    assert reached == []
    assert sent[0]['status'] == 401
    assert (b'www-authenticate', b'Bearer') in sent[0]['headers']
    await middleware({'type': 'lifespan'}, receive, send)
    await middleware(scope('GET', '/health'), receive, send)
    await middleware(scope('GET', '/tasks', (b'authorization', f'Bearer {API_TOKEN}'.encode())), receive, send)
    assert reached == [('lifespan', send), ('http', send), ('http', send)]
    assert API_TOKEN not in repr(middleware)


async def test_the_start_asks_for_a_token_of_32_characters(monkeypatch: pytest.MonkeyPatch) -> None:
    """A9, R1, R24: without the variable, with an empty one or with 31 characters the start fails, naming the
    variable and not its value, before the store is reached; 32 characters pass."""
    from shibui_runtime.factory.api import main as api_main
    from shibui_runtime.factory.api.main import Config
    from shibui_runtime.factory.store.postgres import PgStore

    connected: list[str] = []

    async def connect(cls: type, url: str, **fields: Any) -> None:
        connected.append(url)
        raise AssertionError('the store is reached')

    monkeypatch.setattr(PgStore, 'connect', classmethod(connect))
    short = 'z' * 31
    without = {k: v for k, v in START_ENV.items() if k != 'FACTORY_API_TOKEN'}
    for env, message in [
        (without, 'missing configuration: FACTORY_API_TOKEN'),
        (without | {'FACTORY_API_TOKEN': ''}, 'missing configuration: FACTORY_API_TOKEN'),
        (without | {'FACTORY_API_TOKEN': short}, 'FACTORY_API_TOKEN must be at least 32 characters'),
    ]:
        with pytest.raises(SystemExit) as stopped:
            await api_main.run(env)
        assert stopped.value.code == message
        assert short not in str(stopped.value.code)
    assert connected == []
    assert Config.from_env(without | {'FACTORY_API_TOKEN': 'z' * 32}).token == 'z' * 32


async def test_no_log_line_and_no_repr_holds_the_token(api: Api, caplog: pytest.LogCaptureFixture) -> None:
    """A9, R24: neither the token nor the header is logged, refused or not; no repr of the app's middleware or of
    the start's configuration shows the token or a URL's password."""
    import logging

    from shibui_runtime.factory.api.main import Config

    caplog.set_level(logging.DEBUG)
    task_id = await api.task()
    for headers in [AUTH, *WRONG_HEADERS.values()]:
        await api.bare.get(f'/tasks/{task_id}', headers=headers)
        await api.bare.post('/tasks', json={'repo': 'elsewhere'}, headers=headers)
    async with serve(api.app) as base, httpx.AsyncClient(base_url=base, timeout=5) as client:
        for headers in [AUTH, WRONG_HEADERS['another token']]:
            await client.get(f'/tasks/{task_id}', headers=headers)
    assert caplog.records  # something was logged at DEBUG
    for value in (API_TOKEN, OTHER_TOKEN):
        assert value not in caplog.text
        assert value not in repr(api.app.user_middleware)
    config = Config.from_env(START_ENV | {'DATABASE_URL': 'postgresql://factory:secret-pw@postgres/factory'})
    assert API_TOKEN not in repr(config)
    assert 'secret-pw' not in repr(config)


# --- A12 (M9): the Kubernetes client (R32, D29) ---

K8S_ENV = {'KUBERNETES_SERVICE_HOST': '10.152.183.1', 'KUBERNETES_SERVICE_PORT': '16443'}
SA_TOKEN = 'sa-token-of-factory-api'  # noqa: S105 (the tests' own)
SERVER = 'https://10.152.183.1:16443/apis/shibui-runtime.crichter.io/v1alpha1/namespaces/factory'
REFUSAL = 'PlaybookRun.shibui-runtime.crichter.io "x" is invalid: spec.extra: Invalid value: field not declared'


def service_account(tmp_path: Path) -> Path:
    """The pod's ServiceAccount files, without the CA (a test that needs no transport of its own has none)."""
    path = tmp_path / 'serviceaccount'
    path.mkdir()
    (path / 'token').write_text(f'{SA_TOKEN}-1\n')
    (path / 'namespace').write_text('factory\n')
    return path


async def test_the_cluster_client_creates_and_gets_in_its_namespace(tmp_path: Path) -> None:
    """R32, D29, R27: a create is one `POST` to the namespace's plural with `fieldValidation=Strict`, a get one `GET`
    by name; the pod's token, read again for each call; a timeout of 30 seconds."""
    account = service_account(tmp_path)
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        if request.method == 'POST':
            return httpx.Response(201, json=json.loads(request.content))
        return httpx.Response(200, json={'kind': 'RunMessage', 'spec': {'run': 'r'}})

    client = K8sCluster(environ=K8S_ENV, service_account=account, transport=httpx.MockTransport(handler))
    task_id, message_id = uuid4(), uuid4()
    body = playbook_run(task_id, {'playbook': 'question', 'repo': 'alpha', 'prompt': 'Hi.', 'linearIssue': None})
    assert await client.create(RUNS, body) is True
    (account / 'token').write_text(f'{SA_TOKEN}-2\n')  # the kubelet rotated it
    assert await client.get(MESSAGES, str(message_id)) == {'kind': 'RunMessage', 'spec': {'run': 'r'}}
    first, second = requests
    assert (first.method, str(first.url)) == ('POST', f'{SERVER}/playbookruns?fieldValidation=Strict')
    assert json.loads(first.content) == body
    assert body['spec'] == {'playbook': 'question', 'repo': 'alpha', 'prompt': 'Hi.'}  # no field without a value
    assert (second.method, str(second.url)) == ('GET', f'{SERVER}/runmessages/{message_id}')
    assert [r.headers['authorization'] for r in requests] == [f'Bearer {SA_TOKEN}-1', f'Bearer {SA_TOKEN}-2']
    assert first.extensions['timeout'] == {'connect': 30.0, 'read': 30.0, 'write': 30.0, 'pool': 30.0}


@pytest.mark.parametrize(
    ('call', 'status', 'body', 'outcome'),
    [
        ('create', 201, {'kind': 'PlaybookRun'}, True),
        ('create', 200, {'kind': 'PlaybookRun'}, True),
        ('create', 409, {'kind': 'Status', 'reason': 'AlreadyExists'}, False),
        ('create', 400, {'kind': 'Status', 'message': REFUSAL}, ClusterRefusedError(REFUSAL)),
        ('create', 422, {'kind': 'Status', 'message': REFUSAL}, ClusterRefusedError(REFUSAL)),
        ('create', 422, 'spec.extra: Invalid', ClusterRefusedError('spec.extra: Invalid')),
        ('create', 422, '{"kind": "Status", "message": ""}', ClusterRefusedError('{"kind": "Status", "message": ""}')),
        ('create', 401, {'kind': 'Status'}, 'answered 401'),
        ('create', 403, {'kind': 'Status', 'message': 'forbidden'}, 'answered 403'),
        ('create', 404, {'kind': 'Status'}, 'answered 404'),
        ('create', 429, 'slow down', 'answered 429'),
        ('create', 500, 'internal', 'answered 500'),
        ('create', None, None, 'no answer: ReadTimeout'),
        ('get', 200, {'kind': 'PlaybookRun'}, {'kind': 'PlaybookRun'}),
        ('get', 404, {'kind': 'Status'}, None),
        ('get', 200, 'not JSON', 'answered 200'),
        ('get', 403, {'kind': 'Status'}, 'answered 403'),
        ('get', 429, 'slow down', 'answered 429'),
        ('get', 503, 'unavailable', 'answered 503'),
        ('get', None, None, 'no answer: ReadTimeout'),
    ],
)
async def test_each_answer_of_the_api_server(
    tmp_path: Path, call: str, status: int | None, body: Any, outcome: Any
) -> None:
    """R27, R29, R32 (decision 8 of the step's spec): a create's 200 or 201 is created and its 409 exists; its 400 or
    422 a refusal with the `Status` object's `message`, or the body's text without one; a get's 200 is the object and
    its 404 none; anything else fails, naming the call and the status, and never the token."""

    def handler(request: httpx.Request) -> httpx.Response:
        if status is None:
            raise httpx.ReadTimeout('no answer', request=request)
        if isinstance(body, str):
            return httpx.Response(status, text=body)
        return httpx.Response(status, json=body)

    client = K8sCluster(
        environ=K8S_ENV, service_account=service_account(tmp_path), transport=httpx.MockTransport(handler)
    )
    name = str(uuid4())

    async def made() -> Any:
        if call == 'create':
            return await client.create(RUNS, playbook_run(UUID(name), {'playbook': 'question'}))
        return await client.get(RUNS, name)

    if isinstance(outcome, str):
        with pytest.raises(ClusterError) as raised:
            await made()
        assert str(raised.value).startswith(f'the Kubernetes API: {call} playbookruns/{name}: {outcome}')
        assert SA_TOKEN not in str(raised.value)
    elif isinstance(outcome, ClusterRefusedError):
        with pytest.raises(ClusterRefusedError) as refused:
            await made()
        assert str(refused.value) == str(outcome)
    else:
        assert await made() == outcome


@pytest.mark.parametrize(
    'missing', ['token', 'namespace', 'ca.crt', 'KUBERNETES_SERVICE_HOST', 'KUBERNETES_SERVICE_PORT']
)
async def test_a_missing_file_or_variable_fails_the_call_and_calls_nothing(tmp_path: Path, missing: str) -> None:
    """R32: without its token, CA or namespace file, or the in-cluster variables, no call goes out, and the call fails
    (R27 to R29's 503), naming it and what is missing."""
    account = service_account(tmp_path)
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(200, json={})

    if missing in ('token', 'namespace'):
        (account / missing).unlink()
    environ = {k: v for k, v in K8S_ENV.items() if k != missing}
    transport = None if missing == 'ca.crt' else httpx.MockTransport(handler)  # the CA is read without a transport
    client = K8sCluster(environ=environ, service_account=account, transport=transport)
    name = str(uuid4())
    with pytest.raises(ClusterError) as raised:
        await client.get(RUNS, name)
    assert str(raised.value).startswith(f'the Kubernetes API: get playbookruns/{name}: ')
    assert missing in str(raised.value)
    assert requests == []


# --- A12 (M9): the start (R1, R2, R31, D28, D30) ---


class Start:
    """`run()` up to its server: the in-memory store, `store` when given, the fake broker (its `connect` the
    declarations) and the fake management API; `steps` records the start's order."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch, store: MemoryStore | None = None) -> None:
        from shibui_runtime.factory.api import main as api_main
        from shibui_runtime.factory.store.postgres import PgStore

        self.steps: list[str] = []
        self.management = FakeManagement(self.steps)
        steps = self.steps
        connected = MemoryStore() if store is None else store

        async def connect_store(cls: type, url: str, **fields: Any) -> MemoryStore:
            return connected

        async def connect_broker(cls: type, url: str) -> FakeApiBroker:
            steps.append('declarations')
            return FakeApiBroker(steps)

        class Server:
            def __init__(self, app: Any) -> None:
                self.app = app

            async def serve(self) -> None:
                steps.append('serve')

        monkeypatch.setattr(api_main, 's3_client', lambda region: FakeS3())
        monkeypatch.setattr(PgStore, 'connect', classmethod(connect_store))
        monkeypatch.setattr(AmqpApiBroker, 'connect', classmethod(connect_broker))
        monkeypatch.setattr(api_main, 'ManagementClient', self.management.client)
        monkeypatch.setattr(api_main, 'server', lambda app, port: Server(app))

    async def run(self, env: dict[str, str]) -> None:
        from shibui_runtime.factory.api import main as api_main

        await api_main.run(env | {'FACTORY_PLAYBOOKS_DIR': str(ROOT / 'playbooks')})


WORKER_PUTS = [
    'PUT /api/users/factory-worker',
    'PUT /api/topic-permissions/%2F/factory-worker',
    'PUT /api/permissions/%2F/factory-worker',
]


async def test_the_start_makes_the_workers_account_between_the_declarations_and_the_queue(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """R2, R31, D28: after the declarations, the three `PUT`s of the workers' account, with the user and the password
    of FACTORY_WORKER_AMQP_URL and no tags, through the management API's client; then the API's own queue; then it
    serves."""
    start = Start(monkeypatch)
    await start.run(START_ENV)
    assert start.steps == ['declarations', *WORKER_PUTS, 'listen', 'serve']
    # contracts R5a, D29: the write of `factory.events` and the topic write of the job event keys, nothing else
    assert [body for _, _, body in start.management.requests] == [
        {'password': 'worker-pw', 'tags': ''},
        {'exchange': 'factory.events', 'write': r'^task\.[0-9a-f-]+\.job\.[0-9a-f-]+\.[a-z_]+$', 'read': '^$'},
        {'configure': '^$', 'write': r'^factory\.events$', 'read': '^$'},
    ]


@pytest.mark.parametrize(
    ('change', 'message'),
    [
        ({'FACTORY_WORKER_AMQP_URL': 'amqp://x/'}, 'FACTORY_WORKER_AMQP_URL names no user and password'),
        ({'FACTORY_WORKER_AMQP_URL': 'amqp://factory-worker@x/'}, 'FACTORY_WORKER_AMQP_URL names no user and password'),
        (
            {'FACTORY_WORKER_AMQP_URL': 'amqp://factory-worker:@x/'},
            'FACTORY_WORKER_AMQP_URL names no user and password',
        ),
        (
            {'FACTORY_WORKER_AMQP_URL': 'amqp://admin:secret-pw@x/'},
            'FACTORY_WORKER_AMQP_URL names the privileged user admin',
        ),
        (
            {'AMQP_URL': 'amqp://api:amqp-pw@x/', 'FACTORY_WORKER_AMQP_URL': 'amqp://api:secret-pw@x/'},
            'FACTORY_WORKER_AMQP_URL names the privileged user api',
        ),
        (
            {
                'RABBITMQ_MANAGEMENT_URL': 'http://ops:mgmt-pw@x:15672',
                'FACTORY_WORKER_AMQP_URL': 'amqp://ops:secret-pw@x/',
            },
            'FACTORY_WORKER_AMQP_URL names the privileged user ops',
        ),
    ],
    ids=['no-login', 'no-password', 'empty-password', 'admin', 'amqp-user', 'management-user'],
)
async def test_the_start_refuses_the_workers_url(
    monkeypatch: pytest.MonkeyPatch, change: dict[str, str], message: str
) -> None:
    """R31: a URL without a user and a password, or with AMQP_URL's or the management API's user, fails the start
    after the declarations, with no `PUT` and before the API's queue; the message names no password."""
    start = Start(monkeypatch)
    with pytest.raises(SystemExit) as stopped:
        await start.run(START_ENV | change)
    assert stopped.value.code == message
    assert start.steps == ['declarations']
    for password in ('secret-pw', 'amqp-pw', 'mgmt-pw'):
        assert password not in message


async def test_a_failing_put_fails_the_start(monkeypatch: pytest.MonkeyPatch) -> None:
    """R31: a `PUT` the management API refuses, or a management API that doesn't answer, fails the start before the
    API's queue, naming no password."""
    start = Start(monkeypatch)
    start.management.status = 500
    with pytest.raises(SystemExit) as stopped:
        await start.run(START_ENV)
    assert stopped.value.code == (
        "the workers' broker account (R31) could not be made: the management API answered 500 to PUT "
        '/api/users/factory-worker'
    )
    assert 'listen' not in start.steps
    start = Start(monkeypatch)
    start.management.down = True
    with pytest.raises(SystemExit, match=r"^the workers' broker account \(R31\) could not be made") as stopped:
        await start.run(START_ENV)
    assert 'worker-pw' not in str(stopped.value.code)


def test_factory_api_runs_is_ignored() -> None:
    """R1, D30: FACTORY_API_RUNS, which an older chart set, is read no more: any value, or none, gives the same
    settings; FACTORY_WORKER_AMQP_URL is required, and out of the repr."""
    from shibui_runtime.factory.api.main import Config

    for value in ('true', 'false', '', 'yes'):
        assert Config.from_env(START_ENV | {'FACTORY_API_RUNS': value}) == Config.from_env(START_ENV)
    without = {k: v for k, v in START_ENV.items() if k != 'FACTORY_WORKER_AMQP_URL'}
    for env in (without, without | {'FACTORY_WORKER_AMQP_URL': ''}):
        with pytest.raises(SystemExit, match=r'^missing configuration: FACTORY_WORKER_AMQP_URL$'):
            Config.from_env(env)
    config = Config.from_env(START_ENV)
    assert config.worker_amqp_url == START_ENV['FACTORY_WORKER_AMQP_URL']
    for password in ('worker-pw', 'amqp-pw', 'mgmt-pw'):
        assert password not in repr(config)


# --- A12 (M9): a task not yet recorded (R29, D26) ---

FILES = [  # a run's files, as `POST /tasks` names them (R27)
    {'name': 'b.txt', 'key': 'inputs/t/t/b.txt', 'sha256': 'b' * 64, 'bytes': 2},
    {'name': 'a.png', 'key': 'inputs/t/t/a.png', 'sha256': 'a' * 64, 'bytes': 1},
]


async def test_a_task_not_yet_recorded_is_answered_from_its_run(api: Api) -> None:
    """R29: its ID, repo, ref, playbook, `linear_issue`, template and source from the spec, read as the orchestrator
    reads it (the template's fields fill in, `source` `kubectl` when none); state `running`, no phase, question or
    job, cost 0, `status_seq` 0, created at the run's `creationTimestamp`; one message, its prompt, with the spec's
    files as its inputs; R23: no decisions; R7: `GET /tasks` lists only Postgres's tasks."""
    template = {'ref': 'dev', 'result_schema': {'type': 'object'}, 'limits': {'timeout_s': 60}}
    task_id = api.run(
        playbook='job', prompt='Fix it.', template=template, linearIssue='ENG-7', files=FILES, source=None
    )
    response = await api.client.get(f'/tasks/{task_id}')
    assert response.status_code == 200, response.text
    detail = response.json()
    [prompt] = detail.pop('messages')
    assert datetime.fromisoformat(detail.pop('created_at')) == datetime.fromisoformat(CREATED_AT)
    assert datetime.fromisoformat(detail.pop('updated_at')) == datetime.fromisoformat(CREATED_AT)
    assert detail == {
        'id': str(task_id),
        'repo': 'alpha',
        'ref': 'dev',
        'playbook': 'job',
        'linear_issue': 'ENG-7',
        'state': 'running',
        'phase': None,
        'question': None,
        'cost_usd': 0.0,
        'status_seq': 0,
        'source': 'kubectl',
        'ended_at': None,
        'latest_job': None,
        'template': template,
        'spec': None,
        'jobs': [],
        'decisions': [],
    }
    prompt.pop('created_at')
    assert prompt == {
        'id': str(task_id),
        'kind': 'prompt',
        'text': 'Fix it.',
        'approved': None,
        'source': 'kubectl',
        'job_id': None,
        'refused': False,
        'taken_at': None,
        'approves_job_id': None,
        'inputs': [
            {'name': 'a.png', 'bytes': 1, 'sha256': 'a' * 64},
            {'name': 'b.txt', 'bytes': 2, 'sha256': 'b' * 64},
        ],
    }
    assert (await api.client.get(f'/tasks/{task_id}/decisions')).json() == []
    assert (await api.client.get('/tasks')).json() == []
    await api.record(task_id)  # recorded: answered from Postgres
    assert (await api.client.get(f'/tasks/{task_id}')).json()['playbook'] == 'question'


@pytest.mark.parametrize(
    ('run', 'reason'),
    [
        ({'status': 'no playbook nope'}, 'no playbook nope'),
        ({'source': 'slack'}, 'source'),
        ({'files': [{'name': 'a.txt'}]}, 'bytes'),
        ({}, None),
    ],
    ids=['refused', 'source', 'files', 'none'],
)
async def test_a_refused_or_unreadable_run_is_no_task(api: Api, run: dict[str, Any], reason: str | None) -> None:
    """R29: a `Refused` run gets 404 naming its `message`; so does a run whose spec or files the orchestrator's
    reading refuses, naming the reason; no run, 404 as before; for each route that reads the task."""
    task_id = uuid4()
    if 'status' in run:
        api.run(task_id)
        api.cluster.set_status(RUNS, task_id, phase='Refused', reason='Refused', message=run['status'])
    elif run:
        api.run(task_id, **run)
    for method, path, body in [
        ('GET', f'/tasks/{task_id}', None),
        ('GET', f'/tasks/{task_id}/decisions', None),
        ('GET', f'/tasks/{task_id}/events', None),
        ('POST', f'/tasks/{task_id}/cancel', {'reason': 'enough'}),
        ('POST', f'/tasks/{task_id}/messages', {'text': 'go on'}),
    ]:
        response = await api.client.request(method, path, json=body)
        assert response.status_code == 404, path
        detail = response.json()['detail']
        if reason is None:
            assert detail == f'no task {task_id}'
        else:
            assert detail.startswith(f'task {task_id}: its run is refused: ')
            assert reason in detail
    assert 'create runmessages' not in ' '.join(api.cluster.calls)


async def test_a_failing_get_of_a_run_gets_503_naming_the_call(api: Api) -> None:
    """R29, R32: a `get` that fails (no answer, a 403, a 429, a 5xx) is a 503 naming the call."""
    task_id = uuid4()
    api.cluster.down = True
    for method, path, body in [
        ('GET', f'/tasks/{task_id}', None),
        ('GET', f'/tasks/{task_id}/decisions', None),
        ('GET', f'/tasks/{task_id}/events', None),
        ('POST', f'/tasks/{task_id}/cancel', {'reason': 'enough'}),
    ]:
        response = await api.client.request(method, path, json=body)
        assert response.status_code == 503, path
        assert response.json()['detail'].startswith(f'the Kubernetes API: get playbookruns/{task_id}: ')


async def test_the_input_routes_check_a_task_not_yet_recorded_as_running(api: Api) -> None:
    """R12, R29: R9 to R11 check it in R29's state, `running`: a reply and an approval get their 409s; a cancel
    passes, and is a `RunMessage` of its run (R28)."""
    task_id = api.run()
    reply = await api.client.post(f'/tasks/{task_id}/messages', json={'text': 'go on'})
    assert (reply.status_code, reply.json()['detail']) == (409, f'task {task_id} is running: a reply waits for its end')
    approval = await api.client.post(f'/tasks/{task_id}/approvals', json={'approved': True})
    assert approval.status_code == 409
    cancel = await api.client.post(f'/tasks/{task_id}/cancel', json={'reason': 'enough'})
    assert cancel.status_code == 202
    message = api.cluster.objects[MESSAGES][cancel.json()['id']]
    assert (
        message['metadata']['ownerReferences'][0]['uid'] == api.cluster.objects[RUNS][str(task_id)]['metadata']['uid']
    )
    assert await written(api) == (0, 0, 0)


# --- A12 (M9): the writes to runs and messages (R25, R27, R28, D24, D25) ---


async def test_a_new_task_is_one_playbookrun_and_no_row() -> None:
    """R27, D24: `POST /tasks` creates one `PlaybookRun` named by the task's ID with the request's fields (`template`
    for a playbook with `task_template`, the default playbook without one), writes no row, and answers 201 with the
    ID."""
    api = Api()
    job = await api.client.post('/tasks', json=JOB | {'source': 'tui', 'linear_issue': 'ENG-7', 'ref': 'dev'})
    assert job.status_code == 201, job.text
    question = await api.client.post('/tasks', json={'repo': 'beta', 'prompt': 'Why?'})
    assert question.status_code == 201
    job_id, question_id = UUID(job.json()['id']), UUID(question.json()['id'])
    assert api.cluster.calls == [f'create playbookruns/{job_id}', f'create playbookruns/{question_id}']
    assert api.cluster.spec(RUNS, job_id) == {
        'playbook': 'job',
        'repo': 'alpha',
        'ref': 'dev',
        'prompt': TEMPLATE['prompt'],
        'template': JobTemplate.model_validate(TEMPLATE | {'ref': 'dev'}).model_dump(mode='json'),
        'linearIssue': 'ENG-7',
        'source': 'tui',
    }
    assert api.cluster.spec(RUNS, question_id) == {
        'playbook': 'question',
        'repo': 'beta',
        'ref': 'master',
        'prompt': 'Why?',
        'source': 'api',
    }
    assert api.cluster.objects[RUNS][str(job_id)]['metadata']['name'] == str(job_id)
    assert api.log == []  # no transaction
    assert await written(api) == (0, 0, 0)
    assert (await api.client.get(f'/tasks/{job_id}')).json()['template']['ref'] == 'dev'  # R29 reads it back


@pytest.mark.parametrize(
    'body',
    [
        JOB | {'repo': 'elsewhere'},
        JOB | {'pool': 'remote'},
        JOB | {'limits': {'timeout_s': 10_801}},
        JOB | {'playbook': 'nope'},
        {'repo': 'alpha', 'prompt': 'Hi.', 'model': 'haiku'},
        {'repo': 'alpha', 'prompt': 'a' * (64 * 1024 + 1)},
    ],
    ids=['repo', 'pool', 'timeout', 'playbook', 'template-field', 'prompt'],
)
async def test_each_r5_check_gives_422_before_any_create(body: dict[str, Any]) -> None:
    """R27, R5: each of R5's checks still gives its 422, and nothing is created."""
    api = Api()
    response = await api.client.post('/tasks', json=body)
    assert response.status_code == 422
    assert api.cluster.calls == []


async def with_runs(api: Api) -> dict[str, UUID]:
    """A task with a run in each state its input takes: `done` for a reply, `waiting` on a question that names a job
    for an approval, `running` for a cancel."""
    done = await api.task_with_run(state='done', playbook='question', template=None)
    waiting = api.run()
    await waiting_on(api, id=waiting, run_uid=api.uid(waiting))
    running = await api.task_with_run(state='running')
    return {'reply': done, 'approval': waiting, 'cancel': running}


INPUTS = {  # each route of R9 to R11, a body it takes, and the `RunMessage`'s spec beyond `run` and `type`
    'reply': ('messages', {'text': 'And then?', 'source': 'tui'}, {'text': 'And then?', 'source': 'tui'}),
    'approval': ('approvals', {'approved': False, 'text': 'Not yet'}, {'text': 'Not yet', 'approved': False}),
    'cancel': ('cancel', {'reason': 'enough'}, {'text': 'enough'}),
}


async def test_an_input_to_a_task_with_a_run_is_a_runmessage() -> None:
    """R28, D24: a reply, an approval and a cancel to a task with a run: the run's `get`, then a `RunMessage` named by
    the message's ID, with the run's label and an owner reference to it (its uid, `controller: true`, no
    `blockOwnerDeletion`), the route's fields; 202, and no row."""
    api = Api()
    tasks = await with_runs(api)
    before = await written(api)
    for kind, (route, body, spec) in INPUTS.items():
        task_id = tasks[kind]
        api.cluster.calls.clear()
        response = await api.client.post(f'/tasks/{task_id}/{route}', json=body)
        assert response.status_code == 202, response.text
        name = response.json()['id']
        assert api.cluster.calls == [f'get playbookruns/{task_id}', f'create runmessages/{name}']
        run = api.cluster.objects[RUNS][str(task_id)]
        message = api.cluster.objects[MESSAGES][name]
        assert message['metadata']['labels'] == {RUN_LABEL: str(task_id)}
        assert message['metadata']['ownerReferences'] == [
            {
                'apiVersion': API_VERSION,
                'kind': 'PlaybookRun',
                'name': str(task_id),
                'uid': run['metadata']['uid'],
                'controller': True,
            }
        ]
        assert message['spec'] == {'run': str(task_id), 'type': kind, 'source': 'api'} | spec
    assert await written(api) == before


ROUTES_M9 = ('tasks', 'reply', 'approval', 'cancel')


async def write_with_run(api: Api, route: str) -> tuple[str, dict[str, Any], int, UUID | None]:
    """A route's path, a body, its status, and the task with a run it writes to (none for a new task)."""
    if route == 'tasks':
        return '/tasks', JOB, 201, None
    tasks = await with_runs(api)
    path, body, _ = INPUTS[route]
    return f'/tasks/{tasks[route]}/{path}', body, 202, tasks[route]


@pytest.mark.parametrize('where', ['cluster', 'record', 'after-409'])
@pytest.mark.parametrize('route', ROUTES_M9)
async def test_a_repeat_gets_the_first_answer_from_the_cluster_or_the_record(route: str, where: str) -> None:
    """R25, D25: a repeat gets the first status and ID, and nothing is created again: found as a resource in the
    cluster, or in the record once the orchestrator recorded it, or by the lookup after a create the cluster
    answered 409 (a first request still under way)."""
    api = Api()
    path, body, status, task_id = await write_with_run(api, route)
    request_id = uuid4()
    plural = RUNS if route == 'tasks' else MESSAGES
    first = await api.client.post(path, json=body | {'request_id': str(request_id)})
    assert (first.status_code, first.json()) == (status, {'id': str(request_id)}), first.text
    if where == 'record':
        if task_id is None:
            await api.record(request_id)
        else:
            await api.message(task_id, id=request_id, kind=route, text='x')
        del api.cluster.objects[plural][str(request_id)]
    if where == 'after-409':
        api.cluster.hidden.add(str(request_id))
    before = await written(api)
    api.cluster.calls.clear()
    again = await api.client.post(path, json=body | {'request_id': str(request_id)})
    assert (again.status_code, again.json()) == (status, {'id': str(request_id)}), again.text
    creates = [call for call in api.cluster.calls if call.startswith('create')]
    assert creates == ([f'create {plural}/{request_id}'] if where == 'after-409' else [])
    assert await written(api) == before


async def test_a_request_id_naming_another_run_or_type_or_a_message_gets_422() -> None:
    """R25, D25: a message route's `request_id` naming a `RunMessage` of another run or type gets 422; for a task
    without a run R28's 409 comes before that lookup, a cluster call; one on `POST /tasks` that names no task and no
    run but a recorded message gets 422."""
    api = Api()
    first, other = await api.task_with_run(state='done'), await api.task_with_run(state='done')
    plain = await api.task(state='done')
    request_id = uuid4()
    reply = await api.client.post(f'/tasks/{first}/messages', json={'text': 'go on', 'request_id': str(request_id)})
    assert reply.status_code == 202
    for path, body, kind in (
        (f'/tasks/{other}/messages', {'text': 'go on'}, 'reply'),
        (f'/tasks/{first}/cancel', {'reason': 'enough'}, 'cancel'),
        (f'/tasks/{first}/approvals', {'approved': True}, 'approval'),
    ):
        response = await api.client.post(path, json=body | {'request_id': str(request_id)})
        assert response.status_code == 422, path
        assert response.json()['detail'] == f'request_id {request_id} names a reply of task {first}, not a {kind}'
    response = await api.client.post(f'/tasks/{plain}/messages', json={'text': 'go on', 'request_id': str(request_id)})
    assert response.status_code == 409
    message_id = await api.message(plain, kind='reply', text='x')
    task = await api.client.post('/tasks', json=JOB | {'request_id': str(message_id)})
    assert (task.status_code, task.json()['detail']) == (
        422,
        f'request_id {message_id} names a message, not a task',
    )


async def test_a_repeat_of_a_refused_runs_post_gets_422_with_its_message() -> None:
    """R25, D26: once the run is `Refused`, a repeat of its `POST /tasks` gets 422 with the run's `message`, and its
    `GET` R29's 404."""
    api = Api()
    request_id = uuid4()
    first = await api.client.post('/tasks', json=JOB | {'request_id': str(request_id)})
    assert first.status_code == 201
    api.cluster.set_status(RUNS, request_id, phase='Refused', reason='Refused', message="no playbook 'job'")
    again = await api.client.post('/tasks', json=JOB | {'request_id': str(request_id)})
    detail = f"task {request_id}: its run is refused: no playbook 'job'"
    assert (again.status_code, again.json()['detail']) == (422, detail)
    read = await api.client.get(f'/tasks/{request_id}')
    assert (read.status_code, read.json()['detail']) == (404, detail)


async def test_a_refused_create_a_failing_call_and_a_gone_run() -> None:
    """R27, R28: a create the cluster refuses gets 422 with the API server's message, a call that fails 503 naming
    it; for a task Postgres holds, a run deleted, or applied again under its name with another uid, 409; nothing is
    written."""
    api = Api()
    task_id = await api.task_with_run(state='running')
    before = await written(api)
    api.cluster.refusal = REFUSAL
    created = await api.client.post('/tasks', json=JOB)
    assert (created.status_code, created.json()['detail']) == (422, f'the cluster refused the PlaybookRun: {REFUSAL}')
    cancel = await api.client.post(f'/tasks/{task_id}/cancel', json={'reason': 'enough'})
    assert (cancel.status_code, cancel.json()['detail']) == (422, f'the cluster refused the RunMessage: {REFUSAL}')
    api.cluster.refusal = None
    api.cluster.down = True
    created = await api.client.post('/tasks', json=JOB)
    assert created.status_code == 503
    assert created.json()['detail'].startswith('the Kubernetes API: create playbookruns/')
    cancel = await api.client.post(f'/tasks/{task_id}/cancel', json={'reason': 'enough'})
    assert (cancel.status_code, cancel.json()['detail']) == (
        503,
        f'the Kubernetes API: get playbookruns/{task_id}: no answer: ReadTimeout',
    )
    api.cluster.down = False
    spec = api.cluster.spec(RUNS, task_id)
    del api.cluster.objects[RUNS][str(task_id)]  # deleted by hand (operator D31)
    gone = await api.client.post(f'/tasks/{task_id}/cancel', json={'reason': 'enough'})
    assert (gone.status_code, gone.json()['detail']) == (409, f'the run of task {task_id} is gone')
    api.cluster.put(RUNS, playbook_run(task_id, spec))  # applied again: another uid (orchestrator R49)
    again = await api.client.post(f'/tasks/{task_id}/cancel', json={'reason': 'enough'})
    assert (again.status_code, again.json()['detail']) == (409, f'the run of task {task_id} is gone')
    assert await written(api) == before


async def test_the_status_rows_on_postgres(monkeypatch: pytest.MonkeyPatch) -> None:
    """A12, R30 on a `PgStore` (store I2): the rows from the state's `status_seq` on, in `seq` order. The rows are
    written before the stream opens, and a read every 30 seconds keeps the stream from reading again before the test
    ends: the suites' one connection takes one query at a time."""
    monkeypatch.setattr(events_module, 'STATUS_POLL_S', 30.0)
    async with postgres_store() as pg:
        api = Api(store=pg)
        task_id = await api.task()
        for state in ('running', 'waiting', 'done'):
            await api.status(task_id, state)  # 0 to 2
        async with api.store.transaction() as tx:
            await tx.update_task(task_id, status_seq=1)  # the state holds 0 only
        async with serve(api.app) as base, httpx.AsyncClient(base_url=base, timeout=5, headers=AUTH) as client:
            async with client.stream('GET', f'/tasks/{task_id}/events') as response:
                events = Events(response.aiter_lines())
                event, data = await events.next()
                assert (event, json.loads(data)['status_seq']) == ('state', 1)
                assert await seqs(events, 2) == [('task_status', 1), ('task_status', 2)]


# --- A13 (M10): a workspace's playbooks from the record (R2, R5, R33, D31, D32) ---

SAMPLE_FILES = folder_files(WORKSPACE_PLAYBOOKS_DIR / 'sample')  # the fixture workspace's, as a `Playbook` holds them
CHANGED_FILES = SAMPLE_FILES | {'playbook.md': SAMPLE_FILES['playbook.md'] + '\nA second version.\n'}
BROKEN_FILES = SAMPLE_FILES | {'playbook.md': 'no front matter\n'}
BROKEN_VERSION = 'f' * 64  # one the orchestrator took under an earlier image (R33)
BROKEN_TEXT = 'playbook.md: no front matter: the file must start with a line `---`'
JOB_FILES = folder_files(ROOT / 'playbooks' / 'job')  # a `task_template` playbook's files
BUILT_IN = ', '.join(sorted(BOOKS))
NOTE = {'repo': 'alpha', 'prompt': 'Note it.'}
Loads = list[tuple[str, Playbook | str]]


def unknown(name: str, recorded: str = 'none') -> str:
    """R5's reason for a name the API doesn't have (R33), with `Api`'s built-ins and mounted folder."""
    return f'no playbook {name!r}: built-in: {BUILT_IN}; mounted folders: sample; recorded: {recorded}'


def version_of_files(files: dict[str, str], name: str = 'recorded') -> str:
    """The version orchestrator R58's check gives the files."""
    loaded = check_playbook_files(name, files, ())
    assert isinstance(loaded, Playbook), loaded
    return loaded.version


async def record_playbook(store: Store, name: str, files: dict[str, str], version: str | None = None) -> str:
    """A `Playbook`'s files recorded and made current, as orchestrator R59 records them (store R37, R38); `version`,
    by default the one orchestrator R58's check gives the files, for files that fail it. Returns the version."""
    version = version_of_files(files, name) if version is None else version
    async with store.transaction() as tx:
        await tx.insert_playbook_version(PlaybookVersionRow(name=name, version=version, files=files, recorded_at=T0))
        await tx.set_playbook(PlaybookRow(name=name, version=version, changed_at=T0))
    return version


async def delete_playbook(store: Store, name: str) -> None:
    """orchestrator R61: the name's current version cleared, its row and its versions staying."""
    async with store.transaction() as tx:
        await tx.set_playbook(PlaybookRow(name=name, version=None, changed_at=T0))


@pytest.fixture
def loads(monkeypatch: pytest.MonkeyPatch) -> Loads:
    """Each load of a recorded version's files by the API (R33): the name and what the check gave."""
    from shibui_runtime.factory.api import app as app_module

    real = app_module.check_playbook_files
    found: Loads = []

    def recording(name: str, files: Any, builtins: Any) -> Playbook | str:
        loaded = real(name, files, builtins)
        found.append((name, loaded))
        return loaded

    monkeypatch.setattr(app_module, 'check_playbook_files', recording)
    return found


def versions(loads: Loads) -> list[tuple[str, str]]:
    """Each load's name and version, or its failure's text."""
    return [(name, loaded.version if isinstance(loaded, Playbook) else loaded) for name, loaded in loads]


async def test_a_recorded_playbook_is_accepted_and_loaded_once_per_version(api: Api, loads: Loads) -> None:
    """A13: R33, D31: a recorded current version is accepted, its run naming it, and loaded once; a new current
    version is loaded at the next task that names it. Each load gives the version recorded (orchestrator R58), the
    folder's (playbooks R6)."""
    v1 = await record_playbook(api.store, 'recorded', SAMPLE_FILES)
    assert v1 == MOUNTED['sample'].version
    for _ in range(2):
        response = await api.client.post('/tasks', json=NOTE | {'playbook': 'recorded'})
        assert response.status_code == 201
        assert api.cluster.spec(RUNS, UUID(response.json()['id']))['playbook'] == 'recorded'
    assert versions(loads) == [('recorded', v1)]
    v2 = await record_playbook(api.store, 'recorded', CHANGED_FILES)
    assert v2 != v1
    for _ in range(2):
        assert (await api.client.post('/tasks', json=NOTE | {'playbook': 'recorded'})).status_code == 201
    assert versions(loads) == [('recorded', v1), ('recorded', v2)]


@pytest.mark.parametrize('case', ['deleted', 'never recorded'])
async def test_a_name_without_a_current_version_gets_r5s_422(api: Api, loads: Loads, case: str) -> None:
    """A13: R33, R5: a deleted playbook (its row without a current version, orchestrator R61) and a name never
    recorded; the reason names the built-ins, the mounted folders and the names with a current version."""
    await record_playbook(api.store, 'other', SAMPLE_FILES)
    if case == 'deleted':
        await record_playbook(api.store, 'gone', SAMPLE_FILES)
        await delete_playbook(api.store, 'gone')
    response = await api.client.post('/tasks', json=NOTE | {'playbook': 'gone'})
    assert (response.status_code, response.json()['detail']) == (422, unknown('gone', 'other'))
    assert loads == []
    assert api.cluster.calls == []


@pytest.mark.parametrize('name', ['a\x00b', 'Deploy'], ids=['a NUL', 'upper case'])
async def test_a_name_outside_r1s_pattern_reads_no_row(api: Api, monkeypatch: pytest.MonkeyPatch, name: str) -> None:
    """A13: R33 (a name that isn't playbooks R1's pattern has no row): R5's 422 with the usual list, no 500, and the
    name's row not read; a name of the pattern is read."""
    from shibui_runtime.factory.store.memory import MemoryTx

    read: list[str] = []
    real = MemoryTx.get_playbook

    async def get_playbook(self: MemoryTx, playbook: str) -> PlaybookRow | None:
        read.append(playbook)
        return await real(self, playbook)

    monkeypatch.setattr(MemoryTx, 'get_playbook', get_playbook)
    await record_playbook(api.store, 'other', SAMPLE_FILES)
    response = await api.client.post('/tasks', json=NOTE | {'playbook': name})
    assert (response.status_code, response.json()['detail']) == (422, unknown(name, 'other'))
    assert read == []
    assert (await api.client.post('/tasks', json=NOTE | {'playbook': 'other'})).status_code == 201
    assert read == ['other']


async def test_the_recorded_names_are_read_only_for_a_refused_name(api: Api, monkeypatch: pytest.MonkeyPatch) -> None:
    """A13: R33, R5: the names with a current version are read (`current_playbooks`) only for R5's 422 that names
    them; not for a mounted folder without a row, nor once its row has no current version, nor for a recorded
    version, nor for a failing one that gives a mounted folder its place."""
    from shibui_runtime.factory.store.memory import MemoryTx

    reads: list[str] = []
    real = MemoryTx.current_playbooks

    async def current_playbooks(self: MemoryTx) -> list[PlaybookRow]:
        reads.append('current_playbooks')
        return await real(self)

    monkeypatch.setattr(MemoryTx, 'current_playbooks', current_playbooks)

    async def accepted(name: str) -> None:
        assert (await api.client.post('/tasks', json=NOTE | {'playbook': name})).status_code == 201, name

    await accepted('sample')  # the mounted folder, no row
    await record_playbook(api.store, 'other', SAMPLE_FILES)
    await accepted('other')  # a recorded current version, loaded
    await accepted('other')  # and kept
    await record_playbook(api.store, 'sample', SAMPLE_FILES)
    await delete_playbook(api.store, 'sample')
    await accepted('sample')  # the mounted folder, its row without a current version
    await record_playbook(api.store, 'sample', BROKEN_FILES, BROKEN_VERSION)
    await accepted('sample')  # the mounted folder, in a failing version's place
    assert reads == []
    refused = await api.client.post('/tasks', json=NOTE | {'playbook': 'gone'})
    assert (refused.status_code, refused.json()['detail']) == (422, unknown('gone', 'other, sample'))
    assert reads == ['current_playbooks']


async def test_a_recorded_version_that_fails_is_refused_and_loaded_again(api: Api, loads: Loads) -> None:
    """A13: R33: a recorded version that fails the playbook checks gets 422 saying so, with the loader's first failure;
    it isn't kept, so the next task naming it loads it again."""
    await record_playbook(api.store, 'broken', BROKEN_FILES, BROKEN_VERSION)
    detail = f"playbook 'broken': its recorded version {BROKEN_VERSION} fails its checks: {BROKEN_TEXT}"
    for _ in range(2):
        response = await api.client.post('/tasks', json=NOTE | {'playbook': 'broken'})
        assert (response.status_code, response.json()['detail']) == (422, detail)
    assert versions(loads) == [('broken', BROKEN_TEXT), ('broken', BROKEN_TEXT)]
    assert api.cluster.calls == []


async def test_a_recorded_version_takes_a_mounted_folders_place_until_the_cleanup(api: Api, loads: Loads) -> None:
    """A13: R33, D31: `sample` recorded with the `job` playbook's files (a task's template, playbooks R4) takes the
    mounted folder's place; deleted, it gives the folder its place back, and so does a recorded version that fails."""

    async def answers() -> tuple[int, str, int, str]:
        """The answers to a task with a template and to one without, each its status and its detail."""
        found: list[Any] = []
        for body in (JOB | {'playbook': 'sample'}, NOTE | {'playbook': 'sample'}):
            response = await api.client.post('/tasks', json=body)
            found += [response.status_code, response.json().get('detail', '')]
        return found[0], found[1], found[2], found[3]

    await record_playbook(api.store, 'sample', JOB_FILES)
    template, _, note, detail = await answers()
    assert (template, note) == (201, 422)
    assert detail.startswith('the job template does not validate')
    for change in ('deleted', 'a version that fails'):
        if change == 'deleted':
            await delete_playbook(api.store, 'sample')
        else:
            await record_playbook(api.store, 'sample', BROKEN_FILES, BROKEN_VERSION)
        template, detail, note, _ = await answers()  # the folder's: it declares its templates
        assert (template, note) == (422, 201), change
        assert detail.startswith('playbook sample declares its templates: '), change
    # the job playbook's files once; the broken ones at each task that named them
    assert versions(loads) == [
        ('sample', version_of_files(JOB_FILES)),
        ('sample', BROKEN_TEXT),
        ('sample', BROKEN_TEXT),
    ]


async def test_a_builtin_playbook_reads_nothing_of_the_record(api: Api, loads: Loads) -> None:
    """A13: R33, D31: a built-in's name, named or the default, reads no transaction, even with rows of its name in the
    record (which orchestrator R58 never writes)."""
    for name in ('question', 'job'):
        await record_playbook(api.store, name, SAMPLE_FILES)
    api.log.clear()
    for body in (NOTE, NOTE | {'playbook': 'question'}, JOB):
        assert (await api.client.post('/tasks', json=body)).status_code == 201
    assert api.log == []
    assert loads == []


async def test_the_start_reads_no_playbook_of_the_record(monkeypatch: pytest.MonkeyPatch, loads: Loads) -> None:
    """A13: R2, D31: a recorded version that fails its checks, and one under a built-in's name, don't stop the start,
    which opens no transaction and loads none of them."""
    store = MemoryStore()
    await record_playbook(store, 'broken', BROKEN_FILES, BROKEN_VERSION)
    await record_playbook(store, 'question', SAMPLE_FILES)
    store.log = []
    start = Start(monkeypatch, store)
    await start.run(START_ENV)
    assert start.steps == ['declarations', *WORKER_PUTS, 'listen', 'serve']
    assert store.log == []
    assert loads == []


async def test_a_default_only_the_record_holds_stops_the_start(monkeypatch: pytest.MonkeyPatch) -> None:
    """A13: R2, D32: FACTORY_DEFAULT_PLAYBOOK naming a playbook only the record holds stops the start, before the
    broker."""
    store = MemoryStore()
    await record_playbook(store, 'recorded', SAMPLE_FILES)
    start = Start(monkeypatch, store)
    with pytest.raises(SystemExit, match="FACTORY_DEFAULT_PLAYBOOK names 'recorded'"):
        await start.run(START_ENV | {'FACTORY_DEFAULT_PLAYBOOK': 'recorded'})
    assert start.steps == []


@pytest.mark.parametrize('failure', ['database', 'file system'])
async def test_a_failure_of_r33s_read_or_load_answers_500(
    api: Api, monkeypatch: pytest.MonkeyPatch, failure: str
) -> None:
    """A13: R33 (decision 10: a database failure is answered as R25's read, unhandled; decision 6: so is the loader's
    `RuntimeError`, orchestrator R58): 500, and nothing created."""
    from shibui_runtime.factory.api import app as app_module

    await record_playbook(api.store, 'recorded', SAMPLE_FILES)
    if failure == 'database':
        api.store.unavailable = StoreUnavailableError('down')
    else:

        def failing(name: str, files: Any, builtins: Any) -> Playbook | str:
            raise RuntimeError(f'the files of the playbook {name} could not be written and read: No space left')

        monkeypatch.setattr(app_module, 'check_playbook_files', failing)
    transport = httpx.ASGITransport(app=api.app, raise_app_exceptions=False)
    async with httpx.AsyncClient(transport=transport, base_url='http://api', headers=AUTH) as client:
        response = await client.post('/tasks', json=NOTE | {'playbook': 'recorded'})
    assert response.status_code == 500
    assert api.cluster.calls == []


async def test_r33s_reads_on_postgres() -> None:
    """A13: R33's reads of `playbooks` and `playbook_versions` over a `PgStore` (store I2): a recorded current version
    accepted, a deleted one refused with R5's 422, and a name holding a NUL refused with it too, not a 500."""
    async with postgres_store() as pg:
        api = Api(store=pg)
        await record_playbook(pg, 'recorded', SAMPLE_FILES)
        await record_playbook(pg, 'gone', SAMPLE_FILES)
        await delete_playbook(pg, 'gone')
        accepted = await api.client.post('/tasks', json=NOTE | {'playbook': 'recorded'})
        assert accepted.status_code == 201
        assert api.cluster.spec(RUNS, UUID(accepted.json()['id']))['playbook'] == 'recorded'
        for name in ('gone', 'a\x00b'):
            refused = await api.client.post('/tasks', json=NOTE | {'playbook': name})
            assert (refused.status_code, refused.json()['detail']) == (422, unknown(name, 'recorded'))
