"""`srt` (docs/specs/clients.md A1, A2, A5): each command's requests, output and exit code, against a fake API on
httpx's mock transport; `srt replay` with a stub `claude` (tests/factory_router.py)."""

from __future__ import annotations

import asyncio
import io
import json
from collections.abc import AsyncIterator
from collections.abc import Callable
from datetime import UTC
from datetime import datetime
from typing import Any
from uuid import UUID
from uuid import uuid4

import httpx
import pytest

from shibui_runtime.factory import api_client as client_api
from shibui_runtime.factory import contracts as c
from shibui_runtime.factory.api_client import ApiClient
from shibui_runtime.factory.api_client import ApiError
from shibui_runtime.factory.api_client import ApiUnavailableError
from shibui_runtime.factory.client import cli
from tests.factory_http import API_TOKEN
from tests.factory_http import SilentStream
from tests.factory_http import serve

NOW = datetime.now(UTC)
TASK = UUID('abcd1234-0000-4000-8000-000000000001')
JOB = UUID('1234abcd-0000-4000-8000-000000000002')
SESSION = UUID('5e551011-0000-4000-8000-000000000003')
COMMAND_TIMEOUT_S = 10.0


def task(state: str = 'running', **fields: Any) -> dict[str, Any]:
    values = {
        'id': str(TASK),
        'repo': 'runtime',
        'ref': 'master',
        'state': state,
        'phase': None,
        'question': None,
        'cost_usd': 0.0123,
        'status_seq': 2,
        'source': 'api',
        'created_at': NOW.isoformat(),
        'updated_at': NOW.isoformat(),
        'ended_at': None,
        'latest_job': None,
        'template': {},
        'jobs': [],
        'messages': [],
    }
    values.update(fields)
    return values


def job(state: str = 'running', **fields: Any) -> dict[str, Any]:
    values = {
        'id': str(JOB),
        'kind': 'claude',
        'template': None,
        'state': state,
        'attempt': 1,
        'session_id': str(SESSION),
        'reported_session_id': None,
        'resumes_job_id': None,
        'worker': 'w1',
        'claude_version': '2.1.316',
        'heartbeat_s': 60,
        'created_at': NOW.isoformat(),
        'published_at': None,
        'started_at': NOW.isoformat(),
        'ended_at': None,
        'lease_until': NOW.isoformat(),
        'last_heartbeat_at': None,
        'result': None,
        'failure_reason': None,
        'failure_detail': None,
        'cost_usd': None,
        'num_turns': None,
        'duration_s': None,
        'artifact_keys': [],
        'warnings': [],
        'second_worker': None,
        'second_run_ended': False,
    }
    values.update(fields)
    return values


def sse(*events: tuple[str, Any]) -> str:
    return ''.join(
        f'event: {name}\ndata: {data if isinstance(data, str) else json.dumps(data)}\n\n' for name, data in events
    )


def status(state: str, seq: int, **fields: Any) -> tuple[str, str]:
    event = c.TaskStatus(task_id=TASK, seq=seq, sent_at=NOW, state=state, **fields)  # type: ignore[arg-type]
    return 'task_status', event.model_dump_json()


def delta(text: str, seq: int, kind: str = 'text') -> tuple[str, str]:
    model = c.TextDelta if kind == 'text' else c.ThinkingDelta
    return kind, model(task_id=TASK, job_id=JOB, attempt=1, seq=seq, sent_at=NOW, text=text).model_dump_json()


class FakeApi:
    """The API's endpoints srt uses; `streams` are the bodies of successive event connections (an exception fails one
    at its start, a status answers it, a (body, exception) drops it mid-stream), `details` the successive answers of
    GET /tasks/{id}. As the API does (api R24), it answers 401 to a request without `Authorization: Bearer <token>`,
    so every test shows that srt sends it (clients R13); `authorizations` holds each request's header."""

    def __init__(self) -> None:
        self.token = API_TOKEN
        self.authorizations: list[str | None] = []
        self.requests: list[tuple[str, str, Any]] = []
        self.tasks = [task()]
        self.details: list[dict[str, Any]] = [task()]
        self.streams: list[str | Exception | int | tuple[str, Exception]] = []
        self.refuse: dict[str, tuple[int, str]] = {}
        self.down = False
        self.decisions: list[dict[str, Any]] = []  # GET /tasks/{id}/decisions (api R23)
        self.answered: list[str] = []  # the message IDs the POSTs of a command (reply, approve, cancel) got

    def handler(self, request: httpx.Request) -> httpx.Response:
        if self.down:
            raise httpx.ConnectError('connection refused', request=request)
        body = json.loads(request.content) if request.content else None
        path = request.url.path
        self.requests.append(
            (request.method, path + (f'?{request.url.query.decode()}' if request.url.query else ''), body)
        )
        self.authorizations.append(request.headers.get('authorization'))
        if request.headers.get('authorization') != f'Bearer {self.token}':  # api R24
            return httpx.Response(
                401, json={'detail': 'the API asks for its token'}, headers={'WWW-Authenticate': 'Bearer'}
            )
        for prefix, (code, detail) in self.refuse.items():
            if path.startswith(prefix):
                return httpx.Response(code, json={'detail': detail})
        if request.method == 'GET' and path == '/tasks':
            prefix = request.url.params.get('id_prefix')
            states = request.url.params.get_list('state')
            found = [
                t
                for t in self.tasks
                if (not prefix or t['id'].startswith(prefix)) and (not states or t['state'] in states)
            ]
            return httpx.Response(200, json=found)
        if path.endswith('/events'):
            stream = self.streams.pop(0) if self.streams else ''
            if isinstance(stream, Exception):
                raise httpx.ReadError('the connection dropped', request=request)
            if isinstance(stream, int):  # the API answers with this status
                return httpx.Response(stream, json={'detail': 'the database does not answer'})
            if isinstance(stream, tuple):  # a body, then the connection drops mid-stream
                text, error = stream

                async def dropping() -> AsyncIterator[bytes]:
                    yield text.encode()
                    raise error

                return httpx.Response(200, content=dropping(), headers={'content-type': 'text/event-stream'})
            return httpx.Response(200, text=stream, headers={'content-type': 'text/event-stream'})
        if request.method == 'GET' and path.endswith('/decisions'):
            return httpx.Response(200, json=self.decisions)
        if request.method == 'GET' and path.startswith('/tasks/'):
            detail = self.details.pop(0) if len(self.details) > 1 else self.details[0]
            return httpx.Response(200, json=detail)
        if request.method == 'POST' and path == '/tasks':
            return httpx.Response(201, json={'id': str(TASK)})
        if request.method == 'POST':
            self.answered.append(str(uuid4()))
            return httpx.Response(202, json={'id': self.answered[-1]})
        if path == '/queues':
            return httpx.Response(
                200,
                json={
                    'queues': [
                        {
                            'name': c.jobs_queue(),
                            'exists': True,
                            'messages_ready': 2,
                            'messages_unacknowledged': 0,
                            'consumers': 0,
                        },
                        {
                            'name': c.DEAD_LETTER_QUEUE,
                            'exists': False,
                            'messages_ready': 0,
                            'messages_unacknowledged': 0,
                            'consumers': 0,
                        },
                    ]
                },
            )
        return httpx.Response(404, json={'detail': 'not found'})

    def posted(self) -> list[tuple[str, Any]]:
        return [(path, body) for method, path, body in self.requests if method == 'POST']


async def srt(
    fake: FakeApi,
    *argv: str,
    stdin: str = '',
    sleep: Callable[..., Any] | None = None,
    call: Any = None,
    reconnect_s: float = 0,
) -> tuple[int, str, str]:
    out, err = io.StringIO(), io.StringIO()

    async def no_sleep(seconds: float) -> None:
        await asyncio.sleep(0)  # yields, so a loop that never ends meets COMMAND_TIMEOUT_S

    api = ApiClient('http://api', token=API_TOKEN, transport=httpx.MockTransport(fake.handler))
    command = cli.run(
        list(argv),
        api=api,
        out=out,
        err=err,
        stdin=io.StringIO(stdin),
        sleep=sleep or no_sleep,
        reconnect_s=reconnect_s,
        call=call,
    )
    code = await asyncio.wait_for(command, COMMAND_TIMEOUT_S)  # a broken end check fails instead of hanging
    return code, out.getvalue(), err.getvalue()


@pytest.fixture
def fake() -> FakeApi:
    return FakeApi()


# --- A1: each command ---


async def test_a_task_limit_outside_the_apis_is_a_usage_error(fake: FakeApi) -> None:
    for limit in ('0', '501', 'many'):
        code, _, _ = await srt(fake, 'tasks', '--limit', limit)
        assert code == 2
    assert fake.requests == []
    code, _, _ = await srt(fake, 'tasks', '--limit', '500')
    assert code == 0
    assert fake.requests[0][1] == '/tasks?limit=500'


async def test_tasks(fake: FakeApi) -> None:
    fake.tasks = [task('waiting', question='Approve the plan?'), task('done', id=str(uuid4()))]
    code, out, _ = await srt(fake, 'tasks', '--state', 'waiting', '--state', 'done')
    assert code == 0
    lines = out.splitlines()
    assert lines[0].startswith('abcd1234  waiting    runtime')
    assert '$0.0123' in lines[0]
    assert lines[0].endswith('Approve the plan?')
    assert fake.requests[0][1] == '/tasks?limit=50&state=waiting&state=done'


