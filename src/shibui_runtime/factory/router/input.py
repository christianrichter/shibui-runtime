"""The router's input (docs/specs/orchestrator.md D14, D23, D31, D33, R31, R35, R41) and its prompt (R25).

The input is built from the store as JSON and capped at 100,000 characters, shrunk in R31's order while it is longer;
the stored input is what was sent. The task's first prompt is cut to 2,000 characters with a note of its own (D31),
since the task's spec holds the task. The prompt is the frame (`prompt.md`, the same for every playbook) and the input.
What a job's result holds stays in the playbook: of an earlier job the router sees only its template's
`router_fields` (principle 7), of the newest its whole result, those fields first (D33). Each message, and a reply that
is the trigger, carries its inputs' names and sizes, which no cutting step changes (inputs R11)."""

from __future__ import annotations

import copy
import hashlib
import json
from collections.abc import Mapping
from collections.abc import Sequence
from datetime import datetime
from pathlib import Path
from typing import Any
from uuid import UUID

from shibui_runtime.factory.playbooks.load import Fork
from shibui_runtime.factory.playbooks.load import Playbook
from shibui_runtime.factory.playbooks.load import Resume
from shibui_runtime.factory.playbooks.load import Template
from shibui_runtime.factory.playbooks.render import task_spec
from shibui_runtime.factory.playbooks.render import visible_messages
from shibui_runtime.factory.store.base import DecisionRow
from shibui_runtime.factory.store.base import InputRow
from shibui_runtime.factory.store.base import JobRow
from shibui_runtime.factory.store.base import MessageRow
from shibui_runtime.factory.store.base import TaskRow
from shibui_runtime.factory.store.base import Trigger

FRAME_PATH = Path(__file__).with_name('prompt.md')
INPUT_CAP = 100_000  # R31, D23
MESSAGE_CUT = 500
STRING_CUT = 2_000
SPEC_CUT = 20_000
TRIGGER_CUT = 2_000
RESULT_CUT = 20_000
PROMPT_CUT = 2_000  # R31, D31
TOO_LONG = f'the input is above {INPUT_CAP:,} characters'


def frame() -> str:
    return FRAME_PATH.read_text()


def frame_version() -> str:
    """R25: the frame's SHA-256, recorded with each decision as the playbook's version is."""
    return hashlib.sha256(FRAME_PATH.read_bytes()).hexdigest()


def serialize(data: Mapping[str, Any]) -> str:
    """The input as it is sent and measured (R31's cap counts these characters)."""
    return json.dumps(data, ensure_ascii=False, indent=1)


def prompt(data: Mapping[str, Any]) -> str:
    """R25: the frame, then the input as JSON."""
    return f'{frame().rstrip()}\n\n```json\n{serialize(data)}\n```\n'


def _time(value: datetime | None) -> str | None:
    return value.isoformat() if value is not None else None


def _session(template: Template) -> str:
    """R31, D27: a template's session mode (`resume (plan)`, playbooks R3)."""
    mode = template.front.session
    if isinstance(mode, Resume):
        return f'resume ({", ".join(mode.resume)})'
    if isinstance(mode, Fork):
        return 'fork'
    return 'new'


def playbook_part(playbook: Playbook) -> dict[str, Any]:
    """R31: the playbook's name, version and prose, each template it allows with its `description`, `params` and
    session mode (a fork needs `source_job`), its limits and approvals. `srt replay` swaps this part (clients R12)."""
    limits = playbook.front.limits
    return {
        'name': playbook.name,
        'version': playbook.version,
        'prose': playbook.prose,
        'templates': [
            {
                'name': name,
                'description': playbook.templates[name].front.description,
                'params': playbook.templates[name].params,
                'session': _session(playbook.templates[name]),
            }
            for name in playbook.allowed
        ],
        'limits': {
            'max_jobs': limits.max_jobs,
            'max_cost_usd': limits.max_cost_usd,
            'per_template': dict(limits.per_template),
        },
        'approvals': [{'before': rule.before, 'after': rule.after} for rule in playbook.front.approvals],
    }


