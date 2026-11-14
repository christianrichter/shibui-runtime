"""The store (docs/specs/store.md): the runner (A1), the migrations' texts (A2, A4, A5, A6, A9), and one suite of
queries (A3) that runs against the in-memory store in CI and against Postgres with `FACTORY_TEST_DATABASE_URL` (I2),
where 0003 also runs on rows as 0002 left them (A5)."""

from __future__ import annotations

import contextlib
import re
from collections.abc import AsyncIterator
from datetime import datetime
from typing import Any
from uuid import UUID
from uuid import uuid4

import pytest

from shibui_runtime.factory.store import JobRow
from shibui_runtime.factory.store import MemoryStore
from shibui_runtime.factory.store import ReceivedRow
from shibui_runtime.factory.store import Store
from shibui_runtime.factory.store.migrate import LOCK_KEY
from shibui_runtime.factory.store.migrate import Migration
from shibui_runtime.factory.store.migrate import MigrationError
from shibui_runtime.factory.store.migrate import migrate
from shibui_runtime.factory.store.migrate import package_migrations
from shibui_runtime.factory.store.migrate import wait_for
from tests.factory_pg import database_url
from tests.factory_pg import postgres_store
from tests.factory_rows import I2_JOBS
from tests.factory_rows import I2_OWN
from tests.factory_rows import I2_RECORDED
from tests.factory_rows import T0
from tests.factory_rows import decision_row
from tests.factory_rows import i2_rows
from tests.factory_rows import job_row
from tests.factory_rows import later
from tests.factory_rows import message_row
from tests.factory_rows import outbox_row
from tests.factory_rows import received_row
from tests.factory_rows import session_job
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
    """The rows (store/base.py) hold the columns every migration creates or adds, so both stores read and write
    them."""
    from shibui_runtime.factory.store.base import DECISION_COLUMNS
    from shibui_runtime.factory.store.base import JOB_COLUMNS
    from shibui_runtime.factory.store.base import MESSAGE_COLUMNS
    from shibui_runtime.factory.store.base import TASK_COLUMNS

    texts = [m.sql for m in package_migrations()]
    tables: dict[str, list[str]] = {}
    for sql in texts:
        tables |= table_columns(sql)
    added = [found for sql in texts for found in re.findall(r'ALTER TABLE (\w+) ADD COLUMN (\w+) ', sql)]
    for table, rows in (('tasks', TASK_COLUMNS), ('jobs', JOB_COLUMNS), ('messages', MESSAGE_COLUMNS)):
        assert set(tables[table]) | {column for t, column in added if t == table} == set(rows), table
    assert set(tables['decisions']) == set(DECISION_COLUMNS)


# --- A5: migration 0003's text (store D8) ---


