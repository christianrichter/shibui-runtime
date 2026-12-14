"""The Postgres store: asyncpg and plain SQL (store D1), the connection from `DATABASE_URL` (R5), on the Postgres base
(`database.py`, D11): an update of a row that isn't there raises `LookupError` (R25)."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime
from typing import Any
from uuid import UUID

import asyncpg

from shibui_runtime.factory.store.base import JOB_COLUMNS
from shibui_runtime.factory.store.base import MESSAGE_COLUMNS
from shibui_runtime.factory.store.base import TASK_UPDATABLE
from shibui_runtime.factory.store.base import DecisionRow
from shibui_runtime.factory.store.base import Effect
from shibui_runtime.factory.store.base import InputNameTakenError
from shibui_runtime.factory.store.base import InputRow
from shibui_runtime.factory.store.base import JobRow
from shibui_runtime.factory.store.base import MessageRow
from shibui_runtime.factory.store.base import OutboxRow
from shibui_runtime.factory.store.base import ReceivedRow
from shibui_runtime.factory.store.base import StatusEventRow
from shibui_runtime.factory.store.base import StoreUnavailableError
from shibui_runtime.factory.store.base import TaskRow
from shibui_runtime.factory.store.base import check_columns
from shibui_runtime.factory.store.base import check_prefix
from shibui_runtime.factory.store.database import PgDatabase
from shibui_runtime.factory.store.database import insert_sql
from shibui_runtime.factory.store.database import update_by_key

_TRANSIENT_CLASSES = ('08', '53', '58')  # orchestrator D9
_TRANSIENT_STATES = ('57P01', '57P02', '57P03')


def is_db_failure(error: BaseException) -> bool:
    """orchestrator D9: the database is unreachable, going away or out of resources; not an error about the data."""
    if isinstance(error, StoreUnavailableError | OSError | TimeoutError):
        return True
    state = getattr(error, 'sqlstate', None)
    if isinstance(state, str) and state:
        return state[:2] in _TRANSIENT_CLASSES or state in _TRANSIENT_STATES
    # a closed connection, a pool that is closing; asyncpg's DataError (a parameter it can't encode) is a ValueError
    return isinstance(error, asyncpg.InterfaceError) and not isinstance(error, ValueError)


class PgTx:
    def __init__(self, conn: asyncpg.Connection) -> None:
        self.conn = conn

    async def _insert(self, table: str, row: dict[str, Any]) -> None:
        sql, args = insert_sql(table, row)
        await self.conn.execute(sql, *args)

    async def _update(self, table: str, columns: frozenset[str], key: str, value: UUID, fields: dict[str, Any]) -> None:
        """R25: nothing without fields; a row that isn't there raises `LookupError`."""
        check_columns(columns, fields)
        await update_by_key(self.conn, table, key, value, fields)

    # --- tasks ---

    async def insert_task(self, row: TaskRow) -> None:
        await self._insert('tasks', row.model_dump())

    async def get_task(self, task_id: UUID) -> TaskRow | None:
        record = await self.conn.fetchrow('SELECT * FROM tasks WHERE id = $1', task_id)
        return TaskRow.model_validate(dict(record)) if record else None

    async def update_task(self, task_id: UUID, **fields: Any) -> None:
        await self._update('tasks', TASK_UPDATABLE, 'id', task_id, fields)

    async def list_tasks(
        self, *, states: Sequence[str] = (), id_prefix: str | None = None, limit: int = 50
    ) -> list[TaskRow]:
        records = await self.conn.fetch(
            """
            SELECT * FROM tasks
            WHERE (cardinality($1::text[]) = 0 OR state = ANY($1::text[]))
              AND ($2::text IS NULL OR id::text LIKE $2::text || '%')
            ORDER BY created_at DESC, id DESC
            LIMIT $3
            """,
            list(states),
            check_prefix(id_prefix) if id_prefix else None,
            limit,
        )
        return [TaskRow.model_validate(dict(r)) for r in records]

    async def next_status_seq(self, task_id: UUID) -> int:
        seq = await self.conn.fetchval(
            'UPDATE tasks SET status_seq = status_seq + 1 WHERE id = $1 RETURNING status_seq - 1', task_id
        )
        if seq is None:
            raise LookupError(f'tasks: no row {task_id}')  # R25
        return int(seq)

    async def due_tasks(self) -> list[TaskRow]:
        records = await self.conn.fetch(
            'SELECT * FROM tasks WHERE decision_due_at IS NOT NULL ORDER BY decision_due_at, id'
        )
        return [TaskRow.model_validate(dict(r)) for r in records]

    # --- jobs ---

    async def insert_job(self, row: JobRow) -> None:
        await self._insert('jobs', row.model_dump())

    async def get_job(self, job_id: UUID) -> JobRow | None:
        record = await self.conn.fetchrow('SELECT * FROM jobs WHERE id = $1', job_id)
        return JobRow.model_validate(dict(record)) if record else None

    async def update_job(self, job_id: UUID, **fields: Any) -> None:
        await self._update('jobs', JOB_COLUMNS, 'id', job_id, fields)

    async def _jobs(self, where: str, *args: Any) -> list[JobRow]:
        records = await self.conn.fetch(f'SELECT * FROM jobs WHERE {where} ORDER BY created_at, id', *args)  # noqa: S608
        return [JobRow.model_validate(dict(r)) for r in records]

    async def jobs_of_task(self, task_id: UUID) -> list[JobRow]:
        return await self._jobs('task_id = $1', task_id)

    async def latest_jobs(self, task_ids: Sequence[UUID]) -> dict[UUID, JobRow]:
        records = await self.conn.fetch(
            """
            SELECT DISTINCT ON (task_id) * FROM jobs
            WHERE task_id = ANY($1::uuid[])
            ORDER BY task_id, created_at DESC, id DESC
            """,
            list(task_ids),
        )
        return {r['task_id']: JobRow.model_validate(dict(r)) for r in records}

    async def unpublished_jobs(self) -> list[JobRow]:
        return await self._jobs(
            "state = 'queued' AND published_at IS NULL AND task_id IN (SELECT id FROM tasks WHERE run_uid IS NULL)"
        )

    async def count_queued_jobs(self) -> int:
        return int(await self.conn.fetchval("SELECT count(*) FROM jobs WHERE state = 'queued'"))

    # --- messages ---

    async def insert_message(self, row: MessageRow) -> None:
        await self._insert('messages', row.model_dump())

    async def get_message(self, message_id: UUID) -> MessageRow | None:
        record = await self.conn.fetchrow('SELECT * FROM messages WHERE id = $1', message_id)
        return MessageRow.model_validate(dict(record)) if record else None

    async def update_message(self, message_id: UUID, **fields: Any) -> None:
        await self._update('messages', MESSAGE_COLUMNS, 'id', message_id, fields)

    async def messages_of_task(self, task_id: UUID) -> list[MessageRow]:
        records = await self.conn.fetch('SELECT * FROM messages WHERE task_id = $1 ORDER BY created_at, id', task_id)
        return [MessageRow.model_validate(dict(r)) for r in records]

    # --- inputs ---

    async def insert_input(self, row: InputRow) -> None:
        try:
            await self._insert('inputs', row.model_dump())
        except asyncpg.UniqueViolationError as e:  # 0010's key: one name per task (inputs R8)
            raise InputNameTakenError(f'task {row.task_id} holds an input {row.name!r} already') from e

    async def inputs_of_task(self, task_id: UUID) -> list[InputRow]:
        records = await self.conn.fetch('SELECT * FROM inputs WHERE task_id = $1 ORDER BY created_at, name', task_id)
        return [InputRow.model_validate(dict(r)) for r in records]

    # --- decisions ---

    async def insert_decision(self, row: DecisionRow) -> None:
        await self._insert('decisions', row.model_dump())

    async def decisions_of_task(self, task_id: UUID) -> list[DecisionRow]:
        records = await self.conn.fetch('SELECT * FROM decisions WHERE task_id = $1 ORDER BY created_at, id', task_id)
        return [DecisionRow.model_validate(dict(r)) for r in records]

    # --- status events ---

    async def insert_status_event(self, row: StatusEventRow) -> None:
        await self._insert('status_events', row.model_dump())

    async def status_events_of_task(self, task_id: UUID, from_seq: int = 0) -> list[StatusEventRow]:
        records = await self.conn.fetch(
            'SELECT * FROM status_events WHERE task_id = $1 AND seq >= $2 ORDER BY seq', task_id, from_seq
        )
        return [StatusEventRow.model_validate(dict(r)) for r in records]

    # --- received ---

    async def insert_received(self, row: ReceivedRow) -> bool:
        sql, args = insert_sql('received', row.model_dump())
        inserted = await self.conn.fetchval(sql + ' ON CONFLICT (id) DO NOTHING RETURNING true', *args)
        return bool(inserted)

    async def set_received_effect(self, message_id: UUID, effect: Effect) -> None:
        await update_by_key(self.conn, 'received', 'id', message_id, {'effect': effect})

    async def get_received(self, message_id: UUID) -> ReceivedRow | None:
        record = await self.conn.fetchrow('SELECT * FROM received WHERE id = $1', message_id)
        return ReceivedRow.model_validate(dict(record)) if record else None

    # --- outbox ---

    async def insert_outbox(self, row: OutboxRow) -> None:
        await self._insert('outbox', row.model_dump())

    async def unpublished_commands(self) -> list[OutboxRow]:
        records = await self.conn.fetch(
            'SELECT * FROM outbox WHERE published_at IS NULL ORDER BY created_at, command_id'
        )
        return [OutboxRow.model_validate(dict(r)) for r in records]

    async def mark_published(self, command_id: UUID, at: datetime) -> None:
        await update_by_key(self.conn, 'outbox', 'command_id', command_id, {'published_at': at})


class PgStore(PgDatabase[PgTx]):
    """Over a pool; or over one connection (the store suite's: each test in a transaction it rolls back)."""

    def _tx(self, conn: asyncpg.Connection) -> PgTx:
        return PgTx(conn)
