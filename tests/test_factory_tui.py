"""The TUI (clients A3): the ported helpers and widget, the input's parsing, and the app on a fake API (httpx's mock
transport) with Textual's test pilot, offline."""

from __future__ import annotations

import asyncio
import io
import json
import re
from collections.abc import AsyncIterator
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
from rich.console import Console
from rich.markdown import Markdown
from rich.rule import Rule
from rich.text import Text
from textual.app import App
from textual.app import ComposeResult
from textual.pilot import Pilot
from textual.widgets import DataTable
from textual.widgets import RichLog
from textual.widgets import Static

from shibui_runtime.factory import api_client as client_api
from shibui_runtime.factory import contracts as c
from shibui_runtime.factory.api_client import TOKEN_REFUSED
from shibui_runtime.factory.api_client import ApiClient
from shibui_runtime.factory.api_models import JobView
from shibui_runtime.factory.api_models import MessageView
from shibui_runtime.factory.api_models import TaskDetail
from shibui_runtime.factory.api_models import TaskSummary
from shibui_runtime.factory.client.follow import Tracker
from shibui_runtime.factory.client.follow import clock
from shibui_runtime.factory.client.follow import show_entries
from shibui_runtime.factory.client.follow import show_lines
from shibui_runtime.factory.client.tui import app as tui_app
from shibui_runtime.factory.client.tui.app import HELP_LINES
from shibui_runtime.factory.client.tui.app import Command
from shibui_runtime.factory.client.tui.app import FactoryTui
from shibui_runtime.factory.client.tui.app import load_history
from shibui_runtime.factory.client.tui.app import parse_input
from shibui_runtime.factory.client.tui.app import run_tui
from shibui_runtime.factory.client.tui.app import save_history
from shibui_runtime.factory.client.tui.format import STATUS_ICONS
from shibui_runtime.factory.client.tui.format import StreamWriter
from shibui_runtime.factory.client.tui.format import age_str
from shibui_runtime.factory.client.tui.format import icon
from shibui_runtime.factory.client.tui.format import markdown
from shibui_runtime.factory.client.tui.format import one_line
from shibui_runtime.factory.client.tui.format import queues_str
from shibui_runtime.factory.client.tui.format import write_detail
from shibui_runtime.factory.client.tui.format import write_result
from shibui_runtime.factory.client.tui.widgets import HistoryTextArea
from tests.factory_http import API_TOKEN
from tests.factory_http import SilentStream
from tests.factory_http import serve

NOW = datetime.now(UTC)
A = UUID('aaaaaaaa-0000-4000-8000-000000000001')
B = UUID('bbbbbbbb-0000-4000-8000-000000000002')
C = UUID('cccccccc-0000-4000-8000-000000000003')
JOB = UUID('dddddddd-0000-4000-8000-000000000004')
QUEUES = {
    'queues': [
        {
            'name': 'factory.jobs.default',
            'exists': True,
            'messages_ready': 2,
            'messages_unacknowledged': 1,
            'consumers': 1,
        },
        {'name': 'factory.commands', 'exists': True, 'messages_ready': 0, 'messages_unacknowledged': 0, 'consumers': 2},
        {
            'name': 'factory.dead-letters',
            'exists': False,
            'messages_ready': 0,
            'messages_unacknowledged': 0,
            'consumers': 0,
        },
    ]
}


# --- The API's answers, built from its models so they keep their shape ---


def summary(
    task_id: UUID,
    state: str = 'running',
    *,
    question: str | None = None,
    age: timedelta = timedelta(minutes=5),
    status_seq: int = 3,
) -> dict[str, Any]:
    return TaskSummary.model_validate(
        {
            'id': task_id,
            'repo': 'runtime',
            'ref': 'master',
            'playbook': 'question',
            'state': state,
            'phase': 'answer',
            'question': question,
            'cost_usd': 0.0123,
            'status_seq': status_seq,
            'source': 'tui',
            'created_at': datetime.now(UTC) - age,  # now, not at import: the table shows the age when it renders
            'updated_at': datetime.now(UTC),
            'ended_at': None,
            'latest_job': None,
        }
    ).model_dump(mode='json')


def job_view(state: str = 'finished', result: dict[str, Any] | None = None) -> dict[str, Any]:
    return JobView.model_validate(
        {
            'id': JOB,
            'kind': 'claude',
            'template': 'answer',
            'params': {},
            'state': state,
            'attempt': 1,
            'session_id': uuid4(),
            'reported_session_id': None,
            'resumes_job_id': None,
            'worker': 'worker-1',
            'claude_version': '2.1.0',
            'heartbeat_s': 30,
            'created_at': NOW,
            'published_at': NOW,
            'started_at': NOW,
            'ended_at': None,
            'lease_until': None,
            'last_heartbeat_at': None,
            'result': result,
            'failure_reason': None,
            'failure_detail': None,
            'cost_usd': 0.0123,
            'num_turns': 3,
            'duration_s': 12.0,
            'artifact_keys': [],
            'warnings': [],
            'second_worker': None,
            'second_run_ended': False,
        }
    ).model_dump(mode='json')