async def test_show_labels_both_sessions(fake: FakeApi) -> None:
    fake.details = [
        task(
            'done',
            jobs=[
                job(
                    'finished',
                    reported_session_id=str(SESSION),
                    result={'answer': 'heron'},
                    cost_usd=0.01,
                    num_turns=3,
                    duration_s=4,
                )
            ],
            messages=[
                {
                    'id': str(uuid4()),
                    'kind': 'prompt',
                    'text': 'Read it.',
                    'approved': None,
                    'source': 'api',
                    'job_id': str(JOB),
                    'refused': False,
                    'created_at': NOW.isoformat(),
                }
            ],
        )
    ]
    code, out, _ = await srt(fake, 'show', 'abcd')
    assert code == 0
    assert f'  writes session {SESSION}' in out
    assert f'  reported session {SESSION}' in out
    assert '    {\n      "answer": "heron"\n    }' in out
    assert 'prompt from api' in out
    assert '-> job 1234abcd' in out
    assert '  $0.0100, 3 turns, 4 s\n' in out
    assert fake.requests[0][1] == '/tasks?limit=20&id_prefix=abcd'  # R3


async def test_show_a_failed_job_without_turns_and_duration(fake: FakeApi) -> None:
    """R2: a `failed` carries a cost but no turns and no duration (contracts' JobFailed); they aren't shown as 0
    (found by orchestrator I8's run, where `srt show` said "0 turns, 0 s")."""
    fake.details = [
        task('failed', jobs=[job('failed', failure_reason='no_structured_output', failure_detail='x', cost_usd=0.0081)])
    ]
    code, out, _ = await srt(fake, 'show', 'abcd')
    assert code == 0
    assert '  $0.0081\n' in out
    assert 'turns' not in out


async def test_a_prefix_that_matches_none_or_several(fake: FakeApi) -> None:
    code, _, err = await srt(fake, 'show', 'ffff')
    assert (code, err) == (2, "srt: no task matches 'ffff'\n")
    other = str(UUID('abcd5678-0000-4000-8000-000000000009'))
    fake.tasks.append(task(id=other))
    code, _, err = await srt(fake, 'show', 'abcd')
    assert code == 2
    assert str(TASK) in err
    assert other in err
    assert "srt: 'abcd' matches 2 tasks: " in err  # R3: below the lookup's limit, the exact count
    code, _, _ = await srt(fake, 'show', 'not-hex!')
    assert code == 2


async def test_a_prefix_that_matches_as_many_as_the_lookup_asks_for(fake: FakeApi) -> None:
    """R3."""
    fake.tasks += [task(id=f'abcd{n:04x}-0000-4000-8000-000000000009') for n in range(19)]
    code, _, err = await srt(fake, 'show', 'abcd')
    assert code == 2
    assert err.startswith("srt: 'abcd' matches 20 or more tasks: ")
    assert fake.requests[0][1] == '/tasks?limit=20&id_prefix=abcd'


async def test_submit_names_no_playbook_unless_told(fake: FakeApi) -> None:
    """R2 (M3, D10): without --playbook srt names none, so the API's default applies (api R4)."""
    code, out, _ = await srt(fake, 'submit', 'runtime', 'What does the worker do?', '--ref', 'm2-impl')
    assert (code, out) == (0, f'{TASK}\n')
    [(path, body)] = fake.posted()
    assert path == '/tasks'
    assert body == {'repo': 'runtime', 'prompt': 'What does the worker do?', 'ref': 'm2-impl', 'source': 'api'}
    await srt(fake, 'submit', 'runtime', 'Fail cleanly.', '--playbook', 'software-change')
    assert fake.posted()[1][1] == {
        'playbook': 'software-change',
        'repo': 'runtime',
        'prompt': 'Fail cleanly.',
        'source': 'api',
    }


async def test_submit_from_a_template_file(fake: FakeApi, tmp_path: Any) -> None:
    template = tmp_path / 'job.json'
    template.write_text(
        json.dumps(
            {'repo': 'gamble', 'prompt': 'old', 'result_schema': {'type': 'object'}, 'limits': {'timeout_s': 60}}
        )
    )
    code, _, _ = await srt(fake, 'submit', '--template', str(template))
    assert code == 0
    assert (fake.posted()[0][1]['repo'], fake.posted()[0][1]['playbook']) == ('gamble', 'job')  # D10
    code, _, _ = await srt(fake, 'submit', 'runtime', 'new', '--template', str(template), '--playbook', 'job')
    body = fake.posted()[1][1]
    assert (body['repo'], body['prompt'], body['limits'], body['playbook']) == (
        'runtime',
        'new',
        {'timeout_s': 60},
        'job',
    )
    code, _, err = await srt(fake, 'submit', '--template', str(template), '--playbook', 'question')
    assert code == 2  # R2: another playbook with --template is a usage error
    assert '--template runs the job playbook' in err
    assert len(fake.posted()) == 2


async def test_submit_usage_errors(fake: FakeApi, tmp_path: Any) -> None:
    assert (await srt(fake, 'submit'))[0] == 2
    assert (await srt(fake, 'submit', 'runtime'))[0] == 2
    assert (await srt(fake, 'submit', '--template', str(tmp_path / 'missing.json')))[0] == 2
    assert (await srt(fake, 'bogus'))[0] == 2
    assert fake.posted() == []


async def test_a_refusal_exits_1_with_the_reason(fake: FakeApi) -> None:
    fake.refuse['/tasks/'] = (409, 'a job of task abcd1234 is queued or running')
    code, _, err = await srt(fake, 'reply', str(TASK), 'go on')
    assert code == 1
    assert 'a job of task abcd1234 is queued or running' in err
    fake.refuse = {'/tasks': (422, 'repo elsewhere is not one the worker knows')}
    assert (await srt(fake, 'submit', 'elsewhere', 'hi'))[0] == 1


async def test_approve_reject_cancel(fake: FakeApi) -> None:
    """clients A1, R1: each command's request, exit code and output line, `<command> <message id>`."""
    for argv in (('approve', 'abcd', 'looks good'), ('reject', 'abcd'), ('cancel', 'abcd', 'not needed')):
        code, out, _ = await srt(fake, *argv)
        assert (code, out) == (0, f'{argv[0]} {fake.answered[-1]}\n'), argv
    assert fake.posted() == [
        (f'/tasks/{TASK}/approvals', {'approved': True, 'text': 'looks good', 'source': 'api'}),
        (f'/tasks/{TASK}/approvals', {'approved': False, 'text': '', 'source': 'api'}),
        (f'/tasks/{TASK}/cancel', {'reason': 'not needed', 'source': 'api'}),
    ]


def test_ctrl_c_exits_130(monkeypatch: pytest.MonkeyPatch) -> None:
    """clients A1, R4: a command other than `srt tui` stopped with Ctrl-C exits 130."""

    async def interrupted(argv: list[str], **kwargs: Any) -> int:
        raise KeyboardInterrupt

    monkeypatch.setattr(cli, 'run', interrupted)
    assert cli.main(['tasks']) == 130


async def test_reply_reads_stdin(fake: FakeApi) -> None:
    code, out, _ = await srt(fake, 'reply', str(TASK), '-', stdin='from stdin\n')
    assert code == 0
    assert out.startswith('reply ')
    assert fake.posted() == [(f'/tasks/{TASK}/messages', {'text': 'from stdin\n', 'source': 'api'})]


async def test_queues(fake: FakeApi) -> None:
    code, out, _ = await srt(fake, 'queues')
    assert code == 0
    assert out == f'{c.jobs_queue()}: 2 ready, 0 unacknowledged, 0 consumer(s)\n{c.DEAD_LETTER_QUEUE}: does not exist\n'


async def test_an_api_that_does_not_answer_exits_3(fake: FakeApi) -> None:
    fake.down = True
    code, _, err = await srt(fake, 'tasks')
    assert code == 3
    assert 'does not answer' in err


async def test_an_api_that_fails_exits_3(fake: FakeApi) -> None:
    """R4: an answer of 500 or above is an API that fails (its database, say), not a refusal."""
    fake.refuse['/tasks/'] = (500, 'Internal Server Error')
    code, _, err = await srt(fake, 'show', str(TASK))
    assert code == 3
    assert 'the API answered 500: Internal Server Error' in err
    fake.refuse = {'/queues': (503, 'the management API does not answer')}
    assert (await srt(fake, 'queues'))[0] == 3


# --- linear R10, the Linear spec's MR 3: the client's timeout, and the two kinds of an API that doesn't answer ---


def raising(error: type[httpx.TransportError]) -> Callable[[httpx.Request], httpx.Response]:
    def handler(request: httpx.Request) -> httpx.Response:
        raise error('scripted', request=request)

    return handler


