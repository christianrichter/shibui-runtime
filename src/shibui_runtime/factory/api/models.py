"""The API's request and response models (FastAPI serves them at /openapi.json)."""

from __future__ import annotations

from datetime import datetime
from typing import Any
from typing import Literal
from uuid import UUID

from pydantic import BaseModel
from pydantic import ConfigDict
from pydantic import Field

from shibui_runtime.factory.contracts import JobState
from shibui_runtime.factory.contracts import TaskState
from shibui_runtime.factory.store import DecisionRow
from shibui_runtime.factory.store import JobRow
from shibui_runtime.factory.store import MessageRow
from shibui_runtime.factory.store import TaskRow

Source = Literal['tui', 'web', 'linear', 'api']  # R4, linear R40: the contracts' sources
# R4: the fields of a job template (D3) beyond the repo, the ref and the prompt; only a `task_template` playbook takes
# them
TEMPLATE_FIELDS = ('result_schema', 'tools', 'model', 'effort', 'limits', 'pool')


class NewTask(BaseModel):
    """api R4 (D14): a playbook (the API's default when none is named), where the task came from, the repo, the ref
    and the prompt; for a playbook with `task_template`, the rest of a job template (D3), which the template's model
    validates. Other fields are ignored, as in the contracts' models, so that a job spec of M1 serves as a template
    (D11). M4 (linear R40, D13): an optional Linear issue, for every playbook, stored on the task (R5's 422 for one
    that doesn't match)."""

    model_config = ConfigDict(extra='ignore')

    playbook: str | None = None
    source: Source = 'api'
    linear_issue: str | None = Field(default=None, pattern=r'^[A-Z][A-Z0-9]*-[0-9]+$')
    repo: str = Field(pattern=r'^[a-z0-9][a-z0-9-]*$')
    ref: str = Field(default='master', pattern=r'^[^-\s]\S*$')
    prompt: str
    result_schema: Any = None
    tools: Any = None
    model: Any = None
    effort: Any = None
    limits: Any = None
    pool: Any = None

    def template_fields(self) -> list[str]:
        """The template's fields the request gives."""
        return [name for name in TEMPLATE_FIELDS if getattr(self, name) is not None]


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
    """api R7; M3: its playbook; M4: its Linear issue, null without one (linear R40)."""

    id: UUID
    repo: str
    ref: str
    playbook: str
    linear_issue: str | None = None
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
    it reported (none after a setup failure). M3: its template and the decision's `params`."""

    id: UUID
    kind: str
    template: str | None
    params: dict[str, Any]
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
    """api R8; M3: when the orchestrator took it (store R19) and the job it approves, or a question asks to
    approve."""

    id: UUID
    kind: str
    text: str
    approved: bool | None
    source: str
    job_id: UUID | None
    refused: bool
    created_at: datetime
    taken_at: datetime | None
    approves_job_id: UUID | None

    @classmethod
    def of(cls, message: MessageRow) -> MessageView:
        return cls.model_validate(message.model_dump(exclude={'task_id'}))


class DecisionView(BaseModel):
    """api R8 (M3): a router call (store R17), without its input and output; `template` is the one a `start_job`
    named, `job_id` or `message_id` the job or the question it led to."""

    id: UUID
    trigger: dict[str, Any]
    call: int
    action: str | None
    template: str | None
    reason: str | None
    verdict: str
    job_id: UUID | None
    message_id: UUID | None
    playbook: str
    model: str
    claude_version: str
    cost_usd: float | None
    duration_s: float | None
    created_at: datetime

    @classmethod
    def of(cls, row: DecisionRow) -> DecisionView:
        template = (row.output or {}).get('template') if row.action == 'start_job' else None
        return cls.model_validate(row.model_dump() | {'template': template if isinstance(template, str) else None})


class DecisionDetail(DecisionView):
    """api R23: a decision with its input and its output or failure, for `srt replay` (clients R12)."""

    input: dict[str, Any]
    output: dict[str, Any] | None
    failure: str | None
    playbook_version: str
    frame_version: str

    @classmethod
    def of(cls, row: DecisionRow) -> DecisionDetail:
        view = DecisionView.of(row)
        return cls.model_validate(row.model_dump() | {'template': view.template})


class TaskDetail(TaskSummary):
    """api R8: the task's timeline; M3: its spec, its pinned workspace, and the decisions."""

    template: dict[str, Any] | None
    spec: str | None
    workspace: dict[str, Any] | None
    jobs: list[JobView]
    messages: list[MessageView]
    decisions: list[DecisionView]


class QueueView(BaseModel):
    name: str
    exists: bool
    messages_ready: int
    messages_unacknowledged: int
    consumers: int


class Queues(BaseModel):
    queues: list[QueueView]
