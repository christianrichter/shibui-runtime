"""`srt` (docs/specs/clients.md A1, A2, A5): each command's requests, output and exit code, against the shared fake
API (tests/factory_client_api.py); `srt replay` with a stub `claude` (tests/factory_router.py); `srt show`'s lines
(R2, R5, D13)."""

from __future__ import annotations

import asyncio
import base64
import contextlib
import io
import json
import os
from collections.abc import AsyncIterator
from collections.abc import Callable
from datetime import UTC
from datetime import datetime
from datetime import timedelta
from pathlib import Path
from typing import Any
from typing import get_args
from uuid import UUID
from uuid import uuid4

import httpx
import pytest

from shibui_runtime.factory import api_client as client_api
from shibui_runtime.factory import contracts as c
from shibui_runtime.factory.api_client import ApiClient
from shibui_runtime.factory.api_client import ApiError
from shibui_runtime.factory.api_client import ApiTokenError
from shibui_runtime.factory.api_client import ApiUnavailableError
from shibui_runtime.factory.api_models import JobView
from shibui_runtime.factory.api_models import TaskDetail
from shibui_runtime.factory.client import cli
from shibui_runtime.factory.client.follow import EXIT_BY_STATE
from shibui_runtime.factory.client.follow import Notice
from shibui_runtime.factory.client.follow import stream
from shibui_runtime.factory.client.show import clock
from shibui_runtime.factory.client.show import show_entries
from shibui_runtime.factory.client.show import show_lines
from tests.factory_client_api import FakeApi
from tests.factory_client_api import Script
from tests.factory_client_api import StreamsOnASocket
from tests.factory_client_api import sse
from tests.factory_http import API_TOKEN
from tests.factory_http import AUTH
from tests.factory_http import SilentStream
from tests.factory_http import serve

NOW = datetime.now(UTC)
TASK = UUID('abcd1234-0000-4000-8000-000000000001')
JOB = UUID('1234abcd-0000-4000-8000-000000000002')
SESSION = UUID('5e551011-0000-4000-8000-000000000003')
COMMAND_TIMEOUT_S = 10.0
ROOT = Path(__file__).resolve().parents[1]  # the checkout, whose playbooks/ `srt replay` reads by default (R12)
QUEUES = {
    'queues': [
        {'name': c.jobs_queue(), 'exists': True, 'messages_ready': 2, 'messages_unacknowledged': 0, 'consumers': 0},
        {
            'name': c.DEAD_LETTER_QUEUE,
            'exists': False,
            'messages_ready': 0,
            'messages_unacknowledged': 0,
            'consumers': 0,
        },
    ]
}


def task(state: str = 'running', **fields: Any) -> dict[str, Any]:
    """A timeline as the API gives it (api R8), through `TaskDetail`."""
    values = {
        'id': str(TASK),
        'repo': 'runtime',
        'ref': 'master',
        'playbook': 'question',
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
        'spec': None,
        'jobs': [],
        'messages': [],
        'decisions': [],
    }
    values.update(fields)
    return TaskDetail.model_validate(values).model_dump(mode='json')


def job(state: str = 'running', **fields: Any) -> dict[str, Any]:
    """A job of the timeline, through `JobView`."""
    values = {
        'id': str(JOB),
        'kind': 'claude',
        'template': None,
        'params': {},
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
    }
    values.update(fields)
    return JobView.model_validate(values).model_dump(mode='json')


def message(kind: str = 'prompt', text: str = 'Read it.', **fields: Any) -> dict[str, Any]:
    """A message of the timeline, in `MessageView`'s shape."""
    values = {
        'id': str(uuid4()),
        'kind': kind,
        'text': text,
        'approved': None,
        'source': 'api',
        'job_id': None,
        'refused': False,
        'created_at': NOW.isoformat(),
        'taken_at': None,
        'approves_job_id': None,
    }
    values.update(fields)
    return values


def status(state: str, seq: int, **fields: Any) -> tuple[str, str]:
    event = c.TaskStatus(task_id=TASK, seq=seq, sent_at=NOW, state=state, **fields)  # type: ignore[arg-type]
    return 'task_status', event.model_dump_json()


def delta(text: str, seq: int, kind: str = 'text') -> tuple[str, str]:
    model = c.TextDelta if kind == 'text' else c.ThinkingDelta
    return kind, model(task_id=TASK, job_id=JOB, attempt=1, seq=seq, sent_at=NOW, text=text).model_dump_json()


async def srt(
    fake: FakeApi,
    *argv: str,
    stdin: str = '',
    sleep: Callable[..., Any] | None = None,
    call: Any = None,
    reconnect_s: float = 0,
    handler: Callable[[httpx.Request], httpx.Response] | None = None,
) -> tuple[int, str, str]:
    """`srt` on the shared fake API, or on `handler`, which wraps it."""
    out, err = io.StringIO(), io.StringIO()

    async def no_sleep(seconds: float) -> None:
        await asyncio.sleep(0)  # yields, so a loop that never ends meets COMMAND_TIMEOUT_S

    api = ApiClient('http://api', token=API_TOKEN, transport=httpx.MockTransport(handler or fake))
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
def fake(fake_api: FakeApi) -> FakeApi:
    """The shared fake API (its teardown checks every write's body), with srt's task, its timeline and the queues."""
    fake_api.tasks = [task()]
    fake_api.details[TASK] = task()
    fake_api.queues = QUEUES
    fake_api.created = TASK
    return fake_api


# --- The shared fake API (clients' Acceptance): every write's body parsed with the API's request model ---


@pytest.mark.parametrize(
    ('path', 'body'),
    [
        ('/tasks', {'prompt': 'p', 'source': 'api'}),  # NewTask without its repo
        (f'/tasks/{TASK}/messages', {'source': 'api'}),  # NewMessage without its text
        (f'/tasks/{TASK}/approvals', {'text': 'x'}),  # NewApproval without `approved`
        (f'/tasks/{TASK}/messages', {'text': 'x', 'note': 'extra'}),  # extra='forbid'
        (f'/tasks/{TASK}/approvals', {'approved': True, 'note': 'extra'}),
        (f'/tasks/{TASK}/cancel', {'reason': 'x', 'note': 'extra'}),
        (f'/tasks/{TASK}/cancel', {'reason': 'x', 'source': 'elsewhere'}),  # NewCancel requires nothing: a bad value
    ],
)
async def test_the_shared_fake_refuses_a_body_its_model_refuses(fake: FakeApi, path: str, body: dict[str, Any]) -> None:
    """A body that fails its request model is answered 422 with the model's errors, as the API answers it, and fails
    the test at teardown (`check`) unless the test clears the record, as this one does."""
    async with httpx.AsyncClient(base_url='http://api', transport=httpx.MockTransport(fake), headers=AUTH) as http:
        response = await http.post(path, json=body)
    assert response.status_code == 422
    assert all(error['loc'][0] == 'body' for error in response.json()['detail'])
    assert fake.refused_bodies == [('POST', path, body, response.json()['detail'])]
    with pytest.raises(AssertionError, match='bodies the API would refuse with 422'):
        fake.check()
    fake.refused_bodies.clear()


async def test_the_shared_fake_ignores_an_extra_field_of_a_new_task(fake: FakeApi) -> None:
    """NewTask is extra='ignore', as the API is (a job spec of M1 serves as a template, api D11)."""
    async with httpx.AsyncClient(base_url='http://api', transport=httpx.MockTransport(fake), headers=AUTH) as http:
        response = await http.post('/tasks', json={'repo': 'runtime', 'prompt': 'p', 'note': 'extra'})
    assert (response.status_code, response.json()) == (201, {'id': str(TASK)})
    assert fake.refused_bodies == []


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


async def test_tasks_shows_the_age_floored(fake: FakeApi) -> None:
    """R2, R5: `srt tasks` shows the TUI's age (show.age_str): `just now` under a minute, then whole minutes,
    floored, in the same 8 columns."""
    now = datetime.now(UTC)
    fake.tasks = [
        task(created_at=(now - timedelta(seconds=30)).isoformat()),
        task(id=str(uuid4()), created_at=(now - timedelta(seconds=90)).isoformat()),
    ]
    code, out, _ = await srt(fake, 'tasks')
    assert code == 0
    assert [line[31:43] for line in out.splitlines()] == ['  just now  ', '    1m ago  ']


def test_exit_by_state_names_every_final_state() -> None:
    """D7, R4: a code for every task state but `running`."""
    assert EXIT_BY_STATE == {'done': 0, 'failed': 5, 'cancelled': 6, 'waiting': 7}
    assert set(EXIT_BY_STATE) == set(get_args(c.TaskState)) - {'running'}


async def test_show_labels_both_sessions(fake: FakeApi) -> None:
    fake.details[TASK] = [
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
            messages=[message('prompt', 'Read it.', job_id=str(JOB))],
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
    fake.details[TASK] = [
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
            {'repo': 'web-app', 'prompt': 'old', 'result_schema': {'type': 'object'}, 'limits': {'timeout_s': 60}}
        )
    )
    code, _, _ = await srt(fake, 'submit', '--template', str(template))
    assert code == 0
    assert (fake.posted()[0][1]['repo'], fake.posted()[0][1]['playbook']) == ('web-app', 'job')  # D10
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
    fake.refuse['POST', f'/tasks/{TASK}/messages'] = (409, 'a job of task abcd1234 is queued or running')
    code, _, err = await srt(fake, 'reply', str(TASK), 'go on')
    assert code == 1
    assert 'a job of task abcd1234 is queued or running' in err
    fake.refuse = {('POST', '/tasks'): (422, 'repo elsewhere is not one the worker knows')}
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


