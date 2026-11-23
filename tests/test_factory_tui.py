"""The TUI (clients A3): the ported helpers and widget, the input's parsing, and the app on a fake API (httpx's mock
transport) with Textual's test pilot, offline."""

from __future__ import annotations

import asyncio
import contextlib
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
from shibui_runtime.factory.client.show import age_str
from shibui_runtime.factory.client.show import clock
from shibui_runtime.factory.client.show import show_entries
from shibui_runtime.factory.client.tui import app as tui_app
from shibui_runtime.factory.client.tui.app import HELP_LINES
from shibui_runtime.factory.client.tui.app import Command
from shibui_runtime.factory.client.tui.app import FactoryTui
from shibui_runtime.factory.client.tui.app import load_history
from shibui_runtime.factory.client.tui.app import parse_input
from shibui_runtime.factory.client.tui.app import run_tui
from shibui_runtime.factory.client.tui.app import save_history
from shibui_runtime.factory.client.tui.format import STATUS_ICONS
from shibui_runtime.factory.client.tui.format import PaneMarkdown
from shibui_runtime.factory.client.tui.format import StreamWriter
from shibui_runtime.factory.client.tui.format import icon
from shibui_runtime.factory.client.tui.format import one_line
from shibui_runtime.factory.client.tui.format import queues_str
from shibui_runtime.factory.client.tui.format import write_detail
from shibui_runtime.factory.client.tui.format import write_result
from shibui_runtime.factory.client.tui.widgets import HistoryTextArea
from tests.factory_client_api import CREATED
from tests.factory_client_api import FakeApi
from tests.factory_client_api import Script
from tests.factory_client_api import StreamsOnASocket
from tests.factory_client_api import sse
from tests.factory_http import API_TOKEN
from tests.factory_http import SilentStream
from tests.factory_http import serve
from tests.test_factory_srt import EXPECTED_SHOW_LINES
from tests.test_factory_srt import REPLY
from tests.test_factory_srt import SPEC
from tests.test_factory_srt import every_item
from tests.test_factory_srt import full_detail
from tests.test_factory_srt import full_message
from tests.test_factory_srt import job as every_item_job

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


@pytest.fixture
def fake(fake_api: FakeApi) -> FakeApi:
    """The shared fake API (its teardown checks every write's body), with the TUI's queues."""
    fake_api.queues = QUEUES
    return fake_api


def given(
    fake: FakeApi,
    tasks: list[dict[str, Any]] | None = None,
    details: dict[UUID, Any] | None = None,
    events: dict[UUID, Script | list[Script]] | None = None,
) -> FakeApi:
    """The fake API with these answers: GET /tasks, GET /tasks/{id} and the event streams, by task ID."""
    fake.tasks = tasks or []
    fake.details.update(details or {})
    fake.events.update(events or {})
    return fake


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


@contextlib.asynccontextmanager
async def running(app: FactoryTui, size: tuple[int, int] = (200, 60)) -> AsyncIterator[Pilot[None]]:
    """`app.run_test`, its workers cancelled before it leaves (clients D12): `run_test` calls Textual's `_shutdown`
    directly, which removes the screens before the workers stop, where `run_async` stops them first."""
    async with app.run_test(size=size) as pilot:
        try:
            yield pilot
        finally:
            app.workers.cancel_all()
            await pilot.pause()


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
    assert isinstance(log.lines[1], PaneMarkdown)  # D13
    assert log.lines[1].markup == 'It is in `worker/job.py`.\n\n- one\n- two'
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
    assert isinstance(log.lines[1], PaneMarkdown)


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
    assert isinstance(log.lines[header + 1], PaneMarkdown)  # D13: the prompt as Markdown, not an indented line
    assert log.lines[header + 1].markup == 'What does the worker do?'
    assert '  What does the worker do?' not in [str(item) for item in log.lines if isinstance(item, Text)]
    assert '"answer"' not in text  # not as show_lines' JSON
    assert text.endswith('result of job dddddddd attempt 1:\nanswer: Forty-two.')


