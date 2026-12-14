"""The store's rows and its interface, shared by the Postgres store and the in-memory one (store A3).

The tables' one home is `migrations/`; the rows here hold the same columns. Who writes what: store R13 (the API, which
also writes a message's inputs, inputs R8) and R14 (the orchestrator).
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from contextlib import AbstractAsyncContextManager
from datetime import datetime
from typing import Any
from typing import Literal
from typing import Protocol
from uuid import UUID

from pydantic import BaseModel
from pydantic import ConfigDict
from pydantic import SerializerFunctionWrapHandler
from pydantic import model_serializer

from shibui_runtime.factory.contracts import JobState
from shibui_runtime.factory.contracts import TaskState

Effect = Literal['applied', 'stale_attempt', 'after_end', 'unknown', 'refused']  # store R9
MessageKind = Literal['prompt', 'reply', 'approval', 'cancel', 'question']  # store R8

ACTIVE_JOB_STATES: tuple[JobState, ...] = ('queued', 'running')

_PREFIX = re.compile(r'^[0-9a-f-]{1,36}$')


class StoreUnavailableError(Exception):
    """The database is unreachable, going away or out of resources (orchestrator D9): the work is tried again."""


class InputNameTakenError(ValueError):
    """inputs R8, D5: the task holds an input of that name already (the `inputs` table's key), in both stores."""


class _Row(BaseModel):
    model_config = ConfigDict(extra='ignore', validate_assignment=False)


TriggerKind = Literal['reply', 'approval', 'rejection', 'result', 'lost']


class Trigger(BaseModel):
    """R18 (orchestrator R8, R9, R15, R16, R19, R30, R44, R50): a decision's trigger: a reply, an approval or a
    rejection names the received command and its message, or, for a run's message (orchestrator R50), which no command
    brought, its message alone; a result the received message, its job and the attempt, or, when a `FactoryJob`'s
    report ended the job, its job and the attempt alone; a loss the job and its attempt."""

    model_config = ConfigDict(extra='ignore', frozen=True)

    kind: TriggerKind
    received_id: UUID | None = None
    message_id: UUID | None = None
    job_id: UUID | None = None
    attempt: int | None = None

    @model_serializer(mode='wrap')
    def _stored(self, handler: SerializerFunctionWrapHandler) -> dict[str, Any]:
        """R26: as JSON holds it, in both dump modes: the IDs as text, and no key for a field it doesn't name."""
        data: dict[str, Any] = handler(self)
        return {k: str(v) if isinstance(v, UUID) else v for k, v in data.items() if v is not None}


class TaskRow(_Row):
    """store R6; from M3 (R18) its playbook, its spec and the decision due; from 0004 (R21) its
    Linear issue, which the API writes with the task and nothing changes afterwards; from 0006 (R24) its stint's start
    and cost base (orchestrator R41); from 0013 (R35) its run's uid, written with the task and never changed."""

    id: UUID
    repo: str
    ref: str
    playbook: str
    template: dict[str, Any] | None = None
    spec: str | None = None
    decision_due_at: datetime | None = None
    decision_trigger: Trigger | None = None
    state: TaskState
    phase: str | None = None
    question: str | None = None
    status_seq: int = 0
    cost_usd: float = 0.0
    source: str
    linear_issue: str | None = None  # R21, linear R39
    stint_started_at: datetime | None = None  # R24: empty in the first stint
    stint_base_cost_usd: float = 0.0  # R24: the task's cost when its stint started
    run_uid: UUID | None = None  # R35: its `PlaybookRun`'s uid; none for a task without a run
    created_at: datetime
    updated_at: datetime
    ended_at: datetime | None = None

    @property
    def stint_cost_usd(self) -> float:
        """orchestrator R41: the stint's cost, the task's less its base."""
        return self.cost_usd - self.stint_base_cost_usd


class JobRow(_Row):
    """store R7. `session_id` is the session the spec writes to; `reported_session_id` the one the job reported.
    `cost_usd` is the job's own cost; `session_cost_usd` the running total its final message reported (store D8,
    orchestrator R18)."""

    id: UUID
    task_id: UUID
    kind: str = 'claude'
    template: str | None = None
    state: JobState
    attempt: int = 1
    spec: dict[str, Any]
    session_id: UUID | None = None
    resumes_job_id: UUID | None = None
    reported_session_id: UUID | None = None
    created_at: datetime
    published_at: datetime | None = None
    started_at: datetime | None = None
    ended_at: datetime | None = None
    worker: str | None = None
    claude_version: str | None = None
    result: dict[str, Any] | None = None
    failure_reason: str | None = None
    failure_detail: str | None = None
    cost_usd: float | None = None
    session_cost_usd: float | None = None
    num_turns: int | None = None
    duration_s: float | None = None
    artifact_keys: list[str] = []
    warnings: list[str] = []
    second_worker: str | None = None  # R33: the worker of a second `started` of the attempt, before M8's cleanup
    params: dict[str, Any] = {}  # R19: the decision's parameters


class MessageRow(_Row):
    """store R8."""

    id: UUID
    task_id: UUID
    kind: MessageKind
    text: str
    approved: bool | None = None
    source: str
    job_id: UUID | None = None
    refused: bool = False
    created_at: datetime
    taken_at: datetime | None = None  # R19: when the orchestrator took it as a decision's trigger
    approves_job_id: UUID | None = None  # R19: the job a question asks to approve, and its answer approves


class DecisionRow(_Row):
    """store R17: one router call (orchestrator R26). `trigger` names the received message, the reply or approval, or
    the lost job and its attempt; `input` is the call's input as built (orchestrator R31), so it can be rendered
    again."""

    id: UUID
    task_id: UUID
    trigger: Trigger
    call: Literal[1, 2]  # R17: the call's number, 1 or 2 (0002's CHECK)
    input: dict[str, Any]
    playbook: str
    playbook_version: str
    frame_version: str
    model: str
    claude_version: str
    output: dict[str, Any] | None = None
    failure: str | None = None
    action: str | None = None
    reason: str | None = None
    verdict: str
    job_id: UUID | None = None
    message_id: UUID | None = None
    cost_usd: float | None = None
    duration_s: float | None = None
    created_at: datetime


class InputRow(_Row):
    """inputs R8 (store R31): a file attached to a task with one of its messages, its S3 key `input_key`'s."""

    task_id: UUID
    message_id: UUID
    name: str
    key: str
    sha256: str
    bytes: int
    created_at: datetime


class StatusEventRow(_Row):
    """R34 (orchestrator R54): a task's status event, a `TaskStatus` or a `JobStatus` as JSON, by its `seq`."""

    task_id: UUID
    seq: int
    event: dict[str, Any]
    created_at: datetime


class ReceivedRow(_Row):
    """store R9: a command or result message the orchestrator took, by its ID."""

    id: UUID
    queue: str
    type: str
    task_id: UUID | None = None
    job_id: UUID | None = None
    attempt: int | None = None
    body: dict[str, Any]
    effect: Effect = 'applied'
    received_at: datetime


class OutboxRow(_Row):
    """store R10."""

    command_id: UUID
    task_id: UUID
    type: str
    body: dict[str, Any]
    created_at: datetime
    published_at: datetime | None = None


def busy(jobs: Sequence[JobRow]) -> bool:
    """A job of the task is `queued` or `running` (orchestrator R8, R9, R38; api R9, R10)."""
    return any(j.state in ACTIVE_JOB_STATES for j in jobs)


def newest_question(messages: Sequence[MessageRow]) -> MessageRow | None:
    """The `question` message a task waits on, its newest (orchestrator R9); `messages` oldest first."""
    return next((m for m in reversed(messages) if m.kind == 'question'), None)


TASK_COLUMNS = frozenset(TaskRow.model_fields)
TASK_UPDATABLE = TASK_COLUMNS - {'linear_issue', 'run_uid'}  # R21, R35: written with the task, never changed
JOB_COLUMNS = frozenset(JobRow.model_fields)
MESSAGE_COLUMNS = frozenset(MessageRow.model_fields)
DECISION_COLUMNS = frozenset(DecisionRow.model_fields)


def scrub(value: Any) -> Any:
    """store R12a: every NUL in a text, a JSON value or a JSON key becomes U+FFFD before it is written."""
    if isinstance(value, str):
        return value.replace('\x00', '�')
    if isinstance(value, dict):
        return {scrub(k): scrub(v) for k, v in value.items()}
    if isinstance(value, list | tuple):
        return [scrub(v) for v in value]
    return value


def check_prefix(prefix: str) -> str:
    """store D2: a prefix of a UUID's text, lower case; anything else matches nothing a LIKE could widen."""
    prefix = prefix.lower()
    if not _PREFIX.match(prefix):
        raise ValueError(f'not an ID prefix: {prefix!r}')
    return prefix


def check_columns(columns: frozenset[str], fields: dict[str, Any]) -> None:
    """An update sets only the columns its table's update takes (R21, R35: never a task's `linear_issue` or
    `run_uid`)."""
    unknown = set(fields) - columns
    if unknown:
        raise ValueError(f'unknown columns, or columns no update sets: {sorted(unknown)}')


class Tx(Protocol):
    """One transaction; what it writes, it commits together. On Postgres a read-write transaction runs at `READ
    COMMITTED`: each statement sees what was committed before it began. A read-only one (`read_only=True`, R27) reads
    one snapshot, and a write in it is refused. In memory one transaction runs at a time, so every transaction is
    serial. An update of a row that isn't there raises `LookupError`; one without fields does nothing (R25)."""

    # tasks
    async def insert_task(self, row: TaskRow) -> None: ...
    async def get_task(self, task_id: UUID) -> TaskRow | None: ...
    async def update_task(self, task_id: UUID, **fields: Any) -> None: ...
    async def list_tasks(
        self, *, states: Sequence[str] = (), id_prefix: str | None = None, limit: int = 50
    ) -> list[TaskRow]:
        """Newest first (api R7)."""
        ...

    async def next_status_seq(self, task_id: UUID) -> int:
        """store R15: the `seq` of the task's next status event, incremented in this transaction."""
        ...

    async def due_tasks(self) -> list[TaskRow]:
        """The tasks with a decision due, oldest decision first (orchestrator R38)."""
        ...

    # jobs
    async def insert_job(self, row: JobRow) -> None: ...
    async def get_job(self, job_id: UUID) -> JobRow | None: ...
    async def update_job(self, job_id: UUID, **fields: Any) -> None: ...
    async def jobs_of_task(self, task_id: UUID) -> list[JobRow]:
        """In the order they were created."""
        ...

    async def latest_jobs(self, task_ids: Sequence[UUID]) -> dict[UUID, JobRow]:
        """Each task's newest job, by creation (api R7)."""
        ...

    async def unpublished_jobs(self) -> list[JobRow]:
        """Queued jobs not yet published, oldest first (orchestrator R21): with the operator, those whose `FactoryJob`
        isn't created yet (orchestrator D35); a task with a run's left out, since the operator creates them
        (orchestrator R56)."""
        ...

    async def count_queued_jobs(self) -> int:
        """The jobs recorded `queued` (api R14, D23)."""
        ...

    # messages
    async def insert_message(self, row: MessageRow) -> None: ...
    async def get_message(self, message_id: UUID) -> MessageRow | None: ...
    async def update_message(self, message_id: UUID, **fields: Any) -> None: ...
    async def messages_of_task(self, task_id: UUID) -> list[MessageRow]:
        """In the order they were written."""
        ...

    # inputs (inputs R8): written by the API with their message, never changed
    async def insert_input(self, row: InputRow) -> None:
        """Raises `InputNameTakenError` for a name the task holds already."""
        ...

    async def inputs_of_task(self, task_id: UUID) -> list[InputRow]:
        """In the order they were written, then by name."""
        ...

    # decisions (store R17, R20: never deleted)
    async def insert_decision(self, row: DecisionRow) -> None: ...
    async def decisions_of_task(self, task_id: UUID) -> list[DecisionRow]:
        """In the order they were written."""
        ...

    # status events (R34): written by the orchestrator in the change's transaction, never changed
    async def insert_status_event(self, row: StatusEventRow) -> None:
        """Raises for a task's `seq` twice, or a task that doesn't exist."""
        ...

    async def status_events_of_task(self, task_id: UUID, from_seq: int = 0) -> list[StatusEventRow]:
        """By `seq`, those whose `seq` is at least `from_seq` (api R30)."""
        ...

    # received
    async def insert_received(self, row: ReceivedRow) -> bool:
        """orchestrator R4: an insert that does nothing on a conflict; False when the ID is there already."""
        ...

    async def set_received_effect(self, message_id: UUID, effect: Effect) -> None: ...
    async def get_received(self, message_id: UUID) -> ReceivedRow | None: ...

    # outbox
    async def insert_outbox(self, row: OutboxRow) -> None: ...
    async def unpublished_commands(self) -> list[OutboxRow]:
        """The commands not yet published, oldest first (api R13)."""
        ...

    async def mark_published(self, command_id: UUID, at: datetime) -> None: ...


class Store(Protocol):
    def transaction(self, *, read_only: bool = False) -> AbstractAsyncContextManager[Tx]:
        """R27: `read_only` reads one snapshot and refuses a write."""
        ...

    async def ping(self) -> None:
        """Raises when the database doesn't answer (api R3)."""
        ...

    async def close(self) -> None: ...
