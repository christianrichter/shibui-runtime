"""The API's request and response models (FastAPI serves them at /openapi.json)."""

from __future__ import annotations

from datetime import datetime
from typing import Any
from typing import Literal
from uuid import UUID

from pydantic import BaseModel
from pydantic import ConfigDict

from shibui_runtime.factory.contracts import JobState
from shibui_runtime.factory.contracts import TaskState
from shibui_runtime.factory.store import JobRow
from shibui_runtime.factory.store import MessageRow
from shibui_runtime.factory.store import TaskRow
from shibui_runtime.factory.template import JobTemplate

Source = Literal['tui', 'web', 'api']


class NewTask(JobTemplate):
    """api R4: a job template (D3) and where it came from."""

    source: Source = 'api'


class NewMessage(BaseModel):
    """api R9: a reply."""

    model_config = ConfigDict(extra='forbid')
    text: str
    source: Source = 'api'


class NewApproval(BaseModel):
    """api R10."""

    model_config = ConfigDict(extra='forbid')
    approved: bool
    text: str = ''
    source: Source = 'api'


class NewCancel(BaseModel):
    """api R11."""

    model_config = ConfigDict(extra='forbid')
    reason: str | None = None
    source: Source = 'api'


class Created(BaseModel):
    id: UUID


class LatestJob(BaseModel):
    id: UUID
    state: JobState
    attempt: int


class TaskSummary(BaseModel):
    """api R7."""

    id: UUID
    repo: str
    ref: str
    state: TaskState
    phase: str | None
    question: str | None
    cost_usd: float
    status_seq: int
    source: str
    created_at: datetime
    updated_at: datetime
    ended_at: datetime | None
    latest_job: LatestJob | None

    @classmethod
    def of(cls, task: TaskRow, latest: JobRow | None) -> TaskSummary:
        return cls(
            **task.model_dump(exclude={'template'}),
            latest_job=LatestJob(id=latest.id, state=latest.state, attempt=latest.attempt) if latest else None,
        )


class JobView(BaseModel):
    """api R8: a job of the timeline; `session_id` is the session its spec writes to, `reported_session_id` the one
    it reported (none after a setup failure)."""

    id: UUID
    kind: str
    template: str | None
    state: JobState
    attempt: int
    session_id: UUID | None
    reported_session_id: UUID | None
    resumes_job_id: UUID | None
    worker: str | None
    claude_version: str | None
    heartbeat_s: int | None
    created_at: datetime
    published_at: datetime | None
    started_at: datetime | None
    ended_at: datetime | None
    lease_until: datetime | None
    last_heartbeat_at: datetime | None
    result: dict[str, Any] | None
    failure_reason: str | None
    failure_detail: str | None
    cost_usd: float | None
    num_turns: int | None
    duration_s: float | None
    artifact_keys: list[str]
    warnings: list[str]
    second_worker: str | None
    second_run_ended: bool

    @classmethod
    def of(cls, job: JobRow) -> JobView:
        return cls.model_validate(job.model_dump(exclude={'spec'}))


class MessageView(BaseModel):
    id: UUID
    kind: str
    text: str
    approved: bool | None
    source: str
    job_id: UUID | None
    refused: bool
    created_at: datetime

    @classmethod
    def of(cls, message: MessageRow) -> MessageView:
        return cls.model_validate(message.model_dump(exclude={'task_id'}))


class TaskDetail(TaskSummary):
    """api R8: the task's timeline."""

    template: dict[str, Any] | None
    jobs: list[JobView]
    messages: list[MessageView]


class QueueView(BaseModel):
    name: str
    exists: bool
    messages_ready: int
    messages_unacknowledged: int
    consumers: int


class Queues(BaseModel):
    queues: list[QueueView]