TEN_MINUTES = {'connect': 600.0, 'read': 600.0, 'write': 600.0, 'pool': 600.0}


async def test_attach_sends_the_files_with_ten_minute_timeouts(fake: FakeApi, tmp_path: Any) -> None:
    """inputs A5, R16."""
    (tmp_path / 'shot.png').write_bytes(b'\x89PNG\r\n')
    (tmp_path / 'sub').mkdir()
    (tmp_path / 'sub' / 'run.log').write_bytes(b'the code word\n')
    timeouts: list[tuple[str, str, dict[str, Any]]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        timeouts.append((request.method, request.url.path, request.extensions['timeout']))
        return fake(request)

    shot, log = str(tmp_path / 'shot.png'), str(tmp_path / 'sub' / 'run.log')
    code, _, _ = await srt(fake, 'submit', 'runtime', 'What is it?', '--attach', shot, '--attach', log, handler=handler)
    assert code == 0
    code, _, _ = await srt(fake, 'reply', 'abcd', 'And this?', '--attach', log, handler=handler)
    assert code == 0
    code, _, _ = await srt(fake, 'reply', str(TASK), 'Without.', handler=handler)
    assert code == 0
    files = [
        {'name': 'shot.png', 'content': base64.b64encode(b'\x89PNG\r\n').decode()},
        {'name': 'run.log', 'content': base64.b64encode(b'the code word\n').decode()},
    ]
    assert fake.posted() == [
        ('/tasks', {'repo': 'runtime', 'prompt': 'What is it?', 'source': 'api', 'files': files}),
        (f'/tasks/{TASK}/messages', {'text': 'And this?', 'source': 'api', 'files': files[1:]}),
        (f'/tasks/{TASK}/messages', {'text': 'Without.', 'source': 'api'}),
    ]
    default = {'connect': 30.0, 'read': 60.0, 'write': 30.0, 'pool': 30.0}
    assert [(m, p, t) for m, p, t in timeouts] == [
        ('POST', '/tasks', TEN_MINUTES),
        ('GET', '/tasks', default),  # the prefix's lookup
        ('POST', f'/tasks/{TASK}/messages', TEN_MINUTES),
        ('POST', f'/tasks/{TASK}/messages', default),
    ]


@pytest.mark.parametrize('command', [('submit', 'runtime', 'hi'), ('reply', 'abcd', 'hi')], ids=['submit', 'reply'])
async def test_an_unreadable_attachment_is_a_usage_error(
    fake: FakeApi, tmp_path: Any, command: tuple[str, ...]
) -> None:
    """inputs A5, R16: a missing file and a directory."""
    for path in (tmp_path / 'missing.png', tmp_path):
        code, _, err = await srt(fake, *command, '--attach', str(path))
        assert code == 2
        assert err.startswith(f'srt: --attach {path}: ')
    assert fake.requests == []


async def test_show_lists_each_messages_inputs(fake: FakeApi) -> None:
    """inputs A5, R17."""
    files = [{'name': 'a.pdf', 'bytes': 1200, 'sha256': 'a' * 64}, {'name': 'shot.png', 'bytes': 7, 'sha256': 'b' * 64}]
    fake.details[TASK] = task(messages=[message('prompt', 'Look.', inputs=files), message('reply', 'And?')])
    code, out, _ = await srt(fake, 'show', str(TASK))
    assert code == 0
    lines = out.splitlines()
    start = lines.index(next(line for line in lines if line.startswith('prompt from api')))
    assert lines[start + 1 : start + 4] == ['  Look.', '  input a.pdf (1200 bytes)', '  input shot.png (7 bytes)']
    assert lines[start + 4].startswith('reply from api')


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
    fake.refuse['GET', f'/tasks/{TASK}'] = (500, 'Internal Server Error')
    code, _, err = await srt(fake, 'show', str(TASK))
    assert code == 3
    assert 'the API answered 500: Internal Server Error' in err
    fake.refuse = {('GET', '/queues'): (503, 'the management API does not answer')}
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


async def test_the_writes_send_a_request_id_only_when_given(fake: FakeApi) -> None:
    """api R25 (linear R10): each of the four writes sends `request_id` when given, as text, and nothing when not, as
    `srt` and the TUI call them."""
    api = ApiClient('http://api', token=API_TOKEN, transport=httpx.MockTransport(fake))
    request_id = uuid4()
    try:
        for given in (None, request_id):
            await api.submit({'repo': 'runtime', 'prompt': 'x'}, request_id=given)
            await api.reply(TASK, 'x', request_id=given)
            await api.approve(TASK, True, request_id=given)
            await api.cancel(TASK, 'x', request_id=given)
    finally:
        await api.close()
    sent = [body for _, body in fake.posted()]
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


async def test_submit_carries_linear_issue_and_source(fake: FakeApi) -> None:
    """linear R21, D13: the adapter puts `linear_issue` into `submit`'s dict; the client adds its `source`."""
    api = ApiClient('http://api', token=API_TOKEN, source='linear', transport=httpx.MockTransport(fake))
    request = {'playbook': 'software-change', 'repo': 'runtime', 'ref': 'master', 'prompt': 'p', 'linear_issue': 'X-1'}
    try:
        assert await api.submit(request) == TASK
    finally:
        await api.close()
    assert fake.sent('POST', '/tasks') == [request | {'source': 'linear'}]


async def test_session_pull_needs_a_bucket(fake: FakeApi, monkeypatch: pytest.MonkeyPatch) -> None:
    code, _, err = await srt(fake, 'session', 'pull', str(SESSION), 'runtime', '--bucket', '')
    assert code == 2
    assert 'no bucket' in err


PULL_BUCKET = 'factory-test'
PULL_ENV = {'FACTORY_WORK_ROOT': '/home/dev/work', 'FACTORY_AWS_PROFILE': 'dev'}
PULL_DIR = '-home-dev-work-runtime'


def pulling(monkeypatch: pytest.MonkeyPatch, tmp_path: Any, s3: Any) -> list[str | None]:
    """`session pull`'s S3 client is `s3`, its HOME `tmp_path`; the list gets the profile of each client built."""
    from shibui_runtime.factory import storage

    profiles: list[str | None] = []

    def client(region: str, profile: str | None = None) -> Any:
        profiles.append(profile)
        return s3

    monkeypatch.setattr(storage, 's3_client', client)
    monkeypatch.setenv('HOME', str(tmp_path))
    return profiles


async def test_session_pull(fake: FakeApi, monkeypatch: pytest.MonkeyPatch, tmp_path: Any) -> None:
    """R2, D2, D14: the settings from the environment."""
    from tests.factory_fakes import FakeS3

    profiles = pulling(monkeypatch, tmp_path, FakeS3({c.session_key(SESSION): b'{"type":"user"}\n'}))
    argv = ('session', 'pull', str(SESSION), 'runtime', '--bucket', PULL_BUCKET)
    code, out, _ = await srt_looking_up(fake, *argv, env=PULL_ENV, checkout=tmp_path)
    assert code == 0
    assert profiles == ['dev']  # clients D2
    path = tmp_path / '.claude' / 'projects' / PULL_DIR / f'{SESSION}.jsonl'
    assert path.read_text() == '{"type":"user"}\n'
    assert out.endswith(f'open it with: cd /home/dev/work/runtime && claude -r {SESSION}\n')


@pytest.mark.parametrize(
    ('env', 'file', 'argv', 'root', 'profile'),
    [
        ({}, 'FACTORY_WORK_ROOT=/srv/checkouts\nFACTORY_AWS_PROFILE=dev\n', (), '/srv/checkouts', 'dev'),
        (PULL_ENV, 'FACTORY_WORK_ROOT=/srv/checkouts\nFACTORY_AWS_PROFILE=other\n', (), '/home/dev/work', 'dev'),
        (
            {'FACTORY_WORK_ROOT': '', 'FACTORY_AWS_PROFILE': ''},
            'FACTORY_WORK_ROOT=/srv/checkouts\nFACTORY_AWS_PROFILE=dev\n',
            (),
            '/srv/checkouts',
            'dev',
        ),
        (PULL_ENV, 'FACTORY_AWS_PROFILE=other\n', ('--profile', 'given'), '/home/dev/work', 'given'),
        (
            {'FACTORY_WORK_ROOT': '/home/dev/work', 'FACTORY_AWS_PROFILE': ''},
            'FACTORY_AWS_PROFILE=\n',
            (),
            '/home/dev/work',
            None,
        ),
    ],
    ids=['docker-env', 'environment-first', 'empty-is-unset', 'profile-flag-overrides', 'no-profile'],
)
async def test_session_pull_finds_its_settings(
    fake: FakeApi,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Any,
    env: dict[str, str],
    file: str,
    argv: tuple[str, ...],
    root: str,
    profile: str | None,
) -> None:
    """R2, D2, D14: the file alone, the environment with the file, empty variables, `--profile`, no profile."""
    from tests.factory_fakes import FakeS3

    profiles = pulling(monkeypatch, tmp_path, FakeS3({c.session_key(SESSION): b'{"type":"user"}\n'}))
    checkout = tmp_path / 'checkout'
    checkout.mkdir()
    docker_env(checkout, file)
    pull = ('session', 'pull', str(SESSION), 'runtime', '--bucket', PULL_BUCKET, *argv)
    code, out, err = await srt_looking_up(fake, *pull, env=env, checkout=checkout)
    assert (code, err) == (0, '')
    assert profiles == [profile]
    path = tmp_path / '.claude' / 'projects' / c.project_dir_name(f'{root}/runtime') / f'{SESSION}.jsonl'
    assert path.read_text() == '{"type":"user"}\n'
    assert out.endswith(f'open it with: cd {root}/runtime && claude -r {SESSION}\n')


async def test_session_pull_without_a_work_root_exits_2_before_any_s3_call(
    fake: FakeApi, monkeypatch: pytest.MonkeyPatch, tmp_path: Any
) -> None:
    """R2, R4, D14: FACTORY_WORK_ROOT empty, and docker/.env missing, without its line, with an empty value, or a
    directory."""
    from tests.factory_fakes import FakeS3

    profiles = pulling(monkeypatch, tmp_path, FakeS3())
    argv = ('session', 'pull', str(SESSION), 'runtime', '--bucket', PULL_BUCKET)
    for n, text in enumerate([None, 'FACTORY_AWS_PROFILE=dev\n', 'FACTORY_WORK_ROOT=\n', 'directory']):
        checkout = tmp_path / str(n)
        checkout.mkdir()
        if text == 'directory':
            (checkout / 'docker' / '.env').mkdir(parents=True)
        elif text is not None:
            docker_env(checkout, text)
        result = await srt_looking_up(fake, *argv, env={'FACTORY_WORK_ROOT': ''}, checkout=checkout)
        message = (
            "srt: FACTORY_WORK_ROOT is neither set nor in docker/.env (the directory that holds the host's checkouts)\n"
        )
        assert result == (2, '', message), text
    assert profiles == []
    assert fake.requests == []


async def failed_pull(
    fake: FakeApi,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Any,
    s3: Any = None,
    error: Exception | None = None,
    env: dict[str, str] = PULL_ENV,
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
    argv = ('session', 'pull', str(SESSION), 'runtime', '--bucket', PULL_BUCKET)
    code, out, err = await srt_looking_up(fake, *argv, env=env, checkout=tmp_path)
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
    assert 'the AWS profile dev' in err
    assert s3.calls == [('head_bucket', PULL_BUCKET)]


async def test_session_pull_without_the_profile_exits_10(
    fake: FakeApi, monkeypatch: pytest.MonkeyPatch, tmp_path: Any
) -> None:
    """clients R4, D11: boto3.Session raises ProfileNotFound before any call."""
    from botocore.exceptions import ProfileNotFound

    code, err = await failed_pull(fake, monkeypatch, tmp_path, error=ProfileNotFound(profile='dev'))
    assert code == 10
    assert 'srt: the AWS profile dev: ' in err
    assert 'could not be found' in err


# R2, D2: the credentials a failure names, with FACTORY_AWS_PROFILE and without any profile
CREDENTIALS = [
    (PULL_ENV, 'the AWS profile dev'),
    ({'FACTORY_WORK_ROOT': '/home/dev/work'}, "AWS's default credentials"),
]


@pytest.mark.parametrize(('env', 'credentials'), CREDENTIALS, ids=['profile', 'default-credentials'])
async def test_session_pull_without_credentials_exits_10(
    fake: FakeApi, monkeypatch: pytest.MonkeyPatch, tmp_path: Any, env: dict[str, str], credentials: str
) -> None:
    """clients R4, D11, D2: no credentials, with a profile and without one. boto3 builds the client without them and
    finds out on the first call, the HeadBucket."""
    from botocore.exceptions import NoCredentialsError

    from tests.factory_fakes import FakeS3

    s3 = FakeS3({c.session_key(SESSION): b'{"type":"user"}\n'})

    def head_bucket(**kwargs: Any) -> dict:
        raise NoCredentialsError()

    s3.head_bucket = head_bucket  # type: ignore[method-assign]
    code, err = await failed_pull(fake, monkeypatch, tmp_path, s3=s3, env=env)
    assert code == 10
    assert 'Unable to locate credentials' in err
    assert err.endswith(f' ({credentials})\n')


@pytest.mark.parametrize(('env', 'credentials'), CREDENTIALS, ids=['profile', 'default-credentials'])
async def test_session_pull_with_failing_credentials_exits_10(
    fake: FakeApi, monkeypatch: pytest.MonkeyPatch, tmp_path: Any, env: dict[str, str], credentials: str
) -> None:
    """clients R4, D11 (a BotoCoreError other than ProfileNotFound while the client is built): a profile whose
    `credential_process` fails, which boto3 runs when it builds the client, raising CredentialRetrievalError."""
    from botocore.exceptions import CredentialRetrievalError

    error = CredentialRetrievalError(provider='custom-process', error_msg='the process exited 1')
    code, err = await failed_pull(fake, monkeypatch, tmp_path, error=error, env=env)
    assert code == 10
    assert f'srt: {credentials}: Error when retrieving credentials from custom-process' in err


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
    fake.events[TASK] = [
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
    fake.events[TASK] = [sse(('state', task()), ('tool_result', result.model_dump_json()), status('done', 2))]
    code, out, _ = await srt(fake, 'follow', 'abcd')
    assert code == 0
    assert '[tool_result #0] Bash a\\nb\\n' + 'x' * 296 in out.splitlines()


def every_item(task_id: UUID = TASK) -> list[Script]:
    """Successive connections of a task's stream that bring every kind of item (clients R2, R6): a `state` with a
    running job; thinking and text deltas, a `tool_use`, a `tool_result`, a result delta; a status event the `state`
    holds; a status gap and a job gap; an invalid event; `overflow`, after which the stream ends. Then a connection
    that drops mid-stream, the two broken `state`s (not JSON, no `state`), and last a `state` and the task's
    `waiting`, held open after it."""
    common = {'task_id': task_id, 'job_id': JOB, 'attempt': 1, 'sent_at': NOW}

    def text(seq: int, value: str, kind: str = 'text') -> tuple[str, Any]:
        model = c.TextDelta if kind == 'text' else c.ThinkingDelta
        return kind, model(seq=seq, text=value, **common)

    def status(seq: int, state: str, question: str | None = None) -> tuple[str, Any]:
        return 'task_status', c.TaskStatus(task_id=task_id, seq=seq, sent_at=NOW, state=state, question=question)  # type: ignore[arg-type]

    first = sse(
        ('state', task(id=str(task_id), jobs=[job()])),
        text(0, 'Let me ', 'thinking'),
        text(1, 'look.', 'thinking'),
        text(2, 'Found it'),
        ('tool_use', c.ToolUse(seq=3, name='Read', input_preview='{"file": "a"}', **common)),
        ('tool_result', c.ToolResult(seq=4, name='Read', is_error=False, preview='1\tx\n2\ty', **common)),
        ('result_delta', c.ResultDelta(seq=5, partial_json='{"answer": ', **common)),
        ('result_delta', c.ResultDelta(seq=6, partial_json='"x"}', **common)),
        status(1, 'running'),  # the state holds it (status_seq 2)
        ('job_status', c.JobStatus(task_id=task_id, seq=3, sent_at=NOW, job_id=JOB, attempt=1, state='finished')),
        text(9, 'after a gap'),
        ('text', 'not an event'),
        ('overflow', '{"reason": "10000 events behind"}'),
        text(10, 'not shown'),
    )

    async def held_open() -> AsyncIterator[bytes]:
        yield sse(('state', task(id=str(task_id), status_seq=4)), status(4, 'waiting', 'Which branch?'))
        await asyncio.Event().wait()

    return [
        first,
        (sse(('state', task(id=str(task_id), status_seq=4)), text(0, 'again')), httpx.ReadError('reset')),
        sse(('state', 'not json')),
        sse(('state', json.dumps({k: v for k, v in task(id=str(task_id)).items() if k != 'state'}))),
        held_open,
    ]


async def test_follow_prints_every_kind_of_item(fake: FakeApi) -> None:
    """R2, A2: `srt follow`'s whole output, exactly, for every kind of item a stream brings."""
    fake.events[TASK] = every_item()
    code, out, err = await srt(fake, 'follow', 'abcd')
    assert (code, err) == (7, '')
    lease = clock(job()['lease_until'])
    assert out.splitlines() == [
        '[state] task abcd1234 running (runtime@master), $0.0123, next status #2',
        f'  job 1234abcd attempt 1 running, worker w1, lease until {lease}',
        '[thinking] Let me look.',
        '[text] Found it',
        '[tool_use #3] Read {"file": "a"}',
        '[tool_result #4] Read 1\tx\\n2\ty',
        '[result_delta] {"answer": "x"}',
        '[gap] 1 status event(s) of task abcd1234 missed',
        '[job_status #3] job 1234abcd attempt 1: finished',
        '[gap] 2 event(s) of job 1234abcd attempt 1 missed',
        '[text] after a gap',
        '[invalid event] text: not an event',
        '[overflow] the stream fell too far behind and was closed',
        '[the stream ended] again in 0 s',
        '[state] task abcd1234 running (runtime@master), $0.0123, next status #4',
        '[text] again',
        f"[disconnected] the stream of task {TASK} dropped: ReadError('reset'); again in 0 s",
        "[error] JSONDecodeError('Expecting value: line 1 column 1 (char 0)'); again in 0 s",
        "[error] KeyError('state'); again in 0 s",
        '[state] task abcd1234 running (runtime@master), $0.0123, next status #4',
        '[task_status #4] waiting: Which branch?',
    ]


async def test_follow_ends_at_once_on_a_state_that_is_not_running(fake: FakeApi) -> None:
    fake.events[TASK] = [sse(('state', task('failed')))]
    assert (await srt(fake, 'follow', str(TASK)))[0] == 5


async def test_follow_names_a_gap_and_passes_over_what_the_state_holds(fake: FakeApi) -> None:
    fake.events[TASK] = [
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
    fake.events[TASK] = [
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
    fake.events[TASK] = [
        sse(('state', 'not json')),
        sse(('state', json.dumps({k: v for k, v in task().items() if k != 'state'}))),  # raw: no TaskDetail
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


# --- The one stream loop both clients read (follow.stream, R2, R6) ---


async def stream_items(fake: FakeApi, count: int, *, retry_unopened: bool = False) -> list[Any]:
    """The first `count` items of the task's stream on the fake API, without a pause between its connections: a
    notice as (kind, text), a `state` as ('state', its status_seq), an event as (its kind, its seq)."""

    async def no_sleep(seconds: float) -> None:
        await asyncio.sleep(0)

    api = ApiClient('http://api', token=API_TOKEN, transport=httpx.MockTransport(fake))
    seen: list[Any] = []
    try:
        items = stream(api, TASK, retry_unopened=retry_unopened, reconnect_s=0, sleep=no_sleep)
        async with contextlib.aclosing(items):
            async for item in items:
                if isinstance(item, Notice):
                    seen.append((item.kind, item.text))
                elif isinstance(item, dict):
                    seen.append(('state', item['status_seq']))
                else:
                    seen.append((item.kind, item.seq))
                if len(seen) == count:
                    break
    finally:
        await api.close()
    return seen


def job_status_event(seq: int) -> tuple[str, Any]:
    return 'job_status', c.JobStatus(task_id=TASK, seq=seq, sent_at=NOW, job_id=JOB, attempt=1, state='finished')


@pytest.mark.parametrize(
    ('scripts', 'expected'),
    [
        pytest.param(
            [sse(('state', task()), status('running', 1), delta('a', 0), delta('b', 3), job_status_event(3))],
            [
                ('state', 2),  # status #1 is in the state already: passed over
                ('text', 0),
                ('gap', '[gap] 2 event(s) of job 1234abcd attempt 1 missed'),
                ('text', 3),
                ('gap', '[gap] 1 status event(s) of task abcd1234 missed'),
                ('job_status', 3),
            ],
            id='gap',
        ),
        pytest.param(
            [sse(('state', task()), ('overflow', '{}'), delta('not read', 0)), sse(('state', task(status_seq=5)))],
            [
                ('state', 2),
                ('overflow', '[overflow] the stream fell too far behind and was closed'),
                ('ended', '[the stream ended] again in 0 s'),
                ('state', 5),
            ],
            id='overflow',
        ),
        pytest.param(
            [sse(('state', task()), ('text', '{"kind": "text"}'), delta('a', 0))],
            [('state', 2), ('invalid', '[invalid event] text: {"kind": "text"}'), ('text', 0)],
            id='invalid',
        ),
        pytest.param(
            [sse(('state', task())), sse(('state', task(status_seq=5)))],
            [('state', 2), ('ended', '[the stream ended] again in 0 s'), ('state', 5)],
            id='ended',
        ),
        pytest.param(
            [(sse(('state', task())), httpx.ReadError('reset')), 503, sse(('state', task(status_seq=5)))],
            [
                ('state', 2),
                ('disconnected', f"[disconnected] the stream of task {TASK} dropped: ReadError('reset'); again in 0 s"),
                ('disconnected', '[disconnected] the API answered 503: the database does not answer; again in 0 s'),
                ('state', 5),
            ],
            id='disconnected',
        ),
    ],
)
async def test_the_stream_names(fake: FakeApi, scripts: list[Script], expected: list[Any]) -> None:
    """R2, R6: a gap, a status event the state holds passed over, an invalid event, `overflow` (the stream opened
    again), a stream that ended, and a drop mid-stream or an answer of 500 or above once it had opened."""
    fake.events[TASK] = scripts
    assert await stream_items(fake, len(expected)) == expected


def without(field: str) -> str:
    return json.dumps({k: v for k, v in task().items() if k != field})


def with_a_job_without_its_attempt() -> str:
    state = task(jobs=[job()])
    del state['jobs'][0]['attempt']
    return json.dumps(state)


@pytest.mark.parametrize(
    ('data', 'error'),
    [
        ('not json', "JSONDecodeError('Expecting value: line 1 column 1 (char 0)')"),
        ('[1]', "TypeError('list indices must be integers or slices, not str')"),
        (without('state'), "KeyError('state')"),
        (without('status_seq'), "KeyError('status_seq')"),
        (json.dumps(task() | {'state': 'paused'}), 'ValueError("\'paused\' is not a task state")'),
        (with_a_job_without_its_attempt(), "KeyError('attempt')"),
    ],
    ids=['not-json', 'not-an-object', 'no-state', 'no-status-seq', 'not-a-task-state', 'no-summary'],
)
async def test_a_broken_state_ends_the_read_and_the_stream_opens_again(fake: FakeApi, data: str, error: str) -> None:
    """R2, R6: the same rule in both clients; nothing of the broken `state` is yielded."""
    fake.events[TASK] = [sse(('state', data), delta('not read', 0)), sse(('state', task(status_seq=5)))]
    assert await stream_items(fake, 2) == [('error', f'[error] {error}; again in 0 s'), ('state', 5)]


async def test_a_stream_that_never_opened_is_raised_or_opened_again(fake: FakeApi) -> None:
    """R2, R4, R6: `srt follow` (retry_unopened False) raises it, an API that doesn't answer or answers 500 or above;
    the TUI (True) names it and opens the stream again."""
    fake.down = True
    with pytest.raises(ApiUnavailableError, match='does not answer'):
        await stream_items(fake, 1)
    fake.down = False
    fake.events[TASK] = [503, sse(('state', task()))]
    with pytest.raises(ApiUnavailableError, match='the API answered 503'):
        await stream_items(fake, 1)
    fake.events[TASK] = [503, sse(('state', task()))]
    assert await stream_items(fake, 2, retry_unopened=True) == [
        ('disconnected', '[disconnected] the API answered 503: the database does not answer; again in 0 s'),
        ('state', 2),
    ]


@pytest.mark.parametrize(('status_code', 'error'), [(401, ApiTokenError), (404, ApiError)])
async def test_the_apis_refusal_is_raised_after_the_stream_opened(
    fake: FakeApi, status_code: int, error: type[Exception]
) -> None:
    """R2, R6, R13: a 401 or a 404 is never opened again, in either client."""
    fake.events[TASK] = [sse(('state', task())), status_code]
    with pytest.raises(error):
        await stream_items(fake, 3, retry_unopened=True)
    assert len(fake.sent('GET', f'/tasks/{TASK}/events')) == 2


async def test_another_exception_goes_up_unchanged(fake: FakeApi) -> None:
    """R6: the loop names only what it knows; the TUI ends that stream on anything else."""
    fake.events[TASK] = [(sse(('state', task())), RuntimeError('boom'))]
    with pytest.raises(RuntimeError, match='boom'):
        await stream_items(fake, 3, retry_unopened=True)


class ClosedConnections:
    """An ApiClient's `events` whose connections bring `items` and record when each one is closed."""

    def __init__(self, *items: tuple[str, str]) -> None:
        self.items = items
        self.closed = 0

    async def events(self, task_id: UUID) -> AsyncIterator[tuple[str, str]]:
        try:
            for item in self.items:
                yield item
            await asyncio.Event().wait()  # held open
        finally:
            self.closed += 1


@pytest.mark.parametrize(
    'first',
    [('state', 'not json'), ('overflow', '{}'), ('state', json.dumps(task()))],
    ids=['broken-state', 'overflow', 'consumer-leaves'],
)
async def test_each_connection_is_closed_when_its_read_ends(first: tuple[str, str]) -> None:
    """R2, A2."""
    api = ClosedConnections(first, ('text', 'not read'))
    items = stream(api, TASK, retry_unopened=True, reconnect_s=0)  # type: ignore[arg-type]
    async with contextlib.aclosing(items):
        item = await anext(items)
        if first[0] == 'overflow':
            item = await anext(items)  # after the overflow's own line
        assert api.closed == (0 if isinstance(item, dict) else 1)
    assert api.closed == 1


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
    fake.events[TASK] = [503]
    code, _, err = await srt(fake, 'follow', str(TASK))
    assert code == 3
    assert 'the API answered 503' in err


async def test_follow_opens_a_stream_again_after_a_drop_or_a_5xx(fake: FakeApi) -> None:
    """R2: once a stream was open, a drop mid-stream, a failed reconnect and an answer of 500 or above are opened
    again; the new `state` is printed."""
    fake.events[TASK] = [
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
    fake.events[TASK] = [sse(('state', task('done')), status('done', 2))] * 3
    calls = 0

    async def stop_after_two(seconds: float) -> None:
        nonlocal calls
        calls += 1
        if calls == 2:
            raise StopFollowingError

    out = io.StringIO()
    api = ApiClient('http://api', token=API_TOKEN, transport=httpx.MockTransport(fake))
    command = cli.run(['follow', 'abcd', '--forever'], api=api, out=out, sleep=stop_after_two, reconnect_s=0)
    with pytest.raises(StopFollowingError):
        await asyncio.wait_for(command, COMMAND_TIMEOUT_S)
    assert calls == 2
    assert out.getvalue().count('[state]') == 2
    assert out.getvalue().count('[task_status #2] done') == 2  # each state's next status is #2 (api R15)


async def test_submit_follow(fake: FakeApi) -> None:
    fake.events[TASK] = [sse(('state', task()), status('done', 2))]
    code, out, _ = await srt(fake, 'submit', 'runtime', 'hi', '--follow')
    assert code == 0
    assert out.startswith(f'{TASK}\n[state]')


def reply_detail(message_id: str, **fields: Any) -> dict[str, Any]:
    return task('done', messages=[message('reply', 'go on', id=message_id, **fields)])


def taken_at(detail: dict[str, Any]) -> str:
    """The `taken_at` of the timeline's message, as the API gives it."""
    return str(detail['messages'][0]['taken_at'])


async def test_reply_follow_waits_until_its_reply_is_taken_and_ignores_the_first_done(
    fake: FakeApi, monkeypatch: pytest.MonkeyPatch
) -> None:
    message_id = str(uuid4())
    fake.message_ids.append(UUID(message_id))
    # R2 (M3): a job alone doesn't do: the orchestrator records `taken_at` when it takes the reply (store R19)
    taken = taken_at(reply_detail(message_id, taken_at=NOW.isoformat()))
    fake.details[TASK] = [
        reply_detail(message_id),
        reply_detail(message_id, job_id=str(JOB)),
        reply_detail(message_id, taken_at=taken),
    ]
    fake.events[TASK] = [sse(('state', task('running')), delta('again', 0), status('done', 2))]
    code, out, _ = await srt(fake, 'reply', 'abcd', 'go on', '--follow')
    assert code == 0
    assert f'the reply was taken at {taken}' in out
    assert '[text] again' in out
    assert sum(1 for method, path, _ in fake.requests if method == 'GET' and path == f'/tasks/{TASK}') == 3


async def test_reply_follow_refused_exits_1(fake: FakeApi) -> None:
    message_id = str(uuid4())
    fake.message_ids.append(UUID(message_id))
    fake.details[TASK] = [reply_detail(message_id, refused=True)]
    code, out, _ = await srt(fake, 'reply', 'abcd', 'go on', '--follow')
    assert code == 1
    assert 'refused' in out


async def test_reply_follow_not_taken_after_180_seconds_exits_4(fake: FakeApi, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(cli, 'REPLY_WAIT_S', 0.05)
    message_id = str(uuid4())
    fake.message_ids.append(UUID(message_id))
    fake.details[TASK] = [reply_detail(message_id)]

    async def short_sleep(seconds: float) -> None:
        import asyncio

        await asyncio.sleep(0.01)

    code, out, _ = await srt(fake, 'reply', 'abcd', 'go on', '--follow', sleep=short_sleep)
    assert code == 4
    assert 'the reply was not taken after 0 s: it may still be' in out


async def test_reply_follow_asks_again_when_the_api_does_not_answer_while_it_waits(fake: FakeApi) -> None:
    """R2."""
    message_id = str(uuid4())
    fake.message_ids.append(UUID(message_id))
    dropped: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == f'/tasks/{TASK}' and not dropped:
            dropped.append(request.url.path)
            raise httpx.ConnectError('connection refused', request=request)
        return fake(request)

    taken = taken_at(reply_detail(message_id, taken_at=NOW.isoformat()))
    fake.details[TASK] = [reply_detail(message_id, taken_at=taken)]
    fake.events[TASK] = [sse(('state', task('running')), delta('again', 0), status('done', 2))]
    slept: list[float] = []

    async def sleep(seconds: float) -> None:
        slept.append(seconds)
        await asyncio.sleep(0)

    code, out, _ = await srt(fake, 'reply', 'abcd', 'go on', '--follow', sleep=sleep, reconnect_s=3, handler=handler)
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
    fake.details[TASK] = [
        task(
            'waiting',
            playbook='test-flow',
            phase='count',
            spec='## The task\nCount.',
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
    assert 'workspace' not in out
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
    fake.details[TASK] = [task('running', playbook='software-change', phase='shape', linear_issue='ENG-7')]
    code, out, _ = await srt(fake, 'show', 'abcd')
    assert code == 0
    assert '  playbook software-change, phase shape\n  linear issue ENG-7\n' in out
    outputs = []
    for fields in ({'linear_issue': None}, {}):
        fake.details[TASK] = [task('running', playbook='software-change', phase='shape', **fields)]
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

    return RouterCall(
        credential=('CLAUDE_CODE_OAUTH_TOKEN', 'oauth-secret'), onboarding=router.onboarding, claude=router.claude
    )


async def test_replay_the_same_decision_exits_0(fake: FakeApi, router: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    from shibui_runtime.factory.client import replay

    async def version() -> str:
        return '2.1.317'

    monkeypatch.setattr(replay, 'claude_version', version)
    output = {'action': 'ask_user', 'reason': 'r', 'question': 'Approve?', 'approve_job': str(JOB)}
    fake.decisions[TASK] = [stored('test-flow', replay_input(), output)]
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
    fake.decisions[TASK] = [stored('test-flow', replay_input(), output)]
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
    fake.decisions[TASK] = [stored('software-change', data, output)]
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
    fake.decisions[TASK] = [stored('test-flow', d, output) for d in (data, too_long, shrinks)]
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
    fake.decisions[TASK] = [stored('test-flow', d, output) for d in (whole, above)]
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


async def test_replay_puts_the_newest_results_router_fields_first(
    fake: FakeApi, router: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """R12, A5 (orchestrator D33, R41)."""
    import copy
    from pathlib import Path

    from shibui_runtime.factory.client import replay
    from shibui_runtime.factory.playbooks import load_playbooks

    async def version() -> str:
        return '2.1.316'

    monkeypatch.setattr(replay, 'claude_version', version)
    output = {'action': 'ask_user', 'reason': 'r', 'question': 'Which one?'}
    result = {'steps': [{'what': 'w'}], 'summary': 's' * 14_081, 'questions': ['Which one?']}  # jsonb's key order
    plan = {'id': str(JOB), 'template': 'plan', 'state': 'finished', 'reported_session': True}
    book = {'playbook': {'name': 'software-change'}}
    as_dict = replay_input([plan | {'result': result}]) | book
    as_text = replay_input([plan | {'result': json.dumps(result)[:5_000]}]) | book  # cut by orchestrator R31
    shape = {'id': str(uuid4()), 'template': 'shape', 'state': 'finished', 'created_at': '2026-11-20T09:00:00+00:00'}
    in_stint = replay_input([shape, plan | {'result': result, 'created_at': '2026-11-20T10:00:00+00:00'}]) | book
    in_stint['task'] |= {'stint_started_at': '2026-11-20T09:30:00+00:00', 'stint_cost_usd': 0.0}  # after the shape
    fake.decisions[TASK] = [stored('software-change', d, output) for d in (as_dict, as_text, in_stint)]
    before = copy.deepcopy(fake.decisions)
    router.decide(output, output, output, output)
    code, _out, _ = await srt(fake, 'replay', 'abcd', call=stub_call(router))
    assert code == 0
    first, second, third = router.inputs()
    assert list(first['history'][-1]['result']) == ['questions', 'steps', 'summary']
    assert second['history'][-1]['result'] == json.dumps(result)[:5_000]
    assert [item['id'] for item in third['history']] == [shape['id'], str(JOB)]  # the whole history, not the stint's
    assert list(third['history'][-1]['result']) == ['questions', 'steps', 'summary']
    # the fake API sends srt the decisions as JSON, so replay one here as an object the test still holds
    books = load_playbooks(Path(__file__).resolve().parents[1] / 'playbooks', ['software-change'])
    await replay.replay_decision(fake.decisions[TASK][0], books['software-change'], stub_call(router), None, TASK)
    assert fake.decisions == before
    assert list(fake.decisions[TASK][0]['input']['history'][-1]['result']) == ['steps', 'summary', 'questions']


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
    fake.decisions[TASK] = [stored('test-flow', d, output) for d in (stint, whole)]
    router.decide(output, output)
    code, _out, _ = await srt(fake, 'replay', 'abcd', call=stub_call(router))
    first, second = router.inputs()
    assert first['task']['left'] == {'jobs': 4, 'cost_usd': 0.75, 'per_template': {}}  # test-flow: 6 jobs, $1
    assert len(first['history']) == 3  # the router still sees the whole history
    assert second['task']['left'] == {'jobs': 3, 'cost_usd': 0.5, 'per_template': {}}
    assert code == 0


OTHER = UUID('abcd5678-0000-4000-8000-000000000009')  # a second task


@pytest.mark.parametrize(
    ('stop', 'code'),
    [('a missing playbook', 2), ('a prefix that matches no task', 2), ('a refusal', 1), ('a 503', 3)],
)
async def test_replay_that_stops_partway_says_how_far_it_came(
    fake: FakeApi, router: Any, monkeypatch: pytest.MonkeyPatch, stop: str, code: int
) -> None:
    """R12, R4: after a decision was replayed, the error's own exit code, after the line that says how far it came;
    no Claude Code line."""
    from shibui_runtime.factory.client import replay

    monkeypatch.setattr(replay, 'claude_version', no_host_version)
    output = {'action': 'ask_user', 'reason': 'r', 'question': 'Approve?'}
    fake.tasks.append(task(id=str(OTHER)))
    fake.decisions[TASK] = [stored('test-flow', replay_input(), output)]
    fake.decisions[OTHER] = [stored('test-flow', replay_input(), output)]
    ids = [str(TASK), str(OTHER)]
    if stop == 'a missing playbook':
        fake.decisions[TASK].append(stored('no-such-playbook', replay_input(), output))
    elif stop == 'a prefix that matches no task':
        ids = [str(TASK), 'ffff']
    else:
        fake.refuse['GET', f'/tasks/{OTHER}/decisions'] = (404, 'no such task') if code == 1 else (503, 'down')
    router.decide(output, cost=0.0007)
    result, out, err = await srt(fake, 'replay', *ids, call=stub_call(router))
    assert result == code
    lines = out.splitlines()
    assert len(lines) == 2
    assert lines[0].startswith('task abcd1234 decision 1 (call 1, result 1234abcd): stored ask_user, now ask_user')
    assert lines[1] == 'stopped after 1 decision(s): 0 changed, the calls cost $0.0007'
    assert err.startswith('srt: ')


async def test_replay_that_stops_after_a_change_keeps_the_errors_code(
    fake: FakeApi, router: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """R12, R4: a change found before the error doesn't make it 8; a replay that stops before any decision says
    nothing of how far it came."""
    from shibui_runtime.factory.client import replay

    monkeypatch.setattr(replay, 'claude_version', no_host_version)
    fake.decisions[TASK] = [stored('test-flow', replay_input(), {'action': 'ask_user', 'reason': 'r', 'question': '?'})]
    fake.refuse['GET', f'/tasks/{OTHER}/decisions'] = (503, 'down')
    router.decide({'action': 'complete', 'reason': 'r', 'summary': 's'}, cost=0.0007)
    code, out, _ = await srt(fake, 'replay', str(TASK), str(OTHER), call=stub_call(router))
    assert code == 3
    assert 'now complete: CHANGED' in out
    assert out.splitlines()[-1] == 'stopped after 1 decision(s): 1 changed, the calls cost $0.0007'
    fake.decisions[TASK] = [stored('no-such-playbook', replay_input(), {'action': 'fail', 'reason': 'r'})]
    code, out, err = await srt(fake, 'replay', str(TASK), call=stub_call(router))
    assert (code, out) == (2, '')
    assert err.startswith('srt: playbook no-such-playbook: ')
    # in neither directory: the error names both, the checkout's playbooks/ and the workspace's (R12)
    assert str(ROOT / 'playbooks' / 'no-such-playbook') in err
    assert str(Path(os.environ['FACTORY_CONF_DIR']) / 'playbooks' / 'no-such-playbook') in err


def test_replays_workspace_directory(tmp_path: Any) -> None:
    """R12: FACTORY_CONF_DIR unset and empty give no workspace directory, set its playbooks/."""
    from shibui_runtime.factory.client.replay import workspace_playbooks

    assert workspace_playbooks({}) is None
    assert workspace_playbooks({'FACTORY_CONF_DIR': ''}) is None
    assert workspace_playbooks({'FACTORY_CONF_DIR': str(tmp_path / 'x')}) == tmp_path / 'x' / 'playbooks'


async def test_replay_finds_a_workspace_playbook(fake: FakeApi, router: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    """R12 (playbooks R1): a decision of the fixture workspace's `sample`."""
    from shibui_runtime.factory.client import replay

    monkeypatch.setattr(replay, 'claude_version', no_host_version)
    output = {'action': 'complete', 'reason': 'r', 'summary': 's'}
    history = [{'id': str(JOB), 'template': 'note', 'state': 'finished', 'reported_session': True}]
    fake.decisions[TASK] = [stored('sample', replay_input(history) | {'playbook': {'name': 'sample'}}, output)]
    router.decide(output)
    code, out, _ = await srt(fake, 'replay', 'abcd', call=stub_call(router))
    assert code == 0
    assert 'stored complete, now complete: same' in out
    [sent] = router.inputs()
    assert sent['playbook']['name'] == 'sample'


async def test_replay_refuses_a_name_in_both_directories(
    fake: FakeApi, router: Any, tmp_path: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """R12, R4 (playbooks R5): a built-in playbook with an empty workspace, then with a copy of it there."""
    import shutil

    from shibui_runtime.factory.client import replay

    monkeypatch.setattr(replay, 'claude_version', no_host_version)
    conf = tmp_path / 'conf'
    conf.mkdir()
    monkeypatch.setenv('FACTORY_CONF_DIR', str(conf))
    output = {'action': 'ask_user', 'reason': 'r', 'question': 'Approve?'}
    fake.decisions[TASK] = [stored('test-flow', replay_input(), output)]
    router.decide(output)
    code, _, _ = await srt(fake, 'replay', 'abcd', call=stub_call(router))
    assert code == 0
    shutil.copytree(ROOT / 'playbooks' / 'test-flow', conf / 'playbooks' / 'test-flow')
    code, out, err = await srt(fake, 'replay', 'abcd', call=stub_call(router))
    assert (code, out) == (2, '')
    assert str(conf / 'playbooks' / 'test-flow') in err
    assert str(ROOT / 'playbooks' / 'test-flow') in err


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
    assert (call.credential, call.onboarding, call.path) == (
        ('CLAUDE_CODE_OAUTH_TOKEN', 'oa-1'),
        checkout / 'docker' / 'claude.json',
        '/bin:/usr/bin',
    )
    other = tmp_path / 'other.env'
    other.write_text('CLAUDE_CODE_OAUTH_TOKEN=oa-3\n')
    assert router_call(checkout, {'PATH': '/bin', 'FACTORY_ENV_FILE': str(other)}).credential == (
        'CLAUDE_CODE_OAUTH_TOKEN',
        'oa-3',
    )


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


CREDENTIALS = 'CLAUDE_CODE_OAUTH_TOKEN and ANTHROPIC_API_KEY'


@pytest.mark.parametrize(
    ('lines', 'expected'),
    [
        ('CLAUDE_CODE_OAUTH_TOKEN=oa-1\n', ('CLAUDE_CODE_OAUTH_TOKEN', 'oa-1')),
        ('ANTHROPIC_API_KEY=sk-2\n', ('ANTHROPIC_API_KEY', 'sk-2')),
        ('CLAUDE_CODE_OAUTH_TOKEN=oa-1\nANTHROPIC_API_KEY=\n', ('CLAUDE_CODE_OAUTH_TOKEN', 'oa-1')),
        ('CLAUDE_CODE_OAUTH_TOKEN=\nANTHROPIC_API_KEY=sk-2\n', ('ANTHROPIC_API_KEY', 'sk-2')),
        ('CLAUDE_CODE_OAUTH_TOKEN=oa-1\nANTHROPIC_API_KEY=sk-2\n', f'sets both of {CREDENTIALS}'),
        ('GITHUB_TOKEN=gh-3\n', f'sets neither of {CREDENTIALS}'),
        ('CLAUDE_CODE_OAUTH_TOKEN=\nANTHROPIC_API_KEY=\n', f'sets neither of {CREDENTIALS}'),
    ],
)
def test_replays_credential_is_exactly_one_of_the_two(
    tmp_path: Any, lines: str, expected: tuple[str, str] | str
) -> None:
    """R12, orchestrator R40: each credential alone, each beside the other set empty, both, neither, and both empty."""
    from shibui_runtime.factory.client.replay import ReplayError
    from shibui_runtime.factory.client.replay import router_call

    checkout = tmp_path / 'checkout'
    (checkout / 'docker').mkdir(parents=True)
    (checkout / 'docker' / 'claude.json').write_text('{}')
    (checkout / '.env.docker').write_text(lines)
    if isinstance(expected, tuple):
        assert router_call(checkout, {'PATH': '/bin'}).credential == expected
        return
    with pytest.raises(ReplayError, match=expected) as raised:
        router_call(checkout, {'PATH': '/bin'})
    for secret in ('oa-1', 'sk-2', 'gh-3'):
        assert secret not in str(raised.value)


def test_replay_reads_no_credential_from_the_hosts_environment(tmp_path: Any) -> None:
    """R12: the host's environment holding the credential the env file lacks."""
    from shibui_runtime.factory.client.replay import ReplayError
    from shibui_runtime.factory.client.replay import router_call

    checkout = tmp_path / 'checkout'
    (checkout / 'docker').mkdir(parents=True)
    (checkout / 'docker' / 'claude.json').write_text('{}')
    (checkout / '.env.docker').write_text('CLAUDE_CODE_OAUTH_TOKEN=oa-1\n')
    host = {'PATH': '/bin', 'ANTHROPIC_API_KEY': 'sk-host'}
    assert router_call(checkout, host).credential == ('CLAUDE_CODE_OAUTH_TOKEN', 'oa-1')
    (checkout / '.env.docker').write_text('GITHUB_TOKEN=gh-3\n')
    with pytest.raises(ReplayError, match=f'sets neither of {CREDENTIALS}'):
        router_call(checkout, {'PATH': '/bin', 'CLAUDE_CODE_OAUTH_TOKEN': 'oa-host'})


@pytest.mark.parametrize(
    'lines', ['CLAUDE_CODE_OAUTH_TOKEN=oa-1\nANTHROPIC_API_KEY=sk-2\n', 'GITHUB_TOKEN=gh-3\n'], ids=['both', 'neither']
)
async def test_replay_without_exactly_one_credential_exits_2(
    fake: FakeApi, tmp_path: Any, monkeypatch: pytest.MonkeyPatch, lines: str
) -> None:
    """R12, R4: `srt replay` with its own call and the checkout's onboarding state, FACTORY_ENV_FILE setting both
    credentials or neither."""
    env_file = tmp_path / 'env'
    env_file.write_text(lines)
    monkeypatch.setenv('FACTORY_ENV_FILE', str(env_file))
    code, out, err = await srt(fake, 'replay', 'abcd')
    assert (code, out) == (2, '')
    assert CREDENTIALS in err
    for secret in ('oa-1', 'sk-2', 'gh-3'):
        assert secret not in err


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
        transport=httpx.MockTransport(fake),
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
    fake.events[TASK] = [sse(('state', task('done')))] * 3
    fake.details[TASK] = [task('done')]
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
    argv = ('session', 'pull', str(SESSION), 'runtime', '--bucket', PULL_BUCKET)
    code, out, _ = await srt_looking_up(fake, *argv, env={'FACTORY_WORK_ROOT': '/home/dev/work'}, checkout=tmp_path)
    assert code == 0
    assert f'claude -r {SESSION}' in out
    assert fake.requests == []


async def test_srt_tui_looks_for_the_token_before_textual_starts(
    fake: FakeApi, monkeypatch: pytest.MonkeyPatch, tmp_path: Any
) -> None:
    """A7, R13, R5: `srt tui` is one of `run`'s commands. Without a token it exits 2 with R13's message and starts
    nothing; with one, the TUI runs on a client with the token, `--api-url` and `source` `tui` (R7), its history in
    ~/.srt_history, and exits 0."""
    from shibui_runtime.factory.client.tui.app import FactoryTui

    started: list[Any] = []

    async def run_async(self: FactoryTui, **kwargs: Any) -> None:
        started.append(self)

    monkeypatch.setattr(FactoryTui, 'run_async', run_async)
    monkeypatch.setenv('HOME', str(tmp_path))
    out, err = io.StringIO(), io.StringIO()
    code = await cli.run(['tui'], out=out, err=err, env={}, checkout=tmp_path)
    assert (code, err.getvalue(), started) == (2, 'srt: FACTORY_API_TOKEN is neither set nor in docker/.env\n', [])
    docker_env(tmp_path, f'FACTORY_API_TOKEN={API_TOKEN}\n')
    argv = ['--api-url', 'http://api.test', 'tui']
    code = await cli.run(argv, out=out, err=err, env={}, checkout=tmp_path, transport=httpx.MockTransport(fake))
    assert code == 0
    [app] = started
    assert (app.api.url, app.api.source) == ('http://api.test', 'tui')
    assert app.api.http.headers['authorization'] == f'Bearer {API_TOKEN}'
    assert app.history_file == tmp_path / '.srt_history'
    assert API_TOKEN not in out.getvalue() + err.getvalue()


async def test_srt_tui_quits_with_ctrl_q_and_exits_0(
    fake: FakeApi, monkeypatch: pytest.MonkeyPatch, tmp_path: Any
) -> None:
    """R4, R5: `srt tui` through Textual's own `run_async` (headless here) and its Ctrl+Q binding exits 0."""
    from textual.pilot import Pilot

    from shibui_runtime.factory.client.tui.app import FactoryTui

    run_async = FactoryTui.run_async

    async def headless(self: FactoryTui, **kwargs: Any) -> None:
        async def quit_with_ctrl_q(pilot: Pilot[None]) -> None:
            while not fake.sent('GET', '/queues'):  # the first poll done
                await pilot.pause(0.01)
            await pilot.press('ctrl+q')

        await run_async(self, headless=True, size=(200, 60), auto_pilot=quit_with_ctrl_q)

    monkeypatch.setattr(FactoryTui, 'run_async', headless)
    monkeypatch.setenv('HOME', str(tmp_path))
    command = cli.run(
        ['tui'], env={'FACTORY_API_TOKEN': API_TOKEN}, checkout=tmp_path, transport=httpx.MockTransport(fake)
    )
    assert await asyncio.wait_for(command, COMMAND_TIMEOUT_S) == 0
    assert set(fake.authorizations) == {f'Bearer {API_TOKEN}'}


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
    fake.events[TASK] = [401, sse(('state', task('done')))]
    code, _, err = await srt(fake, 'follow', str(TASK))
    assert (code, err) == (1, 'srt: the API refused the token (FACTORY_API_TOKEN)\n')
    assert [path for _, path, _ in fake.requests] == [f'/tasks/{TASK}/events']


async def test_follow_ends_at_a_401_after_its_stream_had_opened(fake: FakeApi) -> None:
    """A7, R13: once the stream had opened, a 401 at its reconnect ends the command with exit 1 and doesn't open it
    again, unlike a drop or a 5xx (R2)."""
    fake.events[TASK] = [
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
        return fake(request)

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


async def follow_on_a_socket(fake: FakeApi, stream: SilentStream) -> tuple[int, str, str]:
    """`srt follow` on `stream`, served on a socket (httpx's mock transport enforces no timeout), its other requests on
    the fake API."""
    out, err = io.StringIO(), io.StringIO()
    async with serve(stream) as base:
        api = ApiClient(base, token=API_TOKEN, transport=StreamsOnASocket(fake))
        try:
            command = cli.run(['follow', str(TASK)], api=api, out=out, err=err, reconnect_s=0)
            code = await asyncio.wait_for(command, COMMAND_TIMEOUT_S)
        finally:
            await api.close()
    return code, out.getvalue(), err.getvalue()


async def test_follow_opens_a_silent_stream_again(fake: FakeApi, monkeypatch: pytest.MonkeyPatch) -> None:
    """A8, D15, R2."""
    # small, with room for the first answer, whose headers the read timeout bounds too (D15)
    monkeypatch.setattr(client_api, 'EVENTS_READ_TIMEOUT_S', 1.0)
    stream = SilentStream(sse(('state', task())), sse(('state', task('done', status_seq=5))))
    code, out, err = await follow_on_a_socket(fake, stream)
    assert (code, err) == (0, '')
    assert out.count('[state]') == 2
    disconnected = [line for line in out.splitlines() if line.startswith('[disconnected]')]
    assert len(disconnected) == 1
    assert f'the stream of task {TASK} dropped: ReadTimeout' in disconnected[0]
    assert stream.requests == 2


async def test_follow_exits_3_when_the_streams_headers_do_not_come(
    fake: FakeApi, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A8, D15's wait for headers, R2, R4."""
    monkeypatch.setattr(client_api, 'EVENTS_READ_TIMEOUT_S', 0.2)
    stream = SilentStream(None, sse(('state', task('done'))))
    code, out, err = await follow_on_a_socket(fake, stream)
    assert code == 3
    assert err.startswith(f'srt: the stream of task {TASK} dropped: ReadTimeout')
    assert (out, stream.requests) == ('', 1)


async def test_only_the_event_stream_has_d15s_read_timeout() -> None:
    """A8, D15."""
    seen: dict[str, Any] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen[request.url.path] = request.extensions['timeout']
        if request.url.path.endswith('/events'):
            content = sse(('state', task('done')))
            return httpx.Response(200, content=content, headers={'content-type': 'text/event-stream'})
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


# --- `srt show` for a task with every part, in parts (clients R2, R5, D13): the TUI's detail pane writes the parts ---

T0 = datetime(2026, 11, 8, 9, 0, tzinfo=UTC)
SHOWN = UUID('aaaaaaaa-0000-4000-8000-000000000001')  # full_detail's task
SPEC = '## The task\nCount <n> files.\nUse `srt show <8 hex>`.'
FIRST = UUID('11111111-0000-4000-8000-000000000011')
SECOND = UUID('22222222-0000-4000-8000-000000000022')
SESSION_1 = UUID('33333333-0000-4000-8000-000000000033')
SESSION_2 = UUID('44444444-0000-4000-8000-000000000044')
PROMPT = UUID('55555555-0000-4000-8000-000000000055')
QUESTION = UUID('66666666-0000-4000-8000-000000000066')
APPROVAL = UUID('77777777-0000-4000-8000-000000000077')
REPLY = UUID('88888888-0000-4000-8000-000000000088')
CANCEL = UUID('99999999-0000-4000-8000-000000000099')


def at(seconds: int) -> datetime:
    return T0 + timedelta(seconds=seconds)


def iso(seconds: int) -> str:
    return at(seconds).isoformat().replace('+00:00', 'Z')


def full_job(job_id: UUID, **fields: Any) -> dict[str, Any]:
    values: dict[str, Any] = {
        'id': job_id,
        'kind': 'claude',
        'template': None,
        'params': {},
        'state': 'finished',
        'attempt': 1,
        'session_id': None,
        'reported_session_id': None,
        'resumes_job_id': None,
        'worker': None,
        'claude_version': None,
        'heartbeat_s': 30,
        'created_at': T0,
        'published_at': None,
        'started_at': None,
        'ended_at': None,
        'lease_until': None,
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
    }
    values.update(fields)
    return values


def full_message(message_id: UUID, kind: str, text: str, seconds: int, **fields: Any) -> dict[str, Any]:
    values: dict[str, Any] = {
        'id': message_id,
        'kind': kind,
        'text': text,
        'approved': None,
        'source': 'tui',
        'job_id': None,
        'refused': False,
        'created_at': at(seconds),
        'taken_at': None,
        'approves_job_id': None,
    }
    values.update(fields)
    return values


def full_decision(call: int, seconds: int, **fields: Any) -> dict[str, Any]:
    values: dict[str, Any] = {
        'id': uuid4(),
        'trigger': {'kind': 'result'},
        'call': call,
        'action': 'start_job',
        'template': None,
        'reason': None,
        'verdict': 'ok',
        'job_id': None,
        'message_id': None,
        'playbook': 'software-change',
        'model': 'claude-haiku-5-5',
        'claude_version': '2.1.316',
        'cost_usd': 0.0008,
        'duration_s': 2.0,
        'created_at': at(seconds),
    }
    values.update(fields)
    return values


def full_detail() -> dict[str, Any]:
    """A task with every part `srt show` prints: each header line, a spec, a finished job with a result and a failed
    one without, a message of each kind (one without text, one refused), and decisions that led to a job, to a
    question and to nothing."""
    jobs = [
        full_job(
            FIRST,
            template='shape',
            params={'round': 1},
            session_id=SESSION_1,
            reported_session_id=SESSION_1,
            worker='worker-1',
            claude_version='2.1.316',
            created_at=at(10),
            started_at=at(11),
            ended_at=at(70),
            result={'spec': SPEC, 'summary': 'short'},
            cost_usd=0.5,
            num_turns=12,
            duration_s=59.0,
            second_worker='worker-2',
        ),
        full_job(
            SECOND,
            template='implement',
            state='failed',
            attempt=2,
            session_id=SESSION_2,
            resumes_job_id=FIRST,
            worker='worker-3',
            claude_version='2.1.316',
            created_at=at(130),
            started_at=at(131),
            ended_at=at(200),
            lease_until=at(300),
            failure_reason='no_structured_output',
            failure_detail='line one\nline two',
            cost_usd=0.0081,
            warnings=['the session was not uploaded'],
        ),
    ]
    messages = [
        full_message(PROMPT, 'prompt', 'Count the files.\nThen report <n>.', 0, job_id=FIRST),
        full_message(
            QUESTION, 'question', 'Approve the spec?\n\n- one\n- two', 80, source='factory', approves_job_id=FIRST
        ),
        full_message(APPROVAL, 'approval', '', 120, approved=True, approves_job_id=FIRST, job_id=SECOND),
        full_message(REPLY, 'reply', 'Use **main**.', 210, source='api', refused=True),
        full_message(CANCEL, 'cancel', 'too slow', 220),
    ]
    decisions = [
        full_decision(1, 10, template='shape', job_id=FIRST, reason='rule 1: a new task\nstarts with shape'),
        full_decision(2, 80, action='ask_user', message_id=QUESTION, reason='rule 2: the spec is ready'),
        full_decision(3, 130, template='implement', job_id=SECOND, cost_usd=None),
        full_decision(4, 205, action=None, verdict='call: stopped', cost_usd=None),
    ]
    return TaskDetail.model_validate(
        {
            'id': SHOWN,
            'repo': 'runtime',
            'ref': 'master',
            'playbook': 'software-change',
            'linear_issue': 'ABC-12',
            'state': 'waiting',
            'phase': 'implement',
            'question': 'Approve the spec?',
            'cost_usd': 0.5089,
            'status_seq': 9,
            'source': 'tui',
            'created_at': T0,
            'updated_at': at(220),
            'ended_at': None,
            'latest_job': None,
            'template': None,
            'spec': SPEC,
            'jobs': jobs,
            'messages': messages,
            'decisions': decisions,
        }
    ).model_dump(mode='json')


# `srt show`'s output for full_detail(), as master printed it before the TUI's entries (clients R2): generated once
# from master's show_lines and read through by hand; the times through clock(), so the zone doesn't matter.
EXPECTED_SHOW_LINES = [
    'task aaaaaaaa-0000-4000-8000-000000000001',
    '  waiting, runtime@master, $0.5089, from tui, created 2026-11-08T09:00:00Z',
    '  playbook software-change, phase implement',
    '  linear issue ABC-12',
    '  question: Approve the spec?',
    '  spec:',
    '    ## The task',
    '    Count <n> files.',
    '    Use `srt show <8 hex>`.',
    f'prompt from tui at {clock(iso(0))} -> job 11111111:',
    '  Count the files.',
    '  Then report <n>.',
    f'decision (call 1) at {clock(iso(10))}: start_job shape -> job 11111111',
    '  verdict ok, $0.0008',
    '  reason: rule 1: a new task',
    '    starts with shape',
    'job 11111111-0000-4000-8000-000000000011 (shape) attempt 1: finished',
    '  params {"round": 1}',
    '  writes session 33333333-0000-4000-8000-000000000033',
    '  reported session 33333333-0000-4000-8000-000000000033',
    '  worker worker-1, Claude Code 2.1.316',
    '  started twice: second worker worker-2',
    f'  started {clock(iso(11))}, ended {clock(iso(70))}',
    '  $0.5000, 12 turns, 59 s',
    '  result:',
    '    {',
    '      "spec": "## The task\\nCount <n> files.\\nUse `srt show <8 hex>`.",',
    '      "summary": "short"',
    '    }',
    f'decision (call 2) at {clock(iso(80))}: ask_user -> question',
    '  verdict ok, $0.0008',
    '  reason: rule 2: the spec is ready',
    f'question from factory at {clock(iso(80))} (approves shape job 11111111):',
    '  Approve the spec?',
    '  ',
    '  - one',
    '  - two',
    f'approval from tui at {clock(iso(120))} (approves shape job 11111111) -> job 22222222:',
    f'decision (call 3) at {clock(iso(130))}: start_job implement -> job 22222222',
    '  verdict ok',
    'job 22222222-0000-4000-8000-000000000022 (implement) attempt 2: failed',
    '  writes session 44444444-0000-4000-8000-000000000044',
    '  reported session - (none)',
    '  resumes job 11111111-0000-4000-8000-000000000011',
    '  worker worker-3, Claude Code 2.1.316',
    f'  started {clock(iso(131))}, ended {clock(iso(200))}, lease {clock(iso(300))}',
    '  $0.0081',
    '  failure: no_structured_output',
    '    line one',
    '    line two',
    '  warning: the session was not uploaded',
    f'decision (call 4) at {clock(iso(205))}: no decision',
    '  verdict call: stopped',
    f'reply from api at {clock(iso(210))} (refused):',
    '  Use **main**.',
    f'cancel from tui at {clock(iso(220))}:',
    '  too slow',
]


def show_line(start: str) -> str:
    """The one line of EXPECTED_SHOW_LINES that starts with `start`."""
    [line] = [line for line in EXPECTED_SHOW_LINES if line.startswith(start)]
    return line


def test_show_entries_are_srt_shows_lines_in_parts() -> None:
    """clients R2, R5: `srt show` prints exactly what it printed before the TUI split its timeline into entries; the
    entries are the header, the spec, then the timeline in its order, and a message entry carries its header line and
    its raw text."""
    task = full_detail()
    assert show_lines(task) == EXPECTED_SHOW_LINES
    entries = show_entries(task)
    assert [line for entry in entries for line in entry.lines] == EXPECTED_SHOW_LINES
    assert [entry.kind for entry in entries] == [
        'header',
        'spec',
        'message',  # the prompt
        'decision',
        'job',
        'decision',
        'message',  # the question
        'message',  # the approval
        'decision',
        'job',
        'decision',
        'message',  # the reply
        'message',  # the cancel
    ]
    spec = EXPECTED_SHOW_LINES.index('  spec:')
    prompt = EXPECTED_SHOW_LINES.index(show_line('prompt from '))
    assert entries[0].lines == tuple(EXPECTED_SHOW_LINES[:spec])
    assert entries[1].lines == tuple(EXPECTED_SHOW_LINES[spec:prompt])
    messages = [entry for entry in entries if entry.kind == 'message']
    assert [(entry.header, entry.text) for entry in messages] == [
        (show_line('prompt from '), 'Count the files.\nThen report <n>.'),
        (show_line('question from '), 'Approve the spec?\n\n- one\n- two'),
        (show_line('approval from '), ''),
        (show_line('reply from '), 'Use **main**.'),
        (show_line('cancel from '), 'too slow'),
    ]
    assert all(entry.lines[0] == entry.header for entry in messages)
    assert [entry.kind for entry in show_entries({**task, 'spec': None})][:2] == ['header', 'message']