def test_migration_0003_recomputes_the_own_costs() -> None:
    """store A5: the column; the refusals, each naming the job; the reported totals, from `received` for a row started
    twice; the bases by orchestrator R18 from those totals alone; the clamped own costs; the tasks' costs."""
    migration = package_migrations()[2]
    assert migration.filename == '0003_own_cost.sql'
    sql = migration.sql
    assert re.findall(r'ALTER TABLE (\w+) ADD COLUMN (\w+) ([\w ]+);', sql) == [
        ('jobs', 'session_cost_usd', 'double precision')
    ]
    steps = [
        'ALTER TABLE jobs ADD COLUMN session_cost_usd',
        'DO $$',
        'UPDATE jobs SET session_cost_usd = cost_usd WHERE second_final_at IS NULL;',
        'UPDATE jobs j SET session_cost_usd = (',
        '-- 3b.',
        'WITH sessions AS (',
        'UPDATE jobs j SET cost_usd = own.cost FROM own WHERE j.id = own.id;',
        'UPDATE tasks t SET cost_usd =',
    ]
    assert [sql.index(step) for step in steps] == sorted(sql.index(step) for step in steps)
    # the refusals: no final message for a row started twice, a third final, and sessions the spec doesn't explain of a
    # job with a total, checked once the totals are set (a job without one is never read, review round 1)
    assert len(re.findall(r"RAISE EXCEPTION '0003: job % [^']+', bad;", sql)) == 4
    sessions = sql[sql.index('-- 3b.') : sql.index('WITH sessions AS (')]
    assert sessions.count('WHERE j.session_cost_usd IS NOT NULL') == 2
    # SessionSpec's rules, before and after the forms; the casts of the second only for a job with a total (round 5)
    explained = "RAISE EXCEPTION '0003: job % has a total and a session its spec does not explain', bad;"
    assert sessions.count(explained) == 2
    assert 'WHEN j.session_cost_usd IS NULL OR' in sessions
    # a session ID neither step 4's cast nor the orchestrator can read has a message of its own (review rounds 4, 5)
    assert "RAISE EXCEPTION '0003: job % has a total and a session ID, %, that the cast or the orchestrator" in sessions
    assert "(j.spec->'session'->>'source_session_id')::uuid AS source" in sql
    # a row started twice: its applied final messages of its attempt, by arrival; the first with a cost is its total
    totals = sql[sql.index('UPDATE jobs j SET session_cost_usd = (') : sql.index('WITH sessions AS (')]
    assert "r.attempt = j.attempt AND r.effect = 'applied' AND r.type IN ('finished', 'failed')" in totals
    assert "r.body->>'cost_usd' IS NOT NULL" in totals
    assert 'ORDER BY r.received_at, r.id' in totals
    assert 'WHERE j.second_final_at IS NOT NULL;' in totals
    # the base (orchestrator R18): new 0; else the newest earlier reporter of the source with a total, of the same task,
    # not the job itself; else that of the session `resumes_job_id`'s job reported; else 0
    bases = sql[sql.index('bases AS (') : sql.index('own AS (')]
    assert "CASE WHEN s.mode = 'new' THEN 0::double precision" in bases
    assert bases.count('k.task_id = s.task_id AND k.id <> s.id AND (k.created_at, k.id) < (s.created_at, s.id)') == 2
    assert 'k.reported_session_id = s.source AND k.session_cost_usd IS NOT NULL' in bases
    assert 'resumed.id = s.resumes_job_id' in bases
    assert 'k.reported_session_id = resumed.reported_session_id AND k.session_cost_usd IS NOT NULL' in bases
    assert bases.count('ORDER BY k.created_at DESC, k.id DESC') == 2
    assert 'session_cost_usd' in sql[sql.index('WITH sessions AS (') : sql.index('bases AS (')]
    assert 'k.cost_usd' not in bases  # the bases read the reported totals alone, never an own cost
    # the clamp, and a row started twice: each run's own cost against the same base
    own = sql[sql.index('own AS (') : sql.index('UPDATE jobs j SET cost_usd')]
    assert 'GREATEST(b.session_cost_usd - b.base, 0)' in own
    assert "sum(GREATEST((r.body->>'cost_usd')::double precision - b.base, 0))" in own
    # the tasks: their jobs' own costs and their router calls'
    tasks = sql[sql.index('UPDATE tasks t SET cost_usd =') :]
    assert 'sum(j.cost_usd) FROM jobs j WHERE j.task_id = t.id' in tasks
    assert 'sum(d.cost_usd) FROM decisions d WHERE d.task_id = t.id' in tasks
    assert not re.search(r'DELETE FROM|DROP |BEGIN;|COMMIT|TEMP', sql)  # one transaction, the runner's (R1)


# --- A6: migration 0004's text (R21, linear R39) ---


def test_migration_0004_adds_a_tasks_linear_issue() -> None:
    """store A6, R21, linear R39: one nullable text column on `tasks`, no default, no check, and no row changed."""
    migration = package_migrations()[3]
    assert migration.filename == '0004_linear_issue.sql'
    sql = migration.sql
    header = [line for line in sql.splitlines() if line.startswith('--')]
    assert 'linear R39, D13' in ' '.join(header)
    statements = [line for line in sql.splitlines() if line.strip() and not line.startswith('--')]
    assert statements == ['ALTER TABLE tasks ADD COLUMN linear_issue text;']
    assert not re.search(r'UPDATE |INSERT |DELETE |DROP |DEFAULT|NOT NULL|CHECK|BEGIN;|COMMIT', '\n'.join(statements))