async def test_the_api_clients_timeout_is_an_option() -> None:
    """linear R7, R10: srt and the TUI keep 30 s and a 60 s read; the Linear adapter passes 5 seconds."""
    seen: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request.extensions['timeout'])
        return httpx.Response(200, json=[])

    default = ApiClient('http://api', token=API_TOKEN, transport=httpx.MockTransport(handler))
    linear = ApiClient(
        'http://api', token=API_TOKEN, source='linear', transport=httpx.MockTransport(handler), timeout=5.0
    )
    try:
        assert default.http.timeout == httpx.Timeout(30, read=60)
        assert linear.http.timeout == httpx.Timeout(5.0)
        await default.tasks()
        await linear.tasks()
    finally:
        await default.close()
        await linear.close()
    assert seen == [
        {'connect': 30, 'read': 60, 'write': 30, 'pool': 30},
        {'connect': 5.0, 'read': 5.0, 'write': 5.0, 'pool': 5.0},
    ]


@pytest.mark.parametrize(
    'error',
    [
        httpx.ConnectError,
        httpx.ConnectTimeout,
        httpx.PoolTimeout,
        httpx.ReadTimeout,
        httpx.WriteTimeout,
        httpx.RemoteProtocolError,
        httpx.ReadError,
        httpx.WriteError,
    ],
)
async def test_every_transport_error_is_api_unavailable(error: type[httpx.TransportError]) -> None:
    """linear R10: every transport error, before or after the connection was made, is ApiUnavailableError itself; a
    write that may have landed is sent again with its `request_id` (api R25)."""
    api = ApiClient('http://api', token=API_TOKEN, transport=httpx.MockTransport(raising(error)))
    try:
        with pytest.raises(ApiUnavailableError) as raised:
            await api.submit({'repo': 'runtime', 'prompt': 'x'})
    finally:
        await api.close()
    assert type(raised.value) is ApiUnavailableError
    assert 'the API at http://api does not answer' in str(raised.value)


async def test_the_writes_send_a_request_id_only_when_given() -> None:
    """api R25 (linear R10): each of the four writes sends `request_id` when given, as text, and nothing when not, as
    `srt` and the TUI call them."""
    sent: list[dict[str, Any]] = []

    def answer(request: httpx.Request) -> httpx.Response:
        sent.append(json.loads(request.content))
        return httpx.Response(201 if request.url.path == '/tasks' else 202, json={'id': str(TASK)})

    api = ApiClient('http://api', token=API_TOKEN, transport=httpx.MockTransport(answer))
    request_id = uuid4()
    try:
        for given in (None, request_id):
            await api.submit({'repo': 'runtime', 'prompt': 'x'}, request_id=given)
            await api.reply(TASK, 'x', request_id=given)
            await api.approve(TASK, True, request_id=given)
            await api.cancel(TASK, 'x', request_id=given)
    finally:
        await api.close()
    assert [body.get('request_id') for body in sent] == [None] * 4 + [str(request_id)] * 4
    assert all('request_id' not in body for body in sent[:4])


async def test_a_5xx_took_no_effect_and_a_4xx_is_a_refusal() -> None:
    """linear R10: a 5xx is ApiUnavailableError itself; a 4xx stays ApiError with its detail."""
    answers = iter([httpx.Response(503, json={'detail': 'down'}), httpx.Response(409, json={'detail': 'busy'})])
    api = ApiClient('http://api', token=API_TOKEN, transport=httpx.MockTransport(lambda request: next(answers)))
    try:
        with pytest.raises(ApiUnavailableError) as unavailable:
            await api.reply(TASK, 'x')
        assert type(unavailable.value) is ApiUnavailableError
        with pytest.raises(ApiError) as refused:
            await api.reply(TASK, 'x')
    finally:
        await api.close()
    assert (refused.value.status, refused.value.detail) == (409, 'busy')


@pytest.mark.parametrize('error', [httpx.ConnectError, httpx.ReadTimeout])
async def test_srt_exits_3_for_both_errors(error: type[httpx.TransportError]) -> None:
    """clients R4 unchanged by linear R10: an API that took no effect and one that may have, both exit 3 with the same
    message."""
    out, err = io.StringIO(), io.StringIO()
    api = ApiClient('http://api', token=API_TOKEN, transport=httpx.MockTransport(raising(error)))
    code = await cli.run(['tasks'], api=api, out=out, err=err)
    await api.close()
    assert code == 3
    assert err.getvalue().startswith('srt: the API at http://api does not answer: ')


async def test_submit_carries_linear_issue_and_source() -> None:
    """linear R21, D13: the adapter puts `linear_issue` into `submit`'s dict; the client adds its `source`."""
    bodies: list[Any] = []

    def handler(request: httpx.Request) -> httpx.Response:
        bodies.append(json.loads(request.content))
        return httpx.Response(201, json={'id': str(TASK)})

    api = ApiClient('http://api', token=API_TOKEN, source='linear', transport=httpx.MockTransport(handler))
    request = {'playbook': 'software-change', 'repo': 'runtime', 'ref': 'master', 'prompt': 'p', 'linear_issue': 'X-1'}
    try:
        assert await api.submit(request) == TASK
    finally:
        await api.close()
    assert bodies == [request | {'source': 'linear'}]


async def test_session_pull_needs_a_bucket(fake: FakeApi, monkeypatch: pytest.MonkeyPatch) -> None:
    code, _, err = await srt(fake, 'session', 'pull', str(SESSION), 'runtime', '--bucket', '')
    assert code == 2
    assert 'no bucket' in err


async def test_session_pull(fake: FakeApi, monkeypatch: pytest.MonkeyPatch, tmp_path: Any) -> None:
    from shibui_runtime.factory import storage
    from tests.factory_fakes import FakeS3

    s3 = FakeS3({c.session_key(SESSION): b'{"type":"user"}\n'})
    profiles = []

    def client(region: str, profile: str | None = None) -> FakeS3:
        profiles.append(profile)
        return s3

    monkeypatch.setattr(storage, 's3_client', client)
    monkeypatch.setenv('HOME', str(tmp_path))
    code, out, _ = await srt(fake, 'session', 'pull', str(SESSION), 'runtime', '--bucket', 'shibui-factory-dev')
    assert code == 0
    assert profiles == ['richter']  # clients D2
    path = tmp_path / '.claude' / 'projects' / '-home-richter-work-shibui-runtime' / f'{SESSION}.jsonl'
    assert path.read_text() == '{"type":"user"}\n'
    assert f'claude -r {SESSION}' in out


PULL_BUCKET = 'shibui-factory-dev'
PULL_DIR = '-home-richter-work-shibui-runtime'


async def failed_pull(
    fake: FakeApi, monkeypatch: pytest.MonkeyPatch, tmp_path: Any, s3: Any = None, error: Exception | None = None
) -> tuple[int, str]:
    """clients D11: `session pull` with the client factory answering `s3` or raising `error`; its failure is one `srt:`
    line on stderr, no traceback, nothing on stdout (D7)."""
    from shibui_runtime.factory import storage

    def client(region: str, profile: str | None = None) -> Any:
        if error is not None:
            raise error
        return s3

    monkeypatch.setattr(storage, 's3_client', client)
    monkeypatch.setenv('HOME', str(tmp_path))
    code, out, err = await srt(fake, 'session', 'pull', str(SESSION), 'runtime', '--bucket', PULL_BUCKET)
    assert out == ''
    assert err.startswith('srt: ')
    assert err.endswith('\n')
    assert err.count('\n') == 1
    assert 'Traceback' not in err
    return code, err


async def test_session_pull_of_a_missing_transcript_exits_9(
    fake: FakeApi, monkeypatch: pytest.MonkeyPatch, tmp_path: Any
) -> None:
    """clients R4, D11: the bucket answers, the transcript isn't in it."""
    from tests.factory_fakes import FakeS3

    code, err = await failed_pull(fake, monkeypatch, tmp_path, s3=FakeS3())
    assert code == 9
    assert f'session {SESSION} is not in s3://{PULL_BUCKET}/{c.session_key(SESSION)}' in err
    assert 'srt show' in err


@pytest.mark.parametrize('answer', ['403', '404'])
async def test_session_pull_with_a_bucket_that_does_not_answer_exits_10(
    fake: FakeApi, monkeypatch: pytest.MonkeyPatch, tmp_path: Any, answer: str
) -> None:
    """clients R4, D11: HeadBucket first, so a missing bucket's 404 isn't read as a missing session."""
    from tests.factory_fakes import FakeS3
    from tests.factory_fakes import FakeS3Error

    s3 = FakeS3({c.session_key(SESSION): b'{"type":"user"}\n'})

    def head_bucket(**kwargs: Any) -> dict:
        s3.calls.append(('head_bucket', kwargs['Bucket']))
        raise FakeS3Error(answer)

    s3.head_bucket = head_bucket  # type: ignore[method-assign]
    code, err = await failed_pull(fake, monkeypatch, tmp_path, s3=s3)
    assert code == 10
    assert f'bucket {PULL_BUCKET} does not answer' in err
    assert f'({answer})' in err
    assert 'the AWS profile richter' in err
    assert s3.calls == [('head_bucket', PULL_BUCKET)]