# --- format: the timeline's entries, the detail pane's Markdown and rules (clients R2, R5, D13) ---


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
    """D13, A6: parsed with HTML off, `<name>` and `task <8 hex>` in prose show as written."""
    assert [line for line in rendered(written_markdown(route, ANGLE_BRACKETS)) if line] == [
        'Look at task <8 hex>.',
        'Then rename <name>.',
    ]


@pytest.mark.parametrize('route', ['message', 'result'])
def test_text_renders_as_markdown_code_keeps_angle_brackets(route: str) -> None:
    """D13, A6: in a code span and in fenced code `<` shows as written, without a backslash."""
    lines = rendered(written_markdown(route, CODE_KEEPS_BRACKETS))
    assert 'Run srt show <8 hex> first.' in lines
    assert '<x>' in [line.strip() for line in lines]
    assert '\\' not in '\n'.join(lines)


def test_markdown_renders_code_blocks_and_keeps_brackets() -> None:
    """D13, A6: code blocks render as they are: a fence in a blockquote, one in a nested list item, an indented code
    block (whose ``` line opens no fence, so the prose after it stays prose, its lines kept), and a fence after a
    `<div>` line, which with HTML off is prose, not an HTML block that would hide the fence; `<a>` and `<div>` keep
    their brackets."""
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
    lines = rendered(PaneMarkdown(text))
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
    """R5, D13: each message's text right after its header line, as PaneMarkdown."""
    log = detail_log()
    texts = [str(item) for item in log.lines]
    for entry in show_entries(full_detail()):
        if entry.kind == 'message' and entry.text:
            after = log.lines[texts.index(entry.header) + 1]
            assert isinstance(after, PaneMarkdown)
            assert after.markup == entry.text
    assert 'Count the files.' not in '\n'.join(str(item) for item in log.lines if isinstance(item, Text))


def test_write_detail_leaves_out_the_spec_under_the_header() -> None:
    """R5, D13: no `spec:` line and none of the spec's lines above the timeline; the spec still shows in its job's
    result, as Markdown."""
    log = detail_log()
    texts = [str(item) for item in log.lines if isinstance(item, Text)]
    assert texts[:6] == [*EXPECTED_SHOW_LINES[:5], message_headers()[0]]  # the header, then the timeline
    assert '  spec:' not in texts
    assert not any(line in text for line in SPEC.splitlines() for text in texts)
    result = [str(item) for item in log.lines].index('result of job 11111111 attempt 1:')
    assert str(log.lines[result + 1]) == 'spec:'
    assert isinstance(log.lines[result + 2], PaneMarkdown)
    assert log.lines[result + 2].markup == SPEC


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
    dropped = {*range(5, 9), 10, 11, *range(24, 29), *range(33, 37), 54, 56}  # the spec, the texts, the result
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
        # clients D17: /go is an unknown command like any other /<word>
        ('/go', Command('invalid', 'unknown command /go; /help lists the commands')),
        ('/go ship it', Command('invalid', 'unknown command /go; /help lists the commands')),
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


async def test_the_table_from_a_get_tasks_answer(tmp_path: Path, fake: FakeApi) -> None:
    given(
        fake,
        [
            summary(A, 'waiting', question='Which branch:\nmain or dev?'),
            summary(B, 'running', age=timedelta(seconds=10)),
            summary(C, 'done', age=timedelta(hours=2)),
        ],
    )
    app = make_app(fake, tmp_path)
    async with running(app, (200, 50)) as pilot:
        await until(pilot, lambda: app.query_one('#tasks', DataTable).row_count == 3)
        waiting = ['  <--', 'aaaaaaaa', 'runtime', 'question', 'answer', 'waiting', '5m ago', '$0.0123']
        assert rows(app) == [  # R5 (M3): the playbook and the phase
            [*waiting, 'Which branch: main or dev?'],
            ['  >>>', 'bbbbbbbb', 'runtime', 'question', 'answer', 'running', 'just now', '$0.0123', ''],
            ['   OK', 'cccccccc', 'runtime', 'question', 'answer', 'done', '2h ago', '$0.0123', ''],
        ]
        await until(pilot, lambda: 'jobs.default' in str(app.query_one('#queue-depths', Static).content))
        assert str(app.query_one('#queue-depths', Static).content) == queues_str(QUEUES)
        assert fake.requests[0][1] == '/tasks?limit=50'
        assert log_text(app, '#detail').splitlines()[0] == HELP_LINES[0]  # the welcome is /help's text


