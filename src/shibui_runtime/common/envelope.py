"""Task envelope model and workflow definitions for the multi-stage pipeline."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from pydantic import BaseModel


@dataclass(frozen=True)
class WorkflowDef:
    """Registry entry describing a workflow's stages and client-facing metadata.

    Adding a new workflow = one entry in WORKFLOWS below. The TUI's
    `/workflow` command picks it up automatically via prefix match on the
    `name` field — no other code changes required.
    """

    name: str
    stages: tuple[str, ...]
    description: str = ''
    interactive: bool = False
    requires_repo: bool = False


WORKFLOWS: dict[str, WorkflowDef] = {
    'plan-implement-review': WorkflowDef(
        name='plan-implement-review',
        stages=('plan', 'implement', 'review'),
        description='Plan -> Implement -> Review with rework loop',
        requires_repo=True,
    ),
    'brainstorm-pipeline': WorkflowDef(
        name='brainstorm-pipeline',
        stages=('chat', 'plan', 'implement', 'review'),
        description='Conversational refinement, then plan/implement/review',
        interactive=True,
        requires_repo=True,
    ),
    'direct': WorkflowDef(
        name='direct',
        stages=('execute',),
        description='Single-pass execution',
    ),
    'twitter-pipeline': WorkflowDef(
        name='twitter-pipeline',
        stages=('post-tweet',),
        description='Post a tweet via the tweet-next skill',
        requires_repo=True,
    ),
    'ask': WorkflowDef(
        name='ask',
        stages=('ask',),
        description='Post-mortem Q&A on a completed session',
    ),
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
    user_reply: str | None = None
    results: dict[str, StageResult] = {}

    def next_stage(self) -> str | None:
        """Return the next stage name in the workflow, or None if at the end."""
        stages = WORKFLOWS[self.workflow].stages
        idx = stages.index(self.stage)
        if idx + 1 < len(stages):
            return stages[idx + 1]
        return None

    def prev_stage(self) -> str | None:
        """Return the previous stage name in the workflow, or None if at the start."""
        stages = WORKFLOWS[self.workflow].stages
        idx = stages.index(self.stage)
        if idx > 0:
            return stages[idx - 1]
        return None
