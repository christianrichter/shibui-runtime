"""Worker A2 at the broker: the AMQP properties of the events (contracts R6, R7), and the event stream's seq (contracts
R16); A18's sink (D34); the status queue after a reconnect (R30, D23); A23: the broker check, which looks up the events
exchange and no queue (R2, D42)."""

from __future__ import annotations

import asyncio
import gc
import logging
import re
import time
from typing import Any
from unittest.mock import AsyncMock
from unittest.mock import MagicMock
from uuid import uuid4

import aio_pika
import aiormq
import pytest
from aio_pika.robust_channel import RobustChannel
from pydantic import BaseModel

from shibui_runtime.factory import contracts as c
from shibui_runtime.factory.contracts import amqp_message
from shibui_runtime.factory.redact import Redactor
from shibui_runtime.factory.topology import declare_orchestrator_topology
from shibui_runtime.factory.worker.broker import AmqpBroker
from shibui_runtime.factory.worker.broker import EventSink
from shibui_runtime.factory.worker.config import Config
from shibui_runtime.factory.worker.main import default_broker
from tests.factory_fakes import ENV
from tests.factory_fakes import LONG_TOKEN
from tests.factory_fakes import NO_SECRETS
from tests.factory_fakes import NOW
from tests.factory_fakes import FakeBroker
from tests.factory_fakes import make_job


async def test_events_count_seq_from_zero_and_carry_the_attempt() -> None:
    job = make_job(attempt=2)
    broker = FakeBroker()
    sink = EventSink(broker, job, NO_SECRETS)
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


def test_commands_are_persistent_and_events_transient() -> None:
    """Contracts R6, R7."""
    job = make_job()
    cancel = c.Cancel(command_id=uuid4(), task_id=job.task_id, sent_at=NOW, source='api')
    message = amqp_message(cancel, persistent=True)
    assert message.delivery_mode == aio_pika.DeliveryMode.PERSISTENT
    assert (message.content_type, message.type, message.message_id) == (
        'application/json',
        'cancel',
        str(cancel.command_id),
    )
    assert c.Cancel.model_validate_json(message.body) == cancel
    event = c.TextDelta(task_id=job.task_id, job_id=job.job_id, attempt=1, seq=0, sent_at=NOW, text='x')
    message = amqp_message(event, persistent=False)
    assert message.delivery_mode == aio_pika.DeliveryMode.NOT_PERSISTENT
    assert (message.type, message.message_id) == ('text', None)
    spec = amqp_message(job, persistent=True)
    assert spec.message_id == f'{job.job_id}:{job.attempt}'


async def test_setup_looks_the_events_exchange_up_and_declares_nothing() -> None:
    """Worker R2, contracts R3, R5a: `factory.events` looked up, or a job would run on without its cancel; nothing
    declared, which would take `configure`."""
    channel = MagicMock()
    channel.declare_queue = AsyncMock()
    channel.declare_exchange = AsyncMock()
    channel.get_queue = AsyncMock()
    channel.get_exchange = AsyncMock(return_value='the events exchange')
    connection = MagicMock()
    connection.channel = AsyncMock(return_value=channel)
    broker = AmqpBroker(connection)
    await broker._setup()
    assert broker._events == 'the events exchange'
    assert [call.args[0] for call in channel.get_exchange.await_args_list] == [c.EVENTS_EXCHANGE]
    assert all(call.kwargs == {'ensure': True} for call in channel.get_exchange.await_args_list)
    channel.get_queue.assert_not_awaited()
    channel.declare_queue.assert_not_awaited()
    channel.declare_exchange.assert_not_awaited()


async def test_a_failed_setup_closes_the_connection(monkeypatch: pytest.MonkeyPatch) -> None:
    """Worker R2: a missing exchange is a failed start, and the robust connection must not live on."""
    channel = MagicMock()
    channel.get_exchange = AsyncMock(side_effect=aiormq.exceptions.ChannelNotFoundEntity())
    connection = MagicMock()
    connection.channel = AsyncMock(return_value=channel)
    connection.close = AsyncMock()
    monkeypatch.setattr(aio_pika, 'connect_robust', AsyncMock(return_value=connection))
    with pytest.raises(aiormq.exceptions.ChannelNotFoundEntity):
        await AmqpBroker.connect('amqp://broker/')
    connection.close.assert_awaited_once()


