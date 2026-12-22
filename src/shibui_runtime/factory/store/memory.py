"""The in-memory store (store A3, D11): the API's and the orchestrator's tests use it, and the store suite runs against
it and against Postgres. On the memory base (`database.py`), it behaves like Postgres wherever a caller can tell: a
missing row raises `LookupError` (R25); every JSON column goes through `json`, its objects' keys in `jsonb`'s order,
and the foreign keys to `tasks` and `jobs` are checked (R26), and an input's to its task and its message, with its
key, one name per task (inputs R8), a status event's to its task, with its key, one `seq` per task (R34), a
playbook's current version to `playbook_versions` and a workspace's to `workspace_versions`, on insert and on update, a
none passing (R38, R43); a version already in `playbook_versions` or `workspace_versions` is left as it is (R37, R42); a
write in a read-only transaction is refused (R27)."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from dataclasses import field
from datetime import datetime
from typing import Any
from uuid import UUID

from shibui_runtime.factory.store.base import JOB_UPDATABLE
from shibui_runtime.factory.store.base import MESSAGE_COLUMNS
from shibui_runtime.factory.store.base import TASK_UPDATABLE
from shibui_runtime.factory.store.base import DecisionRow
from shibui_runtime.factory.store.base import InputNameTakenError
from shibui_runtime.factory.store.base import InputRow
from shibui_runtime.factory.store.base import JobRow
from shibui_runtime.factory.store.base import MessageRow
from shibui_runtime.factory.store.base import PlaybookRow
from shibui_runtime.factory.store.base import PlaybookVersionRow
from shibui_runtime.factory.store.base import StatusEventRow
from shibui_runtime.factory.store.base import TaskRow
from shibui_runtime.factory.store.base import WorkspaceRow
from shibui_runtime.factory.store.base import WorkspaceVersionRow
from shibui_runtime.factory.store.base import check_columns
from shibui_runtime.factory.store.base import check_prefix
from shibui_runtime.factory.store.database import MemoryDatabase
from shibui_runtime.factory.store.database import stored_row
from shibui_runtime.factory.store.database import updated


@dataclass
class _Tables:
    tasks: dict[UUID, TaskRow] = field(default_factory=dict)
    jobs: dict[UUID, JobRow] = field(default_factory=dict)
    messages: dict[UUID, MessageRow] = field(default_factory=dict)
    decisions: dict[UUID, DecisionRow] = field(default_factory=dict)
    inputs: dict[tuple[UUID, str], InputRow] = field(default_factory=dict)  # by (task, name): 0010's key
    status_events: dict[tuple[UUID, int], StatusEventRow] = field(default_factory=dict)  # by (task, seq): 0013's key
    # by (name, version) and by name: 0014's keys
    playbook_versions: dict[tuple[str, str], PlaybookVersionRow] = field(default_factory=dict)
    playbooks: dict[str, PlaybookRow] = field(default_factory=dict)
    # by (name, version) and by name: 0016's keys
    workspace_versions: dict[tuple[str, str], WorkspaceVersionRow] = field(default_factory=dict)
    workspaces: dict[str, WorkspaceRow] = field(default_factory=dict)


def _order(row: Any) -> tuple[datetime, str]:
    return (row.created_at, str(row.id))


class MemoryTx:
    def __init__(self, tables: _Tables) -> None:
        self.t = tables

    def _job_exists(self, job_id: UUID | None) -> None:
        if job_id is not None and job_id not in self.t.jobs:
            raise ValueError(f'job {job_id} does not exist')  # a foreign key to `jobs` (R19, R26)

    # --- tasks ---

    async def insert_task(self, row: TaskRow) -> None:
        if row.id in self.t.tasks:
            raise ValueError(f'task {row.id} exists')
        self.t.tasks[row.id] = stored_row(row)

    async def get_task(self, task_id: UUID) -> TaskRow | None:
        row = self.t.tasks.get(task_id)
        return row.model_copy(deep=True) if row else None

    async def update_task(self, task_id: UUID, **fields: Any) -> None:
        if fields:  # R25: without fields, nothing
            check_columns(TASK_UPDATABLE, fields)
            self.t.tasks[task_id] = updated('tasks', self.t.tasks, task_id, fields)

    async def list_tasks(
        self, *, states: Sequence[str] = (), repos: Sequence[str] = (), id_prefix: str | None = None, limit: int = 50
    ) -> list[TaskRow]:
        prefix = check_prefix(id_prefix) if id_prefix else None
        rows = [
            r
            for r in self.t.tasks.values()
            if (not states or r.state in states)
            and (not repos or r.repo in repos)
            and (prefix is None or str(r.id).startswith(prefix))
        ]
        rows.sort(key=_order, reverse=True)
        return [r.model_copy(deep=True) for r in rows[:limit]]

    async def next_status_seq(self, task_id: UUID) -> int:
        row = self.t.tasks.get(task_id)
        if row is None:
            raise LookupError(f'tasks: no row {task_id}')  # R25
        await self.update_task(task_id, status_seq=row.status_seq + 1)
        return row.status_seq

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
        clean = stored_row(row)
        self._job_exists(clean.resumes_job_id)
        self.t.jobs[row.id] = clean

    async def get_job(self, job_id: UUID) -> JobRow | None:
        row = self.t.jobs.get(job_id)
        return row.model_copy(deep=True) if row else None

    async def update_job(self, job_id: UUID, **fields: Any) -> None:
        if fields:  # R25: without fields, nothing
            check_columns(JOB_UPDATABLE, fields)
            row = updated('jobs', self.t.jobs, job_id, fields)
            self._job_exists(row.resumes_job_id)
            self.t.jobs[job_id] = row

    async def jobs_of_task(self, task_id: UUID) -> list[JobRow]:
        rows = sorted((r for r in self.t.jobs.values() if r.task_id == task_id), key=_order)
        return [r.model_copy(deep=True) for r in rows]

    # --- messages ---

    async def insert_message(self, row: MessageRow) -> None:
        if row.id in self.t.messages:
            raise ValueError(f'message {row.id} exists')
        if row.task_id not in self.t.tasks:
            raise ValueError(f'task {row.task_id} does not exist')
        clean = stored_row(row)
        self._jobs_of_message_exist(clean)
        self.t.messages[row.id] = clean

    async def get_message(self, message_id: UUID) -> MessageRow | None:
        row = self.t.messages.get(message_id)
        return row.model_copy(deep=True) if row else None

    async def update_message(self, message_id: UUID, **fields: Any) -> None:
        if fields:  # R25: without fields, nothing
            check_columns(MESSAGE_COLUMNS, fields)
            row = updated('messages', self.t.messages, message_id, fields)  # validated: an ID given as text is a UUID
            self._jobs_of_message_exist(row)
            self.t.messages[message_id] = row

    def _jobs_of_message_exist(self, row: MessageRow) -> None:
        """The foreign keys to `jobs`: the job a message started (R26) and 0002's `approves_job_id` (R19)."""
        self._job_exists(row.job_id)
        self._job_exists(row.approves_job_id)

    async def messages_of_task(self, task_id: UUID) -> list[MessageRow]:
        rows = sorted((r for r in self.t.messages.values() if r.task_id == task_id), key=_order)
        return [r.model_copy(deep=True) for r in rows]

    # --- inputs ---

    async def insert_input(self, row: InputRow) -> None:
        if row.task_id not in self.t.tasks:
            raise ValueError(f'task {row.task_id} does not exist')  # the foreign keys (inputs R8)
        if row.message_id not in self.t.messages:
            raise ValueError(f'message {row.message_id} does not exist')
        if (row.task_id, row.name) in self.t.inputs:
            raise InputNameTakenError(f'task {row.task_id} holds an input {row.name!r} already')
        self.t.inputs[row.task_id, row.name] = stored_row(row)

    async def inputs_of_task(self, task_id: UUID) -> list[InputRow]:
        rows = sorted((r for r in self.t.inputs.values() if r.task_id == task_id), key=lambda r: (r.created_at, r.name))
        return [r.model_copy(deep=True) for r in rows]

    # --- decisions ---

    async def insert_decision(self, row: DecisionRow) -> None:
        if row.id in self.t.decisions:
            raise ValueError(f'decision {row.id} exists')
        if row.task_id not in self.t.tasks:
            raise ValueError(f'task {row.task_id} does not exist')
        self._job_exists(row.job_id)
        if row.message_id is not None and row.message_id not in self.t.messages:
            raise ValueError(f'message {row.message_id} does not exist')
        self.t.decisions[row.id] = stored_row(row)

    async def decisions_of_task(self, task_id: UUID) -> list[DecisionRow]:
        rows = sorted((r for r in self.t.decisions.values() if r.task_id == task_id), key=_order)
        return [r.model_copy(deep=True) for r in rows]

    # --- status events ---

    async def insert_status_event(self, row: StatusEventRow) -> None:
        if row.task_id not in self.t.tasks:
            raise ValueError(f'task {row.task_id} does not exist')  # the foreign key (R34)
        if (row.task_id, row.seq) in self.t.status_events:
            raise ValueError(f'task {row.task_id} has a status event {row.seq} already')  # 0013's key
        self.t.status_events[row.task_id, row.seq] = stored_row(row)

    async def status_events_of_task(self, task_id: UUID, from_seq: int = 0) -> list[StatusEventRow]:
        rows = sorted(
            (r for r in self.t.status_events.values() if r.task_id == task_id and r.seq >= from_seq),
            key=lambda r: r.seq,
        )
        return [r.model_copy(deep=True) for r in rows]

    # --- playbooks ---

    async def insert_playbook_version(self, row: PlaybookVersionRow) -> None:
        if (row.name, row.version) not in self.t.playbook_versions:  # R37: one already there is left as it is
            self.t.playbook_versions[row.name, row.version] = stored_row(row)

    async def get_playbook_version(self, name: str, version: str) -> PlaybookVersionRow | None:
        row = self.t.playbook_versions.get((name, version))
        return row.model_copy(deep=True) if row else None

    async def get_playbook(self, name: str) -> PlaybookRow | None:
        row = self.t.playbooks.get(name)
        return row.model_copy(deep=True) if row else None

    async def current_playbooks(self) -> list[PlaybookRow]:
        rows = sorted((r for r in self.t.playbooks.values() if r.version is not None), key=lambda r: r.name)
        return [r.model_copy(deep=True) for r in rows]

    async def set_playbook(self, row: PlaybookRow) -> None:
        if row.version is not None and (row.name, row.version) not in self.t.playbook_versions:
            raise ValueError(f'playbook {row.name} has no version {row.version}')  # 0014's foreign key (R38)
        self.t.playbooks[row.name] = stored_row(row)

    # --- workspaces ---

    async def insert_workspace_version(self, row: WorkspaceVersionRow) -> None:
        if (row.name, row.version) not in self.t.workspace_versions:  # R42: one already there is left as it is
            self.t.workspace_versions[row.name, row.version] = stored_row(row)

    async def current_workspace_versions(self) -> list[WorkspaceVersionRow]:
        rows = sorted(self.t.workspaces.values(), key=lambda r: r.name)
        return [
            self.t.workspace_versions[r.name, r.version].model_copy(deep=True) for r in rows if r.version is not None
        ]

    async def set_workspace(self, row: WorkspaceRow) -> None:
        if row.version is not None and (row.name, row.version) not in self.t.workspace_versions:
            raise ValueError(f'workspace {row.name} has no version {row.version}')  # 0016's foreign key (R43)
        self.t.workspaces[row.name] = stored_row(row)


class MemoryStore(MemoryDatabase[_Tables, MemoryTx]):
    """The memory base over the store's tables, `tables`, which tests read and write directly."""

    def __init__(self) -> None:
        super().__init__(_Tables())

    def _tx(self, tables: _Tables) -> MemoryTx:
        return MemoryTx(tables)
