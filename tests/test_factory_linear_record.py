"""The Linear adapter's record (docs/specs/linear.md R38, D14; A9): migration 0005's text, 0007's (store A10) and 0015's
(store A18), and one suite of the record's
operations that runs against the in-memory record in CI and against Postgres with `FACTORY_TEST_DATABASE_URL` (I1, as
store I2), where the store inserts the tasks some links name over the same connection; from 0015 a link needn't name a
task `tasks` holds (linear D31)."""

from __future__ import annotations

import contextlib
import inspect
import re
from collections.abc import AsyncIterator
from datetime import datetime
from typing import Any
from uuid import UUID
from uuid import uuid4

import pytest

from shibui_runtime.factory.linear.record import LinearLinkRow
from shibui_runtime.factory.linear.record import LinearPostRow
from shibui_runtime.factory.linear.record import LinearPromptRow
from shibui_runtime.factory.linear.record import LinearRecord
from shibui_runtime.factory.linear.record import LinearSessionRow
from shibui_runtime.factory.linear.record import LinearStateRow
from shibui_runtime.factory.linear.record import MemoryLinearRecord
from shibui_runtime.factory.linear.record.base import check_update
from shibui_runtime.factory.store import MemoryStore
from shibui_runtime.factory.store import Store
from shibui_runtime.factory.store import StoreUnavailableError
from shibui_runtime.factory.store.migrate import MigrationError
from shibui_runtime.factory.store.migrate import package_migrations
from shibui_runtime.factory.testing import T0
from shibui_runtime.factory.testing import task_row
from tests.factory_linear import link_row
from tests.factory_linear import post_row
from tests.factory_linear import prompt_row
from tests.factory_linear import session_row
from tests.factory_pg import postgres_store_and_record
from tests.factory_rows import later

# --- A9: migration 0005's text (store R22, linear R38) ---

COLUMNS_0005 = {
    'linear_sessions': [
        ('id', 'text'), ('issue_id', 'text'), ('issue_identifier', 'text'), ('url', 'text'), ('creator_id', 'text'),
        ('waits_for_repo', 'boolean'), ('request', 'text'), ('recorded_at', 'timestamptz'),
    ],
    'linear_tasks': [
        ('task_id', 'uuid'), ('session_id', 'text'), ('issue_id', 'text'), ('seen_seq', 'integer'),
        ('linked_at', 'timestamptz'),
    ],
    'linear_prompts': [
        ('id', 'text'), ('created_at', 'timestamptz'), ('user_id', 'text'), ('signal', 'text'), ('body', 'text'),
        ('session_id', 'text'), ('session_url', 'text'), ('session_creator_id', 'text'), ('issue_id', 'text'),
        ('issue_identifier', 'text'), ('came_by', 'text'), ('arrived_at', 'timestamptz'), ('sending', 'jsonb'),
        ('handled_at', 'timestamptz'), ('outcome', 'text'), ('task_id', 'uuid'),
    ],
    'linear_posts': [
        ('key', 'text'), ('session_id', 'text'), ('task_id', 'uuid'), ('linear_id', 'text'),
        ('posted_at', 'timestamptz'),
    ],
    'linear_state': [('first_start', 'timestamptz'), ('sweep_from', 'timestamptz')],
}  # fmt: skip

ROWS = {
    'linear_sessions': LinearSessionRow,
    'linear_tasks': LinearLinkRow,
    'linear_prompts': LinearPromptRow,
    'linear_posts': LinearPostRow,
    'linear_state': LinearStateRow,
}


def migration_0005() -> str:
    migration = package_migrations()[4]
    assert migration.filename == '0005_linear.sql'
    return migration.sql


def statements(sql: str) -> str:
    return '\n'.join(line for line in sql.splitlines() if not line.lstrip().startswith('--'))


def table_definitions(sql: str) -> dict[str, dict[str, str]]:
    """Each table's columns, in order, each with the rest of its line (the type and its constraints)."""
    tables = {}
    for name, body in re.findall(r'CREATE TABLE (\w+) \((.*?)\n\);', sql, re.S):
        lines = [line.strip().rstrip(',') for line in body.strip().splitlines() if line.strip()]
        tables[name] = {line.split()[0]: line.split(None, 1)[1] for line in lines}
    return tables


def test_migration_0005_creates_the_linear_record() -> None:
    """linear A9, R38, D14; store R22: the five tables with exactly R38's columns, their keys and checks."""
    sql = migration_0005()
    header = ' '.join(line for line in sql.splitlines() if line.startswith('--'))
    assert 'linear R38, D14' in header
    assert 'store.md R22' in header
    tables = table_definitions(sql)
    assert list(tables) == list(COLUMNS_0005)
    for table, columns in COLUMNS_0005.items():
        assert [(name, rest.split()[0]) for name, rest in tables[table].items()] == columns, table
    sessions, links, prompts, posts, state = (tables[t] for t in COLUMNS_0005)
    assert sessions['id'] == 'text PRIMARY KEY'
    assert sessions['creator_id'] == 'text NOT NULL'
    assert sessions['waits_for_repo'] == 'boolean NOT NULL DEFAULT false'
    assert sessions['recorded_at'] == 'timestamptz NOT NULL'
    assert all(sessions[c] == 'text' for c in ('issue_id', 'issue_identifier', 'url', 'request'))  # R12: may be empty
    assert links['task_id'] == 'uuid PRIMARY KEY REFERENCES tasks (id)'
    assert links['session_id'] == 'text NOT NULL REFERENCES linear_sessions (id)'
    assert links['issue_id'] == 'text NOT NULL'
    assert links['seen_seq'] == 'integer NOT NULL DEFAULT -1'  # R30: -1 when linked
    assert prompts['id'] == 'text PRIMARY KEY'
    assert prompts['body'] == 'text NOT NULL'
    assert prompts['came_by'] == "text NOT NULL CHECK (came_by IN ('webhook', 'sweep'))"
    assert prompts['outcome'] == "text CHECK (outcome IN ('started', 'forwarded', 'noted', 'refused', 'ignored'))"
    assert prompts['task_id'] == 'uuid REFERENCES tasks (id)'
    assert prompts['session_id'] == 'text NOT NULL'  # no foreign key: the webhook stores a prompt first (R6)
    assert posts['key'] == 'text PRIMARY KEY'
    assert posts['task_id'] == 'uuid REFERENCES tasks (id)'
    assert posts['session_id'] == 'text NOT NULL'  # no foreign key to linear_sessions either
    assert posts['linear_id'] == 'text'
    assert state == {'first_start': 'timestamptz NOT NULL', 'sweep_from': 'timestamptz NOT NULL'}
    body = statements(sql)
    assert 'CREATE UNIQUE INDEX linear_state_one_row ON linear_state ((true));' in body
    assert 'CREATE INDEX linear_tasks_by_session ON linear_tasks (session_id);' in body
    assert 'CREATE INDEX linear_tasks_by_issue ON linear_tasks (issue_id);' in body
    assert 'CREATE INDEX linear_prompts_unhandled ON linear_prompts (created_at, id) WHERE handled_at IS NULL;' in body


