"""The store (docs/specs/store.md): the runner (A1), the first migration (A2), and one suite of queries (A3) that runs
against the in-memory store in CI and against Postgres with `FACTORY_TEST_DATABASE_URL` (I2)."""

from __future__ import annotations

import contextlib
import os
import re
from collections.abc import AsyncIterator
from datetime import datetime
from typing import Any
from urllib.parse import urlsplit
from urllib.parse import urlunsplit
from uuid import UUID
from uuid import uuid4

import pytest

from shibui_runtime.factory.store import MemoryStore
from shibui_runtime.factory.store import Store
from shibui_runtime.factory.store.migrate import LOCK_KEY
from shibui_runtime.factory.store.migrate import Migration
from shibui_runtime.factory.store.migrate import MigrationError
from shibui_runtime.factory.store.migrate import migrate
from shibui_runtime.factory.store.migrate import package_migrations
from shibui_runtime.factory.store.migrate import wait_for
from tests.factory_rows import T0
from tests.factory_rows import decision_row
from tests.factory_rows import job_row
from tests.factory_rows import later
from tests.factory_rows import message_row
from tests.factory_rows import outbox_row
from tests.factory_rows import received_row
from tests.factory_rows import task_row

# --- A1: the runner, with the connection mocked ---


class FakeConnection:
    """Records the runner's statements; `applied` are the rows of schema_migrations."""

    def __init__(self, applied: list[dict[str, Any]] | None = None) -> None:
        self.applied = applied
        self.log: list[str] = []
        self.fail_on: str | None = None

    async def execute(self, query: str, *args: Any) -> str:
        if self.fail_on and self.fail_on in query:
            self.log.append('error')
            raise RuntimeError('syntax error')
        if 'INSERT INTO schema_migrations' in query:
            self.log.append(f'row {args[0]}')
        elif 'pg_advisory_lock' in query:
            self.log.append(f'lock {args[0]}')
        elif 'pg_advisory_unlock' in query:
            self.log.append('unlock')
        else:
            self.log.append(f'sql {query.split()[1] if query.startswith("--") else query[:20]}')
        return 'OK'

    async def fetch(self, query: str, *args: Any) -> list[Any]:
        assert 'FROM schema_migrations' in query
        return list(self.applied or [])

    async def fetchval(self, query: str, *args: Any) -> Any:
        assert 'to_regclass' in query
        return self.applied is not None

    @contextlib.asynccontextmanager
    async def transaction(self) -> AsyncIterator[None]:
        self.log.append('begin')
        try:
            yield
        except BaseException:
            self.log.append('rollback')
            raise
        self.log.append('commit')


MIGRATIONS = [Migration(1, 'initial', 'CREATE TABLE a ();'), Migration(2, 'more', 'CREATE TABLE b ();')]


def applied_row(m: Migration, sha: str | None = None) -> dict[str, Any]:
    return {'number': m.number, 'name': m.name, 'sha256': sha or m.sha256}


async def test_runner_applies_the_missing_files_in_order_under_the_lock() -> None:
    conn = FakeConnection()
    assert await migrate(conn, MIGRATIONS) == ['0001_initial.sql', '0002_more.sql']  # type: ignore[arg-type]
    assert conn.log == [
        f'lock {LOCK_KEY}',
        'begin',
        'sql CREATE TABLE a ();',
        'row 1',
        'commit',
        'begin',
        'sql CREATE TABLE b ();',
        'row 2',
        'commit',
        'unlock',
    ]


async def test_runner_applies_only_what_is_missing() -> None:
    conn = FakeConnection([applied_row(MIGRATIONS[0])])
    assert await migrate(conn, MIGRATIONS) == ['0002_more.sql']  # type: ignore[arg-type]
    assert conn.log[0] == f'lock {LOCK_KEY}'
    assert 'row 1' not in conn.log
    assert conn.log[-1] == 'unlock'


async def test_runner_applies_nothing_on_a_restart() -> None:
    conn = FakeConnection([applied_row(m) for m in MIGRATIONS])
    assert await migrate(conn, MIGRATIONS) == []  # type: ignore[arg-type]
    assert conn.log == [f'lock {LOCK_KEY}', 'unlock']


