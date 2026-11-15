"""The TUI, `srt tui` (clients R5 to R8, D3, D4): the old pipeline TUI's layout (945bbc7), as an HTTP and SSE client of
the API (clients D6). The task table comes from GET /tasks and the footer from GET /queues, every 5 seconds; the
selected task's stream and detail come from GET /tasks/{id}/events and GET /tasks/{id}; the input starts tasks,
replies, approves, rejects and cancels."""

from __future__ import annotations

import asyncio
import functools
import json
import re
from collections.abc import Callable
from collections.abc import Coroutine
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from typing import ClassVar
from typing import Concatenate
from typing import Literal
from uuid import UUID

from pydantic import ValidationError
from rich.text import Text
from textual import work
from textual.app import App
from textual.app import ComposeResult
from textual.binding import BindingType
from textual.timer import Timer
from textual.widget import Widget
from textual.widgets import DataTable
from textual.widgets import RichLog
from textual.widgets import Static
from textual.worker import Worker

from shibui_runtime.factory import contracts as c
from shibui_runtime.factory.api_client import ApiClient
from shibui_runtime.factory.api_client import ApiError
from shibui_runtime.factory.api_client import ApiTokenError
from shibui_runtime.factory.api_client import ApiUnavailableError
from shibui_runtime.factory.client.follow import EVENTS
from shibui_runtime.factory.client.follow import RECONNECT_S
from shibui_runtime.factory.client.follow import Tracker
from shibui_runtime.factory.client.follow import short
from shibui_runtime.factory.client.tui.format import StreamWriter
from shibui_runtime.factory.client.tui.format import age_str
from shibui_runtime.factory.client.tui.format import cost_str
from shibui_runtime.factory.client.tui.format import icon
from shibui_runtime.factory.client.tui.format import one_line
from shibui_runtime.factory.client.tui.format import queues_str
from shibui_runtime.factory.client.tui.format import write_detail
from shibui_runtime.factory.client.tui.widgets import HistoryTextArea

HISTORY_FILE_NAME = '.srt_history'  # in the home directory (clients R5)
HISTORY_KEPT = 1000
NOTICES_KEPT = 20
POLL_S = 5.0  # clients D4, R5

HELP_LINES = (
    'srt tui: Ctrl+Enter (or Ctrl+J) sends, Enter is a newline, Ctrl+Up/Down the history, Tab the next pane, '
    'Escape the input, Ctrl+Q quits',
    "  #<repo> <prompt>     start a task in <repo> of the API's default playbook (question, unless the API's "
    'FACTORY_DEFAULT_PLAYBOOK names another)',
    '  #<repo>/<playbook> <prompt>   start one of that playbook, e.g. #runtime/software-change <the task>',
    '  <text>               reply to the selected task (Enter or a click on its row selects it)',
    "  /approve [<text>]    approve the job the selected task's question names; /go is the same",
    '  /reject [<text>]     reject it',
    '  /cancel [<reason>]   cancel the selected task',
    '  /help                this list',
)

CommandKind = Literal['submit', 'reply', 'approve', 'reject', 'cancel', 'help', 'invalid', 'empty']
_SLASH_KINDS: dict[str, CommandKind] = {
    'approve': 'approve',
    'go': 'approve',  # clients D10: `/go` is `/approve`
    'reject': 'reject',
    'cancel': 'cancel',
    'help': 'help',
}
_REPO_LINE = re.compile(r'#([A-Za-z0-9][\w.-]*)(?:/([A-Za-z0-9][\w.-]*))?(?:\s+(.*))?', re.DOTALL)
_SLASH_LINE = re.compile(r'/(\w+)(?:\s+(.*))?', re.DOTALL)


@dataclass(frozen=True)
class Command:
    """A line of input (clients R7): its kind, its text (the prompt, the reply, the note or the reason; for `invalid`
    what is wrong), and for `submit` the repo and the playbook it names (none: the API's default)."""

    kind: CommandKind
    text: str = ''
    repo: str | None = None
    playbook: str | None = None