def test_migration_0005_changes_nothing_else() -> None:
    """linear A9, D14: tables and indexes only, no statement that changes a row or another table, no transaction of its
    own (the runner's, store R1), and no table named but its own and `tasks` in a REFERENCES."""
    body = statements(migration_0005())
    assert not re.search(r'\b(ALTER|UPDATE|INSERT|DELETE|DROP)\b|BEGIN;|COMMIT', body)
    for statement in filter(None, (s.strip() for s in body.split(';'))):
        assert re.match(r'CREATE (TABLE|INDEX|UNIQUE INDEX) linear_\w+ ', statement), statement
    assert set(re.findall(r'\bON (\w+)', body)) == {'linear_state', 'linear_tasks', 'linear_prompts'}
    assert set(re.findall(r'\bREFERENCES (\w+)', body)) == {'tasks', 'linear_sessions'}
    named = set(re.findall(r'\b(?:TABLE|ON|REFERENCES|INTO|FROM|JOIN)\s+(\w+)', body))
    assert {n for n in named if not n.startswith('linear_')} == {'tasks'}


def test_migration_0007_drops_sending_and_changes_no_row() -> None:
    """store A10, R28; linear R38, D25: one statement, the drop of `linear_prompts.sending`, which rewrites no row; no
    statement that changes a row, and no transaction of its own (the runner's, store R1)."""
    migration = package_migrations()[6]
    assert migration.filename == '0007_linear_no_sending.sql'
    header = ' '.join(line for line in migration.sql.splitlines() if line.startswith('--'))
    assert 'store.md R28' in header
    assert 'linear R38' in header
    body = statements(migration.sql)
    assert [line for line in body.splitlines() if line.strip()] == ['ALTER TABLE linear_prompts DROP COLUMN sending;']
    assert not re.search(r'\b(UPDATE|INSERT|DELETE)\b|BEGIN;|COMMIT', body)


def test_migration_0015_drops_the_three_keys_to_tasks() -> None:
    """store A18, R41, D18; linear D31, R38: exactly the three foreign keys to `tasks`, by Postgres's default names, one
    statement each; no row, column or other constraint changes, and no transaction of its own (the runner's, store
    R1)."""
    migration = package_migrations()[14]
    assert migration.filename == '0015_linear_no_task_keys.sql'
    header = ' '.join(line for line in migration.sql.splitlines() if line.startswith('--'))
    assert 'store.md D18, R41' in header
    assert 'linear D31, R38' in header
    body = statements(migration.sql)
    assert [line for line in body.splitlines() if line.strip()] == [
        'ALTER TABLE linear_tasks DROP CONSTRAINT linear_tasks_task_id_fkey;',
        'ALTER TABLE linear_prompts DROP CONSTRAINT linear_prompts_task_id_fkey;',
        'ALTER TABLE linear_posts DROP CONSTRAINT linear_posts_task_id_fkey;',
    ]
    assert not re.search(r'\b(UPDATE|INSERT|DELETE|COLUMN|ADD)\b|BEGIN;|COMMIT', body)


def test_the_rows_hold_the_columns_0005_creates_less_0007s() -> None:
    """Both records read and write every column the migrations leave, in 0005's order, and no other."""
    tables = table_definitions(migration_0005())
    tables['linear_prompts'].pop('sending')  # 0007 drops it
    for table, row in ROWS.items():
        assert list(row.model_fields) == list(tables[table]), table


# --- A9: the record's suite, against the in-memory record and (I1) against Postgres ---


@pytest.fixture(params=['memory', 'postgres'])
async def both(request: pytest.FixtureRequest) -> AsyncIterator[tuple[Store, LinearRecord]]:
    """The store (only to insert the tasks a test's links name) and the record, over one connection on Postgres."""
    if request.param == 'memory':
        yield MemoryStore(), MemoryLinearRecord()
        return
    async with postgres_store_and_record() as pair:
        yield pair


async def add_task(store: Store, at: datetime = T0, **fields: Any) -> UUID:
    row = task_row(at, playbook='software-change', template=None, source='linear', **fields)
    async with store.transaction() as tx:
        await tx.insert_task(row)
    return row.id


async def test_start_sets_both_times_once(both: tuple[Store, LinearRecord]) -> None:
    """R37: the first start sets the first start and `sweep_from` to now; a second returns the first row unchanged;
    R36 moves `sweep_from` alone."""
    _, record = both
    async with record.transaction() as tx:
        assert await tx.get_state() is None
        with pytest.raises(LookupError):
            await tx.set_sweep_from(T0)
    async with record.transaction() as tx:
        first = await tx.start(T0)
        assert (first.first_start, first.sweep_from) == (T0, T0)
    async with record.transaction() as tx:
        assert await tx.start(later(60)) == first
        await tx.set_sweep_from(later(30))
    async with record.transaction() as tx:
        state = await tx.get_state()
        assert state is not None
        assert (state.first_start, state.sweep_from) == (T0, later(30))
        assert await tx.start(later(90)) == state


