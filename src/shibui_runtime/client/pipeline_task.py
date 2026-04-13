"""Pipeline task model and state persistence for the TUI."""

from __future__ import annotations

import json
import logging
import os
from dataclasses import dataclass
from dataclasses import field
from datetime import UTC
from datetime import datetime
from typing import Any

from shibui_runtime.common.envelope import StageResult
from shibui_runtime.common.envelope import TaskEnvelope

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

    def display_results(self) -> dict[str, dict[str, Any]]:
        """Unified view of stage outputs for UI display.

        Starts with progress-event snippets (partial, from in-flight stages),
        then overlays authoritative `envelope.results[*].data` — the envelope wins.
        """
        merged: dict[str, dict[str, Any]] = dict(self.progress_snippets)
        for stage, sr in self.envelope.results.items():
            merged[stage] = sr.data
        return merged


def save_pipeline_state(path: str, tasks: dict[str, PipelineTask]) -> None:
    """Persist pipeline tasks to a JSON file."""
    data = {}
    for tid, t in tasks.items():
        data[tid] = {
            'envelope': t.envelope.model_dump(mode='json'),
            'status': t.status,
            'awaiting_input': t.awaiting_input,
            'chat_history': t.chat_history,
            'progress_snippets': t.progress_snippets,
            'created_at': t.created_at,
            'completed_at': t.completed_at,
            'error': t.error,
        }
    try:
        with open(path, 'w') as f:
            json.dump(data, f, indent=2)
    except OSError as e:
        log.warning('failed to save pipeline state: %s', e)


def load_pipeline_state(path: str) -> dict[str, PipelineTask]:
    """Load pipeline tasks from a JSON file.

    Old-format files (missing the top-level `envelope` key on entries) are
    discarded wholesale — the refactor that introduced the envelope wrapper
    intentionally dropped migration support.
    """
    if not os.path.exists(path):
        return {}
    try:
        with open(path) as f:
            data = json.load(f)
    except (OSError, json.JSONDecodeError) as e:
        log.warning('failed to load pipeline state: %s', e)
        return {}

    if not isinstance(data, dict) or not data:
        return {}

    first = next(iter(data.values()))
    if not isinstance(first, dict) or 'envelope' not in first:
        log.warning('pipeline state file is in old format; discarding %d entries', len(data))
        return {}

    tasks: dict[str, PipelineTask] = {}
    for tid, d in data.items():
        try:
            envelope = TaskEnvelope.model_validate(d['envelope'])
        except Exception as e:
            log.warning('failed to parse envelope for task %s: %s', tid, e)
            continue
        tasks[tid] = PipelineTask(
            envelope=envelope,
            status=d.get('status', 'pending'),
            awaiting_input=d.get('awaiting_input', False),
            chat_history=d.get('chat_history', []),
            progress_snippets=d.get('progress_snippets', {}),
            created_at=d.get('created_at', ''),
            completed_at=d.get('completed_at'),
            error=d.get('error'),
        )
    return tasks