async def test_session_pull_without_the_profile_exits_10(
    fake: FakeApi, monkeypatch: pytest.MonkeyPatch, tmp_path: Any
) -> None:
    """clients R4, D11: boto3.Session raises ProfileNotFound before any call."""
    from botocore.exceptions import ProfileNotFound

    code, err = await failed_pull(fake, monkeypatch, tmp_path, error=ProfileNotFound(profile='richter'))
    assert code == 10
    assert 'srt: the AWS profile richter: ' in err
    assert 'could not be found' in err


async def test_session_pull_without_credentials_exits_10(
    fake: FakeApi, monkeypatch: pytest.MonkeyPatch, tmp_path: Any
) -> None:
    """clients R4, D11: no credentials. boto3 builds the client without them and finds out on the first call, the
    HeadBucket."""
    from botocore.exceptions import NoCredentialsError

    from tests.factory_fakes import FakeS3

    s3 = FakeS3({c.session_key(SESSION): b'{"type":"user"}\n'})

    def head_bucket(**kwargs: Any) -> dict:
        raise NoCredentialsError()

    s3.head_bucket = head_bucket  # type: ignore[method-assign]
    code, err = await failed_pull(fake, monkeypatch, tmp_path, s3=s3)
    assert code == 10
    assert 'Unable to locate credentials' in err
    assert 'the AWS profile richter' in err


async def test_session_pull_with_failing_credentials_exits_10(
    fake: FakeApi, monkeypatch: pytest.MonkeyPatch, tmp_path: Any
) -> None:
    """clients R4, D11 (a BotoCoreError other than ProfileNotFound while the client is built): a profile whose
    `credential_process` fails, which boto3 runs when it builds the client, raising CredentialRetrievalError."""
    from botocore.exceptions import CredentialRetrievalError

    error = CredentialRetrievalError(provider='custom-process', error_msg='the process exited 1')
    code, err = await failed_pull(fake, monkeypatch, tmp_path, error=error)
    assert code == 10
    assert 'srt: the AWS profile richter: Error when retrieving credentials from custom-process' in err


async def test_session_pull_with_a_failing_listing_exits_10_and_keeps_the_transcript(
    fake: FakeApi, monkeypatch: pytest.MonkeyPatch, tmp_path: Any
) -> None:
    """clients R4, D11: a pull that fails after writing files leaves them and says so."""
    from tests.factory_fakes import FakeS3

    s3 = FakeS3({c.session_key(SESSION): b'{"type":"user"}\n'})
    s3.list_fails = True
    code, err = await failed_pull(fake, monkeypatch, tmp_path, s3=s3)
    assert code == 10
    assert f'listing s3://{PULL_BUCKET}/{c.session_dir_prefix(SESSION)}' in err
    assert f'the pull of session {SESSION} is incomplete (1 file(s) written under' in err
    assert 'running it again overwrites them' in err
    path = tmp_path / '.claude' / 'projects' / PULL_DIR / f'{SESSION}.jsonl'
    assert path.read_text() == '{"type":"user"}\n'


async def test_session_pull_with_a_failing_session_file_exits_10(
    fake: FakeApi, monkeypatch: pytest.MonkeyPatch, tmp_path: Any
) -> None:
    """clients R4, D11: a file under the session's directory that fails to download."""
    from tests.factory_fakes import FakeS3

    key = f'{c.session_dir_prefix(SESSION)}subagents/agent-1.jsonl'
    s3 = FakeS3({c.session_key(SESSION): b'{"type":"user"}\n', key: b'{}\n'})
    s3.failing_downloads.add(key)
    code, err = await failed_pull(fake, monkeypatch, tmp_path, s3=s3)
    assert code == 10
    assert f'downloading s3://{PULL_BUCKET}/{key}: ' in err
    assert 'incomplete' in err


async def test_session_pull_with_a_local_write_error_exits_10(
    fake: FakeApi, monkeypatch: pytest.MonkeyPatch, tmp_path: Any
) -> None:
    """clients R4, D11: writing under ~/.claude/projects/ fails (a file where the project directory goes, which fails
    for root too); nothing was written, so the pull isn't called incomplete."""
    from tests.factory_fakes import FakeS3

    (tmp_path / '.claude' / 'projects').mkdir(parents=True)
    (tmp_path / '.claude' / 'projects' / PULL_DIR).write_text('not a directory')
    s3 = FakeS3({c.session_key(SESSION): b'{"type":"user"}\n'})
    code, err = await failed_pull(fake, monkeypatch, tmp_path, s3=s3)
    assert code == 10
    assert f'downloading s3://{PULL_BUCKET}/{c.session_key(SESSION)}: ' in err
    assert 'incomplete' not in err


# --- A2: following a task ---


@pytest.mark.parametrize(('state', 'code'), [('done', 0), ('failed', 5), ('cancelled', 6), ('waiting', 7)])
async def test_follow_ends_with_the_code_of_the_final_state(fake: FakeApi, state: str, code: int) -> None:
    fake.streams = [
        sse(
            ('state', task()),
            delta('Hel', 0),
            delta('lo', 1),
            status(state, 2, question='?' if state == 'waiting' else None),
        )
    ]
    result, out, _ = await srt(fake, 'follow', 'abcd')
    assert result == code
    assert '[state] task abcd1234 running (runtime@master), $0.0123, next status #2' in out
    assert '[text] Hello\n' in out
    assert f'[task_status #2] {state}' in out


async def test_follow_prints_a_tool_result_on_one_line(fake: FakeApi) -> None:
    """Clients D16, R2."""
    result = c.ToolResult(
        task_id=TASK,
        job_id=JOB,
        attempt=1,
        seq=0,
        sent_at=NOW,
        name='Bash',
        is_error=True,
        preview='a\nb\n' + 'x' * 400,
    )
    fake.streams = [sse(('state', task()), ('tool_result', result.model_dump_json()), status('done', 2))]
    code, out, _ = await srt(fake, 'follow', 'abcd')
    assert code == 0
    assert '[tool_result #0] Bash a\\nb\\n' + 'x' * 296 in out.splitlines()


async def test_follow_ends_at_once_on_a_state_that_is_not_running(fake: FakeApi) -> None:
    fake.streams = [sse(('state', task('failed')))]
    assert (await srt(fake, 'follow', str(TASK)))[0] == 5


async def test_follow_names_a_gap_and_passes_over_what_the_state_holds(fake: FakeApi) -> None:
    fake.streams = [
        sse(
            ('state', task()),
            status('running', 1),  # in the state already (status_seq 2)
            delta('a', 0),
            delta('b', 3),
            (
                'job_status',
                c.JobStatus(
                    task_id=TASK, seq=4, sent_at=NOW, job_id=JOB, attempt=1, state='finished'
                ).model_dump_json(),
            ),
            status('done', 5),
        )
    ]
    code, out, _ = await srt(fake, 'follow', 'abcd')
    assert code == 0
    assert '[task_status #1]' not in out
    assert '[gap] 2 event(s) of job 1234abcd attempt 1 missed' in out
    assert '[gap] 2 status event(s) of task abcd1234 missed' in out
    assert '[job_status #4] job 1234abcd attempt 1: finished' in out


async def test_follow_reconnects_and_prints_the_new_state(fake: FakeApi) -> None:
    fake.streams = [
        sse(('state', task()), delta('one', 0)),  # the API closes the stream
        httpx.ReadError('reset'),  # type: ignore[list-item]
        sse(('state', task('done', status_seq=5))),
    ]
    code, out, _ = await srt(fake, 'follow', 'abcd')
    assert code == 0
    assert out.count('[state]') == 2
    assert '[the stream ended]' in out
    assert '[disconnected]' in out


async def test_follow_opens_a_stream_again_after_a_malformed_state(fake: FakeApi) -> None:
    """R2."""
    fake.streams = [
        sse(('state', 'not json')),
        sse(('state', {k: v for k, v in task().items() if k != 'state'})),
        sse(('state', task()), status('done', 2)),
    ]
    code, out, _ = await srt(fake, 'follow', str(TASK))
    assert code == 0
    errors = [line for line in out.splitlines() if line.startswith('[error]')]
    assert len(errors) == 2
    assert errors[0].startswith('[error] JSONDecodeError(')
    assert errors[1] == "[error] KeyError('state'); again in 0 s"
    assert all(line.endswith('; again in 0 s') for line in errors)
    assert '[the stream ended]' not in out
    assert out.count('[state]') == 1
    assert '[task_status #2] done' in out
    assert len([path for _, path, _ in fake.requests if path.endswith('/events')]) == 3


class StopFollowingError(Exception):
    pass


async def test_follow_without_any_stream_exits_3(fake: FakeApi) -> None:
    """R4: a stream that never opens is an API that doesn't answer, with a full ID (no request to resolve it) too."""
    fake.down = True
    for ident in (str(TASK), 'abcd'):
        code, _, err = await srt(fake, 'follow', ident)
        assert code == 3
        assert 'does not answer' in err
    fake.down = False
    fake.streams = [503]
    code, _, err = await srt(fake, 'follow', str(TASK))
    assert code == 3
    assert 'the API answered 503' in err