# --- A9: migration 0006's text (R24, orchestrator R41) ---


def test_migration_0006_adds_the_stints() -> None:
    """store A9, R24, D10 (orchestrator R41, D32)."""
    migration = package_migrations()[5]
    assert migration.filename == '0006_stints.sql'
    sql = migration.sql
    header = ' '.join(line for line in sql.splitlines() if line.startswith('--'))
    assert 'store.md R24' in header
    assert 'orchestrator R41' in header
    statements = [line for line in sql.splitlines() if line.strip() and not line.startswith('--')]
    assert statements == [
        'ALTER TABLE tasks ADD COLUMN stint_started_at timestamptz;',
        'ALTER TABLE tasks ADD COLUMN stint_base_cost_usd double precision NOT NULL DEFAULT 0;',
        'ALTER TABLE messages ADD COLUMN at_limit boolean NOT NULL DEFAULT false;',
    ]
    assert not re.search(r'UPDATE |INSERT |DELETE |DROP |BEGIN;|COMMIT', '\n'.join(statements))


# --- A3: the suite, against the in-memory store and (I2) against Postgres (tests/factory_pg.py) ---


@pytest.fixture(params=['memory', 'postgres'])
async def store(request: pytest.FixtureRequest) -> AsyncIterator[Store]:
    if request.param == 'memory':
        yield MemoryStore()
        return
    async with postgres_store() as pg:
        yield pg


@pytest.mark.parametrize('ci', ['true', '1'])
def test_the_postgres_side_fails_in_ci_without_its_url(monkeypatch: pytest.MonkeyPatch, ci: str) -> None:
    """store I2. A skip in the failure's place fails this test instead of skipping it."""
    monkeypatch.delenv('FACTORY_TEST_DATABASE_URL', raising=False)
    monkeypatch.setenv('CI', ci)
    with pytest.raises((pytest.fail.Exception, pytest.skip.Exception), match='FACTORY_TEST_DATABASE_URL') as raised:
        database_url()
    assert raised.type is pytest.fail.Exception


def test_the_postgres_side_is_skipped_outside_ci_without_its_url(monkeypatch: pytest.MonkeyPatch) -> None:
    """store I2."""
    monkeypatch.delenv('FACTORY_TEST_DATABASE_URL', raising=False)
    monkeypatch.delenv('CI', raising=False)
    with pytest.raises(pytest.skip.Exception):
        database_url()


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


async def test_a_jobs_reported_total_is_written_and_read_back(store: Store) -> None:
    """store A3, R7, D8: `session_cost_usd`, the total a job reported, beside its own cost; empty until it reports."""
    task = await add_task(store)
    reported = job_row(task, state='finished', cost_usd=0.5, session_cost_usd=2.25)
    pending = job_row(task, later(1))
    async with store.transaction() as tx:
        await tx.insert_job(reported)
        await tx.insert_job(pending)
    async with store.transaction() as tx:
        stored = await tx.get_job(reported.id)
        assert stored is not None
        assert (stored.cost_usd, stored.session_cost_usd) == (0.5, 2.25)
        assert (await tx.get_job(pending.id)).session_cost_usd is None  # type: ignore[union-attr]
        await tx.update_job(pending.id, state='finished', cost_usd=0.0, session_cost_usd=1.5)
    async with store.transaction() as tx:
        rows = await tx.jobs_of_task(task)
        assert [(r.cost_usd, r.session_cost_usd) for r in rows] == [(0.5, 2.25), (0.0, 1.5)]


async def test_a_tasks_linear_issue_is_written_and_read_back(store: Store) -> None:
    """store A3, A6, R21, linear R39: the issue written with the task and read back, empty without one; no update
    sets it, so it stays as written."""
    own = await add_task(store, playbook='software-change', template=None, linear_issue='GAM-7')
    none = await add_task(store, later(1), playbook='software-change', template=None)
    async with store.transaction() as tx:
        assert (await tx.get_task(own)).linear_issue == 'GAM-7'  # type: ignore[union-attr]
        assert (await tx.get_task(none)).linear_issue is None  # type: ignore[union-attr]
        assert [(t.id, t.linear_issue) for t in await tx.list_tasks()] == [(none, None), (own, 'GAM-7')]
    with pytest.raises(ValueError, match='linear_issue'):
        async with store.transaction() as tx:
            await tx.update_task(own, linear_issue='GAM-8')
    async with store.transaction() as tx:
        await tx.update_task(own, phase='shape')  # every other change goes on as before
        row = await tx.get_task(own)
        assert row is not None
        assert (row.linear_issue, row.phase) == ('GAM-7', 'shape')


