"""The Linear adapter's worker (docs/specs/linear.md A2: R7 to R10): the order, the hold, the checkpoint, a call that
hangs, a database failure, and R10 with the fakes raising httpx's real errors, across a restart: a new worker over
the same record. A tick runs the pass after its round (R30), so a test that ticks sees the pass's calls and its
running line too; the pass itself is tested in test_factory_linear_follow.py."""

from __future__ import annotations

import asyncio
import contextlib
import logging
import time
from datetime import timedelta
from typing import Any
from uuid import UUID

import httpx
import pytest

from shibui_runtime.factory.linear.client import LinearClient
from shibui_runtime.factory.linear.client import LinearUnavailableError
from shibui_runtime.factory.linear.follow import DECIDING
from shibui_runtime.factory.linear.posts import post_id
from shibui_runtime.factory.linear.prompts import API_DOWN
from shibui_runtime.factory.linear.prompts import JOB_RUNNING
from shibui_runtime.factory.linear.prompts import NOTHING_RUNNING
from shibui_runtime.factory.linear.prompts import NOTHING_TO_APPROVE
from shibui_runtime.factory.linear.prompts import SET_ASIDE
from shibui_runtime.factory.linear.prompts import Prompts
from shibui_runtime.factory.linear.record import LinearPromptRow
from shibui_runtime.factory.linear.render import STOPPED
from shibui_runtime.factory.linear.worker import BUG_TRIES
from shibui_runtime.factory.store import StoreUnavailableError
from shibui_runtime.factory.testing import T0
from tests.factory_linear import CLIENT_ID
from tests.factory_linear import CLIENT_SECRET
from tests.factory_linear import ISSUE
from tests.factory_linear import OTHER_SESSION
from tests.factory_linear import SESSION
from tests.factory_linear import ApiFailure
from tests.factory_linear import Redirect
from tests.factory_linear import World
from tests.factory_linear import activity_node
from tests.factory_linear import api_answer
from tests.factory_linear import api_lost
from tests.factory_linear import api_read_timeout
from tests.factory_linear import api_refused
from tests.factory_linear import graphql_error
from tests.factory_linear import hanging_server
from tests.factory_linear import issue_node
from tests.factory_linear import job_view
from tests.factory_linear import message_view
from tests.factory_linear import prompt_pages
from tests.factory_linear import too_many

HUNG_S = 0.3  # a client's timeout, lowered for the hang (R7)
GOT_IT = 'ephemeral thought: Got it.'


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


def lost_start(prompt: LinearPromptRow) -> UUID:
    """R10: the prompt's `api-task:` ID (R16)."""
    return post_id(f'api-task:{prompt.id}')


@pytest.mark.parametrize(('body', 'operation'), [('a reply', 'reply'), ('/approve', 'approve')])
async def test_a_stop_goes_past_a_failing_prompt_and_ends_it(world: World, body: str, operation: str) -> None:
    """R8, R16: past a failing reply, whose `api-task:` ID names no task (404), and a failing approval (R18)."""
    worker = await world.started()
    task_id = waiting(world)
    world.api.fail(operation, api_refused())
    failing = world.prompt(body)
    stop = world.prompt('stop', signal='stop')
    await worker.round()
    assert (world.outcome(failing.id), world.outcome(stop.id)) == ('ignored', 'forwarded')
    lost = [f'cancel {lost_start(failing)}'] if operation == 'reply' else []
    assert world.api.ops() == ['read t1', f'{operation} t1', 'read t1', *lost, 'cancel t1']
    assert list(world.record.tables.links) == [task_id]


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
    assert world.api.ops() == ['read t1', 'reply t1', 'read t1', f'cancel {lost_start(failing)}', 'cancel t1']


