"""Stage-aware pipeline worker: fetch one envelope, run claude with a
stage-specific prompt, parse the MCP result, route to the next stage.

Each container runs with a STAGE env var (plan, implement, review) that
determines which queue to consume from and which system prompt to load.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import sys
from datetime import UTC
from datetime import datetime
from pathlib import Path

import aio_pika
from jinja2 import Environment
from jinja2 import FileSystemLoader

from shibui_runtime.common.constants import RK_COMPLETE
from shibui_runtime.common.constants import RK_FAILED
from shibui_runtime.common.db import TaskStore
from shibui_runtime.common.envelope import WORKFLOWS
from shibui_runtime.common.envelope import StageResult
from shibui_runtime.common.envelope import TaskEnvelope
from shibui_runtime.common.progress import ProgressEvent
from shibui_runtime.common.topology import declare_topology
from shibui_runtime.server.claude import run_claude

AMQP_URL = os.environ.get('AMQP_URL', 'amqp://admin:admin@rabbitmq/')
STAGE = os.environ.get('STAGE', 'plan')
WORKER_DIR = os.environ.get('WORKER_DIR', '/home/richter/worker')
MCP_PIPELINE_CONFIG = os.path.join(WORKER_DIR, 'mcp-pipeline.json')
PROMPTS_DIR = os.path.join(os.path.dirname(__file__), 'prompts')

logging.basicConfig(
    level=logging.DEBUG,
    format='%(asctime)s [%(levelname)s] %(message)s',
    handlers=[logging.StreamHandler(sys.stderr)],
)
log = logging.getLogger('pipeline-worker')
logging.getLogger('aio_pika').setLevel(logging.WARNING)
logging.getLogger('aiormq').setLevel(logging.WARNING)
logging.getLogger('pamqp').setLevel(logging.WARNING)


_jinja_env = Environment(
    loader=FileSystemLoader(PROMPTS_DIR),
    autoescape=False,  # noqa: S701
    trim_blocks=True,
    lstrip_blocks=True,
    keep_trailing_newline=True,
)


def build_prompt(envelope: TaskEnvelope) -> str:
    """Render the stage prompt template with the envelope as context.

    Templates pull what they need from `envelope.model_dump()` directly
    (e.g. `{{ results.plan.data.response }}`). Falls back from the
    workflow-specific template to plan-implement-review for shared stages.
    """
    template = _jinja_env.select_template(
        [f'{envelope.workflow}/{envelope.stage}.md', f'plan-implement-review/{envelope.stage}.md']
    )
    return template.render(envelope.model_dump())


def read_mcp_result(path: Path) -> dict[str, object] | None:
    """Read and parse the result file written by the MCP report_result tool."""
    if not path.exists():
        return None
    try:
        data = json.loads(path.read_text())
        path.unlink()
        return data
    except (json.JSONDecodeError, OSError) as e:
        log.error('failed to read MCP result: %s', e)
        return None


def determine_next_route(envelope: TaskEnvelope) -> str:
    """Determine the next routing key based on the current stage and result."""
    stage_result = envelope.results.get(envelope.stage)
    verdict = stage_result.data.get('verdict') if stage_result else None

    if verdict == 'complete':
        return RK_COMPLETE
    if verdict == 'fail':
        return RK_FAILED
    if verdict == 'respond':
        return f'task.{envelope.stage}.response'
    if verdict == 'prev':
        if envelope.iteration >= envelope.max_iterations:
            log.warning('max iterations (%d) reached, failing task', envelope.max_iterations)
            return RK_FAILED
        prev = envelope.prev_stage()
        if prev:
            envelope.iteration += 1
            envelope.stage = prev
            return f'task.{prev}'
        return RK_FAILED

    # No verdict — advance to next stage
    next_stage = envelope.next_stage()
    if next_stage:
        envelope.stage = next_stage
        return f'task.{next_stage}'

    # Last stage, no verdict — treat as complete
    return RK_COMPLETE


async def _publish_progress(
    exchange: aio_pika.abc.AbstractExchange,
    envelope: TaskEnvelope,
    event_type: str,
    data: dict[str, object] | None = None,
) -> None:
    """Publish a progress event to the progress queue (fire-and-forget)."""
    event = ProgressEvent(
        correlation_id=envelope.correlation_id,
        workflow=envelope.workflow,
        stage=envelope.stage,
        event_type=event_type,
        iteration=envelope.iteration,
        timestamp=datetime.now(UTC).isoformat(),
        data=data or {},
    )
    await exchange.publish(
        aio_pika.Message(body=event.model_dump_json().encode(), content_type='application/json'),
        routing_key='pipeline.progress',
    )


async def main() -> None:
    conn = await aio_pika.connect_robust(AMQP_URL)
    channel = await conn.channel()
    store = await TaskStore.create()

    exchange = await declare_topology(channel)

    queue_name = f'{STAGE}.work'
    queue = await channel.declare_queue(queue_name, durable=True, passive=True)

    log.info('pipeline worker starting (stage=%s, queue=%s)', STAGE, queue_name)

    msg = await queue.get(fail=False)
    if msg is None:
        log.info('no message in %s, exiting', queue_name)
        await conn.close()
        return

    async with msg.process():
        try:
            envelope = TaskEnvelope.model_validate_json(msg.body)
        except Exception:
            log.exception('failed to parse envelope from %s', queue_name)
            await conn.close()
            return

        log.info(
            'processing task %s (workflow=%s, stage=%s, iteration=%d)',
            envelope.correlation_id,
            envelope.workflow,
            envelope.stage,
            envelope.iteration,
        )

        # Validate workflow exists
        if envelope.workflow not in WORKFLOWS:
            log.error('unknown workflow: %s', envelope.workflow)
            await conn.close()
            return

        await store.update_stage_started(envelope.correlation_id, envelope.stage, envelope.iteration)

        # Task-specific result path — avoids races when multiple workers run concurrently
        result_path = Path(f'/tmp/pipeline_result_{envelope.correlation_id}.json')  # noqa: S108
        os.environ['PIPELINE_RESULT_PATH'] = str(result_path)

        # Clean up any stale result file
        if result_path.exists():
            result_path.unlink()

        # Resume previous session: rework iteration takes priority,
        # then fall back to envelope-level session (brainstorm carry-forward)
        session_id = None
        if envelope.iteration > 1:
            prev = envelope.results.get(envelope.stage)
            if prev and prev.session_id:
                session_id = prev.session_id
                log.info('resuming session %s from previous %s iteration', session_id, envelope.stage)
        if session_id is None and envelope.session_id:
            session_id = envelope.session_id
            log.info('resuming session %s from envelope (continuation)', session_id)

        # Notify: stage started
        await _publish_progress(exchange, envelope, 'stage_started')

        # Build prompt and run Claude
        prompt = build_prompt(envelope)
        result, session_id = await run_claude(
            prompt,
            session_id=session_id,
            repo=envelope.repo,
            channel=channel,
            suffix='',
            mcp_config=MCP_PIPELINE_CONFIG,
            correlation_id=envelope.correlation_id,
        )

        # Persist session at envelope level (enables brainstorm carry-forward)
        envelope.session_id = session_id

        # Read structured result from MCP tool
        mcp_result = read_mcp_result(result_path)
        if mcp_result is None:
            log.warning('MCP report_result tool was not called, routing to failures')
            raw_output = result.get('result', json.dumps(result))
            envelope.results[envelope.stage] = StageResult(
                stage=envelope.stage,
                data={'error': 'report_result tool not called', 'raw_output': raw_output[:2000]},
            )
            await store.update_failed(envelope.correlation_id, envelope, error='report_result tool not called')
            await exchange.publish(
                aio_pika.Message(
                    body=envelope.model_dump_json().encode(),
                    content_type='application/json',
                    correlation_id=envelope.correlation_id,
                ),
                routing_key=RK_FAILED,
            )
            log.info('published to %s (tool not called)', RK_FAILED)
        else:
            # Store result in envelope (with session ID for potential resume on rework)
            envelope.results[envelope.stage] = StageResult(stage=envelope.stage, data=mcp_result, session_id=session_id)
            log.info('stage %s result: %s (session=%s)', envelope.stage, json.dumps(mcp_result)[:200], session_id)

            # Notify: stage completed
            snippet = {
                k: v for k, v in mcp_result.items() if k in ('verdict', 'summary', 'pr_url', 'pr_number', 'response')
            }
            await _publish_progress(exchange, envelope, 'stage_completed', snippet)

            # Route to next stage
            routing_key = determine_next_route(envelope)
            if routing_key == RK_COMPLETE:
                await store.update_completed(envelope.correlation_id, envelope)
            elif routing_key == RK_FAILED:
                await store.update_failed(
                    envelope.correlation_id, envelope, error='max iterations reached'
                )
            else:
                await store.update_stage_completed(envelope.correlation_id, envelope)
            await exchange.publish(
                aio_pika.Message(
                    body=envelope.model_dump_json().encode(),
                    content_type='application/json',
                    correlation_id=envelope.correlation_id,
                ),
                routing_key=routing_key,
            )
            log.info(
                'published to %s (task=%s, stage=%s, iteration=%d)',
                routing_key,
                envelope.correlation_id,
                envelope.stage,
                envelope.iteration,
            )

    await store.close()
    await conn.close()


if __name__ == '__main__':
    asyncio.run(main())
