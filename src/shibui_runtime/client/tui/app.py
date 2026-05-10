"""Textual App class for the pipeline TUI."""

from __future__ import annotations

import asyncio
import os
from argparse import Namespace
from functools import partial
from typing import ClassVar

import aio_pika
from rich.markdown import Markdown
from rich.text import Text
from textual.app import App
from textual.app import ComposeResult
from textual.binding import BindingType
from textual.widgets import DataTable
from textual.widgets import RichLog
from textual.widgets import Static

from shibui_runtime.client.pipeline_task import PipelineTask
from shibui_runtime.client.pipeline_task import row_to_pipeline_task
from shibui_runtime.client.tui import commands
from shibui_runtime.client.tui import messages
from shibui_runtime.client.tui.format import STATUS_ICONS
from shibui_runtime.client.tui.format import age_str
from shibui_runtime.client.tui.format import format_stage_result
from shibui_runtime.client.tui.format import stage_display
from shibui_runtime.client.tui.widgets import HistoryTextArea
from shibui_runtime.common.constants import DEFAULT_PASS
from shibui_runtime.common.constants import DEFAULT_USER
from shibui_runtime.common.constants import RK_RESPONSE_WILDCARD
from shibui_runtime.common.constants import RK_TEXT
from shibui_runtime.common.constants import RK_THINKING
from shibui_runtime.common.db import TaskStore
from shibui_runtime.common.management_api import get_queue_depth
from shibui_runtime.common.topology import build_queue_bindings
from shibui_runtime.common.topology import declare_topology

HISTORY_FILE = os.path.expanduser('~/.claude_repl_history')
DEPTH_POLL_INTERVAL = 5.0