async def test_the_table_keeps_the_cursor_on_its_task(tmp_path: Path, fake: FakeApi) -> None:
    app = make_app(given(fake, [summary(A), summary(B)]), tmp_path)
    async with running(app, (200, 50)) as pilot:
        await until(pilot, lambda: app.query_one('#tasks', DataTable).row_count == 2)
        table = app.query_one('#tasks', DataTable)
        table.move_cursor(row=1)
        app.show_tasks([summary(C), summary(A), summary(B)])
        assert table.cursor_row == 2
        assert [row[1] for row in rows(app)] == ['cccccccc', 'aaaaaaaa', 'bbbbbbbb']


async def test_a_poll_out_of_turn_cancels_an_older_one_still_in_flight(tmp_path: Path, fake: FakeApi) -> None:
    """R6."""
    given(fake, [summary(A)])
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
    async with running(app, (200, 50)) as pilot:
        await until(pilot, lambda: bool(held))
        fake.tasks = [summary(B)]
        app.poll_now()
        await until(pilot, lambda: [row[1] for row in rows(app)] == ['bbbbbbbb'])
        late.set()
        await pilot.pause(0.1)
        assert [row[1] for row in rows(app)] == ['bbbbbbbb']


async def test_an_api_that_does_not_answer_shows_in_the_footer(tmp_path: Path, fake: FakeApi) -> None:
    fake.down = True
    app = make_app(fake, tmp_path)
    async with running(app, (200, 50)) as pilot:
        await until(pilot, lambda: 'GET /queues' in str(app.query_one('#queue-depths', Static).content))
        footer = str(app.query_one('#queue-depths', Static).content)
        assert footer.startswith('GET /tasks: the API at http://api.test does not answer')
        fake.down = False
        fake.tasks = [summary(A)]
        await app.poll()
        assert str(app.query_one('#queue-depths', Static).content) == queues_str(QUEUES)
        assert app.query_one('#tasks', DataTable).row_count == 1


# --- The app: the selected task's detail and stream (clients R5, R6) ---


async def test_selecting_a_row_shows_the_detail(tmp_path: Path, fake: FakeApi) -> None:
    given(
        fake,
        [summary(A), summary(B)],
        details={A: detail(A, 'done', jobs=[job_view('finished', {'answer': 'It runs **one** job.\n\nThen exits.'})])},
    )
    app = make_app(fake, tmp_path)
    async with running(app) as pilot:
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


async def test_the_detail_panes_rule_spans_the_pane(tmp_path: Path, fake: FakeApi) -> None:
    """R5, D13: the rule before a message spans the pane's width, not RichLog's 78-column `min_width`, at which it
    would draw a Rule that it measures 1 column wide."""
    given(fake, [summary(A)], details={A: detail(A, 'done', jobs=[])})
    app = make_app(fake, tmp_path)
    async with running(app) as pilot:
        app.select_task(A)
        await until(pilot, lambda: 'What does the worker do?' in log_text(app, '#detail'))
        pane = app.query_one('#detail', RichLog)
        width = pane.scrollable_content_region.width
        assert width > 78
        assert [strip.text for strip in pane.lines if strip.text and set(strip.text) == {'─'}] == ['─' * width]