async def test_a_changed_applied_file_stops_the_start() -> None:
    conn = FakeConnection([applied_row(MIGRATIONS[0], sha='0' * 64)])
    with pytest.raises(MigrationError, match=r'0001_initial\.sql changed'):
        await migrate(conn, MIGRATIONS)  # type: ignore[arg-type]
    assert conn.log == [f'lock {LOCK_KEY}', 'unlock']


async def test_a_missing_applied_file_stops_the_start() -> None:
    conn = FakeConnection([applied_row(m) for m in MIGRATIONS])
    with pytest.raises(MigrationError, match=r'0002_more\.sql was applied, and its file is missing'):
        await migrate(conn, MIGRATIONS[:1])  # type: ignore[arg-type]


async def test_a_failing_migration_rolls_back_with_its_row() -> None:
    conn = FakeConnection()
    conn.fail_on = 'TABLE b'
    with pytest.raises(RuntimeError):
        await migrate(conn, MIGRATIONS)  # type: ignore[arg-type]
    assert conn.log[-4:] == ['begin', 'error', 'rollback', 'unlock']
    assert 'row 2' not in conn.log


def test_numbering_without_gaps() -> None:
    with pytest.raises(MigrationError, match='expected number 0002'):
        migrate_numbers([1, 3])
    with pytest.raises(MigrationError, match='expected number 0001'):
        migrate_numbers([2])


def migrate_numbers(numbers: list[int]) -> None:
    from shibui_runtime.factory.store.migrate import check_numbering

    check_numbering([Migration(n, f'm{n}', '') for n in numbers])


def test_the_package_migrations_are_numbered_without_gaps() -> None:
    migrations = package_migrations()
    assert [m.number for m in migrations] == list(range(1, len(migrations) + 1))
    assert migrations[0].filename == '0001_initial.sql'


async def test_wait_for_gives_up_after_the_timeout() -> None:
    calls = 0

    async def refuse() -> None:
        nonlocal calls
        calls += 1
        raise OSError('connection refused')

    with pytest.raises(OSError, match='refused'):
        await wait_for(refuse, timeout_s=0.05, pause_s=0.01)
    assert calls >= 2


# --- A2: the first migration's text ---

COLUMNS = {
    'tasks': [
        'id', 'repo', 'ref', 'template', 'state', 'phase', 'question', 'status_seq', 'cost_usd', 'source',
        'created_at', 'updated_at', 'ended_at',
    ],
    'jobs': [
        'id', 'task_id', 'kind', 'template', 'state', 'attempt', 'spec', 'session_id', 'resumes_job_id',
        'reported_session_id', 'created_at', 'published_at', 'started_at', 'ended_at', 'lease_until',
        'last_heartbeat_at', 'last_message_at', 'worker', 'claude_version', 'heartbeat_s', 'result', 'failure_reason',
        'failure_detail', 'cost_usd', 'num_turns', 'duration_s', 'artifact_keys', 'warnings', 'second_worker',
        'second_run_ended',
    ],
    'messages': ['id', 'task_id', 'kind', 'text', 'approved', 'source', 'job_id', 'refused', 'created_at'],
    'received': ['id', 'queue', 'type', 'task_id', 'job_id', 'attempt', 'body', 'effect', 'received_at'],
    'outbox': ['command_id', 'task_id', 'type', 'body', 'created_at', 'published_at'],
    'schema_migrations': ['number', 'name', 'sha256', 'applied_at'],
}  # fmt: skip


def table_columns(sql: str) -> dict[str, list[str]]:
    tables = {}
    for name, body in re.findall(r'CREATE TABLE (\w+) \((.*?)\n\);', sql, re.S):
        tables[name] = [line.split()[0] for line in body.strip().splitlines() if line.strip()]
    return tables


