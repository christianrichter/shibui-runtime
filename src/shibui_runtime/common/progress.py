"""Progress event model for pipeline stage notifications."""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel


class ProgressEvent(BaseModel):
    """Lightweight event published when a pipeline stage starts or completes."""

    correlation_id: str
    workflow: str
    stage: str
    event_type: str  # 'stage_started' | 'stage_completed'
    iteration: int
    timestamp: str  # ISO 8601
    data: dict[str, Any] = {}