async def test_a_tasks_stint_and_a_questions_flag_are_written_and_read_back(store: Store) -> None:
    """store A3, A9, R24 (orchestrator R41, R34): a task's stint fields and a question's `at_limit`, without and with
    them."""
    task = await add_task(store, playbook='software-change', template=None, cost_usd=100.5)
    plain = message_row(task, later(1), kind='question', text='Approve?', source='factory')
    flagged = message_row(task, later(2), kind='question', text='The limit?', source='factory', at_limit=True)
    async with store.transaction() as tx:
        row = await tx.get_task(task)
        assert row is not None
        assert (row.stint_started_at, row.stint_base_cost_usd, row.stint_cost_usd) == (None, 0.0, 100.5)
        await tx.insert_message(plain)
        await tx.insert_message(flagged)
        await tx.update_task(task, stint_started_at=later(3), stint_base_cost_usd=100.0)
    async with store.transaction() as tx:
        row = await tx.get_task(task)
        assert row is not None
        assert (row.stint_started_at, row.stint_base_cost_usd, row.cost_usd) == (later(3), 100.0, 100.5)
        assert row.stint_cost_usd == pytest.approx(0.5)
        assert [m.at_limit for m in await tx.messages_of_task(task)] == [False, True]


MIGRATION_0003 = '0003_own_cost.sql'
EXPLAINED = 'has a total and a session its spec does not explain'


def migration_0003() -> str:
    return next(m.sql for m in package_migrations() if m.filename == MIGRATION_0003)


def unreadable(value: str) -> str:
    """0003's message for a session ID the cast or the orchestrator can't read, as a regular expression."""
    return re.escape(f"has a total and a session ID, {value}, that the cast or the orchestrator can't read")


def session_cases(s: UUID, copy: UUID) -> list[tuple[str, dict[str, str], bool, str | None]]:
    """store D8 (review rounds 3 to 5): spec sessions of a job with a total, each with whether the orchestrator's
    SessionSpec reads it and the refusal 0003 gives it (a regular expression; None: 0003 takes it). 0003 takes a
    session only where both SessionSpec and step 4's cast read it, so no row passes that session_base can't read."""
    every_four = '-'.join(s.hex[i : i + 4] for i in range(0, 32, 4))
    resume, new, fork = {'mode': 'resume'}, {'mode': 'new', 'session_id': str(copy)}, {'mode': 'fork'}
    readable = [str(s), str(s).upper(), s.hex, s.hex.upper(), '{' + str(s) + '}', '{' + str(s).upper() + '}']
    return [
        ('new', new, True, None),
        ('fork', {**fork, 'session_id': str(copy), 'source_session_id': str(s)}, True, None),
        ('fork without its ID', {**fork, 'source_session_id': str(s)}, True, None),
        ('resume naming its source', {**resume, 'session_id': s.hex, 'source_session_id': str(s)}, True, None),
        *[(f'resume of {f}', {**resume, 'source_session_id': f}, True, None) for f in readable],
        # SessionSpec's mode rules (round 5): each the message for a session its spec doesn't explain, before the forms
        ('an unknown mode', {'mode': 'branch', 'session_id': str(copy)}, False, EXPLAINED),
        ('new with a source', {**new, 'source_session_id': str(s)}, False, EXPLAINED),
        ('new with a bad source', {**new, 'source_session_id': 'abc'}, False, EXPLAINED),
        ('new without its ID', {'mode': 'new'}, False, EXPLAINED),
        ('resume without a source', resume, False, EXPLAINED),
        ('resume writing another', {**resume, 'session_id': str(copy), 'source_session_id': str(s)}, False, EXPLAINED),
        ('fork writing its source', {**fork, 'session_id': s.hex, 'source_session_id': str(s)}, False, EXPLAINED),
        # forms one of them can't read: the cast takes the first two, SessionSpec refuses them; SessionSpec takes urn
        ('braced hyphenless', {**resume, 'source_session_id': '{' + s.hex + '}'}, False, unreadable('{' + s.hex + '}')),
        ('hyphens after every four', {**resume, 'source_session_id': every_four}, False, unreadable(every_four)),
        ('urn', {**resume, 'source_session_id': f'urn:uuid:{s}'}, True, unreadable(f'urn:uuid:{s}')),
        ('abc', {**resume, 'source_session_id': 'abc'}, False, unreadable('abc')),
        ('a fork writing abc', {**fork, 'session_id': 'abc', 'source_session_id': str(s)}, False, unreadable('abc')),
    ]  # fmt: skip