def test_the_first_migration_creates_the_tables_with_their_columns() -> None:
    sql = package_migrations()[0].sql
    tables = table_columns(sql)
    assert set(tables) == set(COLUMNS)
    for table, columns in COLUMNS.items():
        assert set(columns) <= set(tables[table]), table
    for child in ('jobs', 'messages', 'outbox'):  # R11
        assert re.search(rf'CREATE TABLE {child} \(.*?task_id\s+uuid NOT NULL REFERENCES tasks \(id\)', sql, re.S)
    for index in ('ON tasks (created_at', 'ON jobs (task_id', "WHERE state = 'running'", "WHERE state = 'queued'"):
        assert index in sql
    assert 'ON outbox (created_at) WHERE published_at IS NULL' in sql


# --- A4 (M3): migration 0002's text ---


def test_migration_0002_adds_the_decisions_and_a_tasks_playbook() -> None:
    migration = package_migrations()[1]
    assert migration.filename == '0002_router.sql'
    sql = migration.sql
    decisions = table_columns(sql)['decisions']
    assert decisions == [
        'id', 'task_id', 'trigger', 'call', 'input', 'playbook', 'playbook_version', 'frame_version', 'model',
        'claude_version', 'output', 'failure', 'action', 'reason', 'verdict', 'job_id', 'message_id', 'cost_usd',
        'duration_s', 'created_at',
    ]  # fmt: skip
    assert re.search(r'task_id\s+uuid NOT NULL REFERENCES tasks \(id\)', sql)
    assert 'CREATE INDEX decisions_by_task ON decisions (task_id, created_at);' in sql  # R17
    # R18: the playbook, set for M2's rows before it becomes NOT NULL; their jobs get the template `job`
    added = re.findall(r'ALTER TABLE (\w+) ADD COLUMN (\w+) (\w+)', sql)
    assert added == [
        ('tasks', 'playbook', 'text'), ('tasks', 'spec', 'text'), ('tasks', 'workspace', 'jsonb'),
        ('tasks', 'decision_due_at', 'timestamptz'), ('tasks', 'decision_trigger', 'jsonb'),
        ('jobs', 'params', 'jsonb'), ('messages', 'taken_at', 'timestamptz'), ('messages', 'approves_job_id', 'uuid'),
    ]  # fmt: skip
    order = [
        'ALTER TABLE tasks ADD COLUMN playbook text;',
        "UPDATE tasks SET playbook = 'job';",
        'ALTER TABLE tasks ALTER COLUMN playbook SET NOT NULL;',
    ]
    assert [sql.index(statement) for statement in order] == sorted(sql.index(statement) for statement in order)
    assert "UPDATE jobs SET template = 'job' WHERE template IS NULL;" in sql
    assert 'ALTER TABLE tasks ALTER COLUMN template DROP NOT NULL;' in sql
    assert 'approves_job_id uuid REFERENCES jobs (id)' in sql  # R19
    assert 'ON tasks (decision_due_at) WHERE decision_due_at IS NOT NULL' in sql
    assert not re.search(r'DELETE FROM|ON DELETE|DROP TABLE', sql)  # R20: nothing deletes a row


def test_the_rows_hold_the_migrations_columns() -> None:
    """The rows (store/base.py) hold the columns 0001 and 0002 create, so both stores read and write them."""
    from shibui_runtime.factory.store.base import DECISION_COLUMNS
    from shibui_runtime.factory.store.base import JOB_COLUMNS
    from shibui_runtime.factory.store.base import MESSAGE_COLUMNS
    from shibui_runtime.factory.store.base import TASK_COLUMNS

    first, second = (m.sql for m in package_migrations()[:2])
    tables = table_columns(first) | table_columns(second)
    for table, rows in (('tasks', TASK_COLUMNS), ('jobs', JOB_COLUMNS), ('messages', MESSAGE_COLUMNS)):
        added = {
            column for t, column, _ in re.findall(r'ALTER TABLE (\w+) ADD COLUMN (\w+) (\w+)', second) if t == table
        }
        assert set(tables[table]) | added == set(rows), table
    assert set(tables['decisions']) == set(DECISION_COLUMNS)


# --- A3: the suite, against the in-memory store and (I2) against Postgres ---

TEST_DATABASE = 'factory_test'
_prepared = False