async def test_the_stream_of_the_selected_task(tmp_path: Path, fake: FakeApi) -> None:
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
    given(fake, [summary(A)], details={A: detail(A)}, events={A: body})
    app = make_app(fake, tmp_path, streams=True)
    async with running(app) as pilot:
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


async def test_the_stream_pane_writes_every_kind_of_item(
    tmp_path: Path, fake: FakeApi, monkeypatch: pytest.MonkeyPatch
) -> None:
    """R6, A3: the stream pane's lines and their styles, exactly, for every kind of item a stream brings (srt's
    `every_item`, which `srt follow` prints)."""
    written: list[tuple[str, str]] = []
    write = RichLog.write

    def spy(self: RichLog, content: Any, *args: Any, **kwargs: Any) -> RichLog:
        if self.id == 'stream':
            written.append((str(content), str(content.style)))
        return write(self, content, *args, **kwargs)

    monkeypatch.setattr(RichLog, 'write', spy)
    app = make_app(
        given(fake, [summary(A)], {A: detail(A)}, {A: every_item(A)}), tmp_path, streams=True, reconnect_s=0.01
    )
    async with running(app) as pilot:
        app.select_task(A)
        await until(pilot, lambda: any(text.startswith('[task_status #4]') for text, _ in written))
    lease = clock(every_item_job()['lease_until'])
    assert written == [
        ('[state] task aaaaaaaa running (runtime@master), $0.0123, next status #2', 'bold'),
        (f'  job 1234abcd attempt 1 running, worker w1, lease until {lease}', 'bold'),
        ('[thinking] Let me look.', 'dim'),
        ('[text] Found it', ''),
        ('[tool_use #3] Read {"file": "a"}', 'magenta'),
        ('[tool_result #4] Read 1\tx\\n2\ty', 'dim'),
        ('[result_delta] {"answer": "x"}', 'cyan'),
        ('[gap] 1 status event(s) of task aaaaaaaa missed', 'yellow'),
        ('[job_status #3] job 1234abcd attempt 1: finished', 'bold blue'),
        ('[gap] 2 event(s) of job 1234abcd attempt 1 missed', 'yellow'),
        ('[text] after a gap', ''),
        ('[invalid event] text: not an event', 'red'),
        ('[overflow] the stream fell too far behind and was closed', 'yellow'),
        ('[the stream ended] again in 0 s', 'yellow'),
        ('[state] task aaaaaaaa running (runtime@master), $0.0123, next status #4', 'bold'),
        ('[text] again', ''),
        (f"[disconnected] the stream of task {A} dropped: ReadError('reset'); again in 0 s", 'yellow'),
        ("[error] JSONDecodeError('Expecting value: line 1 column 1 (char 0)'); again in 0 s", 'yellow'),
        ("[error] KeyError('state'); again in 0 s", 'yellow'),
        ('[state] task aaaaaaaa running (runtime@master), $0.0123, next status #4', 'bold'),
        ('[task_status #4] waiting: Which branch?', 'bold green'),
    ]


async def test_a_state_the_detail_pane_fails_on_is_named_and_the_stream_goes_on(tmp_path: Path, fake: FakeApi) -> None:
    """R6: a `state` that passes the loop's check (follow.checked_state) but fails in the detail pane is named in
    the stream pane, and the stream goes on: the connection's next event is written, and nothing opens it again."""
    without_source = json.dumps({k: v for k, v in detail(A).items() if k != 'source'})
    given(fake, [summary(A)], {A: detail(A)}, {A: sse(('state', without_source), text_delta(0, 'after it'))})
    app = make_app(fake, tmp_path, streams=True)
    async with running(app) as pilot:
        app.select_task(A)
        await until(pilot, lambda: '[the stream ended]' in log_text(app, '#stream'))
        lines = log_text(app, '#stream').splitlines()
    assert lines[lines.index("[error] KeyError('source')") + 1] == '[text] after it'
    assert lines[0].startswith('[state] task aaaaaaaa running')
    assert len(fake.sent('GET', f'/tasks/{A}/events')) == 1


