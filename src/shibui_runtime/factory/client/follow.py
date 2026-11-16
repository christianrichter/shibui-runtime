"""A task's stream (clients R2's `follow`, R6): one loop, `stream`, which both clients read and only render. It parses
the stream, names a gap in its `seq`, a `state` that is broken, an invalid event, `overflow` and a drop, and opens the
stream again after 2 seconds. `srt follow` prints its items (`Printer`: the `state` as a summary, then the deltas
inline and every other event on its own line, `event_line`) and ends when the task leaves `running`."""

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
from shibui_runtime.factory.client.show import clock
from shibui_runtime.factory.client.show import short

EVENTS: TypeAdapter[Any] = TypeAdapter(c.Event)
STATES: tuple[c.TaskState, ...] = get_args(c.TaskState)
EXIT_BY_STATE: dict[c.TaskState, int] = {'done': 0, 'failed': 5, 'cancelled': 6, 'waiting': 7}  # clients D7, R4
RECONNECT_S = 2.0

NoticeKind = Literal['gap', 'overflow', 'invalid', 'ended', 'disconnected', 'error']


@dataclass(frozen=True)
class Notice:
    """A line about the stream itself (clients R2, R6), with its kind, by which the TUI colours it."""

    kind: NoticeKind
    text: str


type Item = dict[str, Any] | Notice | c.Event  # a `state`, a line about the stream, or a new event


class Tracker:
    """The positions of a task's streams (contracts R16): names a gap, and passes over a status event that the last
    `state` holds already (api R15)."""

    def __init__(self) -> None:
        self.status_next: int | None = None
        self.jobs: dict[tuple[UUID, int], int] = {}

    def state(self, state: dict[str, Any]) -> None:
        self.status_next = int(state['status_seq'])
        self.jobs.clear()  # after a reconnect the job streams' positions are unknown: the next event sets them

    def check(self, event: Any) -> tuple[bool, str | None]:
        """(whether the event is new, the gap before it)."""
        if isinstance(event, c.JobStatus | c.TaskStatus):
            expected = self.status_next
            if expected is not None and event.seq < expected:
                return False, None
            self.status_next = event.seq + 1
            if expected is not None and event.seq > expected:
                return True, f'{event.seq - expected} status event(s) of task {short(event.task_id)} missed'
            return True, None
        key = (event.job_id, event.attempt)
        expected = self.jobs.get(key)
        self.jobs[key] = event.seq + 1
        if expected is not None and event.seq > expected:
            return True, f'{event.seq - expected} event(s) of job {short(event.job_id)} attempt {event.attempt} missed'
        return True, None


def tool_result_line(event: c.ToolResult) -> str:
    """D16: one line, the result's first 300 characters with their line breaks shown as `\\n`."""
    return f'[tool_result #{event.seq}] {event.name} ' + '\\n'.join(event.preview[:300].splitlines())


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
        if job['state'] == 'running':
            line += f', lease until {clock(job.get("lease_until"))}'
        if job.get('failure_reason'):
            line += f', {job["failure_reason"]}'
        lines.append(line)
    if state.get('question'):
        lines.append(f'  question: {state["question"]}')
    return lines


def event_line(event: Any) -> str:
    """The line of an event that isn't a delta, in both clients (R2, R6): a tool's use, a tool's result (D16's
    `tool_result_line`), a job's or the task's status, and any other event's kind and `seq`."""
    if isinstance(event, c.ToolUse):
        return f'[tool_use #{event.seq}] {event.name} {event.input_preview[:300]}'
    if isinstance(event, c.ToolResult):
        return tool_result_line(event)
    if isinstance(event, c.JobStatus):
        return f'[job_status #{event.seq}] job {short(event.job_id)} attempt {event.attempt}: {event.state}'
    if isinstance(event, c.TaskStatus):
        return f'[task_status #{event.seq}] {event.state}' + (f': {event.question}' if event.question else '')
    return f'[{event.kind} #{event.seq}]'


class Printer:
    def __init__(self, out: TextIO = sys.stdout) -> None:
        self.out = out
        self._inline: str | None = None  # the kind of delta being printed inline

    def line(self, text: str) -> None:
        if self._inline is not None:
            self.out.write('\n')
            self._inline = None
        self.out.write(text + '\n')
        self.out.flush()

    def _delta(self, kind: str, text: str) -> None:
        if self._inline != kind:
            if self._inline is not None:
                self.out.write('\n')
            self.out.write(f'[{kind}] ')
            self._inline = kind
        self.out.write(text)
        self.out.flush()

    def state(self, state: dict[str, Any]) -> None:
        for line in state_lines(state):
            self.line(line)

    def event(self, event: Any) -> None:
        if isinstance(event, c.ThinkingDelta | c.TextDelta):
            self._delta(event.kind, event.text)
        elif isinstance(event, c.ResultDelta):
            self._delta(event.kind, event.partial_json)
        else:
            self.line(event_line(event))


def checked_state(data: str) -> dict[str, Any]:
    """A `state` both clients can show (R2, R6), or the exception that says why not: its data is JSON, an object with
    the fields its summary shows (`state_lines`), `status_seq` among them, and a `state` that is a task state. Not
    checked against the API's TaskDetail, so that a client newer than the API it reads still shows its states."""
    state: dict[str, Any] = json.loads(data)
    state_lines(state)
    if state['state'] not in STATES:
        raise ValueError(f'{state["state"]!r} is not a task state')
    return state


async def stream(
    api: ApiClient,
    task_id: UUID,
    *,
    retry_unopened: bool,
    reconnect_s: float = RECONNECT_S,
    sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
) -> AsyncGenerator[Item]:
    """The task's stream, item by item, opened again after `reconnect_s` until it raises (clients R2, R6): each
    `state` that `checked_state` takes, each new event (a status event the last `state` holds is passed over, api
    R15), and a Notice for a gap, an invalid event, `overflow` (after which the API closes the stream, api R17), a
    stream that ended, a drop (D15: a silent stream too) and a broken `state`, which ends that read. A stream that never
    opened raises ApiUnavailableError unless `retry_unopened` (`srt follow` exits 3, R4; the TUI opens it again, R6);
    the API's refusals, 401 (ApiTokenError, R13) and 404 (ApiError), are raised, opened or not, and so is any other
    exception. A consumer that leaves early closes it (`contextlib.aclosing`). Each read's connection is closed as R2
    says."""
    tracker = Tracker()
    opened = False
    again = f'again in {reconnect_s:.0f} s'
    while True:
        end = Notice('ended', f'[the stream ended] {again}')
        try:
            # each connection closed when its read ends (a broken `state`, `overflow`) or the consumer leaves, not
            # when it is collected; ApiClient.events is an async generator, though annotated as an iterator
            events = cast(AsyncGenerator[tuple[str, str]], api.events(task_id))
            async with contextlib.aclosing(events):
                async for name, data in events:
                    opened = True
                    if name == 'state':
                        try:
                            state = checked_state(data)
                            tracker.state(state)
                        except Exception as e:  # R2, R6: the read ends, named, and the stream is opened again
                            end = Notice('error', f'[error] {e!r}; {again}')
                            break
                        yield state
                    elif name == 'overflow':
                        yield Notice('overflow', '[overflow] the stream fell too far behind and was closed')
                        break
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
            if not opened and not retry_unopened:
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
    items = stream(api, task_id, retry_unopened=False, reconnect_s=reconnect_s, sleep=sleep)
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
