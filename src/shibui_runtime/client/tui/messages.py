"""AMQP message handler callbacks for the TUI."""

from __future__ import annotations

from datetime import UTC
from datetime import datetime
from typing import TYPE_CHECKING

import aio_pika
from rich.markdown import Markdown
from rich.text import Text
from textual.widgets import RichLog

from shibui_runtime.client.pipeline_task import PipelineTask
from shibui_runtime.client.pipeline_task import save_pipeline_state
from shibui_runtime.common.constants import PIPELINE_STATE_FILE
from shibui_runtime.common.envelope import TaskEnvelope
from shibui_runtime.common.progress import ProgressEvent

if TYPE_CHECKING:
    from shibui_runtime.client.tui.app import PipelineTUI

MAX_STREAM_BUFFER_SIZE = 500


async def on_thinking_msg(app: PipelineTUI, msg: aio_pika.abc.AbstractIncomingMessage) -> None:
    async with msg.process():
        cid_raw = (msg.headers or {}).get('correlation_id')
        cid: str | None = str(cid_raw) if cid_raw is not None else None
        chunk = msg.body.decode(errors='replace')
        if cid:
            buf = app.task_stream_buffers.setdefault(cid, [])
            buf.append(('thinking', chunk))
            if len(buf) > MAX_STREAM_BUFFER_SIZE:
                buf.pop(0)
        if cid == app.selected_task_id:
            app.query_one('#stream', RichLog).write(Text(chunk, style='dim'))


async def on_text_msg(app: PipelineTUI, msg: aio_pika.abc.AbstractIncomingMessage) -> None:
    async with msg.process():
        cid_raw = (msg.headers or {}).get('correlation_id')
        cid: str | None = str(cid_raw) if cid_raw is not None else None
        chunk = msg.body.decode(errors='replace')
        if cid:
            buf = app.task_stream_buffers.setdefault(cid, [])
            buf.append(('text', chunk))
            if len(buf) > MAX_STREAM_BUFFER_SIZE:
                buf.pop(0)
        if cid == app.selected_task_id:
            app.query_one('#stream', RichLog).write(chunk)


async def on_progress(app: PipelineTUI, msg: aio_pika.abc.AbstractIncomingMessage) -> None:
    async with msg.process():
        try:
            event = ProgressEvent.model_validate_json(msg.body)
        except Exception:
            return

        task = app.pipeline_tasks.get(event.correlation_id)
        if not task:
            # Task submitted outside TUI -- create a tracking entry
            stub = TaskEnvelope(
                correlation_id=event.correlation_id,
                workflow=event.workflow,
                stage=event.stage,
                iteration=event.iteration,
                original_prompt='(submitted externally)',
            )
            task = PipelineTask(envelope=stub, status='running')
            app.pipeline_tasks[event.correlation_id] = task

        if event.event_type == 'stage_started':
            task.envelope.stage = event.stage
            task.envelope.iteration = event.iteration
            task.status = 'running'
        elif event.event_type == 'stage_completed':
            task.envelope.stage = event.stage
            task.envelope.iteration = event.iteration
            if event.data:
                task.progress_snippets[event.stage] = event.data

        app._refresh_task_table()
        save_pipeline_state(PIPELINE_STATE_FILE, app.pipeline_tasks)

        # Notification in detail pane
        app._emit_detail(f'[{event.correlation_id[:20]}] {event.event_type}: {event.stage} (iter {event.iteration})')

        # Refresh detail if this is the selected task
        if app.selected_task_id == event.correlation_id:
            app._show_task_detail(event.correlation_id)


async def on_response(app: PipelineTUI, msg: aio_pika.abc.AbstractIncomingMessage) -> None:
    """Handle a respond-verdict envelope from any stage (task.*.response)."""
    async with msg.process():
        try:
            envelope = TaskEnvelope.model_validate_json(msg.body)
        except Exception:
            return

        task = app.pipeline_tasks.get(envelope.correlation_id)
        if not task:
            return

        stage_result = envelope.results.get(envelope.stage)
        response_text = ''
        if stage_result:
            response_text = stage_result.data.get('response') or ''
        if not response_text:
            response_text = '(empty response)'

        if not task.chat_history:
            task.chat_history.append({'role': 'user', 'content': task.original_prompt})

        task.envelope = envelope
        task.awaiting_input = True
        task.status = 'running'
        task.chat_history.append(
            {
                'role': 'assistant',
                'stage': envelope.stage,
                'content': response_text,
            }
        )
        save_pipeline_state(PIPELINE_STATE_FILE, app.pipeline_tasks)
        app._refresh_task_table()

        if app.selected_task_id == envelope.correlation_id:
            stream = app.query_one('#stream', RichLog)
            stream.write(Text(f'\nClaude ({envelope.stage}):', style='bold'))
            stream.write(Markdown(response_text))

        app._emit_detail(
            f'[{envelope.correlation_id[:20]}] {envelope.stage} awaiting reply — type a message + Enter, or /advance'
        )
        app._update_prompt_placeholder()


async def on_result(app: PipelineTUI, msg: aio_pika.abc.AbstractIncomingMessage) -> None:
    async with msg.process():
        try:
            envelope = TaskEnvelope.model_validate_json(msg.body)
        except Exception:
            return

        task = app.pipeline_tasks.get(envelope.correlation_id)
        if not task:
            task = PipelineTask(envelope=envelope)
            app.pipeline_tasks[envelope.correlation_id] = task
        else:
            task.envelope = envelope

        task.status = 'complete'
        task.awaiting_input = False
        task.completed_at = datetime.now(UTC).isoformat()

        app._refresh_task_table()
        save_pipeline_state(PIPELINE_STATE_FILE, app.pipeline_tasks)
        app._emit_detail(Text(f'COMPLETE: {envelope.correlation_id}', style='bold green'))

        if app.selected_task_id == envelope.correlation_id:
            app._show_task_detail(envelope.correlation_id)
            app._update_prompt_placeholder()


async def on_failure(app: PipelineTUI, msg: aio_pika.abc.AbstractIncomingMessage) -> None:
    async with msg.process():
        try:
            envelope = TaskEnvelope.model_validate_json(msg.body)
        except Exception:
            return

        task = app.pipeline_tasks.get(envelope.correlation_id)
        if not task:
            task = PipelineTask(envelope=envelope)
            app.pipeline_tasks[envelope.correlation_id] = task
        else:
            task.envelope = envelope

        task.status = 'failed'
        task.awaiting_input = False
        task.completed_at = datetime.now(UTC).isoformat()
        # Extract error from last stage result
        last_result = envelope.results.get(envelope.stage)
        if last_result:
            task.error = last_result.data.get('error') or last_result.data.get('summary', 'failed')

        app._refresh_task_table()
        save_pipeline_state(PIPELINE_STATE_FILE, app.pipeline_tasks)
        app._emit_detail(Text(f'FAILED: {envelope.correlation_id}', style='bold red'))

        if app.selected_task_id == envelope.correlation_id:
            app._show_task_detail(envelope.correlation_id)
            app._update_prompt_placeholder()
