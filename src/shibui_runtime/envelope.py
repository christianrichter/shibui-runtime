"""Task envelope model and workflow definitions for the multi-stage pipeline."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from pydantic import BaseModel


@dataclass(frozen=True)
class WorkflowDef:
    """Registry entry describing a workflow's stages and client-facing metadata.

    Adding a new workflow = one entry in WORKFLOWS below. The TUI's slash
    command dispatch, welcome text, and autocomplete all derive from these
    entries — no other code changes required.
    """

    name: str
    stages: tuple[str, ...]
    slash_command: str | None = None
    description: str = ''
    interactive: bool = False


WORKFLOWS: dict[str, WorkflowDef] = {
    'plan-implement-review': WorkflowDef(
        name='plan-implement-review',
        stages=('plan', 'implement', 'review'),
        slash_command='/pipeline',
        description='Plan -> Implement -> Review with rework loop',
    ),
    'brainstorm-pipeline': WorkflowDef(
        name='brainstorm-pipeline',
        stages=('chat', 'plan', 'implement', 'review'),
        slash_command='/brainstorm',
        description='Conversational refinement, then plan/implement/review',
        interactive=True,
    ),
    'direct': WorkflowDef(
        name='direct',
        stages=('execute',),
        slash_command='/run',
        description='Single-pass execution',
    ),
    'twitter-pipeline': WorkflowDef(
        name='twitter-pipeline',
        stages=('post-tweet',),
        slash_command='/tweet',
        description='Post a tweet via the tweet-next skill',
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