async def _prepare_test_database(url: str) -> None:
    """I2: drop and create `factory_test` once, then migrate it with the runner."""
    global _prepared
    if _prepared:
        return
    import asyncpg

    parts = urlsplit(url)
    admin = await asyncpg.connect(urlunsplit(parts._replace(path='/postgres')))
    try:
        await admin.execute(f'DROP DATABASE IF EXISTS {TEST_DATABASE} WITH (FORCE)')
        await admin.execute(f'CREATE DATABASE {TEST_DATABASE}')
    finally:
        await admin.close()
    conn = await asyncpg.connect(url)
    try:
        await migrate(conn)
    finally:
        await conn.close()
    _prepared = True


@contextlib.asynccontextmanager
async def postgres_store() -> AsyncIterator[Store]:
    url = os.environ.get('FACTORY_TEST_DATABASE_URL')
    if not url:
        pytest.skip('FACTORY_TEST_DATABASE_URL is not set: the Postgres side of the suite runs by hand (store I2)')
    if urlsplit(url).path.strip('/') != TEST_DATABASE:
        pytest.fail(f'FACTORY_TEST_DATABASE_URL must name the database {TEST_DATABASE}, never the factory own')
    import asyncpg

    from shibui_runtime.factory.store.postgres import PgStore
    from shibui_runtime.factory.store.postgres import init_connection

    await _prepare_test_database(url)
    conn = await asyncpg.connect(url)
    await init_connection(conn)
    outer = conn.transaction()
    await outer.start()
    try:
        yield PgStore(connection=conn)
    finally:
        await outer.rollback()  # no test sees another's rows
        await conn.close()


@pytest.fixture(params=['memory', 'postgres'])
async def store(request: pytest.FixtureRequest) -> AsyncIterator[Store]:
    if request.param == 'memory':
        yield MemoryStore()
        return
    async with postgres_store() as pg:
        yield pg


async def add_task(store: Store, at: datetime = T0, **fields: Any) -> UUID:
    row = task_row(at, **fields)
    async with store.transaction() as tx:
        await tx.insert_task(row)
    return row.id


async def test_the_sweep_selects_running_jobs_whose_lease_passed(store: Store) -> None:
    task = await add_task(store)
    expired = job_row(task, state='running', lease_until=later(10))
    alive = job_row(task, later(1), state='running', lease_until=later(60))
    queued = job_row(task, later(2))
    ended = job_row(task, later(3), state='finished', lease_until=later(5))
    async with store.transaction() as tx:
        for job in (expired, alive, queued, ended):
            await tx.insert_job(job)
    async with store.transaction() as tx:
        assert [j.id for j in await tx.expired_jobs(later(30))] == [expired.id]
        assert [j.id for j in await tx.running_jobs()] == [expired.id, alive.id]
        assert await tx.expired_jobs(later(5)) == []


async def test_the_second_runs_that_count_as_ended(store: Store) -> None:
    task = await add_task(store)
    common = {'heartbeat_s': 60, 'second_worker': 'w2'}
    silent = job_row(task, state='finished', last_message_at=later(0), **common)
    recent = job_row(task, later(1), state='lost', last_message_at=later(200), **common)
    running = job_row(task, later(2), state='running', last_message_at=later(0), **common)
    over = job_row(task, later(3), state='failed', last_message_at=later(0), second_run_ended=True, **common)
    async with store.transaction() as tx:
        for job in (silent, recent, running, over):
            await tx.insert_job(job)
    async with store.transaction() as tx:
        assert [j.id for j in await tx.ended_second_runs()] == [silent.id, recent.id]
        assert [j.id for j in await tx.silent_second_runs(later(301))] == [silent.id]
        assert await tx.silent_second_runs(later(300)) == []


async def test_the_unpublished_jobs_oldest_first(store: Store) -> None:
    task = await add_task(store)
    newer = job_row(task, later(5))
    older = job_row(task, later(1))
    published = job_row(task, later(2), published_at=later(3))
    running = job_row(task, later(0), state='running')
    async with store.transaction() as tx:
        for job in (newer, older, published, running):
            await tx.insert_job(job)
    async with store.transaction() as tx:
        assert [j.id for j in await tx.unpublished_jobs()] == [older.id, newer.id]
        await tx.update_job(older.id, published_at=later(9))
    async with store.transaction() as tx:
        assert [j.id for j in await tx.unpublished_jobs()] == [newer.id]


