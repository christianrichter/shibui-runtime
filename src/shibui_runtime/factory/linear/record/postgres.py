"""The Postgres Linear record (linear R38, D14): asyncpg and plain SQL over a pool of its own, as the store has
(store D1). Its SQL names no table but its own `linear_*` ones: everything about a task goes through the API."""

from __future__ import annotations

import contextlib
from collections.abc import AsyncIterator
from datetime import datetime
from typing import Any
from uuid import UUID

import asyncpg

from shibui_runtime.factory.linear.record.base import KEYS
from shibui_runtime.factory.linear.record.base import TABLES
from shibui_runtime.factory.linear.record.base import LinearLinkRow
from shibui_runtime.factory.linear.record.base import LinearPostRow
from shibui_runtime.factory.linear.record.base import LinearPromptRow
from shibui_runtime.factory.linear.record.base import LinearSessionRow
from shibui_runtime.factory.linear.record.base import LinearStateRow
from shibui_runtime.factory.linear.record.base import Outcome
from shibui_runtime.factory.linear.record.base import check_update
from shibui_runtime.factory.store.base import scrub
from shibui_runtime.factory.store.migrate import migrate
from shibui_runtime.factory.store.migrate import wait_for
from shibui_runtime.factory.store.postgres import init_connection

_LINKS = 'SELECT * FROM linear_tasks'
_LINK_ORDER = 'ORDER BY linked_at, task_id'


def _insert(table: str, row: dict[str, Any]) -> tuple[str, list[Any]]:
    if table not in TABLES:
        raise ValueError(f'{table}: not a table of the Linear record')  # D14
    names = list(row)
    placeholders = ', '.join(f'${i + 1}' for i in range(len(names)))
    sql = f'INSERT INTO {table} ({", ".join(names)}) VALUES ({placeholders})'  # noqa: S608 (the names are the rows')
    return sql, [scrub(row[name]) for name in names]