async def test_the_broker_check_looks_up_no_queue(monkeypatch: pytest.MonkeyPatch) -> None:
    """Worker A23: R2, D42: the events exchange looked up, and no queue."""
    channel = MagicMock()
    channel.get_queue = AsyncMock(side_effect=aiormq.exceptions.ChannelNotFoundEntity())
    channel.get_exchange = AsyncMock(return_value='an exchange')
    connection = MagicMock()
    connection.channel = AsyncMock(return_value=channel)
    connection.close = AsyncMock()
    monkeypatch.setattr(aio_pika, 'connect_robust', AsyncMock(return_value=connection))
    broker = await default_broker(Config.from_env(ENV))
    assert isinstance(broker, AmqpBroker)
    channel.get_queue.assert_not_awaited()
    assert [call.args[0] for call in channel.get_exchange.await_args_list] == [c.EVENTS_EXCHANGE]
    connection.close.assert_not_awaited()


async def test_the_status_queue_takes_only_the_orchestrators_events(caplog: pytest.LogCaptureFixture) -> None:
    """Contracts R4a: a job can route a forged status here through an exchange of its own, but not forge `user_id`;
    each one dropped is logged with its sender (contracts A1)."""
    caplog.set_level(logging.WARNING, logger='shibui_runtime.factory.worker.broker')
    queue = MagicMock(bind=AsyncMock(), consume=AsyncMock())
    channel = MagicMock(declare_queue=AsyncMock(return_value=queue))
    broker = AmqpBroker(MagicMock())
    broker._event_channel = channel
    bodies: list[bytes] = []
    job = make_job()
    await broker.watch_task(job.task_id, job.job_id, bodies.append)
    on_message = queue.consume.call_args.args[0]
    for sender in (None, 'factory-worker', 'admin2'):
        await on_message(MagicMock(body=b'forged', user_id=sender))
    assert bodies == []
    await on_message(MagicMock(body=b'real', user_id=c.ORCHESTRATOR_USER))
    assert bodies == [b'real']
    warned = [r.getMessage() for r in caplog.records if r.name == 'shibui_runtime.factory.worker.broker']
    assert warned == [
        'a status event from None, not the orchestrator, is dropped',
        "a status event from 'factory-worker', not the orchestrator, is dropped",
        "a status event from 'admin2', not the orchestrator, is dropped",
    ]


def test_the_orchestrators_stamp_is_a_message_property() -> None:
    event = c.TaskStatus(task_id=make_job().task_id, seq=0, sent_at=NOW, state='running')
    assert amqp_message(event, persistent=False, user_id=c.ORCHESTRATOR_USER).user_id == 'admin'
    assert amqp_message(event, persistent=False).user_id is None


async def test_a_lost_event_does_not_raise() -> None:
    broker = AmqpBroker(MagicMock())
    broker._events = MagicMock()
    broker._events.publish = AsyncMock(side_effect=ConnectionError('down'))
    job = make_job()
    event = c.TextDelta(task_id=job.task_id, job_id=job.job_id, attempt=1, seq=0, sent_at=NOW, text='x')
    await broker.publish_event(event, c.job_event_key(job.task_id, job.job_id, 'text'))