async def test_status_seq_is_incremented_in_the_changes_transaction(store: Store) -> None:
    task = await add_task(store)
    async with store.transaction() as tx:
        assert await tx.next_status_seq(task) == 0
        assert await tx.next_status_seq(task) == 1

    async def change_that_fails() -> None:
        async with store.transaction() as tx:
            assert await tx.next_status_seq(task) == 2
            await tx.update_task(task, state='done')
            raise RuntimeError('the change failed')

    with pytest.raises(RuntimeError):
        await change_that_fails()
    async with store.transaction() as tx:
        row = await tx.get_task(task)
        assert row is not None
        assert (row.status_seq, row.state) == (2, 'running')
        assert await tx.next_status_seq(task) == 2


async def test_id_prefix_on_a_uuid(store: Store) -> None:
    first = await add_task(store, id=UUID('abcd0123-0000-4000-8000-000000000001'))
    second = await add_task(store, later(1), id=UUID('abcd4567-0000-4000-8000-000000000002'))
    await add_task(store, later(2), id=UUID('ffff0000-0000-4000-8000-000000000003'), state='done')
    async with store.transaction() as tx:
        assert [t.id for t in await tx.list_tasks(id_prefix='abcd')] == [second, first]
        assert [t.id for t in await tx.list_tasks(id_prefix='ABCD0')] == [first]
        assert [t.id for t in await tx.list_tasks(id_prefix=str(first))] == [first]
        assert await tx.list_tasks(id_prefix='abce') == []
        assert [t.state for t in await tx.list_tasks(states=['done'])] == ['done']
        assert len(await tx.list_tasks(limit=2)) == 2
        with pytest.raises(ValueError, match='prefix'):
            await tx.list_tasks(id_prefix='a%')


async def test_the_latest_job_that_reported_a_session(store: Store) -> None:
    task = await add_task(store)
    s1, s2 = uuid4(), uuid4()
    first = job_row(task, state='finished', reported_session_id=s1)
    second = job_row(task, later(1), state='failed', reported_session_id=s2, failure_reason='no_structured_output')
    setup = job_row(task, later(2), state='failed', failure_reason='setup')
    async with store.transaction() as tx:
        assert await tx.latest_session_job(task) is None
        for job in (first, second, setup):
            await tx.insert_job(job)
    async with store.transaction() as tx:
        latest = await tx.latest_session_job(task)
        assert latest is not None
        assert latest.id == second.id
        # a later job found s2 missing: it is passed over
        await tx.insert_job(job_row(task, later(3), state='failed', session_id=s2, failure_reason='session_restore'))
    async with store.transaction() as tx:
        latest = await tx.latest_session_job(task)
        assert latest is not None
        assert latest.id == first.id
        assert (await tx.latest_jobs([task]))[task].failure_reason == 'session_restore'


async def test_nul_is_replaced_before_it_is_written(store: Store) -> None:
    task = await add_task(store, question='why\x00', template={'prompt\x00': 'a\x00b'})
    job = job_row(task, failure_detail='stderr \x00 end', result={'k\x00': ['v\x00']}, warnings=['w\x00'])
    async with store.transaction() as tx:
        await tx.insert_job(job)
        await tx.update_job(job.id, failure_reason='claude_error', failure_detail='late \x00')
        await tx.insert_message(message_row(task, text='hi\x00'))
        await tx.insert_received(received_row(task_id=task, body={'detail': 'x\x00y'}))
        await tx.update_task(task, question='still \x00')
    async with store.transaction() as tx:
        row = await tx.get_task(task)
        assert row is not None
        assert row.question == 'still �'
        assert row.template == {'prompt�': 'a�b'}
        stored = await tx.get_job(job.id)
        assert stored is not None
        assert stored.failure_detail == 'late �'
        assert stored.result == {'k�': ['v�']}
        assert stored.warnings == ['w�']
        assert (await tx.messages_of_task(task))[0].text == 'hi�'


