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

from shibui_runtime.constants import RK_COMPLETE
from shibui_runtime.constants import RK_FAILED
from shibui_runtime.envelope import WORKFLOWS
from shibui_runtime.envelope import StageResult
from shibui_runtime.envelope import TaskEnvelope
from shibui_runtime.progress import ProgressEvent
from shibui_runtime.topology import declare_topology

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


def load_prompt(workflow: str, stage: str) -> str:
    """Load the system prompt template for a given workflow and stage.

    Falls back to plan-implement-review templates for shared stages
    (e.g. brainstorm-pipeline reuses plan/implement/review prompts).
    """
    path = os.path.join(PROMPTS_DIR, workflow, f'{stage}.md')
    if not os.path.exists(path):
        path = os.path.join(PROMPTS_DIR, 'plan-implement-review', f'{stage}.md')
    with open(path) as f:
        return f.read()


def load_reply_prompt(workflow: str, stage: str) -> str:
    """Load the continuation prompt for a user reply to a respond verdict.

    Tries workflow/stage-specific override first, falls back to the shared
    template. Temporary: this branch goes away once build_prompt() switches
    to jinja templates that can conditionally render on user_reply.
    """
    path = os.path.join(PROMPTS_DIR, workflow, f'{stage}.reply.md')
    if not os.path.exists(path):
        path = os.path.join(PROMPTS_DIR, '_shared', 'reply.md')
    with open(path) as f:
        return f.read()


def build_prompt(envelope: TaskEnvelope) -> str:
    """Assemble the full prompt from the template and envelope context.

    NOTE: uses str.format() — prompt templates in prompts/ must not contain
    literal curly braces (e.g. JSON examples). If that becomes necessary,
    switch to string.Template ($var syntax) to avoid KeyError/ValueError.
    """
    if envelope.user_reply is not None:
        template = load_reply_prompt(envelope.workflow, envelope.stage)
        return template.format(user_reply=envelope.user_reply)

    template = load_prompt(envelope.workflow, envelope.stage)

    # Gather context from accumulated results
    plan_spec = ''
    if 'plan' in envelope.results:
        plan_spec = envelope.results['plan'].data.get('response', '')

    pr_url = ''
    branch = ''
    if 'implement' in envelope.results:
        pr_url = envelope.results['implement'].data.get('pr_url', '')
        branch = envelope.results['implement'].data.get('branch', '')

    review_feedback = ''
    if 'review' in envelope.results and envelope.iteration > 1:
        review = envelope.results['review']
        issues = review.data.get('issues', [])
        summary = review.data.get('summary', '')
        review_feedback = f'## Review Feedback (from iteration {envelope.iteration - 1})\n\n'
        review_feedback += f'{summary}\n\n'
        if issues:
            review_feedback += 'Issues to address:\n'
            for issue in issues:
                review_feedback += f'- {issue}\n'

    return template.format(
        original_prompt=envelope.original_prompt,
        repo=envelope.repo or '(not specified)',
        correlation_id=envelope.correlation_id,
        plan_spec=plan_spec or '(no plan yet)',
        pr_url=pr_url or '(no PR yet)',
        branch=branch or f'agent/{envelope.correlation_id}',
        iteration=envelope.iteration,
        max_iterations=envelope.max_iterations,
        review_feedback=review_feedback,
    )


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
    from shibui_runtime.claude import run_claude

    conn = await aio_pika.connect_robust(AMQP_URL)
    channel = await conn.channel()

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

    await conn.close()


if __name__ == '__main__':
    asyncio.run(main())
