"""Declaring the factory's exchanges and queues (contracts R1 to R3).

The API declares, at start, `factory.events` and the dead-letter exchange and queue. Declaring is idempotent; one that
exists with other arguments fails the declaration, and that failure is wanted (contracts R3). A worker declares
nothing: it looks up `factory.events`, which the API declared (contracts R3, R5a; worker/broker.py).
"""

from __future__ import annotations

import aio_pika

from shibui_runtime.factory.contracts import DEAD_LETTER_EXCHANGE
from shibui_runtime.factory.contracts import DEAD_LETTER_QUEUE
from shibui_runtime.factory.contracts import EVENTS_EXCHANGE


async def declare_dead_letters(channel: aio_pika.abc.AbstractChannel) -> None:
    """`factory.dlx` (fanout) and `factory.dead-letters` bound to it; the queue itself dead-letters nowhere."""
    dlx = await channel.declare_exchange(DEAD_LETTER_EXCHANGE, aio_pika.ExchangeType.FANOUT, durable=True)
    queue = await channel.declare_queue(DEAD_LETTER_QUEUE, durable=True, arguments={'x-queue-type': 'classic'})
    await queue.bind(dlx)


async def declare_events_exchange(channel: aio_pika.abc.AbstractChannel) -> aio_pika.abc.AbstractExchange:
    return await channel.declare_exchange(EVENTS_EXCHANGE, aio_pika.ExchangeType.TOPIC, durable=True)


async def declare_api_topology(channel: aio_pika.abc.AbstractChannel) -> None:
    """api R2: `factory.events` and the dead letters."""
    await declare_dead_letters(channel)
    await declare_events_exchange(channel)
