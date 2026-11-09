"""The Linear adapter's worker (docs/specs/linear.md A2: R7 to R10): the order, the hold, the checkpoint, a call that
hangs, a database failure, and R10 with the fakes raising httpx's real errors, across a restart: a new worker over
the same record. A tick runs the pass after its round (R30), so a test that ticks sees the pass's calls and its
running line too; the pass itself is tested in test_factory_linear_follow.py."""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import AsyncIterator
from datetime import timedelta
from typing import Any
from uuid import UUID

import httpx
import pytest

from shibui_runtime.factory.linear.client import LinearClient
from shibui_runtime.factory.linear.follow import DECIDING
from shibui_runtime.factory.linear.prompts import JOB_RUNNING
from shibui_runtime.factory.linear.prompts import MAY_NOT_HAVE_GONE_THROUGH
from shibui_runtime.factory.linear.prompts import Prompts
from shibui_runtime.factory.linear.record import LinearPromptRow
from shibui_runtime.factory.linear.worker import Worker
from shibui_runtime.factory.store import StoreUnavailableError
from tests.factory_linear import CLIENT_ID
from tests.factory_linear import CLIENT_SECRET
from tests.factory_linear import ISSUE
from tests.factory_linear import OTHER_SESSION
from tests.factory_linear import SESSION
from tests.factory_linear import Redirect
from tests.factory_linear import World
from tests.factory_linear import activity_node
from tests.factory_linear import api_answer
from tests.factory_linear import api_dropped
from tests.factory_linear import api_read_timeout
from tests.factory_linear import api_refused
from tests.factory_linear import graphql_error
from tests.factory_linear import hanging_server
from tests.factory_linear import issue_node
from tests.factory_linear import job_view
from tests.factory_linear import message_view
from tests.factory_linear import prompt_pages
from tests.factory_linear import too_many
from tests.factory_rows import T0

HUNG_S = 0.3  # a client's timeout, lowered for the hang (R7)


@pytest.fixture
async def world() -> AsyncIterator[World]:
    w = World()
    yield w
    await w.close()


def waiting(w: World, session: str = SESSION) -> UUID:
    """A task waiting on a question that names a job; its question posted (so R18a lets a reply through)."""
    shape = job_view('shape')
    question = message_view('question', T0 - timedelta(days=2), approves_job_id=shape['id'])
    task_id = w.task('waiting', session=session, jobs=[shape], messages=[question])
    w.post(f'question:{question["id"]}', T0 - timedelta(days=1), session)
    return task_id


# --- R7: the order ---


async def test_prompts_oldest_first(world: World) -> None:
    """R7: oldest first by `createdAt`, whatever order they were stored in."""
    worker = await world.started()
    for session, seconds in (('s-c', 3), ('s-a', 1), ('s-b', 2)):
        world.prompt('Fix it', session_id=session, at=T0 + timedelta(seconds=seconds))
    await worker.round()
    thoughts = [a['agentSessionId'] for a in world.activities() if a['content']['type'] == 'thought']
    assert thoughts == ['s-a', 's-b', 's-c']


async def test_a_failing_prompt_holds_back_its_sessions_later_ones_and_no_other_sessions(world: World) -> None:
    """R8: a prompt that fails for now holds back its session's later prompts, to keep their order, and no other
    session's."""
    worker = await world.started()
    world.issues['issue-2'] = issue_node('issue-2', 'ENG-2')
    world.session()
    world.session(OTHER_SESSION, issue_id='issue-2', issue_identifier='ENG-2')
    world.linear.fail('Issue', too_many())
    failing = world.prompt('Fix it')
    later = world.prompt('and the docs')
    other = world.prompt('Fix ENG-2', session_id=OTHER_SESSION, issue_id='issue-2', issue_identifier='ENG-2')
    await worker.round()
    assert [world.outcome(p.id) for p in (failing, later, other)] == [None, None, 'started']
    await worker.tick()
    assert [world.outcome(p.id) for p in (failing, later)] == ['started', 'noted']
    # the tick's pass then reads both new tasks and posts each its running line (R34)
    assert world.posts()[-3:] == [f'thought: {JOB_RUNNING}', *[f'ephemeral thought: {DECIDING}'] * 2]


