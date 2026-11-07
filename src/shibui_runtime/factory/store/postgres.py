"""The Postgres store: asyncpg and plain SQL (store D1), the connection from `DATABASE_URL` (R5)."""

from __future__ import annotations

import contextlib
import json
from collections.abc import AsyncIterator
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
from shibui_runtime.factory.store.base import JobRow
from shibui_runtime.factory.store.base import MessageRow
from shibui_runtime.factory.store.base import OutboxRow
from shibui_runtime.factory.store.base import ReceivedRow
from shibui_runtime.factory.store.base import StoreUnavailableError
from shibui_runtime.factory.store.base import TaskRow
from shibui_runtime.factory.store.base import check_prefix
from shibui_runtime.factory.store.base import scrub
from shibui_runtime.factory.store.migrate import migrate
from shibui_runtime.factory.store.migrate import wait_for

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


async def _init(conn: asyncpg.Connection) -> None:
    await conn.set_type_codec('jsonb', encoder=json.dumps, decoder=json.loads, schema='pg_catalog')


def _setters(columns: frozenset[str], fields: dict[str, Any], first: int) -> tuple[str, list[Any]]:
    unknown = set(fields) - columns
    if unknown:
        raise ValueError(f'unknown columns, or columns no update sets: {sorted(unknown)}')
    names = sorted(fields)
    sql = ', '.join(f'{name} = ${first + i}' for i, name in enumerate(names))
    return sql, [scrub(fields[name]) for name in names]


def _insert(table: str, row: dict[str, Any]) -> tuple[str, list[Any]]:
    names = list(row)
    placeholders = ', '.join(f'${i + 1}' for i in range(len(names)))
    sql = f'INSERT INTO {table} ({", ".join(names)}) VALUES ({placeholders})'  # noqa: S608 (the names are the rows')
    return sql, [scrub(row[name]) for name in names]


class PgTx:
    def __init__(self, conn: asyncpg.Connection) -> None:
        self.conn = conn

    async def _insert(self, table: str, row: dict[str, Any]) -> None:
        sql, args = _insert(table, row)
        await self.conn.execute(sql, *args)

    async def _update(self, table: str, columns: frozenset[str], key: str, value: UUID, fields: dict[str, Any]) -> None:
        if not fields:
            return
        setters, args = _setters(columns, fields, 2)
        await self.conn.execute(f'UPDATE {table} SET {setters} WHERE {key} = $1', value, *args)  # noqa: S608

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
            raise ValueError(f'task {task_id} does not exist')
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

    async def running_jobs(self) -> list[JobRow]:
        return await self._jobs("state = 'running'")

    async def expired_jobs(self, now: datetime) -> list[JobRow]:
        return await self._jobs("state = 'running' AND lease_until < $1", now)

    async def unpublished_jobs(self) -> list[JobRow]:
        return await self._jobs("state = 'queued' AND published_at IS NULL")

    async def ended_second_runs(self) -> list[JobRow]:
        return await self._jobs(
            "state IN ('finished', 'failed', 'lost') AND second_worker IS NOT NULL AND NOT second_run_ended"
        )

    async def silent_second_runs(self, now: datetime) -> list[JobRow]:
        return await self._jobs(
            "state IN ('finished', 'failed', 'lost') AND second_worker IS NOT NULL AND NOT second_run_ended"
            ' AND last_message_at < $1::timestamptz - make_interval(secs => 5 * heartbeat_s)',
            now,
        )

    async def latest_session_job(self, task_id: UUID) -> JobRow | None:
        record = await self.conn.fetchrow(
            """
            SELECT j.* FROM jobs j
            WHERE j.task_id = $1 AND j.reported_session_id IS NOT NULL
              AND NOT EXISTS (
                SELECT 1 FROM jobs k
                WHERE k.task_id = j.task_id
                  AND k.failure_reason = 'session_restore'
                  AND k.session_id = j.reported_session_id
                  AND (k.created_at, k.id) > (j.created_at, j.id))
            ORDER BY j.created_at DESC, j.id DESC
            LIMIT 1
            """,
            task_id,
        )
        return JobRow.model_validate(dict(record)) if record else None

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

    # --- decisions ---

    async def insert_decision(self, row: DecisionRow) -> None:
        await self._insert('decisions', row.model_dump())

    async def decisions_of_task(self, task_id: UUID) -> list[DecisionRow]:
        records = await self.conn.fetch('SELECT * FROM decisions WHERE task_id = $1 ORDER BY created_at, id', task_id)
        return [DecisionRow.model_validate(dict(r)) for r in records]

    # --- received ---

    async def insert_received(self, row: ReceivedRow) -> bool:
        sql, args = _insert('received', row.model_dump())
        inserted = await self.conn.fetchval(sql + ' ON CONFLICT (id) DO NOTHING RETURNING true', *args)
        return bool(inserted)

    async def set_received_effect(self, message_id: UUID, effect: Effect) -> None:
        await self.conn.execute('UPDATE received SET effect = $2 WHERE id = $1', message_id, effect)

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
        await self.conn.execute('UPDATE outbox SET published_at = $2 WHERE command_id = $1', command_id, at)


class PgStore:
    """Over a pool; or over one connection (the store suite's: each test in a transaction it rolls back)."""

    def __init__(self, pool: asyncpg.Pool | None = None, *, connection: asyncpg.Connection | None = None) -> None:
        if (pool is None) == (connection is None):
            raise ValueError('a pool or a connection')
        self.pool = pool
        self.connection = connection

    @classmethod
    async def connect(cls, url: str, *, timeout_s: float = 60.0) -> PgStore:
        """store R4 and R5: a pool once the database answers (within `timeout_s`), then the migrations."""

        async def create() -> asyncpg.Pool:
            return await asyncpg.create_pool(url, min_size=1, max_size=5, init=_init, timeout=10)

        pool = await wait_for(create, timeout_s)
        store = cls(pool)
        try:
            async with pool.acquire() as conn:
                await migrate(conn)
        except BaseException:
            await pool.close()
            raise
        return store

    @contextlib.asynccontextmanager
    async def transaction(self) -> AsyncIterator[PgTx]:
        if self.connection is not None:
            async with self.connection.transaction():  # a savepoint inside the test's transaction
                yield PgTx(self.connection)
            return
        assert self.pool is not None
        async with self.pool.acquire() as conn, conn.transaction():
            yield PgTx(conn)

    async def ping(self) -> None:
        if self.connection is not None:
            await self.connection.fetchval('SELECT 1')
            return
        assert self.pool is not None
        async with self.pool.acquire(timeout=5) as conn:
            await conn.fetchval('SELECT 1')

    async def close(self) -> None:
        if self.pool is not None:
            await self.pool.close()


async def init_connection(conn: asyncpg.Connection) -> None:
    """The JSON codec a connection of the store needs (the store suite's own connection takes it too)."""
    await _init(conn)