def test_0003_takes_only_sessions_the_orchestrator_reads() -> None:
    """store A5, D8: SessionSpec's side of session_cases, offline; 0003's side runs on Postgres
    (test_0003_refuses_exactly_the_sessions_of_the_cases). And 3b's ID pattern, read from 0003 by its name, applied with
    Python's re as an offline stand-in for Postgres's: it uses no syntax the two read differently."""
    from shibui_runtime.factory import contracts as c

    match = re.search(r"!~\* '([^']+)'", migration_0003())
    assert match is not None
    pattern = match.group(1)
    for name, session, reads, refusal in session_cases(uuid4(), uuid4()):
        try:
            c.SessionSpec.model_validate(session)
            read = True
        except ValueError:
            read = False
        assert read == reads, name
        ids = [session[key] for key in ('session_id', 'source_session_id') if key in session]
        if refusal is None:  # 0003 takes nothing the orchestrator can't read, and 3b's pattern takes each of its IDs
            assert reads, name
            assert all(re.fullmatch(pattern, value, re.IGNORECASE) for value in ids), name
        elif refusal != EXPLAINED:  # refused for a form: the pattern refuses one of its IDs
            assert not all(re.fullmatch(pattern, value, re.IGNORECASE) for value in ids), name


# --- A5 on Postgres, with I2: 0003 run on rows as 0002 left them ---


@contextlib.asynccontextmanager
async def as_0002_left_them() -> AsyncIterator[tuple[Store, Any]]:
    """The test database in a transaction that is rolled back, and its connection; the rows a test writes before
    `run_0003` are as 0002 left them once `run_0003` drops the column 0003 adds."""
    async with postgres_store() as store:
        yield store, store.connection  # type: ignore[attr-defined]


async def run_0003(conn: Any) -> None:
    await conn.execute('ALTER TABLE jobs DROP COLUMN session_cost_usd')
    await conn.execute(migration_0003())


async def add_rows(store: Store, *rows: Any) -> None:
    async with store.transaction() as tx:
        for row in rows:
            if isinstance(row, JobRow):
                await tx.insert_job(row)
            elif isinstance(row, ReceivedRow):
                await tx.insert_received(row)
            else:
                await tx.insert_decision(row)


def final(
    job: JobRow, at: datetime, cost: float | None, effect: str = 'applied', kind: str = 'finished'
) -> ReceivedRow:
    return received_row(
        at, type=kind, task_id=job.task_id, job_id=job.id, attempt=job.attempt, body={'cost_usd': cost}, effect=effect
    )


async def costs(store: Store, task: UUID) -> tuple[dict[UUID, tuple[float | None, float | None]], float]:
    async with store.transaction() as tx:
        jobs = await tx.jobs_of_task(task)
        row = await tx.get_task(task)
    assert row is not None
    return {j.id: (j.session_cost_usd, j.cost_usd) for j in jobs}, row.cost_usd