async def test_a_prompt_stored_twice_keeps_its_first_row(both: tuple[Store, LinearRecord]) -> None:
    """R6, R35: the activity's ID is the key, nothing is done on a conflict, and the second insert says so (R37's log);
    a prompt the webhook stored stays `webhook` when the sweep brings it."""
    _, record = both
    prompt = prompt_row('session-1', body='Work on ENG-1, first', signal=None)
    again = prompt.model_copy(update={'came_by': 'sweep', 'body': 'second', 'arrived_at': later(300)})
    async with record.transaction() as tx:
        assert await tx.insert_prompt(prompt) is True
        assert await tx.insert_prompt(again) is False
    async with record.transaction() as tx:
        assert await tx.insert_prompt(again) is False
        assert await tx.get_prompt(prompt.id) == prompt
        assert await tx.get_prompt('no-such-activity') is None


async def test_unhandled_prompts_oldest_first_and_by_session(both: tuple[Store, LinearRecord]) -> None:
    """R7: by `createdAt`, then by ID in code-point order on both records; of all sessions or of one (R8)."""
    _, record = both
    newer = prompt_row('session-1', later(3))
    other = prompt_row('session-2', later(1), came_by='sweep')
    tie_lower = prompt_row('session-1', later(2), id='alpha')
    tie_upper = prompt_row('session-1', later(2), id='Zeta')  # before `alpha` by code point, after it in en_US
    handled = prompt_row('session-1', later(0))
    async with record.transaction() as tx:
        for prompt in (newer, other, tie_lower, tie_upper, handled):
            await tx.insert_prompt(prompt)
        await tx.finish_prompt(handled.id, 'noted', later(5))
    async with record.transaction() as tx:
        assert [p.id for p in await tx.unhandled_prompts()] == [other.id, 'Zeta', 'alpha', newer.id]
        assert [p.id for p in await tx.unhandled_prompts('session-1')] == ['Zeta', 'alpha', newer.id]
        assert [p.id for p in await tx.unhandled_prompts('session-3')] == []
        stored = await tx.get_prompt(handled.id)
        assert stored is not None
        assert (stored.outcome, stored.handled_at, stored.task_id) == ('noted', later(5), None)


async def test_finish_prompt_and_its_link_commit_together(both: tuple[Store, LinearRecord]) -> None:
    """R21, R38: the started task's link and the prompt's outcome commit in one transaction, or neither does."""
    store, record = both
    task = await add_task(store)
    session = session_row()
    assert session.issue_id is not None
    prompt = prompt_row(session.id)
    async with record.transaction() as tx:
        await tx.insert_session(session)
        await tx.insert_prompt(prompt)

    async def start_that_fails() -> None:
        async with record.transaction() as tx:
            await tx.finish_prompt(prompt.id, 'started', later(1), task_id=task)
            await tx.set_waiting(session.id, False, None)
            await tx.link_task(link_row(task, session.id, session.issue_id, later(1)))
            raise RuntimeError('the write failed')

    with pytest.raises(RuntimeError):
        await start_that_fails()
    async with record.transaction() as tx:
        stored = await tx.get_prompt(prompt.id)
        assert stored is not None
        assert (stored.outcome, stored.handled_at, stored.task_id) == (None, None, None)
        assert await tx.get_link(task) is None
        assert [p.id for p in await tx.unhandled_prompts()] == [prompt.id]
    async with record.transaction() as tx:
        await tx.finish_prompt(prompt.id, 'started', later(1), task_id=task)
        await tx.link_task(link_row(task, session.id, session.issue_id, later(1)))
    async with record.transaction() as tx:
        stored = await tx.get_prompt(prompt.id)
        assert stored is not None
        assert (stored.outcome, stored.handled_at, stored.task_id) == ('started', later(1), task)
        link = await tx.get_link(task)
        assert link is not None
        assert (link.session_id, link.issue_id, link.seen_seq, link.linked_at) == (
            session.id,
            session.issue_id,
            -1,
            later(1),
        )
        assert await tx.unhandled_prompts() == []


async def test_a_session_is_recorded_once_and_waits_for_a_repo(both: tuple[Store, LinearRecord]) -> None:
    """R15, R22, R17: a session recorded with its first prompt, once; its wait for a repo and its request; R12's
    session without an issue."""
    _, record = both
    session = session_row()
    no_issue = session_row(issue_id=None, issue_identifier=None, url=None)
    async with record.transaction() as tx:
        assert await tx.insert_session(session) is True
        assert await tx.insert_session(no_issue) is True
        assert await tx.insert_session(session.model_copy(update={'creator_id': 'someone else'})) is False
    async with record.transaction() as tx:
        assert await tx.get_session(session.id) == session
        stored = await tx.get_session(no_issue.id)
        assert stored is not None
        assert (stored.issue_id, stored.issue_identifier, stored.url, stored.waits_for_repo) == (
            None,
            None,
            None,
            False,
        )
        assert await tx.get_session('no-such-session') is None
        await tx.set_waiting(session.id, True, 'Add a test for the cut')
    async with record.transaction() as tx:
        stored = await tx.get_session(session.id)
        assert stored is not None
        assert (stored.waits_for_repo, stored.request) == (True, 'Add a test for the cut')
        await tx.set_waiting(session.id, False, 'Add a test for the cut')
        with pytest.raises(LookupError):
            await tx.set_waiting('no-such-session', True, None)
    async with record.transaction() as tx:
        stored = await tx.get_session(session.id)
        assert stored is not None
        assert (stored.waits_for_repo, stored.request, stored.creator_id) == (False, 'Add a test for the cut', 'owner')


