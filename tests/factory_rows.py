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
        'trigger': {'kind': 'reply', 'received_id': str(uuid4()), 'message_id': str(uuid4())},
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
