"""The orchestrator's start (R1) and its broker: the jobs with confirms (R20), the events without (R22), the commands
and the results consumed with a prefetch of 1 each, and the connection's loss and return (R19a)."""

from __future__ import annotations

import asyncio
import contextlib
import logging
import os
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

import aio_pika
import aiormq
from pydantic import BaseModel

from shibui_runtime.factory import contracts as c
from shibui_runtime.factory.orchestrator.core import Orchestrator
from shibui_runtime.factory.topology import declare_durable_queue
from shibui_runtime.factory.topology import declare_orchestrator_topology
from shibui_runtime.factory.worker.broker import amqp_message

log = logging.getLogger(__name__)

EVENT_PUBLISH_TIMEOUT_S = 2.0
JOB_CONFIRM_TIMEOUT_S = 30.0


@dataclass(frozen=True)
class Config:
    database_url: str
    amqp_url: str
    sweep_s: float = 30.0

    @classmethod
    def from_env(cls, env: Mapping[str, str]) -> Config:
        missing = [name for name in ('DATABASE_URL', 'AMQP_URL') if not env.get(name)]
        if missing:
            raise SystemExit(f'missing configuration: {", ".join(missing)}')
        return cls(env['DATABASE_URL'], env['AMQP_URL'], float(env.get('FACTORY_SWEEP_S') or 30))


class AmqpPublisher:
    """The orchestrator's side of the broker, and the owner of every channel it opens. aio-pika's robust connection
    holds its channels weakly and restores after a reconnect only those still alive; a channel nothing else refers to
    is freed by the garbage collector once the connection drops, so each one is kept here, for the orchestrator's life
    (R19a; orchestrator I10 found the consumers' channels gone after a broker outage of 6 minutes)."""

    def __init__(self, connection: aio_pika.abc.AbstractRobustConnection) -> None:
        self.connection = connection
        self.up = True
        self._jobs: aio_pika.abc.AbstractChannel | None = None
        self._events_channel: aio_pika.abc.AbstractChannel | None = None
        self._events: aio_pika.abc.AbstractExchange | None = None
        self._consumers: list[aio_pika.abc.AbstractChannel] = []

    @property
    def connected(self) -> bool:
        return self.up and not self.connection.is_closed

    async def setup(self) -> tuple[aio_pika.abc.AbstractQueue, aio_pika.abc.AbstractQueue]:
        """R1: the declarations (contracts R3). Returns the commands and the results queue."""
        self._jobs = await self.connection.channel(publisher_confirms=True, on_return_raises=True)
        queues = await declare_orchestrator_topology(self._jobs)
        self._events_channel = await self.connection.channel(publisher_confirms=False)
        self._events = await self._events_channel.get_exchange(c.EVENTS_EXCHANGE, ensure=False)
        return queues

    async def consume(self, orchestrator: Orchestrator) -> None:
        """R1: `factory.commands` and `factory.results`, each on a channel of its own, kept (above)."""
        for queue_name in (c.COMMANDS_QUEUE, c.RESULTS_QUEUE):
            self._consumers.append(await consume(self.connection, queue_name, orchestrator))

    async def publish_job(self, job: c.ClaudeJob) -> None:
        assert self._jobs is not None
        confirmation = await self._jobs.default_exchange.publish(
            amqp_message(job, persistent=True), routing_key=c.jobs_queue(job.pool), timeout=JOB_CONFIRM_TIMEOUT_S
        )
        if not isinstance(confirmation, aiormq.spec.Basic.Ack):
            raise RuntimeError(f'the broker answered {confirmation!r}')

    async def publish_event(self, event: BaseModel, routing_key: str) -> None:
        assert self._events is not None
        try:
            # not mandatory: an event nobody follows is dropped, not returned
            await self._events.publish(
                amqp_message(event, persistent=False),
                routing_key=routing_key,
                mandatory=False,
                timeout=EVENT_PUBLISH_TIMEOUT_S,
            )
        except Exception as e:
            log.warning('event %s lost: %r', routing_key, e)


class AmqpDelivery:
    def __init__(self, message: aio_pika.abc.AbstractIncomingMessage) -> None:
        self.message = message
        self.body = message.body

    async def ack(self) -> None:
        await self.message.ack()

    async def reject(self, requeue: bool) -> None:
        await self.message.reject(requeue=requeue)


async def consume(
    connection: aio_pika.abc.AbstractRobustConnection, queue_name: str, orchestrator: Orchestrator
) -> aio_pika.abc.AbstractChannel:
    """R1: each queue on its own channel with a prefetch of 1; the units take turns (D1). The queue is declared on
    that channel, so the robust channel restores it, and its consumer, after a reconnect (R19a); a queue it only looks
    up (`get_queue(ensure=False)`) isn't restored, and the orchestrator would consume nothing after a broker outage.
    Returns the channel, which the caller keeps (AmqpPublisher): the connection doesn't."""
    channel = await connection.channel()
    await channel.set_qos(prefetch_count=1)
    queue = await declare_durable_queue(channel, queue_name)

    async def on_message(message: aio_pika.abc.AbstractIncomingMessage) -> None:
        await orchestrator.handle(queue_name, AmqpDelivery(message))

    await queue.consume(on_message)
    return channel


def watch_connection(
    connection: aio_pika.abc.AbstractRobustConnection, publisher: AmqpPublisher, orchestrator: Orchestrator
) -> None:
    """R19a: a lost connection stops the sweep until a fresh lease; once it is back, the next tick gives one."""

    def lost(*_: Any) -> None:
        publisher.up = False
        orchestrator.outage('the broker connection was lost')

    def back(*_: Any) -> None:
        publisher.up = True
        log.info('the broker connection is back')

    connection.close_callbacks.add(lost)
    connection.reconnect_callbacks.add(back)


async def run(env: Mapping[str, str] | None = None) -> None:
    from shibui_runtime.factory.store.postgres import PgStore

    config = Config.from_env(os.environ if env is None else env)
    store = await PgStore.connect(config.database_url)  # store R4: the migrations first
    try:
        connection = await aio_pika.connect_robust(config.amqp_url, timeout=30)
        publisher = AmqpPublisher(connection)
        await publisher.setup()
        orchestrator = Orchestrator(store, publisher)
        watch_connection(connection, publisher, orchestrator)
        await orchestrator.start()
        await publisher.consume(orchestrator)
        log.info('consuming %s and %s, a sweep every %.0f s', c.COMMANDS_QUEUE, c.RESULTS_QUEUE, config.sweep_s)
        while True:
            await asyncio.sleep(config.sweep_s)
            await orchestrator.tick()
    finally:
        await store.close()


def main() -> int:
    logging.basicConfig(level=logging.INFO, format='%(asctime)s %(levelname)s %(name)s: %(message)s')
    for name in ('aiormq', 'aio_pika'):
        logging.getLogger(name).setLevel(logging.WARNING)
    with contextlib.suppress(KeyboardInterrupt):
        asyncio.run(run())
    return 1  # it runs until stopped; Compose restarts it (R23)