async def test_a_failed_prompt_is_not_tried_again_on_a_wake_before_the_next_tick(world: World) -> None:
    """R8: a wake for another session doesn't repeat the prompt that failed; the next tick does."""
    worker = await world.started()
    world.session()
    world.linear.fail('Issue', too_many())
    failing = world.prompt('Fix it')
    await worker.round()
    worker.wake()
    await worker.checkpoint()
    assert len(world.linear.reads('Issue')) == 1
    assert world.outcome(failing.id) is None
    await worker.tick()
    assert world.outcome(failing.id) == 'started'
    assert len(world.linear.reads('Issue')) == 2


async def test_the_worker_counts_every_round_it_runs(world: World) -> None:
    """R30: `rounds` grows by one for each round the worker runs, however it came: a direct one, a tick's, a wake's at
    a checkpoint, and one that fails partway; a checkpoint without a wake runs none."""
    worker = await world.started()
    assert worker.rounds == 0
    await worker.round()
    assert worker.rounds == 1
    await worker.tick()
    assert worker.rounds == 2
    await worker.checkpoint()
    assert worker.rounds == 2
    worker.wake()
    await worker.checkpoint()
    assert worker.rounds == 3
    world.record.unavailable = StoreUnavailableError('the database does not answer')
    await worker.guarded(worker.round, 'a round')
    assert worker.rounds == 4


async def test_a_stop_goes_past_a_failing_prompt_and_ends_it(world: World) -> None:
    """R8, R16: a stop is never held back; it ends the session's older unhandled prompts, `ignored`."""
    worker = await world.started()
    waiting(world)
    world.api.fail('reply', api_refused())
    failing = world.prompt('a reply')
    stop = world.prompt('stop', signal='stop')
    await worker.round()
    assert (world.outcome(failing.id), world.outcome(stop.id)) == ('ignored', 'forwarded')
    assert world.api.ops() == ['read t1', 'reply t1', 'read t1', 'cancel t1']


async def test_a_typed_stop_goes_past_a_failing_prompt_and_ends_it(world: World) -> None:
    """R8, R16, D21: a typed `/stop`, with no signal, is a stop everywhere a stop is special: never held back behind
    its session's failing prompt, which it ends `ignored`."""
    worker = await world.started()
    waiting(world)
    world.api.fail('reply', api_refused())
    failing = world.prompt('a reply')
    stop = world.prompt('/stop it is the wrong repo')
    await worker.round()
    assert stop.signal is None
    assert (world.outcome(failing.id), world.outcome(stop.id)) == ('ignored', 'forwarded')
    assert world.api.ops() == ['read t1', 'reply t1', 'read t1', 'cancel t1']


async def test_a_pass_stops_for_a_waiting_prompt(world: World) -> None:
    """R7, A3: the pass and the sweep run the checkpoint between any two calls, so a prompt that arrives meanwhile is
    handled before the next call. The pass is a stub that calls the checkpoint; the sweep's pages are real."""
    seen: list[str | None] = []

    async def follow(worker: Worker) -> None:
        prompt = world.prompt('Fix it')
        worker.wake()
        await worker.checkpoint()
        seen.append(world.outcome(prompt.id))

    worker = await world.started(follow=follow)
    await worker.tick()
    assert seen == ['started']

    other = World()
    pages = prompt_pages([activity_node('s-x', T0 + timedelta(seconds=n), issue=(ISSUE, 'ENG-1')) for n in range(4)], 2)
    delivered: list[LinearPromptRow] = []

    def answer(variables: dict[str, Any]) -> dict[str, Any]:
        if not delivered:  # the first page: a delivery arrives meanwhile
            delivered.append(other.prompt('Fix it', session_id='s-delivered'))
            sweeper.wake()
        return pages(variables)

    other.linear.answers['PromptActivities'] = answer
    sweeper = await other.started()
    await sweeper.sweep_once()
    first_page, second_page = (i for i, e in enumerate(other.order) if e == 'linear PromptActivities')
    handled = other.order.index('linear AgentActivityCreate')  # the delivered prompt's thought
    assert first_page < handled < second_page
    assert other.outcome(delivered[0].id) == 'started'
    await other.close()


# --- R7: a call that hangs ---