class PipelineTUI(App[None]):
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
        ('ctrl+d', 'delete_task', 'Delete task'),
    ]

    def __init__(self, host: str) -> None:
        super().__init__()
        self.host = host
        self.pipeline_tasks: dict[str, PipelineTask] = {}
        self.selected_task_id: str | None = None
        self.amqp_conn: aio_pika.abc.AbstractRobustConnection | None = None
        self.channel: aio_pika.abc.AbstractChannel | None = None
        self.exchange: aio_pika.abc.AbstractExchange | None = None
        self.store: TaskStore | None = None
        self.history: list[str] = []
        self.task_stream_buffers: dict[str, list[tuple[str, str]]] = {}
        self._queue_depths_text: str = ''

    def compose(self) -> ComposeResult:
        yield DataTable(id='tasks')
        yield RichLog(id='stream', markup=True)
        yield RichLog(id='detail', markup=True)
        yield Static('', id='queue-depths')
        yield HistoryTextArea(self.history, id='prompt', soft_wrap=True)

    async def on_mount(self) -> None:
        # Load tasks from DB
        self.store = await TaskStore.create()
        rows = await self.store.list_tasks()
        self.pipeline_tasks = {r['correlation_id']: row_to_pipeline_task(r) for r in rows}

        # Set up task table
        table = self.query_one('#tasks', DataTable)
        table.add_columns('', 'Task ID', 'Workflow', 'Repo', 'Stage', 'Iter', 'Age', 'Tags', 'Session')
        table.cursor_type = 'row'
        self._refresh_task_table()

        # Load history
        try:
            with open(HISTORY_FILE) as f:
                self.history.extend(line.rstrip('\n') for line in f if line.strip())
        except FileNotFoundError:
            pass
        inp = self.query_one('#prompt', HistoryTextArea)
        inp.cmd_history_index = len(self.history)

        # Connect to RabbitMQ
        self.amqp_conn = await aio_pika.connect_robust(f'amqp://{DEFAULT_USER}:{DEFAULT_PASS}@{self.host}/')
        self.channel = await self.amqp_conn.channel()

        # Declare pipeline topology
        self.exchange = await declare_topology(self.channel)

        # Exclusive auto-delete queues for TUI-local consumption (results, failures, progress)
        tui_results_q = await self.channel.declare_queue('', exclusive=True, auto_delete=True)
        await tui_results_q.bind(self.exchange, routing_key='task.complete')
        await tui_results_q.consume(partial(messages.on_result, self))

        tui_failures_q = await self.channel.declare_queue('', exclusive=True, auto_delete=True)
        await tui_failures_q.bind(self.exchange, routing_key='task.failed')
        await tui_failures_q.consume(partial(messages.on_failure, self))

        tui_progress_q = await self.channel.declare_queue('', exclusive=True, auto_delete=True)
        await tui_progress_q.bind(self.exchange, routing_key='pipeline.progress')
        await tui_progress_q.consume(partial(messages.on_progress, self))

        tui_response_q = await self.channel.declare_queue('', exclusive=True, auto_delete=True)
        await tui_response_q.bind(self.exchange, routing_key=RK_RESPONSE_WILDCARD)
        await tui_response_q.consume(partial(messages.on_response, self))

        # Thinking/text stream consumers (exclusive per TUI — fan-out, not competing)
        tui_thinking_q = await self.channel.declare_queue('', exclusive=True, auto_delete=True)
        await tui_thinking_q.bind(self.exchange, routing_key=RK_THINKING)
        await tui_thinking_q.consume(partial(messages.on_thinking_msg, self))

        tui_text_q = await self.channel.declare_queue('', exclusive=True, auto_delete=True)
        await tui_text_q.bind(self.exchange, routing_key=RK_TEXT)
        await tui_text_q.consume(partial(messages.on_text_msg, self))

        # Queue depth polling
        self.set_interval(DEPTH_POLL_INTERVAL, self._poll_queue_depths)

        # Welcome — shared source of truth with /help
        for line in commands.help_lines():
            self._emit_detail(line)
        if self.pipeline_tasks:
            self._emit_detail(f'Restored {len(self.pipeline_tasks)} task(s).')
        self.query_one('#prompt', HistoryTextArea).focus()

    # -- Table --

    def _task_icon(self, t: PipelineTask) -> str:
        """Derive the display icon for a task — awaiting_input overrides status."""
        if t.awaiting_input and t.status == 'running':
            return STATUS_ICONS['awaiting']
        return STATUS_ICONS.get(t.status, '?')

    def _refresh_task_table(self) -> None:
        table = self.query_one('#tasks', DataTable)
        table.clear()
        row_index = 0
        selected_row = 0
        for tid in sorted(self.pipeline_tasks, key=lambda t: self.pipeline_tasks[t].created_at, reverse=True):
            t = self.pipeline_tasks[tid]
            icon = self._task_icon(t)
            marker = '>' if tid == self.selected_task_id else ' '
            short_id = tid if len(tid) <= 30 else tid[:27] + '...'
            repo = t.repo or '-'
            stage = stage_display(t.workflow, t.current_stage)
            age = age_str(t.created_at)
            tags = ', '.join(t.tags) if t.tags else '-'
            session = t.session_id[:8] if t.session_id else '-'
            table.add_row(
                f'{marker}{icon}', short_id, t.workflow, repo, stage, str(t.iteration), age, tags, session, key=tid
            )
            if tid == self.selected_task_id:
                selected_row = row_index
            row_index += 1
        if self.selected_task_id and table.row_count > 0:
            table.move_cursor(row=selected_row)

    def on_data_table_row_selected(self, event: DataTable.RowSelected) -> None:
        """When a task row is selected, show its detail."""
        if event.row_key and event.row_key.value:
            self.selected_task_id = event.row_key.value
            self._refresh_task_table()
            self._refresh_stream_pane()
            self._show_task_detail(self.selected_task_id)
            self._update_prompt_placeholder()

    async def action_delete_task(self) -> None:
        """Delete the task at the current DataTable cursor position."""
        table = self.query_one('#tasks', DataTable)
        if table.row_count == 0:
            return

        task_id: str | None = None
        try:
            cell_key = table.coordinate_to_cell_key(table.cursor_coordinate)
            task_id = cell_key.row_key.value
        except Exception:
            task_id = self.selected_task_id

        if not task_id or task_id not in self.pipeline_tasks:
            return

        del self.pipeline_tasks[task_id]
        self.task_stream_buffers.pop(task_id, None)
        if self.selected_task_id == task_id:
            self.selected_task_id = None
            self.query_one('#stream', RichLog).clear()
            self.query_one('#detail', RichLog).clear()
        if self.store:
            await self.store.delete_task(task_id)
        self._refresh_task_table()

    # -- Display --

    def _show_task_detail(self, task_id: str) -> None:
        task = self.pipeline_tasks.get(task_id)
        if not task:
            return
        detail = self.query_one('#detail', RichLog)
        detail.clear()
        detail.write(Text(f'Task: {task.task_id}', style='bold'))
        detail.write(f'Workflow: {task.workflow}  |  Status: {task.status}  |  Iteration: {task.iteration}')
        detail.write(f'Prompt: {task.original_prompt[:200]}')
        if task.repo:
            detail.write(f'Repo: {task.repo}')
        if task.tags:
            detail.write(f'Tags: {", ".join(task.tags)}')

        for stage_name, result_data in task.display_results().items():
            detail.write(Text(f'\n--- {stage_name} ---', style='bold'))
            format_stage_result(detail, result_data)

        # Defer scroll_end until after Textual has finished re-rendering the content,
        # so the viewport correctly shows the last line rather than clipping it.
        self.call_after_refresh(detail.scroll_end)

    def _refresh_stream_pane(self) -> None:
        stream = self.query_one('#stream', RichLog)
        stream.clear()
        if not self.selected_task_id:
            return

        # For brainstorm tasks, show chat history
        task = self.pipeline_tasks.get(self.selected_task_id)
        if task and task.chat_history:
            for entry in task.chat_history:
                role = entry.get('role', 'unknown')
                content = entry.get('content', '')
                if role == 'user':
                    stream.write(Text(f'\nYou: {content}', style='bold'))
                else:
                    stream.write(Text('\nClaude:', style='bold'))
                    stream.write(Markdown(content))
            return

        for chunk_type, content in self.task_stream_buffers.get(self.selected_task_id, []):
            if chunk_type == 'thinking':
                stream.write(Text(content, style='dim'))
            else:
                stream.write(content)

    def _emit_detail(self, msg: str | Text) -> None:
        self.query_one('#detail', RichLog).write(msg)

    def _update_prompt_placeholder(self) -> None:
        """Refresh the status footer (queue depths + awaiting-reply hint)."""
        parts = [self._queue_depths_text] if self._queue_depths_text else []
        if self.selected_task_id:
            t = self.pipeline_tasks.get(self.selected_task_id)
            if t and t.awaiting_input:
                short = self.selected_task_id[:20]
                parts.append(f'reply to {short} @{t.current_stage}')
        self.query_one('#queue-depths', Static).update(' | '.join(parts))

    # -- Queue depth polling --

    async def _poll_queue_depths(self) -> None:
        bindings = build_queue_bindings()
        queue_names = list(bindings.keys())

        depths = await asyncio.to_thread(self._fetch_depths, queue_names)

        parts = []
        for qname, depth in depths.items():
            short = qname.replace('.work', '').replace('.queue', '')
            parts.append(f'{short}: {depth}')
        self._queue_depths_text = ' | '.join(parts)
        self._update_prompt_placeholder()

    @staticmethod
    def _fetch_depths(queue_names: list[str]) -> dict[str, int]:
        result: dict[str, int] = {}
        for qname in queue_names:
            result[qname] = get_queue_depth(qname)
        return result

    # -- Input handling --

    async def on_history_text_area_submitted(self, event: HistoryTextArea.Submitted) -> None:
        line = event.value.strip()
        if not line:
            return
        self.history.append(line)
        event.text_area.cmd_history_index = len(self.history)
        await commands.dispatch(self, line)

    def action_focus_input(self) -> None:
        self.query_one('#prompt', HistoryTextArea).focus()

    # -- Cleanup --

    async def on_unmount(self) -> None:
        if self.store:
            await self.store.close()
        try:
            with open(HISTORY_FILE, 'w') as f:
                for line in self.history[-1000:]:
                    f.write(line + '\n')
        except OSError:
            pass
        if self.amqp_conn:
            await self.amqp_conn.close()


def tui(args: Namespace) -> None:
    """Launch the Textual TUI."""
    app = PipelineTUI(host=args.host)
    app.run()
