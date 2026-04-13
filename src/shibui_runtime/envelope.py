"""Task envelope model and workflow definitions for the multi-stage pipeline."""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel

# Workflow definitions — adding a new workflow is just a new entry here.
# Each value is an ordered list of stage names. The pipeline worker uses
# this to determine which queue to route to next.
WORKFLOWS: dict[str, list[str]] = {
    'plan-implement-review': ['plan', 'implement', 'review'],
    'brainstorm-pipeline': ['chat', 'plan', 'implement', 'review'],
    'direct': ['execute'],
    'twitter-pipeline': ['post-tweet'],
}


class StageResult(BaseModel):
    """Result from a single pipeline stage. Fields vary by stage type."""

    stage: str
    data: dict[str, Any] = {}
    session_id: str | None = None


class TaskEnvelope(BaseModel):
    """Evolving work envelope that accumulates context as it flows through stages."""

    correlation_id: str
    workflow: str = 'plan-implement-review'
    stage: str
    iteration: int = 1
    max_iterations: int = 3
    original_prompt: str
    repo: str | None = None
    session_id: str | None = None
    results: dict[str, StageResult] = {}

    def next_stage(self) -> str | None:
        """Return the next stage name in the workflow, or None if at the end."""
        stages = WORKFLOWS[self.workflow]
        idx = stages.index(self.stage)
        if idx + 1 < len(stages):
            return stages[idx + 1]
        return None

    def prev_stage(self) -> str | None:
        """Return the previous stage name in the workflow, or None if at the start."""
        stages = WORKFLOWS[self.workflow]
        idx = stages.index(self.stage)
        if idx > 0:
            return stages[idx - 1]
        return None