def parse_input(line: str) -> Command:
    """clients R7: `#<repo> <prompt>` starts a task of the API's default playbook, `#<repo>/<playbook> <prompt>` one
    of that playbook; `/approve [<text>]` (or `/go`), `/reject [<text>]`, `/cancel [<reason>]` and `/help`; another
    `/<word>` is unknown; any other text replies to the selected task. Only a line that starts with `#<repo>` or
    `/<word>` is a command, so `# a heading` and `/etc/hosts is wrong` are replies."""
    line = line.strip()
    if not line:
        return Command('empty')
    if match := _REPO_LINE.fullmatch(line):
        repo, playbook, prompt = match.group(1), match.group(2), (match.group(3) or '').strip()
        if not prompt:
            named = f'#{repo}/{playbook}' if playbook else f'#{repo}'
            return Command('invalid', f'{named} needs a prompt: #<repo>[/<playbook>] <prompt>')
        return Command('submit', prompt, repo, playbook)
    if match := _SLASH_LINE.fullmatch(line):
        name, rest = match.group(1), (match.group(2) or '').strip()
        if name in _SLASH_KINDS:
            return Command(_SLASH_KINDS[name], rest)
        return Command('invalid', f'unknown command /{name}; /help lists the commands')
    return Command('reply', line)


def load_history(path: Path) -> list[str]:
    """The input's history: one entry per line, as JSON, so an entry keeps its newlines; a plain line (an older file)
    is taken as it is."""
    try:
        lines = path.read_text().splitlines()
    except OSError:
        return []
    entries = []
    for line in lines:
        if not line.strip():
            continue
        try:
            entry = json.loads(line)
        except ValueError:
            entry = line
        entries.append(entry if isinstance(entry, str) else line)
    return entries


def save_history(path: Path, entries: list[str]) -> None:
    try:
        path.write_text(''.join(json.dumps(entry) + '\n' for entry in entries[-HISTORY_KEPT:]))
    except OSError:
        pass


type _TuiMethod[**P] = Callable[Concatenate[FactoryTui, P], Coroutine[Any, Any, None]]
type _Starter[**P] = Callable[Concatenate[FactoryTui, P], Worker[None] | None]


def _work[**P](*, group: str, exclusive: bool = False) -> Callable[[_TuiMethod[P]], _Starter[P]]:
    """clients R6 (D12): Textual's `work`, behind the one check every worker of the TUI passes: once the TUI has begun
    to quit (`FactoryTui.stop_work`), the method starts no worker and returns None."""

    def decorator(method: _TuiMethod[P]) -> _Starter[P]:
        starter = work(method, group=group, exclusive=exclusive)

        @functools.wraps(method)
        def start(self: FactoryTui, *args: P.args, **kwargs: P.kwargs) -> Worker[None] | None:
            if self._stopping:
                return None
            return starter(self, *args, **kwargs)

        return start

    return decorator


