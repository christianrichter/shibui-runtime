"""The guards (docs/specs/orchestrator.md D15, D16, D22, R33, R36): code that checks the router's decision before it
is carried out. Guards 1 and 2 need only the decision, the playbook and the task's jobs as the input's history gives
them, so `srt replay` runs them too (clients R12); guards 3 to 6 need the store, and the orchestrator runs them."""

from __future__ import annotations

import re
from collections.abc import Iterable
from collections.abc import Mapping
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any
from uuid import UUID

from shibui_runtime.factory.playbooks.load import Fork
from shibui_runtime.factory.playbooks.load import Playbook
from shibui_runtime.factory.playbooks.render import params_errors
from shibui_runtime.factory.router.decision import Decision
from shibui_runtime.factory.store.base import JobRow
from shibui_runtime.factory.store.base import MessageRow

ENDED = ('finished', 'failed')  # a fork's source (playbooks D3, R9)


def short(value: object) -> str:
    return str(value)[:8]


@dataclass(frozen=True)
class Verdict:
    """`ok`, or the first guard that failed and why (R33: `<guard>: <detail>`). An `approval` verdict names the
    `after` of its rule, so that R35's question can name the job to approve."""

    guard: str | None = None
    detail: str = ''
    approval_after: str | None = None

    @property
    def ok(self) -> bool:
        return self.guard is None

    @property
    def text(self) -> str:
        return 'ok' if self.guard is None else f'{self.guard}: {self.detail}'


OK = Verdict()


@dataclass(frozen=True)
class JobFact:
    """What guard 2 needs of a job; from a row (the orchestrator) or from a stored input's history (`srt replay`)."""

    id: UUID
    template: str | None
    state: str
    reported: bool  # it reported a session

    @classmethod
    def of(cls, job: JobRow) -> JobFact:
        return cls(job.id, job.template, job.state, job.reported_session_id is not None)

    @classmethod
    def of_history(cls, item: Mapping[str, Any]) -> JobFact:
        return cls(UUID(str(item['id'])), item.get('template'), str(item['state']), bool(item.get('reported_session')))


def newest_of(jobs: Sequence[JobFact], template: str) -> JobFact | None:
    """The task's newest job of a template (`jobs` oldest first)."""
    return next((j for j in reversed(jobs) if j.template == template), None)


# --- guard 2: the template (R33.2) ---


def check_template(decision: Decision, playbook: Playbook, jobs: Sequence[JobFact]) -> Verdict:
    """For `start_job`: the template is among the playbook's `templates`, `params` validate against its `params`, and a
    fork's `source_job` is a job of the task that ended and reported a session. For `ask_user`: an `approve_job` is the
    task's newest job of an approval rule's `after`, and has finished."""
    if decision.action == 'start_job':
        name = decision.template or ''
        if name not in playbook.allowed:
            return Verdict(
                'template', f'{name!r} is not a template of playbook {playbook.name}: {", ".join(playbook.allowed)}'
            )
        template = playbook.templates[name]
        problems = params_errors(template, decision.params)
        if problems:
            return Verdict('template', f'the params of {name}: {"; ".join(problems)}')
        if isinstance(template.front.session, Fork):
            if decision.source_job is None:
                return Verdict('template', f'{name} forks a session: source_job is missing')
            source = next((j for j in jobs if j.id == decision.source_job), None)
            if source is None:
                return Verdict('template', f'source_job {decision.source_job} is not a job of the task')
            if source.state not in ENDED or not source.reported:
                return Verdict(
                    'template',
                    f'source_job {short(source.id)} is {source.state} and reported '
                    f'{"a session" if source.reported else "no session"}: a fork needs an ended job (finished or '
                    'failed) that reported a session',
                )
        return OK
    if decision.action == 'ask_user' and decision.approve_job is not None:
        afters = sorted({rule.after for rule in playbook.front.approvals})
        job = next((j for j in jobs if j.id == decision.approve_job), None)
        if job is None:
            return Verdict('template', f'approve_job {decision.approve_job} is not a job of the task')
        if job.template not in afters:
            return Verdict(
                'template',
                f'approve_job {short(job.id)} is a {job.template} job; only a job of {", ".join(afters) or "none"} '
                'is approved in this playbook',
            )
        newest = newest_of(jobs, job.template)
        if newest is None or newest.id != job.id:
            return Verdict('template', f'approve_job {short(job.id)} is not the newest {job.template} job')
        if job.state != 'finished':
            return Verdict('template', f'approve_job {short(job.id)} is {job.state}, not finished')
    return OK


# --- guard 3: the limits (R33.3) ---


