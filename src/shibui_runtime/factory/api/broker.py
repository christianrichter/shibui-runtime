"""The API's broker (api R2, R13, R15, R19): commands with confirms; its own queue for events, exclusive and
auto-delete, bound per followed task to its job events (R30); the robust connection restores the queue and its
bindings after a loss. The start runs in two steps, so that the workers' broker account is made between them (R2,
R31): `connect` makes the declarations, `listen` the API's own queue."""

from __future__ import annotations

import logging
from collections.abc import Callable
from typing import Any
from uuid import UUID
from uuid import uuid4

import aio_pika
import aiormq
from pydantic import TypeAdapter

from shibui_runtime.factory import contracts as c
from shibui_runtime.factory.store import OutboxRow
from shibui_runtime.factory.topology import declare_api_topology

log = logging.getLogger(__name__)

COMMANDS: TypeAdapter[Any] = TypeAdapter(c.Command)
CONFIRM_TIMEOUT_S = 30.0


class AmqpApiBroker:
    def __init__(self, connection: aio_pika.abc.AbstractRobustConnection) -> None:
        self.connection = connection
        self.up = True
        self.queue_name = f'factory.api.{uuid4().hex[:8]}'
        self.on_event: Callable[[bytes], None] = lambda body: None
        self.on_restored: Callable[[], None] = lambda: None
        self._commands: aio_pika.abc.AbstractChannel | None = None
        self._exchange: aio_pika.abc.AbstractExchange | None = None
        self._queue: aio_pika.abc.AbstractQueue | None = None

    @classmethod
    async def connect(cls, url: str) -> AmqpApiBroker:
        """R2: the connection and the declarations; `listen` comes after the workers' account (R31)."""
        broker = cls(await aio_pika.connect_robust(url, timeout=30))
        await broker.declare()
        return broker

    @property
    def connected(self) -> bool:
        return self.up and not self.connection.is_closed

    async def declare(self) -> None:
        """R2: the declarations (contracts R3), on the channel the commands are published on."""
        self._commands = await self.connection.channel(publisher_confirms=True, on_return_raises=True)
        await declare_api_topology(self._commands)

    async def listen(self) -> None:
        """R2: the API's own queue, with no bindings yet and no dead-letter exchange (R20), and its consumer."""
        events = await self.connection.channel()
        self._exchange = await events.get_exchange(c.EVENTS_EXCHANGE, ensure=False)
        self._queue = await events.declare_queue(self.queue_name, exclusive=True, auto_delete=True)

        async def on_message(message: aio_pika.abc.AbstractIncomingMessage) -> None:
            self.on_event(message.body)

        await self._queue.consume(on_message, no_ack=True)
        self.watch()

    def watch(self) -> None:
        """R3, R19: a lost connection makes `/health` answer 503; once it is back, every open stream gets a new
        `state`. aio-pika calls the reconnect callbacks after it has restored the channels, so the queue's bindings
        and its consumer are back before that `state` is read (R15's order)."""

        def lost(*_: Any) -> None:
            self.up = False
            log.warning('the broker connection was lost')

        def back(*_: Any) -> None:
            self.up = True
            self.on_restored()

        self.connection.close_callbacks.add(lost)
        self.connection.reconnect_callbacks.add(back)

    async def publish_command(self, row: OutboxRow) -> None:
        assert self._commands is not None
        command = COMMANDS.validate_python(row.body)
        confirmation = await self._commands.default_exchange.publish(
            c.amqp_message(command, persistent=True), routing_key=c.COMMANDS_QUEUE, timeout=CONFIRM_TIMEOUT_S
        )
        if not isinstance(confirmation, aiormq.spec.Basic.Ack):
            raise RuntimeError(f'the broker answered {confirmation!r}')

    async def bind(self, task_id: UUID) -> None:
        """R30: the task's job events alone (`task.<id>.job.#`, contracts R4)."""
        assert self._queue is not None
        assert self._exchange is not None
        await self._queue.bind(self._exchange, routing_key=c.events_key(task_id))

    async def unbind(self, task_id: UUID) -> None:
        assert self._queue is not None
        assert self._exchange is not None
        await self._queue.unbind(self._exchange, routing_key=c.events_key(task_id))

    async def close(self) -> None:
        await self.connection.close()