async def test_a_call_to_linear_that_hangs_times_out(world: World) -> None:
    """R7, R8: Linear hangs (the token request here); the call ends after the client's timeout and the prompt fails
    for now."""
    async with hanging_server() as port:
        linear = LinearClient(CLIENT_ID, CLIENT_SECRET, transport=Redirect(port), timeout=HUNG_S)
        worker = await world.started(linear=linear)
        prompt = world.prompt('Fix it')
        started = time.monotonic()
        await worker.round()
        assert time.monotonic() - started < 5
        await linear.close()
    assert world.outcome(prompt.id) is None
    assert world.record.tables.sessions == {}  # R15: unrecorded, so the next try posts the thought again


async def test_a_call_to_the_api_that_hangs_times_out(world: World) -> None:
    """R7, R10: a read that hangs fails for now (R8); a `POST /tasks` that hangs may have landed: R10's note, and
    the prompt `refused`."""
    world.issues['issue-2'] = issue_node('issue-2', 'ENG-2')
    async with hanging_server() as port:
        api = world.api_client(f'http://127.0.0.1:{port}', transport=None, timeout=HUNG_S)
        worker = await world.started(api=api)
        world.task('running')
        read = world.prompt('a reply')
        submit = world.prompt('Fix ENG-2', session_id=OTHER_SESSION, issue_id='issue-2', issue_identifier='ENG-2')
        started = time.monotonic()
        await worker.round()
        assert time.monotonic() - started < 5
    assert world.outcome(read.id) is None
    assert world.outcome(submit.id) == 'refused'
    assert world.posts() == ['thought: Received, looking at ENG-2.', f'response: {MAY_NOT_HAVE_GONE_THROUGH}']
    assert world.stored(submit.id).sending == {'call': 'task'}


# --- R8 ---


async def test_a_429_fails_for_now(world: World) -> None:
    worker = await world.started()
    world.linear.fail('AgentActivityCreate', too_many())
    prompt = world.prompt('Fix it')
    await worker.round()
    assert world.outcome(prompt.id) is None
    await worker.tick()
    assert world.outcome(prompt.id) == 'started'
    assert world.posts() == ['thought: Received, looking at ENG-1.', f'ephemeral thought: {DECIDING}']  # R34


async def test_a_database_failure_and_the_loop_going_on(world: World, caplog: pytest.LogCaptureFixture) -> None:
    """R8, orchestrator D9: the loop logs a database failure, waits, and goes on; the prompt is handled once the
    database is back."""
    worker = await world.started()
    prompt = world.prompt('Fix it')
    world.record.unavailable = StoreUnavailableError('the database does not answer')
    await worker.guarded(worker.round, 'a round')
    assert 'a database failure' in caplog.text
    world.record.unavailable = None
    await worker.guarded(worker.round, 'a round')
    assert world.outcome(prompt.id) == 'started'


async def test_a_database_failure_waits_db_retry_s(world: World) -> None:
    worker = await world.started(db_retry_s=0.2)
    world.record.unavailable = OSError('connection refused')
    started = time.monotonic()
    await worker.guarded(worker.tick, 'the tick')
    assert time.monotonic() - started >= 0.2