async def test_0003_on_i2s_rows() -> None:
    """store A5, I4: playbooks I2's jobs as 0002 left them (each `cost_usd` the reported total) get orchestrator D30's
    own costs, and the task its jobs' own costs and its router calls'."""
    async with as_0002_left_them() as (store, conn):
        task = await add_task(store, playbook='software-change', template=None, cost_usd=I2_RECORDED + 0.03)
        rows = [
            r.model_copy(update={'state': 'finished', 'reported_session_id': r.session_id, 'cost_usd': total})
            for r, (_, _, total, _) in zip(i2_rows(task, T0), I2_JOBS, strict=True)
        ]
        calls = [decision_row(task, later(i), cost_usd=0.01) for i in range(3)]
        await add_rows(store, *rows, *calls)
        await run_0003(conn)
        jobs, task_cost = await costs(store, task)
        for row, (template, _, total, own) in zip(rows, I2_JOBS, strict=True):
            assert jobs[row.id] == (total, pytest.approx(own, abs=1e-9)), template
        assert sum(own for _, own in jobs.values()) == pytest.approx(I2_OWN, abs=1e-9)
        assert task_cost == pytest.approx(I2_OWN + 0.03, abs=1e-9)


async def test_0003_cases() -> None:
    """store A5: each case of orchestrator R17 and R18 in 0003's SQL."""
    async with as_0002_left_them() as (store, conn):
        task = await add_task(store, playbook='software-change', template=None)
        s, copy, retried_copy, n1, n2, n3, n4 = (uuid4() for _ in range(7))
        new = session_job(task, later(1), 'new', s, state='finished', reported_session_id=s, cost_usd=1.0)
        resume = session_job(task, later(2), 'resume', s, s, state='finished', reported_session_id=s, cost_usd=1.5)
        # a fork of `new`'s session, whose newest reporter is `resume`
        fork = session_job(
            task, later(3), 'fork', copy, s, resumes_job_id=new.id, state='finished', reported_session_id=copy,
            cost_usd=1.7,
        )  # fmt: skip
        # orchestrator R29's resume retry of a fork, which nobody reported: the base of the session its
        # `resumes_job_id` reported
        retry_fork = session_job(
            task, later(4), 'resume', retried_copy, retried_copy, attempt=2, resumes_job_id=new.id, state='finished',
            reported_session_id=retried_copy, cost_usd=1.6,
        )  # fmt: skip
        no_cost = session_job(
            task, later(5), 'resume', s, s, state='failed', reported_session_id=s, failure_reason='claude_error'
        )
        after_no_cost = session_job(
            task, later(6), 'resume', s, s, state='finished', reported_session_id=s, cost_usd=2.0
        )
        clamped = session_job(task, later(7), 'resume', s, s, state='finished', reported_session_id=s, cost_usd=1.2)
        twice = session_job(
            task, later(8), 'resume', s, s, state='finished', reported_session_id=s, cost_usd=2.3 + 2.6,
            second_worker='w2', second_run_ended=True, second_final_at=later(30),
        )  # fmt: skip
        first_without = session_job(
            task, later(9), 'new', n1, state='failed', reported_session_id=n1, cost_usd=0.4, second_worker='w2',
            second_run_ended=True, second_final_at=later(31),
        )  # fmt: skip
        single = session_job(
            task, later(10), 'new', n2, state='finished', reported_session_id=n2, cost_usd=0.3, second_worker='w2',
            second_run_ended=True, second_final_at=later(32),
        )  # fmt: skip
        no_costs = session_job(
            task, later(11), 'new', n3, state='finished', reported_session_id=n3, cost_usd=0.0, second_worker='w2',
            second_run_ended=True, second_final_at=later(33),
        )  # fmt: skip
        retry_new = session_job(
            task, later(12), 'resume', n4, n4, attempt=2, state='finished', reported_session_id=n4, cost_usd=0.9
        )
        queued = session_job(task, later(13), 'resume', s, s)
        # a fork's source without a total, which reported a session other than the one it writes to: a retry of the
        # fork reads only that reported session, the one the fork continued, and finds its newest total (review round 2)
        source_own, source_reported, fork_copy = uuid4(), uuid4(), uuid4()
        source = session_job(
            task, later(14), 'new', source_own, state='failed', reported_session_id=source_reported,
            failure_reason='claude_error',
        )  # fmt: skip
        source_resume = session_job(
            task, later(15), 'resume', source_reported, source_reported, resumes_job_id=source.id, state='finished',
            reported_session_id=source_reported, cost_usd=0.6,
        )  # fmt: skip
        retry_of_its_fork = session_job(
            task, later(16), 'resume', fork_copy, fork_copy, attempt=2, resumes_job_id=source.id, state='finished',
            reported_session_id=fork_copy, cost_usd=0.75,
        )  # fmt: skip
        received = [
            final(twice, later(20), 2.3),
            final(twice, later(21), 2.6, kind='failed'),
            final(twice, later(22), 9.0, effect='after_end'),  # a third, after the end: not counted
            final(twice, later(19), 7.0, effect='stale_attempt'),
            final(first_without, later(23), None, kind='failed'),
            final(first_without, later(24), 0.4),
            final(single, later(25), 0.3),
            final(no_costs, later(26), None),
            final(no_costs, later(27), None),
        ]
        jobs = [new, resume, fork, retry_fork, no_cost, after_no_cost, clamped, twice, first_without, single]
        forked = [source, source_resume, retry_of_its_fork]
        await add_rows(store, *jobs, no_costs, retry_new, queued, *forked, *received, decision_row(task, cost_usd=0.05))
        await run_0003(conn)
        found, task_cost = await costs(store, task)
        assert found[new.id] == (1.0, 1.0)
        assert found[resume.id] == (1.5, pytest.approx(0.5))
        assert found[fork.id] == (1.7, pytest.approx(0.2))  # its source's newest reporter, `resume`
        assert found[retry_fork.id] == (1.6, pytest.approx(0.1))  # `new`'s session: `resume`'s total
        assert found[no_cost.id] == (None, None)
        assert found[after_no_cost.id] == (2.0, pytest.approx(0.5))  # the reporter without a cost passed over
        assert found[clamped.id] == (1.2, 0.0)  # its base, 2.0, is above its total
        assert found[twice.id] == (2.3, pytest.approx((2.3 - 1.2) + (2.6 - 1.2)))  # each run against the same base
        assert found[first_without.id] == (0.4, pytest.approx(0.4))
        assert found[single.id] == (0.3, pytest.approx(0.3))
        assert found[no_costs.id] == (None, 0.0)  # kept as it was
        # orchestrator R29's resume retry of a new session: base 0
        assert found[retry_new.id] == (0.9, pytest.approx(0.9))
        assert found[queued.id] == (None, None)
        assert found[source.id] == (None, None)
        assert found[source_resume.id] == (0.6, pytest.approx(0.6))  # no total for its session before it
        assert found[retry_of_its_fork.id] == (0.75, pytest.approx(0.15))  # `source_resume`'s, of the forked session
        own = sum(cost for _, cost in found.values() if cost is not None)
        assert task_cost == pytest.approx(own + 0.05)