def stint_jobs(jobs: Sequence[JobRow], started_at: datetime | None) -> list[JobRow]:
    """R41: the stint's jobs, those created at or after its start; every job in the first stint (no start)."""
    return [job for job in jobs if started_at is None or job.created_at >= started_at]


def left(playbook: Playbook, templates: Sequence[str | None], cost_usd: float) -> dict[str, Any]:
    """R31, R41: what is left of the limits in the task's stint, from the stint's jobs' templates (one per job) and its
    cost: jobs in all, per template, cost (none where the playbook sets none). `srt replay` computes it again for the
    playbook it is given (clients R12)."""
    limits = playbook.front.limits
    return {
        'jobs': None if limits.max_jobs is None else max(limits.max_jobs - len(templates), 0),
        'cost_usd': None if limits.max_cost_usd is None else round(max(limits.max_cost_usd - cost_usd, 0.0), 4),
        'per_template': {
            name: max(limit - sum(1 for t in templates if t == name), 0) for name, limit in limits.per_template.items()
        },
    }


def router_first(playbook: Playbook, template: str | None, result: Any) -> Any:
    """D33: a dict result of a template of `playbook` with `router_fields` as a new dict, those fields first, in the
    template's order, then its other fields in their order; any other result as it is. Only the order changes, so a
    second call changes nothing. `srt replay` applies it to a stored input's newest result (clients R12)."""
    found = playbook.templates.get(template or '')
    fields = found.front.router_fields if found is not None else []
    if not isinstance(result, dict) or not fields:
        return result
    first = {name: result[name] for name in fields if name in result}
    return first | {key: value for key, value in result.items() if key not in first}


def _job(playbook: Playbook, job: JobRow, newest: bool) -> dict[str, Any]:
    """R31: a job of the history; of its result the template's `router_fields`, the newest job's whole, those fields
    first (D33)."""
    item: dict[str, Any] = {
        'id': str(job.id),
        'template': job.template,
        'state': job.state,
        'attempt': job.attempt,
        'failure_reason': job.failure_reason,
        'cost_usd': job.cost_usd,
        'reported_session': job.reported_session_id is not None,
        'created_at': _time(job.created_at),
    }
    if newest:
        item['result'] = router_first(playbook, job.template, job.result)
        return item
    template = playbook.templates.get(job.template or '')
    fields = template.front.router_fields if template is not None else []
    if job.result is not None and fields:
        item['result'] = {name: job.result[name] for name in fields if name in job.result}
    return item


Attached = Mapping[UUID, list[dict[str, Any]]]  # each message's inputs, as the input shows them (inputs R11)


def attached(inputs: Sequence[InputRow]) -> dict[UUID, list[dict[str, Any]]]:
    """inputs R11: each message's inputs, by name: its name and its size."""
    by_message: dict[UUID, list[dict[str, Any]]] = {}
    for row in sorted(inputs, key=lambda row: row.name):
        by_message.setdefault(row.message_id, []).append({'name': row.name, 'bytes': row.bytes})
    return by_message


def _message(message: MessageRow, files: Attached) -> dict[str, Any]:
    return {
        'kind': message.kind,
        'text': message.text,
        'source': message.source,
        'approved': message.approved,
        'approves_job_id': str(message.approves_job_id) if message.approves_job_id else None,
        'created_at': _time(message.created_at),
        'inputs': files.get(message.id, []),  # inputs R11
    }


def cut_note(length: int) -> str:
    """D31: the note of a cut prompt, its own field `cut`, so that R31's 500-character step cuts only the text."""
    return f"the first {PROMPT_CUT:,} of {length:,} characters; the task's spec (task.spec) holds the task"