async def test_the_orchestrator_declares_what_the_workers_look_up() -> None:
    """Contracts R2, R3, orchestrator R1: the queues with the durable arguments, the exchanges, and the binding that
    takes results from the exchange to `factory.results`, and to no other queue."""
    channel = MagicMock()
    declared: dict[str, MagicMock] = {}

    async def declare_queue(name: str, **kwargs: Any) -> MagicMock:
        declared[name] = MagicMock(bind=AsyncMock(), kwargs=kwargs)
        return declared[name]

    channel.declare_queue = declare_queue
    channel.declare_exchange = AsyncMock(side_effect=lambda name, kind, **kwargs: (name, kind))
    await declare_orchestrator_topology(channel)
    durable = {'durable': True, 'arguments': c.DURABLE_QUEUE_ARGUMENTS}
    assert set(declared) == {c.RESULTS_QUEUE, c.COMMANDS_QUEUE, c.DEAD_LETTER_QUEUE}  # no jobs queue (contracts D16)
    for name in (c.RESULTS_QUEUE, c.COMMANDS_QUEUE):
        assert declared[name].kwargs == durable
    assert declared[c.DEAD_LETTER_QUEUE].kwargs == {'durable': True, 'arguments': {'x-queue-type': 'classic'}}
    assert {call.args[0]: call.args[1] for call in channel.declare_exchange.call_args_list} == {
        c.DEAD_LETTER_EXCHANGE: aio_pika.ExchangeType.FANOUT,
        c.RESULTS_EXCHANGE: aio_pika.ExchangeType.FANOUT,
        c.EVENTS_EXCHANGE: aio_pika.ExchangeType.TOPIC,
    }
    results = (c.RESULTS_EXCHANGE, aio_pika.ExchangeType.FANOUT)
    declared[c.RESULTS_QUEUE].bind.assert_awaited_once_with(results)
    declared[c.COMMANDS_QUEUE].bind.assert_not_awaited()


async def test_a_slow_broker_does_not_hold_up_the_stream() -> None:
    """Events are queued and published in the background; close() flushes them in order."""

    class Slow(FakeBroker):
        async def publish_event(self, event: BaseModel, routing_key: str) -> None:
            await asyncio.sleep(0.05)
            await super().publish_event(event, routing_key)

    broker = Slow()
    sink = EventSink(broker, make_job(), NO_SECRETS)
    start = time.monotonic()
    for i in range(10):
        await sink.emit('text', {'text': str(i)})
    assert time.monotonic() - start < 0.05
    await sink.close()
    assert [e.seq for _, e in broker.events] == list(range(10))


