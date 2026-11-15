"""The worker's side of RabbitMQ: one job message (worker R5), result messages with confirms (R7, R21), heartbeats
from a background task (R8), the events, redacted and cut (R16, D34; contracts R6, R7, R16, R18) and its task's status
events, for a cancel (R30)."""

from __future__ import annotations

import asyncio
import contextlib
import logging
import time
from collections.abc import Callable
from datetime import UTC
from datetime import datetime
from typing import Any
from typing import ClassVar
from typing import Protocol
from uuid import UUID
from uuid import uuid4

import aio_pika
import aiormq
from pydantic import BaseModel

from shibui_runtime.factory import contracts as c
from shibui_runtime.factory.topology import find_worker_topology
from shibui_runtime.factory.worker.config import redact

log = logging.getLogger(__name__)

EVENT_PUBLISH_TIMEOUT_S = 2.0
RETRY_PAUSE_S = 2.0
PREVIEW_CHARS = 2000  # contracts R18, worker D34: `tool_use`'s input and `tool_result`'s text, cut after the redaction
PREVIEW_FIELDS = ('input_preview', 'preview')


class PublishFailedError(Exception):
    """The broker didn't confirm a result message in time."""


class Delivery(Protocol):
    body: bytes

    async def ack(self) -> None: ...

    async def reject(self, requeue: bool) -> None: ...


class Broker(Protocol):
    async def get_job(self) -> Delivery | None:
        """One message from the pool's jobs queue, unacknowledged; None when the queue is empty."""
        ...

    async def publish_result(self, message: BaseModel, *, timeout_s: float, retry: bool) -> None:
        """Persistent, to `factory.results-in`, waiting for the broker's confirm; raises PublishFailedError.

        With `retry`, failed attempts are repeated (a lost connection is re-established meanwhile) until `timeout_s`.
        """
        ...

    async def publish_event(self, event: BaseModel, routing_key: str) -> None:
        """Transient, to `factory.events`, without a confirm; never raises: an event lost is a gap in `seq`."""
        ...

    async def watch_task(self, task_id: UUID, job_id: UUID, on_event: Callable[[bytes], None]) -> None:
        """R30: an exclusive, auto-delete queue bound to the task's status events (contracts R4) and consumed, the body
        of each message the orchestrator sent to `on_event` (contracts R4a); a reconnect declares, binds and consumes
        it again."""
        ...

    async def close(self) -> None: ...


def now() -> datetime:
    return datetime.now(UTC)


def amqp_message(message: BaseModel, *, persistent: bool, user_id: str | None = None) -> aio_pika.Message:
    """Contracts R6 and R7: JSON in UTF-8 with the properties of `amqp_properties()`; `user_id` for contracts R4a."""
    props = c.amqp_properties(message)
    return aio_pika.Message(
        body=message.model_dump_json().encode(),
        content_type=props['content_type'],
        type=props.get('type'),
        message_id=props.get('message_id'),
        user_id=user_id,
        delivery_mode=aio_pika.DeliveryMode.PERSISTENT if persistent else aio_pika.DeliveryMode.NOT_PERSISTENT,
    )


class _AmqpDelivery:
    def __init__(self, message: aio_pika.abc.AbstractIncomingMessage) -> None:
        self._message = message
        self.body = message.body

    async def ack(self) -> None:
        await self._message.ack()

    async def reject(self, requeue: bool) -> None:
        await self._message.reject(requeue=requeue)