async def test_another_exception_ends_the_stream_and_the_tui_goes_on(tmp_path: Path, fake: FakeApi) -> None:
    """R6: an exception the loop doesn't name is written as `[error] <repr>` and ends that stream, not the TUI;
    selecting another task and then this one opens it again."""
    given(
        fake,
        [summary(A), summary(B)],
        {A: detail(A), B: detail(B)},
        {A: (sse(('state', json.dumps(detail(A)))), RuntimeError('boom')), B: sse(('state', json.dumps(detail(B))))},
    )
    app = make_app(fake, tmp_path, streams=True, reconnect_s=0.01)
    async with running(app) as pilot:
        app.select_task(A)
        await until(pilot, lambda: "[error] RuntimeError('boom')" in log_text(app, '#stream'))
        await until(pilot, lambda: not [w for w in app.workers if w.group == 'stream' and w.is_running])
        await pilot.pause(0.05)
        assert app.is_running
        assert log_text(app, '#stream').splitlines()[-1] == "[error] RuntimeError('boom')"
        assert len(fake.sent('GET', f'/tasks/{A}/events')) == 1
        app.select_task(B)
        await until(pilot, lambda: '[state] task bbbbbbbb' in log_text(app, '#stream'))
        app.select_task(A)
        await until(pilot, lambda: len(fake.sent('GET', f'/tasks/{A}/events')) == 2)
        await until(pilot, lambda: "[error] RuntimeError('boom')" in log_text(app, '#stream'))


async def test_a_dropped_stream_is_opened_again(tmp_path: Path, fake: FakeApi) -> None:
    """R6: one that never opened too."""
    given(fake, [summary(A)], details={A: detail(A)}, events={A: sse(('state', json.dumps(detail(A))))})
    app = make_app(fake, tmp_path, streams=True, reconnect_s=0.01)
    async with running(app) as pilot:
        fake.down = True
        app.select_task(A)
        await until(pilot, lambda: '[disconnected]' in log_text(app, '#stream'))
        assert 'http://api.test does not answer' in log_text(app, '#stream')  # a refused connection
        fake.down = False
        await until(pilot, lambda: '[state] task aaaaaaaa' in log_text(app, '#stream'))


async def test_a_silent_stream_is_opened_again(tmp_path: Path, fake: FakeApi, monkeypatch: pytest.MonkeyPatch) -> None:
    """A8, D15, R6, on a socket: httpx's mock transport enforces no timeout."""
    # small, with room for the first answer, whose headers the read timeout bounds too (D15)
    monkeypatch.setattr(client_api, 'EVENTS_READ_TIMEOUT_S', 1.0)
    given(fake, [summary(A)], details={A: detail(A)})
    stream = SilentStream(sse(('state', json.dumps(detail(A)))), sse(('state', json.dumps(detail(A, 'done')))))
    async with serve(stream) as base:
        api = ApiClient(base, token=API_TOKEN, source='tui', transport=StreamsOnASocket(fake))
        app = FactoryTui(api, history_file=tmp_path / 'history', poll_s=3600, reconnect_s=0.01, streams=True)
        async with running(app) as pilot:
            app.select_task(A)
            await until(pilot, lambda: '[state] task aaaaaaaa done' in log_text(app, '#stream'))
            text = log_text(app, '#stream')
    first = text.index('[state] task aaaaaaaa running')
    dropped = text.index(f'[disconnected] the stream of task {A} dropped: ReadTimeout')
    assert first < dropped < text.index('[state] task aaaaaaaa done')