async def test_received_takes_an_id_once(store: Store) -> None:
    row = received_row()
    async with store.transaction() as tx:
        assert await tx.insert_received(row) is True
        assert await tx.insert_received(row.model_copy(update={'type': 'finished'})) is False
        await tx.set_received_effect(row.id, 'after_end')
    async with store.transaction() as tx:
        stored = await tx.get_received(row.id)
        assert stored is not None
        assert (stored.type, stored.effect) == ('heartbeat', 'after_end')


async def test_the_outbox_oldest_first(store: Store) -> None:
    task = await add_task(store)
    newer, older = outbox_row(task, later(2)), outbox_row(task, later(1), type='cancel')
    async with store.transaction() as tx:
        await tx.insert_outbox(newer)
        await tx.insert_outbox(older)
    async with store.transaction() as tx:
        assert [r.command_id for r in await tx.unpublished_commands()] == [older.command_id, newer.command_id]
        await tx.mark_published(older.command_id, later(3))
    async with store.transaction() as tx:
        assert [r.command_id for r in await tx.unpublished_commands()] == [newer.command_id]


async def test_jobs_and_messages_in_order(store: Store) -> None:
    task = await add_task(store)
    other = await add_task(store)
    jobs = [job_row(task, later(2)), job_row(task, later(1)), job_row(other, later(3))]
    async with store.transaction() as tx:
        for job in jobs:
            await tx.insert_job(job)
        await tx.insert_message(message_row(task, later(2), kind='reply', job_id=jobs[0].id))
        await tx.insert_message(message_row(task, later(1)))
    async with store.transaction() as tx:
        assert [j.id for j in await tx.jobs_of_task(task)] == [jobs[1].id, jobs[0].id]
        assert [m.kind for m in await tx.messages_of_task(task)] == ['prompt', 'reply']
        latest = await tx.latest_jobs([task, other])
        assert (latest[task].id, latest[other].id) == (jobs[0].id, jobs[2].id)
        message = (await tx.messages_of_task(task))[1]
        await tx.update_message(message.id, refused=True)
        assert (await tx.get_message(message.id)).refused is True  # type: ignore[union-attr]


async def test_a_failed_transaction_writes_nothing(store: Store) -> None:
    task = await add_task(store)

    async def change_that_fails() -> None:
        async with store.transaction() as tx:
            await tx.insert_job(job_row(task))
            raise RuntimeError('boom')

    with pytest.raises(RuntimeError):
        await change_that_fails()
    async with store.transaction() as tx:
        assert await tx.jobs_of_task(task) == []
        assert await tx.get_task(uuid4()) is None


# --- A3 (M3): the decisions, the decisions due, a reply taken ---


async def test_a_decision_is_written_and_read_back_with_its_input(store: Store) -> None:
    task = await add_task(store)
    job = job_row(task, later(1), template='count', params={'title': 'x'})
    question = message_row(task, later(2), kind='question', text='Approve?', source='factory', approves_job_id=job.id)
    broken = decision_row(task, later(3), call=1, verdict='template: forbidden is not among the templates')
    applied = decision_row(
        task,
        later(4),
        call=2,
        input={'task': {'id': str(task)}, 'history': [{'template': 'count', 'result': {'files': 9}}], 'note': '\x00'},
        output={'action': 'ask_user', 'reason': 'the count is ready', 'question': 'Approve?'},
        action='ask_user',
        reason='the count is ready',
        verdict='ok',
        message_id=question.id,
        cost_usd=0.0009,
        duration_s=2.4,
    )
    async with store.transaction() as tx:
        await tx.insert_job(job)
        await tx.insert_message(question)
        await tx.insert_decision(applied)
        await tx.insert_decision(broken)
    async with store.transaction() as tx:
        rows = await tx.decisions_of_task(task)
        assert [r.id for r in rows] == [broken.id, applied.id]
        assert rows[1].input == {
            'task': {'id': str(task)},
            'history': [{'template': 'count', 'result': {'files': 9}}],
            'note': '\ufffd',
        }
        assert rows[1].model_dump(exclude={'input'}) == applied.model_dump(exclude={'input'})
        assert (rows[0].output, rows[0].action, rows[0].verdict) == (None, None, broken.verdict)
        stored_job = await tx.get_job(job.id)
        assert stored_job is not None
        assert stored_job.params == {'title': 'x'}
        stored_question = await tx.get_message(question.id)
        assert stored_question is not None
        assert stored_question.approves_job_id == job.id
        assert await tx.decisions_of_task(uuid4()) == []