async def test_0003_refuses_the_data_it_does_not_cover() -> None:
    """store A5, D8: a row started twice without its final messages, a third final message, or a job with a total whose
    sessions its spec doesn't explain stop the migration with an error that names the job; nothing is applied. A job
    without a total, whatever its sessions, doesn't stop it, and keeps its empty cost (review round 1). Each kind of
    session 0003 refuses: test_0003_refuses_exactly_the_sessions_of_the_cases."""
    import asyncpg

    async with as_0002_left_them() as (store, conn):
        task = await add_task(store)
        s = uuid4()
        twice = job_row(task, state='finished', second_worker='w2', second_final_at=later(5), cost_usd=0.2)
        other = job_row(task, state='finished', reported_session_id=uuid4(), cost_usd=0.1)
        no_source = job_row(task, spec={'job_id': 'x', 'session': {'mode': 'resume'}}, session_id=s, cost_usd=0.2)
        third = job_row(task, state='finished', cost_usd=0.3)
        explained = EXPLAINED
        cases = [
            ([twice], 'was started twice and has no final message'),
            ([other], explained),
            ([no_source], explained),
            ([third, final(third, later(1), 0.1), final(third, later(2), 0.2)], 'has more than one final message'),
        ]
        for rows, text in cases:

            async def refused(rows: list[Any] = rows) -> None:
                async with conn.transaction():  # a savepoint: the rows, the dropped column and 0003 roll back
                    await add_rows(store, *rows)
                    await run_0003(conn)

            with pytest.raises(asyncpg.RaiseError, match=f'0003: job {rows[0].id} {text}'):
                await refused()
            async with store.transaction() as tx:
                assert await tx.jobs_of_task(task) == []  # rolled back, the column again as 0003 found it
        # the same sessions without a total: 0003 goes through, and their costs stay empty
        quiet = [
            other.model_copy(update={'id': uuid4(), 'state': 'failed', 'cost_usd': None}),
            no_source.model_copy(update={'id': uuid4(), 'cost_usd': None}),
            job_row(task, spec={'job_id': 'y', 'session': {'mode': 'unknown'}}, state='lost'),
        ]
        await add_rows(store, *quiet)
        await run_0003(conn)
        found, task_cost = await costs(store, task)
        assert found == {row.id: (None, None) for row in quiet}
        assert task_cost == 0.0


