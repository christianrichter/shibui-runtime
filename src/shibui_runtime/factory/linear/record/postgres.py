"""The Postgres Linear record (linear R38, D14): asyncpg and plain SQL over a pool of its own, on the store's Postgres
base (store D1, D11): an update of a row that isn't there raises `LookupError` (store R25). Its SQL names no table but
its own `linear_*` ones: everything about a task goes through the API."""

from __future__ import annotations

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
from shibui_runtime.factory.linear.record.base import TaskNotRecordedError
from shibui_runtime.factory.linear.record.base import check_update
from shibui_runtime.factory.store.database import PgDatabase
from shibui_runtime.factory.store.database import insert_sql
from shibui_runtime.factory.store.database import update_by_key

TASK_KEY = 'linear_tasks_task_id_fkey'  # D30: 0005's foreign key to `tasks`, by Postgres's default name
_LINKS = 'SELECT * FROM linear_tasks'
_LINK_ORDER = 'ORDER BY linked_at, task_id'


def _insert(table: str, row: dict[str, Any]) -> tuple[str, list[Any]]:
    if table not in TABLES:
        raise ValueError(f'{table}: not a table of the Linear record')  # D14
    return insert_sql(table, row)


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
        await update_by_key(self.conn, table, KEYS[table], key, fields)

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
        """D30: a violation of the foreign key to `tasks` (SQLSTATE 23503, its constraint `TASK_KEY`) is
        `TaskNotRecordedError`; one of the key to `linear_sessions`, the same SQLSTATE, stays asyncpg's."""
        sql, args = _insert('linear_tasks', row.model_dump())
        try:
            await self.conn.execute(sql, *args)
        except asyncpg.ForeignKeyViolationError as e:
            if e.constraint_name != TASK_KEY:
                raise
            raise TaskNotRecordedError(f'task {row.task_id} is not recorded yet') from e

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


class PgLinearRecord(PgDatabase[PgLinearTx]):
    """Over a pool of its own (`connect`: linear R2, store R4, then the store's migrations); or over one connection
    (the record's suite's: each test in a transaction it rolls back, shared with the store that inserts the tasks the
    links name)."""

    def _tx(self, conn: asyncpg.Connection) -> PgLinearTx:
        return PgLinearTx(conn)
