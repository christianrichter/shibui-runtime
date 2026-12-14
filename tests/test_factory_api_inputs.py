"""The API's part of the inputs (docs/specs/inputs.md A1: R1 to R7), with the API's harness (`tests/test_factory_api.py`):
the in-memory store, a fake broker and a stubbed S3 client (`FakeS3`)."""

from __future__ import annotations

import asyncio
import base64
import hashlib
import threading
from collections.abc import AsyncIterator
from typing import Any
from uuid import UUID
from uuid import uuid4

import httpx
import pytest

from shibui_runtime.factory import contracts as c
from shibui_runtime.factory.api.limits import MAX_BODY_BYTES
from shibui_runtime.factory.api.limits import BodyLimitMiddleware
from shibui_runtime.factory.store import InputNameTakenError
from shibui_runtime.factory.store import InputRow
from shibui_runtime.factory.store.memory import MemoryTx
from shibui_runtime.factory.testing import TEMPLATE
from tests.test_factory_api import ROOT
from tests.test_factory_api import START_ENV
from tests.test_factory_api import Api
from tests.test_factory_api import FakeApiBroker

MiB = 1024 * 1024
QUESTION = {'playbook': 'question', 'repo': 'alpha', 'prompt': 'What does the PNG show?'}


@pytest.fixture
async def api() -> Api:
    return Api()


def attached(name: str, data: bytes = b'abc') -> dict[str, str]:
    """A request's file (inputs R1): its name and its bytes in base64."""
    return {'name': name, 'content': base64.b64encode(data).decode()}


async def inputs(api: Api, task_id: UUID) -> list[InputRow]:
    async with api.store.transaction() as tx:
        return await tx.inputs_of_task(task_id)


async def written(api: Api, task_id: UUID) -> tuple[int, int, int]:
    """The task's messages, inputs and commands."""
    async with api.store.transaction() as tx:
        messages = await tx.messages_of_task(task_id)
        held = await tx.inputs_of_task(task_id)
    return len(messages), len(held), len(await api.outbox_rows())


async def holding(api: Api, task_id: UUID, sizes: list[int], names: list[str] | None = None, **message: Any) -> UUID:
    """A message of the task with inputs of these sizes (rows alone: the objects aren't needed for R5)."""
    message_id = await api.message(task_id, kind='reply', **message)
    names = names or [f'held-{i}.bin' for i in range(len(sizes))]
    async with api.store.transaction() as tx:
        for name, size in zip(names, sizes, strict=True):
            await tx.insert_input(
                InputRow(
                    task_id=task_id, message_id=message_id, name=name, key=c.input_key(task_id, message_id, name),
                    sha256='a' * 64, bytes=size, created_at=api.clock(),
                )
            )  # fmt: skip
    return message_id


# --- R1, R6, R8: the uploads and the rows ---


async def test_a_task_and_a_reply_with_two_files(api: Api) -> None:
    """inputs A1, R1, R6, R8."""
    png, text = b'\x89PNG\r\n', b'the code word is gannet\n'
    response = await api.client.post(
        '/tasks', json=QUESTION | {'files': [attached('b.png', png), attached('a.txt', text)]}
    )
    assert response.status_code == 201, response.text
    task_id = UUID(response.json()['id'])
    assert api.log == ['commit']  # the task, its message, its inputs and its command together (store R13)
    async with api.store.transaction() as tx:
        [prompt] = await tx.messages_of_task(task_id)
    rows = await inputs(api, task_id)
    assert [(r.name, r.message_id, r.bytes, r.sha256) for r in sorted(rows, key=lambda r: r.name)] == [
        ('a.txt', prompt.id, len(text), hashlib.sha256(text).hexdigest()),
        ('b.png', prompt.id, len(png), hashlib.sha256(png).hexdigest()),
    ]
    for row, data in ((r, png if r.name == 'b.png' else text) for r in rows):
        assert row.key == c.input_key(task_id, prompt.id, row.name)
        assert api.s3.objects[row.key] == data
    assert [call[1] for call in api.s3.calls] == [c.input_key(task_id, prompt.id, n) for n in ('b.png', 'a.txt')]

    async with api.store.transaction() as tx:
        await tx.update_task(task_id, state='waiting')
    api.log.clear()
    reply = await api.client.post(
        f'/tasks/{task_id}/messages', json={'text': 'And this one?', 'files': [attached('c.log'), attached('d.pdf')]}
    )
    assert reply.status_code == 202, reply.text
    message_id = UUID(reply.json()['id'])
    assert api.log == ['commit', 'commit']  # the checks, then (after the uploads) the message, its inputs, its command
    assert sorted((r.name, r.message_id) for r in await inputs(api, task_id) if r.message_id == message_id) == [
        ('c.log', message_id),
        ('d.pdf', message_id),
    ]
    assert c.input_key(task_id, message_id, 'd.pdf') in api.s3.objects
    assert threading.get_ident() not in api.s3.put_threads
    assert len(api.s3.put_threads) == 4