class AmqpBroker:
    """aio-pika with a robust connection: it reconnects by itself, and a publish meanwhile fails and is retried."""

    def __init__(self, connection: aio_pika.abc.AbstractRobustConnection, pool: str) -> None:
        self.connection = connection
        self.pool = pool
        # kept here, as the orchestrator keeps its channels: a robust connection holds them weakly (orchestrator R19a)
        self._confirm_channel: aio_pika.abc.AbstractChannel | None = None
        self._event_channel: aio_pika.abc.AbstractChannel | None = None
        self._jobs: aio_pika.abc.AbstractQueue | None = None
        self._results: aio_pika.abc.AbstractExchange | None = None
        self._events: aio_pika.abc.AbstractExchange | None = None
        self._status_queue: aio_pika.abc.AbstractQueue | None = None  # R30

    @classmethod
    async def connect(cls, url: str, pool: str) -> AmqpBroker:
        connection = await aio_pika.connect_robust(url, timeout=30)
        broker = cls(connection, pool)
        try:
            await broker._setup()
        except Exception:
            await broker.close()
            raise
        return broker

    async def _setup(self) -> None:
        # results with confirms (contracts R7); a returned message counts as unconfirmed
        self._confirm_channel = await self.connection.channel(publisher_confirms=True, on_return_raises=True)
        self._jobs, self._results = await find_worker_topology(self._confirm_channel, self.pool)
        # events without confirms, on their own channel
        self._event_channel = await self.connection.channel(publisher_confirms=False)
        self._events = await self._event_channel.get_exchange(c.EVENTS_EXCHANGE, ensure=True)

    async def get_job(self) -> Delivery | None:
        assert self._jobs is not None
        message = await self._jobs.get(no_ack=False, fail=False, timeout=30)
        return _AmqpDelivery(message) if message is not None else None

    async def _publish_once(self, message: BaseModel, timeout_s: float) -> None:
        assert self._results is not None
        confirmation = await self._results.publish(
            amqp_message(message, persistent=True), routing_key='', timeout=timeout_s
        )
        if not isinstance(confirmation, aiormq.spec.Basic.Ack):
            raise PublishFailedError(f'the broker answered {confirmation!r}')

    async def publish_result(self, message: BaseModel, *, timeout_s: float, retry: bool) -> None:
        deadline = time.monotonic() + timeout_s
        attempt = 0
        while True:
            attempt += 1
            remaining = deadline - time.monotonic()
            try:
                await self._publish_once(message, max(1.0, min(remaining, 30.0)))
                return
            except Exception as e:
                remaining = deadline - time.monotonic()
                log.warning('publishing %s failed (attempt %d): %r', type(message).__name__, attempt, e)
                if not retry or remaining <= RETRY_PAUSE_S:
                    raise PublishFailedError(f'{type(message).__name__} not confirmed: {e!r}') from e
                await asyncio.sleep(RETRY_PAUSE_S)

    async def publish_event(self, event: BaseModel, routing_key: str) -> None:
        assert self._events is not None
        try:
            await self._events.publish(
                amqp_message(event, persistent=False),
                routing_key=routing_key,
                mandatory=False,
                timeout=EVENT_PUBLISH_TIMEOUT_S,
            )
        except Exception as e:
            log.warning('event %s lost: %r', routing_key, e)

    async def watch_task(self, task_id: UUID, job_id: UUID, on_event: Callable[[bytes], None]) -> None:
        assert self._event_channel is not None
        # named by the worker, not the broker: the robust channel declares it again by its name after a reconnect, and
        # the management API shows whose it is (worker D23, as the API's own queue, api D12)
        name = f'factory.worker.{str(job_id)[:8]}.{uuid4().hex[:8]}'
        queue = await self._event_channel.declare_queue(name, exclusive=True, auto_delete=True)
        self._status_queue = queue  # kept, as the event channel is, for the robust channel's restore
        await queue.bind(c.EVENTS_EXCHANGE, routing_key=c.task_status_key(task_id))

        async def on_message(message: aio_pika.abc.AbstractIncomingMessage) -> None:
            if message.user_id == c.ORCHESTRATOR_USER:
                on_event(message.body)
            else:
                log.warning('a status event from %r, not the orchestrator, is dropped', message.user_id)

        await queue.consume(on_message, no_ack=True)

    async def close(self) -> None:
        with contextlib.suppress(Exception):
            await self.connection.close()


