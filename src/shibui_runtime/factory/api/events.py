"""The API's event fan-out (api D6, R15 to R20): one queue per API instance, bound to `task.<id>.job.#`, the task's
job events (R30), while the task has at least one open stream; each stream has its own buffer, so a slow client never
holds up another. M9 (R30, D27): a status event from the broker is dropped; each stream reads its task's status events
from Postgres itself (`app.py`), at most `STATUS_POLL_S` apart, and `status_item` makes one row an item."""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
from collections.abc import Awaitable
from collections.abc import Callable
from dataclasses import dataclass
from dataclasses import field
from typing import Any
from uuid import UUID

from pydantic import TypeAdapter
from pydantic import ValidationError

from shibui_runtime.factory import contracts as c
from shibui_runtime.factory.store import StatusEventRow

log = logging.getLogger(__name__)

STREAM_BUFFER = 10_000  # R17
STATUS_POLL_S = 1.0  # R30: a followed task's rows, and the run of a task not yet recorded, read at least this often
EVENTS: TypeAdapter[Any] = TypeAdapter(c.Event)


@dataclass(frozen=True)
class Item:
    """What a stream sends next: an event (its kind and its JSON, unchanged), a new `state`, or `overflow`."""

    kind: str
    data: str = ''


STATE = Item('state')
OVERFLOW = Item('overflow')


@dataclass(eq=False)
class Stream:
    task_id: UUID
    queue: asyncio.Queue[Item] = field(default_factory=lambda: asyncio.Queue(STREAM_BUFFER))
    closed: bool = False

    def put(self, item: Item) -> None:
        """R17: a stream that falls 10,000 behind gets `overflow` next and nothing after it."""
        if self.closed:
            return
        try:
            self.queue.put_nowait(item)
        except asyncio.QueueFull:
            while not self.queue.empty():
                self.queue.get_nowait()
            self.queue.put_nowait(OVERFLOW)
            self.closed = True
            log.warning('a stream of task %s fell %d events behind: cut off', self.task_id, STREAM_BUFFER)

    async def next(self, timeout_s: float) -> Item | None:
        """The stream's next item, or None when none came within `timeout_s`: the status events' turn (R30)."""
        if timeout_s <= 0:
            return None if self.queue.empty() else self.queue.get_nowait()
        try:
            return await asyncio.wait_for(self.queue.get(), timeout_s)
        except TimeoutError:
            return None


def status_item(row: StatusEventRow) -> Item | None:
    """R30, R20: a row of `status_events` as R15 sends an event, its kind and its event as JSON, once validated against
    the contracts' `Event`; None, logged, for one that isn't valid."""
    try:
        event = EVENTS.validate_python(row.event)
    except ValidationError as e:
        log.warning('status event %d of task %s is invalid and dropped: %s', row.seq, row.task_id, e.errors()[0]['msg'])
        return None
    return Item(event.kind, json.dumps(row.event, separators=(',', ':'), ensure_ascii=False))


Binder = Callable[[UUID], Awaitable[None]]


class EventHub:
    def __init__(self, bind: Binder, unbind: Binder) -> None:
        self._bind = bind
        self._unbind = unbind
        self.streams: dict[UUID, set[Stream]] = {}
        self.bound: set[UUID] = set()
        self._lock = asyncio.Lock()
        self._unbinding: set[asyncio.Task[None]] = set()

    async def open(self, task_id: UUID) -> Stream:
        """R15: the stream exists and the queue is bound to the task's events before this returns."""
        stream = Stream(task_id)
        async with self._lock:
            self.streams.setdefault(task_id, set()).add(stream)
            if task_id not in self.bound:
                try:
                    await self._bind(task_id)
                except BaseException:
                    self._drop(stream)
                    raise
                self.bound.add(task_id)
        return stream

    def _drop(self, stream: Stream) -> bool:
        """Removes the stream; True when it was its task's last."""
        streams = self.streams.get(stream.task_id)
        if streams is None:
            return False
        streams.discard(stream)
        if streams:
            return False
        del self.streams[stream.task_id]
        return True

    def close(self, stream: Stream) -> None:
        """R18: a stream that ended; after a task's last one, the binding goes. Synchronous, so that it works in a
        cancelled request's cleanup; the unbinding runs as its own task."""
        stream.closed = True
        if self._drop(stream):
            self._start_unbind(stream.task_id)

    def _start_unbind(self, task_id: UUID) -> None:
        task = asyncio.get_running_loop().create_task(self._unbind_if_unused(task_id))
        self._unbinding.add(task)
        task.add_done_callback(self._unbinding.discard)

    async def _unbind_if_unused(self, task_id: UUID) -> None:
        async with self._lock:
            if task_id in self.streams or task_id not in self.bound:
                return  # a new stream opened meanwhile
            try:
                await self._unbind(task_id)
            except Exception as e:  # R19: still bound, as aio-pika keeps it to restore; `restored` tries again
                log.warning('unbinding task %s failed: %r', task_id, e)
                return
            self.bound.discard(task_id)

    def dispatch(self, body: bytes) -> None:
        """R20: validated against the contracts' `Event`, then to each of its task's streams, unchanged. R30 (M9): a
        status event from the broker is dropped and logged, whoever sent it, since the streams read them from
        Postgres."""
        try:
            event = EVENTS.validate_json(body)
        except ValidationError as e:
            log.warning('an invalid event is dropped: %s: %r', e.errors()[0]['msg'], body[:200])
            return
        if isinstance(event, c.TaskStatus | c.JobStatus):
            log.warning('a %s from the broker is dropped: the status events come from Postgres', event.kind)
            return
        item = Item(event.kind, body.decode())
        for stream in tuple(self.streams.get(event.task_id, ())):
            stream.put(item)

    def restored(self) -> None:
        """R19: the broker connection is back; events were missed meanwhile, so every stream gets a new `state`; and a
        task still bound without a stream, whose unbind failed, is unbound now. Synchronous: the broker's reconnect
        callback calls it."""
        log.info('the broker connection is back: a new state for %d task(s)', len(self.streams))
        for streams in self.streams.values():
            for stream in streams:
                stream.put(STATE)
        for task_id in [t for t in self.bound if t not in self.streams]:
            self._start_unbind(task_id)

    async def wait_unbound(self) -> None:
        """For the tests: the unbinding tasks have finished."""
        while self._unbinding:
            with contextlib.suppress(Exception):
                await asyncio.gather(*self._unbinding)
