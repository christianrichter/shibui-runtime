"""Async PostgreSQL task store. Shared by worker and clients."""

from __future__ import annotations

import logging
from datetime import UTC
from datetime import datetime
from importlib import resources
from typing import Any

import asyncpg

from shibui_runtime.common.constants import DATABASE_URL
from shibui_runtime.common.envelope import TaskEnvelope

log = logging.getLogger(__name__)


class TaskStore:
    """Centralised task state backed by PostgreSQL."""

    def __init__(self, pool: asyncpg.Pool) -> None:
        self._pool = pool

    @classmethod
    async def create(cls, dsn: str | None = None) -> TaskStore:
        pool = await asyncpg.create_pool(dsn or DATABASE_URL, min_size=1, max_size=5)
        assert pool is not None
        store = cls(pool)
        await store.ensure_schema()
        return store

    async def close(self) -> None:
        await self._pool.close()

    async def ensure_schema(self) -> None:
        migrations = resources.files('shibui_runtime.common.migrations')
        filenames = sorted(f.name for f in migrations.iterdir() if f.name.endswith('.sql'))
        async with self._pool.acquire() as conn:
            for filename in filenames:
                sql = migrations.joinpath(filename).read_text()
                await conn.execute(sql)

    # -- writes --

    async def create_task(self, envelope: TaskEnvelope, status: str = 'pending') -> None:
        async with self._pool.acquire() as conn:
            await conn.execute(
                """
                INSERT INTO tasks (
                    correlation_id, workflow, stage, status, iteration, max_iterations,
                    original_prompt, repo, session_id, envelope_json, tags, created_at
                ) VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10::jsonb, $11::jsonb, $12)
                ON CONFLICT (correlation_id) DO UPDATE SET
                    stage = EXCLUDED.stage,
                    status = EXCLUDED.status,
                    iteration = EXCLUDED.iteration,
                    envelope_json = EXCLUDED.envelope_json,
                    tags = EXCLUDED.tags,
                    updated_at = now()
                """,
                envelope.correlation_id,
                envelope.workflow,
                envelope.stage,
                status,
                envelope.iteration,
                envelope.max_iterations,
                envelope.original_prompt,
                envelope.repo,
                envelope.session_id,
                envelope.model_dump_json(),
                _json_str(envelope.tags),
                datetime.now(UTC),
            )

    async def update_stage_started(self, cid: str, stage: str, iteration: int) -> None:
        async with self._pool.acquire() as conn:
            await conn.execute(
                """
                UPDATE tasks
                SET stage = $2, iteration = $3, status = 'running', updated_at = now()
                WHERE correlation_id = $1
                """,
                cid,
                stage,
                iteration,
            )

    async def update_stage_completed(self, cid: str, envelope: TaskEnvelope) -> None:
        async with self._pool.acquire() as conn:
            await conn.execute(
                """
                UPDATE tasks
                SET stage = $2, iteration = $3, session_id = $4,
                    envelope_json = $5::jsonb, status = 'running', updated_at = now()
                WHERE correlation_id = $1
                """,
                cid,
                envelope.stage,
                envelope.iteration,
                envelope.session_id,
                envelope.model_dump_json(),
            )

    async def update_completed(self, cid: str, envelope: TaskEnvelope) -> None:
        async with self._pool.acquire() as conn:
            await conn.execute(
                """
                UPDATE tasks
                SET stage = $2, iteration = $3, session_id = $4,
                    envelope_json = $5::jsonb, status = 'complete',
                    updated_at = now(), completed_at = now()
                WHERE correlation_id = $1
                """,
                cid,
                envelope.stage,
                envelope.iteration,
                envelope.session_id,
                envelope.model_dump_json(),
            )

    async def update_failed(self, cid: str, envelope: TaskEnvelope, error: str | None = None) -> None:
        async with self._pool.acquire() as conn:
            await conn.execute(
                """
                UPDATE tasks
                SET stage = $2, iteration = $3, session_id = $4,
                    envelope_json = $5::jsonb, status = 'failed', error = $6,
                    updated_at = now(), completed_at = now()
                WHERE correlation_id = $1
                """,
                cid,
                envelope.stage,
                envelope.iteration,
                envelope.session_id,
                envelope.model_dump_json(),
                error,
            )

    async def update_response(self, cid: str, envelope: TaskEnvelope, chat_entry: dict[str, str]) -> None:
        async with self._pool.acquire() as conn:
            await conn.execute(
                """
                UPDATE tasks
                SET stage = $2, session_id = $3, envelope_json = $4::jsonb,
                    awaiting_input = TRUE, status = 'running',
                    chat_history = chat_history || $5::jsonb,
                    updated_at = now()
                WHERE correlation_id = $1
                """,
                cid,
                envelope.stage,
                envelope.session_id,
                envelope.model_dump_json(),
                _json_str(chat_entry),
            )

    async def update_reply_sent(self, cid: str, envelope: TaskEnvelope, chat_entry: dict[str, str]) -> None:
        async with self._pool.acquire() as conn:
            await conn.execute(
                """
                UPDATE tasks
                SET envelope_json = $2::jsonb, awaiting_input = FALSE, status = 'running',
                    chat_history = chat_history || $3::jsonb,
                    updated_at = now()
                WHERE correlation_id = $1
                """,
                cid,
                envelope.model_dump_json(),
                _json_str(chat_entry),
            )

    async def delete_task(self, cid: str) -> None:
        async with self._pool.acquire() as conn:
            await conn.execute('DELETE FROM tasks WHERE correlation_id = $1', cid)

    async def prune_tasks(self, older_than_days: int) -> list[str]:
        async with self._pool.acquire() as conn:
            rows = await conn.fetch(
                """
                DELETE FROM tasks
                WHERE status IN ('complete', 'failed')
                  AND completed_at < now() - make_interval(days => $1)
                RETURNING correlation_id
                """,
                older_than_days,
            )
            return [r['correlation_id'] for r in rows]

    # -- reads --

    async def get_task(self, cid: str) -> asyncpg.Record | None:
        async with self._pool.acquire() as conn:
            return await conn.fetchrow('SELECT * FROM tasks WHERE correlation_id = $1', cid)

    async def list_tasks(self, limit: int = 200) -> list[asyncpg.Record]:
        async with self._pool.acquire() as conn:
            return await conn.fetch('SELECT * FROM tasks ORDER BY created_at DESC LIMIT $1', limit)

    async def find_by_prefix(self, prefix: str) -> list[asyncpg.Record]:
        async with self._pool.acquire() as conn:
            return await conn.fetch(
                'SELECT * FROM tasks WHERE correlation_id LIKE $1 ORDER BY created_at DESC',
                f'{prefix}%',
            )


def _json_str(obj: Any) -> str:
    """Serialize a dict to a JSON string for use as a JSONB parameter."""
    import json

    return json.dumps(obj)
