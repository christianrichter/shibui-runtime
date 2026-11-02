"""A task's job template (api D3, R4) and the job spec rendered from it (orchestrator D2, R7, R8).

The template is the fields of a `ClaudeJob` a client chooses, without the IDs, the attempt and the session. The API
stores it with the task; the orchestrator renders each of the task's jobs from it. M3 replaces it with a playbook.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any
from typing import Literal
from uuid import UUID

from pydantic import BaseModel
from pydantic import ConfigDict
from pydantic import Field

from shibui_runtime.factory import contracts as c


class JobTemplate(BaseModel):
    """What a new task carries (api R4); each field means what it means in `ClaudeJob`. Other fields are ignored, as
    in the contracts' models, so that a job spec of M1 serves as a template (orchestrator I1)."""

    model_config = ConfigDict(frozen=True, extra='ignore')

    repo: str = Field(pattern=r'^[a-z0-9][a-z0-9-]*$')
    ref: str = Field(default='master', pattern=r'^[^-\s]\S*$')
    prompt: str
    result_schema: dict[str, Any]
    tools: c.ToolPolicy = c.ToolPolicy()
    model: str | None = None
    effort: Literal['low', 'medium', 'high', 'xhigh', 'max'] | None = None
    limits: c.Limits
    pool: str = c.DEFAULT_POOL


def render_job(
    template: JobTemplate,
    *,
    job_id: UUID,
    task_id: UUID,
    session: c.SessionSpec,
    created_at: datetime,
    prompt: str | None = None,
    attempt: int = 1,
) -> c.ClaudeJob:
    """The job spec: the template's fields, the IDs, the session, and the prompt (the template's unless given)."""
    fields = template.model_dump(mode='json', exclude={'prompt'})
    return c.ClaudeJob.model_validate(
        {
            **fields,
            'job_id': job_id,
            'task_id': task_id,
            'attempt': attempt,
            'session': session,
            'prompt': template.prompt if prompt is None else prompt,
            'created_at': created_at,
        }
    )