async def test_a_bug_in_one_prompt_does_not_kill_the_loop(
    world: World, caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    """R8: any other exception while handling a prompt is logged with its traceback; the prompt counts as failed for
    now, and the round goes on."""
    worker = await world.started()
    world.issues['issue-2'] = issue_node('issue-2', 'ENG-2')
    buggy = world.prompt('Fix it')
    fine = world.prompt('Fix ENG-2', session_id=OTHER_SESSION, issue_id='issue-2', issue_identifier='ENG-2')
    real = Prompts.handle

    async def handle(self: Prompts, prompt: LinearPromptRow) -> Any:
        if prompt.id == buggy.id:
            raise KeyError('a bug')
        return await real(self, prompt)

    monkeypatch.setattr(Prompts, 'handle', handle)
    await worker.round()
    assert (world.outcome(buggy.id), world.outcome(fine.id)) == (None, 'started')
    [record] = [r for r in caplog.records if r.exc_info and buggy.id in r.getMessage()]
    assert record.levelno == logging.ERROR


# --- R10 ---


@pytest.mark.parametrize('failure', [api_refused(), api_answer(503, 'the database does not answer')])
async def test_r10_no_effect_clears_and_is_tried_again_across_a_restart(world: World, failure: Any) -> None:
    """R10: a call that couldn't connect, or got a 5xx, took no effect: its record is cleared, and it is tried again,
    by a new worker over the same record too."""
    worker = await world.started()
    waiting(world)
    world.api.fail('reply', failure)
    prompt = world.prompt('a reply')
    await worker.round()
    assert (world.outcome(prompt.id), world.stored(prompt.id).sending) == (None, None)
    restarted = await world.started()
    await restarted.round()
    assert world.outcome(prompt.id) == 'forwarded'
    assert world.api.ops() == ['read t1', 'reply t1', 'read t1', 'reply t1']


@pytest.mark.parametrize('failure', [api_read_timeout(), api_dropped()])
async def test_r10_a_call_that_timed_out_after_connecting_is_not_repeated(world: World, failure: Any) -> None:
    """R10: a call that timed out or lost its connection after connecting may have landed: R10's note, `refused`, and
    no second call, after a restart neither."""
    worker = await world.started()
    task_id = waiting(world)
    world.api.fail('reply', failure)
    prompt = world.prompt('a reply')
    await worker.round()
    assert world.outcome(prompt.id) == 'refused'
    assert world.posts() == [f'elicitation: {MAY_NOT_HAVE_GONE_THROUGH}']
    assert world.stored(prompt.id).sending == {'call': 'reply', 'task': str(task_id)}
    restarted = await world.started()
    await restarted.tick()
    assert world.api.ops() == ['read t1', 'reply t1', 'list']  # the pass lists the tasks, and t1's is unchanged


async def test_r10_a_crash_after_sending_was_written_never_sends(world: World) -> None:
    """R10: a prompt found with `sending` and no outcome, after a crash before its call: R10's note, never the call."""
    task_id = waiting(world)
    prompt = world.prompt('a reply', sending={'call': 'reply', 'task': str(task_id)})
    worker = await world.started()
    await worker.round()
    assert world.outcome(prompt.id) == 'refused'
    assert world.posts() == [f'elicitation: {MAY_NOT_HAVE_GONE_THROUGH}']
    assert world.api.ops() == ['read t1']  # the note's type, never the reply


@pytest.mark.parametrize(('body', 'operation'), [('a reply', 'reply'), ('/approve', 'approve'), ('Fix it', 'submit')])
async def test_r10_a_crash_after_the_call_is_never_repeated(world: World, body: str, operation: str) -> None:
    """R10: the API acted, and the record failed before the outcome (a crash, or a failed write): a new worker gives
    R10's note once and never repeats the call; a task started so has no link."""
    worker = await world.started()
    if operation != 'submit':
        waiting(world)
    else:
        world.session()

    def crash(op: str) -> None:
        if op == operation:
            world.record.unavailable = OSError('the database went away')

    world.api.after = crash
    prompt = world.prompt(body)
    await worker.guarded(worker.round, 'a round')
    assert world.outcome(prompt.id) is None
    world.record.unavailable = None
    world.api.after = None
    restarted = await world.started()
    await restarted.tick()
    await restarted.tick()
    assert world.outcome(prompt.id) == 'refused'
    assert world.posts()[-1].endswith(MAY_NOT_HAVE_GONE_THROUGH)
    assert len(world.posts()) == 1
    assert [op for op in world.api.ops() if not op.startswith(('read', 'list'))] == [  # the reads, the pass's too
        operation if operation == 'submit' else f'{operation} t1'
    ]
    if operation == 'submit':
        assert len(world.api.tasks) == 1
        assert world.record.tables.links == {}


async def test_a_stops_cancel_that_timed_out_is_sent_again_and_takes_a_409(world: World) -> None:
    """R10: a stop records the tasks it cancels and sends those cancels again until they answer, after a timeout as
    after a crash; a 409 means the task is cancelled already. One answer: `forwarded`, no post of its own (the pass
    posts the end, A3). The fake task still runs, so the tick's pass reads it and posts its running line (R34)."""
    worker = await world.started()
    world.task('running')
    world.api.fail('cancel', api_read_timeout())
    world.api.fail('cancel', api_answer(409, 'cancelled already'))
    stop = world.prompt('stop', signal='stop')
    await worker.round()
    assert world.outcome(stop.id) is None
    assert world.stored(stop.id).sending == {'call': 'cancel', 'tasks': [str(next(iter(world.api.tasks)))]}
    await worker.tick()
    assert world.outcome(stop.id) == 'forwarded'
    assert world.api.ops() == ['read t1', 'cancel t1', 'cancel t1', 'list', 'read t1']
    assert world.posts() == [f'ephemeral thought: {DECIDING}']


async def test_a_stop_found_after_a_crash_sends_its_cancels_again(world: World) -> None:
    """R10: a stop found with its cancels recorded and no outcome sends them again, without reading the session's
    tasks; a 409 counts."""
    first = world.task('cancelled')
    second = world.task('running')
    stop = world.prompt('stop', signal='stop', sending={'call': 'cancel', 'tasks': [str(first), str(second)]})
    worker = await world.started()
    await worker.round()
    assert world.outcome(stop.id) == 'forwarded'
    assert world.api.ops() == ['cancel t1', 'cancel t2']
    assert world.posts() == []


async def test_r16_ends_older_prompts_whatever_their_sending(world: World, caplog: pytest.LogCaptureFixture) -> None:
    """R16: the session's older unhandled prompts end `ignored` at a stop, whatever their `sending`; one whose
    `sending` isn't a cancel is logged with its ID and call."""
    world.task('running')
    older = world.prompt('Fix it', sending={'call': 'task'})
    stop = world.prompt('stop', signal='stop')
    worker = await world.started()
    world.linear.fail('AgentActivityCreate', graphql_error('Rate limit exceeded', 'RATELIMITED'))  # the older's note
    await worker.round()
    assert (world.outcome(older.id), world.outcome(stop.id)) == ('ignored', 'forwarded')
    assert any(older.id in r.getMessage() and 'task' in r.getMessage() for r in caplog.records)


# --- R7: the loop ---


async def test_run_sweeps_at_start_ticks_and_wakes(world: World) -> None:
    """R7: the sweep first, at start, and on its timer; a tick every poll, each with the pass after its round; a
    round on each wake."""
    ticks: list[float] = []

    async def follow(worker: Worker) -> None:
        ticks.append(time.monotonic())

    world.linear.answers['PromptActivities'] = prompt_pages([])
    worker = await world.started(follow=follow, poll_s=0.05, sweep_s=0.3)
    running = asyncio.create_task(worker.run())
    try:
        await asyncio.sleep(0.05)
        assert world.order[:2] == ['linear Viewer', 'linear PromptActivities']
        prompt = world.prompt('Fix it')
        worker.wake()
        for _ in range(100):
            if world.outcome(prompt.id) is not None:
                break
            await asyncio.sleep(0.01)
        assert world.outcome(prompt.id) == 'started'
        await asyncio.sleep(0.5)
    finally:
        running.cancel()
        with pytest.raises(asyncio.CancelledError):
            await running
    assert len(ticks) >= 5
    assert len(world.linear.reads('PromptActivities')) >= 2


async def test_the_run_goes_on_after_a_failed_sweep(world: World, caplog: pytest.LogCaptureFixture) -> None:
    """R2, R8: Linear away at start: the sweep fails and is logged, and the loop goes on."""
    world.linear.fail('Viewer', too_many(), times=50)
    worker = await world.started(poll_s=0.02, sweep_s=0.05)
    running = asyncio.create_task(worker.run())
    await asyncio.sleep(0.2)
    running.cancel()
    with pytest.raises(asyncio.CancelledError):
        await running
    assert caplog.text.count('the sweep fails for now') >= 2


def test_the_hang_transport_is_real() -> None:
    assert isinstance(Redirect(1).inner, httpx.AsyncHTTPTransport)


async def test_a_sweep_that_linear_refuses_is_a_warning_and_the_loop_goes_on(
    world: World, caplog: pytest.LogCaptureFixture
) -> None:
    """R26, R36: a read of the sweep answered with Linear's error fails the sweep, which the loop logs and goes on;
    no traceback, since it is no bug."""
    worker = await world.started()
    world.linear.fail('Viewer', graphql_error('Something broke', 'INTERNAL_ERROR'))
    await worker.guarded(worker.sweep_once, 'the sweep')
    [record] = [r for r in caplog.records if r.name.endswith('worker')]
    assert (record.levelno, record.exc_info) == (logging.WARNING, None)
    assert 'the sweep fails for now' in record.getMessage()
