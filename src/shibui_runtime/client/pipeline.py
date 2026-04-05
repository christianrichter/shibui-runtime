"""Submit a task to the plan-implement-review pipeline."""

from __future__ import annotations

import argparse
from uuid import uuid4

import coolname
import pika

from shibui_runtime.constants import AGENT_EXCHANGE
from shibui_runtime.constants import DEFAULT_HOST
from shibui_runtime.constants import DEFAULT_MAX_ITERATIONS
from shibui_runtime.constants import DEFAULT_PASS
from shibui_runtime.constants import DEFAULT_USER
from shibui_runtime.constants import FAILURES_QUEUE
from shibui_runtime.constants import RESULTS_QUEUE
from shibui_runtime.constants import RK_COMPLETE
from shibui_runtime.constants import RK_FAILED
from shibui_runtime.envelope import WORKFLOWS
from shibui_runtime.envelope import TaskEnvelope


def pipeline(args: argparse.Namespace) -> None:
    """Create a task envelope and publish it to the first stage of a workflow."""
    host = getattr(args, 'host', DEFAULT_HOST)
    workflow = getattr(args, 'workflow', 'plan-implement-review')

    if workflow not in WORKFLOWS:
        print(f'Unknown workflow: {workflow}')
        print(f'Available: {", ".join(WORKFLOWS)}')
        return

    stages = WORKFLOWS[workflow]
    first_stage = stages[0]

    task_id = f'task-{coolname.generate_slug(2)}-{uuid4().hex[:8]}'
    envelope = TaskEnvelope(
        correlation_id=task_id,
        workflow=workflow,
        stage=first_stage,
        original_prompt=args.message,
        repo=getattr(args, 'repo', None),
        max_iterations=getattr(args, 'max_iterations', DEFAULT_MAX_ITERATIONS),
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

    print(f'Pipeline task submitted: {task_id}')
    print(f'Workflow: {workflow}')
    print(f'Stages: {" -> ".join(stages)}')
    print(f'Routing: {routing_key}')