async def test_a_stream_the_api_refuses_ends(tmp_path: Path, fake: FakeApi) -> None:
    given(fake, [summary(A)])
    app = make_app(fake, tmp_path, streams=True, reconnect_s=0.01)
    async with running(app) as pilot:
        app.select_task(A)
        await until(pilot, lambda: '[refused] 404: no such task' in log_text(app, '#stream'))
        await until(pilot, lambda: not [w for w in app.workers if w.group == 'stream' and w.is_running])
        assert len(fake.sent('GET', f'/tasks/{A}/events')) == 1
        assert f'GET /tasks/{A}: 404: no such task' in log_text(app, '#detail')


async def test_selecting_another_task_closes_the_first_stream(tmp_path: Path, fake: FakeApi) -> None:
    given(
        fake,
        [summary(A), summary(B)],
        details={A: detail(A), B: detail(B)},
        events={A: sse(('state', json.dumps(detail(A)))), B: sse(('state', json.dumps(detail(B))))},
    )
    app = make_app(fake, tmp_path, streams=True)
    async with running(app) as pilot:
        app.select_task(A)
        await until(pilot, lambda: '[the stream ended]' in log_text(app, '#stream'))
        first = [w for w in app.workers if w.group == 'stream']
        app.select_task(B)
        await until(pilot, lambda: '[state] task bbbbbbbb' in log_text(app, '#stream'))
        assert 'aaaaaaaa' not in log_text(app, '#stream')
        assert all(w.is_cancelled for w in first)


async def test_nothing_writes_to_a_pane_once_the_tui_has_stopped(tmp_path: Path, fake: FakeApi) -> None:
    """R6: once the TUI shuts down, a worker or the poll that is still going writes to no pane. Textual removes the
    screens before it cancels the App's workers and stops its timer, so a `state` from a reopened stream, a detail
    that loads, a notice, the table's and the footer's polls all come after the panes are gone; none raises."""
    given(fake, [summary(A)], details={A: detail(A)})
    app = make_app(fake, tmp_path)
    async with running(app) as pilot:
        app.select_task(A)
        await until(pilot, lambda: f'task {A}' in log_text(app, '#detail'))
    assert not app.is_running
    app._stream_item(A, detail(A))
    app.show_detail(detail(A))
    app.notice('after the end')
    app.show_tasks([summary(B)])
    await app.refresh_tasks()  # the API client is closed: the error path, into the footer
    await app.refresh_queues()


PANES = {'stream', 'detail', 'tasks', 'queue-depths'}


async def test_the_tui_quits_through_textuals_own_path(
    tmp_path: Path, fake: FakeApi, monkeypatch: pytest.MonkeyPatch
) -> None:
    """D12, R6: Textual's production path (`run_async`, which `App.run` and `srt tui` take) stops the TUI's work as it
    quits, with a stream held open and the poll's timer running: `run_async` returns without an exception, no worker
    of the app runs afterwards, no poll reaches the API after the quit but one already in flight, and nothing is
    written to a pane once `is_running` went False."""
    written: list[bool] = []  # `is_running` at each write to a pane

    def spying(original: Any) -> Any:
        def spy(self: Any, *args: Any, **kwargs: Any) -> Any:
            if self.id in PANES:
                written.append(app.is_running)
            return original(self, *args, **kwargs)

        return spy

    for widget, name in ((RichLog, 'write'), (Static, 'update'), (DataTable, 'add_row')):
        monkeypatch.setattr(widget, name, spying(getattr(widget, name)))

    async def held_open() -> AsyncIterator[bytes]:
        yield sse(('state', json.dumps(detail(A))))
        await asyncio.Event().wait()

    app = make_app(given(fake, [summary(A)], {A: detail(A)}, {A: held_open}), tmp_path, streams=True, poll_s=0.05)
    polls_at_the_quit: list[int] = []

    async def quit_after_the_stream_and_three_polls(pilot: Pilot[None]) -> None:
        app.select_task(A)
        await until(pilot, lambda: '[state]' in log_text(app, '#stream'))
        await until(pilot, lambda: len(fake.sent('GET', '/tasks')) >= 3)  # the start's poll, then the timer's
        assert [w.group for w in app.workers if w.is_running and w.group == 'stream'] == ['stream']
        polls_at_the_quit.append(len(fake.sent('GET', '/tasks')))
        app.exit()

    result = await asyncio.wait_for(
        app.run_async(headless=True, size=(200, 60), auto_pilot=quit_after_the_stream_and_three_polls), 10
    )
    assert result is None
    assert not [w for w in app.workers if w.is_running]
    assert len(fake.sent('GET', '/tasks')) <= polls_at_the_quit[0] + 1  # one poll may have been in flight
    requests = len(fake.requests)
    await asyncio.sleep(0.3)  # six of the timer's intervals
    assert len(fake.requests) == requests
    assert written
    assert all(written)