async def test_links_by_session_and_by_issue(both: tuple[Store, LinearRecord]) -> None:
    """R30, R20, D24, D6: every link, a session's and an issue's, oldest first by `(linked_at, task_id)`; `seen_seq` -1
    when linked; one link per task."""
    import asyncpg

    store, record = both
    s1, s2 = session_row(), session_row()
    issue, other_issue = 'issue-a', 'issue-b'
    t1, t2, t3, t4 = [await add_task(store) for _ in range(4)]
    t5 = await add_task(store, id=UUID('ffffffff-0000-4000-8000-000000000005'))
    t6 = await add_task(store, id=UUID('00000000-0000-4000-8000-000000000006'))
    async with record.transaction() as tx:
        await tx.insert_session(s1)
        await tx.insert_session(s2)
        await tx.link_task(link_row(t2, s1.id, issue, later(2)))
        await tx.link_task(link_row(t1, s1.id, issue, later(1)))
        await tx.link_task(link_row(t3, s2.id, issue, later(3)))  # a second session on the issue (D6)
        await tx.link_task(link_row(t4, s2.id, other_issue, later(0)))
        await tx.link_task(link_row(t5, s2.id, other_issue, later(9)))
        await tx.link_task(link_row(t6, s2.id, other_issue, later(9)))
    async with record.transaction() as tx:
        assert [link.task_id for link in await tx.links()] == [t4, t1, t2, t3, t6, t5]
        assert [link.task_id for link in await tx.links_of_session(s1.id)] == [t1, t2]
        assert [link.task_id for link in await tx.links_of_session(s2.id)] == [t4, t3, t6, t5]
        assert [link.task_id for link in await tx.links_of_issue(issue)] == [t1, t2, t3]
        assert [link.task_id for link in await tx.links_of_issue(other_issue)] == [t4, t6, t5]
        assert await tx.links_of_issue('issue-c') == []
        assert {link.seen_seq for link in await tx.links()} == {-1}
        assert await tx.get_link(uuid4()) is None
        await tx.set_seen_seq(t1, 7)
    async with record.transaction() as tx:
        link = await tx.get_link(t1)
        assert link is not None
        assert link.seen_seq == 7
        with pytest.raises(LookupError):
            await tx.set_seen_seq(uuid4(), 3)
    with pytest.raises((ValueError, asyncpg.UniqueViolationError)):
        async with record.transaction() as tx:
            await tx.link_task(link_row(t1, s2.id, other_issue, later(10)))
    async with record.transaction() as tx:
        link = await tx.get_link(t1)
        assert link is not None
        assert (link.session_id, link.issue_id, link.seen_seq) == (s1.id, issue, 7)


async def test_a_post_recorded_twice_keeps_its_first_row(both: tuple[Store, LinearRecord]) -> None:
    """R25, R18a: a post's key, its session, its task, the ID Linear holds it under and when it was posted; a key is
    recorded once."""
    store, record = both
    task = await add_task(store)
    comment = post_row('comment:job-1', 'session-1', later(1), task_id=task, linear_id=str(uuid4()))
    link = post_row('mr:https://gitlab.example/mr/1', 'session-1', later(2))
    async with record.transaction() as tx:
        assert await tx.record_post(comment) is True
        assert await tx.record_post(link) is True
        assert await tx.record_post(comment.model_copy(update={'posted_at': later(9), 'linear_id': 'x'})) is False
    async with record.transaction() as tx:
        assert await tx.get_post('comment:job-1') == comment
        stored = await tx.get_post(link.key)
        assert stored is not None
        assert (stored.task_id, stored.linear_id, stored.posted_at) == (None, None, later(2))
        assert await tx.get_post('comment:job-2') is None


async def test_an_update_is_refused_outside_its_columns(both: tuple[Store, LinearRecord]) -> None:
    """An update takes named fields only, and refuses one that isn't a column it sets, or a table that isn't one of
    the record's (D14); an update of a missing row raises."""
    _, record = both
    session = session_row()
    prompt = prompt_row(session.id)
    async with record.transaction() as tx:
        await tx.insert_session(session)
        await tx.insert_prompt(prompt)
        refused: list[tuple[str, Any, dict[str, Any]]] = [
            ('linear_prompts', prompt.id, {'body': 'changed'}),  # a prompt's own fields never change
            ('linear_prompts', prompt.id, {'came_by': 'sweep'}),
            ('linear_prompts', prompt.id, {'nonsense': 1}),
            ('linear_sessions', session.id, {'creator_id': 'someone else'}),
            ('linear_tasks', uuid4(), {'session_id': 'elsewhere'}),
        ]
        for table, key, fields in refused:
            with pytest.raises(ValueError, match='unknown columns, or columns no update sets'):
                await tx._update(table, key, fields)  # type: ignore[attr-defined]
        for table in ('linear_posts', 'linear_state', 'tasks'):
            with pytest.raises(ValueError, match='not a table of the Linear record that an update sets'):
                await tx._update(table, 'k', {})  # type: ignore[attr-defined]
        with pytest.raises(LookupError):
            await tx.finish_prompt('no-such-activity', 'noted', later(1))
        await tx._update('linear_prompts', prompt.id, {})  # type: ignore[attr-defined]  # an empty one does nothing
    async with record.transaction() as tx:
        assert await tx.get_prompt(prompt.id) == prompt
        assert await tx.get_session(session.id) == session


