"""`srt show`'s timeline (clients R2), which the TUI's detail pane writes in parts (R5, D13), and the helpers both
clients share: a short ID (store D2), a clock time, a task's age."""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import UTC
from datetime import datetime
from typing import Any
from typing import Literal


def short(value: Any) -> str:
    """store D2: 8 hex digits."""
    return str(value)[:8] if value else '-'


def clock(value: str | None) -> str:
    return datetime.fromisoformat(value).astimezone().strftime('%H:%M:%S') if value else '-'


def age_str(created_at: str | datetime | None) -> str:
    """A task's age (`srt tasks` and the TUI's table, clients R2, R5): `just now`, then whole minutes, hours, days,
    each floored. A timestamp without a zone is taken as UTC; a missing or malformed one is `unknown`."""
    if not created_at:
        return 'unknown'
    try:
        created = created_at if isinstance(created_at, datetime) else datetime.fromisoformat(created_at)
        if created.tzinfo is None:
            created = created.replace(tzinfo=UTC)
        seconds = (datetime.now(UTC) - created).total_seconds()
    except (ValueError, TypeError):
        return 'unknown'
    if seconds < 60:
        return 'just now'
    if seconds < 3600:
        return f'{int(seconds // 60)}m ago'
    if seconds < 86400:
        return f'{int(seconds // 3600)}h ago'
    return f'{int(seconds // 86400)}d ago'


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
        lines.append(f'  started twice: second worker {job["second_worker"]}')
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