async def test_follow_opens_a_stream_again_after_a_drop_or_a_5xx(fake: FakeApi) -> None:
    """R2: once a stream was open, a drop mid-stream, a failed reconnect and an answer of 500 or above are opened
    again; the new `state` is printed."""
    fake.streams = [
        (sse(('state', task()), delta('one', 0)), httpx.ReadError('reset')),  # dropped mid-stream
        503,
        httpx.ReadError('refused'),  # type: ignore[list-item]
        sse(('state', task('done', status_seq=5))),
    ]
    code, out, _ = await srt(fake, 'follow', str(TASK))
    assert code == 0
    assert out.count('[state]') == 2
    assert 'one' in out
    assert out.count('[disconnected]') == 3
    assert 'the API answered 503' in out


async def test_follow_forever_does_not_end(fake: FakeApi) -> None:
    """Neither a `state` nor a `TaskStatus` that isn't `running` ends it: the stream is opened again each time."""
    fake.streams = [sse(('state', task('done')), status('done', 2))] * 3
    calls = 0

    async def stop_after_two(seconds: float) -> None:
        nonlocal calls
        calls += 1
        if calls == 2:
            raise StopFollowingError

    out = io.StringIO()
    api = ApiClient('http://api', token=API_TOKEN, transport=httpx.MockTransport(fake.handler))
    command = cli.run(['follow', 'abcd', '--forever'], api=api, out=out, sleep=stop_after_two, reconnect_s=0)
    with pytest.raises(StopFollowingError):
        await asyncio.wait_for(command, COMMAND_TIMEOUT_S)
    assert calls == 2
    assert out.getvalue().count('[state]') == 2
    assert out.getvalue().count('[task_status #2] done') == 2  # each state's next status is #2 (api R15)


async def test_submit_follow(fake: FakeApi) -> None:
    fake.streams = [sse(('state', task()), status('done', 2))]
    code, out, _ = await srt(fake, 'submit', 'runtime', 'hi', '--follow')
    assert code == 0
    assert out.startswith(f'{TASK}\n[state]')


def reply_detail(message_id: str, **fields: Any) -> dict[str, Any]:
    message = {
        'id': message_id,
        'kind': 'reply',
        'text': 'go on',
        'approved': None,
        'source': 'api',
        'job_id': None,
        'refused': False,
        'created_at': NOW.isoformat(),
        'taken_at': None,
        'approves_job_id': None,
    }
    return task('done', messages=[message | fields])


async def test_reply_follow_waits_until_its_reply_is_taken_and_ignores_the_first_done(
    fake: FakeApi, monkeypatch: pytest.MonkeyPatch
) -> None:
    message_id = str(uuid4())
    original = fake.handler

    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == 'POST':
            fake.requests.append(('POST', request.url.path, json.loads(request.content)))
            return httpx.Response(202, json={'id': message_id})
        return original(request)

    fake.handler = handler  # type: ignore[method-assign]
    # R2 (M3): a job alone doesn't do: the orchestrator records `taken_at` when it takes the reply (store R19)
    taken = NOW.isoformat()
    fake.details = [
        reply_detail(message_id),
        reply_detail(message_id, job_id=str(JOB)),
        reply_detail(message_id, taken_at=taken),
    ]
    fake.streams = [sse(('state', task('running')), delta('again', 0), status('done', 2))]
    code, out, _ = await srt(fake, 'reply', 'abcd', 'go on', '--follow')
    assert code == 0
    assert f'the reply was taken at {taken}' in out
    assert '[text] again' in out
    assert sum(1 for method, path, _ in fake.requests if method == 'GET' and path == f'/tasks/{TASK}') == 3


async def test_reply_follow_refused_exits_1(fake: FakeApi) -> None:
    message_id = str(uuid4())
    original = fake.handler

    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == 'POST':
            return httpx.Response(202, json={'id': message_id})
        return original(request)

    fake.handler = handler  # type: ignore[method-assign]
    fake.details = [reply_detail(message_id, refused=True)]
    code, out, _ = await srt(fake, 'reply', 'abcd', 'go on', '--follow')
    assert code == 1
    assert 'refused' in out


