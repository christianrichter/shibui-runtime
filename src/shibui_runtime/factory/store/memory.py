"""The in-memory store (store A3): the API's and the orchestrator's tests use it, and the store suite runs against it
and against Postgres. A transaction works on a copy of the tables and replaces them when it commits."""

from __future__ import annotations

import asyncio
import contextlib
import copy
from collections.abc import AsyncIterator
from collections.abc import Sequence
from dataclasses import dataclass
from dataclasses import field
from datetime import datetime
from datetime import timedelta
from typing import Any
from uuid import UUID

from shibui_runtime.factory.store.base import JOB_COLUMNS
from shibui_runtime.factory.store.base import MESSAGE_COLUMNS
from shibui_runtime.factory.store.base import TASK_UPDATABLE
from shibui_runtime.factory.store.base import DecisionRow
from shibui_runtime.factory.store.base import Effect
from shibui_runtime.factory.store.base import JobRow
from shibui_runtime.factory.store.base import MessageRow
from shibui_runtime.factory.store.base import OutboxRow
from shibui_runtime.factory.store.base import ReceivedRow
from shibui_runtime.factory.store.base import StoreUnavailableError
from shibui_runtime.factory.store.base import TaskRow
from shibui_runtime.factory.store.base import check_prefix
from shibui_runtime.factory.store.base import scrub


@dataclass
class _Tables:
    tasks: dict[UUID, TaskRow] = field(default_factory=dict)
    jobs: dict[UUID, JobRow] = field(default_factory=dict)
    messages: dict[UUID, MessageRow] = field(default_factory=dict)
    received: dict[UUID, ReceivedRow] = field(default_factory=dict)
    outbox: dict[UUID, OutboxRow] = field(default_factory=dict)
    decisions: dict[UUID, DecisionRow] = field(default_factory=dict)


def _set(row: Any, columns: frozenset[str], fields: dict[str, Any]) -> Any:
    unknown = set(fields) - columns
    if unknown:
        raise ValueError(f'unknown columns, or columns no update sets: {sorted(unknown)}')
    data = row.model_dump()
    data.update(scrub(fields))
    return type(row).model_validate(data)


def _order(row: Any) -> tuple[datetime, str]:
    return (row.created_at, str(row.id))


