"""A task's stream (clients R2's `follow`): one loop, `stream`, which `srt follow` reads and only renders. It parses the
stream, names a gap in its `seq`, a `state` that is broken, an invalid event and a drop, and opens the stream again
after 2 seconds. From M11 the stream holds the `state` and the task's status events alone (api D33): `srt follow`
prints its items (`Printer`: the `state` as a summary, then each status event on its own line, `event_line`, clients
D22) and ends when the task leaves `running`. An event that doesn't validate, a job event from an API before M11 among
them, is an `[invalid event]` line, and the stream goes on (contracts D33, R8)."""

from __future__ import annotations

import asyncio
import contextlib
import json
import sys
from collections.abc import AsyncGenerator
from collections.abc import Awaitable
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any
from typing import Literal
from typing import TextIO
from typing import cast
from typing import get_args
from uuid import UUID

from pydantic import TypeAdapter
from pydantic import ValidationError

from shibui_runtime.factory import contracts as c
from shibui_runtime.factory.api_client import ApiClient
from shibui_runtime.factory.api_client import ApiTokenError
from shibui_runtime.factory.api_client import ApiUnavailableError
from shibui_runtime.factory.client.show import short

EVENTS: TypeAdapter[Any] = TypeAdapter(c.Event)
STATES: tuple[c.TaskState, ...] = get_args(c.TaskState)
EXIT_BY_STATE: dict[c.TaskState, int] = {'done': 0, 'failed': 5, 'cancelled': 6, 'waiting': 7}  # clients D7, R4
RECONNECT_S = 2.0

NoticeKind = Literal['gap', 'invalid', 'ended', 'disconnected', 'error']


@dataclass(frozen=True)
class Notice:
    """A line about the stream itself (clients R2), with its kind."""

    kind: NoticeKind
    text: str


type Item = dict[str, Any] | Notice | c.Event  # a `state`, a line about the stream, or a new event


class Tracker:
    """The position of a task's status events (contracts R16): names a gap, and passes over a status event that the
    last `state` holds already (api R15)."""

    def __init__(self) -> None:
        self.status_next: int | None = None

    def state(self, state: dict[str, Any]) -> None:
        self.status_next = int(state['status_seq'])

    def check(self, event: c.JobStatus | c.TaskStatus) -> tuple[bool, str | None]:
        """(whether the event is new, the gap before it)."""
        expected = self.status_next
        if expected is not None and event.seq < expected:
            return False, None
        self.status_next = event.seq + 1
        if expected is not None and event.seq > expected:
            return True, f'{event.seq - expected} status event(s) of task {short(event.task_id)} missed'
        return True, None


def state_lines(state: dict[str, Any]) -> list[str]:
    """A `state` (the timeline, api R8) as a short summary."""
    lines = [
        f'[state] task {short(state["id"])} {state["state"]} ({state["repo"]}@{state["ref"]}), '
        f'${state["cost_usd"]:.4f}, next status #{state["status_seq"]}'
    ]
    for job in state.get('jobs', []):
        line = f'  job {short(job["id"])} attempt {job["attempt"]} {job["state"]}'
        if job.get('worker'):
            line += f', worker {job["worker"]}'
        if job.get('failure_reason'):
            line += f', {job["failure_reason"]}'
        lines.append(line)
    if state.get('question'):
        lines.append(f'  question: {state["question"]}')
    return lines


def event_line(event: c.JobStatus | c.TaskStatus) -> str:
    """A status event's line in `srt` (R2, D22): a job's with its template when set, the task's with its phase and its
    question when it has them."""
    if isinstance(event, c.JobStatus):
        template = f' {event.template}' if event.template else ''
        return f'[job_status #{event.seq}] job {short(event.job_id)}{template} attempt {event.attempt}: {event.state}'
    phase = f' ({event.phase})' if event.phase else ''
    question = f': {event.question}' if event.question else ''
    return f'[task_status #{event.seq}] {event.state}{phase}{question}'


