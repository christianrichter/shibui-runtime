"""The store (docs/specs/store.md): the runner (A1), the migrations' texts (A2, A4, A6, A9), and one suite of queries
(A3) that runs against the in-memory store in CI and against Postgres with `FACTORY_TEST_DATABASE_URL` (I2)."""

from __future__ import annotations

import contextlib
import re
from collections.abc import AsyncIterator
from collections.abc import Awaitable
from collections.abc import Callable
from datetime import datetime
from typing import Any
from uuid import UUID
from uuid import uuid4

import pytest

from shibui_runtime.factory.store import InputNameTakenError
from shibui_runtime.factory.store import InputRow
from shibui_runtime.factory.store import MemoryStore
from shibui_runtime.factory.store import Store
from shibui_runtime.factory.store import Trigger
from shibui_runtime.factory.store import Tx
from shibui_runtime.factory.store.migrate import LOCK_KEY
from shibui_runtime.factory.store.migrate import Migration
from shibui_runtime.factory.store.migrate import MigrationError
from shibui_runtime.factory.store.migrate import migrate
from shibui_runtime.factory.store.migrate import package_migrations
from shibui_runtime.factory.store.migrate import wait_for
from shibui_runtime.factory.testing import T0
from shibui_runtime.factory.testing import job_row
from shibui_runtime.factory.testing import message_row
from shibui_runtime.factory.testing import task_row
from tests.factory_pg import database_url
from tests.factory_pg import postgres_connection
from tests.factory_pg import postgres_store
from tests.factory_pg import prepared_database_url
from tests.factory_rows import decision_row
from tests.factory_rows import later
from tests.factory_rows import outbox_row
from tests.factory_rows import received_row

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
    dropped = [found for sql in texts for found in re.findall(r'ALTER TABLE (\w+) DROP COLUMN (\w+);', sql)]
    for table, rows in (('tasks', TASK_COLUMNS), ('jobs', JOB_COLUMNS), ('messages', MESSAGE_COLUMNS)):
        columns = set(tables[table]) | {column for t, column in added if t == table}
        assert columns - {column for t, column in dropped if t == table} == set(rows), table
    assert set(tables['decisions']) == set(DECISION_COLUMNS)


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


# --- A11: migration 0008 (R29, D15) ---


def test_migration_0008_rewrites_the_triggers_and_drops_the_second_runs_columns() -> None:
    """store A11, R29: its header, the four rewrites of a trigger's kind, the three drops, and nothing else."""
    migration = package_migrations()[7]
    assert migration.filename == '0008_triggers_and_second_runs.sql'
    sql = migration.sql
    header = ' '.join(line for line in sql.splitlines() if line.startswith('--'))
    assert 'store.md D15, R29' in header
    assert re.findall(r'UPDATE (\w+)', sql) == ['decisions', 'decisions', 'tasks', 'tasks']
    assert re.findall(r"jsonb_set\(\S+, '\{kind\}', '\"(\w+)\"'\)", sql) == ['reply', 'rejection', 'reply', 'rejection']
    assert re.findall(r'ALTER TABLE (\w+) DROP COLUMN (\w+);', sql) == [
        ('jobs', 'second_run_ended'),
        ('jobs', 'second_final_at'),
        ('jobs', 'last_message_at'),
    ]
    assert not re.search(r'INSERT |DELETE |DROP TABLE|ADD COLUMN|BEGIN;|COMMIT', sql)


# --- A12: migration 0009's text (R30) ---


def test_migration_0009_drops_the_tasks_workspace() -> None:
    """store A12, R30 (orchestrator R39, worker R31): its one statement, the drop of `tasks.workspace`."""
    migration = package_migrations()[8]
    assert migration.filename == '0009_no_workspace_pin.sql'
    sql = migration.sql
    header = ' '.join(line for line in sql.splitlines() if line.startswith('--'))
    assert 'store.md R30' in header
    statements = [line for line in sql.splitlines() if line.strip() and not line.startswith('--')]
    assert statements == ['ALTER TABLE tasks DROP COLUMN workspace;']