def footer(app: FactoryTui) -> str:
    return str(app.query_one('#queue-depths', Static).content)


# --- The app: the input (clients R7) ---


async def test_a_repo_line_starts_a_task_of_the_default_or_the_named_playbook(tmp_path: Path, fake: FakeApi) -> None:
    """R7 (M3, D10): `#<repo>` names no playbook, so the API's default applies; `#<repo>/<playbook>` names one."""
    given(fake, details={CREATED: detail(A)})
    app = make_app(fake, tmp_path)
    async with running(app) as pilot:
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


async def test_a_reply_needs_a_selected_task(tmp_path: Path, fake: FakeApi) -> None:
    app = make_app(fake, tmp_path)
    async with running(app) as pilot:
        await send(app, pilot, 'Use the main branch.')
        assert 'No task is selected' in log_text(app, '#detail')
        assert not fake.posted()


async def test_replies_and_the_slash_commands_go_to_the_selected_task(tmp_path: Path, fake: FakeApi) -> None:
    given(fake, [summary(A)], details={A: detail(A, 'waiting')})
    app = make_app(fake, tmp_path)
    async with running(app) as pilot:
        app.select_task(A)
        for line in ('Use the main branch.', '/approve ship it', '/reject', '/go', '/cancel', '/cancel too slow'):
            await send(app, pilot, line)
        assert fake.sent('POST', f'/tasks/{A}/messages') == [{'text': 'Use the main branch.', 'source': 'tui'}]
        assert fake.sent('POST', f'/tasks/{A}/approvals') == [
            {'approved': True, 'text': 'ship it', 'source': 'tui'},
            {'approved': False, 'text': '', 'source': 'tui'},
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
        assert 'unknown command /go' in text  # clients D17: /go posts nothing


async def test_the_apis_refusal_shows_in_the_detail(tmp_path: Path, fake: FakeApi) -> None:
    given(fake, [summary(A)], details={A: detail(A)})
    fake.refuse['POST', f'/tasks/{A}/messages'] = (409, 'the task is running')
    fake.refuse['POST', '/tasks'] = (422, "repo 'nope' is not in the worker's map")
    app = make_app(fake, tmp_path)
    async with running(app) as pilot:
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


async def test_an_api_that_does_not_answer_a_command(tmp_path: Path, fake: FakeApi) -> None:
    app = make_app(fake, tmp_path)
    async with running(app) as pilot:
        fake.down = True
        await send(app, pilot, '#runtime hello')
        assert 'the API at http://api.test does not answer' in log_text(app, '#detail')


async def test_help_and_invalid_lines(tmp_path: Path, fake: FakeApi) -> None:
    app = make_app(fake, tmp_path)
    async with running(app) as pilot:
        app.query_one('#detail', RichLog).clear()
        await send(app, pilot, '/help')
        assert log_text(app, '#detail').splitlines() == list(HELP_LINES)
        await send(app, pilot, '/advance')
        await send(app, pilot, '#runtime')
        text = log_text(app, '#detail')
        assert 'unknown command /advance' in text
        assert '#runtime needs a prompt' in text


async def test_the_history_is_loaded_and_saved(tmp_path: Path, fake: FakeApi) -> None:
    save_history(tmp_path / 'history', ['earlier'])
    app = make_app(fake, tmp_path)
    async with running(app) as pilot:
        prompt = app.query_one('#prompt', HistoryTextArea)
        assert prompt.cmd_history == ['earlier']
        await send(app, pilot, '/help\n')
        await pilot.press('ctrl+up')
        assert prompt.text == '/help'
        await pilot.press('escape')
        assert app.focused is prompt
    assert load_history(tmp_path / 'history') == ['earlier', '/help']


async def test_run_tui_runs_the_app_on_srts_client(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, fake: FakeApi
) -> None:
    """R5: `run_tui` runs the TUI through Textual's `run_async` on the client `srt` built (source `tui`, the token),
    its history in ~/.srt_history; 0 when it ends."""
    started: list[FactoryTui] = []

    async def run_async(self: FactoryTui, **kwargs: Any) -> None:
        started.append(self)

    monkeypatch.setattr(tui_app.FactoryTui, 'run_async', run_async)
    monkeypatch.setenv('HOME', str(tmp_path))
    api = api_client(fake)
    try:
        assert await run_tui(api) == 0
    finally:
        await api.close()
    [app] = started
    assert app.api is api
    assert app.history_file == tmp_path / '.srt_history'


# --- A7 (M5): the API's 401 (clients R13, R6) ---

OTHER_TOKEN = 'other-token-' + 'y' * 32  # the tests' own
REFUSED_TOKEN = TOKEN_REFUSED  # R13's message


def no_token_shown(app: FactoryTui) -> None:
    """R13: the token is in no pane."""
    for text in (log_text(app, '#detail'), log_text(app, '#stream'), footer(app)):
        assert API_TOKEN not in text
        assert OTHER_TOKEN not in text


async def test_a_401_shows_in_the_footer_and_the_poll_goes_on(tmp_path: Path, fake: FakeApi) -> None:
    """A7, R13: the poll's 401 shows in the footer, the TUI's status line, and the poll goes on every `poll_s`; once
    the API takes the token again, the table fills."""
    given(fake, [summary(A)])
    fake.token = OTHER_TOKEN  # the API takes another token than the TUI's
    app = make_app(fake, tmp_path, poll_s=0.05)
    async with running(app, (200, 50)) as pilot:
        await until(pilot, lambda: footer(app).startswith(f'GET /tasks: {REFUSED_TOKEN}'))
        await until(pilot, lambda: len(fake.sent('GET', '/tasks')) >= 2)
        assert app.query_one('#tasks', DataTable).row_count == 0
        assert f'GET /queues: {REFUSED_TOKEN}' in footer(app)
        no_token_shown(app)
        fake.token = API_TOKEN
        await until(pilot, lambda: app.query_one('#tasks', DataTable).row_count == 1)
        await until(pilot, lambda: footer(app) == queues_str(QUEUES))


async def test_a_commands_401_is_a_notice(tmp_path: Path, fake: FakeApi) -> None:
    """A7, R13: a command's 401 is a notice in the detail pane with R13's message; the TUI goes on."""
    given(fake, [summary(A)], details={A: detail(A)})
    app = make_app(fake, tmp_path)
    async with running(app) as pilot:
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


async def test_a_401_ends_the_stream(tmp_path: Path, fake: FakeApi) -> None:
    """A7, R6, R13: the stream's 401 ends it, as a 404 does, with R13's message in the stream pane, and nothing opens
    it again; selecting another task and then this one opens it again."""
    given(
        fake,
        [summary(A), summary(B)],
        details={A: detail(A), B: detail(B)},
        events={A: sse(('state', json.dumps(detail(A)))), B: sse(('state', json.dumps(detail(B))))},
    )
    fake.refuse['GET', f'/tasks/{A}/events'] = (401, 'the API asks for its token')
    app = make_app(fake, tmp_path, streams=True, reconnect_s=0.01)
    async with running(app) as pilot:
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
