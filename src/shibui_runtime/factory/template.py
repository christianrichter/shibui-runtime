"""A task's job template (api D3, R4) and the job spec built from it (api R5, D3).

The template is the fields of a `ClaudeJob` a client chooses, without the IDs, the attempt and the session. The API
stores it with the task; the `job` playbook renders each of the task's jobs from it (playbooks R4).
"""

from __future__ import annotations

from datetime import datetime
from typing import Any
from uuid import UUID

from pydantic import BaseModel
from pydantic import ConfigDict
from pydantic import Field

from shibui_runtime.factory import contracts as c


class JobTemplate(BaseModel):
    """What a new task carries (api R4); each field means what it means in `ClaudeJob`. Other fields are ignored, as
    in the contracts' models, so that a task's stored template always reads; a new task's template is checked for
    unknown fields before it gets here (api D35, `checks.py`)."""

    model_config = ConfigDict(frozen=True, extra='ignore')

    repo: str = Field(pattern=c.NAME_PATTERN.pattern)
    ref: str = Field(default='master', pattern=c.REF_PATTERN.pattern)
    prompt: str
    result_schema: dict[str, Any]
    tools: c.ToolPolicy = c.ToolPolicy()
    model: str | None = None
    effort: c.Effort | None = None
    limits: c.Limits
    pool: str = c.DEFAULT_POOL


def job_spec(
    template: JobTemplate,
    *,
    job_id: UUID,
    task_id: UUID,
    session: c.SessionSpec,
    created_at: datetime,
    prompt: str | None = None,
    attempt: int = 1,
) -> c.ClaudeJob:
    """The job spec the API checks a template with (api R5): the template's fields, the IDs, the session, and the
    prompt (the template's unless given), as they stand; nothing is rendered."""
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