class FactoryTui(App[None]):
    """clients R5: the task table, the selected task's stream and detail, the queue depths, the input.

    `poll_s` (the table and the footer, D4) and `reconnect_s` (a dropped stream, R6) are the spec's 5 and 2 seconds;
    `streams=False` opens no stream (the tests)."""

    TITLE = 'srt'
    CSS = """
    #tasks {
        height: auto;
        max-height: 10;
        border: solid $primary;
    }
    #stream {
        height: 1fr;
        border: solid $secondary;
    }
    #detail {
        height: 2fr;
        border: solid $accent;
        padding-bottom: 1;
    }
    RichLog:focus {
        border: solid $success;
    }
    #queue-depths {
        height: 1;
        background: $surface;
        color: $text-muted;
    }
    #prompt {
        dock: bottom;
        height: auto;
        min-height: 1;
        max-height: 10;
        border: solid $primary;
    }
    #prompt:focus {
        border: solid $success;
    }
    """
    BINDINGS: ClassVar[list[BindingType]] = [
        ('ctrl+q', 'quit', 'Quit'),
        ('escape', 'focus_input', 'Focus input'),
    ]

    def __init__(
        self,
        api: ApiClient,
        *,
        history_file: Path,
        poll_s: float = POLL_S,
        reconnect_s: float = RECONNECT_S,
        streams: bool = True,
    ) -> None:
        super().__init__()
        self.api = api
        self.history_file = history_file
        self.poll_s = poll_s
        self.reconnect_s = reconnect_s
        self.streams = streams
        self.input_history: list[str] = []
        self.task_rows: dict[str, dict[str, Any]] = {}  # the last GET /tasks, by ID, newest first
        self.selected_id: UUID | None = None
        self.notices: list[Text] = []  # what the detail pane says besides the timeline, kept over its refreshes
        self.writer: StreamWriter | None = None
        self._shown_rows: list[tuple[str, ...]] = []
        self._queues_text = ''
        self._poll_error = ''
        self._stopping = False  # set by stop_work when the TUI begins to quit (R6, D12)
        self._poll_timer: Timer | None = None

    def compose(self) -> ComposeResult:
        yield DataTable(id='tasks', cursor_type='row')
        yield RichLog(id='stream', wrap=True)
        yield RichLog(id='detail', wrap=True)
        yield Static('', id='queue-depths')
        yield HistoryTextArea(self.input_history, id='prompt', soft_wrap=True)

    def on_mount(self) -> None:
        table = self.query_one('#tasks', DataTable)
        table.add_columns('', 'Task', 'Repo', 'Playbook', 'Phase', 'State', 'Age', 'Cost', 'Question')
        self.input_history.extend(load_history(self.history_file))
        prompt = self.query_one('#prompt', HistoryTextArea)
        prompt.cmd_history_index = len(self.input_history)
        prompt.focus()
        self.writer = StreamWriter(_PaneLog(self, '#stream'))
        for line in HELP_LINES:
            self.notice(line)
        if not self._stopping:
            self._poll_timer = self.set_interval(self.poll_s, self.poll)
        self.poll_now()

    async def on_unmount(self) -> None:
        self.workers.cancel_all()
        save_history(self.history_file, self.input_history)
        await self.api.close()

    def stop_work(self) -> None:
        """clients R6 (D12): when the TUI begins to quit, its own work stops: the poll timer stopped, every worker of
        the App cancelled, and from then on no new worker started (`_work`) and no pane written (`_pane`).
        Idempotent."""
        self._stopping = True
        if self._poll_timer is not None:
            self._poll_timer.stop()
        self.workers.cancel_all()

    async def _shutdown(self) -> None:
        """clients D12: the TUI's work stops first, then Textual's shutdown runs. In Textual 8.2.8 (uv.lock pins it)
        `run` ends the message loop, cancels the App's workers and stops its timers before it calls `_shutdown`, but
        `run_test` calls `_shutdown` directly, which removes the screens before the workers and the timers stop. The
        start of `_shutdown` is the one point both pass before the screens go: `exit()` isn't on `run_test`'s path,
        and the App's `on_unmount` comes after the screens are removed. A test pins the order."""
        self.stop_work()
        await super()._shutdown()

    def _pane[W: Widget](self, selector: str, kind: type[W]) -> W | None:
        """A pane to write to, or none once the TUI has begun to quit or stopped running (clients R6): every write of a
        worker, of the poll's timer and of the stream goes through here. `stop_work` comes first (D12); the check of
        `is_running` stays as a second line: Textual's `_shutdown` (8.2.8) sets it False before it removes the
        screens, so a write that comes then finds no pane."""
        if self._stopping or not self.is_running:
            return None
        return self.query_one(selector, kind)

    # -- The table and the footer (clients D4, R5, R6) --

    async def poll(self) -> None:
        """Every `poll_s`, from the timer, which waits for it."""
        await self.refresh_tasks()
        await self.refresh_queues()

    @_work(group='poll', exclusive=True)
    async def poll_now(self) -> None:
        """A poll out of turn: at the start, after a status event and after a command. Exclusive (R6): a newer one
        cancels one still in flight, so an older answer can't overwrite a newer one."""
        await self.poll()

    async def refresh_tasks(self) -> None:
        try:
            tasks = await self.api.tasks()
        except Exception as e:  # the API down or refusing: said in the footer, and the next poll tries again
            self._poll_error = f'GET /tasks: {_reason(e)}'
        else:
            self._poll_error = ''
            self.show_tasks(tasks)
        self._show_footer()

    async def refresh_queues(self) -> None:
        try:
            self._queues_text = queues_str(await self.api.queues())
        except Exception as e:
            self._queues_text = f'GET /queues: {_reason(e)}'
        self._show_footer()

    def _show_footer(self) -> None:
        parts = [p for p in (self._poll_error, self._queues_text) if p]
        footer = self._pane('#queue-depths', Static)
        if footer is not None:
            footer.update(Text(' | '.join(parts)))

    def _row(self, task: dict[str, Any]) -> tuple[str, ...]:
        marker = '>' if self.selected_id is not None and task['id'] == str(self.selected_id) else ' '
        return (
            f'{marker} {icon(task["state"])}',
            short(task['id']),
            task['repo'],
            task.get('playbook') or '-',
            task.get('phase') or '-',
            task['state'],
            age_str(task.get('created_at')),
            cost_str(task.get('cost_usd')),
            one_line(task.get('question')),
        )

    def show_tasks(self, tasks: list[dict[str, Any]]) -> None:
        """The table from a GET /tasks answer (api R7); the cursor stays on its task."""
        self.task_rows = {task['id']: task for task in tasks}
        rows = [self._row(task) for task in tasks]
        if rows == self._shown_rows:
            return
        table = self._pane('#tasks', DataTable)
        if table is None:
            return
        self._shown_rows = rows
        cursor_key = None
        if table.row_count:
            cursor_key = table.coordinate_to_cell_key(table.cursor_coordinate).row_key.value
        table.clear()
        for task, row in zip(tasks, rows, strict=True):
            table.add_row(*(Text(cell) for cell in row), key=task['id'])
        if cursor_key in self.task_rows:
            table.move_cursor(row=table.get_row_index(cursor_key))

    def on_data_table_row_selected(self, event: DataTable.RowSelected) -> None:
        if event.row_key.value:
            self.select_task(UUID(event.row_key.value))

    # -- The selected task (clients R5, R6) --

    def select_task(self, task_id: UUID) -> None:
        """Its detail is fetched; its stream opens, and the previous task's closes (an exclusive worker)."""
        if task_id != self.selected_id:
            self.selected_id = task_id
            self.notices.clear()
            stream = self._pane('#stream', RichLog)
            if stream is not None:
                stream.clear()
            self.writer = StreamWriter(_PaneLog(self, '#stream'))
            if self.streams:
                self.follow(task_id)
            self._shown_rows = []
            self.show_tasks(list(self.task_rows.values()))
        self.load_detail(task_id)

    @_work(group='detail', exclusive=True)
    async def load_detail(self, task_id: UUID) -> None:
        try:
            task = await self.api.task(task_id)
        except Exception as e:
            if task_id == self.selected_id:
                self.notice(f'GET /tasks/{task_id}: {_reason(e)}', 'red')
            return
        if task_id == self.selected_id:
            self.show_detail(task)

    def show_detail(self, task: dict[str, Any]) -> None:
        detail = self._pane('#detail', RichLog)
        if detail is None:
            return
        detail.clear()
        write_detail(detail, task)
        for notice in self.notices:
            detail.write(notice)
        self.call_after_refresh(detail.scroll_end)

    def notice(self, text: str, style: str = '') -> None:
        """A line in the detail pane: /help, a refusal, an error."""
        line = Text(text, style=style)
        self.notices.append(line)
        del self.notices[:-NOTICES_KEPT]
        detail = self._pane('#detail', RichLog)
        if detail is not None:
            detail.write(line)

    @_work(group='stream', exclusive=True)
    async def follow(self, task_id: UUID) -> None:
        """clients R6: the stream as R2's `follow` reads it (follow.follow), not ending at a task's final state: a
        `state` shows its summary and the detail, the deltas go inline, a gap is named; `overflow`, a dropped stream
        (D15: a silent one too), one that never opened or an answer of 500 or above opens it again after `reconnect_s`.
        The API's 404, its 401 (the token, R13), or the selection of another task, ends it, and so does the TUI's
        shutdown (R6); selecting another task and then this one opens it again. A status event refreshes the detail and
        the table."""
        tracker = Tracker()
        while task_id == self.selected_id and self.is_running:
            try:
                async for name, data in self.api.events(task_id):
                    if task_id != self.selected_id or not self.is_running:
                        return
                    if not self._stream_item(task_id, tracker, name, data):
                        break
                self._stream_line(task_id, f'[the stream ended] again in {self.reconnect_s:.0f} s')
            except ApiError as e:  # 404: no such task; asking again won't change that
                self._stream_line(task_id, f'[refused] {e.status}: {e.detail}')
                return
            except ApiTokenError as e:  # R13: the token, found once per run; asking again won't change that either
                self._stream_line(task_id, f'[refused] {e}')
                return
            except ApiUnavailableError as e:  # the connection failed or dropped, or the API answered 500 or above
                self._stream_line(task_id, f'[disconnected] {e}; again in {self.reconnect_s:.0f} s')
            except Exception as e:  # e.g. a `state` that isn't JSON: named, and the stream opened again
                self._stream_line(task_id, f'[error] {e!r}; again in {self.reconnect_s:.0f} s')
            await asyncio.sleep(self.reconnect_s)

    def _stream_line(self, task_id: UUID, text: str) -> None:
        if task_id == self.selected_id and self.writer is not None:
            self.writer.line(Text(text, style='yellow'))

    def _stream_item(self, task_id: UUID, tracker: Tracker, name: str, data: str) -> bool:
        """One item of the stream; False at `overflow`, after which the API closes the stream (api R17)."""
        writer = self.writer
        assert writer is not None
        if name == 'state':
            state = json.loads(data)
            tracker.state(state)
            writer.state(state)
            self.show_detail(state)  # the `state` is the timeline, as GET /tasks/{id} gives it (api R15)
            return True
        if name == 'overflow':
            writer.line(Text('[overflow] the stream fell too far behind and was closed', style='yellow'))
            return False
        try:
            event = EVENTS.validate_json(data)
        except ValidationError:
            writer.line(Text(f'[invalid event] {name}: {data[:200]}', style='red'))
            return True
        new, gap = tracker.check(event)
        if gap:
            writer.line(Text(f'[gap] {gap}', style='yellow'))
        if new:
            writer.event(event)
            if isinstance(event, c.JobStatus | c.TaskStatus):
                writer.flush()
                self.load_detail(task_id)
                self.poll_now()
        return True

    # -- The input (clients R7) --

    def on_history_text_area_submitted(self, event: HistoryTextArea.Submitted) -> None:
        line = event.value.strip()
        if not line:
            return
        self.input_history.append(line)
        event.text_area.cmd_history_index = len(self.input_history)
        self.run_command(parse_input(line))

    @_work(group='command')
    async def run_command(self, command: Command) -> None:
        """A line of input, sent with `source` `tui` (the ApiClient's); the API's refusals show in the detail pane."""
        if command.kind == 'empty':
            return
        if command.kind == 'help':
            for line in HELP_LINES:
                self.notice(line)
            return
        if command.kind == 'invalid':
            self.notice(command.text, 'red')
            return
        task_id = self.selected_id
        if command.kind != 'submit' and task_id is None:
            self.notice('No task is selected: select one in the table, or start one with #<repo> <prompt>.', 'yellow')
            return
        try:
            if command.kind == 'submit':
                assert command.repo is not None
                request = {'repo': command.repo, 'prompt': command.text}
                if command.playbook:
                    request['playbook'] = command.playbook  # R7: none named, the API's default applies
                task_id = await self.api.submit(request)
                self.select_task(task_id)
                playbook = command.playbook or "the API's default playbook"
                self.notice(f'Started task {short(task_id)} in {command.repo}, of {playbook}.', 'green')
            else:
                assert task_id is not None
                await self._send(command, task_id)
                self.load_detail(task_id)
        except ApiError as e:
            self.notice(f'The API refused ({e.status}): {e.detail}', 'red')
            return
        except Exception as e:  # ApiUnavailableError: the API doesn't answer, or answers 500 or above
            self.notice(_reason(e), 'red')
            return
        self.poll_now()

    async def _send(self, command: Command, task_id: UUID) -> None:
        if command.kind == 'reply':
            message_id = await self.api.reply(task_id, command.text)
            self.notice(f'Reply {short(message_id)} sent to task {short(task_id)}.', 'green')
        elif command.kind in ('approve', 'reject'):
            await self.api.approve(task_id, command.kind == 'approve', command.text)
            self.notice(f'Task {short(task_id)}: {"approved" if command.kind == "approve" else "rejected"}.', 'green')
        elif command.kind == 'cancel':
            await self.api.cancel(task_id, command.text or None)
            self.notice(f'Task {short(task_id)}: cancel sent.', 'green')

    def action_focus_input(self) -> None:
        self.query_one('#prompt', HistoryTextArea).focus()


class _PaneLog:
    """The stream pane as the StreamWriter writes to it (clients R6): its RichLog looked up at each write, through
    `FactoryTui._pane`, so nothing is written once the TUI has begun to quit (D12)."""

    def __init__(self, app: FactoryTui, selector: str) -> None:
        self.app = app
        self.selector = selector

    def write(self, item: Any) -> None:
        log = self.app._pane(self.selector, RichLog)
        if log is not None:
            log.write(item)


def _reason(error: Exception) -> str:
    if isinstance(error, ApiError):
        return f'{error.status}: {error.detail}'
    return str(error) or repr(error)


def run_tui(url: str | None = None, history_file: Path | None = None, *, token: str) -> int:
    """`srt tui` (clients R5): the TUI on the API at `url` (default FACTORY_API_URL), sending `source` `tui` (R7) and
    the API's token, which `srt` found before Textual started (R13, D14); the history in ~/.srt_history unless
    `history_file` is given. 0 when Christian quits."""
    api = ApiClient(url, token=token, source='tui')
    app = FactoryTui(api, history_file=history_file or Path.home() / HISTORY_FILE_NAME)
    app.run()
    return app.return_code or 0
