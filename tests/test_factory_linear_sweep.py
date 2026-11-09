"""The sweep (docs/specs/linear.md A8: R35 to R37, R11), over the fake Linear's `PromptActivities`, which serves the
prompts the newest first in pages, as Linear does (R35), and the in-memory record."""

from __future__ import annotations

import logging
from collections.abc import AsyncIterator
from datetime import datetime
from datetime import timedelta
from typing import Any

import pytest

from shibui_runtime.factory.linear.client import LinearGraphQLError
from shibui_runtime.factory.linear.client import LinearUnavailableError
from shibui_runtime.factory.linear.prompts import JOB_RUNNING
from shibui_runtime.factory.linear.sweep import node_row
from shibui_runtime.factory.linear.webhook import prompt_of
from tests.factory_linear import HELD_REPLY
from tests.factory_linear import ISSUE
from tests.factory_linear import MENTION
from tests.factory_linear import OTHER_APP
from tests.factory_linear import SESSION
from tests.factory_linear import START
from tests.factory_linear import STOP
from tests.factory_linear import World
from tests.factory_linear import activity_node
from tests.factory_linear import graphql_error
from tests.factory_linear import load_payload
from tests.factory_linear import prompt_pages
from tests.factory_linear import server_error
from tests.factory_rows import T0


@pytest.fixture
async def world() -> AsyncIterator[World]:
    w = World()
    yield w
    await w.close()


def node(created_at: datetime, session: str = SESSION, **fields: Any) -> dict[str, Any]:
    return activity_node(session, created_at, **({'issue': (ISSUE, 'ENG-1')} | fields))


def serve(w: World, nodes: list[dict[str, Any]], page_size: int = 2) -> None:
    w.linear.answers['PromptActivities'] = prompt_pages(nodes, page_size)


def sweep_from(w: World) -> datetime:
    assert w.record.tables.state is not None
    return w.record.tables.state.sweep_from


async def test_the_first_starts_times(world: World) -> None:
    """R37: at the first start, with no record of one, the first start and `sweep_from` are now; a later start keeps
    them."""
    first = await world.started()
    state = world.record.tables.state
    assert state is not None
    assert state.first_start == state.sweep_from
    assert START < state.first_start < START + timedelta(seconds=1)
    world.clock.advance(3600)
    again = await world.started()
    assert world.record.tables.state == state
    assert again.prompts.first_start == first.prompts.first_start == state.first_start


async def test_a_missed_prompt_starts_a_task(world: World) -> None:
    """A8, R35: a prompt no delivery brought is stored, marked `sweep`, and the worker woken; its round starts the
    task, R15's thought first."""
    worker = await world.started()
    missed = node(T0, activity_id='act-missed', body='Fix the sweep')
    serve(world, [missed])
    await worker.sweep_once()
    row = world.stored('act-missed')
    assert (row.came_by, row.body, row.session_id, row.issue_id, row.user_id) == (
        'sweep',
        'Fix the sweep',
        SESSION,
        ISSUE,
        missed['user']['id'],
    )
    assert row.session_url == missed['agentSession']['url']
    assert row.session_creator_id == missed['agentSession']['creator']['id']
    assert worker.woken
    await worker.round()
    assert world.outcome('act-missed') == 'started'
    assert world.posts() == ['thought: Received, looking at ENG-1.']


async def test_a_stored_prompt_one_before_sweep_from_and_another_apps_do_nothing(world: World) -> None:
    """A8, R35: a prompt stored already keeps its row (R6's key); one before `sweep_from` isn't read (`$after`); one
    in another app's session is left out (O2)."""
    worker = await world.started()
    stored = world.prompt('Fix it', id='act-stored')
    before = node(START - timedelta(seconds=1), activity_id='act-before')
    another = node(T0, activity_id='act-another-app', app_user=OTHER_APP)
    serve(world, [node(T0, activity_id='act-stored', body='changed'), before, another])
    assert await worker.sweep.run(worker.checkpoint) == 0
    assert list(world.record.tables.prompts) == ['act-stored']
    assert world.stored('act-stored') == stored
    assert not worker.woken
    [variables] = world.linear.reads('PromptActivities')
    assert datetime.fromisoformat(variables['after']) == worker.prompts.first_start