def check_limit(decision: Decision, playbook: Playbook, jobs: Sequence[JobRow], spent_usd: float) -> Verdict:
    """R33.3, R41: for `start_job`, the stint's jobs (`jobs`) of the template below its `per_template` limit, its jobs
    in all below `max_jobs`, its cost (`spent_usd`, the router's calls included) below `max_cost_usd`."""
    if decision.action != 'start_job':
        return OK
    limits = playbook.front.limits
    name = decision.template or ''
    per = limits.per_template.get(name)
    count = sum(1 for j in jobs if j.template == name)
    if per is not None and count >= per:
        return Verdict('limit', f'the stint has {count} {name} jobs, the limit is {per}')
    if limits.max_jobs is not None and len(jobs) >= limits.max_jobs:
        return Verdict('limit', f'the stint has {len(jobs)} jobs, the limit is {limits.max_jobs}')
    if limits.max_cost_usd is not None and spent_usd >= limits.max_cost_usd:
        return Verdict('limit', f'the stint cost ${spent_usd:.2f}, the limit is ${limits.max_cost_usd:.2f}')
    return OK


# --- guard 4: the approvals (R9, R33.4, D15) ---


def approval_of(job: JobRow, messages: Sequence[MessageRow]) -> MessageRow | None:
    """The newest approval or rejection taken for the job (R9): a refused one, or one that approves another job or
    none, doesn't count."""
    taken = [
        m
        for m in messages
        if m.kind == 'approval' and not m.refused and m.taken_at is not None and m.approves_job_id == job.id
    ]
    return taken[-1] if taken else None


def check_approval(
    decision: Decision, playbook: Playbook, jobs: Sequence[JobRow], messages: Sequence[MessageRow]
) -> Verdict:
    """For `start_job`: for each approval rule whose `before` is the template, the task's newest job of `after` has
    finished, and the newest approval taken for that job approves it."""
    if decision.action != 'start_job':
        return OK
    for rule in playbook.front.approvals:
        if rule.before != decision.template:
            continue
        newest = next((j for j in reversed(jobs) if j.template == rule.after), None)
        if newest is None:
            return Verdict('approval', f'{rule.before} needs an approved {rule.after} job: there is none', rule.after)
        if newest.state != 'finished':
            return Verdict(
                'approval',
                f'{rule.before} needs the approval of the newest {rule.after} job, {short(newest.id)}, which is '
                f'{newest.state}',
                rule.after,
            )
        answer = approval_of(newest, messages)
        if answer is None or not answer.approved:
            said = 'has not approved it' if answer is None else 'rejected it'
            return Verdict(
                'approval',
                f'{rule.before} needs the approval of the newest {rule.after} job, {short(newest.id)}: Christian {said}',
                rule.after,
            )
    return OK


# --- the MR guard (R36) and guard 6 ---


def issue_pattern(key: str) -> re.Pattern[str]:
    """R36: `<KEY>-<n>` not preceded by a letter or digit, its number not followed by a digit, in any case (`_` is a
    word character, so `\\b` would miss `fix_gam-12`)."""
    return re.compile(rf'(?<![A-Za-z0-9]){re.escape(key)}-\d+(?!\d)', re.IGNORECASE)


def _strings(value: Any) -> Iterable[str]:
    if isinstance(value, str):
        yield value
    elif isinstance(value, Mapping):
        for item in value.values():
            yield from _strings(item)
    elif isinstance(value, list | tuple):
        for item in value:
            yield from _strings(item)


def mr_violations(
    result: Mapping[str, Any], fields: Sequence[str], keys: Sequence[str], own_issue: str | None = None
) -> list[str]:
    """Each Linear issue ID but the task's own in a string value of the result's `mr_fields`, with its field."""
    found = []
    for name in fields:
        for text in _strings(result.get(name)):
            for key in keys:
                for match in issue_pattern(key).finditer(text):
                    if own_issue is None or match.group(0).upper() != own_issue.upper():
                        found.append(f'{name} names {match.group(0)}')
    return found


def mr_verdict(
    playbook: Playbook, jobs: Sequence[JobRow], keys: Sequence[str], own_issue: str | None = None
) -> dict[str, Any] | None:
    """R36: the verdict on the task's newest finished result whose template has `mr_fields`; none without such a
    result. It goes into the router's input (R31) and guard 6 (R33.6) reads it."""
    for job in reversed(jobs):
        template = playbook.templates.get(job.template or '')
        if template is None or not template.front.mr_fields or job.state != 'finished' or job.result is None:
            continue
        violations = mr_violations(job.result, template.front.mr_fields, keys, own_issue)
        return {
            'job_id': str(job.id),
            'template': job.template,
            'verdict': 'violation' if violations else 'ok',
            'violations': violations,
        }
    return None


def check_mr(decision: Decision, verdict: Mapping[str, Any] | None) -> Verdict:
    """Guard 6: a `complete` needs the MR guard's verdict on the newest such result to be `ok`."""
    if decision.action != 'complete' or verdict is None or verdict['verdict'] == 'ok':
        return OK
    return Verdict('mr', f'job {short(verdict["job_id"])} ({verdict["template"]}): {"; ".join(verdict["violations"])}')