async def test_an_approval_of_a_job_that_does_not_exist_and_a_third_call_are_refused(store: Store) -> None:
    """R19: `approves_job_id` references a job (0002's foreign key), on insert and update, in both stores; R17: a
    decision's `call` is 1 or 2 (0002's CHECK)."""
    import asyncpg

    refused = (ValueError, asyncpg.ForeignKeyViolationError)
    task = await add_task(store)
    question = message_row(task, later(1), kind='question', text='Approve?', source='factory', approves_job_id=uuid4())
    with pytest.raises(refused):
        async with store.transaction() as tx:
            await tx.insert_message(question)
    approval = message_row(task, later(2), kind='approval', text='Go.', approved=True)
    async with store.transaction() as tx:
        await tx.insert_message(approval)
    with pytest.raises(refused):
        async with store.transaction() as tx:
            await tx.update_message(approval.id, approves_job_id=uuid4())
    async with store.transaction() as tx:
        assert [m.id for m in await tx.messages_of_task(task)] == [approval.id]
        stored = await tx.get_message(approval.id)
        assert stored is not None
        assert stored.approves_job_id is None
    with pytest.raises(ValueError, match='call'):
        decision_row(task, later(3), call=3)
    job = job_row(task, later(4))
    async with store.transaction() as tx:
        await tx.insert_job(job)
        await tx.update_message(approval.id, approves_job_id=str(job.id))  # an ID as text, as both stores take it
    async with store.transaction() as tx:
        stored = await tx.get_message(approval.id)
        assert stored is not None
        assert stored.approves_job_id == job.id


async def test_the_tasks_with_a_decision_due_oldest_first(store: Store) -> None:
    trigger = {'received_id': str(uuid4())}
    later_due = await add_task(store, decision_due_at=later(20), decision_trigger=trigger)
    none_due = await add_task(store, later(1))
    first_due = await add_task(
        store, later(2), decision_due_at=later(10), decision_trigger={'job_id': 'x', 'attempt': 1}
    )
    async with store.transaction() as tx:
        due = await tx.due_tasks()
        assert [t.id for t in due] == [first_due, later_due]
        assert due[1].decision_trigger == trigger
        await tx.update_task(first_due, decision_due_at=None, decision_trigger=None)
    async with store.transaction() as tx:
        assert [t.id for t in await tx.due_tasks()] == [later_due]
        assert none_due not in [t.id for t in await tx.due_tasks()]


async def test_a_reply_taken_and_a_tasks_playbook_fields(store: Store) -> None:
    pin = {'commit': 'a' * 40, 'path': 'SHARED.md'}
    task = await add_task(store, playbook='question', template=None, spec='the task', workspace=pin)
    reply = message_row(task, later(1), kind='reply', text='go on')
    async with store.transaction() as tx:
        await tx.insert_message(reply)
        assert (await tx.get_message(reply.id)).taken_at is None  # type: ignore[union-attr]
        await tx.update_message(reply.id, taken_at=later(2))
        await tx.update_task(task, spec='the settled spec', phase='shape')
    async with store.transaction() as tx:
        assert (await tx.get_message(reply.id)).taken_at == later(2)  # type: ignore[union-attr]
        row = await tx.get_task(task)
        assert row is not None
        assert (row.playbook, row.template, row.spec, row.workspace, row.phase) == (
            'question',
            None,
            'the settled spec',
            pin,
            'shape',
        )


async def test_the_memory_store_can_be_unavailable() -> None:
    store = MemoryStore()
    store.unavailable = ConnectionError('down')
    with pytest.raises(ConnectionError):
        async with store.transaction():
            pass
    with pytest.raises(Exception, match='does not answer'):
        await store.ping()


def test_t0_is_aware() -> None:
    assert T0.tzinfo is not None
