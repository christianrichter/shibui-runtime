"""Textual App class for the pipeline TUI."""

from __future__ import annotations

import asyncio
import os
from argparse import Namespace
from functools import partial
from typing import Any
from typing import ClassVar

import aio_pika
from rich.markdown import Markdown
from rich.text import Text
from textual.app import App
from textual.app import ComposeResult
from textual.binding import BindingType
from textual.widgets import DataTable
from textual.widgets import Input
from textual.widgets import RichLog
from textual.widgets import Static

from shibui_runtime.client.pipeline_task import PipelineTask
from shibui_runtime.client.pipeline_task import load_pipeline_state
from shibui_runtime.client.pipeline_task import save_pipeline_state
from shibui_runtime.client.tui import commands
from shibui_runtime.client.tui import messages
from shibui_runtime.client.tui.format import STATUS_ICONS
from shibui_runtime.client.tui.format import age_str
from shibui_runtime.client.tui.format import stage_display
from shibui_runtime.client.tui.widgets import HistoryInput
from shibui_runtime.client.tui.widgets import TuiSuggester
from shibui_runtime.common.constants import DEFAULT_PASS
from shibui_runtime.common.constants import DEFAULT_USER
from shibui_runtime.common.constants import PIPELINE_STATE_FILE
from shibui_runtime.common.constants import RK_RESPONSE_WILDCARD
from shibui_runtime.common.envelope import WORKFLOWS
from shibui_runtime.common.management_api import get_queue_depth
from shibui_runtime.common.topology import build_queue_bindings
from shibui_runtime.common.topology import declare_topology