async def test_a_nul_is_replaced(both: tuple[Store, LinearRecord]) -> None:
    """store R12a: every text, before it is written."""
    store, record = both
    task = await add_task(store)
    session = session_row(request='wait\x00', issue_identifier='ENG\x00-1')
    prompt = prompt_row(session.id, body='hi\x00', signal='st\x00p', session_url='u\x00')
    async with record.transaction() as tx:
        await tx.insert_session(session)
        await tx.insert_prompt(prompt)
        await tx.set_waiting(session.id, True, 'repo\x00')
        await tx.link_task(link_row(task, session.id, 'issue\x00'))
        await tx.record_post(post_row('key\x00', session.id, linear_id='id\x00'))
    async with record.transaction() as tx:
        stored = await tx.get_prompt(prompt.id)
        assert stored is not None
        assert (stored.body, stored.signal, stored.session_url) == ('hi�', 'st�p', 'u�')
        session_back = await tx.get_session(session.id)
        assert session_back is not None
        assert (session_back.request, session_back.issue_identifier) == ('repo�', 'ENG�-1')
        assert [link.issue_id for link in await tx.links_of_issue('issue�')] == ['issue�']
        post = await tx.get_post('key�')
        assert post is not None
        assert post.linear_id == 'id�'


HIGH, LOW = chr(0xD83D), chr(0xDC00)  # each a lone surrogate, which neither UTF-8 nor Postgres takes


async def test_a_lone_surrogate_is_replaced(both: tuple[Store, LinearRecord]) -> None:
    """store R12a: every text, before it is written, on both backends; a whole emoji stays."""
    store, record = both
    task = await add_task(store)
    session = session_row(request=f'wait{HIGH}', issue_identifier=f'ENG{LOW}-1')
    prompt = prompt_row(session.id, body=f'hi{HIGH} \U0001f989', signal=f'st{LOW}p')
    async with record.transaction() as tx:
        await tx.insert_session(session)
        await tx.insert_prompt(prompt)
        await tx.link_task(link_row(task, session.id, f'issue{HIGH}{LOW}'))
        await tx.record_post(post_row(f'key{LOW}', session.id, linear_id=f'id{HIGH}'))
    async with record.transaction() as tx:
        stored = await tx.get_prompt(prompt.id)
        assert stored is not None
        assert (stored.body, stored.signal) == ('hi� \U0001f989', 'st�p')
        session_back = await tx.get_session(session.id)
        assert session_back is not None
        assert (session_back.request, session_back.issue_identifier) == ('wait�', 'ENG�-1')
        await tx.set_waiting(session.id, True, f'repo{LOW}')
        assert [link.issue_id for link in await tx.links_of_issue('issue��')] == ['issue��']
        post = await tx.get_post('key�')
        assert post is not None
        assert post.linear_id == 'id�'
    async with record.transaction() as tx:
        session_back = await tx.get_session(session.id)
        assert session_back is not None
        assert session_back.request == 'repo�'


async def test_a_link_needs_its_session_and_no_task(both: tuple[Store, LinearRecord]) -> None:
    """linear A9, store R26: the link's foreign key to `linear_sessions`, in both records; nothing is linked. store
    R41, linear D31 (A9): a link, a `started` outcome and a post that name a task `tasks` doesn't hold are written."""
    import asyncpg

    store, record = both
    task = await add_task(store)
    with pytest.raises((ValueError, asyncpg.ForeignKeyViolationError)):
        async with record.transaction() as tx:
            await tx.link_task(link_row(task, 'no-such-session', 'issue'))
    session = session_row()
    prompt = prompt_row(session.id)
    unrecorded = uuid4()
    async with record.transaction() as tx:
        assert await tx.links() == []
        await tx.insert_session(session)
        await tx.insert_prompt(prompt)
        await tx.link_task(link_row(task, session.id, 'issue', later(1)))
        await tx.link_task(link_row(unrecorded, session.id, 'issue', later(2)))
        await tx.finish_prompt(prompt.id, 'started', later(2), unrecorded)
        await tx.record_post(post_row(f'gone:{unrecorded}', session.id, task_id=unrecorded))
    async with record.transaction() as tx:
        assert [link.task_id for link in await tx.links()] == [task, unrecorded]
        stored = await tx.get_prompt(prompt.id)
        assert stored is not None
        assert stored.task_id == unrecorded
        assert await tx.task_posted(unrecorded) is True


async def test_forwarded_prompts_newest_first(both: tuple[Store, LinearRecord]) -> None:
    """linear R10, D31: a session's prompts that ended `forwarded`, newest first by when they were handled, then by
    `createdAt` and ID in code-point order; not another outcome's, nor another session's, nor an unhandled one's."""
    _, record = both
    first = prompt_row('session-1', later(1))
    second = prompt_row('session-1', later(2))
    tie_lower = prompt_row('session-1', later(3), id='alpha')
    tie_upper = prompt_row('session-1', later(3), id='Zeta')  # before `alpha` by code point
    noted = prompt_row('session-1', later(4))
    other = prompt_row('session-2', later(5))
    unhandled = prompt_row('session-1', later(6))
    async with record.transaction() as tx:
        for prompt in (first, second, tie_lower, tie_upper, noted, other, unhandled):
            await tx.insert_prompt(prompt)
        await tx.finish_prompt(second.id, 'forwarded', later(10))
        await tx.finish_prompt(first.id, 'forwarded', later(11))  # handled last, though written first
        await tx.finish_prompt(tie_lower.id, 'forwarded', later(9))
        await tx.finish_prompt(tie_upper.id, 'forwarded', later(9))
        await tx.finish_prompt(noted.id, 'noted', later(12))
        await tx.finish_prompt(other.id, 'forwarded', later(12))
    async with record.transaction() as tx:
        assert [p.id for p in await tx.forwarded_prompts('session-1')] == [first.id, second.id, 'alpha', 'Zeta']
        assert [p.id for p in await tx.forwarded_prompts('session-2')] == [other.id]
        assert await tx.forwarded_prompts('session-3') == []


async def test_task_posted(both: tuple[Store, LinearRecord]) -> None:
    """linear R30, D31: whether the record holds a post with the task's ID."""
    _, record = both
    task, other = uuid4(), uuid4()
    async with record.transaction() as tx:
        assert await tx.task_posted(task) is False
        await tx.record_post(post_row('mr:https://gitlab.example/mr/1', 'session-1'))
        await tx.record_post(post_row(f'started:{other}', 'session-1', task_id=other))
    async with record.transaction() as tx:
        assert await tx.task_posted(task) is False
        assert await tx.task_posted(other) is True


