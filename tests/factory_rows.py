"""Rows for the tests of the store, the orchestrator and the API (M2), beside the package's own, a task's, a job's and
a message's, with the templates and the clock (`shibui_runtime.factory.testing`, playbooks R19)."""

from __future__ import annotations

from datetime import datetime
from datetime import timedelta
from typing import Any
from uuid import UUID
from uuid import uuid4

from shibui_runtime.factory.store import DecisionRow
from shibui_runtime.factory.testing import T0


def decision_row(task_id: UUID, at: datetime = T0, **fields: Any) -> DecisionRow:
    values: dict[str, Any] = {
        'id': uuid4(),
        'task_id': task_id,
        'trigger': {'kind': 'reply', 'message_id': str(uuid4())},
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