async def test_files_are_no_field_of_a_job_template(api: Api) -> None:
    """inputs R1 (api R4)."""
    response = await api.client.post('/tasks', json=TEMPLATE | {'playbook': 'job', 'files': [attached('a.txt')]})
    assert response.status_code == 201, response.text
    task_id = UUID(response.json()['id'])
    async with api.store.transaction() as tx:
        task = await tx.get_task(task_id)
    assert task is not None
    assert task.template is not None
    assert 'files' not in task.template
    assert [r.name for r in await inputs(api, task_id)] == ['a.txt']


async def test_requests_without_files_or_with_none_as_before(api: Api) -> None:
    """inputs R1."""
    for body in (QUESTION, QUESTION | {'files': []}):
        api.log.clear()
        response = await api.client.post('/tasks', json=body)
        assert response.status_code == 201
        assert api.log == ['commit']
        assert await inputs(api, UUID(response.json()['id'])) == []
    assert api.s3.calls == []


async def test_approvals_and_cancels_take_no_files(api: Api) -> None:
    """inputs R1."""
    task_id = await api.task(state='waiting')
    files = [attached('a.txt')]
    assert (
        await api.client.post(f'/tasks/{task_id}/approvals', json={'approved': True, 'files': files})
    ).status_code == 422
    assert (await api.client.post(f'/tasks/{task_id}/cancel', json={'files': files})).status_code == 422


# --- R4: the request's model, before the 404 ---


R4_REFUSED: list[tuple[str, list[dict[str, str]]]] = [
    ('not base64', [{'name': 'a.txt', 'content': 'a b'}]),
    ('unpadded', [{'name': 'a.txt', 'content': 'YQ'}]),
    ('another alphabet', [{'name': 'a.txt', 'content': '-_-_'}]),
    ('a line break', [{'name': 'a.txt', 'content': 'YWJj\nYWJj'}]),
    ('CLAUDE.md', [attached('CLAUDE.md')]),
    ('claude.local.md', [attached('claude.local.md')]),
    ('agents.md', [attached('agents.md')]),
    ('.claude', [attached('.claude')]),
    ('-x', [attached('-x')]),
    ('101 characters', [attached('a' * 101)]),
    ('20 MiB and 1 byte', [attached('big.bin', bytes(20 * MiB + 1))]),
    ('21 files', [attached(f'f{i}.txt') for i in range(21)]),
    ('20 MiB and 1 byte in sum', [attached('a.bin', bytes(10 * MiB)), attached('b.bin', bytes(10 * MiB + 1))]),
    ('a name twice', [attached('a.txt'), attached('a.txt', b'other')]),
]


@pytest.mark.parametrize(('case', 'files'), R4_REFUSED, ids=[case for case, _ in R4_REFUSED])
async def test_r4s_refusals_come_before_the_404(api: Api, case: str, files: list[dict[str, str]]) -> None:
    """inputs A1, R4 (api R25's order): A1's cases and three more of R1's base64, each sent as a reply to an unknown
    task and as a new task."""
    response = await api.client.post(f'/tasks/{uuid4()}/messages', json={'text': 'see the file', 'files': files})
    assert response.status_code == 422, case
    assert (await api.client.post('/tasks', json=QUESTION | {'files': files})).status_code == 422, case
    assert api.s3.calls == []
    assert api.log == []


