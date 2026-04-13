"""RabbitMQ topology declarations for the multi-stage pipeline.

Declares the topic exchange, per-stage work queues (derived from WORKFLOWS),
terminal queues (results, failures), and dead-letter exchange. All declarations
are idempotent — safe to call on every startup.
"""

from __future__ import annotations

import logging

import aio_pika

from shibui_runtime.common.constants import AGENT_EXCHANGE
from shibui_runtime.common.constants import FAILURES_QUEUE
from shibui_runtime.common.constants import PROGRESS_QUEUE
from shibui_runtime.common.constants import RESULTS_QUEUE
from shibui_runtime.common.constants import RK_COMPLETE
from shibui_runtime.common.constants import RK_FAILED
from shibui_runtime.common.envelope import WORKFLOWS

log = logging.getLogger(__name__)

DLX_EXCHANGE = 'agent.dlx'
DLX_QUEUE = 'agent.dead-letters'
MESSAGE_TTL = 3_600_000  # 1 hour


def build_queue_bindings() -> dict[str, str]:
    """Derive queue bindings from all registered workflows.

    Returns a dict mapping queue name to routing key. Stage queues follow
    the convention ``{stage}.work`` bound to ``task.{stage}``.
    """
    bindings: dict[str, str] = {
        RESULTS_QUEUE: RK_COMPLETE,
        FAILURES_QUEUE: RK_FAILED,
        PROGRESS_QUEUE: 'pipeline.progress',
    }
    for wf in WORKFLOWS.values():
        for stage in wf.stages:
            bindings[f'{stage}.work'] = f'task.{stage}'
    return bindings


async def declare_topology(channel: aio_pika.abc.AbstractChannel) -> aio_pika.abc.AbstractExchange:
    """Declare the full pipeline topology on the given channel.

    Returns the ``agent.exchange`` exchange object for publishing.
    """
    # Dead-letter exchange + queue
    dlx = await channel.declare_exchange(DLX_EXCHANGE, aio_pika.ExchangeType.FANOUT, durable=True)
    dlx_q = await channel.declare_queue(DLX_QUEUE, durable=True)
    await dlx_q.bind(dlx)
    log.info('declared DLX: %s -> %s', DLX_EXCHANGE, DLX_QUEUE)

    # Main topic exchange
    exchange = await channel.declare_exchange(AGENT_EXCHANGE, aio_pika.ExchangeType.TOPIC, durable=True)
    log.info('declared exchange: %s', AGENT_EXCHANGE)

    # Per-stage and terminal queues
    bindings = build_queue_bindings()
    for queue_name, routing_key in bindings.items():
        args: dict[str, aio_pika.abc.FieldValue] = {}
        if queue_name.endswith('.work'):
            args['x-dead-letter-exchange'] = DLX_EXCHANGE
            args['x-message-ttl'] = MESSAGE_TTL
        q = await channel.declare_queue(queue_name, durable=True, arguments=args)
        await q.bind(exchange, routing_key=routing_key)
        log.info('declared queue: %s <- %s', queue_name, routing_key)

    return exchange