async def test_a_late_delivery_of_a_prompt_before_the_first_start_is_ignored(world: World) -> None:
    """A8, R11, D20: a delivery Linear retries after the adapter's first start, of a prompt written before it."""
    worker = await world.started()
    payload = load_payload('created_mention.json')
    payload['agentActivity']['createdAt'] = '2026-10-31T23:59:59.000Z'
    row, _ = prompt_of(payload, world.clock())
    assert row is not None
    world.record.tables.prompts[row.id] = row
    await worker.round()
    assert world.outcome(row.id) == 'ignored'
    assert world.posts() == []
    assert world.record.tables.sessions == {}


async def test_sweep_from_moves_after_a_complete_sweep_never_before_the_first_start_and_not_after_a_failed_one(
    world: World,
) -> None:
    """A8, R36: the sweep's start less 10 minutes, never before the first start; a failed sweep stores nothing and
    leaves it, whether its first page fails or a later one, for now (R8) or with Linear's error (R26)."""
    worker = await world.started()
    first_start = worker.prompts.first_start
    serve(world, [node(T0 + timedelta(seconds=n), activity_id=f'act-{n}') for n in range(3)], page_size=2)
    await worker.sweep_once()
    assert sweep_from(world) == first_start  # 10 minutes back would be before the first start
    world.clock.advance(3600)
    expected = world.clock.at + timedelta(microseconds=1) - timedelta(minutes=10)
    await worker.sweep_once()
    assert sweep_from(world) == expected
    world.clock.advance(3600)
    serve(world, [node(world.clock.at, activity_id=f'act-late-{n}') for n in range(3)], page_size=2)
    for failure in (server_error(), graphql_error('Something broke', 'INTERNAL_ERROR')):
        world.linear.fail('PromptActivities', failure)
        with pytest.raises((LinearUnavailableError, LinearGraphQLError)):
            await worker.sweep_once()
        assert sweep_from(world) == expected
    assert not [p for p in world.record.tables.prompts if p.startswith('act-late')]


async def test_a_sweep_that_fails_on_a_later_page_stores_nothing(world: World) -> None:
    worker = await world.started()
    serve(world, [node(T0 + timedelta(seconds=n), activity_id=f'act-{n}') for n in range(5)], page_size=2)
    real = world.linear.answers['PromptActivities']
    pages = 0

    def answer(variables: dict[str, Any]) -> dict[str, Any]:
        nonlocal pages
        pages += 1
        if pages == 2:
            world.linear.fail('PromptActivities', server_error())
        return real(variables)

    world.linear.answers['PromptActivities'] = answer
    with pytest.raises(LinearUnavailableError):
        await worker.sweep_once()
    assert world.record.tables.prompts == {}
    assert sweep_from(world) == worker.prompts.first_start


async def test_several_pages_served_newest_first_are_stored_oldest_first(world: World) -> None:
    """A8, R35: every page read, with the previous page's cursor; the prompts sorted by `(createdAt, id)` and stored
    in one transaction, so R7's order holds across pages."""
    worker = await world.started()
    times = [T0 + timedelta(seconds=s) for s in (5, 1, 4, 2, 3)]
    nodes = [node(at, activity_id=f'act-{at.second}') for at in times]
    nodes.append(node(T0 + timedelta(seconds=3), activity_id='act-3-b'))  # a tie on createdAt, ordered by ID
    serve(world, nodes, page_size=2)
    assert await worker.sweep.run(worker.checkpoint) == 6
    assert list(world.record.tables.prompts) == ['act-1', 'act-2', 'act-3', 'act-3-b', 'act-4', 'act-5']
    reads = world.linear.reads('PromptActivities')
    assert [r['cursor'] for r in reads] == [None, 'cursor-2', 'cursor-4']
    async with world.record.transaction() as tx:
        assert [p.id for p in await tx.unhandled_prompts()] == list(world.record.tables.prompts)