async def test_r4s_limits_are_inclusive(api: Api) -> None:
    """inputs R4, at its limits."""
    files = [attached('a' * 100, bytes(20 * MiB))] + [attached(f'f{i}.txt', b'') for i in range(19)]
    response = await api.client.post('/tasks', json=QUESTION | {'files': files})
    assert response.status_code == 201, response.text
    assert len(await inputs(api, UUID(response.json()['id']))) == 20


# --- R5: the task's names and limits, after the 409 ---


async def test_r5s_refusals_come_after_the_409(api: Api) -> None:
    """inputs A1, R5 (api R9)."""
    task_id = await api.task(state='waiting')
    await holding(api, task_id, [3], ['refused.txt'], refused=True)
    await holding(api, task_id, [3] * 47 + [100 * MiB - 146])  # 49 files in all, 2 bytes short of 100 MiB
    before = await written(api, task_id)

    async def reply(*files: dict[str, str]) -> httpx.Response:
        return await api.client.post(f'/tasks/{task_id}/messages', json={'text': 'more', 'files': list(files)})

    for files, detail in [
        ([attached('refused.txt')], 'file refused.txt: the task holds a file of that name already'),
        ([attached('x.txt', b''), attached('y.txt', b'')], 'file y.txt: a task holds at most 50 files'),
        ([attached('x.txt', b'abc')], 'file x.txt: a task holds at most 100 MiB of files'),
    ]:
        response = await reply(*files)
        assert (response.status_code, response.json()['detail']) == (422, detail)
    taken = await reply(attached('x.txt', b'a'))  # the 50th file, 100 MiB less a byte
    assert taken.status_code == 202
    await api.job(task_id, state='running')
    assert (await reply(attached('refused.txt'))).status_code == 409
    assert await written(api, task_id) == (before[0] + 1, before[1] + 1, before[2] + 1)
    assert [call[1] for call in api.s3.calls] == [c.input_key(task_id, UUID(taken.json()['id']), 'x.txt')]