class EventSink:
    """A job attempt's event stream: the IDs, `attempt` and `seq` from 0 (contracts R16), routed by R4's key.

    Every event is redacted here, whatever its kind, and only then are the tool previews cut (worker D34, contracts
    R18), so a cut never leaves part of a secret. `emit` only queues the event; a background task publishes it, so a
    slow broker never holds up the reading of Claude Code's stdout. Events that don't fit the queue are dropped and
    leave a gap in `seq`.
    """

    MODELS: ClassVar[dict[str, type[BaseModel]]] = {
        'thinking': c.ThinkingDelta,
        'text': c.TextDelta,
        'tool_use': c.ToolUse,
        'tool_result': c.ToolResult,
        'result_delta': c.ResultDelta,
    }
    QUEUE_SIZE = 10_000

    def __init__(self, broker: Broker, job: c.ClaudeJob, secrets: tuple[str, ...]) -> None:
        """`secrets`: worker R19's, replaced by `***` in every event (D34)."""
        self.broker = broker
        self.job = job
        self.secrets = secrets
        self.seq = 0
        self.dropped = 0
        self._queue: asyncio.Queue[tuple[BaseModel, str]] = asyncio.Queue(self.QUEUE_SIZE)
        self._task: asyncio.Task[None] | None = None

    async def emit(self, kind: str, fields: dict[str, Any]) -> None:
        fields = {k: redact(v, self.secrets) if isinstance(v, str) else v for k, v in fields.items()}
        for name in PREVIEW_FIELDS:
            if name in fields:
                fields[name] = fields[name][:PREVIEW_CHARS]
        event = self.MODELS[kind](
            task_id=self.job.task_id,
            job_id=self.job.job_id,
            attempt=self.job.attempt,
            seq=self.seq,
            sent_at=now(),
            **fields,
        )
        self.seq += 1  # a lost event leaves a gap, so a client sees it missed one
        if self._task is None:
            self._task = asyncio.create_task(self._drain())
        try:
            self._queue.put_nowait((event, c.job_event_key(self.job.task_id, self.job.job_id, kind)))
        except asyncio.QueueFull:
            self.dropped += 1

    async def _drain(self) -> None:
        while True:
            event, key = await self._queue.get()
            try:
                await self.broker.publish_event(event, key)
            finally:
                self._queue.task_done()

    async def close(self, timeout_s: float = 10.0) -> None:
        """Publishes what is queued, for up to `timeout_s`, then stops."""
        if self._task is None:
            return
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(self._queue.join(), timeout_s)
        self._task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await self._task
        self._task = None
        if self.dropped:
            log.warning('%d events dropped: the broker was too slow', self.dropped)


def job_ids(job: c.ClaudeJob) -> dict[str, Any]:
    """The fields every result message of a job attempt carries, a new message_id each time."""
    return {
        'message_id': uuid4(),
        'job_id': job.job_id,
        'task_id': job.task_id,
        'attempt': job.attempt,
        'sent_at': now(),
    }


class Heartbeats:
    """R8: a `heartbeat` every `interval_s` from start() until stop(), from a background task.

    A heartbeat that fails is retried until the next one is due; a lost connection is re-established by the
    broker meanwhile, and the heartbeats resume. The run goes on regardless.
    """

    def __init__(self, broker: Broker, make: Callable[[], BaseModel], interval_s: float) -> None:
        self.broker = broker
        self.make = make
        self.interval_s = interval_s
        self.sent = 0
        self.failed = 0
        self._task: asyncio.Task[None] | None = None

    def start(self) -> None:
        self._task = asyncio.create_task(self._loop())

    async def _loop(self) -> None:
        next_at = time.monotonic() + self.interval_s
        while True:
            await asyncio.sleep(max(0.0, next_at - time.monotonic()))
            next_at += self.interval_s
            try:
                await self.broker.publish_result(
                    self.make(), timeout_s=max(1.0, next_at - time.monotonic()), retry=True
                )
                self.sent += 1
            except PublishFailedError as e:
                self.failed += 1
                log.warning('heartbeat not confirmed: %s', e)
            # a heartbeat that took longer than the interval: the next one goes out right away
            next_at = max(next_at, time.monotonic())

    async def stop(self) -> None:
        if self._task is not None:
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._task
            self._task = None


def heartbeat_factory(job: c.ClaudeJob) -> Callable[[], c.JobHeartbeat]:
    return lambda: c.JobHeartbeat(**job_ids(job))