def detail(task_id: UUID, state: str = 'running', *, jobs: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    message = MessageView(
        id=uuid4(),
        kind='prompt',
        text='What does the worker do?',
        approved=None,
        source='tui',
        job_id=JOB,
        refused=False,
        created_at=NOW,
        taken_at=None,
        approves_job_id=None,
    )
    return TaskDetail.model_validate(
        {
            **summary(task_id, state),
            'template': None,
            'spec': None,
            'workspace': None,
            'jobs': jobs if jobs is not None else [job_view('running')],
            'messages': [message.model_dump(mode='json')],
            'decisions': [],
        }
    ).model_dump(mode='json')


def event(model: Any) -> tuple[str, str]:
    return model.kind, model.model_dump_json()


def text_delta(seq: int, text: str, task_id: UUID = A) -> tuple[str, str]:
    return event(c.TextDelta(task_id=task_id, job_id=JOB, attempt=1, seq=seq, sent_at=NOW, text=text))


def job_status(seq: int, state: str, task_id: UUID = A) -> tuple[str, str]:
    return event(c.JobStatus(task_id=task_id, job_id=JOB, attempt=1, seq=seq, sent_at=NOW, state=state))  # type: ignore[arg-type]


def task_status(seq: int, state: str, question: str | None = None) -> tuple[str, str]:
    return event(c.TaskStatus(task_id=A, seq=seq, sent_at=NOW, state=state, question=question))  # type: ignore[arg-type]


def sse(*items: tuple[str, str]) -> bytes:
    """A `text/event-stream` body, with a keep-alive comment first (api R18)."""
    return (': keep-alive\n\n' + ''.join(f'event: {name}\ndata: {data}\n\n' for name, data in items)).encode()


class FakeApi:
    """The API on httpx's mock transport: GET /tasks, /tasks/{id}, /tasks/{id}/events and /queues, and the commands,
    each recorded; `refuse` answers a (method, path) with an error, `down` fails every connection. As the API does
    (api R24), it answers 401 to a request without `Authorization: Bearer <token>`, so every test shows that the TUI
    sends it (clients R13)."""

    def __init__(
        self,
        tasks: list[dict[str, Any]] | None = None,
        details: dict[UUID, dict[str, Any]] | None = None,
        events: dict[UUID, bytes] | None = None,
    ) -> None:
        self.tasks = tasks or []
        self.details = details or {}
        self.events = events or {}
        self.requests: list[httpx.Request] = []
        self.refuse: dict[tuple[str, str], tuple[int, str]] = {}
        self.down = False
        self.created = UUID('eeeeeeee-0000-4000-8000-000000000005')
        self.token = API_TOKEN

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        if self.down:
            raise httpx.ConnectError('connection refused', request=request)
        if request.headers.get('authorization') != f'Bearer {self.token}':  # api R24
            return httpx.Response(
                401, json={'detail': 'the API asks for its token'}, headers={'WWW-Authenticate': 'Bearer'}
            )
        method, path = request.method, request.url.path
        if (method, path) in self.refuse:
            status, reason = self.refuse[method, path]
            return httpx.Response(status, json={'detail': reason})
        if path == '/tasks':
            if method == 'POST':
                return httpx.Response(201, json={'id': str(self.created)})
            return httpx.Response(200, json=self.tasks)
        if path == '/queues':
            return httpx.Response(200, json=QUEUES)
        match = re.fullmatch(r'/tasks/([0-9a-f-]{36})(?:/(\w+))?', path)
        assert match, path
        task_id, sub = UUID(match.group(1)), match.group(2)
        if sub is None:
            if task_id not in self.details:
                return httpx.Response(404, json={'detail': 'no such task'})
            return httpx.Response(200, json=self.details[task_id])
        if sub == 'events':
            if task_id not in self.events:
                return httpx.Response(404, json={'detail': 'no such task'})
            return httpx.Response(200, headers={'content-type': 'text/event-stream'}, content=self.events[task_id])
        return httpx.Response(202, json={'id': str(uuid4())})

    def sent(self, method: str, path: str) -> list[Any]:
        return [
            json.loads(r.content) if r.content else None
            for r in self.requests
            if r.method == method and r.url.path == path
        ]


@pytest.fixture(autouse=True)
def _terminal_width(monkeypatch: pytest.MonkeyPatch) -> None:
    """Without a terminal Rich's console measures 80 columns, and RichLog wraps there; a terminal gives its width."""
    monkeypatch.setenv('COLUMNS', '200')


def api_client(fake: FakeApi) -> ApiClient:
    return ApiClient('http://api.test', token=API_TOKEN, source='tui', transport=httpx.MockTransport(fake))


def make_app(
    fake: FakeApi, tmp_path: Path, *, streams: bool = False, reconnect_s: float = 60.0, poll_s: float = 3600
) -> FactoryTui:
    # poll_s: by default the timer doesn't fire in a test; the first poll runs at the start
    api = api_client(fake)
    return FactoryTui(api, history_file=tmp_path / 'history', poll_s=poll_s, reconnect_s=reconnect_s, streams=streams)


def log_text(app: App[Any], selector: str) -> str:
    return '\n'.join(strip.text for strip in app.query_one(selector, RichLog).lines)


def rows(app: App[Any]) -> list[list[str]]:
    table = app.query_one('#tasks', DataTable)
    return [[str(cell) for cell in table.get_row_at(i)] for i in range(table.row_count)]


async def until(pilot: Pilot[Any], predicate: Any, timeout_s: float = 5.0) -> None:
    deadline = asyncio.get_running_loop().time() + timeout_s
    while not predicate():
        assert asyncio.get_running_loop().time() < deadline, 'timed out'
        await pilot.pause(0.01)


async def send(app: FactoryTui, pilot: Pilot[Any], line: str) -> None:
    """A line in the input, sent with Ctrl+J (Ctrl+Enter in most terminals), and its command's worker done."""
    prompt = app.query_one('#prompt', HistoryTextArea)
    prompt.focus()
    prompt.text = line
    await pilot.press('ctrl+j')
    await pilot.pause()
    await app.workers.wait_for_complete([w for w in app.workers if w.group == 'command'])
    await pilot.pause()


# --- format: the icons, the age, a result's fields (clients R8) ---


def test_status_icons_cover_every_task_state() -> None:
    assert set(STATUS_ICONS) == set(get_args(c.TaskState))
    assert icon('waiting') == '<--'
    assert icon('done') == ' OK'
    assert icon('nonsense') == '  ?'


def test_age_str_just_now() -> None:
    assert age_str(datetime.now(UTC).isoformat()) == 'just now'


def test_age_str_minutes() -> None:
    assert age_str((datetime.now(UTC) - timedelta(minutes=7, seconds=5)).isoformat()) == '7m ago'


def test_age_str_hours() -> None:
    assert age_str((datetime.now(UTC) - timedelta(hours=3)).isoformat()) == '3h ago'


def test_age_str_days() -> None:
    assert age_str((datetime.now(UTC) - timedelta(days=5)).isoformat()) == '5d ago'


def test_age_str_takes_the_apis_form_a_datetime_and_a_naive_time() -> None:
    created = datetime.now(UTC) - timedelta(hours=2)
    assert age_str(created.isoformat().replace('+00:00', 'Z')) == '2h ago'
    assert age_str(created) == '2h ago'
    assert age_str(created.replace(tzinfo=None).isoformat()) == '2h ago'
    assert age_str((datetime.now(UTC) + timedelta(seconds=30)).isoformat()) == 'just now'  # a clock ahead


def test_age_str_none_or_malformed() -> None:
    assert age_str(None) == 'unknown'
    assert age_str('') == 'unknown'
    assert age_str('not-a-date') == 'unknown'


def test_one_line_flattens_and_cuts_a_question() -> None:
    assert one_line(None) == ''
    assert one_line('Which\nbranch?') == 'Which branch?'
    assert one_line('x' * 100, width=10) == 'xxxxxxx...'


def test_queues_str() -> None:
    assert queues_str(QUEUES) == (
        'jobs.default 2 ready, 1 unacked, 1 consumer | commands 0 ready, 0 unacked, 2 consumers | dead-letters missing'
    )


class LogStub:
    """Duck-typed RichLog: collects whatever was passed to .write(), and the keyword arguments of each call."""

    def __init__(self) -> None:
        self.lines: list[Any] = []
        self.kwargs: list[dict[str, Any]] = []

    def write(self, item: Any, **kwargs: Any) -> None:
        self.lines.append(item)
        self.kwargs.append(kwargs)

    def text(self) -> str:
        """Every item as text; a Markdown as its source, a Rule as `<rule>`."""
        return '\n'.join(
            item.markup if isinstance(item, Markdown) else '<rule>' if isinstance(item, Rule) else str(item)
            for item in self.lines
        )


def test_write_result_writes_each_top_level_field() -> None:
    log = LogStub()
    write_result(
        log,
        {
            'answer': 'It is in `worker/job.py`.\n\n- one\n- two',
            'branch': 'agent/task-xyz',
            'pr_number': 42,
            'merged': False,
            'reviewer': None,
            'issues': ['minor nit', 3],
            'scores': {'a': 1},
            'empty': [],
        },
    )
    assert isinstance(log.lines[1], Markdown)
    assert log.lines[1].markup == 'It is in `worker/job.py`.\n\n- one  \n- two'  # D13: a hard break
    assert [str(item) for item in log.lines if not isinstance(item, Markdown)] == [
        'answer:',
        'branch: agent/task-xyz',
        'pr_number: 42',
        'merged: false',
        'reviewer: null',
        'issues:',
        '  - minor nit',
        '  - 3',
        'scores:',
        '  {\n    "a": 1\n  }',
        'empty: []',
    ]


def test_write_result_a_long_one_line_string_is_markdown() -> None:
    log = LogStub()
    write_result(log, {'answer': 'word ' * 30})
    assert str(log.lines[0]) == 'answer:'
    assert isinstance(log.lines[1], Markdown)


def test_write_result_empty_or_not_an_object() -> None:
    log = LogStub()
    write_result(log, {})
    write_result(log, ['a'])
    assert log.text() == '(an empty result)\n[\n  "a"\n]'


def test_write_detail_is_the_timeline_then_the_results_fields() -> None:
    log = LogStub()
    write_detail(log, detail(A, 'done', jobs=[job_view('finished', {'answer': 'Forty-two.'})]))
    text = log.text()
    assert text.startswith(f'task {A}\n  done, runtime@master, $0.0123, from tui')
    assert f'job {JOB} (answer) attempt 1: finished' in text
    assert 'prompt from tui at' in text
    [header] = [i for i, item in enumerate(log.lines) if str(item).startswith('prompt from tui at')]
    assert isinstance(log.lines[header + 1], Markdown)  # D13: the prompt as Markdown, not an indented line
    assert log.lines[header + 1].markup == 'What does the worker do?'
    assert '  What does the worker do?' not in [str(item) for item in log.lines if isinstance(item, Text)]
    assert '"answer"' not in text  # not as show_lines' JSON
    assert text.endswith('result of job dddddddd attempt 1:\nanswer: Forty-two.')


# --- format: the timeline's entries, the detail pane's Markdown and rules (clients R2, R5, D13) ---

T0 = datetime(2026, 11, 8, 9, 0, tzinfo=UTC)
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
        'second_run_ended': False,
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
            second_run_ended=True,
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
            'id': A,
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
            'workspace': {'commit': 'a' * 40, 'path': 'WORKSPACE_SHARED.md'},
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
    '  workspace rules: shibuihq aaaaaaaaaaaa WORKSPACE_SHARED.md',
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
    '  started twice: second worker worker-2, ended',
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
    assert entries[0].lines == tuple(EXPECTED_SHOW_LINES[:6])
    assert entries[1].lines == tuple(EXPECTED_SHOW_LINES[6:10])
    messages = [entry for entry in entries if entry.kind == 'message']
    assert [(entry.header, entry.text) for entry in messages] == [
        (EXPECTED_SHOW_LINES[10], 'Count the files.\nThen report <n>.'),
        (EXPECTED_SHOW_LINES[33], 'Approve the spec?\n\n- one\n- two'),
        (EXPECTED_SHOW_LINES[38], ''),
        (EXPECTED_SHOW_LINES[54], 'Use **main**.'),
        (EXPECTED_SHOW_LINES[56], 'too slow'),
    ]
    assert all(entry.lines[0] == entry.header for entry in messages)
    assert [entry.kind for entry in show_entries({**task, 'spec': None})][:2] == ['header', 'message']


def test_markdown_makes_line_breaks_hard_and_escapes_angle_brackets_outside_code() -> None:
    """D13 (plain text, angle brackets, one helper): outside fenced code a line before a non-blank line ends with two
    spaces and `<` is escaped, but in code spans; a fence opens at three or more backticks or tildes after the leading
    spaces (not a backtick line with a backtick in its info string) and closes at a line of only its character, at
    least as many; one never closed runs to the end."""
    text = '\n'.join(
        [
            'First <name>',
            'second `a <b>` and ``x ` <y>`` and <c>',
            '',
            '```python',
            'x = a <b',
            '',
            '```',
            '~~~~',
            '<y>',
            '~~~',
            '~~~~~',
            '``` not `a` fence <z>',
            'after',
            '',
            '  ```',
            '  <w>',
            'end <v>',
        ]
    )
    assert markdown(text).markup.split('\n') == [
        'First \\<name>  ',
        'second `a <b>` and ``x ` <y>`` and \\<c>',
        '',
        '```python',
        'x = a <b',
        '',
        '```',
        '~~~~',
        '<y>',
        '~~~',  # shorter than the fence: inside it still
        '~~~~~',
        '``` not `a` fence \\<z>  ',
        'after',
        '',
        '  ```',
        '  <w>',
        'end <v>',
    ]
    assert markdown('').markup == ''


def rendered(renderable: Any) -> list[str]:
    """A renderable through a Rich console without colour, 80 columns wide: its lines, without trailing spaces."""
    console = Console(file=io.StringIO(), width=80, color_system=None)
    console.print(renderable)
    return [line.rstrip() for line in console.file.getvalue().splitlines()]  # type: ignore[attr-defined]


def a_reply(text: str) -> dict[str, Any]:
    """A task whose timeline holds one reply with `text`."""
    reply = full_message(REPLY, 'reply', text, 0)
    return {**detail(A, 'done', jobs=[]), 'messages': [MessageView.model_validate(reply).model_dump(mode='json')]}


def written_markdown(route: str, text: str) -> Markdown:
    """`text` as the detail pane writes it: a reply's text through write_detail, or a result field through
    write_result."""
    log = LogStub()
    if route == 'message':
        write_detail(log, a_reply(text))
    else:
        write_result(log, {'answer': text})
    [item] = [item for item in log.lines if isinstance(item, Markdown)]
    return item


PLAIN_LINES = 'First line\nsecond line\nthird line'
MARKDOWN_BLOCKS = (
    '## Plan\n1. Read the spec.\n2. Write the plan.\n\n| step | state |\n|---|---|\n| a | done |\n\n'
    '```python\nprint(1)\n```'
)
ANGLE_BRACKETS = 'Look at task <8 hex>.\nThen rename <name>.'
CODE_KEEPS_BRACKETS = 'Run `srt show <8 hex>` first.\n\n```\n<x>\n```'


@pytest.mark.parametrize('route', ['message', 'result'])
def test_text_renders_as_markdown_plain_lines(route: str) -> None:
    """D13 (plain text): a three-line plain text shows as three lines, not one paragraph."""
    assert [line for line in rendered(written_markdown(route, PLAIN_LINES)) if line] == [
        'First line',
        'second line',
        'third line',
    ]


@pytest.mark.parametrize('route', ['message', 'result'])
def test_text_renders_as_markdown_blocks(route: str) -> None:
    """D13 (plain text): a heading, a numbered list, a table and fenced code still render as Markdown."""
    lines = rendered(written_markdown(route, MARKDOWN_BLOCKS))
    out = '\n'.join(lines)
    assert 'Plan' in [line.strip() for line in lines]
    assert '##' not in out
    assert ' 1 Read the spec.' in lines
    assert ' 2 Write the plan.' in lines
    assert '1.' not in out
    assert '|' not in out  # a table, not its source
    assert re.search(r'^\s*step\s+state$', out, re.MULTILINE)
    assert re.search(r'^\s*a\s+done$', out, re.MULTILINE)
    assert 'print(1)' in [line.strip() for line in lines]
    assert '```' not in out


@pytest.mark.parametrize('route', ['message', 'result'])
def test_text_renders_as_markdown_angle_brackets_in_prose(route: str) -> None:
    """D13 (angle brackets): Rich drops inline HTML, so `<` in prose is escaped and shows as written."""
    assert [line for line in rendered(written_markdown(route, ANGLE_BRACKETS)) if line] == [
        'Look at task <8 hex>.',
        'Then rename <name>.',
    ]


@pytest.mark.parametrize('route', ['message', 'result'])
def test_text_renders_as_markdown_code_keeps_angle_brackets(route: str) -> None:
    """D13 (angle brackets): in a code span and in fenced code `<` is left as it is, and shows without a backslash."""
    lines = rendered(written_markdown(route, CODE_KEEPS_BRACKETS))
    assert 'Run srt show <8 hex> first.' in lines
    assert '<x>' in [line.strip() for line in lines]
    assert '\\' not in '\n'.join(lines)


def test_markdown_keeps_escapes_and_a_backslash_that_ends_a_line() -> None:
    """D13 (plain text, angle brackets, one helper): a backslash escapes the next character as CommonMark reads it. A
    `<` the author escaped stays `\\<`, since `\\\\<` would show a backslash and drop the tag as HTML, and an escaped
    backslash before `<` doesn't escape it. An escaped backtick opens no code span, so the `<` after it is escaped and
    shows; a backslash in a code span escapes nothing, so the backtick after it closes the span. A backslash that ends
    a line, a shell command's continuation, shows and the line still breaks: it gets three trailing spaces, as on its
    own it would be CommonMark's hard break and vanish, and an escape would show as a second backslash in a code span
    that goes on to the next line; an escaped backslash gets the two spaces alone. Outside a code span a run of three
    shows two, one per escaped pair; in a code span that goes on to the next line every backslash shows, then the
    spaces (four after an odd run)."""
    text = '\n'.join(
        [
            'a \\<b> c and \\\\<d> e',
            'x `a\\` <g>',
            'docker run \\',
            '  --rm x',
            'line two\\\\',
            'three \\\\\\',
            'end',
            '',
            'x \\`<f>` y',  # a paragraph of its own: its lone backtick would pair with one on a next line
            '',
            'run `docker run \\',
            '--rm x` now',
            '',
            'run `x \\\\\\',
            'b` y',
        ]
    )
    assert markdown(text).markup.split('\n') == [
        'a \\<b> c and \\\\\\<d> e  ',
        'x `a\\` \\<g>  ',
        'docker run \\   ',
        '  --rm x  ',
        'line two\\\\  ',
        'three \\\\\\   ',
        'end',
        '',
        'x \\`\\<f>` y',
        '',
        'run `docker run \\   ',
        '--rm x` now',
        '',
        'run `x \\\\\\   ',
        'b` y',
    ]
    # D13: the blank lines kept, so a lost paragraph break fails
    assert rendered(markdown(text)) == [
        'a <b> c and \\<d> e',
        'x a\\ <g>',
        'docker run \\',
        '--rm x',
        'line two\\',
        'three \\\\',
        'end',
        '',
        'x `<f>` y',
        '',
        'run docker run \\    --rm x now',  # code spans across the lines: every backslash, then four spaces
        '',
        'run x \\\\\\    b y',
    ]


def test_markdown_keeps_the_code_blocks_rich_parses_as_they_are() -> None:
    """D13 (plain text, angle brackets, one helper): the lines of fenced and indented code blocks as Rich's parser
    finds them are kept as they are: a fence in a blockquote, one in a nested list item, an indented code block (whose
    ``` line opens no fence, so the prose after it keeps its escapes and hard breaks), and a fence after a line that
    starts with `<div>` (an HTML block before the escape, which would hide the fence)."""
    text = '\n'.join(
        [
            '> ```',
            '> <x>',
            '> ```',
            '',
            '- a',
            '  - b',
            '',
            '    ```',
            '    <y>  ',
            '    ```',
            '',
            'para',
            '',
            '        ```',
            '    <z>',
            '',
            'prose <a>',
            'more',
            '<div>',
            '```',
            '<w>',
            '```',
        ]
    )
    assert markdown(text).markup.split('\n') == [
        '> ```',
        '> <x>',
        '> ```',
        '',
        '- a  ',
        '  - b',
        '',
        '    ```',
        '    <y>  ',
        '    ```',
        '',
        'para',
        '',
        '        ```',
        '    <z>',
        '',
        'prose \\<a>  ',
        'more  ',
        '\\<div>  ',
        '```',
        '<w>',
        '```',
    ]
    lines = rendered(markdown(text))
    assert '\\' not in '\n'.join(lines)
    assert [line for line in lines if '<' in line or '`' in line] == [
        '▌  <x>',
        '       <y>',
        '     ```',
        ' <z>',
        'prose <a>',
        '<div>',
        ' <w>',
    ]
    assert lines[lines.index('prose <a>') + 1] == 'more'


def detail_log() -> LogStub:
    log = LogStub()
    write_detail(log, full_detail())
    return log


def message_headers() -> list[str]:
    return [entry.header for entry in show_entries(full_detail()) if entry.kind == 'message']


def test_write_detail_writes_each_messages_text_as_markdown() -> None:
    """R5, D13: each message's text right after its header line, as the Markdown of `markdown`."""
    log = detail_log()
    texts = [str(item) for item in log.lines]
    for entry in show_entries(full_detail()):
        if entry.kind == 'message' and entry.text:
            after = log.lines[texts.index(entry.header) + 1]
            assert isinstance(after, Markdown)
            assert after.markup == markdown(entry.text).markup
    assert 'Count the files.' not in '\n'.join(str(item) for item in log.lines if isinstance(item, Text))


def test_write_detail_leaves_out_the_spec_under_the_header() -> None:
    """R5, D13: no `spec:` line and none of the spec's lines above the timeline; the spec still shows in its job's
    result, as Markdown."""
    log = detail_log()
    texts = [str(item) for item in log.lines if isinstance(item, Text)]
    assert texts[:7] == [*EXPECTED_SHOW_LINES[:6], message_headers()[0]]  # the header, then the timeline
    assert '  spec:' not in texts
    assert not any(line in text for line in SPEC.splitlines() for text in texts)
    result = [str(item) for item in log.lines].index('result of job 11111111 attempt 1:')
    assert str(log.lines[result + 1]) == 'spec:'
    assert isinstance(log.lines[result + 2], Markdown)
    assert log.lines[result + 2].markup == markdown(SPEC).markup


def test_write_detail_rules_come_before_each_message_and_result_only() -> None:
    """R5, D13: a dim rule without a title, written to span the pane, right before each message block and each result
    block, and nowhere else: none before a job, a decision, or a job without a result."""
    log = detail_log()
    rules = [i for i, item in enumerate(log.lines) if isinstance(item, Rule)]
    assert [str(log.lines[i + 1]) for i in rules] == [*message_headers(), 'result of job 11111111 attempt 1:']
    for i in rules:
        assert (log.lines[i].title, log.lines[i].style, log.lines[i].characters) == ('', 'dim', '─')
        assert log.kwargs[i] == {'expand': True}
    assert [kwargs for i, kwargs in enumerate(log.kwargs) if i not in rules] == [{}] * (len(log.lines) - len(rules))
    assert 'result of job 22222222' not in log.text()  # the failed job has no result, so no block and no rule


def test_write_detail_writes_the_header_job_and_decision_lines_as_before() -> None:
    """R5: the header's lines (the first bold), the job and the decision lines as `srt show` prints them; besides the
    spec, only the messages' texts and the result's JSON are missing from `srt show`'s lines."""
    log = detail_log()
    result = [str(item) for item in log.lines].index('result of job 11111111 attempt 1:')
    timeline = [item for item in log.lines[:result] if isinstance(item, Text)]
    dropped = {*range(6, 10), 11, 12, *range(25, 30), *range(34, 38), 55, 57}  # the spec, the texts, the result
    assert [str(item) for item in timeline] == [line for i, line in enumerate(EXPECTED_SHOW_LINES) if i not in dropped]
    assert [item.style for item in timeline] == ['bold'] + [''] * (len(timeline) - 1)
    assert [str(item) for item in log.lines[result:] if not isinstance(item, Markdown)] == [
        'result of job 11111111 attempt 1:',
        'spec:',
        'summary: short',
    ]
    assert log.lines[result].style == 'bold underline'


def test_write_detail_a_message_without_text_has_no_markdown() -> None:
    """R5, D13: a message without text, the approval, gets its rule and its header line, and no Markdown."""
    log = detail_log()
    texts = [str(item) for item in log.lines]
    approval = texts.index(message_headers()[2])
    assert texts[approval].startswith('approval from tui at')
    assert isinstance(log.lines[approval - 1], Rule)
    assert not isinstance(log.lines[approval + 1], Markdown)
    assert texts[approval + 1].startswith('decision (call 3) at')
    log = LogStub()
    write_detail(log, a_reply('  \n'))
    assert not any(isinstance(item, Markdown) for item in log.lines)


# --- format: the stream pane's writer (clients R6) ---


def test_stream_writer_joins_deltas_into_lines() -> None:
    log = LogStub()
    writer = StreamWriter(log)
    for piece in ('Hel', 'lo ', 'world.\nNext', ' line'):
        writer.delta('text', piece)
    assert log.text() == '[text] Hello world.'
    writer.delta('thinking', 'Hmm')
    writer.line('[tool_use #3] Read {}')
    assert log.text().splitlines() == ['[text] Hello world.', 'Next line', '[thinking] Hmm', '[tool_use #3] Read {}']
    assert log.lines[2].style == 'dim'


def test_stream_writer_cuts_a_long_line_at_a_space() -> None:
    log = LogStub()
    writer = StreamWriter(log, width=20)
    writer.delta('text', 'aaaa bbbb cccc dddd eeee ffff')
    writer.delta('text', 'x' * 30)
    writer.flush()
    assert log.text().splitlines() == ['[text] aaaa bbbb', 'cccc dddd eeee', 'ffff' + 'x' * 16, 'x' * 14]


def test_stream_writer_events_as_srt_follow_prints_them() -> None:
    log = LogStub()
    writer = StreamWriter(log)
    for item in (
        c.ThinkingDelta(task_id=A, job_id=JOB, attempt=1, seq=0, sent_at=NOW, text='Let me look.'),
        c.TextDelta(task_id=A, job_id=JOB, attempt=1, seq=1, sent_at=NOW, text='Found it'),
        c.ToolUse(task_id=A, job_id=JOB, attempt=1, seq=2, sent_at=NOW, name='Read', input_preview='{"file": "a"}'),
        c.ToolResult(
            task_id=A, job_id=JOB, attempt=1, seq=3, sent_at=NOW, name='Read', is_error=False, preview='1\tx\n'
        ),
        c.ResultDelta(task_id=A, job_id=JOB, attempt=1, seq=3, sent_at=NOW, partial_json='{"answer": '),
        c.ResultDelta(task_id=A, job_id=JOB, attempt=1, seq=4, sent_at=NOW, partial_json='"x"}'),
        c.JobStatus(task_id=A, job_id=JOB, attempt=1, seq=3, sent_at=NOW, state='finished'),
        c.TaskStatus(task_id=A, seq=4, sent_at=NOW, state='waiting', question='Which branch?'),
    ):
        writer.event(item)
    assert log.text().splitlines() == [
        '[thinking] Let me look.',
        '[text] Found it',
        '[tool_use #2] Read {"file": "a"}',
        '[tool_result #3] Read 1\tx',
        '[result_delta] {"answer": "x"}',
        '[job_status #3] job dddddddd attempt 1: finished',
        '[task_status #4] waiting: Which branch?',
    ]


@pytest.mark.parametrize(('is_error', 'style'), [(False, 'dim'), (True, 'red')])
def test_stream_writer_writes_a_tool_result_dim_or_red(is_error: bool, style: str) -> None:
    """Clients D16, R5."""
    log = LogStub()
    preview = 'a\nb\n' + 'x' * 400
    StreamWriter(log).event(
        c.ToolResult(
            task_id=A, job_id=JOB, attempt=1, seq=7, sent_at=NOW, name='Bash', is_error=is_error, preview=preview
        )
    )
    assert log.text().splitlines() == ['[tool_result #7] Bash a\\nb\\n' + 'x' * 296]
    assert log.lines[0].style == style


def test_stream_writer_state_is_the_summary() -> None:
    log = LogStub()
    writer = StreamWriter(log)
    writer.delta('text', 'unfinished')
    writer.state(detail(A))
    assert log.text().splitlines()[:3] == [
        '[text] unfinished',
        '[state] task aaaaaaaa running (runtime@master), $0.0123, next status #3',
        '  job dddddddd attempt 1 running, worker worker-1, lease until -',
    ]


# --- The input (clients R7) ---


@pytest.mark.parametrize(
    ('line', 'expected'),
    [
        ('#runtime What does the worker do?', Command('submit', 'What does the worker do?', 'runtime')),
        ('  #gamble2sql   two\nlines  ', Command('submit', 'two\nlines', 'gamble2sql')),
        ('#runtime', Command('invalid', '#runtime needs a prompt: #<repo>[/<playbook>] <prompt>')),
        (
            '#runtime/software-change Fail cleanly.',
            Command('submit', 'Fail cleanly.', 'runtime', 'software-change'),
        ),
        (
            '#runtime/software-change',
            Command('invalid', '#runtime/software-change needs a prompt: #<repo>[/<playbook>] <prompt>'),
        ),
        ('/go', Command('approve', '')),  # clients D10: /go is /approve
        ('/go ship it', Command('approve', 'ship it')),
        ('/approve', Command('approve', '')),
        ('/approve looks good', Command('approve', 'looks good')),
        ('/reject not\nthis way', Command('reject', 'not\nthis way')),
        ('/cancel', Command('cancel', '')),
        ('/cancel too slow', Command('cancel', 'too slow')),
        ('/help', Command('help', '')),
        ('/advance', Command('invalid', 'unknown command /advance; /help lists the commands')),
        ('Use the main branch.', Command('reply', 'Use the main branch.')),
        ('# A heading', Command('reply', '# A heading')),
        ('/etc/hosts is wrong', Command('reply', '/etc/hosts is wrong')),
        ('fix #12 first', Command('reply', 'fix #12 first')),
        ('   ', Command('empty')),
    ],
)
def test_parse_input(line: str, expected: Command) -> None:
    assert parse_input(line) == expected


def test_history_file_keeps_multi_line_entries(tmp_path: Path) -> None:
    path = tmp_path / 'history'
    save_history(path, ['one', 'two\nlines'])
    assert load_history(path) == ['one', 'two\nlines']
    path.write_text('plain line\n\n"json"\n42\n')
    assert load_history(path) == ['plain line', 'json', '42']
    assert load_history(tmp_path / 'missing') == []


# --- The widget (clients R5, R8) ---


class HistoryApp(App[None]):
    def __init__(self, history: list[str]) -> None:
        super().__init__()
        self.entries = history
        self.submitted: list[str] = []

    def compose(self) -> ComposeResult:
        yield HistoryTextArea(self.entries, id='prompt')

    def on_mount(self) -> None:
        self.query_one(HistoryTextArea).focus()

    def on_history_text_area_submitted(self, event: HistoryTextArea.Submitted) -> None:
        self.submitted.append(event.value)


async def test_history_text_area_submits_and_clears() -> None:
    app = HistoryApp([])
    async with app.run_test() as pilot:
        area = app.query_one(HistoryTextArea)
        await pilot.press('h', 'i', 'enter', 'x')
        assert area.text == 'hi\nx'  # Enter is a newline
        await pilot.press('ctrl+j')
        await pilot.pause()
        assert app.submitted == ['hi\nx']
        assert area.text == ''
        await pilot.press('space', 'ctrl+enter')  # only whitespace: nothing is sent
        await pilot.pause()
        assert app.submitted == ['hi\nx']


async def test_history_text_area_walks_the_history() -> None:
    app = HistoryApp(['one', 'two'])
    async with app.run_test() as pilot:
        area = app.query_one(HistoryTextArea)
        await pilot.press('ctrl+up')
        assert area.text == 'two'
        await pilot.press('ctrl+up', 'ctrl+up')
        assert area.text == 'one'
        await pilot.press('ctrl+down')
        assert area.text == 'two'
        assert area.cursor_location == area.document.end
        await pilot.press('ctrl+down')
        assert area.text == ''


async def test_history_text_area_with_no_history() -> None:
    app = HistoryApp([])
    async with app.run_test() as pilot:
        await pilot.press('ctrl+up', 'ctrl+down')
        assert app.query_one(HistoryTextArea).text == ''


# --- The app: the table and the footer (clients R5, R6, D4) ---


async def test_the_table_from_a_get_tasks_answer(tmp_path: Path) -> None:
    fake = FakeApi(
        [
            summary(A, 'waiting', question='Which branch:\nmain or dev?'),
            summary(B, 'running', age=timedelta(seconds=10)),
            summary(C, 'done', age=timedelta(hours=2)),
        ]
    )
    app = make_app(fake, tmp_path)
    async with app.run_test(size=(200, 50)) as pilot:
        await until(pilot, lambda: app.query_one('#tasks', DataTable).row_count == 3)
        waiting = ['  <--', 'aaaaaaaa', 'runtime', 'question', 'answer', 'waiting', '5m ago', '$0.0123']
        assert rows(app) == [  # R5 (M3): the playbook and the phase
            [*waiting, 'Which branch: main or dev?'],
            ['  >>>', 'bbbbbbbb', 'runtime', 'question', 'answer', 'running', 'just now', '$0.0123', ''],
            ['   OK', 'cccccccc', 'runtime', 'question', 'answer', 'done', '2h ago', '$0.0123', ''],
        ]
        await until(pilot, lambda: 'jobs.default' in str(app.query_one('#queue-depths', Static).content))
        assert str(app.query_one('#queue-depths', Static).content) == queues_str(QUEUES)
        assert dict(fake.requests[0].url.params) == {'limit': '50'}
        assert log_text(app, '#detail').splitlines()[0] == HELP_LINES[0]  # the welcome is /help's text


async def test_the_table_keeps_the_cursor_on_its_task(tmp_path: Path) -> None:
    app = make_app(FakeApi([summary(A), summary(B)]), tmp_path)
    async with app.run_test(size=(200, 50)) as pilot:
        await until(pilot, lambda: app.query_one('#tasks', DataTable).row_count == 2)
        table = app.query_one('#tasks', DataTable)
        table.move_cursor(row=1)
        app.show_tasks([summary(C), summary(A), summary(B)])
        assert table.cursor_row == 2
        assert [row[1] for row in rows(app)] == ['cccccccc', 'aaaaaaaa', 'bbbbbbbb']


async def test_a_poll_out_of_turn_cancels_an_older_one_still_in_flight(tmp_path: Path) -> None:
    """R6."""
    fake = FakeApi([summary(A)])
    late = asyncio.Event()
    held: list[httpx.Request] = []

    async def handler(request: httpx.Request) -> httpx.Response:
        answer = fake(request)  # the table as it is when the request arrives
        if request.method == 'GET' and request.url.path == '/tasks' and not held:
            held.append(request)
            await late.wait()
        return answer

    api = ApiClient('http://api.test', token=API_TOKEN, source='tui', transport=httpx.MockTransport(handler))
    app = FactoryTui(api, history_file=tmp_path / 'history', poll_s=3600, streams=False)
    async with app.run_test(size=(200, 50)) as pilot:
        await until(pilot, lambda: bool(held))
        fake.tasks = [summary(B)]
        app.poll_now()
        await until(pilot, lambda: [row[1] for row in rows(app)] == ['bbbbbbbb'])
        late.set()
        await pilot.pause(0.1)
        assert [row[1] for row in rows(app)] == ['bbbbbbbb']


async def test_an_api_that_does_not_answer_shows_in_the_footer(tmp_path: Path) -> None:
    fake = FakeApi()
    fake.down = True
    app = make_app(fake, tmp_path)
    async with app.run_test(size=(200, 50)) as pilot:
        await until(pilot, lambda: 'GET /queues' in str(app.query_one('#queue-depths', Static).content))
        footer = str(app.query_one('#queue-depths', Static).content)
        assert footer.startswith('GET /tasks: the API at http://api.test does not answer')
        fake.down = False
        fake.tasks = [summary(A)]
        await app.poll()
        assert str(app.query_one('#queue-depths', Static).content) == queues_str(QUEUES)
        assert app.query_one('#tasks', DataTable).row_count == 1


# --- The app: the selected task's detail and stream (clients R5, R6) ---


async def test_selecting_a_row_shows_the_detail(tmp_path: Path) -> None:
    fake = FakeApi(
        [summary(A), summary(B)],
        details={A: detail(A, 'done', jobs=[job_view('finished', {'answer': 'It runs **one** job.\n\nThen exits.'})])},
    )
    app = make_app(fake, tmp_path)
    async with app.run_test(size=(200, 60)) as pilot:
        await until(pilot, lambda: app.query_one('#tasks', DataTable).row_count == 2)
        app.query_one('#tasks', DataTable).focus()
        await pilot.press('enter')
        await until(pilot, lambda: 'result of job' in log_text(app, '#detail'))
        assert app.selected_id == A
        text = log_text(app, '#detail')
        assert f'task {A}' in text
        assert 'It runs one job.' in text  # the answer as Markdown
        assert 'Then exits.' in text
        assert HELP_LINES[0] not in text  # the welcome went with the selection
        assert rows(app)[0][0] == '> >>>'  # the selected task's marker
        assert fake.sent('GET', f'/tasks/{A}') == [None]


async def test_the_detail_panes_rule_spans_the_pane(tmp_path: Path) -> None:
    """R5, D13: the rule before a message spans the pane's width, not RichLog's 78-column `min_width`, at which it
    would draw a Rule that it measures 1 column wide."""
    fake = FakeApi([summary(A)], details={A: detail(A, 'done', jobs=[])})
    app = make_app(fake, tmp_path)
    async with app.run_test(size=(200, 60)) as pilot:
        app.select_task(A)
        await until(pilot, lambda: 'What does the worker do?' in log_text(app, '#detail'))
        pane = app.query_one('#detail', RichLog)
        width = pane.scrollable_content_region.width
        assert width > 78
        assert [strip.text for strip in pane.lines if strip.text and set(strip.text) == {'─'}] == ['─' * width]


async def test_the_stream_of_the_selected_task(tmp_path: Path) -> None:
    before = sse(
        ('state', json.dumps(detail(A))),
        event(c.ThinkingDelta(task_id=A, job_id=JOB, attempt=1, seq=0, sent_at=NOW, text='Let me ')),
        event(c.ThinkingDelta(task_id=A, job_id=JOB, attempt=1, seq=1, sent_at=NOW, text='look.')),
        text_delta(2, 'Hello '),
        text_delta(3, 'world.\nSecond line'),
        event(c.ToolUse(task_id=A, job_id=JOB, attempt=1, seq=4, sent_at=NOW, name='Grep', input_preview='{}')),
    )
    after = sse(
        job_status(2, 'finished'),  # below the state's status_seq: in the state already
        job_status(3, 'finished'),
        task_status(4, 'done'),
    )
    gate = asyncio.Event()  # the status events wait until the select's own GET /tasks/{id} is done

    async def body() -> AsyncIterator[bytes]:
        yield before
        await gate.wait()
        yield after

    final = detail(A, 'done', jobs=[job_view('finished', {'answer': 'Forty-two.'})])
    fake = FakeApi([summary(A)], details={A: detail(A)}, events={A: body()})  # type: ignore[dict-item]
    app = make_app(fake, tmp_path, streams=True)
    async with app.run_test(size=(200, 60)) as pilot:
        app.select_task(A)
        await until(pilot, lambda: fake.sent('GET', f'/tasks/{A}') and '[state]' in log_text(app, '#stream'))
        await pilot.pause(0.05)
        fake.details[A] = final  # from now on GET /tasks/{id} gives the answer: only a refresh can show it
        gate.set()
        await until(pilot, lambda: '[the stream ended]' in log_text(app, '#stream'))
        assert log_text(app, '#stream').splitlines() == [
            '[state] task aaaaaaaa running (runtime@master), $0.0123, next status #3',
            '  job dddddddd attempt 1 running, worker worker-1, lease until -',
            '[thinking] Let me look.',
            '[text] Hello world.',
            'Second line',
            '[tool_use #4] Grep {}',
            '[job_status #3] job dddddddd attempt 1: finished',
            '[task_status #4] done',
            '[the stream ended] again in 60 s',
        ]
        # a status event refreshes the detail from GET /tasks/{id}
        await until(pilot, lambda: 'answer: Forty-two.' in log_text(app, '#detail'))


async def test_a_gap_is_named_and_overflow_reopens_the_stream(tmp_path: Path) -> None:
    first = sse(
        ('state', json.dumps(detail(A))),
        text_delta(0, 'a'),
        text_delta(3, 'b'),
        job_status(5, 'running'),
        ('overflow', '{"reason": "10000 events behind"}'),
        text_delta(4, 'not shown'),
    )
    fake = FakeApi([summary(A)], details={A: detail(A)}, events={A: first})
    app = make_app(fake, tmp_path, streams=True, reconnect_s=0.01)
    async with app.run_test(size=(200, 60)) as pilot:
        app.select_task(A)
        await until(pilot, lambda: len(fake.sent('GET', f'/tasks/{A}/events')) >= 2)
        await until(pilot, lambda: log_text(app, '#stream').count('[state]') >= 2)
        text = log_text(app, '#stream')
        assert '[gap] 2 event(s) of job dddddddd attempt 1 missed' in text
        assert '[gap] 2 status event(s) of task aaaaaaaa missed' in text
        assert '[overflow] the stream fell too far behind and was closed' in text
        assert 'not shown' not in text
        assert '[the stream ended] again in 0 s' in text


async def test_a_dropped_stream_is_opened_again(tmp_path: Path) -> None:
    fake = FakeApi([summary(A)], details={A: detail(A)}, events={A: sse(('state', json.dumps(detail(A))))})
    app = make_app(fake, tmp_path, streams=True, reconnect_s=0.01)
    async with app.run_test(size=(200, 60)) as pilot:
        fake.down = True
        app.select_task(A)
        await until(pilot, lambda: '[disconnected]' in log_text(app, '#stream'))
        assert 'http://api.test does not answer' in log_text(app, '#stream')  # a refused connection
        fake.down = False
        await until(pilot, lambda: '[state] task aaaaaaaa' in log_text(app, '#stream'))


class StreamsOnASocket(httpx.AsyncBaseTransport):
    """The event streams to a served app's socket, every other request to the fake API on httpx's mock transport."""

    def __init__(self, fake: FakeApi) -> None:
        self.socket = httpx.AsyncHTTPTransport()
        self.mock = httpx.MockTransport(fake)

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith('/events'):
            return await self.socket.handle_async_request(request)
        return await self.mock.handle_async_request(request)

    async def aclose(self) -> None:
        await self.socket.aclose()


async def test_a_silent_stream_is_opened_again(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A8, D15, R6, on a socket: httpx's mock transport enforces no timeout."""
    # small, with room for the first answer, whose headers the read timeout bounds too (D15)
    monkeypatch.setattr(client_api, 'EVENTS_READ_TIMEOUT_S', 1.0)
    fake = FakeApi([summary(A)], details={A: detail(A)})
    stream = SilentStream(sse(('state', json.dumps(detail(A)))), sse(('state', json.dumps(detail(A, 'done')))))
    async with serve(stream) as base:
        api = ApiClient(base, token=API_TOKEN, source='tui', transport=StreamsOnASocket(fake))
        app = FactoryTui(api, history_file=tmp_path / 'history', poll_s=3600, reconnect_s=0.01, streams=True)
        async with app.run_test(size=(200, 60)) as pilot:
            app.select_task(A)
            await until(pilot, lambda: '[state] task aaaaaaaa done' in log_text(app, '#stream'))
            text = log_text(app, '#stream')
    first = text.index('[state] task aaaaaaaa running')
    dropped = text.index(f'[disconnected] the stream of task {A} dropped: ReadTimeout')
    assert first < dropped < text.index('[state] task aaaaaaaa done')


async def test_a_broken_state_is_named_and_the_stream_opened_again(tmp_path: Path) -> None:
    fake = FakeApi([summary(A)], details={A: detail(A)}, events={A: sse(('state', 'not json'))})
    app = make_app(fake, tmp_path, streams=True, reconnect_s=0.01)
    async with app.run_test(size=(200, 60)) as pilot:
        app.select_task(A)
        await until(pilot, lambda: len(fake.sent('GET', f'/tasks/{A}/events')) >= 2)
        assert '[error] JSONDecodeError' in log_text(app, '#stream')


async def test_a_stream_the_api_refuses_ends(tmp_path: Path) -> None:
    fake = FakeApi([summary(A)])
    app = make_app(fake, tmp_path, streams=True, reconnect_s=0.01)
    async with app.run_test(size=(200, 60)) as pilot:
        app.select_task(A)
        await until(pilot, lambda: '[refused] 404: no such task' in log_text(app, '#stream'))
        await until(pilot, lambda: not [w for w in app.workers if w.group == 'stream' and w.is_running])
        assert len(fake.sent('GET', f'/tasks/{A}/events')) == 1
        assert f'GET /tasks/{A}: 404: no such task' in log_text(app, '#detail')


async def test_selecting_another_task_closes_the_first_stream(tmp_path: Path) -> None:
    fake = FakeApi(
        [summary(A), summary(B)],
        details={A: detail(A), B: detail(B)},
        events={A: sse(('state', json.dumps(detail(A)))), B: sse(('state', json.dumps(detail(B))))},
    )
    app = make_app(fake, tmp_path, streams=True)
    async with app.run_test(size=(200, 60)) as pilot:
        app.select_task(A)
        await until(pilot, lambda: '[the stream ended]' in log_text(app, '#stream'))
        first = [w for w in app.workers if w.group == 'stream']
        app.select_task(B)
        await until(pilot, lambda: '[state] task bbbbbbbb' in log_text(app, '#stream'))
        assert 'aaaaaaaa' not in log_text(app, '#stream')
        assert all(w.is_cancelled for w in first)


async def test_nothing_writes_to_a_pane_once_the_tui_has_stopped(tmp_path: Path) -> None:
    """R6: once the TUI shuts down, a worker or the poll that is still going writes to no pane. Textual removes the
    screens before it cancels the App's workers and stops its timer, so a `state` from a reopened stream, a detail
    that loads, a notice, the table's and the footer's polls all come after the panes are gone; none raises."""
    fake = FakeApi([summary(A)], details={A: detail(A)})
    app = make_app(fake, tmp_path)
    async with app.run_test(size=(200, 60)) as pilot:
        app.select_task(A)
        await until(pilot, lambda: f'task {A}' in log_text(app, '#detail'))
    assert not app.is_running
    app._stream_item(A, Tracker(), 'state', json.dumps(detail(A)))
    app.show_detail(detail(A))
    app.notice('after the end')
    app.show_tasks([summary(B)])
    await app.refresh_tasks()  # the API client is closed: the error path, into the footer
    await app.refresh_queues()


def footer(app: FactoryTui) -> str:
    return str(app.query_one('#queue-depths', Static).content)


async def test_the_stop_stops_the_poll_timer_and_cancels_the_workers(tmp_path: Path) -> None:
    """R6 (D12): `stop_work` stops the poll's timer and cancels every worker of the App, a stream held open among them;
    called twice, it does no more."""
    gate = asyncio.Event()

    async def body() -> AsyncIterator[bytes]:
        yield sse(('state', json.dumps(detail(A))))
        await gate.wait()  # the stream stays open

    fake = FakeApi([summary(A)], details={A: detail(A)}, events={A: body()})  # type: ignore[dict-item]
    app = make_app(fake, tmp_path, streams=True, poll_s=0.05)
    async with app.run_test(size=(200, 60)) as pilot:
        app.select_task(A)
        await until(pilot, lambda: '[state]' in log_text(app, '#stream'))
        await until(pilot, lambda: len(fake.sent('GET', '/tasks')) >= 3)  # the start's poll, then the timer's
        running = [w for w in app.workers if w.is_running]
        assert 'stream' in {w.group for w in running}
        app.stop_work()
        app.stop_work()
        polls = len(fake.sent('GET', '/tasks'))
        await pilot.pause(0.3)  # six of the timer's intervals
        assert len(fake.sent('GET', '/tasks')) == polls
        assert all(w.is_cancelled for w in running)
        gate.set()


async def test_nothing_starts_a_worker_or_writes_once_the_tui_stops(tmp_path: Path) -> None:
    """R6 (D12): once the TUI has begun to quit, a status event from the stream, the return of a command whose API
    call finishes after the quit (a submit, which selects its task; a reply, which loads the detail and polls) and a
    selection start no worker and write to no pane: inside `run_test` after the stop, and after `run_test` has shut
    the app down. A command's return runs as a worker the cancel missed would run it (`__wrapped__`, the method
    behind `_work`); a command started anew starts nothing."""
    fake = FakeApi([summary(A)], details={A: detail(A)})
    app = make_app(fake, tmp_path, streams=True)
    command_body = FactoryTui.run_command.__wrapped__

    async def after_the_stop() -> None:
        before = set(app.workers)
        tracker = Tracker()
        for name, data in (job_status(1, 'running'), task_status(2, 'waiting', 'Approve?')):
            assert app._stream_item(A, tracker, name, data)
        await command_body(app, Command('submit', 'Fail cleanly.', 'runtime'))
        assert app.selected_id == fake.created
        await command_body(app, Command('reply', 'Is it truncated?'))
        app.select_task(B)
        assert app.run_command(Command('help')) is None
        assert app.poll_now() is None
        assert [w for w in app.workers if w not in before] == []

    async with app.run_test(size=(200, 60)) as pilot:
        await until(pilot, lambda: bool(rows(app)) and bool(footer(app)))
        app.stop_work()
        panes = (log_text(app, '#stream'), log_text(app, '#detail'), rows(app), footer(app))
        await after_the_stop()
        await pilot.pause(0.05)
        assert (log_text(app, '#stream'), log_text(app, '#detail'), rows(app), footer(app)) == panes
    assert not app.is_running
    app.api = api_client(fake)  # on_unmount closed the first, so the commands' calls reach the API again
    await after_the_stop()
    await app.api.close()
    submit = {'repo': 'runtime', 'prompt': 'Fail cleanly.', 'source': 'tui'}
    assert fake.sent('POST', '/tasks') == [submit, submit]  # the commands' calls went out, in both rounds
    assert len(fake.sent('POST', f'/tasks/{fake.created}/messages')) == 2


async def test_the_shutdown_stops_the_work_before_the_screens_go(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """D12: `run_test` calls `_shutdown` directly, which removes the screens before Textual cancels the workers and
    stops the timers (8.2.8); the TUI's override stops its work first, once, while the app runs and its panes are
    there. This pins the order against a Textual that changes it."""
    app = make_app(FakeApi(), tmp_path)
    seen: list[tuple[bool, int]] = []
    stop_work = app.stop_work

    def spy() -> None:
        seen.append((app.is_running, len(app.query('#stream'))))
        stop_work()

    monkeypatch.setattr(app, 'stop_work', spy)
    async with app.run_test(size=(200, 60)):
        pass
    assert seen == [(True, 1)]


# --- The app: the input (clients R7) ---


async def test_a_repo_line_starts_a_task_of_the_default_or_the_named_playbook(tmp_path: Path) -> None:
    """R7 (M3, D10): `#<repo>` names no playbook, so the API's default applies; `#<repo>/<playbook>` names one."""
    fake = FakeApi(details={UUID('eeeeeeee-0000-4000-8000-000000000005'): detail(A)})
    app = make_app(fake, tmp_path)
    async with app.run_test(size=(200, 60)) as pilot:
        await send(app, pilot, '#runtime What does the worker do?')
        await send(app, pilot, '#runtime/software-change Fail cleanly.')
        assert fake.sent('POST', '/tasks') == [
            {'repo': 'runtime', 'prompt': 'What does the worker do?', 'source': 'tui'},
            {'repo': 'runtime', 'prompt': 'Fail cleanly.', 'playbook': 'software-change', 'source': 'tui'},
        ]
        assert app.selected_id == fake.created
        text = log_text(app, '#detail')
        assert "Started task eeeeeeee in runtime, of the API's default playbook." in text
        assert 'Started task eeeeeeee in runtime, of software-change.' in text
        assert app.input_history == ['#runtime What does the worker do?', '#runtime/software-change Fail cleanly.']


async def test_a_reply_needs_a_selected_task(tmp_path: Path) -> None:
    fake = FakeApi()
    app = make_app(fake, tmp_path)
    async with app.run_test(size=(200, 60)) as pilot:
        await send(app, pilot, 'Use the main branch.')
        assert 'No task is selected' in log_text(app, '#detail')
        assert not [r for r in fake.requests if r.method == 'POST']


async def test_replies_and_the_slash_commands_go_to_the_selected_task(tmp_path: Path) -> None:
    fake = FakeApi([summary(A)], details={A: detail(A, 'waiting')})
    app = make_app(fake, tmp_path)
    async with app.run_test(size=(200, 60)) as pilot:
        app.select_task(A)
        for line in ('Use the main branch.', '/approve ship it', '/reject', '/go', '/cancel', '/cancel too slow'):
            await send(app, pilot, line)
        assert fake.sent('POST', f'/tasks/{A}/messages') == [{'text': 'Use the main branch.', 'source': 'tui'}]
        assert fake.sent('POST', f'/tasks/{A}/approvals') == [
            {'approved': True, 'text': 'ship it', 'source': 'tui'},
            {'approved': False, 'text': '', 'source': 'tui'},
            {'approved': True, 'text': '', 'source': 'tui'},
        ]
        assert fake.sent('POST', f'/tasks/{A}/cancel') == [
            {'reason': None, 'source': 'tui'},
            {'reason': 'too slow', 'source': 'tui'},
        ]
        text = log_text(app, '#detail')
        assert 'sent to task aaaaaaaa' in text
        assert 'Task aaaaaaaa: approved.' in text
        assert 'Task aaaaaaaa: rejected.' in text
        assert 'Task aaaaaaaa: cancel sent.' in text


async def test_the_apis_refusal_shows_in_the_detail(tmp_path: Path) -> None:
    fake = FakeApi([summary(A)], details={A: detail(A)})
    fake.refuse['POST', f'/tasks/{A}/messages'] = (409, 'the task is running')
    fake.refuse['POST', '/tasks'] = (422, "repo 'nope' is not in the worker's map")
    app = make_app(fake, tmp_path)
    async with app.run_test(size=(200, 60)) as pilot:
        app.select_task(A)
        await until(pilot, lambda: f'task {A}' in log_text(app, '#detail'))
        await send(app, pilot, 'Use the main branch.')
        assert 'The API refused (409): the task is running' in log_text(app, '#detail')
        await send(app, pilot, '#nope do it')
        assert "The API refused (422): repo 'nope' is not in the worker's map" in log_text(app, '#detail')
        assert app.selected_id == A
        # a refusal stays when the detail is drawn again
        await app.load_detail(A).wait()
        assert 'The API refused (409): the task is running' in log_text(app, '#detail')


async def test_an_api_that_does_not_answer_a_command(tmp_path: Path) -> None:
    fake = FakeApi()
    app = make_app(fake, tmp_path)
    async with app.run_test(size=(200, 60)) as pilot:
        fake.down = True
        await send(app, pilot, '#runtime hello')
        assert 'the API at http://api.test does not answer' in log_text(app, '#detail')


async def test_help_and_invalid_lines(tmp_path: Path) -> None:
    app = make_app(FakeApi(), tmp_path)
    async with app.run_test(size=(200, 60)) as pilot:
        app.query_one('#detail', RichLog).clear()
        await send(app, pilot, '/help')
        assert log_text(app, '#detail').splitlines() == list(HELP_LINES)
        await send(app, pilot, '/advance')
        await send(app, pilot, '#runtime')
        text = log_text(app, '#detail')
        assert 'unknown command /advance' in text
        assert '#runtime needs a prompt' in text


async def test_the_history_is_loaded_and_saved(tmp_path: Path) -> None:
    save_history(tmp_path / 'history', ['earlier'])
    app = make_app(FakeApi(), tmp_path)
    async with app.run_test(size=(200, 60)) as pilot:
        prompt = app.query_one('#prompt', HistoryTextArea)
        assert prompt.cmd_history == ['earlier']
        await send(app, pilot, '/help\n')
        await pilot.press('ctrl+up')
        assert prompt.text == '/help'
        await pilot.press('escape')
        assert app.focused is prompt
    assert load_history(tmp_path / 'history') == ['earlier', '/help']


def test_run_tui_starts_the_app_with_source_tui(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    started: list[FactoryTui] = []
    monkeypatch.setattr(tui_app.FactoryTui, 'run', lambda self: started.append(self))
    monkeypatch.setenv('HOME', str(tmp_path))
    assert run_tui('http://api.test:8000', token=API_TOKEN) == 0
    assert started[0].api.url == 'http://api.test:8000'
    assert started[0].api.source == 'tui'
    assert started[0].api.http.headers['authorization'] == f'Bearer {API_TOKEN}'  # clients R13
    assert started[0].history_file == tmp_path / '.srt_history'
    assert run_tui(history_file=tmp_path / 'h', token=API_TOKEN) == 0
    assert started[1].history_file == tmp_path / 'h'


# --- A7 (M5): the API's 401 (clients R13, R6) ---

OTHER_TOKEN = 'other-token-' + 'y' * 32  # the tests' own
REFUSED_TOKEN = TOKEN_REFUSED  # R13's message


def no_token_shown(app: FactoryTui) -> None:
    """R13: the token is in no pane."""
    for text in (log_text(app, '#detail'), log_text(app, '#stream'), footer(app)):
        assert API_TOKEN not in text
        assert OTHER_TOKEN not in text


async def test_a_401_shows_in_the_footer_and_the_poll_goes_on(tmp_path: Path) -> None:
    """A7, R13: the poll's 401 shows in the footer, the TUI's status line, and the poll goes on every `poll_s`; once
    the API takes the token again, the table fills."""
    fake = FakeApi([summary(A)])
    fake.token = OTHER_TOKEN  # the API takes another token than the TUI's
    app = make_app(fake, tmp_path, poll_s=0.05)
    async with app.run_test(size=(200, 50)) as pilot:
        await until(pilot, lambda: footer(app).startswith(f'GET /tasks: {REFUSED_TOKEN}'))
        await until(pilot, lambda: len(fake.sent('GET', '/tasks')) >= 2)
        assert app.query_one('#tasks', DataTable).row_count == 0
        assert f'GET /queues: {REFUSED_TOKEN}' in footer(app)
        no_token_shown(app)
        fake.token = API_TOKEN
        await until(pilot, lambda: app.query_one('#tasks', DataTable).row_count == 1)
        await until(pilot, lambda: footer(app) == queues_str(QUEUES))


async def test_a_commands_401_is_a_notice(tmp_path: Path) -> None:
    """A7, R13: a command's 401 is a notice in the detail pane with R13's message; the TUI goes on."""
    fake = FakeApi([summary(A)], details={A: detail(A)})
    app = make_app(fake, tmp_path)
    async with app.run_test(size=(200, 60)) as pilot:
        app.select_task(A)
        await until(pilot, lambda: f'task {A}' in log_text(app, '#detail'))
        fake.token = OTHER_TOKEN
        await send(app, pilot, '#runtime hello')
        await send(app, pilot, 'Use the main branch.')
        assert log_text(app, '#detail').count(REFUSED_TOKEN) == 2
        assert app.selected_id == A
        no_token_shown(app)
        fake.token = API_TOKEN
        await send(app, pilot, 'Use the main branch.')
        assert 'sent to task aaaaaaaa' in log_text(app, '#detail')


async def test_a_401_ends_the_stream(tmp_path: Path) -> None:
    """A7, R6, R13: the stream's 401 ends it, as a 404 does, with R13's message in the stream pane, and nothing opens
    it again; selecting another task and then this one opens it again."""
    fake = FakeApi(
        [summary(A), summary(B)],
        details={A: detail(A), B: detail(B)},
        events={A: sse(('state', json.dumps(detail(A)))), B: sse(('state', json.dumps(detail(B))))},
    )
    fake.refuse['GET', f'/tasks/{A}/events'] = (401, 'the API asks for its token')
    app = make_app(fake, tmp_path, streams=True, reconnect_s=0.01)
    async with app.run_test(size=(200, 60)) as pilot:
        app.select_task(A)
        await until(pilot, lambda: f'[refused] {REFUSED_TOKEN}' in log_text(app, '#stream'))
        await until(pilot, lambda: not [w for w in app.workers if w.group == 'stream' and w.is_running])
        await pilot.pause(0.05)
        assert len(fake.sent('GET', f'/tasks/{A}/events')) == 1
        no_token_shown(app)
        app.select_task(B)
        await until(pilot, lambda: '[state] task bbbbbbbb' in log_text(app, '#stream'))
        app.select_task(A)
        await until(pilot, lambda: len(fake.sent('GET', f'/tasks/{A}/events')) == 2)
        await until(pilot, lambda: f'[refused] {REFUSED_TOKEN}' in log_text(app, '#stream'))
