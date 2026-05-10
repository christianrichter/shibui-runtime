"""Submit a task to the plan-implement-review pipeline."""

from __future__ import annotations

import argparse
import asyncio
import sys
from uuid import uuid4

import coolname
import pika

from shibui_runtime.client.pipeline_task import PipelineTask
from shibui_runtime.client.pipeline_task import row_to_pipeline_task
from shibui_runtime.common.constants import AGENT_EXCHANGE
from shibui_runtime.common.constants import DEFAULT_HOST
from shibui_runtime.common.constants import DEFAULT_MAX_ITERATIONS
from shibui_runtime.common.constants import DEFAULT_PASS
from shibui_runtime.common.constants import DEFAULT_USER
from shibui_runtime.common.constants import FAILURES_QUEUE
from shibui_runtime.common.constants import RESULTS_QUEUE
from shibui_runtime.common.constants import RK_COMPLETE
from shibui_runtime.common.constants import RK_FAILED
from shibui_runtime.common.db import TaskStore
from shibui_runtime.common.envelope import WORKFLOWS
from shibui_runtime.common.envelope import TaskEnvelope


def pipeline(args: argparse.Namespace) -> None:
    """Create a task envelope and publish it to the first stage of a workflow."""
    host = getattr(args, 'host', DEFAULT_HOST)
    workflow = getattr(args, 'workflow', 'plan-implement-review')

    if workflow not in WORKFLOWS:
        print(f'Unknown workflow: {workflow}')
        print(f'Available: {", ".join(WORKFLOWS)}')
        sys.exit(2)

    wf = WORKFLOWS[workflow]
    repo = getattr(args, 'repo', None)
    if wf.requires_repo and not repo:
        print(f"error: workflow '{workflow}' requires --repo")
        sys.exit(2)

    stages = wf.stages
    first_stage = stages[0]

    task_id = f'task-{coolname.generate_slug(2)}-{uuid4().hex[:8]}'
    envelope = TaskEnvelope(
        correlation_id=task_id,
        workflow=workflow,
        stage=first_stage,
        original_prompt=args.message,
        repo=repo,
        max_iterations=getattr(args, 'max_iterations', DEFAULT_MAX_ITERATIONS),
        tags=getattr(args, 'tag', []),
    )

    conn = pika.BlockingConnection(
        pika.ConnectionParameters(
            host=host,
            credentials=pika.PlainCredentials(DEFAULT_USER, DEFAULT_PASS),
        )
    )
    ch = conn.channel()
    # Declare full topology (exchange + queues + bindings) so messages are routable.
    # Work queues must match the DLX/TTL arguments used by topology.py.
    dlx_exchange = 'agent.dlx'
    message_ttl = 3_600_000
    ch.exchange_declare(exchange=AGENT_EXCHANGE, exchange_type='topic', durable=True)
    ch.exchange_declare(exchange=dlx_exchange, exchange_type='fanout', durable=True)
    for stage_name in stages:
        queue_name = f'{stage_name}.work'
        ch.queue_declare(
            queue=queue_name,
            durable=True,
            arguments={'x-dead-letter-exchange': dlx_exchange, 'x-message-ttl': message_ttl},
        )
        ch.queue_bind(queue=queue_name, exchange=AGENT_EXCHANGE, routing_key=f'task.{stage_name}')
    ch.queue_declare(queue=RESULTS_QUEUE, durable=True)
    ch.queue_bind(queue=RESULTS_QUEUE, exchange=AGENT_EXCHANGE, routing_key=RK_COMPLETE)
    ch.queue_declare(queue=FAILURES_QUEUE, durable=True)
    ch.queue_bind(queue=FAILURES_QUEUE, exchange=AGENT_EXCHANGE, routing_key=RK_FAILED)

    routing_key = f'task.{first_stage}'
    ch.basic_publish(
        exchange=AGENT_EXCHANGE,
        routing_key=routing_key,
        body=envelope.model_dump_json().encode(),
        properties=pika.BasicProperties(
            correlation_id=task_id,
            content_type='application/json',
        ),
    )

    conn.close()

    asyncio.run(_insert_task(envelope))

    print(f'Pipeline task submitted: {task_id}')
    print(f'Workflow: {workflow}')
    print(f'Stages: {" -> ".join(stages)}')
    print(f'Routing: {routing_key}')


async def _insert_task(envelope: TaskEnvelope) -> None:
    store = await TaskStore.create()
    try:
        await store.create_task(envelope)
    finally:
        await store.close()


async def _fetch_task(task_id_prefix: str) -> PipelineTask | None:
    store = await TaskStore.create()
    try:
        rows = await store.find_by_prefix(task_id_prefix)
    finally:
        await store.close()
    if not rows:
        print(f'No task found matching: {task_id_prefix!r}')
        return None
    if len(rows) > 1:
        print(f'Ambiguous prefix {task_id_prefix!r}, matches:')
        for r in rows:
            print(f'  {r["correlation_id"]}')
        return None
    return row_to_pipeline_task(rows[0])


def show(args: argparse.Namespace) -> None:
    """Print stage results for a task from the database."""
    task = asyncio.run(_fetch_task(args.task_id))
    if task is None:
        sys.exit(1)
    print(f'Task:     {task.task_id}')
    print(f'Workflow: {task.workflow}')
    print(f'Status:   {task.status}')
    print(f'Prompt:   {task.original_prompt}')
    if task.repo:
        print(f'Repo:     {task.repo}')
    if task.tags:
        print(f'Tags:     {", ".join(task.tags)}')
    if task.error:
        print(f'Error:    {task.error}')

    stages = task.display_results()
    stages_to_show = [args.stage] if getattr(args, 'stage', None) else list(stages.keys())

    for stage_name in stages_to_show:
        data = stages.get(stage_name)
        print(f'\n{"=" * 60}')
        print(f'STAGE: {stage_name}')
        print('=' * 60)
        if data is None:
            print('(no result yet)')
            continue
        if 'response' in data:
            print(data['response'])
        if 'pr_url' in data:
            print(f'PR: {data["pr_url"]}')
        if 'branch' in data:
            print(f'Branch: {data["branch"]}')
        if 'pr_number' in data:
            print(f'PR #{data["pr_number"]}')
        if 'verdict' in data:
            print(f'Verdict: {data["verdict"]}')
        if 'summary' in data:
            print(f'Summary: {data["summary"]}')
        if 'issues' in data:
            for issue in data['issues']:
                print(f'  - {issue}')
        if 'error' in data:
            print(f'Error: {data["error"]}')
