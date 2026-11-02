"""Following a task's stream (clients R2's `follow`): the `state` as a summary, then the deltas inline and every other
event on its own line (the dev tool's printer, ported); a gap in a stream's `seq` is named; a dropped connection is
opened again after 2 seconds."""

from __future__ import annotations

import asyncio
import json
import sys
from collections.abc import Awaitable
from collections.abc import Callable
from datetime import datetime
from typing import Any
from typing import TextIO
from uuid import UUID

from pydantic import TypeAdapter
from pydantic import ValidationError

from shibui_runtime.factory import contracts as c
from shibui_runtime.factory.client.api import ApiClient
from shibui_runtime.factory.client.api import ApiUnavailableError

EVENTS: TypeAdapter[Any] = TypeAdapter(c.Event)
EXIT_BY_STATE = {'done': 0, 'failed': 5, 'cancelled': 6, 'waiting': 7}  # clients D7, R4
RECONNECT_S = 2.0


def short(value: Any) -> str:
    """store D2: 8 hex digits."""
    return str(value)[:8] if value else '-'


def clock(value: str | None) -> str:
    return datetime.fromisoformat(value).astimezone().strftime('%H:%M:%S') if value else '-'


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
        elif isinstance(event, c.ToolUse):
            self.line(f'[tool_use #{event.seq}] {event.name} {event.input_preview[:300]}')
        elif isinstance(event, c.JobStatus):
            self.line(f'[job_status #{event.seq}] job {short(event.job_id)} attempt {event.attempt}: {event.state}')
        elif isinstance(event, c.TaskStatus):
            text = f'[task_status #{event.seq}] {event.state}'
            if event.question:
                text += f': {event.question}'
            self.line(text)
        else:
            self.line(f'[{event.kind} #{event.seq}]')


async def follow(
    api: ApiClient,
    task_id: UUID,
    printer: Printer,
    *,
    forever: bool = False,
    reconnect_s: float = RECONNECT_S,
    sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
) -> int:
    """Until the task leaves `running` (a `TaskStatus`, or a `state` that shows it ended), with the exit code of its
    state; never with `forever`. A dropped stream is opened again after `reconnect_s` (R2); a stream that never opened
    raises ApiUnavailableError (the API doesn't answer, or answers 500 or above: exit 3, R4), and an ApiError (the
    task doesn't exist) is raised."""
    tracker = Tracker()
    opened = False
    while True:
        try:
            async for name, data in api.events(task_id):
                opened = True
                if name == 'state':
                    state = json.loads(data)
                    tracker.state(state)
                    printer.state(state)
                    if not forever and state['state'] != 'running':
                        return EXIT_BY_STATE[state['state']]
                    continue
                if name == 'overflow':
                    printer.line('[overflow] the stream fell too far behind and was closed')
                    break
                try:
                    event = EVENTS.validate_json(data)
                except ValidationError:
                    printer.line(f'[invalid event] {name}: {data[:200]}')
                    continue
                new, gap = tracker.check(event)
                if gap:
                    printer.line(f'[gap] {gap}')
                if not new:
                    continue
                printer.event(event)
                if isinstance(event, c.TaskStatus) and event.state != 'running' and not forever:
                    return EXIT_BY_STATE[event.state]
            printer.line(f'[the stream ended] again in {reconnect_s:.0f} s')
        except ApiUnavailableError as e:
            if not opened:
                raise
            printer.line(f'[disconnected] {e}; again in {reconnect_s:.0f} s')
        await sleep(reconnect_s)


def show_lines(task: dict[str, Any]) -> list[str]:
    """`srt show` (clients R2): the timeline, each job with its two sessions labelled."""
    lines = [
        f'task {task["id"]}',
        f'  {task["state"]}, {task["repo"]}@{task["ref"]}, ${task["cost_usd"]:.4f}, from {task["source"]}, '
        f'created {task["created_at"]}',
    ]
    if task.get('question'):
        lines.append(f'  question: {task["question"]}')
    for job in task.get('jobs', []):
        lines.append(f'job {job["id"]} attempt {job["attempt"]}: {job["state"]}')
        lines.append(f'  writes session {job.get("session_id") or "-"}')
        lines.append(f'  reported session {job.get("reported_session_id") or "- (none)"}')
        if job.get('resumes_job_id'):
            lines.append(f'  resumes job {job["resumes_job_id"]}')
        if job.get('worker'):
            lines.append(f'  worker {job["worker"]}, Claude Code {job.get("claude_version") or "-"}')
        if job.get('second_worker'):
            ended = 'ended' if job.get('second_run_ended') else 'still going'
            lines.append(f'  started twice: second worker {job["second_worker"]}, {ended}')
        times = ', '.join(
            f'{name} {clock(job.get(key))}'
            for name, key in (('started', 'started_at'), ('ended', 'ended_at'), ('lease', 'lease_until'))
            if job.get(key)
        )
        if times:
            lines.append(f'  {times}')
        if job.get('cost_usd') is not None:
            # a `failed` carries a cost but no turns and no duration (contracts' JobFailed): none are shown, not 0
            parts = [f'${job["cost_usd"]:.4f}']
            if job.get('num_turns') is not None:
                parts.append(f'{job["num_turns"]} turns')
            if job.get('duration_s') is not None:
                parts.append(f'{job["duration_s"]:.0f} s')
            lines.append('  ' + ', '.join(parts))
        if job.get('result') is not None:
            lines.append('  result:')
            lines += ['    ' + line for line in json.dumps(job['result'], indent=2).splitlines()]
        if job.get('failure_reason'):
            lines.append(f'  failure: {job["failure_reason"]}')
            lines += ['    ' + line for line in (job.get('failure_detail') or '').splitlines()]
        for warning in job.get('warnings') or []:
            lines.append(f'  warning: {warning}')
    for message in task.get('messages', []):
        flags = ' (refused)' if message.get('refused') else ''
        if message.get('job_id'):
            flags += f' -> job {short(message["job_id"])}'
        lines.append(f'{message["kind"]} from {message["source"]} at {clock(message["created_at"])}{flags}:')
        lines += ['  ' + line for line in (message.get('text') or '').splitlines()]
    return lines