class Printer:
    def __init__(self, out: TextIO = sys.stdout) -> None:
        self.out = out

    def line(self, text: str) -> None:
        self.out.write(text + '\n')
        self.out.flush()

    def state(self, state: dict[str, Any]) -> None:
        for line in state_lines(state):
            self.line(line)

    def event(self, event: c.JobStatus | c.TaskStatus) -> None:
        self.line(event_line(event))


def checked_state(data: str) -> dict[str, Any]:
    """A `state` `srt` can show (R2), or the exception that says why not: its data is JSON, an object with the fields
    its summary shows (`state_lines`), `status_seq` among them, and a `state` that is a task state. Not checked against
    the API's TaskDetail, so that a client newer than the API it reads still shows its states."""
    state: dict[str, Any] = json.loads(data)
    state_lines(state)
    if state['state'] not in STATES:
        raise ValueError(f'{state["state"]!r} is not a task state')
    return state


async def stream(
    api: ApiClient,
    task_id: UUID,
    *,
    reconnect_s: float = RECONNECT_S,
    sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
) -> AsyncGenerator[Item]:
    """The task's stream, item by item, opened again after `reconnect_s` until it raises (clients R2): each `state`
    that `checked_state` takes, each new status event (one the last `state` holds is passed over, api R15), and a
    Notice for a gap, an invalid event (contracts D33, R8: a job event from an API before M11 too), a stream that ended,
    a drop (D15: a silent stream too) and a broken `state`, which ends that read. A stream that never opened
    raises ApiUnavailableError (`srt follow` exits 3, R4); the API's refusals, 401 (ApiTokenError, R13) and 404
    (ApiError), are raised, opened or not, and so is any other exception. A consumer that leaves early closes it
    (`contextlib.aclosing`). Each read's connection is closed as R2 says."""
    tracker = Tracker()
    opened = False
    again = f'again in {reconnect_s:.0f} s'
    while True:
        end = Notice('ended', f'[the stream ended] {again}')
        try:
            # each connection closed when its read ends (a broken `state`) or the consumer leaves, not when it is
            # collected; ApiClient.events is an async generator, though annotated as an iterator
            events = cast(AsyncGenerator[tuple[str, str]], api.events(task_id))
            async with contextlib.aclosing(events):
                async for name, data in events:
                    opened = True
                    if name == 'state':
                        try:
                            state = checked_state(data)
                            tracker.state(state)
                        except Exception as e:  # R2: the read ends, named, and the stream is opened again
                            end = Notice('error', f'[error] {e!r}; {again}')
                            break
                        yield state
                    else:
                        try:
                            event = EVENTS.validate_json(data)
                        except ValidationError:
                            yield Notice('invalid', f'[invalid event] {name}: {data[:200]}')
                            continue
                        new, gap = tracker.check(event)
                        if gap:
                            yield Notice('gap', f'[gap] {gap}')
                        if new:
                            yield event
            yield end
        except ApiTokenError:  # R13: a 401 is never retried, opened or not
            raise
        except ApiUnavailableError as e:
            if not opened:
                raise
            yield Notice('disconnected', f'[disconnected] {e}; {again}')
        await sleep(reconnect_s)


async def follow(
    api: ApiClient,
    task_id: UUID,
    printer: Printer,
    *,
    forever: bool = False,
    reconnect_s: float = RECONNECT_S,
    sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
) -> int:
    """`srt follow` (R2): the stream's items printed until the task leaves `running` (a `TaskStatus`, or a `state`
    that shows it ended), with the exit code of its state (D7); never with `forever`. A stream that never opened, the
    API's 401 and its 404 are raised (`stream`)."""
    items = stream(api, task_id, reconnect_s=reconnect_s, sleep=sleep)
    async with contextlib.aclosing(items):
        while True:
            item = await anext(items)
            if isinstance(item, Notice):
                printer.line(item.text)
                continue
            if isinstance(item, dict):
                printer.state(item)
                state = item['state']
            else:
                printer.event(item)
                state = item.state if isinstance(item, c.TaskStatus) else 'running'
            if state != 'running' and not forever:
                return EXIT_BY_STATE[state]
