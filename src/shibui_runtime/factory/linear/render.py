"""What a task posts (docs/specs/linear.md R28, R29; D7, D9, D17, D19, D29): its posts in R28's order, each with its
key, and their texts. Pure: `plan` takes the task's timeline and what the pass read for it, and gives the posts; the
pass (`follow.py`) sends them through the poster, which skips every key the record holds (R25). A post is one of four
kinds, each with its key and only its own fields: the issue's `Move`, a job's `Comment`, an `Activity` and an MR's
`ExternalUrl`. The issue has two moves: to the first started state when the task starts (item 1), and to In Review
once the task has ended after a report that marked the MR ready (item 6, `ready_report`).

An activity can name a key it `requires`: a key the record must hold when the pass reaches the post, or else the post
is left for later. The Approve, Reject and Stop options require their question's text (R28 item 4), so that they never
go out alone, and are never passed over in the pass that posts the question.

R29's mapping is the adapter's (D9): no template or playbook says how its result is shown. Each comment starts with a
line naming the template, the job and the task, shows the fields of R29's row in its order, prose fields as they are
and the others under a bold label, and ends with the chat link, which R27's cut keeps last. A field that is absent,
empty or not of its schema's type is left out, so that no result fails the pass."""

from __future__ import annotations

import json
import re
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any
from uuid import UUID

from shibui_runtime.factory.api_models import DecisionDetail
from shibui_runtime.factory.api_models import JobView
from shibui_runtime.factory.linear.client import ActivityType
from shibui_runtime.factory.linear.posts import comment_key
from shibui_runtime.factory.linear.posts import end_key
from shibui_runtime.factory.linear.posts import in_review_key
from shibui_runtime.factory.linear.posts import line_key
from shibui_runtime.factory.linear.posts import mr_key
from shibui_runtime.factory.linear.posts import options_key
from shibui_runtime.factory.linear.posts import question_key
from shibui_runtime.factory.linear.posts import started_key
from shibui_runtime.factory.linear.timeline import ENDED
from shibui_runtime.factory.linear.timeline import TaskView
from shibui_runtime.factory.linear.timeline import short

# --- the texts ---

CHAT_LINK = 'Reply in the agent chat: {url}'  # R29, D8: every comment's last line
APPROVE_IT = 'Approve it?'  # R28 item 4
APPROVE = {'label': 'Approve', 'value': '/approve'}  # R28 item 4: a click puts the value into the reply box (R18)
REJECT = {'label': 'Reject', 'value': '/reject'}  # R28 item 4
STOP_OPTION = {'label': 'Stop', 'value': '/stop'}  # R28 item 4, D21: a typed `/stop` is a stop (R16)
DONE = 'Done.'  # R29: a `done` task's end without an applied `complete`'s summary
MR_LINE = 'MR: {url}'  # R29: a `done` task's MR
DONE_LINE = (  # R29, D24: a reply goes on with the task while the issue is open; `/new` starts one from master
    'For 7 days, while the issue is open, a reply here goes on with this task, on its branch and MR; `/new <request>` '
    'starts a new task from master.'
)
STOPPED = 'Stopped.'  # R29: a `cancelled` task's end
FAILED_LINE = (  # R29, D24: a `failed` task's end
    'For 7 days, while the issue is open, a reply here goes on with this task; `/new <request>` starts a new one.'
)
NO_TEMPLATE = 'untemplated'  # R29: a job without a template, rendered by the "any other" row
MR_LABEL = 'MR'  # R28 item 3: the link's label in the session's header

GATED = ('shape', 'plan')  # D9: only their approved version is a comment
JOB_ENDED = ('finished', 'failed', 'lost')  # R28 item 2: a job that has ended
REPORT = 'report'  # R28 item 6, D29: the template whose result says whether it marked the MR ready
DRAFTING = ('implement', 'fix')  # R28 item 6, playbooks D54: the templates that make the MR a draft again


@dataclass(frozen=True)
class Move:
    """R28 item 1: the issue's move to the first started state (D7); with `in_review`, item 6's to In Review
    (D29)."""

    key: str
    in_review: bool = False


@dataclass(frozen=True)
class Comment:
    """R28 item 2: a job's result as an issue comment (D9); `tail` is R29's chat link, which R27's cut keeps last."""

    key: str
    body: str
    tail: str


