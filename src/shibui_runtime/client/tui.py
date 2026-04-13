"""Textual TUI for pipeline task monitoring and submission."""

from __future__ import annotations

import asyncio
import os
import re
from argparse import Namespace
from datetime import UTC
from datetime import datetime
from typing import Any
from typing import ClassVar
from uuid import uuid4

import aio_pika
from rich.markdown import Markdown
from rich.text import Text
from textual import events as textual_events
from textual.app import App
from textual.app import ComposeResult
from textual.binding import BindingType
from textual.suggester import Suggester
from textual.widgets import DataTable
from textual.widgets import Input
from textual.widgets import RichLog
from textual.widgets import Static

from shibui_runtime.constants import DEFAULT_MAX_ITERATIONS
from shibui_runtime.constants import DEFAULT_PASS
from shibui_runtime.constants import DEFAULT_USER
from shibui_runtime.constants import PIPELINE_STATE_FILE
from shibui_runtime.constants import REPOS
from shibui_runtime.constants import RK_CHAT_RESPONSE
from shibui_runtime.envelope import WORKFLOWS
from shibui_runtime.envelope import TaskEnvelope
from shibui_runtime.management_api import get_queue_depth
from shibui_runtime.pipeline_task import PipelineTask
from shibui_runtime.pipeline_task import load_pipeline_state
from shibui_runtime.pipeline_task import save_pipeline_state
from shibui_runtime.progress import ProgressEvent
from shibui_runtime.topology import build_queue_bindings
from shibui_runtime.topology import declare_topology

HISTORY_FILE = os.path.expanduser('~/.claude_repl_history')
THINKING_QUEUE = 'claude.thinking'
TEXT_QUEUE = 'claude.text'
COMMANDS = ['/run ', '/pipeline ', '/brainstorm ', '/tweet ', '/submit', '/tasks', '/task ', '/prune ']
DEPTH_POLL_INTERVAL = 5.0
MAX_STREAM_BUFFER_SIZE = 500


