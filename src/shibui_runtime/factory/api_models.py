"""The API's request and response models (docs/specs/api.md; FastAPI serves them at /openapi.json). The Linear adapter
reads the API's answers with them (linear R16 to R23, R28 to R34). They depend on the contracts alone; the API builds
them from the store's rows (`api/app.py`)."""

from __future__ import annotations

import binascii
from datetime import datetime
from typing import Annotated
from typing import Any
from uuid import UUID

from pydantic import AfterValidator
from pydantic import BaseModel
from pydantic import BeforeValidator
from pydantic import ConfigDict
from pydantic import Field

from shibui_runtime.factory.contracts import MAX_INPUT_BYTES
from shibui_runtime.factory.contracts import NAME_PATTERN
from shibui_runtime.factory.contracts import REF_PATTERN
from shibui_runtime.factory.contracts import InputName
from shibui_runtime.factory.contracts import JobState
from shibui_runtime.factory.contracts import Source
from shibui_runtime.factory.contracts import TaskState

# R4: the fields of a job template (D3) beyond the repo, the ref and the prompt; only a `task_template` playbook takes
# them
TEMPLATE_FIELDS = ('result_schema', 'tools', 'model', 'effort', 'limits', 'pool')
MAX_REQUEST_FILES = 20  # inputs D7: a request's files, at most 20 ...
MAX_REQUEST_FILE_BYTES = 20 * 1024 * 1024  # ... and at most 20 MiB in all


def _base64(value: Any) -> Any:
    """inputs R1, R4: RFC 4648's base64, its standard alphabet, padded, and nothing else."""
    if not isinstance(value, str):
        raise ValueError('content is not a base64 string')
    try:
        return binascii.a2b_base64(value, strict_mode=True)
    except ValueError as e:  # binascii.Error, or a character that isn't ASCII
        raise ValueError(f'content is not base64 (RFC 4648, the standard alphabet, padded): {e}') from None


class NewFile(BaseModel):
    """inputs R1, R4: a file attached to a new task or a reply, its name and its bytes in base64."""

    model_config = ConfigDict(extra='forbid')
    name: InputName
    content: Annotated[bytes, BeforeValidator(_base64), Field(max_length=MAX_INPUT_BYTES)]


def _request_files(files: list[NewFile]) -> list[NewFile]:
    """inputs R4: a request's files at most 20 MiB in all, and no name twice."""
    if sum(len(f.content) for f in files) > MAX_REQUEST_FILE_BYTES:
        raise ValueError('the files are above 20 MiB in all')
    names = [f.name for f in files]
    twice = next((name for i, name in enumerate(names) if name in names[:i]), None)
    if twice is not None:
        raise ValueError(f'the name {twice!r} is given twice')
    return files


# inputs R1, R4: a request's files, refused by the request's model, so before R25's lookup and R12's 404
Files = Annotated[list[NewFile], Field(max_length=MAX_REQUEST_FILES), AfterValidator(_request_files)]


class NewTask(BaseModel):
    """api R4 (D14): a playbook (the API's default when none is named), where the task came from, the repo, the ref
    and the prompt; for a playbook with `task_template`, the rest of a job template (D3), which the template's model
    validates. Other fields are ignored, as in the contracts' models, so that a job spec of M1 serves as a template
    (D11). M4 (linear R40, D13): an optional Linear issue, for every playbook, stored on the task (R5's 422 for one
    that doesn't match). R25 (D19): an optional `request_id`, the new task's own ID, which makes the request
    repeatable. inputs R1: optional `files`, for every playbook, which are no field of a job template."""

    model_config = ConfigDict(extra='ignore')

    request_id: UUID | None = None
    files: Files = []
    playbook: str | None = None
    source: Source = 'api'
    linear_issue: str | None = Field(default=None, pattern=r'^[A-Z][A-Z0-9]*-[0-9]+$')
    repo: str = Field(pattern=NAME_PATTERN.pattern)
    ref: str = Field(default='master', pattern=REF_PATTERN.pattern)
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
    """api R9: a reply; R25 (D19): `request_id`, the new message's own ID, as for the two below; inputs R1: optional
    `files`, which the two below don't take."""

    model_config = ConfigDict(extra='forbid')
    text: str
    source: Source = 'api'
    request_id: UUID | None = None
    files: Files = []


class NewApproval(BaseModel):
    """api R10."""

    model_config = ConfigDict(extra='forbid')
    approved: bool
    text: str = ''
    source: Source = 'api'
    request_id: UUID | None = None


class NewCancel(BaseModel):
    """api R11."""

    model_config = ConfigDict(extra='forbid')
    reason: str | None = None
    source: Source = 'api'
    request_id: UUID | None = None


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


class InputView(BaseModel):
    """inputs R7: a file attached to a message."""

    name: str
    bytes: int
    sha256: str


class MessageView(BaseModel):
    """api R8; M3: when the orchestrator took it (store R19) and the job it approves, or a question asks to
    approve; the files attached to it, by name (inputs R7)."""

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
    inputs: list[InputView] = []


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


class DecisionDetail(DecisionView):
    """api R23: a decision with its input and its output or failure, for `srt replay` (clients R12)."""

    input: dict[str, Any]
    output: dict[str, Any] | None
    failure: str | None
    playbook_version: str
    frame_version: str


class TaskDetail(TaskSummary):
    """api R8: the task's timeline; M3: its spec and the decisions."""

    template: dict[str, Any] | None
    spec: str | None
    jobs: list[JobView]
    messages: list[MessageView]
    decisions: list[DecisionView]


class SessionFile(BaseModel):
    """api R26: a file of a session, its path relative to the directory `claude -r` reads, and its size in bytes."""

    path: str
    bytes: int


class QueueView(BaseModel):
    name: str
    exists: bool
    messages_ready: int
    messages_unacknowledged: int
    consumers: int


class Queues(BaseModel):
    queues: list[QueueView]