async def test_migration_0015_on_postgres() -> None:
    """store A18, R41, D18 (linear D31), on Postgres: no foreign key from a `linear_*` table to `tasks` is left, and
    the link's key to `linear_sessions` stays; the outcome's check and `linear_state`'s one row still refuse."""
    import asyncpg

    async with postgres_store_and_record() as (_, record):
        conn = record.connection  # type: ignore[attr-defined]
        keys = await conn.fetch(
            'SELECT conname, conrelid::regclass::text AS source, confrelid::regclass::text AS target FROM pg_constraint'
            " WHERE contype = 'f' AND conrelid::regclass::text LIKE 'linear\\_%'"
        )
        assert {(r['conname'], r['source'], r['target']) for r in keys} == {
            ('linear_tasks_session_id_fkey', 'linear_tasks', 'linear_sessions')
        }
        session = session_row()
        prompt = prompt_row(session.id)
        async with record.transaction() as tx:
            await tx.insert_session(session)
            await tx.insert_prompt(prompt)
        with pytest.raises(asyncpg.CheckViolationError):
            async with record.transaction() as tx:
                await tx.finish_prompt(prompt.id, 'unknown', T0)
        await conn.execute('INSERT INTO linear_state (first_start, sweep_from) VALUES ($1, $1)', T0)
        with pytest.raises(asyncpg.UniqueViolationError):
            async with conn.transaction():
                await conn.execute('INSERT INTO linear_state (first_start, sweep_from) VALUES ($1, $1)', later(1))
        async with record.transaction() as tx:
            stored = await tx.get_prompt(prompt.id)
            assert stored is not None
            assert stored.outcome is None


async def test_the_memory_record_can_be_unavailable() -> None:
    """orchestrator D9: the store's kind of unavailable error, before a transaction and during one, which then commits
    nothing."""
    from shibui_runtime.factory.store.postgres import is_db_failure

    record = MemoryLinearRecord()
    record.unavailable = StoreUnavailableError('down')
    with pytest.raises(StoreUnavailableError):
        async with record.transaction():
            pass
    with pytest.raises(StoreUnavailableError, match='does not answer'):
        await record.ping()
    assert is_db_failure(StoreUnavailableError('down'))
    record.unavailable = None
    await record.ping()

    async def goes_away() -> None:
        async with record.transaction() as tx:
            await tx.start(T0)
            record.unavailable = StoreUnavailableError('gone')

    with pytest.raises(StoreUnavailableError):
        await goes_away()
    record.unavailable = None
    async with record.transaction() as tx:
        assert await tx.get_state() is None
    await record.close()


# --- D14: the record's SQL names its own tables alone ---


def test_the_record_reads_and_writes_only_its_tables() -> None:
    """linear D14: no query of the Postgres record names a table but `linear_*`, and its generic insert and update take
    the record's tables alone; nothing deletes a row (store R12)."""
    from shibui_runtime.factory.linear.record import postgres

    source = inspect.getsource(postgres)
    named = re.findall(r'\b(?:FROM|INTO|UPDATE|JOIN)\s+([a-z_]+)', source)
    assert len(named) >= 8
    assert all(name.startswith('linear_') for name in named), named
    assert not re.search(r'\b(DELETE|DROP|TRUNCATE)\b', source)
    with pytest.raises(ValueError, match='not a table of the Linear record'):
        postgres._insert('tasks', {'id': uuid4()})
    with pytest.raises(ValueError, match='not a table of the Linear record'):
        check_update('messages', {})


# --- the Postgres record offline: its statements and their arguments, over a connection that records them ---