@dataclass(frozen=True)
class Activity:
    """R28 items 2, 4 and 5: an activity of the session; `requires` a key that must be recorded first."""

    key: str
    type: ActivityType
    body: str
    signal: str | None = None
    signal_metadata: dict[str, Any] | None = None
    requires: str | None = None


@dataclass(frozen=True)
class ExternalUrl:
    """R28 item 3: an MR's link in the session's header."""

    key: str
    url: str
    label: str


Post = Move | Comment | Activity | ExternalUrl  # one of R28's posts


def options() -> dict[str, Any]:
    """R28 item 4: the select signal's options, Approve, Reject and Stop (D21), in that order."""
    return {'options': [dict(APPROVE), dict(REJECT), dict(STOP_OPTION)]}


def current_end_key(task: TaskView) -> str | None:
    """R28 item 5: the key of the task's current end; none while it is unfinished (a task that came back has no
    `ended_at`)."""
    if task.state in ENDED and task.ended_at is not None:
        return end_key(task.id, task.ended_at)
    return None


def ready_report(task: TaskView) -> JobView | None:
    """R28 item 6 (D29): once the task has ended (as for its end, item 5), its newest `report` job, when that job
    finished with `ready` exactly true and no implement or fix job comes after it, since a fix makes the MR a draft at
    its start (playbooks D54); none otherwise. A result without `ready`, from a report before D29, isn't ready."""
    if current_end_key(task) is None:
        return None
    for job in reversed(task.jobs):
        if job.template in DRAFTING:
            return None
        if job.template == REPORT:
            return job if job.state == 'finished' and (job.result or {}).get('ready') is True else None
    return None


def done_summary(decisions: list[DecisionDetail]) -> str | None:
    """R29: the `summary` of the newest applied `complete` (verdict `ok`, orchestrator R34); none without one."""
    for decision in reversed(decisions):
        if decision.action == 'complete' and decision.verdict == 'ok':
            summary = (decision.output or {}).get('summary')
            return summary if isinstance(summary, str) and summary.strip() else None
    return None


def plan(task: TaskView, *, session_url: str, summary: str | None, recorded: Callable[[str], bool]) -> list[Post]:
    """R28: the task's posts in order. `summary` is a `done` task's (`done_summary`); `recorded` tells whether the
    record holds a key, and is asked about the key of the task's current end only: once that is recorded, no job line
    goes out (a job a cancel didn't reach ends after the end) and the end isn't listed again. The move to In Review
    (item 6) comes last, listed whenever `ready_report` finds a report, its end recorded or not: the poster skips its
    key once recorded."""
    end = current_end_key(task)
    ended = end is not None and recorded(end)
    tail = '\n\n' + CHAT_LINK.format(url=session_url)
    approved = approved_jobs(task)
    posts: list[Post] = [Move(started_key(task.id))]
    for job in task.jobs:
        if job.state not in JOB_ENDED:
            continue
        if has_comment(job, approved):
            posts.append(Comment(comment_key(job.id), comment(task, job), tail))
        if not ended:
            posts.append(Activity(line_key(job.id, job.attempt), 'thought', job_line(job)))
    for url in task.mr_urls():
        posts.append(ExternalUrl(mr_key(url), url, MR_LABEL))
    question = task.newest_question() if task.state == 'waiting' else None
    if question is not None:
        key = question_key(question.id)
        posts.append(Activity(key, 'elicitation', question_text(task, question.text, question.approves_job_id)))
        if question.approves_job_id is not None:
            posts.append(
                Activity(
                    options_key(question.id),
                    'elicitation',
                    APPROVE_IT,
                    signal='select',
                    signal_metadata=options(),
                    requires=key,
                )
            )
    if end is not None and not ended:
        posts.append(end_post(task, end, summary))
    report = ready_report(task)
    if report is not None:
        posts.append(Move(in_review_key(report.id), in_review=True))
    return posts


def approved_jobs(task: TaskView) -> set[UUID]:
    """D9: the jobs an approval names, `approved` true and not refused."""
    return {
        m.approves_job_id
        for m in task.messages
        if m.kind == 'approval' and m.approved is True and not m.refused and m.approves_job_id is not None
    }


def has_comment(job: JobView, approved: set[UUID]) -> bool:
    """R28 item 2: a finished job's result is a comment; `shape`'s and `plan`'s once an approval names the job. A
    failed or lost job has none (the router's question names it), nor a finished one without a result."""
    if job.state != 'finished' or job.result is None:
        return False
    return job.id in approved if job.template in GATED else True


