"""Worker A4 at the broker: heartbeats at the interval and after a reconnect (R8), the AMQP properties of results and
events (contracts R6, R7), and the event stream's seq (contracts R16)."""

from __future__ import annotations

import asyncio
import time
from typing import Any
from unittest.mock import AsyncMock
from unittest.mock import MagicMock

import aio_pika
import aiormq
import pytest
from pydantic import BaseModel

from shibui_runtime.factory import contracts as c
from shibui_runtime.factory.topology import declare_worker_topology
from shibui_runtime.factory.worker.broker import AmqpBroker
from shibui_runtime.factory.worker.broker import EventSink
from shibui_runtime.factory.worker.broker import Heartbeats
from shibui_runtime.factory.worker.broker import PublishFailedError
from shibui_runtime.factory.worker.broker import amqp_message
from shibui_runtime.factory.worker.broker import heartbeat_factory
from shibui_runtime.factory.worker.broker import job_ids
from tests.factory_fakes import NOW
from tests.factory_fakes import FakeBroker
from tests.factory_fakes import make_job


async def test_heartbeats_come_at_the_interval() -> None:
    broker = FakeBroker()
    beats = Heartbeats(broker, heartbeat_factory(make_job()), interval_s=0.1)
    start = time.monotonic()
    beats.start()
    await asyncio.sleep(0.55)
    await beats.stop()
    times = [t - start for t, _ in broker.result_times]
    assert len(times) == 5
    for i, t in enumerate(times, start=1):
        assert t == pytest.approx(0.1 * i, abs=0.04)
    assert len({m.message_id for m in broker.results}) == 5  # each heartbeat its own message_id


async def test_heartbeats_resume_after_a_reconnect() -> None:
    """R8: publishes fail while the connection is down; the heartbeats resume once it is back."""
    down = {'until': 0.0}
    broker = FakeBroker(fail=lambda m: time.monotonic() < down['until'])
    beats = Heartbeats(broker, heartbeat_factory(make_job()), interval_s=0.1)
    beats.start()
    await asyncio.sleep(0.15)
    down['until'] = time.monotonic() + 0.35  # the connection drops for 0.35 s
    await asyncio.sleep(0.75)
    await beats.stop()
    times = [t for t, _ in broker.result_times]
    assert any(t > down['until'] for t in times), 'heartbeats after the reconnect'
    assert not any(down['until'] - 0.34 < t < down['until'] for t in times), 'none confirmed while down'
    assert len(times) >= 4


async def test_heartbeats_stop() -> None:
    broker = FakeBroker()
    beats = Heartbeats(broker, heartbeat_factory(make_job()), interval_s=0.05)
    beats.start()
    await asyncio.sleep(0.12)
    await beats.stop()
    count = len(broker.results)
    await asyncio.sleep(0.15)
    assert len(broker.results) == count


async def test_events_count_seq_from_zero_and_carry_the_attempt() -> None:
    job = make_job(attempt=2)
    broker = FakeBroker()
    sink = EventSink(broker, job)
    await sink.emit('text', {'text': 'a'})
    await sink.emit('tool_use', {'name': 'Bash', 'input_preview': '{}'})
    await sink.emit('thinking', {'text': 'b'})
    await sink.close()
    assert [(e.seq, e.attempt, e.kind) for _, e in broker.events] == [
        (0, 2, 'text'),
        (1, 2, 'tool_use'),
        (2, 2, 'thinking'),
    ]
    assert broker.events[1][0] == f'task.{job.task_id}.job.{job.job_id}.tool_use'


def test_results_are_persistent_and_events_transient() -> None:
    """Contracts R6, R7."""
    job = make_job()
    started = c.JobStarted(**job_ids(job), worker='w', claude_version='2.1.316', heartbeat_s=60)
    message = amqp_message(started, persistent=True)
    assert message.delivery_mode == aio_pika.DeliveryMode.PERSISTENT
    assert (message.content_type, message.type, message.message_id) == (
        'application/json',
        'started',
        str(started.message_id),
    )
    assert c.JobStarted.model_validate_json(message.body) == started
    event = c.TextDelta(task_id=job.task_id, job_id=job.job_id, attempt=1, seq=0, sent_at=started.sent_at, text='x')
    message = amqp_message(event, persistent=False)
    assert message.delivery_mode == aio_pika.DeliveryMode.NOT_PERSISTENT
    assert (message.type, message.message_id) == ('text', None)
    spec = amqp_message(job, persistent=True)
    assert spec.message_id == f'{job.job_id}:{job.attempt}'


def amqp_broker(publish: Any) -> tuple[AmqpBroker, MagicMock]:
    broker = AmqpBroker(MagicMock(), 'default')
    channel = MagicMock()
    channel.default_exchange.publish = publish
    broker._confirm_channel = channel
    broker._events = MagicMock()
    broker._events.publish = AsyncMock(side_effect=ConnectionError('down'))
    return broker, channel