def _age_str(created_at: str | None) -> str:
    """Format age as a human-readable string."""
    if not created_at:
        return 'unknown'
    try:
        created = datetime.fromisoformat(created_at)
        delta = datetime.now(UTC) - created
        days = delta.days
        if days == 0:
            hours = int(delta.total_seconds() // 3600)
            return f'{hours}h ago' if hours else 'just now'
        return f'{days}d ago'
    except (ValueError, TypeError):
        return 'unknown'


def _stage_display(workflow: str, current_stage: str) -> str:
    """Format stage progress: plan > [implement] > review."""
    stages = WORKFLOWS.get(workflow, [])
    parts = []
    for s in stages:
        if s == current_stage:
            parts.append(f'[{s}]')
        else:
            parts.append(s)
    return ' > '.join(parts)


STATUS_ICONS = {
    'pending': '...',
    'running': '>>>',
    'complete': ' OK',
    'failed': ' XX',
}


class TuiSuggester(Suggester):
    """Suggest /commands and #repos."""

    def __init__(self, app_ref: PipelineTUI) -> None:
        super().__init__(use_cache=False)
        self.app_ref = app_ref

    async def get_suggestion(self, value: str) -> str | None:
        if not value:
            return None
        if value.startswith('/'):
            for cmd in COMMANDS:
                if cmd.startswith(value) and cmd != value:
                    return cmd
            return None
        if value.startswith('#'):
            partial = value[1:]
            for r in REPOS:
                if r.startswith(partial) and r != partial:
                    return f'#{r} '
            return None
        return None


class HistoryInput(Input):
    """Input widget with Up/Down command history."""

    def __init__(self, history: list[str], **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self.history = history
        self.history_index = len(history)

    async def _on_key(self, event: textual_events.Key) -> None:
        if event.key == 'ctrl+@' and self._suggestion:
            self.value = self._suggestion
            self.cursor_position = len(self.value)
            event.stop()
            return
        if event.key == 'up' and self.history:
            self.history_index = max(0, self.history_index - 1)
            self.value = self.history[self.history_index]
            self.cursor_position = len(self.value)
            event.stop()
            return
        if event.key == 'down':
            self.history_index = min(len(self.history), self.history_index + 1)
            self.value = self.history[self.history_index] if self.history_index < len(self.history) else ''
            self.cursor_position = len(self.value)
            event.stop()
            return
        await super()._on_key(event)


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
        self.active_brainstorm_id: str | None = None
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
        await tui_results_q.consume(self._on_result)

        tui_failures_q = await self.channel.declare_queue('', exclusive=True, auto_delete=True)
        await tui_failures_q.bind(self.exchange, routing_key='task.failed')
        await tui_failures_q.consume(self._on_failure)

        tui_progress_q = await self.channel.declare_queue('', exclusive=True, auto_delete=True)
        await tui_progress_q.bind(self.exchange, routing_key='pipeline.progress')
        await tui_progress_q.consume(self._on_progress)

        tui_chat_q = await self.channel.declare_queue('', exclusive=True, auto_delete=True)
        await tui_chat_q.bind(self.exchange, routing_key=RK_CHAT_RESPONSE)
        await tui_chat_q.consume(self._on_chat_response)

        # Thinking/text stream consumers
        thinking_q = await self.channel.declare_queue(THINKING_QUEUE, durable=True)
        text_q = await self.channel.declare_queue(TEXT_QUEUE, durable=True)
        await thinking_q.consume(self._on_thinking_msg)
        await text_q.consume(self._on_text_msg)

        # Queue depth polling
        self.set_interval(DEPTH_POLL_INTERVAL, self._poll_queue_depths)

        # Welcome
        self._emit_detail('Pipeline TUI (Ctrl+Q to quit)')
        self._emit_detail('Commands: /run, /pipeline, /brainstorm, /tweet, /submit, /tasks, /task <id>, /prune [days]  |  Ctrl+D: delete task')
        self._emit_detail('Prefix with #repo: #shibuihq do something')
        workflows = ', '.join(WORKFLOWS.keys())
        self._emit_detail(f'Workflows: {workflows}')
        if self.pipeline_tasks:
            self._emit_detail(f'Restored {len(self.pipeline_tasks)} task(s).')
        self.query_one('#prompt', Input).focus()

    # -- Table --

    def _refresh_task_table(self) -> None:
        table = self.query_one('#tasks', DataTable)
        table.clear()
        for tid in sorted(self.pipeline_tasks, key=lambda t: self.pipeline_tasks[t].created_at, reverse=True):
            t = self.pipeline_tasks[tid]
            icon = STATUS_ICONS.get(t.status, '?')
            short_id = tid if len(tid) <= 30 else tid[:27] + '...'
            repo = t.repo or '-'
            stage = _stage_display(t.workflow, t.current_stage)
            age = _age_str(t.created_at)
            table.add_row(icon, short_id, t.workflow, repo, stage, str(t.iteration), age, key=tid)

    def on_data_table_row_selected(self, event: DataTable.RowSelected) -> None:
        """When a task row is selected, show its detail."""
        if event.row_key and event.row_key.value:
            self.selected_task_id = event.row_key.value
            self._refresh_stream_pane()
            self._show_task_detail(self.selected_task_id)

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

        for stage_name, result_data in task.results.items():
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
            style = {'complete': 'bold green', 'prev': 'bold yellow', 'fail': 'bold red'}.get(verdict, '')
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

    # -- Output helpers --

    def _emit_detail(self, msg: str | Text) -> None:
        self.query_one('#detail', RichLog).write(msg)

    def _update_prompt_placeholder(self) -> None:
        inp = self.query_one('#prompt', Input)
        if self.active_brainstorm_id:
            short = self.active_brainstorm_id[:20]
            inp.placeholder = f'> (brainstorm: {short}) '
        else:
            inp.placeholder = '> '

    # -- Queue consumers --

    async def _on_thinking_msg(self, msg: aio_pika.abc.AbstractIncomingMessage) -> None:
        async with msg.process():
            cid_raw = (msg.headers or {}).get('correlation_id')
            cid: str | None = str(cid_raw) if cid_raw is not None else None
            chunk = msg.body.decode(errors='replace')
            if cid:
                buf = self.task_stream_buffers.setdefault(cid, [])
                buf.append(('thinking', chunk))
                if len(buf) > MAX_STREAM_BUFFER_SIZE:
                    buf.pop(0)
            if cid == self.selected_task_id:
                self.query_one('#stream', RichLog).write(Text(chunk, style='dim'))

    async def _on_text_msg(self, msg: aio_pika.abc.AbstractIncomingMessage) -> None:
        async with msg.process():
            cid_raw = (msg.headers or {}).get('correlation_id')
            cid: str | None = str(cid_raw) if cid_raw is not None else None
            chunk = msg.body.decode(errors='replace')
            if cid:
                buf = self.task_stream_buffers.setdefault(cid, [])
                buf.append(('text', chunk))
                if len(buf) > MAX_STREAM_BUFFER_SIZE:
                    buf.pop(0)
            if cid == self.selected_task_id:
                self.query_one('#stream', RichLog).write(chunk)

    async def _on_progress(self, msg: aio_pika.abc.AbstractIncomingMessage) -> None:
        async with msg.process():
            try:
                event = ProgressEvent.model_validate_json(msg.body)
            except Exception:
                return

            task = self.pipeline_tasks.get(event.correlation_id)
            if not task:
                # Task submitted outside TUI -- create a tracking entry
                task = PipelineTask(
                    task_id=event.correlation_id,
                    workflow=event.workflow,
                    original_prompt='(submitted externally)',
                    current_stage=event.stage,
                    iteration=event.iteration,
                    status='running',
                )
                self.pipeline_tasks[event.correlation_id] = task

            if event.event_type == 'stage_started':
                task.current_stage = event.stage
                task.iteration = event.iteration
                task.status = 'running'
            elif event.event_type == 'stage_completed':
                task.current_stage = event.stage
                task.iteration = event.iteration
                if event.data:
                    task.results[event.stage] = event.data

            self._refresh_task_table()
            save_pipeline_state(PIPELINE_STATE_FILE, self.pipeline_tasks)

            # Notification in detail pane
            self._emit_detail(
                f'[{event.correlation_id[:20]}] {event.event_type}: {event.stage} (iter {event.iteration})'
            )

            # Refresh detail if this is the selected task
            if self.selected_task_id == event.correlation_id:
                self._show_task_detail(event.correlation_id)

    async def _on_chat_response(self, msg: aio_pika.abc.AbstractIncomingMessage) -> None:
        async with msg.process():
            try:
                envelope = TaskEnvelope.model_validate_json(msg.body)
            except Exception:
                return

            task = self.pipeline_tasks.get(envelope.correlation_id)
            if not task:
                return

            response_text = ''
            chat_result = envelope.results.get('chat')
            if chat_result:
                response_text = chat_result.data.get('response', '')

            task.session_id = envelope.session_id
            task.status = 'running'
            task.chat_history.append({'role': 'assistant', 'content': response_text})
            save_pipeline_state(PIPELINE_STATE_FILE, self.pipeline_tasks)

            # Display response in stream pane if this is the selected task
            if self.selected_task_id == envelope.correlation_id:
                stream = self.query_one('#stream', RichLog)
                stream.write(Text('\nClaude:', style='bold'))
                stream.write(Markdown(response_text))

            self._emit_detail(f'[{envelope.correlation_id[:20]}] chat response received')
            self._update_prompt_placeholder()

    async def _on_result(self, msg: aio_pika.abc.AbstractIncomingMessage) -> None:
        async with msg.process():
            try:
                envelope = TaskEnvelope.model_validate_json(msg.body)
            except Exception:
                return

            task = self.pipeline_tasks.get(envelope.correlation_id)
            if not task:
                task = PipelineTask(
                    task_id=envelope.correlation_id,
                    workflow=envelope.workflow,
                    original_prompt=envelope.original_prompt,
                    current_stage=envelope.stage,
                    repo=envelope.repo,
                )
                self.pipeline_tasks[envelope.correlation_id] = task

            task.status = 'complete'
            task.completed_at = datetime.now(UTC).isoformat()
            for stage_name, sr in envelope.results.items():
                task.results[stage_name] = sr.data

            self._refresh_task_table()
            save_pipeline_state(PIPELINE_STATE_FILE, self.pipeline_tasks)
            self._emit_detail(Text(f'COMPLETE: {envelope.correlation_id}', style='bold green'))

            if self.selected_task_id == envelope.correlation_id:
                self._show_task_detail(envelope.correlation_id)

    async def _on_failure(self, msg: aio_pika.abc.AbstractIncomingMessage) -> None:
        async with msg.process():
            try:
                envelope = TaskEnvelope.model_validate_json(msg.body)
            except Exception:
                return

            task = self.pipeline_tasks.get(envelope.correlation_id)
            if not task:
                task = PipelineTask(
                    task_id=envelope.correlation_id,
                    workflow=envelope.workflow,
                    original_prompt=envelope.original_prompt,
                    current_stage=envelope.stage,
                    repo=envelope.repo,
                )
                self.pipeline_tasks[envelope.correlation_id] = task

            task.status = 'failed'
            task.completed_at = datetime.now(UTC).isoformat()
            for stage_name, sr in envelope.results.items():
                task.results[stage_name] = sr.data
            # Extract error from last stage result
            last_result = envelope.results.get(envelope.stage)
            if last_result:
                task.error = last_result.data.get('error') or last_result.data.get('summary', 'failed')

            self._refresh_task_table()
            save_pipeline_state(PIPELINE_STATE_FILE, self.pipeline_tasks)
            self._emit_detail(Text(f'FAILED: {envelope.correlation_id}', style='bold red'))

            if self.selected_task_id == envelope.correlation_id:
                self._show_task_detail(envelope.correlation_id)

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

    # -- Task submission --

    async def _submit_task(
        self,
        prompt: str,
        workflow: str = 'plan-implement-review',
        repo: str | None = None,
        max_iterations: int = DEFAULT_MAX_ITERATIONS,
    ) -> str:
        import coolname

        assert self.exchange is not None

        if workflow not in WORKFLOWS:
            self._emit_detail(f'Unknown workflow: {workflow}. Available: {", ".join(WORKFLOWS)}')
            return ''

        stages = WORKFLOWS[workflow]
        first_stage = stages[0]
        task_id = f'task-{coolname.generate_slug(2)}-{uuid4().hex[:8]}'

        envelope = TaskEnvelope(
            correlation_id=task_id,
            workflow=workflow,
            stage=first_stage,
            original_prompt=prompt,
            repo=repo,
            max_iterations=max_iterations,
        )

        await self.exchange.publish(
            aio_pika.Message(
                body=envelope.model_dump_json().encode(),
                content_type='application/json',
                correlation_id=task_id,
            ),
            routing_key=f'task.{first_stage}',
        )

        task = PipelineTask(
            task_id=task_id,
            workflow=workflow,
            original_prompt=prompt,
            current_stage=first_stage,
            repo=repo,
        )
        self.pipeline_tasks[task_id] = task
        save_pipeline_state(PIPELINE_STATE_FILE, self.pipeline_tasks)
        self._refresh_task_table()
        return task_id

    # -- Command dispatch --

    async def dispatch(self, line: str) -> None:
        if not line:
            return

        if line == '/tasks':
            if not self.pipeline_tasks:
                self._emit_detail('No tasks.')
            else:
                for tid in sorted(self.pipeline_tasks, key=lambda t: self.pipeline_tasks[t].created_at, reverse=True):
                    t = self.pipeline_tasks[tid]
                    icon = STATUS_ICONS.get(t.status, '?')
                    stage = _stage_display(t.workflow, t.current_stage)
                    self._emit_detail(f'  {icon} {tid}: {t.workflow} {stage} iter={t.iteration} ({t.status})')
            return

        m = re.match(r'^/task\s+(\S+)$', line)
        if m:
            task_id = m.group(1)
            # Allow partial match
            matches = [tid for tid in self.pipeline_tasks if tid.startswith(task_id)]
            if len(matches) == 1:
                self.selected_task_id = matches[0]
                self._refresh_stream_pane()
                self._show_task_detail(matches[0])
            elif len(matches) > 1:
                self._emit_detail(f'Ambiguous ID, matches: {", ".join(matches[:5])}')
            else:
                self._emit_detail(f'No task matching: {task_id}')
            return

        # /brainstorm <message> [--repo <repo>]
        m = re.match(r'^/brainstorm\s+(.+)', line, re.DOTALL)
        if m:
            prompt, repo = self._parse_repo_flag(m.group(1))
            task_id = await self._start_brainstorm(prompt, repo=repo)
            if task_id:
                self._emit_detail(f'Brainstorm started: {task_id}')
            return

        # /submit [summary message]
        if line == '/submit' or line.startswith('/submit '):
            summary = line[len('/submit'):].strip() or None
            await self._submit_brainstorm(summary)
            return

        # /run <message> [--repo <repo>]
        m = re.match(r'^/run\s+(.+)', line, re.DOTALL)
        if m:
            prompt, repo = self._parse_repo_flag(m.group(1))
            task_id = await self._submit_task(prompt, workflow='direct', repo=repo)
            if task_id:
                self._emit_detail(f'Submitted: {task_id} (direct)')
            return

        # /pipeline <message> [--repo <repo>]
        m = re.match(r'^/pipeline\s+(.+)', line, re.DOTALL)
        if m:
            prompt, repo = self._parse_repo_flag(m.group(1))
            task_id = await self._submit_task(prompt, workflow='plan-implement-review', repo=repo)
            if task_id:
                self._emit_detail(f'Submitted: {task_id} (plan-implement-review)')
            return

        # /tweet <message> [--repo <repo>]
        m = re.match(r'^/tweet\s+(.+)', line, re.DOTALL)
        if m:
            prompt, repo = self._parse_repo_flag(m.group(1))
            task_id = await self._submit_task(prompt, workflow='twitter-pipeline', repo=repo)
            if task_id:
                self._emit_detail(f'Submitted: {task_id} (twitter-pipeline)')
            return

        if line.startswith('/prune'):
            parts = line.split()
            try:
                days = int(parts[1]) if len(parts) > 1 else 7
            except ValueError:
                self._emit_detail('Usage: /prune [days]')
                return
            now = datetime.now(UTC)
            to_delete = []
            for tid, t in self.pipeline_tasks.items():
                if t.status in ('running', 'pending'):
                    continue
                try:
                    created = datetime.fromisoformat(t.created_at)
                except (ValueError, TypeError):
                    continue
                age_days = (now - created).total_seconds() / 86400
                if age_days >= days:
                    to_delete.append((tid, age_days))
            if not to_delete:
                self._emit_detail(f'No completed/failed tasks older than {days} day(s).')
            else:
                for tid, age_days in to_delete:
                    self._emit_detail(f'  Deleted {tid} ({age_days:.1f}d old)')
                    del self.pipeline_tasks[tid]
                    self.task_stream_buffers.pop(tid, None)
                if self.selected_task_id and self.selected_task_id not in self.pipeline_tasks:
                    self.selected_task_id = None
                    self.query_one('#stream', RichLog).clear()
                    self.query_one('#detail', RichLog).clear()
                save_pipeline_state(PIPELINE_STATE_FILE, self.pipeline_tasks)
                self._refresh_task_table()
            return

        # #repo message -> direct workflow
        repo_match = re.match(r'^#([\w-]+)\s+(.+)', line, re.DOTALL)
        if repo_match and repo_match.group(1) in REPOS:
            repo, prompt = repo_match.group(1), repo_match.group(2)
            task_id = await self._submit_task(prompt, workflow='direct', repo=repo)
            if task_id:
                self._emit_detail(f'Submitted: {task_id} (direct, repo: {repo})')
            return

        if line.startswith('/'):
            self._emit_detail(f'Unknown command: {line}')
            return

        # Plain text -> active brainstorm follow-up, or direct workflow
        if self.active_brainstorm_id:
            await self._send_brainstorm_message(line)
            return

        task_id = await self._submit_task(line, workflow='direct')
        if task_id:
            self._emit_detail(f'Submitted: {task_id} (direct)')

    async def _start_brainstorm(
        self,
        prompt: str,
        repo: str | None = None,
    ) -> str:
        """Start a new brainstorm session."""
        import coolname

        assert self.exchange is not None

        task_id = f'task-{coolname.generate_slug(2)}-{uuid4().hex[:8]}'
        envelope = TaskEnvelope(
            correlation_id=task_id,
            workflow='brainstorm-pipeline',
            stage='chat',
            original_prompt=prompt,
            repo=repo,
        )

        await self.exchange.publish(
            aio_pika.Message(
                body=envelope.model_dump_json().encode(),
                content_type='application/json',
                correlation_id=task_id,
            ),
            routing_key='task.chat',
        )

        task = PipelineTask(
            task_id=task_id,
            workflow='brainstorm-pipeline',
            original_prompt=prompt,
            current_stage='chat',
            repo=repo,
            status='running',
            chat_history=[{'role': 'user', 'content': prompt}],
        )
        self.pipeline_tasks[task_id] = task
        self.active_brainstorm_id = task_id
        self.selected_task_id = task_id
        save_pipeline_state(PIPELINE_STATE_FILE, self.pipeline_tasks)
        self._refresh_task_table()
        self._refresh_stream_pane()
        self._update_prompt_placeholder()
        return task_id

    async def _send_brainstorm_message(self, message: str) -> None:
        """Send a follow-up message to the active brainstorm session."""
        assert self.exchange is not None
        assert self.active_brainstorm_id is not None

        task = self.pipeline_tasks.get(self.active_brainstorm_id)
        if not task:
            self._emit_detail('Brainstorm task not found')
            self.active_brainstorm_id = None
            self._update_prompt_placeholder()
            return

        envelope = TaskEnvelope(
            correlation_id=self.active_brainstorm_id,
            workflow='brainstorm-pipeline',
            stage='chat',
            original_prompt=message,
            repo=task.repo,
            session_id=task.session_id,
        )

        await self.exchange.publish(
            aio_pika.Message(
                body=envelope.model_dump_json().encode(),
                content_type='application/json',
                correlation_id=self.active_brainstorm_id,
            ),
            routing_key='task.chat',
        )

        task.chat_history.append({'role': 'user', 'content': message})
        save_pipeline_state(PIPELINE_STATE_FILE, self.pipeline_tasks)

        # Show the user message in the stream pane
        if self.selected_task_id == self.active_brainstorm_id:
            stream = self.query_one('#stream', RichLog)
            stream.write(Text(f'\nYou: {message}', style='bold'))

        self._emit_detail(f'[{self.active_brainstorm_id[:20]}] message sent')

    async def _submit_brainstorm(self, summary: str | None = None) -> None:
        """Transition the active brainstorm to pipeline mode (plan stage)."""
        if not self.active_brainstorm_id:
            self._emit_detail('No active brainstorm session. Use /brainstorm first.')
            return

        assert self.exchange is not None

        task = self.pipeline_tasks.get(self.active_brainstorm_id)
        if not task:
            self._emit_detail('Brainstorm task not found')
            self.active_brainstorm_id = None
            self._update_prompt_placeholder()
            return

        # Format chat history into the prompt so the plan stage gets
        # brainstorm context as text (no session resume — plan starts fresh)
        parts = []
        for entry in task.chat_history:
            role = 'User' if entry['role'] == 'user' else 'Claude'
            parts.append(f'{role}: {entry["content"]}')
        brainstorm_context = '\n\n'.join(parts)
        prompt = f'{task.original_prompt}\n\n## Brainstorm Discussion\n\n{brainstorm_context}'
        if summary:
            prompt += f'\n\n## Additional Context\n\n{summary}'

        envelope = TaskEnvelope(
            correlation_id=self.active_brainstorm_id,
            workflow='brainstorm-pipeline',
            stage='plan',
            original_prompt=prompt,
            repo=task.repo,
        )

        await self.exchange.publish(
            aio_pika.Message(
                body=envelope.model_dump_json().encode(),
                content_type='application/json',
                correlation_id=self.active_brainstorm_id,
            ),
            routing_key='task.plan',
        )

        task.current_stage = 'plan'
        task.status = 'running'
        save_pipeline_state(PIPELINE_STATE_FILE, self.pipeline_tasks)
        self._refresh_task_table()

        self._emit_detail(f'Brainstorm submitted to pipeline: {self.active_brainstorm_id}')
        self.active_brainstorm_id = None
        self._update_prompt_placeholder()

    @staticmethod
    def _parse_repo_flag(text: str) -> tuple[str, str | None]:
        """Extract --repo <repo> or #repo from command text."""
        m = re.search(r'--repo\s+(\S+)', text)
        if m:
            repo = m.group(1)
            prompt = text[: m.start()].strip() + ' ' + text[m.end() :].strip()
            return prompt.strip(), repo
        m = re.match(r'^#([\w-]+)(?:\s+(.+))?$', text, re.DOTALL)
        if m and m.group(1) in REPOS:
            return (m.group(2) or '').strip(), m.group(1)
        return text.strip(), None

    # -- Input handling --

    async def on_input_submitted(self, event: Input.Submitted) -> None:
        line = event.value.strip()
        event.input.value = ''
        if not line:
            return
        self.history.append(line)
        inp = self.query_one('#prompt', HistoryInput)
        inp.history_index = len(self.history)
        await self.dispatch(line)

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