# --- A13: migration 0010's text (R31, inputs R8) ---


def test_migration_0010_creates_the_inputs() -> None:
    """store A13, R31 (inputs A2, R8)."""
    from shibui_runtime.factory.store.base import InputRow

    migration = package_migrations()[9]
    assert migration.filename == '0010_inputs.sql'
    sql = migration.sql
    header = ' '.join(line for line in sql.splitlines() if line.startswith('--'))
    assert 'store.md R31' in header
    assert 'inputs R8' in header
    tables = table_columns(sql)
    assert list(tables) == ['inputs']
    assert set(tables['inputs']) - {'PRIMARY'} == set(InputRow.model_fields)
    assert re.search(r'task_id\s+uuid NOT NULL REFERENCES tasks \(id\)', sql)
    assert re.search(r'message_id\s+uuid NOT NULL REFERENCES messages \(id\)', sql)
    assert 'PRIMARY KEY (task_id, name)' in sql
    assert not re.search(r'UPDATE |INSERT |DELETE |DROP |ALTER |BEGIN;|COMMIT', sql)


# --- A14: migration 0011's text (R32, playbooks D57) ---


def test_migration_0011_drops_the_questions_limit_flag() -> None:
    """store A14, R32 (orchestrator R8, R41): its one statement, the drop of `messages.at_limit`."""
    migration = package_migrations()[10]
    assert migration.filename == '0011_no_limit_flag.sql'
    sql = migration.sql
    header = ' '.join(line for line in sql.splitlines() if line.startswith('--'))
    assert 'store.md R32' in header
    statements = [line for line in sql.splitlines() if line.strip() and not line.startswith('--')]
    assert statements == ['ALTER TABLE messages DROP COLUMN at_limit;']


async def test_migration_0008_on_the_rows_0007_left() -> None:
    """store A11, R29, I2: 0001 to 0007 in a schema of their own, inside the test's transaction, with a decision and a
    task due for each stored kind; then 0008: `message` reads as `reply`, an `approval` whose message has `approved`
    false as `rejection`, an approved one's and a result's stay, the second runs' columns are gone, and the rows load as
    `Trigger`s."""
    from shibui_runtime.factory.store.postgres import PgStore

    migrations = package_migrations()
    async with postgres_connection() as conn:
        await conn.execute('CREATE SCHEMA migration_0008')
        await conn.execute('SET LOCAL search_path TO migration_0008')
        for migration in migrations[:7]:
            await conn.execute(migration.sql)
        store = PgStore(connection=conn)
        tasks = [task_row(later(i), playbook='test-flow', template=None) for i in range(4)]
        reply = message_row(tasks[0].id, later(10), kind='reply', text='go on')
        no = message_row(tasks[1].id, later(11), kind='approval', text='no', approved=False)
        yes = message_row(tasks[2].id, later(12), kind='approval', text='yes', approved=True)
        job = job_row(tasks[3].id, later(13), state='finished')
        received = str(uuid4())
        old = [
            {'kind': 'message', 'received_id': received, 'message_id': str(reply.id)},
            {'kind': 'approval', 'received_id': received, 'message_id': str(no.id)},
            {'kind': 'approval', 'received_id': received, 'message_id': str(yes.id)},
            {'kind': 'result', 'received_id': received, 'job_id': str(job.id), 'attempt': 1},
        ]
        async with store.transaction() as tx:
            for task in tasks:
                await tx.insert_task(task)
            for message in (reply, no, yes):
                await tx.insert_message(message)
        await conn.execute(
            'INSERT INTO jobs (id, task_id, kind, template, state, attempt, spec, session_id, created_at,'
            ' second_worker, second_run_ended, second_final_at, last_message_at)'
            " VALUES ($1, $2, 'claude', 'count', 'finished', 1, $3, $4, $5, 'w2', true, $5, $5)",
            job.id,
            job.task_id,
            job.spec,
            job.session_id,
            job.created_at,
        )
        for task, trigger in zip(tasks, old, strict=True):
            await conn.execute(
                'UPDATE tasks SET decision_due_at = $2, decision_trigger = $3 WHERE id = $1',
                task.id,
                later(20),
                trigger,
            )
            await conn.execute(
                'INSERT INTO decisions (id, task_id, trigger, call, input, playbook, playbook_version, frame_version,'
                " model, claude_version, verdict, created_at) VALUES ($1, $2, $3, 1, '{}', 'test-flow', 'a', 'b',"
                " 'claude-haiku-5-5', '2.1.316', 'ok', $4)",
                uuid4(),
                task.id,
                trigger,
                later(30),
            )
        await conn.execute(migrations[7].sql)
        columns = await conn.fetch(
            "SELECT column_name FROM information_schema.columns WHERE table_schema = 'migration_0008'"
            " AND table_name = 'jobs'"
        )
        assert not {r['column_name'] for r in columns} & {'second_run_ended', 'second_final_at', 'last_message_at'}
        kinds = ['reply', 'rejection', 'approval', 'result']
        async with store.transaction() as tx:
            for task, trigger, kind in zip(tasks, old, kinds, strict=True):
                expected = Trigger.model_validate({**trigger, 'kind': kind})
                row = await tx.get_task(task.id)
                assert row is not None
                assert row.decision_trigger == expected
                assert [d.trigger for d in await tx.decisions_of_task(task.id)] == [expected]
            stored = await tx.get_job(job.id)
            assert stored is not None
            assert (stored.second_worker, stored.state) == ('w2', 'finished')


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