def question_text(task: TaskView, text: str, approves: UUID | None) -> str:
    """R28 item 4: the question's text; when it approves a `shape` job, that job's spec follows, since the chat is
    where a spec is read before its approval (D9)."""
    job = next((j for j in task.jobs if j.id == approves), None) if approves is not None else None
    spec = (job.result or {}).get('spec') if job is not None and job.template == 'shape' else None
    if isinstance(spec, str) and spec.strip():
        return f'{text}\n\n{spec.strip()}'
    return text


def job_line(job: JobView) -> str:
    """R28 item 2 (D17): `<template> job <8 hex>: <state>`, its cost, and `review`'s counts, `fix`'s outcome or a
    failed job's reason."""
    parts = [f'{job.template or NO_TEMPLATE} job {short(job.id)}: {job.state}']
    if job.cost_usd is not None:
        parts.append(f'${job.cost_usd:.2f}')
    result = job.result or {}
    if job.template == 'review' and (counts := _counts(result)):
        parts.append(f'findings {counts}')
    if job.template == 'fix' and (outcome := _text(result, 'outcome')):
        parts.append(f'outcome {outcome}')
    if job.state != 'finished' and job.failure_reason:
        parts.append(f'reason {job.failure_reason}')
    return ', '.join(parts)


def end_post(task: TaskView, key: str, summary: str | None) -> Activity:
    """R29's ends (D24): `done` and `cancelled` a `response`, `failed` an `error` activity."""
    if task.state == 'done':
        lines = [summary or DONE]
        urls = task.mr_urls()
        if urls:
            lines.append(MR_LINE.format(url=urls[-1]))
        lines.append(DONE_LINE)
        return Activity(key, 'response', '\n\n'.join(lines))
    if task.state == 'cancelled':
        lines = [STOPPED]
        if reason := cancel_reason(task):
            lines.append(reason)
        return Activity(key, 'response', '\n\n'.join(lines))
    lines = [reason] if (reason := failure_reason(task)) else []
    lines.append(FAILED_LINE)
    return Activity(key, 'error', '\n\n'.join(lines))


def cancel_reason(task: TaskView) -> str | None:
    """R29: the reason of a cancel from outside Linear, the newest `cancel` message whose source isn't `linear`, when
    it has one."""
    cancels = [m for m in task.messages if m.kind == 'cancel' and m.source != 'linear']
    reason = cancels[-1].text.strip() if cancels else ''
    return reason or None


def failure_reason(task: TaskView) -> str | None:
    """R29: the newest decision's reason, else the newest failed or lost job's `failure_reason`."""
    if task.decisions and (reason := (task.decisions[-1].reason or '').strip()):
        return reason
    failed = [j for j in task.jobs if j.state in ('failed', 'lost') and j.failure_reason]
    return failed[-1].failure_reason if failed else None


# --- R29's comments ---


def comment(task: TaskView, job: JobView) -> str:
    """R29: the line naming the template, the job and the task, then the fields of the template's row; the chat link
    is the post's tail."""
    head = f'**{job.template or NO_TEMPLATE}** job {short(job.id)}, task {task.short}'
    result = job.result or {}
    render = _ROWS.get(job.template or '')
    blocks = [block(result) for block in render] if render is not None else [_json(result)]
    return '\n\n'.join([head, *(b for b in blocks if b)])


def _text(result: dict[str, Any], name: str) -> str:
    value = result.get(name)
    return value.strip() if isinstance(value, str) else ''


def _dicts(result: dict[str, Any], name: str) -> list[dict[str, Any]]:
    value = result.get(name)
    return [item for item in value if isinstance(item, dict)] if isinstance(value, list) else []


def _strings(result: dict[str, Any], name: str) -> list[str]:
    value = result.get(name)
    return [item.strip() for item in value if isinstance(item, str) and item.strip()] if isinstance(value, list) else []


def _bullets(label: str, items: list[str]) -> str:
    return f'**{label}:**\n' + '\n'.join(f'- {item}' for item in items) if items else ''


def _labelled(label: str, value: str) -> str:
    return f'**{label}:** {value}' if value else ''


def _code(text: str, language: str = '') -> str:
    """A fenced block, its fence longer than any run of backticks in the text."""
    runs = [len(run) for run in re.findall(r'`+', text)]
    fence = '`' * max(3, max(runs, default=0) + 1)
    return f'{fence}{language}\n{text}\n{fence}'


def _path(value: Any) -> str:
    return f'`{value}`' if isinstance(value, str) and value else ''