class RecordingConnection:
    """asyncpg's connection as the Postgres record calls it: each statement, its whitespace folded, and its arguments
    recorded; `answers` the next calls' results, in order (by default: `UPDATE 1`, None or no rows)."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, tuple[Any, ...]]] = []
        self.answers: list[Any] = []

    def _call(self, sql: str, args: tuple[Any, ...], default: Any) -> Any:
        self.calls.append((' '.join(sql.split()), args))
        return self.answers.pop(0) if self.answers else default

    async def execute(self, sql: str, *args: Any) -> Any:
        return self._call(sql, args, 'UPDATE 1')

    async def fetchval(self, sql: str, *args: Any) -> Any:
        return self._call(sql, args, None)

    async def fetchrow(self, sql: str, *args: Any) -> Any:
        return self._call(sql, args, None)

    async def fetch(self, sql: str, *args: Any) -> Any:
        return self._call(sql, args, [])

    @contextlib.asynccontextmanager
    async def transaction(self) -> AsyncIterator[None]:
        self.calls.append(('BEGIN', ()))
        yield
        self.calls.append(('COMMIT', ()))


async def test_the_postgres_records_statements() -> None:
    """linear R38, offline: each operation's statement and arguments, NULs replaced (store R12a), a conflict
    doing nothing, a missing row raising; the statements themselves run on Postgres in I1."""
    from shibui_runtime.factory.linear.record.postgres import PgLinearRecord
    from shibui_runtime.factory.linear.record.postgres import PgLinearTx

    conn = RecordingConnection()
    tx = PgLinearTx(conn)  # type: ignore[arg-type]
    task = uuid4()
    prompt = prompt_row('session-1', body='hi\x00')
    conn.answers = [True, None]
    assert await tx.insert_prompt(prompt) is True
    assert await tx.insert_prompt(prompt) is False
    sql, args = conn.calls[0]
    columns = list(LinearPromptRow.model_fields)
    placeholders = ', '.join(f'${i + 1}' for i in range(len(columns)))
    expected = f'INSERT INTO linear_prompts ({", ".join(columns)}) VALUES ({placeholders})'  # noqa: S608 (expected)
    assert sql == f'{expected} ON CONFLICT (id) DO NOTHING RETURNING true'
    assert len(columns) == 15
    assert args[columns.index('body')] == 'hi\ufffd'
    conn.calls.clear()
    await tx.finish_prompt('p1', 'started', T0, task)
    await tx.set_waiting('s1', True, 'r\x00')
    await tx.set_seen_seq(task, 3)
    await tx.set_sweep_from(later(1))
    assert conn.calls == [
        ('UPDATE linear_prompts SET handled_at = $2, outcome = $3, task_id = $4 WHERE id = $1', ('p1', T0, 'started', task)),
        ('UPDATE linear_sessions SET request = $2, waits_for_repo = $3 WHERE id = $1', ('s1', 'r\ufffd', True)),
        ('UPDATE linear_tasks SET seen_seq = $2 WHERE task_id = $1', (task, 3)),
        ('UPDATE linear_state SET sweep_from = $1', (later(1),)),
    ]  # fmt: skip
    conn.answers = ['UPDATE 0', 'UPDATE 0']
    with pytest.raises(LookupError):
        await tx.finish_prompt('p2', 'noted', T0)
    with pytest.raises(LookupError):
        await tx.set_sweep_from(later(2))
    await tx._update('linear_prompts', 'p1', {})  # an empty update does nothing
    conn.calls.clear()
    session = session_row()
    post = post_row('comment:j1', session.id, task_id=task)
    link = link_row(task, session.id, 'issue-a')
    conn.answers = [True, None]
    assert await tx.insert_session(session) is True
    assert await tx.record_post(post) is False
    await tx.link_task(link)
    assert conn.calls[0][0].endswith('ON CONFLICT (id) DO NOTHING RETURNING true')
    assert conn.calls[0][0].startswith('INSERT INTO linear_sessions (')
    assert conn.calls[1][0].endswith('ON CONFLICT (key) DO NOTHING RETURNING true')
    assert conn.calls[2] == (
        'INSERT INTO linear_tasks (task_id, session_id, issue_id, seen_seq, linked_at) VALUES ($1, $2, $3, $4, $5)',
        (task, session.id, 'issue-a', -1, T0),
    )
    conn.calls.clear()
    state = {'first_start': T0, 'sweep_from': T0}
    conn.answers = [
        'INSERT 0 1', state, state, prompt.model_dump(), session.model_dump(), link.model_dump(), post.model_dump(),
        [prompt.model_dump()], [link.model_dump()], [link.model_dump()], [], None,
    ]  # fmt: skip
    assert await tx.start(T0) == LinearStateRow(first_start=T0, sweep_from=T0)
    assert await tx.get_state() == LinearStateRow(first_start=T0, sweep_from=T0)
    assert await tx.get_prompt(prompt.id) == prompt
    assert await tx.get_session(session.id) == session
    assert await tx.get_link(task) == link
    assert await tx.get_post(post.key) == post
    assert await tx.unhandled_prompts('session-1') == [prompt]
    assert await tx.links() == [link]
    assert await tx.links_of_session(session.id) == [link]
    assert await tx.links_of_issue('issue-b') == []
    assert await tx.get_post('comment:j2') is None
    assert conn.calls == [
        ('INSERT INTO linear_state (first_start, sweep_from) VALUES ($1, $1) ON CONFLICT DO NOTHING', (T0,)),
        ('SELECT first_start, sweep_from FROM linear_state', ()),
        ('SELECT first_start, sweep_from FROM linear_state', ()),
        ('SELECT * FROM linear_prompts WHERE id = $1', (prompt.id,)),
        ('SELECT * FROM linear_sessions WHERE id = $1', (session.id,)),
        ('SELECT * FROM linear_tasks WHERE task_id = $1', (task,)),
        ('SELECT * FROM linear_posts WHERE key = $1', (post.key,)),
        ('SELECT * FROM linear_prompts WHERE handled_at IS NULL AND ($1::text IS NULL OR session_id = $1::text)'
         ' ORDER BY created_at, id COLLATE "C"', ('session-1',)),
        ('SELECT * FROM linear_tasks ORDER BY linked_at, task_id', ()),
        ('SELECT * FROM linear_tasks WHERE session_id = $1 ORDER BY linked_at, task_id', (session.id,)),
        ('SELECT * FROM linear_tasks WHERE issue_id = $1 ORDER BY linked_at, task_id', ('issue-b',)),
        ('SELECT * FROM linear_posts WHERE key = $1', ('comment:j2',)),
    ]  # fmt: skip
    conn.calls.clear()
    conn.answers = [[prompt.model_dump()], True]
    assert await tx.forwarded_prompts('session-1') == [prompt]
    assert await tx.task_posted(task) is True
    assert conn.calls == [
        ("SELECT * FROM linear_prompts WHERE session_id = $1 AND outcome = 'forwarded'"
         ' ORDER BY handled_at DESC, created_at DESC, id COLLATE "C" DESC', ('session-1',)),
        ('SELECT EXISTS (SELECT 1 FROM linear_posts WHERE task_id = $1)', (task,)),
    ]  # fmt: skip
    conn.calls.clear()
    record = PgLinearRecord(connection=conn)  # type: ignore[arg-type]
    async with record.transaction() as in_tx:
        assert await in_tx.get_state() is None
    await record.ping()
    assert conn.calls == [
        ('BEGIN', ()),
        ('SELECT first_start, sweep_from FROM linear_state', ()),
        ('COMMIT', ()),
        ('SELECT 1', ()),
    ]
    await record.close()


class RefusingPool:
    """A pool whose database refuses the connection."""

    @contextlib.asynccontextmanager
    async def acquire(self, timeout: float | None = None) -> AsyncIterator[RecordingConnection]:
        raise ConnectionRefusedError(111, 'Connect call failed')
        yield RecordingConnection()  # never reached: an async generator needs its yield

    async def close(self) -> None:
        pass


class FailingConnection(RecordingConnection):
    def __init__(self, error: Exception) -> None:
        super().__init__()
        self.error = error

    async def fetchval(self, sql: str, *args: Any) -> Any:
        raise self.error


async def test_a_database_failure_is_told_by_is_db_failure() -> None:
    """orchestrator D9, as record/base.py says: the record has no unavailable error of its own. The Postgres record
    raises asyncpg's and the OS's errors, the memory record what `unavailable` holds, and the store's `is_db_failure`
    tells a database failure from any other error, which the loop doesn't wait out."""
    import asyncpg

    from shibui_runtime.factory.linear.record.postgres import PgLinearRecord
    from shibui_runtime.factory.linear.record.postgres import PgLinearTx
    from shibui_runtime.factory.store.postgres import is_db_failure

    record = PgLinearRecord(RefusingPool())  # type: ignore[arg-type]
    with pytest.raises(ConnectionRefusedError) as refused:
        async with record.transaction() as tx:
            await tx.get_state()
    assert is_db_failure(refused.value)
    with pytest.raises(ConnectionRefusedError):
        await record.ping()
    lost = asyncpg.ConnectionDoesNotExistError('connection was closed in the middle of operation')
    duplicate = asyncpg.UniqueViolationError('duplicate key value violates unique constraint')
    for error, failure in ((lost, True), (TimeoutError(), True), (duplicate, False)):
        with pytest.raises(type(error)) as raised:
            await PgLinearTx(FailingConnection(error)).record_post(post_row('k', 'session-1'))  # type: ignore[arg-type]
        assert is_db_failure(raised.value) is failure, type(error).__name__
    memory = MemoryLinearRecord()
    memory.unavailable = ConnectionRefusedError(111, 'Connect call failed')
    with pytest.raises(ConnectionRefusedError) as down:
        async with memory.transaction():
            pass
    assert is_db_failure(down.value)
    with pytest.raises(StoreUnavailableError) as no_answer:
        await memory.ping()
    assert is_db_failure(no_answer.value)
    memory.unavailable = None

    async def missing_row() -> None:
        async with memory.transaction() as tx:
            await tx.set_seen_seq(uuid4(), 1)

    with pytest.raises(LookupError) as missing:  # an update of a row that isn't there: not a database failure
        await missing_row()
    assert not is_db_failure(missing.value)