async def test_the_sweep_selects_queued_jobs_whose_lease_passed(store: Store) -> None:
    """R11, orchestrator R19, R44: a queued job with a lease the sweep reads too; one without a lease never."""
    task = await add_task(store)
    expired = job_row(task, state='queued', lease_until=later(10))
    alive = job_row(task, later(1), state='queued', lease_until=later(60))
    unleased = job_row(task, later(2))
    ended = job_row(task, later(3), state='lost', lease_until=later(5))
    running = job_row(task, later(4), state='running', lease_until=later(20))
    async with store.transaction() as tx:
        for job in (expired, alive, unleased, ended, running):
            await tx.insert_job(job)
    async with store.transaction() as tx:
        assert [j.id for j in await tx.expired_jobs(later(30))] == [expired.id, running.id]
        assert [j.id for j in await tx.expired_jobs(later(15))] == [expired.id]
        assert await tx.expired_jobs(later(5)) == []


async def test_the_leased_queued_jobs_and_the_queued_count(store: Store) -> None:
    """R11, orchestrator R1, R30, R44: the queued jobs with a lease, oldest first; api R14, D23: the queued count."""
    task = await add_task(store)
    newer = job_row(task, later(5), lease_until=later(60))
    older = job_row(task, later(1), lease_until=later(30))
    unleased = job_row(task, later(2))
    running = job_row(task, later(3), state='running', lease_until=later(60))
    finished = job_row(task, later(4), state='finished')
    async with store.transaction() as tx:
        assert await tx.count_queued_jobs() == 0
        for job in (newer, older, unleased, running, finished):
            await tx.insert_job(job)
    async with store.transaction() as tx:
        assert [j.id for j in await tx.leased_queued_jobs()] == [older.id, newer.id]
        assert await tx.count_queued_jobs() == 3
        await tx.update_job(older.id, state='running')
    async with store.transaction(read_only=True) as tx:
        assert [j.id for j in await tx.leased_queued_jobs()] == [newer.id]
        assert await tx.count_queued_jobs() == 2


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
    """store A3, R18: the trigger read back as written (orchestrator R30)."""
    trigger = Trigger(kind='reply', received_id=uuid4(), message_id=uuid4())
    later_due = await add_task(store, decision_due_at=later(20), decision_trigger=trigger)
    none_due = await add_task(store, later(1))
    first_due = await add_task(
        store, later(2), decision_due_at=later(10), decision_trigger=Trigger(kind='lost', job_id=uuid4(), attempt=1)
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
    task = await add_task(store, playbook='question', template=None, spec='the task')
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
        assert (row.playbook, row.template, row.spec, row.phase) == ('question', None, 'the settled spec', 'shape')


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
    own = await add_task(store, playbook='software-change', template=None, linear_issue='ENG-7')
    none = await add_task(store, later(1), playbook='software-change', template=None)
    async with store.transaction() as tx:
        assert (await tx.get_task(own)).linear_issue == 'ENG-7'  # type: ignore[union-attr]
        assert (await tx.get_task(none)).linear_issue is None  # type: ignore[union-attr]
        assert [(t.id, t.linear_issue) for t in await tx.list_tasks()] == [(none, None), (own, 'ENG-7')]
    with pytest.raises(ValueError, match='linear_issue'):
        async with store.transaction() as tx:
            await tx.update_task(own, linear_issue='ENG-8')
    async with store.transaction() as tx:
        await tx.update_task(own, phase='shape')  # every other change goes on as before
        row = await tx.get_task(own)
        assert row is not None
        assert (row.linear_issue, row.phase) == ('ENG-7', 'shape')


async def test_a_tasks_stint_is_written_and_read_back(store: Store) -> None:
    """store A3, A9, R24 (orchestrator R41): a task's stint fields, without and with them."""
    task = await add_task(store, playbook='software-change', template=None, cost_usd=100.5)
    async with store.transaction() as tx:
        row = await tx.get_task(task)
        assert row is not None
        assert (row.stint_started_at, row.stint_base_cost_usd, row.stint_cost_usd) == (None, 0.0, 100.5)
        await tx.update_task(task, stint_started_at=later(3), stint_base_cost_usd=100.0)
    async with store.transaction() as tx:
        row = await tx.get_task(task)
        assert row is not None
        assert (row.stint_started_at, row.stint_base_cost_usd, row.cost_usd) == (later(3), 100.0, 100.5)
        assert row.stint_cost_usd == pytest.approx(0.5)


# --- A3: R25 to R27, the backends alike ---

Write = Callable[[Tx], Awaitable[Any]]


async def test_an_update_of_a_missing_row_raises_lookup_error(store: Store) -> None:
    """store R25, D12: each write that changes a row by its key raises `LookupError` naming the table and the key when
    the row isn't there, which `is_db_failure` doesn't count; an update without fields does nothing."""
    from shibui_runtime.factory.store import is_db_failure

    missing = uuid4()
    writes: list[tuple[str, Write]] = [
        ('tasks', lambda tx: tx.update_task(missing, state='done')),
        ('jobs', lambda tx: tx.update_job(missing, state='lost')),
        ('messages', lambda tx: tx.update_message(missing, refused=True)),
        ('received', lambda tx: tx.set_received_effect(missing, 'unknown')),
        ('outbox', lambda tx: tx.mark_published(missing, T0)),
        ('tasks', lambda tx: tx.next_status_seq(missing)),
    ]
    for table, write in writes:
        with pytest.raises(LookupError, match=f'{table}: no row {missing}') as raised:
            async with store.transaction() as tx:
                await write(tx)
        assert not is_db_failure(raised.value)
    async with store.transaction() as tx:
        await tx.update_task(missing)
        await tx.update_job(missing)
        await tx.update_message(missing)
        assert await tx.get_task(missing) is None


@pytest.mark.parametrize('value', [uuid4(), T0, float('nan'), float('inf'), float('-inf')], ids=repr)
async def test_a_json_column_refuses_what_postgres_refuses(store: Store, value: Any) -> None:
    """store R26: a UUID, a datetime, NaN or ±Infinity in a JSON column is refused on insert and on update, by asyncpg
    or Postgres, and by the memory store with a `ValueError`; nothing is written."""
    import asyncpg

    refused = (ValueError, asyncpg.DataError)
    task = await add_task(store)
    job = job_row(task)
    async with store.transaction() as tx:
        await tx.insert_job(job)
    with pytest.raises(refused):
        async with store.transaction() as tx:
            await tx.insert_job(job_row(task, later(1), result={'value': value}))
    with pytest.raises(refused):
        async with store.transaction() as tx:
            await tx.update_job(job.id, result={'values': [value]})
    async with store.transaction() as tx:
        assert [(j.id, j.result) for j in await tx.jobs_of_task(task)] == [(job.id, None)]


async def test_a_json_column_reads_back_as_postgres_gives_it(store: Store) -> None:
    """store R26: an integer key comes back as text and a tuple as a list, on insert and on update."""
    task = await add_task(store, template={'attempts': {1: (2, 3)}})
    job = job_row(task, result={'counts': {7: 'seven'}})
    async with store.transaction() as tx:
        await tx.insert_job(job)
        await tx.update_job(job.id, params={'pair': (1, 2)})
    async with store.transaction() as tx:
        row = await tx.get_task(task)
        assert row is not None
        assert row.template == {'attempts': {'1': [2, 3]}}
        stored = await tx.get_job(job.id)
        assert stored is not None
        assert (stored.result, stored.params) == ({'counts': {'7': 'seven'}}, {'pair': [1, 2]})


async def test_a_message_or_a_job_naming_a_job_that_does_not_exist_is_refused(store: Store) -> None:
    """store R26: `messages.job_id` and `jobs.resumes_job_id` reference a job, on insert and on update, in both stores;
    nothing is written."""
    import asyncpg

    refused = (ValueError, asyncpg.ForeignKeyViolationError)
    task = await add_task(store)
    job = job_row(task)
    message = message_row(task)
    async with store.transaction() as tx:
        await tx.insert_job(job)
        await tx.insert_message(message)
    writes: list[Write] = [
        lambda tx: tx.insert_message(message_row(task, later(1), kind='reply', job_id=uuid4())),
        lambda tx: tx.update_message(message.id, job_id=uuid4()),
        lambda tx: tx.insert_job(job_row(task, later(1), resumes_job_id=uuid4())),
        lambda tx: tx.update_job(job.id, resumes_job_id=uuid4()),
    ]
    for write in writes:
        with pytest.raises(refused):
            async with store.transaction() as tx:
                await write(tx)
    async with store.transaction() as tx:
        assert [(j.id, j.resumes_job_id) for j in await tx.jobs_of_task(task)] == [(job.id, None)]
        assert [(m.id, m.job_id) for m in await tx.messages_of_task(task)] == [(message.id, None)]
        resumed = job_row(task, later(2), resumes_job_id=job.id)
        await tx.insert_job(resumed)
        await tx.update_message(message.id, job_id=resumed.id)
    async with store.transaction() as tx:
        assert (await tx.get_message(message.id)).job_id == resumed.id  # type: ignore[union-attr]


def input_row(task: UUID, message: UUID, name: str, at: datetime = T0, size: int = 3) -> InputRow:
    return InputRow(
        task_id=task, message_id=message, name=name, key=f'inputs/{task}/{message}/{name}', sha256='a' * 64,
        bytes=size, created_at=at,
    )  # fmt: skip


async def add_message(store: Store, task: UUID, at: datetime = T0) -> UUID:
    row = message_row(task, at, kind='reply')
    async with store.transaction() as tx:
        await tx.insert_message(row)
    return row.id


async def test_inputs_are_written_and_read_back(store: Store) -> None:
    """inputs A2, R8."""
    task, other = await add_task(store), await add_task(store)
    first, second = await add_message(store, task), await add_message(store, task, later(1))
    others = await add_message(store, other)
    rows = [
        input_row(task, second, 'b.png', later(2), size=0),
        input_row(task, first, 'z.log', later(1), size=20 * 2**20),
        input_row(task, first, 'a.pdf', later(1)),
    ]
    async with store.transaction() as tx:
        for row in rows:
            await tx.insert_input(row)
        await tx.insert_input(input_row(other, others, 'a.pdf'))  # the same name in another task
    async with store.transaction() as tx:
        found = await tx.inputs_of_task(task)
    assert found == [rows[2], rows[1], rows[0]]


async def test_a_name_twice_in_a_task_is_refused(store: Store) -> None:
    """inputs A2, R8, D5."""
    task = await add_task(store)
    message, again = await add_message(store, task), await add_message(store, task, later(1))
    async with store.transaction() as tx:
        await tx.insert_input(input_row(task, message, 'run.log'))

    async def both(tx: Tx) -> None:
        await tx.insert_input(input_row(task, again, 'other.log', later(1)))
        await tx.insert_input(input_row(task, again, 'run.log', later(1)))

    with pytest.raises(InputNameTakenError, match=r"'run\.log'"):
        async with store.transaction() as tx:
            await both(tx)
    async with store.transaction() as tx:
        assert [r.name for r in await tx.inputs_of_task(task)] == ['run.log']


async def test_an_input_whose_task_or_message_does_not_exist_is_refused(store: Store) -> None:
    """inputs A2, R8 (store R26)."""
    import asyncpg

    refused = (ValueError, asyncpg.ForeignKeyViolationError)
    task = await add_task(store)
    message = await add_message(store, task)
    for row in (input_row(uuid4(), message, 'a.log'), input_row(task, uuid4(), 'a.log')):
        with pytest.raises(refused):
            async with store.transaction() as tx:
                await tx.insert_input(row)
    async with store.transaction() as tx:
        assert await tx.inputs_of_task(task) == []


async def test_the_memory_store_refuses_what_postgres_refuses() -> None:
    """store R26, R27, D11: the memory store's refusal of a JSON value names the column; a read-only transaction that
    changed the tables raises `ValueError` at its end and commits nothing, and one that only reads commits as any
    other does (the log)."""
    store = MemoryStore()
    task = await add_task(store)
    with pytest.raises(ValueError, match=r'^result: '):
        async with store.transaction() as tx:
            await tx.insert_job(job_row(task, result={'at': T0}))
    store.log = []
    with pytest.raises(ValueError, match='read-only'):
        async with store.transaction(read_only=True) as tx:
            await tx.update_task(task, state='done')
    async with store.transaction(read_only=True) as tx:
        row = await tx.get_task(task)
        assert row is not None
        assert row.state == 'running'
    assert store.log == ['commit']


async def test_a_read_only_transaction_on_a_pool_is_repeatable_read_and_refuses_a_write() -> None:
    """store R27, D13, I2: on a pool over `factory_test`, a read-only transaction's isolation and read-only mode, and
    a write refused in it."""
    import asyncpg

    from shibui_runtime.factory.store.postgres import PgStore

    store = await PgStore.connect(await prepared_database_url(), timeout_s=10)

    async def write() -> None:
        async with store.transaction(read_only=True) as tx:
            await tx.insert_task(task_row())

    try:
        async with store.transaction(read_only=True) as tx:
            isolation = await tx.conn.fetchval('SHOW transaction_isolation')
            read_only = await tx.conn.fetchval('SHOW transaction_read_only')
        assert (isolation, read_only) == ('repeatable read', 'on')
        with pytest.raises(asyncpg.ReadOnlySQLTransactionError):
            await write()
    finally:
        await store.close()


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