async def test_reply_follow_not_taken_after_180_seconds_exits_4(fake: FakeApi, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(cli, 'REPLY_WAIT_S', 0.05)
    message_id = str(uuid4())
    original = fake.handler

    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == 'POST':
            return httpx.Response(202, json={'id': message_id})
        return original(request)

    fake.handler = handler  # type: ignore[method-assign]
    fake.details = [reply_detail(message_id)]

    async def short_sleep(seconds: float) -> None:
        import asyncio

        await asyncio.sleep(0.01)

    code, out, _ = await srt(fake, 'reply', 'abcd', 'go on', '--follow', sleep=short_sleep)
    assert code == 4
    assert 'the reply was not taken after 0 s: it may still be' in out


async def test_reply_follow_asks_again_when_the_api_does_not_answer_while_it_waits(fake: FakeApi) -> None:
    """R2."""
    message_id = str(uuid4())
    original = fake.handler
    dropped: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == 'POST':
            return httpx.Response(202, json={'id': message_id})
        if request.url.path == f'/tasks/{TASK}' and not dropped:
            dropped.append(request.url.path)
            raise httpx.ConnectError('connection refused', request=request)
        return original(request)

    fake.handler = handler  # type: ignore[method-assign]
    taken = NOW.isoformat()
    fake.details = [reply_detail(message_id, taken_at=taken)]
    fake.streams = [sse(('state', task('running')), delta('again', 0), status('done', 2))]
    slept: list[float] = []

    async def sleep(seconds: float) -> None:
        slept.append(seconds)
        await asyncio.sleep(0)

    code, out, _ = await srt(fake, 'reply', 'abcd', 'go on', '--follow', sleep=sleep, reconnect_s=3)
    assert code == 0
    assert '[disconnected] the API at http://api does not answer: ' in out
    assert 'again in 3 s' in out
    assert slept == [3]  # the pause it names, not the wait's 1 second
    assert f'the reply was taken at {taken}' in out
    assert '[text] again' in out


def test_reply_follow_waits_180_seconds() -> None:
    assert cli.REPLY_WAIT_S == 180  # R2 (M3): the orchestrator takes a message only between decisions (D13)


def test_the_console_script() -> None:
    import tomllib
    from pathlib import Path

    project = tomllib.loads((Path(__file__).resolve().parents[1] / 'pyproject.toml').read_text())
    assert project['project']['scripts'] == {'srt': 'shibui_runtime.factory.client.cli:main'}


# --- A5 (M3): `srt show` with the decisions; `srt replay` (R12) ---


def decision(call: int = 1, **fields: Any) -> dict[str, Any]:
    values = {
        'id': str(uuid4()),
        'trigger': {'kind': 'result', 'job_id': str(JOB)},
        'call': call,
        'action': 'ask_user',
        'template': None,
        'reason': 'rule 2: the spec is ready',
        'verdict': 'ok',
        'job_id': None,
        'message_id': str(uuid4()),
        'playbook': 'test-flow',
        'model': 'claude-haiku-5-5',
        'claude_version': '2.1.316',
        'cost_usd': 0.0008,
        'duration_s': 2.1,
        'created_at': NOW.isoformat(),
    }
    values.update(fields)
    return values


async def test_show_lists_the_playbook_the_spec_and_the_decisions_in_order(fake: FakeApi) -> None:
    """A decision goes right before the job or the question it led to, though the orchestrator stamps it after them
    (orchestrator R34: both in one transaction); a decision that led to nothing at its own time."""
    later = datetime.fromtimestamp(NOW.timestamp() + 5, UTC).isoformat()
    after = datetime.fromtimestamp(NOW.timestamp() + 6, UTC).isoformat()
    question = {
        'id': str(uuid4()),
        'kind': 'question',
        'text': 'Approve?',
        'approved': None,
        'source': 'factory',
        'job_id': None,
        'refused': False,
        'created_at': later,
        'taken_at': None,
        'approves_job_id': str(JOB),
    }
    fake.details = [
        task(
            'waiting',
            playbook='test-flow',
            phase='count',
            spec='## The task\nCount.',
            workspace={'commit': 'a' * 40, 'path': 'rules/shared.md'},
            jobs=[job('finished', template='count', params={'n': 1})],
            messages=[question],
            decisions=[
                decision(1, action=None, verdict='call: stopped', cost_usd=None, message_id=None),
                decision(2, created_at=after, message_id=question['id']),
            ],
        )
    ]
    code, out, _ = await srt(fake, 'show', 'abcd')
    assert code == 0
    assert '  playbook test-flow, phase count\n' in out
    assert '  spec:\n    ## The task\n    Count.\n' in out
    assert '  workspace rules: shibuihq aaaaaaaaaaaa rules/shared.md\n' in out
    assert f'job {JOB} (count) attempt 1: finished\n  params {{"n": 1}}\n' in out
    assert '(approves count job 1234abcd):' in out
    lines = out.splitlines()
    order = [i for i, line in enumerate(lines) if line.startswith(('job ', 'question ', 'decision '))]
    kinds = [' '.join(lines[i].split()[:3]) if lines[i].startswith('decision') else lines[i].split()[0] for i in order]
    # in time, a tie the job before the decision; call 2 right before the question it asked
    assert kinds == ['job', 'decision (call 1)', 'decision (call 2)', 'question']
    assert ': no decision\n  verdict call: stopped\n' in out
    assert '-> question\n  verdict ok, $0.0008\n  reason: rule 2: the spec is ready' in out


async def test_show_prints_the_tasks_linear_issue(fake: FakeApi) -> None:
    """R2, linear R40: `linear issue <ID>` right after the playbook line when the task has one; a task without one,
    its issue null or absent, shows as before."""
    fake.details = [task('running', playbook='software-change', phase='shape', linear_issue='GAM-7')]
    code, out, _ = await srt(fake, 'show', 'abcd')
    assert code == 0
    assert '  playbook software-change, phase shape\n  linear issue GAM-7\n' in out
    outputs = []
    for fields in ({'linear_issue': None}, {}):
        fake.details = [task('running', playbook='software-change', phase='shape', **fields)]
        code, out, _ = await srt(fake, 'show', 'abcd')
        assert code == 0
        outputs.append(out)
    assert outputs[0] == outputs[1]
    assert 'linear issue' not in outputs[0]


def stored(playbook: str, input_: dict[str, Any], output: dict[str, Any], **fields: Any) -> dict[str, Any]:
    return decision(
        playbook=playbook,
        input=input_,
        output=output,
        action=output.get('action'),
        template=output.get('template'),
        failure=None,
        playbook_version='a' * 64,
        frame_version='b' * 64,
        **fields,
    )


def replay_input(history: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    return {
        'playbook': {'name': 'test-flow', 'prose': 'old prose'},
        'task': {'id': str(TASK)},
        'history': history or [{'id': str(JOB), 'template': 'count', 'state': 'finished', 'reported_session': True}],
        'messages': [],
        'decisions': [],
        'trigger': {'kind': 'finished', 'job_id': str(JOB)},
    }


@pytest.fixture
def router(tmp_path: Any) -> Any:
    from tests.factory_router import RouterStub

    return RouterStub(tmp_path)


def stub_call(router: Any) -> Any:
    from shibui_runtime.factory.router.call import RouterCall

    return RouterCall(oauth_token='oauth-secret', onboarding=router.onboarding, claude=router.claude)  # noqa: S106


async def test_replay_the_same_decision_exits_0(fake: FakeApi, router: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    from shibui_runtime.factory.client import replay

    async def version() -> str:
        return '2.1.317'

    monkeypatch.setattr(replay, 'claude_version', version)
    output = {'action': 'ask_user', 'reason': 'r', 'question': 'Approve?', 'approve_job': str(JOB)}
    fake.decisions = [stored('test-flow', replay_input(), output)]
    router.decide(output, cost=0.0007)
    code, out, _ = await srt(fake, 'replay', 'abcd', call=stub_call(router))
    assert code == 0
    assert 'decision 1 (call 1, result 1234abcd): stored ask_user, now ask_user: same; guards 1 and 2: ok' in out
    assert 'the stored decisions by 2.1.316; the host 2.1.317' in out
    assert '1 decision(s) replayed, 0 changed, the calls cost $0.0007' in out
    [sent] = router.inputs()
    assert sent['playbook']['name'] == 'test-flow'
    assert sent['playbook']['prose'] != 'old prose'  # the checkout's playbook part, not the stored one
    assert sent['history'] == replay_input()['history']
    argv = router.calls()[0]['argv']
    assert argv[argv.index('--model') + 1] == 'claude-haiku-5-5'
    assert not [(m, p) for m, p, _ in fake.requests if m != 'GET']  # writes nothing


async def test_replay_a_changed_decision_exits_8_with_the_playbooks_and_model_given(
    fake: FakeApi, router: Any, tmp_path: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    import shutil
    from pathlib import Path

    from shibui_runtime.factory.client import replay

    async def version() -> str:
        return '2.1.316'

    monkeypatch.setattr(replay, 'claude_version', version)
    books = tmp_path / 'books'
    shutil.copytree(Path(__file__).resolve().parents[1] / 'playbooks' / 'test-flow', books / 'test-flow')
    prose = books / 'test-flow' / 'playbook.md'
    prose.write_text(
        prose.read_text().replace('- After a `count` job finished:', '- After a `count` job: complete.\n-')
    )
    output = {'action': 'ask_user', 'reason': 'r', 'question': 'Approve?'}
    fake.decisions = [stored('test-flow', replay_input(), output)]
    router.decide({'action': 'complete', 'reason': 'the new prose', 'summary': 's'})
    code, out, _ = await srt(
        fake, 'replay', 'abcd', '--playbooks', str(books), '--model', 'claude-sonnet-5-5', call=stub_call(router)
    )
    assert code == 8
    assert 'stored ask_user, now complete: CHANGED' in out
    assert 'After a `count` job: complete.' in router.inputs()[0]['playbook']['prose']
    argv = router.calls()[0]['argv']
    assert argv[argv.index('--model') + 1] == 'claude-sonnet-5-5'


async def test_replay_a_fork_of_a_job_without_a_session_fails_guard_2(
    fake: FakeApi, router: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    from shibui_runtime.factory.client import replay

    async def version() -> str:
        return '2.1.316'

    monkeypatch.setattr(replay, 'claude_version', version)
    history = [{'id': str(JOB), 'template': 'plan', 'state': 'failed', 'reported_session': False}]
    output = {
        'action': 'start_job',
        'reason': 'r',
        'template': 'ask',
        'source_job': str(JOB),
        'params': {'question': 'q'},
    }
    data = replay_input(history) | {'playbook': {'name': 'software-change'}}
    fake.decisions = [stored('software-change', data, output)]
    router.decide(output)
    code, out, _ = await srt(fake, 'replay', 'abcd', call=stub_call(router))
    assert code == 0
    assert 'guards 1 and 2: template: source_job 1234abcd is failed and reported no session' in out


async def test_replay_computes_left_from_the_playbook_and_applies_the_cap(
    fake: FakeApi, router: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """R12 (orchestrator R31): the task's `left` from the given playbook's limits, not the stored one's; an input still
    above the cap is a failed call, not sent; the earlier notes of a stored input shrunk again are kept."""
    from shibui_runtime.factory.client import replay

    async def version() -> str:
        return '2.1.316'

    monkeypatch.setattr(replay, 'claude_version', version)
    output = {'action': 'ask_user', 'reason': 'r', 'question': 'Approve?'}
    data = replay_input()
    data['task'] |= {'cost_usd': 0.25, 'left': {'jobs': 99, 'cost_usd': 99.0, 'per_template': {}}}
    too_long = replay_input() | {'messages': [{'kind': 'reply', 'text': 'x' * 600} for _ in range(300)]}  # cut: above
    shrinks = replay_input() | {'trigger': {'kind': 'reply', 'text': 'x' * 150_000}, 'shrunk': ['an earlier note']}
    fake.decisions = [stored('test-flow', d, output) for d in (data, too_long, shrinks)]
    router.decide(output, output)
    code, out, _ = await srt(fake, 'replay', 'abcd', call=stub_call(router))
    first, third = router.inputs()  # the second never reached the call
    assert first['task']['left'] == {'jobs': 5, 'cost_usd': 0.75, 'per_template': {}}  # test-flow: 6 jobs, $1
    assert third['shrunk'] == ['an earlier note', "the trigger's text, cut to its first 2,000 characters"]
    assert len(third['trigger']['text']) == 2_000
    assert code == 8
    assert (
        'decision 2 (call 1, result 1234abcd): stored ask_user, now no decision: CHANGED; guards 1 and 2: call: the '
        'input is above 100,000 characters\n'
    ) in out


async def test_replay_cuts_a_stored_prompt_before_it_shrinks_it(
    fake: FakeApi, router: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """R12 (orchestrator R31, D31): a stored input whose first prompt is whole is sent with the prompt cut to 2,000
    characters and its `cut`; above the cap, orchestrator R31's 500-character step cuts the text of the prompt cut
    before, so its `cut` stays (a cut after the shrink would find 500 characters and add none)."""
    import copy

    from shibui_runtime.factory.client import replay

    async def version() -> str:
        return '2.1.316'

    monkeypatch.setattr(replay, 'claude_version', version)
    output = {'action': 'ask_user', 'reason': 'r', 'question': 'Approve?'}
    prompt_message = {'kind': 'prompt', 'text': 'p' * 13_738}
    whole = replay_input() | {'messages': [prompt_message]}
    above = replay_input() | {'messages': [prompt_message, *({'kind': 'reply', 'text': 'x' * 600} for _ in range(160))]}
    fake.decisions = [stored('test-flow', d, output) for d in (whole, above)]
    before = copy.deepcopy(fake.decisions)
    router.decide(output, output)
    code, _out, _ = await srt(fake, 'replay', 'abcd', call=stub_call(router))
    assert code == 0
    first, second = router.inputs()
    note = "the first 2,000 of 13,738 characters; the task's spec (task.spec) holds the task"
    assert first['messages'] == [{'kind': 'prompt', 'text': 'p' * 2_000, 'cut': note}]
    assert 'shrunk' not in first
    assert second['messages'][0] == {'kind': 'prompt', 'text': 'p' * 500, 'cut': note}
    assert second['shrunk'] == ['the messages, cut to their first 500 characters, oldest first']
    assert fake.decisions == before


async def test_replay_counts_left_from_the_stints_start(
    fake: FakeApi, router: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """R12, A5 (orchestrator R41): a stored input with a stint's start, a history item at that start, and one without
    the stint's fields."""
    from shibui_runtime.factory.client import replay

    async def version() -> str:
        return '2.1.316'

    monkeypatch.setattr(replay, 'claude_version', version)
    output = {'action': 'ask_user', 'reason': 'r', 'question': 'Go on?'}
    history = [
        {'id': str(uuid4()), 'template': 'count', 'state': 'finished', 'created_at': f'2026-11-13T09:0{i}:00+00:00'}
        for i in range(3)
    ]
    stint = replay_input(history)
    # the stint starts at the second item's `created_at`: that item and the third are the stint's
    stint['task'] |= {'cost_usd': 0.9, 'stint_started_at': '2026-11-13T09:01:00+00:00', 'stint_cost_usd': 0.25}
    whole = replay_input(history)
    whole['task'] |= {'cost_usd': 0.5}
    fake.decisions = [stored('test-flow', d, output) for d in (stint, whole)]
    router.decide(output, output)
    code, _out, _ = await srt(fake, 'replay', 'abcd', call=stub_call(router))
    first, second = router.inputs()
    assert first['task']['left'] == {'jobs': 4, 'cost_usd': 0.75, 'per_template': {}}  # test-flow: 6 jobs, $1
    assert len(first['history']) == 3  # the router still sees the whole history
    assert second['task']['left'] == {'jobs': 3, 'cost_usd': 0.5, 'per_template': {}}
    assert code == 0


def test_replays_call_runs_as_the_orchestrators(tmp_path: Any) -> None:
    """R12: the checkout's docker/claude.json as the temporary HOME's .claude.json, the token from FACTORY_ENV_FILE
    or the checkout's .env.docker, the host's PATH; nothing else."""
    from shibui_runtime.factory.client.replay import ReplayError
    from shibui_runtime.factory.client.replay import router_call

    checkout = tmp_path / 'checkout'
    (checkout / 'docker').mkdir(parents=True)
    with pytest.raises(ReplayError, match=r'claude\.json'):
        router_call(checkout, {'PATH': '/bin'})
    (checkout / 'docker' / 'claude.json').write_text('{}')
    with pytest.raises(ReplayError, match='cannot be read'):
        router_call(checkout, {'PATH': '/bin'})
    (checkout / '.env.docker').write_text('CLAUDE_CODE_OAUTH_TOKEN=oa-1\nGITHUB_TOKEN=gh-2\n')
    call = router_call(checkout, {'PATH': '/bin:/usr/bin'})
    assert (call.oauth_token, call.onboarding, call.path) == (
        'oa-1',
        checkout / 'docker' / 'claude.json',
        '/bin:/usr/bin',
    )
    other = tmp_path / 'other.env'
    other.write_text('CLAUDE_CODE_OAUTH_TOKEN=oa-3\n')
    assert router_call(checkout, {'PATH': '/bin', 'FACTORY_ENV_FILE': str(other)}).oauth_token == 'oa-3'  # noqa: S105 (a fake)


async def test_replays_call_environment(router: Any, tmp_path: Any) -> None:
    """R12, A5: the call `srt replay` makes holds a temporary HOME with only .claude.json and the token, nothing
    else."""
    from shibui_runtime.factory.client.replay import router_call

    checkout = tmp_path / 'checkout'
    (checkout / 'docker').mkdir(parents=True)
    (checkout / 'docker' / 'claude.json').write_text('{"hasCompletedOnboarding": true}')
    (checkout / '.env.docker').write_text('CLAUDE_CODE_OAUTH_TOKEN=oa-1\nGITLAB_TOKEN=gl-2\n')
    call = router_call(checkout, {'PATH': str(router.dir) + ':/usr/bin:/bin'})
    router.decide({'action': 'fail', 'reason': 'r'})
    result = await call('p', 'claude-haiku-5-5')
    assert result.failure is None
    [record] = router.calls()
    assert record['home_entries'] == ['.claude.json']
    assert record['home_claude_json'] == '{"hasCompletedOnboarding": true}'
    env = record['env']
    assert env['CLAUDE_CODE_OAUTH_TOKEN'] == 'oa-1'  # noqa: S105 (a fake)
    assert 'GITLAB_TOKEN' not in env
    assert set(env) - {'PWD', 'SHLVL', '_', 'LC_CTYPE'} == {
        'HOME',
        'PATH',
        'CLAUDE_CODE_OAUTH_TOKEN',
        'CLAUDE_CODE_DISABLE_AUTO_MEMORY',
        'DISABLE_AUTOUPDATER',
    }


# --- A7 (M5): the API's token (clients R13, D14) ---

OTHER_TOKEN = 'other-token-' + 'y' * 32  # the tests' own
API_COMMANDS = [  # every command that calls the API (R13), `replay` included
    ('tasks',),
    ('show', 'abcd'),
    ('submit', 'runtime', 'hi'),
    ('follow', 'abcd'),
    ('reply', 'abcd', 'go on'),
    ('approve', 'abcd'),
    ('reject', 'abcd'),
    ('cancel', 'abcd'),
    ('queues',),
    ('replay', 'abcd'),
]


async def srt_looking_up(
    fake: FakeApi, *argv: str, env: dict[str, str], checkout: Any, call: Any = None
) -> tuple[int, str, str]:
    """`srt` as it runs, finding the token itself (D14) in `env` or `checkout`'s docker/.env, its requests on the fake
    API's transport."""
    out, err = io.StringIO(), io.StringIO()

    async def no_sleep(seconds: float) -> None:
        await asyncio.sleep(0)

    command = cli.run(
        list(argv),
        out=out,
        err=err,
        stdin=io.StringIO(''),
        sleep=no_sleep,
        reconnect_s=0,
        call=call,
        env=env,
        checkout=checkout,
        transport=httpx.MockTransport(fake.handler),
    )
    code = await asyncio.wait_for(command, COMMAND_TIMEOUT_S)
    return code, out.getvalue(), err.getvalue()


def docker_env(checkout: Any, text: str) -> None:
    (checkout / 'docker').mkdir(exist_ok=True)
    (checkout / 'docker' / '.env').write_text(text)


async def no_host_version() -> str:
    return '2.1.317'


async def test_every_request_carries_the_token(
    fake: FakeApi, router: Any, monkeypatch: pytest.MonkeyPatch, tmp_path: Any
) -> None:
    """A7, R13: every request of every command, the event streams' and `srt replay`'s included, carries
    `Authorization: Bearer <token>`, found in the checkout's docker/.env."""
    from shibui_runtime.factory.client import replay

    monkeypatch.setattr(replay, 'claude_version', no_host_version)
    docker_env(tmp_path, f'FACTORY_RABBITMQ_PASSWORD=abc\nFACTORY_API_TOKEN={API_TOKEN}\n')
    fake.streams = [sse(('state', task('done')))] * 3
    fake.details = [task('done')]
    for argv in [*API_COMMANDS, ('submit', 'runtime', 'hi', '--follow')]:
        code, _, err = await srt_looking_up(fake, *argv, env={}, checkout=tmp_path, call=stub_call(router))
        assert code == 0, (argv, err)
    paths = {path.split('?')[0] for _, path, _ in fake.requests}
    assert {'/tasks', f'/tasks/{TASK}', f'/tasks/{TASK}/events', f'/tasks/{TASK}/decisions', '/queues'} <= paths
    assert fake.authorizations
    assert set(fake.authorizations) == {f'Bearer {API_TOKEN}'}


async def test_the_token_comes_from_the_environment_or_the_checkouts_docker_env(fake: FakeApi, tmp_path: Any) -> None:
    """A7, D14: FACTORY_API_TOKEN when it is set and not empty, else its line in the checkout's docker/.env, read by
    envfile.parse_env; the file's other variables are ignored."""
    assert (await srt_looking_up(fake, 'tasks', env={'FACTORY_API_TOKEN': API_TOKEN}, checkout=tmp_path))[0] == 0
    docker_env(tmp_path, f'# the factory\nFACTORY_RABBITMQ_PASSWORD=abc\nFACTORY_API_TOKEN="{API_TOKEN}"\n')
    assert (await srt_looking_up(fake, 'tasks', env={}, checkout=tmp_path))[0] == 0
    assert (await srt_looking_up(fake, 'tasks', env={'FACTORY_API_TOKEN': ''}, checkout=tmp_path))[0] == 0
    assert fake.authorizations == [f'Bearer {API_TOKEN}'] * 3
    code, out, err = await srt_looking_up(fake, 'tasks', env={'FACTORY_API_TOKEN': OTHER_TOKEN}, checkout=tmp_path)
    assert (code, out, err) == (1, '', 'srt: the API refused the token (FACTORY_API_TOKEN)\n')  # the variable wins
    assert fake.authorizations[-1] == f'Bearer {OTHER_TOKEN}'


@pytest.mark.parametrize('argv', API_COMMANDS, ids=[argv[0] for argv in API_COMMANDS])
async def test_without_a_token_each_api_command_exits_2_before_any_request(
    fake: FakeApi, tmp_path: Any, argv: tuple[str, ...]
) -> None:
    """A7, R13, R4: neither the variable nor a line in docker/.env (none, no line, an empty value, a directory in its
    place): exit 2 with R13's message, and no request."""
    for n, text in enumerate([None, 'FACTORY_RABBITMQ_PASSWORD=abc\n', 'FACTORY_API_TOKEN=\n', 'directory']):
        checkout = tmp_path / str(n)
        checkout.mkdir()
        if text == 'directory':
            (checkout / 'docker' / '.env').mkdir(parents=True)
        elif text is not None:
            docker_env(checkout, text)
        code, out, err = await srt_looking_up(fake, *argv, env={'FACTORY_API_TOKEN': ''}, checkout=checkout)
        assert (code, out, err) == (2, '', 'srt: FACTORY_API_TOKEN is neither set nor in docker/.env\n'), text
    assert fake.requests == []


async def test_session_pull_needs_no_token(fake: FakeApi, monkeypatch: pytest.MonkeyPatch, tmp_path: Any) -> None:
    """A7, R13: `srt session pull` doesn't call the API, so it runs without the token."""
    from shibui_runtime.factory import storage
    from tests.factory_fakes import FakeS3

    s3 = FakeS3({c.session_key(SESSION): b'{"type":"user"}\n'})
    monkeypatch.setattr(storage, 's3_client', lambda region, profile=None: s3)
    monkeypatch.setenv('HOME', str(tmp_path))
    argv = ('session', 'pull', str(SESSION), 'runtime', '--bucket', 'shibui-factory-dev')
    code, out, _ = await srt_looking_up(fake, *argv, env={}, checkout=tmp_path)
    assert code == 0
    assert f'claude -r {SESSION}' in out
    assert fake.requests == []


def test_srt_tui_looks_for_the_token_before_textual_starts(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Any, capsys: pytest.CaptureFixture[str]
) -> None:
    """A7, R13: `srt tui` without a token exits 2 with R13's message and starts nothing; with one, the TUI gets it."""
    from shibui_runtime.factory.client import checkout
    from shibui_runtime.factory.client.tui import app as tui_app

    started: list[dict[str, Any]] = []

    def run_tui(url: str | None = None, history_file: Any = None, *, token: str) -> int:
        started.append({'url': url, 'token': token})
        return 0

    monkeypatch.setattr(tui_app, 'run_tui', run_tui)
    monkeypatch.setattr(checkout, 'CHECKOUT', tmp_path)
    monkeypatch.delenv('FACTORY_API_TOKEN', raising=False)
    assert cli.main(['tui']) == 2
    assert capsys.readouterr().err == 'srt: FACTORY_API_TOKEN is neither set nor in docker/.env\n'
    assert started == []
    docker_env(tmp_path, f'FACTORY_API_TOKEN={API_TOKEN}\n')
    assert cli.main(['--api-url', 'http://api.test', 'tui']) == 0
    assert started == [{'url': 'http://api.test', 'token': API_TOKEN}]
    assert API_TOKEN not in capsys.readouterr().out


@pytest.mark.parametrize('argv', API_COMMANDS, ids=[argv[0] for argv in API_COMMANDS])
async def test_a_401_exits_1_with_r13s_message(
    fake: FakeApi, router: Any, monkeypatch: pytest.MonkeyPatch, argv: tuple[str, ...]
) -> None:
    """A7, R13, R4: the API's 401 ends every command with exit 1 and R13's message; the token is in no output."""
    from shibui_runtime.factory.client import replay

    monkeypatch.setattr(replay, 'claude_version', no_host_version)
    fake.token = OTHER_TOKEN  # the API takes another token than srt's
    code, out, err = await srt(fake, *argv, call=stub_call(router))
    assert (code, out, err) == (1, '', 'srt: the API refused the token (FACTORY_API_TOKEN)\n')
    assert len(fake.requests) == 1  # nothing retried


async def test_follow_ends_at_a_401_on_its_first_open(fake: FakeApi) -> None:
    """A7, R13: a 401 at the stream's first open exits 1, with no second connection."""
    fake.streams = [401, sse(('state', task('done')))]
    code, _, err = await srt(fake, 'follow', str(TASK))
    assert (code, err) == (1, 'srt: the API refused the token (FACTORY_API_TOKEN)\n')
    assert [path for _, path, _ in fake.requests] == [f'/tasks/{TASK}/events']


async def test_follow_ends_at_a_401_after_its_stream_had_opened(fake: FakeApi) -> None:
    """A7, R13: once the stream had opened, a 401 at its reconnect ends the command with exit 1 and doesn't open it
    again, unlike a drop or a 5xx (R2)."""
    fake.streams = [
        (sse(('state', task()), delta('one', 0)), httpx.ReadError('reset')),  # dropped mid-stream
        503,
        401,
        sse(('state', task('done'))),
    ]
    code, out, err = await srt(fake, 'follow', str(TASK))
    assert (code, err) == (1, 'srt: the API refused the token (FACTORY_API_TOKEN)\n')
    assert out.count('[disconnected]') == 2
    assert len([path for _, path, _ in fake.requests if path.endswith('/events')]) == 3


async def test_reply_follow_ends_at_a_401_while_it_waits(fake: FakeApi) -> None:
    """A7, R13: `reply --follow`'s wait for its message's `taken_at` ends at a 401 with exit 1, asking no more."""

    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == 'GET':
            fake.token = OTHER_TOKEN
        return fake.handler(request)

    out, err = io.StringIO(), io.StringIO()
    api = ApiClient('http://api', token=API_TOKEN, transport=httpx.MockTransport(handler))
    code = await asyncio.wait_for(
        cli.run(['reply', str(TASK), 'go on', '--follow'], api=api, out=out, err=err, reconnect_s=0),
        COMMAND_TIMEOUT_S,
    )
    await api.close()
    assert (code, err.getvalue()) == (1, 'srt: the API refused the token (FACTORY_API_TOKEN)\n')
    assert [(method, path) for method, path, _ in fake.requests] == [
        ('POST', f'/tasks/{TASK}/messages'),
        ('GET', f'/tasks/{TASK}'),
    ]


# --- A8 (M5): D15, a stream that goes silent ---


async def follow_on_a_socket(stream: SilentStream) -> tuple[int, str, str]:
    """`srt follow` on `stream`, served on a socket: httpx's mock transport enforces no timeout."""
    out, err = io.StringIO(), io.StringIO()
    async with serve(stream) as base:
        api = ApiClient(base, token=API_TOKEN)
        try:
            command = cli.run(['follow', str(TASK)], api=api, out=out, err=err, reconnect_s=0)
            code = await asyncio.wait_for(command, COMMAND_TIMEOUT_S)
        finally:
            await api.close()
    return code, out.getvalue(), err.getvalue()


async def test_follow_opens_a_silent_stream_again(monkeypatch: pytest.MonkeyPatch) -> None:
    """A8, D15, R2."""
    # small, with room for the first answer, whose headers the read timeout bounds too (D15)
    monkeypatch.setattr(client_api, 'EVENTS_READ_TIMEOUT_S', 1.0)
    stream = SilentStream(sse(('state', task())).encode(), sse(('state', task('done', status_seq=5))).encode())
    code, out, err = await follow_on_a_socket(stream)
    assert (code, err) == (0, '')
    assert out.count('[state]') == 2
    disconnected = [line for line in out.splitlines() if line.startswith('[disconnected]')]
    assert len(disconnected) == 1
    assert f'the stream of task {TASK} dropped: ReadTimeout' in disconnected[0]
    assert stream.requests == 2


async def test_follow_exits_3_when_the_streams_headers_do_not_come(monkeypatch: pytest.MonkeyPatch) -> None:
    """A8, D15's wait for headers, R2, R4."""
    monkeypatch.setattr(client_api, 'EVENTS_READ_TIMEOUT_S', 0.2)
    stream = SilentStream(None, sse(('state', task('done'))).encode())
    code, out, err = await follow_on_a_socket(stream)
    assert code == 3
    assert err.startswith(f'srt: the stream of task {TASK} dropped: ReadTimeout')
    assert (out, stream.requests) == ('', 1)


async def test_only_the_event_stream_has_d15s_read_timeout() -> None:
    """A8, D15."""
    seen: dict[str, Any] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen[request.url.path] = request.extensions['timeout']
        if request.url.path.endswith('/events'):
            return httpx.Response(200, text=sse(('state', task('done'))), headers={'content-type': 'text/event-stream'})
        return httpx.Response(200, json=[])

    api = ApiClient('http://api', token=API_TOKEN, transport=httpx.MockTransport(handler))
    try:
        await api.tasks()
        assert [name async for name, _ in api.events(TASK)] == ['state']
    finally:
        await api.close()
    assert seen == {
        '/tasks': {'connect': 30, 'read': 60, 'write': 30, 'pool': 30},
        f'/tasks/{TASK}/events': {'connect': 30, 'read': 45.0, 'write': 30, 'pool': 30},
    }