def _sentence(text: str) -> str:
    return text if not text or text.endswith(('.', '!', '?', ':')) else f'{text}.'


def _prose(name: str) -> Callable[[dict[str, Any]], str]:
    return lambda result: _text(result, name)


def _mr(result: dict[str, Any]) -> str:
    url, title = _text(result, 'mr_url'), _text(result, 'mr_title')
    if not url:
        return ''
    name = (title or url).replace('[', '\\[').replace(']', '\\]')
    return f'**MR:** [{name}]({url})'


def _checks(result: dict[str, Any]) -> str:
    items = [
        f'`{check["command"]}`: exit {check["exit_code"]}'
        for check in _dicts(result, 'checks')
        if isinstance(check.get('command'), str) and isinstance(check.get('exit_code'), int)
    ]
    return _bullets('Checks', items)


def _counts(result: dict[str, Any]) -> str:
    counts = result.get('counts')
    if not isinstance(counts, dict):
        return ''
    found = [f'{kind} {n}' for kind, n in counts.items() if isinstance(n, int) and not isinstance(n, bool)]
    return ', '.join(found)


def _location(item: dict[str, Any]) -> str:
    path, line = item.get('file'), item.get('line')
    if isinstance(path, str) and path and isinstance(line, int) and not isinstance(line, bool) and line > 0:
        return f'`{path}:{line}`'
    return _path(path)


def _findings(result: dict[str, Any]) -> str:
    items = []
    for finding in _dicts(result, 'findings'):
        where, kind = _location(finding), finding.get('kind')
        summary, scenario = _text(finding, 'summary'), _text(finding, 'failure_scenario')
        text = ' '.join(part for part in (where, f'({kind})' if isinstance(kind, str) and kind else '') if part)
        text = f'{text}: {_sentence(summary)}' if text else _sentence(summary)
        if scenario:
            text += f' Failure scenario: {scenario}'
        items.append(text.strip())
    return _bullets('Findings', [item for item in items if item])


def _suppressed(result: dict[str, Any]) -> str:
    items = []
    for item in _dicts(result, 'suppressed'):
        where, summary, matches = _path(item.get('file')), _text(item, 'summary'), _text(item, 'matches')
        text = f'{where}: {summary}' if where else summary
        items.append(f'{text} (matches {matches})' if matches else text)
    return _bullets('Suppressed', [item for item in items if item])


def _dispositions(result: dict[str, Any]) -> str:
    items = []
    for item in _dicts(result, 'dispositions'):
        finding, where = _text(item, 'finding'), _path(item.get('file'))
        disposition, evidence = _text(item, 'disposition'), _text(item, 'evidence')
        text = f'{finding} ({where})' if where else finding
        text = f'{text}: {_sentence(disposition)}' if disposition else text
        items.append(f'{text} {evidence}'.strip() if evidence else text)
    return _bullets('Dispositions', [item for item in items if item])


def _reviewed(result: dict[str, Any]) -> str:
    value = result.get('reviewed')
    text = value.strip('\n') if isinstance(value, str) else ''
    return f'**Reviewed:**\n{_code(text)}' if text.strip() else ''


def _commit(result: dict[str, Any]) -> str:
    commit = _text(result, 'commit')
    return f'**Commit:** `{commit}`' if commit else ''


def _json(result: dict[str, Any]) -> str:
    return _code(json.dumps(result, indent=2, ensure_ascii=False), 'json')


_Block = Callable[[dict[str, Any]], str]

# R29's table, row by row, its fields in the table's order
_ROWS: dict[str, list[_Block]] = {
    'shape': [_prose('reply'), _prose('spec')],
    'plan': [_prose('summary')],
    'implement': [_mr, _checks, _prose('handoff'), lambda r: _bullets('Questions', _strings(r, 'questions'))],
    'review': [
        lambda r: _labelled('Counts', _counts(r)),
        lambda r: _labelled('Extraction', _text(r, 'extraction')),
        _reviewed,
        _findings,
        _suppressed,
    ],
    'fix': [
        lambda r: _labelled('Outcome', _text(r, 'outcome')),
        _commit,
        _checks,
        _dispositions,
        lambda r: _bullets('Questions', _strings(r, 'questions')),
    ],
    'report': [_prose('note')],
    'research': [_prose('answer'), lambda r: _bullets('Sources', _strings(r, 'sources'))],
    'ask': [_prose('answer')],
}
