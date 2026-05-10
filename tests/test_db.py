"""Tests for the TaskStore module.

These tests mock asyncpg to verify that TaskStore methods issue the
correct queries with the correct parameters, without requiring a live
PostgreSQL instance.
"""

from __future__ import annotations

from unittest.mock import AsyncMock
from unittest.mock import MagicMock
from unittest.mock import patch

from shibui_runtime.common.db import TaskStore
from shibui_runtime.common.envelope import TaskEnvelope


def _make_envelope(
    cid: str = 'task-test-abc',
    workflow: str = 'plan-implement-review',
    stage: str = 'plan',
    session_id: str | None = None,
) -> TaskEnvelope:
    return TaskEnvelope(
        correlation_id=cid,
        workflow=workflow,
        stage=stage,
        original_prompt='test prompt',
        session_id=session_id,
    )


class _FakeAcquire:
    """Async context manager stand-in for pool.acquire()."""

    def __init__(self, conn):
        self._conn = conn

    async def __aenter__(self):
        return self._conn

    async def __aexit__(self, *exc):
        return False


def _make_store() -> tuple[TaskStore, AsyncMock]:
    """Create a TaskStore with a mocked pool. Returns (store, mock_conn)."""
    mock_conn = AsyncMock()
    mock_pool = MagicMock()
    mock_pool.acquire.return_value = _FakeAcquire(mock_conn)
    mock_pool.close = AsyncMock()
    store = TaskStore.__new__(TaskStore)
    store._pool = mock_pool
    return store, mock_conn


async def test_create_task_issues_insert():
    store, conn = _make_store()
    envelope = _make_envelope()

    await store.create_task(envelope)

    conn.execute.assert_awaited_once()
    sql = conn.execute.call_args.args[0]
    assert 'INSERT INTO tasks' in sql
    assert 'ON CONFLICT' in sql
    assert conn.execute.call_args.args[1] == 'task-test-abc'


async def test_update_stage_started():
    store, conn = _make_store()

    await store.update_stage_started('task-123', 'implement', 2)

    conn.execute.assert_awaited_once()
    sql = conn.execute.call_args.args[0]
    assert "status = 'running'" in sql
    assert conn.execute.call_args.args[1] == 'task-123'
    assert conn.execute.call_args.args[2] == 'implement'
    assert conn.execute.call_args.args[3] == 2


async def test_update_completed():
    store, conn = _make_store()
    envelope = _make_envelope(session_id='sess-xyz')

    await store.update_completed('task-123', envelope)

    conn.execute.assert_awaited_once()
    sql = conn.execute.call_args.args[0]
    assert "status = 'complete'" in sql
    assert 'completed_at' in sql


async def test_update_failed_with_error():
    store, conn = _make_store()
    envelope = _make_envelope()

    await store.update_failed('task-123', envelope, error='tool not called')

    conn.execute.assert_awaited_once()
    sql = conn.execute.call_args.args[0]
    assert "status = 'failed'" in sql
    assert conn.execute.call_args.args[-1] == 'tool not called'


async def test_update_response_sets_awaiting_input():
    store, conn = _make_store()
    envelope = _make_envelope()
    chat_entry = {'role': 'assistant', 'content': 'what do you think?'}

    await store.update_response('task-123', envelope, chat_entry)

    conn.execute.assert_awaited_once()
    sql = conn.execute.call_args.args[0]
    assert 'awaiting_input = TRUE' in sql
    assert 'chat_history' in sql


async def test_update_reply_sent_clears_awaiting():
    store, conn = _make_store()
    envelope = _make_envelope()
    chat_entry = {'role': 'user', 'content': 'looks good'}

    await store.update_reply_sent('task-123', envelope, chat_entry)

    conn.execute.assert_awaited_once()
    sql = conn.execute.call_args.args[0]
    assert 'awaiting_input = FALSE' in sql


async def test_delete_task():
    store, conn = _make_store()

    await store.delete_task('task-123')

    conn.execute.assert_awaited_once()
    sql = conn.execute.call_args.args[0]
    assert 'DELETE FROM tasks' in sql
    assert conn.execute.call_args.args[1] == 'task-123'


async def test_prune_tasks():
    store, conn = _make_store()
    conn.fetch.return_value = [{'correlation_id': 'task-old-1'}, {'correlation_id': 'task-old-2'}]

    deleted = await store.prune_tasks(7)

    conn.fetch.assert_awaited_once()
    sql = conn.fetch.call_args.args[0]
    assert 'DELETE FROM tasks' in sql
    assert "status IN ('complete', 'failed')" in sql
    assert deleted == ['task-old-1', 'task-old-2']


async def test_get_task():
    store, conn = _make_store()
    conn.fetchrow.return_value = {'correlation_id': 'task-123', 'status': 'running'}

    row = await store.get_task('task-123')

    conn.fetchrow.assert_awaited_once()
    assert row['correlation_id'] == 'task-123'


async def test_list_tasks():
    store, conn = _make_store()
    conn.fetch.return_value = [
        {'correlation_id': 'task-1'},
        {'correlation_id': 'task-2'},
    ]

    rows = await store.list_tasks(limit=50)

    conn.fetch.assert_awaited_once()
    sql = conn.fetch.call_args.args[0]
    assert 'ORDER BY created_at DESC' in sql
    assert conn.fetch.call_args.args[1] == 50
    assert len(rows) == 2


async def test_find_by_prefix():
    store, conn = _make_store()
    conn.fetch.return_value = [{'correlation_id': 'task-abc-123'}]

    rows = await store.find_by_prefix('task-abc')

    conn.fetch.assert_awaited_once()
    assert conn.fetch.call_args.args[1] == 'task-abc%'
    assert len(rows) == 1


async def test_ensure_schema_reads_migration_file():
    store, conn = _make_store()

    await store.ensure_schema()

    assert conn.execute.await_count == 2
    sqls = [call.args[0] for call in conn.execute.call_args_list]
    assert any('CREATE TABLE IF NOT EXISTS tasks' in s for s in sqls)
    assert any('ADD COLUMN IF NOT EXISTS tags' in s for s in sqls)


async def test_create_factory():
    """TaskStore.create() creates a pool and runs ensure_schema."""
    mock_conn = AsyncMock()
    mock_pool = MagicMock()
    mock_pool.acquire.return_value = _FakeAcquire(mock_conn)
    mock_pool.close = AsyncMock()

    with patch('shibui_runtime.common.db.asyncpg.create_pool', new_callable=AsyncMock, return_value=mock_pool):
        store = await TaskStore.create('postgresql://test:test@localhost/test')

    assert store._pool is mock_pool
    assert mock_conn.execute.await_count == 2
