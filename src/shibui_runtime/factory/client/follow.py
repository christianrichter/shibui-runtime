"""Following a task's stream (clients R2's `follow`): the `state` as a summary, then the deltas inline and every other
event on its own line (the dev tool's printer, ported); a gap in a stream's `seq` is named; a dropped connection is
opened again after 2 seconds."""

from __future__ import annotations

import asyncio
import json
import sys
from collections.abc import Awaitable
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC
from datetime import datetime
from typing import Any
from typing import Literal
from typing import TextIO
from uuid import UUID

from pydantic import TypeAdapter
from pydantic import ValidationError

from shibui_runtime.factory import contracts as c
from shibui_runtime.factory.api_client import ApiClient
from shibui_runtime.factory.api_client import ApiTokenError
from shibui_runtime.factory.api_client import ApiUnavailableError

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
        elif isinstance(event, c.ToolResult):
            self.line(tool_result_line(event))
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
    state; never with `forever`. A dropped stream (D15: a silent one too), or one whose `state` fails to parse or to
    show, is opened again after `reconnect_s` (R2); a stream that never opened raises ApiUnavailableError (the API
    doesn't answer, or answers 500 or above: exit 3, R4), and an ApiError (the task doesn't exist) is raised. The API's
    401 (ApiTokenError, R13) is raised whether or not the stream had opened: it ends the command, and nothing opens the
    stream again."""
    tracker = Tracker()
    opened = False
    while True:
        ended = f'[the stream ended] again in {reconnect_s:.0f} s'
        try:
            async for name, data in api.events(task_id):
                opened = True
                if name == 'state':
                    try:  # R2: a malformed `state` ends the read, named, and the stream is opened again
                        state = json.loads(data)
                        tracker.state(state)
                        printer.state(state)
                        code = None if forever or state['state'] == 'running' else EXIT_BY_STATE[state['state']]
                    except Exception as e:
                        ended = f'[error] {e!r}; again in {reconnect_s:.0f} s'
                        break
                    if code is not None:
                        return code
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
            printer.line(ended)
        except ApiTokenError:  # R13: a 401 ends the command, opened or not, and is never retried
            raise
        except ApiUnavailableError as e:
            if not opened:
                raise
            printer.line(f'[disconnected] {e}; again in {reconnect_s:.0f} s')
        await sleep(reconnect_s)


def _when(value: str | None) -> datetime:
    return datetime.fromisoformat(value) if value else datetime.min.replace(tzinfo=UTC)


EntryKind = Literal['header', 'spec', 'job', 'message', 'decision']


@dataclass(frozen=True)
class ShowEntry:
    """A part of `srt show`'s timeline (clients R2, R5): its kind and its lines as `srt show` prints them; a message
    also carries its header line and its raw text, which the TUI's detail pane renders as Markdown."""

    kind: EntryKind
    lines: tuple[str, ...]
    header: str = ''
    text: str = ''