async def test_a_sessions_reply_and_its_delegation_on_two_pages_are_handled_in_order(world: World) -> None:
    """A8: the reply is the newer, so Linear serves it on the first page; the delegation comes first all the same:
    it starts the task, and the reply, written while it runs, gets D5's note."""
    worker = await world.started()
    delegation = node(T0, activity_id='act-delegation', body='Fix the sweep')
    reply = node(T0 + timedelta(seconds=30), activity_id='act-reply', body='and add a test')
    serve(world, [delegation, reply], page_size=1)
    await worker.sweep_once()
    await worker.round()
    assert (world.outcome('act-delegation'), world.outcome('act-reply')) == ('started', 'noted')
    assert world.posts() == ['thought: Received, looking at ENG-1.', f'thought: {JOB_RUNNING}']


async def test_a_held_prompt_is_stored_and_handled(world: World) -> None:
    """A8, O5, D5: a reply Linear holds while a job runs (`queued`, no `sentAt`) is in the sweep at once and gets D5's
    note; its delivery, after the task's end, stores nothing new."""
    worker = await world.started()
    world.task('running')
    held = node(T0, activity_id='act-held', body='and add a test', queued=True, sentAt=None)
    serve(world, [held])
    await worker.sweep_once()
    await worker.round()
    assert world.outcome('act-held') == 'noted'
    assert world.posts() == [f'thought: {JOB_RUNNING}']
    async with world.record.transaction() as tx:
        assert not await tx.insert_prompt(world.stored('act-held').model_copy(update={'came_by': 'webhook'}))


async def test_a_stored_prompt_no_delivery_brought_is_logged(world: World, caplog: pytest.LogCaptureFixture) -> None:
    """R37: the sign of a webhook that fails."""
    caplog.set_level(logging.INFO)
    worker = await world.started()
    serve(world, [node(T0, activity_id='act-missed', body='a body that is never logged')])
    await worker.sweep_once()
    assert any('act-missed' in r.getMessage() and r.levelno == logging.WARNING for r in caplog.records)
    assert 'a body that is never logged' not in caplog.text


@pytest.mark.parametrize('name', [MENTION, HELD_REPLY, STOP])
def test_a_node_and_its_payload_give_the_same_row(name: str) -> None:
    """R6, R35: a prompt the sweep reads gives the row its delivery gives, but for how it came. The fixtures'
    `agentActivity` carries `user.id`, and their `agentSession` `creator.id`, as the sweep's query has them."""
    payload = load_payload(name)
    node = {**payload['agentActivity'], 'agentSession': payload['agentSession']}
    swept = node_row(node, T0)
    delivered, missing = prompt_of(payload, T0)
    assert swept is not None
    assert delivered is not None, missing
    assert (swept.came_by, delivered.came_by) == ('sweep', 'webhook')
    assert swept.model_dump(exclude={'came_by'}) == delivered.model_dump(exclude={'came_by'})


async def test_a_node_without_a_field_r6_needs_is_skipped(world: World, caplog: pytest.LogCaptureFixture) -> None:
    """R35: a node is mapped to R6's row; one that lacks a field is skipped, named by its ID and the field."""
    caplog.set_level(logging.WARNING)
    worker = await world.started()
    broken = node(T0, activity_id='act-broken')
    broken['agentSession']['creator'] = None
    without_issue = node(T0, activity_id='act-no-issue', issue=None)
    no_body = node(T0, activity_id='act-no-body', body=None)
    serve(world, [broken, without_issue, no_body])
    assert await worker.sweep.run(worker.checkpoint) == 2
    assert 'act-broken' in caplog.text
    assert 'agentSession.creator.id' in caplog.text
    assert (world.stored('act-no-issue').issue_id, world.stored('act-no-body').body) == (None, '')