async def test_a_full_queue_drops_events_and_leaves_a_gap(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(EventSink, 'QUEUE_SIZE', 2)
    broker = FakeBroker()
    sink = EventSink(broker, make_job(), NO_SECRETS)
    for i in range(4):
        await sink.emit('text', {'text': str(i)})
    await sink.close()
    assert sink.dropped == 2
    assert [e.seq for _, e in broker.events] == [0, 1]


# --- every event redacted, then the tool previews cut (worker D34, contracts R18) ---

SECRETS = ('gh-secret', LONG_TOKEN)


async def emitted(*events: tuple[str, dict[str, Any]]) -> list[BaseModel]:
    broker = FakeBroker()
    sink = EventSink(broker, make_job(), Redactor(SECRETS))
    for kind, fields in events:
        await sink.emit(kind, fields)
    await sink.close()
    return [event for _, event in broker.events]


async def test_every_kind_is_redacted() -> None:
    """Worker D34, R19."""
    events = await emitted(
        ('text', {'text': 'a gh-secret b'}),
        ('thinking', {'text': f'{LONG_TOKEN}!'}),
        ('tool_use', {'name': 'mcp__gh-secret', 'input_preview': f'{{"command": "echo {LONG_TOKEN}"}}'}),
        ('result_delta', {'partial_json': '{"token": "gh-secret'}),
        ('tool_result', {'name': 'Bash', 'is_error': False, 'preview': f'GITHUB_TOKEN=gh-secret\nX={LONG_TOKEN}'}),
    )
    assert [
        event.model_dump(include={'text', 'name', 'input_preview', 'partial_json', 'preview'}) for event in events
    ] == [
        {'text': 'a *** b'},
        {'text': '***!'},
        {'name': 'mcp__***', 'input_preview': '{"command": "echo ***"}'},
        {'partial_json': '{"token": "***'},
        {'name': 'Bash', 'preview': 'GITHUB_TOKEN=***\nX=***'},
    ]
    assert not any(secret in event.model_dump_json() for event in events for secret in SECRETS)


async def test_a_secret_across_the_cut_is_redacted_whole() -> None:
    """Worker D34, contracts R18: the token starts at character 1,990, within its length of the cut, so a cut before
    the redaction would keep its first 10 characters."""
    text = 'x' * 1990 + LONG_TOKEN + 'y' * 100
    use, result = await emitted(
        ('tool_use', {'name': 'Write', 'input_preview': text}),
        ('tool_result', {'name': 'Read', 'is_error': False, 'preview': text}),
    )
    for preview in (use.input_preview, result.preview):  # type: ignore[attr-defined]
        assert preview == 'x' * 1990 + '***' + 'y' * 7
        assert LONG_TOKEN[:5] not in preview


async def test_tool_previews_are_cut_at_2000_characters() -> None:
    """Contracts R18."""
    text = '{"content": "' + 'ü' * 5000 + '"}'
    use, result = await emitted(
        ('tool_use', {'name': 'Write', 'input_preview': text}),
        ('tool_result', {'name': 'Read', 'is_error': True, 'preview': text}),
    )
    assert use.input_preview == result.preview == text[:2000]  # type: ignore[attr-defined]
    assert use.input_preview.startswith('{"content": "üü')  # type: ignore[attr-defined]
    assert result.is_error is True  # type: ignore[attr-defined]


async def test_a_secret_split_across_two_deltas_is_not_redacted() -> None:
    """Worker D34, its accepted case."""
    first, second = await emitted(('text', {'text': f'x {LONG_TOKEN[:8]}'}), ('text', {'text': f'{LONG_TOKEN[8:]} y'}))
    assert first.text + second.text == f'x {LONG_TOKEN} y'  # type: ignore[attr-defined]


async def test_the_status_queue_is_declared_bound_and_consumed_again_after_a_reconnect() -> None:
    """R30, D23: an exclusive, auto-delete queue of the worker's own name, bound to the task's status key; aio-pika's
    robust channel declares, binds and consumes it again once the connection is back (after a garbage collection, as
    a long outage would)."""
    underlay = MagicMock()
    underlay.basic_qos = AsyncMock()
    underlay.queue_declare = AsyncMock(side_effect=lambda queue, **_: aiormq.spec.Queue.DeclareOk(queue=queue))
    underlay.queue_bind = AsyncMock(return_value=aiormq.spec.Queue.BindOk())
    underlay.basic_consume = AsyncMock(return_value=aiormq.spec.Basic.ConsumeOk(consumer_tag='ctag'))
    channel = RobustChannel(MagicMock(spec=[]))
    channel.ready = AsyncMock()  # type: ignore[method-assign]
    channel.get_underlay_channel = AsyncMock(return_value=underlay)  # type: ignore[method-assign]
    broker = AmqpBroker(MagicMock())
    broker._event_channel = channel
    task_id, job_id = uuid4(), uuid4()
    bodies: list[bytes] = []
    await broker.watch_task(task_id, job_id, bodies.append)
    gc.collect()
    await channel._on_open()  # what aio-pika runs on the channel once the connection is back
    declared = [call.kwargs for call in underlay.queue_declare.await_args_list]
    assert len(declared) == 2
    assert declared[0] == declared[1]
    assert re.fullmatch(rf'factory\.worker\.{str(job_id)[:8]}\.[0-9a-f]{{8}}', declared[0]['queue'])
    assert (declared[0]['exclusive'], declared[0]['auto_delete'], declared[0]['durable']) == (True, True, False)
    bound = [call.kwargs for call in underlay.queue_bind.await_args_list]
    assert [(b['exchange'], b['routing_key']) for b in bound] == [(c.EVENTS_EXCHANGE, c.task_status_key(task_id))] * 2
    assert [call.kwargs['queue'] for call in underlay.basic_consume.await_args_list] == [declared[0]['queue']] * 2