# --- the Postgres record's start (linear R2, store R4, R5, D19), with asyncpg's pool and connection faked ---

URL = 'postgresql://factory@postgres/factory'


class FakePool:
    def __init__(self) -> None:
        self.closed = False
        self.conn = RecordingConnection()

    @contextlib.asynccontextmanager
    async def acquire(self, timeout: float | None = None) -> AsyncIterator[RecordingConnection]:
        yield self.conn

    async def close(self) -> None:
        self.closed = True


class OwnConnection(RecordingConnection):
    """The migrations' connection of their own (store D19), which `connect` closes."""

    def __init__(self) -> None:
        super().__init__()
        self.closed = False

    async def close(self) -> None:
        self.closed = True


async def test_connect_runs_the_stores_migrations(monkeypatch: pytest.MonkeyPatch) -> None:
    """linear R2, store R4, R5, D19: once the database answers, a pool with the store's codec and the statement limit,
    and the store's runner on a connection of its own without the limit, closed after it; a failed migration, or that
    connection refused, closes the pool and fails the start."""
    from shibui_runtime.factory.linear.record import postgres
    from shibui_runtime.factory.store import database
    from shibui_runtime.factory.store.database import init_connection

    pool = FakePool()
    created: list[tuple[str, Any, Any]] = []
    opened: list[OwnConnection] = []
    migrated: list[Any] = []

    async def create_pool(url: str, **options: Any) -> FakePool:
        created.append((url, options['init'], options['command_timeout']))
        return pool

    async def connect(url: str, **options: Any) -> OwnConnection:
        assert (url, 'command_timeout' in options) == (URL, False)
        opened.append(OwnConnection())
        return opened[-1]

    async def migrate(conn: Any) -> list[str]:
        migrated.append(conn)
        return []

    monkeypatch.setattr(database.asyncpg, 'create_pool', create_pool)
    monkeypatch.setattr(database.asyncpg, 'connect', connect)
    monkeypatch.setattr(database, 'migrate', migrate)
    record = await postgres.PgLinearRecord.connect(URL, timeout_s=0.1)
    assert database.STATEMENT_TIMEOUT_S == 60.0
    assert created == [(URL, init_connection, 60.0)]
    assert len(opened) == 1
    assert migrated == opened
    assert opened[0].closed
    assert record.pool is pool  # type: ignore[comparison-overlap]
    async with record.transaction() as tx:
        await tx.links()
    await record.ping()
    assert pool.conn.calls == [
        ('BEGIN', ()),
        ('SELECT * FROM linear_tasks ORDER BY linked_at, task_id', ()),
        ('COMMIT', ()),
        ('SELECT 1', ()),
    ]
    await record.close()
    assert pool.closed

    async def migrate_fails(conn: Any) -> list[str]:
        raise MigrationError('0005_linear.sql changed after it was applied: a change is a new file')

    pool.closed = False
    monkeypatch.setattr(database, 'migrate', migrate_fails)
    with pytest.raises(MigrationError, match=r'0005_linear\.sql'):
        await postgres.PgLinearRecord.connect(URL, timeout_s=0.1)
    assert (pool.closed, opened[-1].closed) == (True, True)

    async def refuse(url: str, **options: Any) -> OwnConnection:
        raise ConnectionRefusedError(111, 'Connect call failed')

    pool.closed = False
    monkeypatch.setattr(database.asyncpg, 'connect', refuse)
    with pytest.raises(ConnectionRefusedError):
        await postgres.PgLinearRecord.connect(URL, timeout_s=0.1)
    assert pool.closed
    with pytest.raises(ValueError, match='a pool or a connection'):
        postgres.PgLinearRecord()