def heartbeat() -> BaseModel:
    return c.JobHeartbeat(**job_ids(make_job()))


async def test_publish_result_goes_to_the_results_queue_with_a_confirm() -> None:
    publish = AsyncMock(return_value=aiormq.spec.Basic.Ack())
    broker, _ = amqp_broker(publish)
    await broker.publish_result(heartbeat(), timeout_s=5, retry=False)
    args, kwargs = publish.call_args
    assert kwargs['routing_key'] == c.RESULTS_QUEUE
    assert args[0].delivery_mode == aio_pika.DeliveryMode.PERSISTENT


async def test_a_nack_or_a_return_is_not_a_confirm() -> None:
    broker, _ = amqp_broker(AsyncMock(return_value=MagicMock()))  # a returned message
    with pytest.raises(PublishFailedError):
        await broker.publish_result(heartbeat(), timeout_s=5, retry=False)
    broker, _ = amqp_broker(AsyncMock(side_effect=aiormq.exceptions.DeliveryError(None, None)))
    with pytest.raises(PublishFailedError):
        await broker.publish_result(heartbeat(), timeout_s=5, retry=False)


async def test_publish_result_retries_until_confirmed(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr('shibui_runtime.factory.worker.broker.RETRY_PAUSE_S', 0.01)
    publish = AsyncMock(
        side_effect=[aiormq.exceptions.ChannelInvalidStateError('reconnecting'), aiormq.spec.Basic.Ack()]
    )
    broker, _ = amqp_broker(publish)
    await broker.publish_result(heartbeat(), timeout_s=5, retry=True)
    assert publish.call_count == 2


async def test_a_lost_event_does_not_raise() -> None:
    broker, _ = amqp_broker(AsyncMock())
    job = make_job()
    event = c.TextDelta(task_id=job.task_id, job_id=job.job_id, attempt=1, seq=0, sent_at=NOW, text='x')
    await broker.publish_event(event, c.job_event_key(job.task_id, job.job_id, 'text'))


async def test_get_job_takes_one_unacknowledged_message() -> None:
    broker = AmqpBroker(MagicMock(), 'default')
    message = MagicMock(body=b'{}')
    message.ack = AsyncMock()
    queue = MagicMock()
    queue.get = AsyncMock(return_value=message)
    broker._jobs = queue
    delivery = await broker.get_job()
    assert delivery is not None
    assert delivery.body == b'{}'
    assert queue.get.call_args.kwargs['no_ack'] is False
    await delivery.ack()
    message.ack.assert_awaited_once()
    queue.get = AsyncMock(return_value=None)
    assert await broker.get_job() is None


async def test_the_worker_declares_its_topology() -> None:
    """Contracts R2, R3: the jobs and results queues with the durable arguments, the events exchange, the DLX."""
    channel = MagicMock()
    channel.declare_queue = AsyncMock()
    channel.declare_exchange = AsyncMock()
    await declare_worker_topology(channel, 'default')
    queues = {call.args[0]: call.kwargs for call in channel.declare_queue.call_args_list}
    assert queues[c.jobs_queue()] == {'durable': True, 'arguments': c.DURABLE_QUEUE_ARGUMENTS}
    assert queues[c.RESULTS_QUEUE] == {'durable': True, 'arguments': c.DURABLE_QUEUE_ARGUMENTS}
    assert queues[c.DEAD_LETTER_QUEUE] == {'durable': True, 'arguments': {'x-queue-type': 'classic'}}
    exchanges = {call.args[0]: call.args[1] for call in channel.declare_exchange.call_args_list}
    assert exchanges == {
        c.DEAD_LETTER_EXCHANGE: aio_pika.ExchangeType.FANOUT,
        c.EVENTS_EXCHANGE: aio_pika.ExchangeType.TOPIC,
    }


def test_job_ids_are_new_each_time() -> None:
    job = make_job()
    assert job_ids(job)['message_id'] != job_ids(job)['message_id']
    assert job_ids(job)['job_id'] == job.job_id


async def test_a_slow_broker_does_not_hold_up_the_stream() -> None:
    """Events are queued and published in the background; close() flushes them in order."""

    class Slow(FakeBroker):
        async def publish_event(self, event: BaseModel, routing_key: str) -> None:
            await asyncio.sleep(0.05)
            await super().publish_event(event, routing_key)

    broker = Slow()
    sink = EventSink(broker, make_job())
    start = time.monotonic()
    for i in range(10):
        await sink.emit('text', {'text': str(i)})
    assert time.monotonic() - start < 0.05
    await sink.close()
    assert [e.seq for _, e in broker.events] == list(range(10))


async def test_a_full_queue_drops_events_and_leaves_a_gap(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(EventSink, 'QUEUE_SIZE', 2)
    broker = FakeBroker()
    sink = EventSink(broker, make_job())
    for i in range(4):
        await sink.emit('text', {'text': str(i)})
    await sink.close()
    assert sink.dropped == 2
    assert [e.seq for _, e in broker.events] == [0, 1]
