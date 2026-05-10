"""Pipeline task model and DB state reconstruction for the TUI."""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass
from dataclasses import field
from datetime import UTC
from datetime import datetime
from typing import Any

from shibui_runtime.common.envelope import StageResult
from shibui_runtime.common.envelope import TaskEnvelope

# asyncpg.Record duck-typed as a Mapping for the helper below
_Row = Any

log = logging.getLogger(__name__)


@dataclass
class PipelineTask:
    """TUI-local tracking for a pipeline task.

    Wraps the authoritative `TaskEnvelope` the TUI last received for this task
    plus display-only state. Pipeline-mirrored fields are exposed as read-only
    properties that delegate to the stored envelope; writes go through
    `task.envelope.<field> = ...`.
    """

    envelope: TaskEnvelope
    status: str = 'pending'  # pending | running | complete | failed
    awaiting_input: bool = False
    chat_history: list[dict[str, str]] = field(default_factory=list)
    progress_snippets: dict[str, dict[str, Any]] = field(default_factory=dict)
    created_at: str = field(default_factory=lambda: datetime.now(UTC).isoformat())
    completed_at: str | None = None
    error: str | None = None

    @property
    def task_id(self) -> str:
        return self.envelope.correlation_id

    @property
    def workflow(self) -> str:
        return self.envelope.workflow

    @property
    def current_stage(self) -> str:
        return self.envelope.stage

    @property
    def iteration(self) -> int:
        return self.envelope.iteration

    @property
    def original_prompt(self) -> str:
        return self.envelope.original_prompt

    @property
    def repo(self) -> str | None:
        return self.envelope.repo

    @property
    def session_id(self) -> str | None:
        return self.envelope.session_id

    @property
    def results(self) -> dict[str, StageResult]:
        return self.envelope.results

    @property
    def tags(self) -> list[str]:
        return self.envelope.tags

    def display_results(self) -> dict[str, dict[str, Any]]:
        """Unified view of stage outputs for UI display.

        Starts with progress-event snippets (partial, from in-flight stages),
        then overlays authoritative `envelope.results[*].data` — the envelope wins.
        """
        merged: dict[str, dict[str, Any]] = dict(self.progress_snippets)
        for stage, sr in self.envelope.results.items():
            merged[stage] = sr.data
        return merged


def row_to_pipeline_task(row: _Row) -> PipelineTask:
    """Reconstruct a PipelineTask from a DB row."""
    envelope = TaskEnvelope.model_validate(json.loads(row['envelope_json']))
    chat_history = json.loads(row['chat_history']) if isinstance(row['chat_history'], str) else row['chat_history']
    return PipelineTask(
        envelope=envelope,
        status=row['status'],
        awaiting_input=row['awaiting_input'],
        chat_history=chat_history,
        created_at=row['created_at'].isoformat() if hasattr(row['created_at'], 'isoformat') else str(row['created_at']),
        completed_at=row['completed_at'].isoformat() if row['completed_at'] else None,
        error=row['error'],
    )