def show_entries(task: dict[str, Any]) -> list[ShowEntry]:
    """The timeline in parts (clients R2, R5): the task's header lines (M3: the playbook and the phase; M4: the task's
    Linear issue, when it has one), the spec when the task has one, then the jobs (each with its two sessions
    labelled; M3: its template), the messages (M3: the job one approves) and the decisions in order among them (M3).
    `srt show` prints every entry's lines (show_lines); the TUI's detail pane writes them one entry at a time."""
    header = [
        f'task {task["id"]}',
        f'  {task["state"]}, {task["repo"]}@{task["ref"]}, ${task["cost_usd"]:.4f}, from {task["source"]}, '
        f'created {task["created_at"]}',
    ]
    if task.get('playbook'):
        header.append(f'  playbook {task["playbook"]}, phase {task.get("phase") or "-"}')
    if task.get('linear_issue'):  # M4, linear R40: only when the task has one
        header.append(f'  linear issue {task["linear_issue"]}')
    if task.get('workspace'):
        workspace = task['workspace']
        header.append(f'  workspace rules: shibuihq {str(workspace.get("commit"))[:12]} {workspace.get("path")}')
    if task.get('question'):
        header.append(f'  question: {task["question"]}')
    parts = [ShowEntry('header', tuple(header))]
    if task.get('spec'):
        parts.append(ShowEntry('spec', ('  spec:', *('    ' + line for line in task['spec'].splitlines()))))
    jobs = task.get('jobs', [])
    messages = task.get('messages', [])
    templates = {job['id']: job.get('template') for job in jobs}
    # In time; at a tie the job, then the message, then the decision. A decision goes right before the job or the
    # question it led to, which the orchestrator writes first, in the decision's own transaction (orchestrator R34).
    entries: list[tuple[tuple[datetime, int, int], int, dict[str, Any]]] = []
    entries += [((_when(job.get('created_at')), 0, 1), 0, job) for job in jobs]
    entries += [((_when(m.get('created_at')), 1, 1), 1, m) for m in messages]
    places = {str(entry['id']): key[:2] for key, _, entry in entries if entry.get('id')}
    for d in task.get('decisions') or []:
        led = [places[str(d[k])] for k in ('job_id', 'message_id') if d.get(k) and str(d[k]) in places]
        entries.append(((led[0][0], led[0][1], 0) if led else (_when(d.get('created_at')), 2, 0), 2, d))
    for _, kind, entry in sorted(entries, key=lambda e: e[0]):
        if kind == 0:
            parts.append(ShowEntry('job', tuple(_job_lines(entry))))
        elif kind == 1:
            parts.append(_message_entry(entry, templates))
        else:
            parts.append(ShowEntry('decision', tuple(_decision_lines(entry))))
    return parts


def show_lines(task: dict[str, Any]) -> list[str]:
    """`srt show` (clients R2): every entry's lines of show_entries, joined in order, so its output is the same
    whether or not the TUI (R5) renders the entries one by one."""
    return [line for entry in show_entries(task) for line in entry.lines]


def _approves(job_id: str | None, templates: dict[str, Any]) -> str:
    if not job_id:
        return ''
    template = templates.get(job_id)
    return f' (approves {template + " " if template else ""}job {short(job_id)})'


def _message_entry(message: dict[str, Any], templates: dict[str, Any]) -> ShowEntry:
    flags = ' (refused)' if message.get('refused') else ''
    flags += _approves(message.get('approves_job_id'), templates)
    if message.get('job_id'):
        flags += f' -> job {short(message["job_id"])}'
    header = f'{message["kind"]} from {message["source"]} at {clock(message["created_at"])}{flags}:'
    text = message.get('text') or ''
    lines = (header, *('  ' + line for line in text.splitlines()))
    return ShowEntry('message', lines, header=header, text=text)


def _decision_lines(decision: dict[str, Any]) -> list[str]:
    """M3: a router call: its action and template, the reason, the guards' verdict and the cost."""
    action = decision.get('action') or 'no decision'
    if decision.get('template'):
        action += f' {decision["template"]}'
    cost = f', ${decision["cost_usd"]:.4f}' if decision.get('cost_usd') is not None else ''
    led = ''
    if decision.get('job_id'):
        led = f' -> job {short(decision["job_id"])}'
    elif decision.get('message_id'):
        led = ' -> question'
    lines = [f'decision (call {decision["call"]}) at {clock(decision["created_at"])}: {action}{led}']
    lines.append(f'  verdict {decision["verdict"]}{cost}')
    if decision.get('reason'):
        lines += ['  reason: ' + line for line in decision['reason'].splitlines()[:1]]
        lines += ['    ' + line for line in decision['reason'].splitlines()[1:]]
    return lines


def _job_lines(job: dict[str, Any]) -> list[str]:
    template = f' ({job["template"]})' if job.get('template') else ''
    lines = [f'job {job["id"]}{template} attempt {job["attempt"]}: {job["state"]}']
    if job.get('params'):
        lines.append(f'  params {json.dumps(job["params"])}')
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
    return lines