HISTORY_FILE = os.path.expanduser('~/.claude_repl_history')
THINKING_QUEUE = 'claude.thinking'
TEXT_QUEUE = 'claude.text'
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
        self.history: list[str] = []
        self.task_stream_buffers: dict[str, list[tuple[str, str]]] = {}

    def compose(self) -> ComposeResult:
        yield DataTable(id='tasks')
        yield RichLog(id='stream', markup=True)
        yield RichLog(id='detail', markup=True)
        yield Static('', id='queue-depths')
        yield HistoryInput(self.history, id='prompt', placeholder='> ', suggester=TuiSuggester(self))

    async def on_mount(self) -> None:
        # Load persisted pipeline tasks
        self.pipeline_tasks = load_pipeline_state(PIPELINE_STATE_FILE)

        # Set up task table
        table = self.query_one('#tasks', DataTable)
        table.add_columns('', 'Task ID', 'Workflow', 'Repo', 'Stage', 'Iter', 'Age')
        table.cursor_type = 'row'
        self._refresh_task_table()

        # Load history
        try:
            with open(HISTORY_FILE) as f:
                self.history.extend(line.rstrip('\n') for line in f if line.strip())
        except FileNotFoundError:
            pass
        inp = self.query_one('#prompt', HistoryInput)
        inp.history_index = len(self.history)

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

        # Thinking/text stream consumers
        thinking_q = await self.channel.declare_queue(THINKING_QUEUE, durable=True)
        text_q = await self.channel.declare_queue(TEXT_QUEUE, durable=True)
        await thinking_q.consume(partial(messages.on_thinking_msg, self))
        await text_q.consume(partial(messages.on_text_msg, self))

        # Queue depth polling
        self.set_interval(DEPTH_POLL_INTERVAL, self._poll_queue_depths)

        # Welcome
        self._emit_detail('Pipeline TUI (Ctrl+Q to quit)')
        workflow_cmds = sorted({wf.slash_command for wf in WORKFLOWS.values() if wf.slash_command})
        self._emit_detail(
            f'Commands: {", ".join(workflow_cmds)}, /advance, /submit, /tasks, /task <id>, /prune [days]'
            '  |  Ctrl+D: delete task'
        )
        self._emit_detail('Prefix with #repo: #shibuihq do something')
        self._emit_detail('Workflows:')
        for wf in WORKFLOWS.values():
            cmd = wf.slash_command or '(no cmd)'
            self._emit_detail(f'  {cmd:12}  {wf.name} — {wf.description}')
        if self.pipeline_tasks:
            self._emit_detail(f'Restored {len(self.pipeline_tasks)} task(s).')
        self.query_one('#prompt', Input).focus()

    # -- Table --

    def _task_icon(self, t: PipelineTask) -> str:
        """Derive the display icon for a task — awaiting_input overrides status."""
        if t.awaiting_input and t.status == 'running':
            return STATUS_ICONS['awaiting']
        return STATUS_ICONS.get(t.status, '?')

    def _refresh_task_table(self) -> None:
        table = self.query_one('#tasks', DataTable)
        table.clear()
        for tid in sorted(self.pipeline_tasks, key=lambda t: self.pipeline_tasks[t].created_at, reverse=True):
            t = self.pipeline_tasks[tid]
            icon = self._task_icon(t)
            short_id = tid if len(tid) <= 30 else tid[:27] + '...'
            repo = t.repo or '-'
            stage = stage_display(t.workflow, t.current_stage)
            age = age_str(t.created_at)
            table.add_row(icon, short_id, t.workflow, repo, stage, str(t.iteration), age, key=tid)

    def on_data_table_row_selected(self, event: DataTable.RowSelected) -> None:
        """When a task row is selected, show its detail."""
        if event.row_key and event.row_key.value:
            self.selected_task_id = event.row_key.value
            self._refresh_stream_pane()
            self._show_task_detail(self.selected_task_id)
            self._update_prompt_placeholder()

    def action_delete_task(self) -> None:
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
        save_pipeline_state(PIPELINE_STATE_FILE, self.pipeline_tasks)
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
        if task.error:
            detail.write(Text(f'Error: {task.error}', style='bold red'))

        for stage_name, result_data in task.display_results().items():
            detail.write(Text(f'\n--- {stage_name} ---', style='bold'))
            self._format_stage_result(detail, stage_name, result_data)

        # Defer scroll_end until after Textual has finished re-rendering the content,
        # so the viewport correctly shows the last line rather than clipping it.
        self.call_after_refresh(detail.scroll_end)

    def _format_stage_result(self, log: RichLog, stage: str, data: dict[str, Any]) -> None:
        """Format stage result data into the detail log."""
        if 'response' in data:
            log.write(Markdown(data['response']))
        if 'pr_url' in data:
            log.write(f'PR: {data["pr_url"]}')
        if 'branch' in data:
            log.write(f'Branch: {data["branch"]}')
        if 'pr_number' in data:
            log.write(f'PR #{data["pr_number"]}')
        if 'verdict' in data:
            verdict = data['verdict']
            style = {
                'complete': 'bold green',
                'prev': 'bold yellow',
                'fail': 'bold red',
                'respond': 'bold cyan',
            }.get(verdict, '')
            log.write(Text(f'Verdict: {verdict}', style=style))
        if 'summary' in data:
            log.write(Markdown(data['summary']))
        if 'issues' in data:
            for issue in data['issues']:
                log.write(f'  - {issue}')
        if 'error' in data:
            log.write(Text(f'Error: {data["error"]}', style='red'))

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
        inp = self.query_one('#prompt', Input)
        if self.selected_task_id:
            t = self.pipeline_tasks.get(self.selected_task_id)
            if t and t.awaiting_input:
                short = self.selected_task_id[:20]
                inp.placeholder = f'> (reply to {short} @{t.current_stage}) '
                return
        inp.placeholder = '> '

    # -- Queue depth polling --

    async def _poll_queue_depths(self) -> None:
        bindings = build_queue_bindings()
        queue_names = list(bindings.keys())

        depths = await asyncio.to_thread(self._fetch_depths, queue_names)

        parts = []
        for qname, depth in depths.items():
            short = qname.replace('.work', '').replace('.queue', '')
            parts.append(f'{short}: {depth}')
        text = ' | '.join(parts)
        self.query_one('#queue-depths', Static).update(text)

    @staticmethod
    def _fetch_depths(queue_names: list[str]) -> dict[str, int]:
        result: dict[str, int] = {}
        for qname in queue_names:
            result[qname] = get_queue_depth(qname)
        return result

    # -- Input handling --

    async def on_input_submitted(self, event: Input.Submitted) -> None:
        line = event.value.strip()
        event.input.value = ''
        if not line:
            return
        self.history.append(line)
        inp = self.query_one('#prompt', HistoryInput)
        inp.history_index = len(self.history)
        await commands.dispatch(self, line)

    def action_focus_input(self) -> None:
        self.query_one('#prompt', Input).focus()

    # -- Cleanup --

    async def on_unmount(self) -> None:
        save_pipeline_state(PIPELINE_STATE_FILE, self.pipeline_tasks)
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
