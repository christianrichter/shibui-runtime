"""Declaring the factory's queues and exchanges (contracts R1 to R3).

The orchestrator and the API declare, at start, what they use, plus the dead-letter exchange and queue. Declaring is
idempotent; a queue that exists with other arguments fails the declaration, and that failure is wanted (contracts R3).
A worker declares only its own status queue: it looks up what the orchestrator declared (contracts R3, R5a).
"""

from __future__ import annotations

import aio_pika

from shibui_runtime.factory.contracts import COMMANDS_QUEUE
from shibui_runtime.factory.contracts import DEAD_LETTER_EXCHANGE
from shibui_runtime.factory.contracts import DEAD_LETTER_QUEUE
from shibui_runtime.factory.contracts import DURABLE_QUEUE_ARGUMENTS
from shibui_runtime.factory.contracts import EVENTS_EXCHANGE
from shibui_runtime.factory.contracts import RESULTS_EXCHANGE
from shibui_runtime.factory.contracts import RESULTS_QUEUE
from shibui_runtime.factory.contracts import jobs_queue


async def declare_dead_letters(channel: aio_pika.abc.AbstractChannel) -> None:
    """`factory.dlx` (fanout) and `factory.dead-letters` bound to it; the queue itself dead-letters nowhere."""
    dlx = await channel.declare_exchange(DEAD_LETTER_EXCHANGE, aio_pika.ExchangeType.FANOUT, durable=True)
    queue = await channel.declare_queue(DEAD_LETTER_QUEUE, durable=True, arguments={'x-queue-type': 'classic'})
    await queue.bind(dlx)


async def declare_durable_queue(channel: aio_pika.abc.AbstractChannel, name: str) -> aio_pika.abc.AbstractQueue:
    """A durable classic queue with the arguments of contracts R2."""
    return await channel.declare_queue(name, durable=True, arguments=dict(DURABLE_QUEUE_ARGUMENTS))


async def declare_events_exchange(channel: aio_pika.abc.AbstractChannel) -> aio_pika.abc.AbstractExchange:
    return await channel.declare_exchange(EVENTS_EXCHANGE, aio_pika.ExchangeType.TOPIC, durable=True)


async def find_worker_topology(
    channel: aio_pika.abc.AbstractChannel, pool: str | None
) -> tuple[aio_pika.abc.AbstractQueue | None, aio_pika.abc.AbstractExchange]:
    """A worker's jobs queue and the results exchange, looked up and never declared: declaring takes `configure`, which
    also allows deleting (contracts R3, R5a). A missing one raises. Without a pool, a worker with a job file, no jobs
    queue is looked up (worker R2, D42)."""
    queue = await channel.get_queue(jobs_queue(pool), ensure=True) if pool is not None else None
    return queue, await channel.get_exchange(RESULTS_EXCHANGE, ensure=True)


async def declare_orchestrator_topology(
    channel: aio_pika.abc.AbstractChannel,
) -> tuple[aio_pika.abc.AbstractQueue, aio_pika.abc.AbstractQueue]:
    """orchestrator R1: `factory.commands`, `factory.results` with the exchange bound to it, `factory.jobs.default` and
    `factory.events`, and the dead letters. Returns the commands and the results queue."""
    await declare_dead_letters(channel)
    commands = await declare_durable_queue(channel, COMMANDS_QUEUE)
    results = await declare_durable_queue(channel, RESULTS_QUEUE)
    await results.bind(await channel.declare_exchange(RESULTS_EXCHANGE, aio_pika.ExchangeType.FANOUT, durable=True))
    await declare_durable_queue(channel, jobs_queue())
    await declare_events_exchange(channel)
    return commands, results


async def declare_api_topology(channel: aio_pika.abc.AbstractChannel) -> None:
    """api R2: `factory.commands`, `factory.events` and the dead letters."""
    await declare_dead_letters(channel)
    await declare_durable_queue(channel, COMMANDS_QUEUE)
    await declare_events_exchange(channel)