class PgLinearTx:
    def __init__(self, conn: asyncpg.Connection) -> None:
        self.conn = conn

    async def _insert_new(self, table: str, row: dict[str, Any], key: str) -> bool:
        """An insert that does nothing on a conflict; False when the key was there already."""
        sql, args = _insert(table, row)
        inserted = await self.conn.fetchval(f'{sql} ON CONFLICT ({key}) DO NOTHING RETURNING true', *args)
        return bool(inserted)

    async def _update(self, table: str, key: Any, fields: dict[str, Any]) -> None:
        check_update(table, fields)
        if not fields:
            return
        names = sorted(fields)
        setters = ', '.join(f'{name} = ${i + 2}' for i, name in enumerate(names))
        status = await self.conn.execute(
            f'UPDATE {table} SET {setters} WHERE {KEYS[table]} = $1',  # noqa: S608 (checked names)
            key,
            *[scrub(fields[name]) for name in names],
        )
        if status == 'UPDATE 0':
            raise LookupError(f'{table}: no row {key}')

    # --- the state ---

    async def get_state(self) -> LinearStateRow | None:
        record = await self.conn.fetchrow('SELECT first_start, sweep_from FROM linear_state')
        return LinearStateRow.model_validate(dict(record)) if record else None

    async def start(self, now: datetime) -> LinearStateRow:
        await self.conn.execute(
            'INSERT INTO linear_state (first_start, sweep_from) VALUES ($1, $1) ON CONFLICT DO NOTHING', now
        )
        state = await self.get_state()
        assert state is not None
        return state

    async def set_sweep_from(self, at: datetime) -> None:
        status = await self.conn.execute('UPDATE linear_state SET sweep_from = $1', at)
        if status == 'UPDATE 0':
            raise LookupError('linear_state: no row')

    # --- prompts ---

    async def insert_prompt(self, row: LinearPromptRow) -> bool:
        return await self._insert_new('linear_prompts', row.model_dump(), 'id')

    async def get_prompt(self, prompt_id: str) -> LinearPromptRow | None:
        record = await self.conn.fetchrow('SELECT * FROM linear_prompts WHERE id = $1', prompt_id)
        return LinearPromptRow.model_validate(dict(record)) if record else None

    async def unhandled_prompts(self, session_id: str | None = None) -> list[LinearPromptRow]:
        records = await self.conn.fetch(
            """
            SELECT * FROM linear_prompts
            WHERE handled_at IS NULL AND ($1::text IS NULL OR session_id = $1::text)
            ORDER BY created_at, id COLLATE "C"
            """,
            session_id,
        )
        return [LinearPromptRow.model_validate(dict(r)) for r in records]

    async def set_sending(self, prompt_id: str, value: dict[str, Any]) -> None:
        await self._update('linear_prompts', prompt_id, {'sending': value})

    async def clear_sending(self, prompt_id: str) -> None:
        await self._update('linear_prompts', prompt_id, {'sending': None})

    async def finish_prompt(
        self, prompt_id: str, outcome: Outcome, handled_at: datetime, task_id: UUID | None = None
    ) -> None:
        await self._update(
            'linear_prompts', prompt_id, {'outcome': outcome, 'handled_at': handled_at, 'task_id': task_id}
        )

    # --- sessions ---

    async def insert_session(self, row: LinearSessionRow) -> bool:
        return await self._insert_new('linear_sessions', row.model_dump(), 'id')

    async def get_session(self, session_id: str) -> LinearSessionRow | None:
        record = await self.conn.fetchrow('SELECT * FROM linear_sessions WHERE id = $1', session_id)
        return LinearSessionRow.model_validate(dict(record)) if record else None

    async def set_waiting(self, session_id: str, waits_for_repo: bool, request: str | None) -> None:
        await self._update('linear_sessions', session_id, {'waits_for_repo': waits_for_repo, 'request': request})

    # --- links ---

    async def link_task(self, row: LinearLinkRow) -> None:
        sql, args = _insert('linear_tasks', row.model_dump())
        await self.conn.execute(sql, *args)

    async def get_link(self, task_id: UUID) -> LinearLinkRow | None:
        record = await self.conn.fetchrow(f'{_LINKS} WHERE task_id = $1', task_id)
        return LinearLinkRow.model_validate(dict(record)) if record else None

    async def _links(self, where: str, *args: Any) -> list[LinearLinkRow]:
        records = await self.conn.fetch(f'{_LINKS} {where} {_LINK_ORDER}', *args)
        return [LinearLinkRow.model_validate(dict(r)) for r in records]

    async def links(self) -> list[LinearLinkRow]:
        return await self._links('')

    async def links_of_session(self, session_id: str) -> list[LinearLinkRow]:
        return await self._links('WHERE session_id = $1', session_id)

    async def links_of_issue(self, issue_id: str) -> list[LinearLinkRow]:
        return await self._links('WHERE issue_id = $1', issue_id)

    async def set_seen_seq(self, task_id: UUID, seq: int) -> None:
        await self._update('linear_tasks', task_id, {'seen_seq': seq})

    # --- posts ---

    async def get_post(self, key: str) -> LinearPostRow | None:
        record = await self.conn.fetchrow('SELECT * FROM linear_posts WHERE key = $1', key)
        return LinearPostRow.model_validate(dict(record)) if record else None

    async def record_post(self, row: LinearPostRow) -> bool:
        return await self._insert_new('linear_posts', row.model_dump(), 'key')


class PgLinearRecord:
    """Over a pool of its own; or over one connection (the record's suite's: each test in a transaction it rolls
    back, shared with the store that inserts the tasks the links name)."""

    def __init__(self, pool: asyncpg.Pool | None = None, *, connection: asyncpg.Connection | None = None) -> None:
        if (pool is None) == (connection is None):
            raise ValueError('a pool or a connection')
        self.pool = pool
        self.connection = connection

    @classmethod
    async def connect(cls, url: str, *, timeout_s: float = 60.0) -> PgLinearRecord:
        """linear R2, store R4: a pool once the database answers (within `timeout_s`), then the store's migrations."""

        async def create() -> asyncpg.Pool:
            return await asyncpg.create_pool(url, min_size=1, max_size=5, init=init_connection, timeout=10)

        pool = await wait_for(create, timeout_s)
        try:
            async with pool.acquire() as conn:
                await migrate(conn)
        except BaseException:
            await pool.close()
            raise
        return cls(pool)

    @contextlib.asynccontextmanager
    async def transaction(self) -> AsyncIterator[PgLinearTx]:
        if self.connection is not None:
            async with self.connection.transaction():  # a savepoint inside the test's transaction
                yield PgLinearTx(self.connection)
            return
        assert self.pool is not None
        async with self.pool.acquire() as conn, conn.transaction():
            yield PgLinearTx(conn)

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
