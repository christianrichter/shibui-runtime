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

log = logging.getLogger(__name__)


@dataclass
class PipelineTask:
    """Local tracking state for a pipeline task in the TUI."""

    task_id: str
    workflow: str
    original_prompt: str
    current_stage: str
    repo: str | None = None
    iteration: int = 1
    status: str = 'pending'  # pending | running | complete | failed
    created_at: str = field(default_factory=lambda: datetime.now(UTC).isoformat())
    completed_at: str | None = None
    results: dict[str, dict[str, Any]] = field(default_factory=dict)
    error: str | None = None
    session_id: str | None = None
    chat_history: list[dict[str, str]] = field(default_factory=list)
    awaiting_input: bool = False


def save_pipeline_state(path: str, tasks: dict[str, PipelineTask]) -> None:
    """Persist pipeline tasks to a JSON file."""
    data = {}
    for tid, t in tasks.items():
        data[tid] = {
            'task_id': t.task_id,
            'workflow': t.workflow,
            'original_prompt': t.original_prompt,
            'current_stage': t.current_stage,
            'repo': t.repo,
            'iteration': t.iteration,
            'status': t.status,
            'created_at': t.created_at,
            'completed_at': t.completed_at,
            'results': t.results,
            'error': t.error,
            'session_id': t.session_id,
            'chat_history': t.chat_history,
            'awaiting_input': t.awaiting_input,
        }
    try:
        with open(path, 'w') as f:
            json.dump(data, f, indent=2)
    except OSError as e:
        log.warning('failed to save pipeline state: %s', e)


def load_pipeline_state(path: str) -> dict[str, PipelineTask]:
    """Load pipeline tasks from a JSON file."""
    if not os.path.exists(path):
        return {}
    try:
        with open(path) as f:
            data = json.load(f)
    except (OSError, json.JSONDecodeError) as e:
        log.warning('failed to load pipeline state: %s', e)
        return {}
    tasks: dict[str, PipelineTask] = {}
    for tid, d in data.items():
        tasks[tid] = PipelineTask(
            task_id=d['task_id'],
            workflow=d['workflow'],
            original_prompt=d['original_prompt'],
            current_stage=d['current_stage'],
            repo=d.get('repo'),
            iteration=d.get('iteration', 1),
            status=d.get('status', 'pending'),
            created_at=d.get('created_at', ''),
            completed_at=d.get('completed_at'),
            results=d.get('results', {}),
            error=d.get('error'),
            session_id=d.get('session_id'),
            chat_history=d.get('chat_history', []),
            awaiting_input=d.get('awaiting_input', False),
        )
    return tasks
