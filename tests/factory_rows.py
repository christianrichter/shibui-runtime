"""Rows, templates and a clock for the tests of the store, the orchestrator and the API (M2)."""

from __future__ import annotations

from datetime import UTC
from datetime import datetime
from datetime import timedelta
from typing import Any
from uuid import UUID
from uuid import uuid4

from shibui_runtime.factory.store import DecisionRow
from shibui_runtime.factory.store import JobRow
from shibui_runtime.factory.store import MessageRow
from shibui_runtime.factory.store import OutboxRow
from shibui_runtime.factory.store import ReceivedRow
from shibui_runtime.factory.store import TaskRow

T0 = datetime(2026, 11, 2, 9, 0, tzinfo=UTC)

TEMPLATE: dict[str, Any] = {
    'repo': 'runtime',
    'ref': 'master',
    'prompt': 'Read note.txt and report the code word.',
    'result_schema': {'type': 'object', 'properties': {'answer': {'type': 'string'}}, 'required': ['answer']},
    'tools': {'disallowed_tools': ['Edit', 'Write', 'NotebookEdit']},
    'model': 'haiku',
    'effort': 'medium',
    'limits': {'timeout_s': 1800, 'max_turns': 50},
    'pool': 'default',
}


class Clock:
    """A clock the tests move; each reading is a microsecond later, so rows created in turn have an order."""

    def __init__(self, start: datetime = T0) -> None:
        self.at = start

    def __call__(self) -> datetime:
        self.at += timedelta(microseconds=1)
        return self.at

    def advance(self, seconds: float) -> None:
        self.at += timedelta(seconds=seconds)


def task_row(at: datetime = T0, **fields: Any) -> TaskRow:
    values: dict[str, Any] = {
        'id': uuid4(),
        'repo': 'runtime',
        'ref': 'master',
        'playbook': 'job',
        'template': TEMPLATE,
        'state': 'running',
        'source': 'api',
        'created_at': at,
        'updated_at': at,
    }
    values.update(fields)
    return TaskRow.model_validate(values)


def job_row(task_id: UUID, at: datetime = T0, **fields: Any) -> JobRow:
    job_id = fields.pop('id', uuid4())
    session_id = fields.pop('session_id', uuid4())
    values: dict[str, Any] = {
        'id': job_id,
        'task_id': task_id,
        'state': 'queued',
        'spec': {'job_id': str(job_id), 'session': {'mode': 'new', 'session_id': str(session_id)}},
        'session_id': session_id,
        'created_at': at,
    }
    values.update(fields)
    return JobRow.model_validate(values)


def session_job(
    task_id: UUID, at: datetime, mode: str, session: UUID, source: UUID | None = None, **fields: Any
) -> JobRow:
    """A job whose spec's session is `mode`: `new` writes `session`; `resume` writes its `source` (`session` is that
    source); `fork` writes the copy `session` and continues `source`."""
    job_id = fields.pop('id', uuid4())
    spec_session: dict[str, Any] = {'mode': mode}
    if mode != 'resume':
        spec_session['session_id'] = str(session)
    if source is not None:
        spec_session['source_session_id'] = str(source)
    spec = {'job_id': str(job_id), 'session': spec_session}
    return job_row(task_id, at, id=job_id, session_id=session, spec=spec, **fields)


# orchestrator D30: playbooks I2 (task 8f5d10db), shape 1 to report: each job's template, the job whose session it
# resumes (its index; none for a new session), the total its `finished` reported, and its own cost (orchestrator R18)
I2_JOBS: tuple[tuple[str, int | None, float, float], ...] = (
    ('shape', None, 0.7318011999999999, 0.7318012),
    ('shape', 0, 0.8500584, 0.1182572),
    ('plan', None, 2.3433800000000002, 2.34338),
    ('plan', None, 1.7617234000000002, 1.7617234),
    ('implement', 3, 5.091244400000001, 3.329521),
    ('implement', 3, 5.64118, 0.5499356),
    ('review', None, 0.7939420000000001, 0.793942),
    ('fix', 5, 8.869294200000002, 3.2281142),
    ('review', None, 0.564038, 0.564038),
    ('fix', 7, 9.808921000000003, 0.9396268),
    ('report', None, 0.01261887, 0.01261887),
)
I2_RECORDED = 36.46820147  # what M3's code recorded for these jobs
I2_OWN = 14.37295827  # what they cost


def i2_rows(task_id: UUID, start: datetime, **fields: Any) -> list[JobRow]:
    """playbooks I2's jobs as rows of one task, created a second apart, each with its session: a new one, or its
    resumed job's (and so, down the chain, the session the first of them wrote)."""
    rows: list[JobRow] = []
    for i, (template, resumes, _, _) in enumerate(I2_JOBS):
        at = start + timedelta(seconds=i)
        if resumes is None:
            row = session_job(task_id, at, 'new', uuid4(), template=template, **fields)
        else:
            source = rows[resumes].session_id
            assert source is not None
            row = session_job(
                task_id, at, 'resume', source, source, template=template, resumes_job_id=rows[resumes].id, **fields
            )
        rows.append(row)
    return rows


def message_row(task_id: UUID, at: datetime = T0, **fields: Any) -> MessageRow:
    values: dict[str, Any] = {
        'id': uuid4(),
        'task_id': task_id,
        'kind': 'prompt',
        'text': 'hello',
        'source': 'api',
        'created_at': at,
    }
    values.update(fields)
    return MessageRow.model_validate(values)


def received_row(at: datetime = T0, **fields: Any) -> ReceivedRow:
    values: dict[str, Any] = {
        'id': uuid4(),
        'queue': 'factory.results',
        'type': 'heartbeat',
        'body': {},
        'received_at': at,
    }
    values.update(fields)
    return ReceivedRow.model_validate(values)


def outbox_row(task_id: UUID, at: datetime = T0, **fields: Any) -> OutboxRow:
    values: dict[str, Any] = {
        'command_id': uuid4(),
        'task_id': task_id,
        'type': 'task_created',
        'body': {},
        'created_at': at,
    }
    values.update(fields)
    return OutboxRow.model_validate(values)


def decision_row(task_id: UUID, at: datetime = T0, **fields: Any) -> DecisionRow:
    values: dict[str, Any] = {
        'id': uuid4(),
        'task_id': task_id,
        'trigger': {'received_id': str(uuid4())},
        'call': 1,
        'input': {'task': {'id': str(task_id)}},
        'playbook': 'test-flow',
        'playbook_version': 'a' * 64,
        'frame_version': 'b' * 64,
        'model': 'claude-haiku-5-5',
        'claude_version': '2.1.316',
        'verdict': 'ok',
        'created_at': at,
    }
    values.update(fields)
    return DecisionRow.model_validate(values)


def later(seconds: float, at: datetime = T0) -> datetime:
    return at + timedelta(seconds=seconds)