async def test_0003_refuses_exactly_the_sessions_of_the_cases() -> None:
    """store A5, D8 (review rounds 3 to 5): each of session_cases on a finished job with a total, in 0003 on Postgres,
    whose regular expressions are the ones that apply 3b's pattern: taken, or refused with its message, naming the job.
    The cast reads each readable form as the session and refuses `urn:uuid:`, which SessionSpec takes."""
    import asyncpg

    async with as_0002_left_them() as (store, conn):
        s, copy = uuid4(), uuid4()
        for _, session, _, refusal in session_cases(s, copy):
            source = session.get('source_session_id')
            if refusal is None and source is not None:
                assert await conn.fetchval('SELECT $1::text::uuid', source) == s, source
        with pytest.raises(asyncpg.InvalidTextRepresentationError):
            async with conn.transaction():
                await conn.fetchval('SELECT $1::text::uuid', f'urn:uuid:{s}')
        task = await add_task(store)
        for _, session, _, refusal in session_cases(s, copy):
            job = job_row(
                task, spec={'job_id': 'c', 'session': session}, session_id=s, state='finished', reported_session_id=s,
                cost_usd=0.2,
            )  # fmt: skip

            async def apply(job: JobRow = job) -> None:
                async with conn.transaction():  # a savepoint: the row, the dropped column and 0003 roll back
                    await add_rows(store, job)
                    await run_0003(conn)
                    raise LookupError('taken')  # rolled back as well

            if refusal is None:
                with pytest.raises(LookupError, match='taken'):
                    await apply()
            else:
                with pytest.raises(asyncpg.RaiseError, match=f'0003: job {job.id} {refusal}'):
                    await apply()


async def test_0003_bases_of_a_source_in_another_form() -> None:
    """store A5, D8 (review round 3): a source written without hyphens, or in braces and capitals, names the same
    session, so its base is that session's newest total."""
    async with as_0002_left_them() as (store, conn):
        task = await add_task(store)
        s, copy = uuid4(), uuid4()
        reporter = session_job(task, later(1), 'new', s, state='finished', reported_session_id=s, cost_usd=1.0)
        hyphenless = job_row(
            task, later(2), spec={'job_id': 'h', 'session': {'mode': 'resume', 'source_session_id': s.hex}},
            session_id=s, state='finished', reported_session_id=s, cost_usd=1.4,
        )  # fmt: skip
        braced = {'mode': 'fork', 'session_id': str(copy), 'source_session_id': '{' + str(s).upper() + '}'}
        fork = job_row(
            task, later(3), spec={'job_id': 'b', 'session': braced}, session_id=copy, state='finished',
            reported_session_id=copy, cost_usd=1.6,
        )  # fmt: skip
        await add_rows(store, reporter, hyphenless, fork)
        await run_0003(conn)
        found, task_cost = await costs(store, task)
        assert found[reporter.id] == (1.0, 1.0)
        assert found[hyphenless.id] == (1.4, pytest.approx(0.4))
        assert found[fork.id] == (1.6, pytest.approx(0.2))  # the newest total of `s`, the hyphenless resume's
        assert task_cost == pytest.approx(1.6)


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