@pytest.mark.parametrize(
    ('held', 'files', 'detail'),
    [
        # a reply whose second and third names the task holds names the second
        ([3, 3], [('new.txt', 1), ('held-0.bin', 1), ('held-1.bin', 1)], 'file held-0.bin: the task holds a file'),
        # a task of 49 files and a reply of three names the second and the 50 files
        ([1] * 49, [('a', 1), ('b', 1), ('c', 1)], 'file b: a task holds at most 50 files'),
        # a task of 50 files and 99.5 MiB and a reply of one 1 MiB file names the 50 files
        ([1] * 49 + [int(99.5 * MiB) - 49], [('a', MiB)], 'file a: a task holds at most 50 files'),
        # a task of 49 files and 99.9 MiB and a reply of two 0.5 MiB files names the first and the 100 MiB
        ([1] * 48 + [int(99.9 * MiB) - 48], [('a', MiB // 2), ('b', MiB // 2)], 'file a: a task holds at most 100 MiB'),
        # a task of 99.9 MiB and a reply whose first file is 0.5 MiB and whose second has a name the task holds
        ([int(99.9 * MiB)], [('a', MiB // 2), ('held-0.bin', 1)], 'file held-0.bin: the task holds a file'),
    ],
)
async def test_r5s_details_name_the_file_and_the_limit(
    api: Api, held: list[int], files: list[tuple[str, int]], detail: str
) -> None:
    """inputs A1, R5: A1's five cases."""
    task_id = await api.task(state='done')
    await holding(api, task_id, held)
    body = {'text': 'more', 'files': [attached(name, bytes(size)) for name, size in files]}
    response = await api.client.post(f'/tasks/{task_id}/messages', json=body)
    assert response.status_code == 422
    assert response.json()['detail'].startswith(detail)
    assert api.s3.calls == []


# --- R3: the body's limit ---


async def test_a_body_above_28_mib_gets_413(api: Api) -> None:
    """inputs A1, R3 (api R24)."""
    task_id = await api.task(state='done')
    big = b'x' * (MAX_BODY_BYTES + 1)
    headers = {'content-type': 'application/json'}
    by_length = await api.client.post(f'/tasks/{task_id}/messages', content=big, headers=headers)
    assert (by_length.status_code, by_length.json()['detail']) == (413, 'the request body is above 28 MiB (inputs R3)')

    async def chunks() -> AsyncIterator[bytes]:
        for _ in range(29):
            yield b'x' * MiB

    chunked = await api.client.post(f'/tasks/{task_id}/messages', content=chunks(), headers=headers)
    assert chunked.status_code == 413
    said = headers | {'content-length': '2'}  # longer than it said
    longer = await api.client.post(f'/tasks/{task_id}/messages', content=big, headers=said)
    assert (longer.request.headers['content-length'], longer.status_code) == ('2', 413)
    assert (await api.bare.post(f'/tasks/{task_id}/messages', content=big, headers=headers)).status_code == 401
    assert await written(api, task_id) == (0, 0, 0)


async def through_the_limit(scope: dict[str, Any], *body: bytes) -> tuple[list[str], list[bytes], list[dict[str, Any]]]:
    """One call of `BodyLimitMiddleware`, with a limit of 10 bytes, around an app that answers 200, then reads its whole
    body: the scope types the app got, the bodies `receive` gave, and the messages sent."""
    reached: list[str] = []
    received: list[bytes] = []
    sent: list[dict[str, Any]] = []
    chunks = list(body)

    async def app(scope: Any, receive: Any, send: Any) -> None:
        reached.append(scope['type'])
        if scope['type'] == 'http':
            await send({'type': 'http.response.start', 'status': 200, 'headers': []})
            while (await receive())['more_body']:
                pass
            await send({'type': 'http.response.body', 'body': b''})

    async def receive() -> dict[str, Any]:
        received.append(chunks.pop(0))
        return {'type': 'http.request', 'body': received[-1], 'more_body': bool(chunks)}

    async def send(message: dict[str, Any]) -> None:
        sent.append(message)

    await BodyLimitMiddleware(app, limit=10)(scope, receive, send)
    return reached, received, sent


def http(length: int | None = None) -> dict[str, Any]:
    headers = [] if length is None else [(b'content-length', str(length).encode())]
    return {'type': 'http', 'method': 'POST', 'path': '/tasks', 'headers': headers}


async def test_the_body_limit_by_content_length_reads_no_body() -> None:
    """inputs R3."""
    reached, received, sent = await through_the_limit(http(11), b'x' * 11)
    assert (reached, received, sent[0]['status']) == ([], [], 413)


async def test_the_body_limit_passes_the_lifespan() -> None:
    """inputs R3 (api R13)."""
    assert await through_the_limit({'type': 'lifespan'}) == (['lifespan'], [], [])


async def test_the_body_limit_passes_a_body_within_it() -> None:
    """inputs R3."""
    reached, received, sent = await through_the_limit(http(2), b'{}')
    assert (reached, received, sent[0]['status']) == (['http'], [b'{}'], 200)


async def test_the_body_limit_after_the_response_started() -> None:
    """inputs R3, a body without `Content-Length` once the response has started (`api/limits.py`'s docstring)."""
    _, received, sent = await through_the_limit(http(), b'x' * 6, b'x' * 6, b'')
    assert (received, [m['type'] for m in sent]) == (
        [b'x' * 6, b'x' * 6, b''],
        ['http.response.start', 'http.response.body'],
    )


# --- R6: the upload's failures, a repeat, a race ---


async def test_a_put_failing_three_times_gives_503_and_writes_nothing(api: Api) -> None:
    """inputs A1, R6 (worker R20)."""
    task_id, request_id = await api.task(state='done'), uuid4()
    failing = c.input_key(task_id, request_id, 'b.txt')
    api.s3.failing_uploads.add(failing)
    body = {'text': 'two files', 'request_id': str(request_id), 'files': [attached('a.txt'), attached('b.txt')]}
    response = await api.client.post(f'/tasks/{task_id}/messages', json=body)
    assert response.status_code == 503
    assert 'b.txt' in response.json()['detail']
    assert [call[1] for call in api.s3.calls].count(failing) == 3
    assert c.input_key(task_id, request_id, 'a.txt') in api.s3.objects
    assert await written(api, task_id) == (0, 0, 0)


async def test_a_unique_violation_gives_422(api: Api, monkeypatch: pytest.MonkeyPatch) -> None:
    """inputs A1, R6."""

    async def taken(self: MemoryTx, row: InputRow) -> None:
        raise InputNameTakenError(f'task {row.task_id} holds an input {row.name!r} already')

    monkeypatch.setattr(MemoryTx, 'insert_input', taken)
    task_id = await api.task(state='done')
    response = await api.client.post(f'/tasks/{task_id}/messages', json={'text': 'x', 'files': [attached('a.txt')]})
    assert response.status_code == 422
    assert "'a.txt'" in response.json()['detail']
    assert await written(api, task_id) == (0, 0, 0)


async def test_a_repeat_with_files_gets_the_first_answer(api: Api) -> None:
    """inputs R6 (api R25): the first request's message committed during the uploads."""
    task_id, request_id = await api.task(state='done'), uuid4()
    loop = asyncio.get_running_loop()
    put = api.s3.put_object

    def first_commits(**kwargs: Any) -> dict:
        asyncio.run_coroutine_threadsafe(api.message(task_id, id=request_id, kind='reply'), loop).result(5)
        return put(**kwargs)

    api.s3.put_object = first_commits  # type: ignore[method-assign]
    body = {'text': 'x', 'request_id': str(request_id), 'files': [attached('a.txt')]}
    response = await api.client.post(f'/tasks/{task_id}/messages', json=body)
    assert (response.status_code, response.json()['id']) == (202, str(request_id))
    assert await written(api, task_id) == (1, 0, 0)
    api.s3.put_object = put  # type: ignore[method-assign]
    again = await api.client.post(f'/tasks/{task_id}/messages', json=body)
    assert (again.status_code, again.json()['id']) == (202, str(request_id))
    assert len(api.s3.calls) == 1  # a repeat found in the first lookup puts nothing


# --- R7: the timeline ---


async def test_the_timeline_gives_each_messages_inputs(api: Api) -> None:
    """inputs A1, R7."""
    response = await api.client.post(
        '/tasks', json=QUESTION | {'files': [attached('z.txt', b'zz'), attached('a.txt', b'a')]}
    )
    task_id = UUID(response.json()['id'])
    await api.message(task_id, kind='cancel', text='')
    detail = (await api.client.get(f'/tasks/{task_id}')).json()
    first, second = detail['messages']
    assert first['inputs'] == [
        {'name': 'a.txt', 'bytes': 1, 'sha256': hashlib.sha256(b'a').hexdigest()},
        {'name': 'z.txt', 'bytes': 2, 'sha256': hashlib.sha256(b'zz').hexdigest()},
    ]
    assert second['inputs'] == []


# --- R2: the start ---


async def test_the_start_needs_the_s3_settings_and_calls_no_s3(monkeypatch: pytest.MonkeyPatch) -> None:
    """inputs A1, R2; worker D41."""
    from shibui_runtime.factory.api import main as api_main
    from shibui_runtime.factory.api.broker import AmqpApiBroker
    from shibui_runtime.factory.api.main import Config
    from shibui_runtime.factory.store import MemoryStore
    from shibui_runtime.factory.store.postgres import PgStore
    from tests.factory_fakes import FakeManagement
    from tests.factory_fakes import FakeS3

    assert not [name for name in START_ENV if name.startswith('AWS_')]
    name = 'FACTORY_S3_BUCKET'
    for env in ({k: v for k, v in START_ENV.items() if k != name}, START_ENV | {name: ''}):
        with pytest.raises(SystemExit, match=f'^missing configuration: {name}$'):
            await api_main.run(env)
    config = Config.from_env(START_ENV)
    assert (config.bucket, config.region) == ('factory-test', 'eu-central-1')
    assert Config.from_env(START_ENV | {'AWS_REGION': 'us-east-1'}).region == 'us-east-1'

    s3 = FakeS3()
    made: list[str] = []
    served: list[Any] = []

    def client(region: str) -> FakeS3:
        made.append(region)
        return s3

    async def connect_store(cls: type, url: str, **fields: Any) -> MemoryStore:
        return MemoryStore()

    async def connect_broker(cls: type, url: str) -> FakeApiBroker:
        return FakeApiBroker([])

    class Server:
        def __init__(self, app: Any) -> None:
            self.app = app

        async def serve(self) -> None:
            served.append(self.app)

    monkeypatch.setattr(api_main, 's3_client', client)
    monkeypatch.setattr(PgStore, 'connect', classmethod(connect_store))
    monkeypatch.setattr(AmqpApiBroker, 'connect', classmethod(connect_broker))
    monkeypatch.setattr(api_main, 'server', lambda app, port: Server(app))
    monkeypatch.setattr(api_main, 'ManagementClient', FakeManagement().client)  # api R31's PUTs
    await api_main.run(START_ENV | {'FACTORY_PLAYBOOKS_DIR': str(ROOT / 'playbooks')})
    assert (made, len(served), s3.calls) == (['eu-central-1'], 1, [])


async def test_the_api_puts_with_a_client_of_its_own_bucket(api: Api) -> None:
    """inputs R6, D3."""
    seen: list[dict[str, Any]] = []
    put = api.s3.put_object

    def record(**kwargs: Any) -> dict:
        seen.append({k: v for k, v in kwargs.items() if k != 'Body'})
        return put(**kwargs)

    api.s3.put_object = record  # type: ignore[method-assign]
    response = await api.client.post('/tasks', json=QUESTION | {'files': [attached('a.txt')]})
    [row] = await inputs(api, UUID(response.json()['id']))
    assert seen == [{'Bucket': 'factory-test', 'Key': row.key}]


# --- A7 (M9, D18): the files of a task with a run ---


async def test_a_runs_files_go_under_the_tasks_own_id_and_are_named_in_the_run() -> None:
    """inputs R6, D18, api R27: with FACTORY_API_RUNS on, a new task's files are put under the task's own ID, the
    run's prompt message's (`inputs/<task id>/<task id>/<name>`), and named in the run, each its name, key, SHA-256
    and size; the API writes no `inputs` row. A create the cluster refuses leaves the files put (R27)."""
    from shibui_runtime.factory.api.k8s import RUNS

    api = Api(runs=True)
    png = b'\x89PNG\r\n'
    response = await api.client.post('/tasks', json=QUESTION | {'files': [attached('b.png', png), attached('a.txt')]})
    assert response.status_code == 201, response.text
    task_id = UUID(response.json()['id'])
    keys = [f'inputs/{task_id}/{task_id}/b.png', f'inputs/{task_id}/{task_id}/a.txt']
    assert [call[1] for call in api.s3.calls] == keys
    assert api.cluster.spec(RUNS, task_id)['files'] == [
        {'name': 'b.png', 'key': keys[0], 'sha256': hashlib.sha256(png).hexdigest(), 'bytes': len(png)},
        {'name': 'a.txt', 'key': keys[1], 'sha256': hashlib.sha256(b'abc').hexdigest(), 'bytes': 3},
    ]
    assert await inputs(api, task_id) == []
    assert await written(api, task_id) == (0, 0, 0)
    api.cluster.refusal = 'spec.files: Invalid value'
    refused = await api.client.post('/tasks', json=QUESTION | {'files': [attached('c.txt')]})
    assert refused.status_code == 422
    [key] = [k for k in api.s3.objects if k.endswith('/c.txt')]
    assert key.split('/')[1] == key.split('/')[2]


async def test_a_replys_files_to_a_task_with_a_run_are_named_in_its_runmessage() -> None:
    """inputs R6, D18, api R28: a reply's files to a task with a run go under the message's ID and are named in its
    `RunMessage`; the API writes no row; R5's checks still read the record's inputs."""
    from shibui_runtime.factory.api.k8s import MESSAGES

    api = Api()
    task_id = await api.task_with_run(state='done', playbook='question', template=None)
    response = await api.client.post(
        f'/tasks/{task_id}/messages', json={'text': 'See the file.', 'files': [attached('notes.txt')]}
    )
    assert response.status_code == 202, response.text
    message_id = response.json()['id']
    key = f'inputs/{task_id}/{message_id}/notes.txt'
    assert api.s3.objects[key] == b'abc'
    assert api.cluster.spec(MESSAGES, UUID(message_id))['files'] == [
        {'name': 'notes.txt', 'key': key, 'sha256': hashlib.sha256(b'abc').hexdigest(), 'bytes': 3}
    ]
    assert await written(api, task_id) == (0, 0, 0)
    await holding(api, task_id, [1], ['held.txt'])
    taken = await api.client.post(
        f'/tasks/{task_id}/messages', json={'text': 'Again.', 'files': [attached('held.txt')]}
    )
    assert taken.status_code == 422  # inputs R5: a name the task holds, from the record