async def test_a_pass_stops_for_a_waiting_prompt(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    """R7, A3: the pass and the sweep run the checkpoint between any two calls, so a prompt that arrives meanwhile is
    handled before the next call. The pass is a stub that calls the checkpoint; the sweep's pages are real."""
    seen: list[str | None] = []

    async def follow() -> None:
        prompt = world.prompt('Fix it')
        worker.wake()
        await worker.checkpoint()
        seen.append(world.outcome(prompt.id))

    worker = await world.started()
    monkeypatch.setattr(worker.following, 'run', follow)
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
    """R7, R10: a read that hangs and a `POST /tasks` that hangs both fail for now (R8), each with R21's notice (D31);
    neither prompt is handled."""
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
    assert (world.outcome(read.id), world.outcome(submit.id)) == (None, None)
    assert world.posts() == [f'thought: {API_DOWN}', 'thought: Received, looking at ENG-2.', f'thought: {API_DOWN}']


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


async def test_database_failures_while_a_prompt_is_handled_reach_the_loop_and_are_not_counted(world: World) -> None:
    """R8, orchestrator D9, D26: the record going away during a prompt's handling at three ticks running, then a good
    tick."""
    worker = await world.started()
    world.session()
    world.api.after = lambda op: setattr(world.record, 'unavailable', OSError('gone')) if op == 'submit' else None
    prompt = world.prompt('Fix it')
    for _ in range(BUG_TRIES):
        world.record.unavailable = None
        with pytest.raises(OSError, match='gone'):
            await worker.tick()
    world.record.unavailable = None
    world.api.after = None
    await worker.tick()
    assert world.outcome(prompt.id) == 'started'
    assert SET_ASIDE_POST not in world.posts()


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


# --- R8, D26: a prompt that keeps failing ---

SET_ASIDE_POST = f'error: {SET_ASIDE}'


def failing(monkeypatch: pytest.MonkeyPatch, prompt_id: str, errors: list[BaseException]) -> list[str]:
    """Prompts.handle raises the next of `errors` for the prompt, while there is one, and handles every other prompt
    as it does; each of its calls for the prompt is counted in the list it returns."""
    real = Prompts.handle
    calls: list[str] = []

    async def handle(self: Prompts, prompt: LinearPromptRow) -> Any:
        if prompt.id == prompt_id:
            calls.append(prompt.id)
            if errors:
                raise errors.pop(0)
        return await real(self, prompt)

    monkeypatch.setattr(Prompts, 'handle', handle)
    return calls


@pytest.mark.parametrize('body', ['Fix it', 'stop'])
async def test_d26_a_prompt_failing_three_ticks_running_is_set_aside(
    world: World, monkeypatch: pytest.MonkeyPatch, body: str
) -> None:
    """R8, D26: a prompt, a stop too, whose handling raises a bug's exception at three ticks running gets the
    `error` activity and ends `refused`, with no fourth try; its session's next prompt, held back until then (R8), is
    handled at that tick."""
    worker = await world.started()
    world.session()
    buggy = world.prompt(body, signal='stop' if body == 'stop' else None)
    later = world.prompt('/approve')
    calls = failing(monkeypatch, buggy.id, [KeyError('a bug')] * 5)
    await worker.round()
    await worker.tick()
    assert (world.outcome(buggy.id), world.outcome(later.id), world.posts()) == (None, None, [])
    await worker.tick()
    assert (world.outcome(buggy.id), world.outcome(later.id)) == ('refused', 'noted')
    assert world.posts() == [SET_ASIDE_POST, f'response: {NOTHING_TO_APPROVE}']
    assert f'failed:{buggy.id}' in world.record.tables.posts
    assert len(calls) == 3
    await worker.tick()
    assert len(calls) == 3


@pytest.mark.parametrize('between', [LinearUnavailableError('no answer'), OSError('gone')], ids=['for-now', 'database'])
async def test_d26_a_failure_between_bugs_neither_counts_nor_resets(
    world: World, monkeypatch: pytest.MonkeyPatch, between: Exception
) -> None:
    """R8, D26 (orchestrator D9 for the database failure): a bug, then a failure for now or a database failure, then
    two bugs, at four tries."""
    worker = await world.started()
    world.session()
    buggy = world.prompt('Fix it')
    calls = failing(monkeypatch, buggy.id, [KeyError('a bug'), between, KeyError('a bug'), KeyError('a bug')])
    await worker.round()
    with pytest.raises(OSError, match='gone') if isinstance(between, OSError) else contextlib.nullcontext():
        await worker.tick()
    await worker.tick()
    assert (world.outcome(buggy.id), world.posts()) == (None, [])
    await worker.tick()
    assert world.outcome(buggy.id) == 'refused'
    assert world.posts() == [SET_ASIDE_POST]
    assert len(calls) == 4


async def test_d26_the_post_failing_for_now_goes_out_at_the_next_tick_without_a_fourth_try(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """R8, D26: the `error` activity failing for now leaves the prompt for the next tick, which goes straight to the
    post."""
    worker = await world.started()
    world.session()
    buggy = world.prompt('Fix it')
    calls = failing(monkeypatch, buggy.id, [KeyError('a bug')] * 5)
    await worker.round()
    await worker.tick()
    world.linear.fail('AgentActivityCreate', too_many())
    await worker.tick()
    assert world.outcome(buggy.id) is None
    await worker.tick()
    assert world.outcome(buggy.id) == 'refused'
    assert world.posts() == [SET_ASIDE_POST]
    assert len(calls) == 3


@pytest.mark.parametrize('how', ['linears-error', 'a-bug'])
async def test_d26_linears_error_or_a_bug_on_the_post_still_ends_it_refused(
    world: World, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, how: str
) -> None:
    """R8, D26, R26: the post is a prompt's own: Linear's error on it is logged, and any other exception while posting
    it too; the prompt ends `refused` either way."""
    worker = await world.started()
    world.session()
    buggy = world.prompt('Fix it')
    failing(monkeypatch, buggy.id, [KeyError('a bug')] * 5)
    await worker.round()
    await worker.tick()
    if how == 'linears-error':
        world.linear.fail('AgentActivityCreate', graphql_error('Argument Validation Error', 'INPUT_ERROR'))
    else:

        async def broken(*args: Any, **kwargs: Any) -> Any:
            raise ValueError('a bug in the post')

        monkeypatch.setattr(worker.poster, 'activity', broken)
    await worker.tick()
    assert world.outcome(buggy.id) == 'refused'
    assert world.posts() == []
    if how == 'linears-error':
        assert f'prompt {buggy.id}: its post failed was dropped (R26)' in caplog.text
    else:
        [record] = [r for r in caplog.records if r.exc_info and 'sets it aside' in r.getMessage()]
        assert buggy.id in record.getMessage()


async def test_d26_a_bug_while_setting_aside_holds_back_its_session_only(
    world: World, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """R8, D26: the outcome's write of a prompt set aside raising a bug's exception once, and another session's prompt
    stored before that tick."""
    worker = await world.started()
    world.issues['issue-2'] = issue_node('issue-2', 'ENG-2')
    world.session()
    buggy = world.prompt('Fix it')
    calls = failing(monkeypatch, buggy.id, [KeyError('a bug')] * 5)
    real = Prompts.set_aside
    broken: list[bool] = []

    async def set_aside(self: Prompts, prompt: LinearPromptRow) -> Any:
        if not broken:
            broken.append(True)
            raise LookupError('linear_prompts: no row')
        return await real(self, prompt)

    monkeypatch.setattr(Prompts, 'set_aside', set_aside)
    await worker.round()
    await worker.tick()
    other = world.prompt('Fix ENG-2', session_id=OTHER_SESSION, issue_id='issue-2', issue_identifier='ENG-2')
    await worker.tick()
    assert (world.outcome(buggy.id), world.outcome(other.id)) == (None, 'started')
    [record] = [r for r in caplog.records if r.exc_info and 'setting it aside failed' in r.getMessage()]
    assert buggy.id in record.getMessage()
    await worker.tick()
    assert world.outcome(buggy.id) == 'refused'
    assert len(calls) == 3


# --- R10 ---


def request_ids(w: World, operation: str) -> list[str]:
    return [body['request_id'] for body in w.api.bodies(operation)]


def set_up(w: World, operation: str) -> str:
    """For a write of `operation`: a session to start a task in, or a task waiting on a question that names a job;
    the prompt's body."""
    if operation == 'submit':
        w.session()
        return 'Fix it'
    waiting(w)
    return '/approve' if operation == 'approve' else 'a reply'


def write_went_through(w: World, operation: str, prompt: LinearPromptRow, calls: int) -> None:
    """R10: the prompt's outcome is as if the first answer had arrived: one task, linked to the session, `started`;
    or the reply or approval `forwarded` with "Got it." once. `calls` of the write, each with the same ID."""
    ids = request_ids(w, operation)
    assert len(ids) == calls
    assert len(set(ids)) == 1
    if operation == 'submit':
        [task_id] = w.api.tasks
        assert (w.outcome(prompt.id), w.stored(prompt.id).task_id, str(task_id)) == ('started', task_id, ids[0])
        assert w.record.tables.links[task_id].session_id == SESSION
    else:
        assert w.outcome(prompt.id) == 'forwarded'
        assert [post for post in w.posts() if post == GOT_IT] == [GOT_IT]


@pytest.mark.parametrize('failure', [api_refused(), api_answer(503, 'the database does not answer')])
async def test_r10_no_effect_is_tried_again_across_a_restart_with_the_same_id(world: World, failure: Any) -> None:
    """R10: a call that couldn't connect, or got a 5xx, fails for now (R8), and is tried again by a new worker over
    the same record, with the same ID."""
    worker = await world.started()
    waiting(world)
    world.api.fail('reply', failure)
    prompt = world.prompt('a reply')
    await worker.round()
    assert world.outcome(prompt.id) is None
    restarted = await world.started()
    await restarted.round()
    assert world.api.ops() == ['read t1', 'reply t1', 'read t1', 'reply t1']
    write_went_through(world, 'reply', prompt, calls=2)


@pytest.mark.parametrize('operation', ['submit', 'reply', 'approve'])
@pytest.mark.parametrize('lost', [False, True], ids=['before-acting', 'after-acting'])
@pytest.mark.parametrize('error', [httpx.ReadTimeout, httpx.RemoteProtocolError])
async def test_r10_a_write_whose_answer_was_lost_is_sent_again_with_its_id(
    world: World, operation: str, lost: bool, error: type[httpx.TransportError]
) -> None:
    """R10, A2: httpx's real errors after the connection was made, before or after the API acted, fail for now; the
    next tick sends the write again with the same ID, and the outcome is as if the first answer had arrived. A reply
    or an approval that landed is found on the timeline and not sent again (R10)."""
    worker = await world.started()
    body = set_up(world, operation)
    world.api.fail(operation, ApiFailure(error=error, lost=lost))
    prompt = world.prompt(body)
    await worker.round()
    assert world.outcome(prompt.id) is None
    await worker.tick()
    write_went_through(world, operation, prompt, calls=1 if lost and operation != 'submit' else 2)


@pytest.mark.parametrize('operation', ['submit', 'reply', 'approve'])
async def test_r10_a_crash_after_the_api_acted_ends_as_if_answered(world: World, operation: str) -> None:
    """R10, A2: the API acted, and the record failed before the outcome (a crash, or a failed write): a new worker
    tries again with the same ID: the task's repeat gets the first answer and links that task; a reply or an approval
    is found on the timeline. No note."""
    worker = await world.started()
    body = set_up(world, operation)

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
    await restarted.round()
    write_went_through(world, operation, prompt, calls=2 if operation == 'submit' else 1)
    assert [post for post in world.posts() if not post.startswith('ephemeral')] == []


async def test_a_stops_cancel_that_timed_out_is_sent_again_with_its_id_and_takes_a_409(world: World) -> None:
    """R10, R16: a stop's cancel that timed out fails for now, with R21's notice (D31); the next tick reads the
    session's tasks again and cancels the one still running with the same ID. The task was cancelled meanwhile, so the
    API answers 409, and a fresh read of the task says `cancelled`: it counts as stopped (D31). One answer:
    `forwarded`, no post of its own; the tick's pass posts the end (A3)."""
    worker = await world.started()
    task_id = world.task('running')
    world.api.fail('cancel', api_read_timeout())
    stop = world.prompt('stop', signal='stop')
    await worker.round()
    assert world.outcome(stop.id) is None
    cancelled: list[bool] = []

    def cancel_after_the_read(operation: str) -> None:  # the task is cancelled from elsewhere once the stop read it
        if operation == 'read' and not cancelled:
            cancelled.append(True)
            world.update(task_id, state='cancelled')

    world.api.after = cancel_after_the_read
    await worker.tick()
    assert world.outcome(stop.id) == 'forwarded'
    assert world.api.ops() == ['read t1', 'cancel t1', 'read t1', 'cancel t1', 'read t1', 'list', 'read t1']
    first, second = request_ids(world, 'cancel')
    assert first == second
    assert world.posts() == [f'thought: {API_DOWN}', f'response: {STOPPED}']


@pytest.mark.parametrize('how', ['answer-lost', 'crash'])
async def test_r16_a_stop_whose_cancel_landed_ends_forwarded_with_no_note(world: World, how: str) -> None:
    """R16, R10 (Nov 16 2026): a stop whose cancel landed, its answer lost or the record failing after it,
    finds its own cancel on the timeline of the task, which the orchestrator has cancelled meanwhile: no second
    cancel, `forwarded` with no note, and the pass posts only the task's end, "Stopped.". A lost answer got R21's
    notice once (D31)."""
    worker = await world.started()
    task_id = world.task('running')
    if how == 'answer-lost':
        world.api.fail('cancel', api_lost())
    else:
        world.api.after = lambda op: setattr(world.record, 'unavailable', OSError('gone')) if op == 'cancel' else None
    stop = world.prompt('stop', signal='stop')
    await worker.guarded(worker.round, 'a round')
    assert world.outcome(stop.id) is None
    world.record.unavailable = None
    world.api.after = None
    world.update(task_id, state='cancelled')
    await worker.tick()
    assert world.outcome(stop.id) == 'forwarded'
    assert world.api.ops().count('cancel t1') == 1
    notice = [f'thought: {API_DOWN}'] if how == 'answer-lost' else []
    assert [post for post in world.posts() if not post.startswith('ephemeral')] == [*notice, f'response: {STOPPED}']


async def test_r16_a_stop_sends_the_cancels_left_after_one_landed(world: World) -> None:
    """R16, R10: of two tasks, the first's cancel landed and its answer was lost; the next try finds it on the
    first's timeline and cancels the second, still running, with its own ID. The lost answer got R21's notice (D31)."""
    worker = await world.started()
    first = world.task('running')
    second = world.task('running')
    world.api.fail('cancel', api_lost())
    stop = world.prompt('stop', signal='stop')
    await worker.round()
    assert world.outcome(stop.id) is None
    world.update(first, state='cancelled')
    restarted = await world.started()
    await restarted.round()
    assert world.outcome(stop.id) == 'forwarded'
    assert [op for op in world.api.ops() if op.startswith('cancel')] == ['cancel t1', 'cancel t2']
    assert request_ids(world, 'cancel') == [
        str(post_id(f'api-cancel:{stop.id}:{first}')),
        str(post_id(f'api-cancel:{stop.id}:{second}')),
    ]
    assert world.posts() == [f'thought: {API_DOWN}']


@pytest.mark.parametrize('first_cancel', ['answered', 'timed-out'])
async def test_r16_a_stop_cancels_and_links_the_task_of_a_lost_start(world: World, first_cancel: str) -> None:
    """R16, R10, D25, A2: a stop before the retry of a start whose answer was lost, its cancel answered at once or
    timing out first (the start's own retry then comes first at the next tick)."""
    worker = await world.started()
    world.session()
    world.api.fail('submit', api_lost())
    start = world.prompt('Fix it')
    await worker.round()
    [task_id] = world.api.tasks
    assert (world.outcome(start.id), task_id) == (None, lost_start(start))
    if first_cancel == 'timed-out':
        world.api.fail('cancel', api_read_timeout())
    stop = world.prompt('stop', signal='stop')
    await worker.round()
    if first_cancel == 'timed-out':
        assert (world.outcome(start.id), world.outcome(stop.id)) == (None, None)
        assert task_id not in world.record.tables.links
        await worker.tick()
    started = 'ignored' if first_cancel == 'answered' else 'started'
    assert (world.outcome(start.id), world.outcome(stop.id)) == (started, 'forwarded')
    link = world.record.tables.links[task_id]
    assert (link.session_id, link.issue_id) == (SESSION, ISSUE)
    assert set(request_ids(world, 'cancel')) == {str(post_id(f'api-cancel:{stop.id}:{task_id}'))}
    assert list(world.api.tasks) == [task_id]
    world.update(task_id, state='cancelled')
    await worker.tick()
    assert [post for post in world.posts() if not post.startswith(('ephemeral', 'thought'))] == [f'response: {STOPPED}']


@pytest.mark.parametrize('answer', [404, 422])
async def test_r16_a_lost_starts_cancel_that_finds_no_task_links_nothing(world: World, answer: int) -> None:
    """R16, A2: the start's `api-task:` ID names no task (404), or its cancel is refused (422, as an API pod of the
    image before answers it in the rollout store R28 accepts)."""
    worker = await world.started()
    world.session()
    world.api.fail('submit', api_refused())  # no task was created
    start = world.prompt('Fix it')
    await worker.round()
    if answer == 422:
        world.api.fail('cancel', api_answer(422, 'request_id: Extra inputs are not permitted'))
    stop = world.prompt('stop', signal='stop')
    await worker.round()
    assert world.record.tables.links == {}
    assert world.api.ops()[-1] == f'cancel {lost_start(start)}'
    if answer == 404:
        assert (world.outcome(stop.id), world.posts()[-1]) == ('noted', f'response: {NOTHING_RUNNING}')
    else:
        refusal = 'response: The factory refused it: request_id: Extra inputs are not permitted'
        assert (world.outcome(stop.id), world.posts()[-1]) == ('refused', refusal)


async def test_r16_another_stops_cancel_is_not_its_own(world: World) -> None:
    """R16, R10: a cancelled task whose cancel came from another stop or from `srt` leaves this stop with nothing to
    stop: "Nothing is running here.", `noted`."""
    worker = await world.started()
    world.task('cancelled', messages=[message_view('cancel', text='Stopped in Linear', source='linear')])
    stop = world.prompt('stop', signal='stop')
    await worker.round()
    assert world.outcome(stop.id) == 'noted'
    assert world.posts() == [f'response: {NOTHING_RUNNING}']
    assert world.api.ops() == ['read t1']


async def test_r16_ends_older_unhandled_prompts_ignored(world: World) -> None:
    """R16: the session's older unhandled prompts end `ignored` at a stop, one that failed for now among them."""
    world.task('running')
    older = world.prompt('Fix it')
    stop = world.prompt('stop', signal='stop')
    worker = await world.started()
    world.linear.fail('AgentActivityCreate', graphql_error('Rate limit exceeded', 'RATELIMITED'))  # the older's note
    await worker.round()
    assert (world.outcome(older.id), world.outcome(stop.id)) == ('ignored', 'forwarded')


# --- R7: the loop ---


async def test_run_sweeps_at_start_ticks_and_wakes(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    """R7: the sweep first, at start, and on its timer; a tick every poll, each with the pass after its round; a
    round on each wake."""
    ticks: list[float] = []

    async def follow() -> None:
        ticks.append(time.monotonic())

    world.linear.answers['PromptActivities'] = prompt_pages([])
    worker = await world.started(poll_s=0.05, sweep_s=0.3)
    monkeypatch.setattr(worker.following, 'run', follow)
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


async def test_d31_a_stops_link_of_a_lost_start_holds_before_its_record(world: World) -> None:
    """R16, D31, A2: a stop before the retry of a start whose answer was lost, its task not yet recorded (api R29): the
    cancel's 202 links the task to the session in the same round, the start ends `ignored` and the stop `forwarded`,
    and nothing is counted as a bug; the start's lost answer got R21's notice once."""
    worker = await world.started()
    world.session()
    world.api.lag = True
    world.api.fail('submit', api_lost())
    start = world.prompt('Fix it')
    await worker.round()
    [task_id] = world.api.tasks
    assert task_id in world.api.runs
    stop = world.prompt('stop', signal='stop')
    await worker.round()
    assert (world.outcome(start.id), world.outcome(stop.id)) == ('ignored', 'forwarded')
    link = world.record.tables.links[task_id]
    assert (link.session_id, link.issue_id, link.seen_seq) == (SESSION, ISSUE, -1)
    assert world.api.ops() == ['repos', 'submit', 'cancel t1']  # R49: the start's repo from the labels
    assert worker._bugs == {}
    assert world.posts() == [f'thought: {API_DOWN}']