class MemoryTx:
    def __init__(self, tables: _Tables) -> None:
        self.t = tables

    # --- tasks ---

    async def insert_task(self, row: TaskRow) -> None:
        if row.id in self.t.tasks:
            raise ValueError(f'task {row.id} exists')
        self.t.tasks[row.id] = TaskRow.model_validate(scrub(row.model_dump()))

    async def get_task(self, task_id: UUID) -> TaskRow | None:
        row = self.t.tasks.get(task_id)
        return row.model_copy(deep=True) if row else None

    async def update_task(self, task_id: UUID, **fields: Any) -> None:
        self.t.tasks[task_id] = _set(self.t.tasks[task_id], TASK_UPDATABLE, fields)

    async def list_tasks(
        self, *, states: Sequence[str] = (), id_prefix: str | None = None, limit: int = 50
    ) -> list[TaskRow]:
        prefix = check_prefix(id_prefix) if id_prefix else None
        rows = [
            r
            for r in self.t.tasks.values()
            if (not states or r.state in states) and (prefix is None or str(r.id).startswith(prefix))
        ]
        rows.sort(key=_order, reverse=True)
        return [r.model_copy(deep=True) for r in rows[:limit]]

    async def next_status_seq(self, task_id: UUID) -> int:
        row = self.t.tasks[task_id]
        seq = row.status_seq
        self.t.tasks[task_id] = _set(row, TASK_UPDATABLE, {'status_seq': seq + 1})
        return seq

    async def due_tasks(self) -> list[TaskRow]:
        rows = [r for r in self.t.tasks.values() if r.decision_due_at is not None]
        rows.sort(key=lambda r: (r.decision_due_at, str(r.id)))
        return [r.model_copy(deep=True) for r in rows]

    # --- jobs ---

    async def insert_job(self, row: JobRow) -> None:
        if row.id in self.t.jobs:
            raise ValueError(f'job {row.id} exists')
        if row.task_id not in self.t.tasks:
            raise ValueError(f'task {row.task_id} does not exist')  # the foreign key (R11)
        self.t.jobs[row.id] = JobRow.model_validate(scrub(row.model_dump()))

    async def get_job(self, job_id: UUID) -> JobRow | None:
        row = self.t.jobs.get(job_id)
        return row.model_copy(deep=True) if row else None

    async def update_job(self, job_id: UUID, **fields: Any) -> None:
        self.t.jobs[job_id] = _set(self.t.jobs[job_id], JOB_COLUMNS, fields)

    async def jobs_of_task(self, task_id: UUID) -> list[JobRow]:
        rows = sorted((r for r in self.t.jobs.values() if r.task_id == task_id), key=_order)
        return [r.model_copy(deep=True) for r in rows]

    async def latest_jobs(self, task_ids: Sequence[UUID]) -> dict[UUID, JobRow]:
        latest: dict[UUID, JobRow] = {}
        for row in self.t.jobs.values():
            if row.task_id in task_ids and (row.task_id not in latest or _order(row) > _order(latest[row.task_id])):
                latest[row.task_id] = row
        return {k: v.model_copy(deep=True) for k, v in latest.items()}

    def _jobs(self, keep: Any) -> list[JobRow]:
        return [r.model_copy(deep=True) for r in sorted(self.t.jobs.values(), key=_order) if keep(r)]

    async def running_jobs(self) -> list[JobRow]:
        return self._jobs(lambda r: r.state == 'running')

    async def expired_jobs(self, now: datetime) -> list[JobRow]:
        return self._jobs(lambda r: r.state == 'running' and r.lease_until is not None and r.lease_until < now)

    async def unpublished_jobs(self) -> list[JobRow]:
        return self._jobs(lambda r: r.state == 'queued' and r.published_at is None)

    async def ended_second_runs(self) -> list[JobRow]:
        return self._jobs(lambda r: r.state in ('finished', 'failed', 'lost') and r.second_run_going)

    async def silent_second_runs(self, now: datetime) -> list[JobRow]:
        def silent(r: JobRow) -> bool:
            if r.last_message_at is None or r.heartbeat_s is None:
                return False
            return r.last_message_at < now - timedelta(seconds=5 * r.heartbeat_s)

        return [r for r in await self.ended_second_runs() if silent(r)]

    async def latest_session_job(self, task_id: UUID) -> JobRow | None:
        jobs = sorted((r for r in self.t.jobs.values() if r.task_id == task_id), key=_order)
        for i in range(len(jobs) - 1, -1, -1):
            job = jobs[i]
            if job.reported_session_id is None:
                continue
            missing = any(
                later.failure_reason == 'session_restore' and later.session_id == job.reported_session_id
                for later in jobs[i + 1 :]
            )
            if not missing:
                return job.model_copy(deep=True)
        return None

    # --- messages ---

    async def insert_message(self, row: MessageRow) -> None:
        if row.id in self.t.messages:
            raise ValueError(f'message {row.id} exists')
        if row.task_id not in self.t.tasks:
            raise ValueError(f'task {row.task_id} does not exist')
        self._approves_a_job(row.approves_job_id)
        self.t.messages[row.id] = MessageRow.model_validate(scrub(row.model_dump()))

    async def get_message(self, message_id: UUID) -> MessageRow | None:
        row = self.t.messages.get(message_id)
        return row.model_copy(deep=True) if row else None

    async def update_message(self, message_id: UUID, **fields: Any) -> None:
        row = _set(self.t.messages[message_id], MESSAGE_COLUMNS, fields)  # validated: an ID given as text is a UUID
        if 'approves_job_id' in fields:
            self._approves_a_job(row.approves_job_id)
        self.t.messages[message_id] = row

    def _approves_a_job(self, job_id: UUID | None) -> None:
        if job_id is not None and job_id not in self.t.jobs:
            raise ValueError(f'job {job_id} does not exist')  # 0002's foreign key (R19)

    async def messages_of_task(self, task_id: UUID) -> list[MessageRow]:
        rows = sorted((r for r in self.t.messages.values() if r.task_id == task_id), key=_order)
        return [r.model_copy(deep=True) for r in rows]

    # --- decisions ---

    async def insert_decision(self, row: DecisionRow) -> None:
        if row.id in self.t.decisions:
            raise ValueError(f'decision {row.id} exists')
        if row.task_id not in self.t.tasks:
            raise ValueError(f'task {row.task_id} does not exist')
        if row.job_id is not None and row.job_id not in self.t.jobs:
            raise ValueError(f'job {row.job_id} does not exist')
        if row.message_id is not None and row.message_id not in self.t.messages:
            raise ValueError(f'message {row.message_id} does not exist')
        self.t.decisions[row.id] = DecisionRow.model_validate(scrub(row.model_dump()))

    async def decisions_of_task(self, task_id: UUID) -> list[DecisionRow]:
        rows = sorted((r for r in self.t.decisions.values() if r.task_id == task_id), key=_order)
        return [r.model_copy(deep=True) for r in rows]

    # --- received ---

    async def insert_received(self, row: ReceivedRow) -> bool:
        if row.id in self.t.received:
            return False
        self.t.received[row.id] = ReceivedRow.model_validate(scrub(row.model_dump()))
        return True

    async def set_received_effect(self, message_id: UUID, effect: Effect) -> None:
        self.t.received[message_id] = self.t.received[message_id].model_copy(update={'effect': effect})

    async def get_received(self, message_id: UUID) -> ReceivedRow | None:
        row = self.t.received.get(message_id)
        return row.model_copy(deep=True) if row else None

    # --- outbox ---

    async def insert_outbox(self, row: OutboxRow) -> None:
        if row.command_id in self.t.outbox:
            raise ValueError(f'command {row.command_id} exists')
        if row.task_id not in self.t.tasks:
            raise ValueError(f'task {row.task_id} does not exist')
        self.t.outbox[row.command_id] = OutboxRow.model_validate(scrub(row.model_dump()))

    async def unpublished_commands(self) -> list[OutboxRow]:
        rows = sorted(
            (r for r in self.t.outbox.values() if r.published_at is None),
            key=lambda r: (r.created_at, str(r.command_id)),
        )
        return [r.model_copy(deep=True) for r in rows]

    async def mark_published(self, command_id: UUID, at: datetime) -> None:
        self.t.outbox[command_id] = self.t.outbox[command_id].model_copy(update={'published_at': at})


class MemoryStore:
    """One transaction at a time. `unavailable` makes every transaction fail as a database outage would (orchestrator
    D9); `log` records each commit, so the tests can order it against the broker's actions."""

    def __init__(self) -> None:
        self.tables = _Tables()
        self.unavailable: Exception | None = None
        self.log: list[str] | None = None
        self._lock = asyncio.Lock()

    @contextlib.asynccontextmanager
    async def transaction(self) -> AsyncIterator[MemoryTx]:
        async with self._lock:
            if self.unavailable is not None:
                raise self.unavailable
            work = copy.deepcopy(self.tables)
            yield MemoryTx(work)
            if self.unavailable is not None:  # it went away during the transaction: nothing is committed
                raise self.unavailable
            self.tables = work
            if self.log is not None:
                self.log.append('commit')

    async def ping(self) -> None:
        if self.unavailable is not None:
            raise StoreUnavailableError(f'the database does not answer: {self.unavailable}')

    async def close(self) -> None:
        pass