def cut_prompt(messages: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """R31, D31: the task's first message of kind `prompt`, when its text is longer than 2,000 characters, shows its
    first 2,000 with `cut`; every other message stays whole. A message that has `cut` already is left as it is, so the
    cut is idempotent (`srt replay` applies it to stored inputs, clients R12). The messages given are not changed."""
    out = [dict(m) for m in messages]
    first = next((m for m in out if m.get('kind') == 'prompt'), None)
    if first is None or 'cut' in first:
        return out
    text = first.get('text')
    if isinstance(text, str) and len(text) > PROMPT_CUT:
        first['text'] = text[:PROMPT_CUT]
        first['cut'] = cut_note(len(text))
    return out


DECISION_TRIGGER_CUT = 200


def _decision(row: DecisionRow, jobs: Sequence[JobRow], messages: Sequence[MessageRow]) -> dict[str, Any]:
    """R31: an earlier decision's action, template, reason and verdict; and (orchestrator D27) its trigger, its text
    cut, and the job it started, so that after a `research` or an `ask` the router finds the trigger that led to it."""
    template = (row.output or {}).get('template') if row.action == 'start_job' else None
    trigger = trigger_part(row.trigger, jobs, messages)
    if isinstance(trigger.get('text'), str):
        trigger['text'] = trigger['text'][:DECISION_TRIGGER_CUT]
    return {
        'action': row.action,
        'template': template,
        'reason': row.reason,
        'verdict': row.verdict,
        'trigger': trigger,
        'job_id': str(row.job_id) if row.job_id else None,
    }


def trigger_part(
    trigger: Trigger, jobs: Sequence[JobRow], messages: Sequence[MessageRow], files: Attached | None = None
) -> dict[str, Any]:
    """R31's trigger, from the stored one (store R18): a result names its job (its result is the history's newest)
    and its failure; a reply, an approval or a rejection carries its text; a loss names its job and attempt. With
    `files`, a reply carries its inputs too (inputs R11); an earlier decision's trigger is built without them."""
    if trigger.kind in ('result', 'lost'):
        job = next((j for j in jobs if j.id == trigger.job_id), None)
        part: dict[str, Any] = {
            'kind': 'lost' if trigger.kind == 'lost' else (job.state if job else 'result'),
            'job_id': str(trigger.job_id),
            'template': job.template if job else None,
            'attempt': trigger.attempt,
        }
        if job is not None and job.state == 'failed':
            part |= {'failure_reason': job.failure_reason, 'failure_detail': job.failure_detail}
        return part
    message = next((m for m in messages if m.id == trigger.message_id), None)
    if message is None:
        return {'kind': trigger.kind, 'message_id': str(trigger.message_id)}
    if message.kind == 'approval':
        return {
            'kind': 'approval' if message.approved else 'rejection',
            'text': message.text,
            'approves_job_id': str(message.approves_job_id) if message.approves_job_id else None,
        }
    reply: dict[str, Any] = {'kind': message.kind, 'text': message.text, 'source': message.source}
    if files is not None:
        reply['inputs'] = files.get(message.id, [])
    return reply


def build_input(
    playbook: Playbook,
    *,
    task: TaskRow,
    jobs: Sequence[JobRow],
    messages: Sequence[MessageRow],
    decisions: Sequence[DecisionRow],
    trigger: Trigger,
    mr_guard: Mapping[str, Any] | None,
    inputs: Sequence[InputRow] = (),
) -> dict[str, Any]:
    """R31, before the cap. The messages a job sees: a refused one changed nothing (playbooks D16); the task's first
    prompt cut (D31), its spec whole. The task's cost is its total; `left` is the stint's (R41). `inputs` are the
    task's, which each message and a reply that is the trigger show (inputs R11)."""
    shown = visible_messages(messages)
    files = attached(inputs)
    stint = stint_jobs(jobs, task.stint_started_at)
    return {
        'playbook': playbook_part(playbook),
        'task': {
            'id': str(task.id),
            'repo': task.repo,
            'ref': task.ref,
            'spec': task_spec(task, shown),
            'phase': task.phase,
            'state': task.state,
            'cost_usd': round(task.cost_usd, 4),
            'stint_started_at': _time(task.stint_started_at),
            'stint_cost_usd': round(task.stint_cost_usd, 4),
            'left': left(playbook, [job.template for job in stint], task.stint_cost_usd),
        },
        'history': [_job(playbook, job, i == len(jobs) - 1) for i, job in enumerate(jobs)],
        'messages': cut_prompt([_message(m, files) for m in shown]),
        'decisions': [_decision(d, jobs, shown) for d in decisions],
        'trigger': trigger_part(trigger, jobs, shown, files),
        'mr_guard': dict(mr_guard) if mr_guard is not None else None,
    }


def with_broken(data: Mapping[str, Any], output: Any, failure: str | None, verdict: str) -> dict[str, Any]:
    """R35: the second call's input, the first's with the first decision and its verdict."""
    second = copy.deepcopy(dict(data))
    second['broken'] = {
        'decision': output if failure is None else {'failure': failure},
        'verdict': verdict,
        'instruction': f'Your decision broke a guard: {verdict}. Decide again.',
    }
    return second


# --- the cap (R31) ---


def _fits(data: Mapping[str, Any]) -> bool:
    return len(serialize(data)) <= INPUT_CAP


def _cut_strings(value: Any, limit: int) -> Any:
    if isinstance(value, str):
        return value[:limit]
    if isinstance(value, dict):
        return {k: _cut_strings(v, limit) for k, v in value.items()}
    if isinstance(value, list):
        return [_cut_strings(v, limit) for v in value]
    return value


def shrink(full: Mapping[str, Any]) -> tuple[dict[str, Any], str | None]:
    """R31: while the input is longer than the cap, each step to its end before the next, each noted in `shrunk`:
    the older jobs lose their result fields, oldest first; the messages are cut to 500 characters, oldest first; the
    earlier decisions go, oldest first; the newest result's strings are cut to 2,000; the task's spec to 20,000; the
    trigger's text to 2,000; the newest result's JSON as a whole to 20,000. Returns the input and, when it is still
    too long, the call's failure. A stored input `srt replay` shrinks again keeps the notes it has (clients R12)."""
    data: dict[str, Any] = copy.deepcopy(dict(full))
    if _fits(data):
        return data, None
    notes: list[str] = list(data.get('shrunk') or [])
    data['shrunk'] = notes
    history: list[dict[str, Any]] = data.get('history', [])

    def note(text: str) -> None:
        if text not in notes:
            notes.append(text)

    for job in history[:-1]:
        if 'result' in job:
            job.pop('result')
            note("the older jobs' result fields, oldest first")
            if _fits(data):
                return data, None
    for message in data.get('messages', []):
        if len(message.get('text') or '') > MESSAGE_CUT:
            message['text'] = message['text'][:MESSAGE_CUT]
            note(f'the messages, cut to their first {MESSAGE_CUT} characters, oldest first')
            if _fits(data):
                return data, None
    decisions = data.get('decisions', [])
    while decisions:
        decisions.pop(0)
        note('the earlier decisions, oldest first')
        if _fits(data):
            return data, None
    newest = history[-1] if history else None
    if newest is not None and newest.get('result') is not None:
        cut = _cut_strings(newest['result'], STRING_CUT)
        if cut != newest['result']:
            newest['result'] = cut
            note(f"the newest result's strings, cut to their first {STRING_CUT:,} characters")
            if _fits(data):
                return data, None
    task = data.get('task', {})
    if len(task.get('spec') or '') > SPEC_CUT:
        task['spec'] = task['spec'][:SPEC_CUT]
        note(f"the task's spec, cut to its first {SPEC_CUT:,} characters")
        if _fits(data):
            return data, None
    trigger = data.get('trigger', {})
    if len(trigger.get('text') or '') > TRIGGER_CUT:
        trigger['text'] = trigger['text'][:TRIGGER_CUT]
        note(f"the trigger's text, cut to its first {TRIGGER_CUT:,} characters")
        if _fits(data):
            return data, None
    if newest is not None and newest.get('result') is not None:
        newest['result'] = json.dumps(newest['result'], ensure_ascii=False)[:RESULT_CUT]
        note(f'the newest result, as JSON, cut to its first {RESULT_CUT:,} characters')
        if _fits(data):
            return data, None
    return data, TOO_LONG
