"""A released prompt closes its session again (docs/specs/linear.md R18b, D22, decision 13; A3's R18b cases, A1's
hand-off), over the World: the fake Linear, the fake API and the in-memory record, with the webhook's app in front of
the worker, as `main.py` builds it.

Linear holds a reply written while a job runs (O5); the sweep stores it, and D5's note answers it. The task's end, a
`response`, releases it: Linear delivers it again as `prompted` and puts the session back to `pending`. R6's key drops
that delivery, and the webhook hands its activity's ID to the worker, which checks it at the end of its round: with no
`running` or `waiting` task in the session and the session `pending`, one `response` closes it again, R18a's ended
text, or R16's "Nothing is running here." for a released stop (decision 13), keyed `released:<activity id>`."""

from __future__ import annotations

import logging
from collections.abc import AsyncIterator
from dataclasses import dataclass
from typing import Any
from uuid import UUID

import httpx
import pytest

from shibui_runtime.factory.linear.posts import prompt_key
from shibui_runtime.factory.linear.prompts import BEFORE_END
from shibui_runtime.factory.linear.prompts import JOB_RUNNING
from shibui_runtime.factory.linear.prompts import NOTHING_RUNNING
from shibui_runtime.factory.linear.prompts import NOTHING_TO_APPROVE
from shibui_runtime.factory.linear.prompts import RELEASED_POST
from shibui_runtime.factory.linear.prompts import Prompts
from shibui_runtime.factory.linear.record import LinearPromptRow
from shibui_runtime.factory.linear.render import DONE
from shibui_runtime.factory.linear.render import DONE_LINE
from shibui_runtime.factory.linear.render import STOPPED
from shibui_runtime.factory.linear.webhook import create_app
from shibui_runtime.factory.linear.worker import Worker
from tests.factory_linear import HELD_REPLY
from tests.factory_linear import ISSUE
from tests.factory_linear import SESSION
from tests.factory_linear import STATE_OF_TYPE
from tests.factory_linear import WEBHOOK_SECRET
from tests.factory_linear import World
from tests.factory_linear import api_refused
from tests.factory_linear import deliver
from tests.factory_linear import delivery
from tests.factory_linear import graphql_error
from tests.factory_linear import load_payload
from tests.factory_linear import message_view
from tests.factory_linear import too_many

DONE_END = f'response: {DONE}\n\n{DONE_LINE}'
RELEASED_REPLY = f'response: {BEFORE_END}'
RELEASED_STOP = f'response: {NOTHING_RUNNING}'


@pytest.fixture
async def world() -> AsyncIterator[World]:
    w = World()
    yield w
    await w.close()


@dataclass
class Hooked:
    """A started worker over the World, behind the webhook's app with R18b's hand-off (`main.py`'s wiring)."""

    world: World
    worker: Worker
    client: httpx.AsyncClient

    async def again(self, prompt: LinearPromptRow, action: str = 'prompted') -> None:
        """Linear delivers the stored prompt again: answered 200, nothing stored or changed, and no call to Linear or
        the API before the answer (R6)."""
        w = self.world
        payload = load_payload(HELD_REPLY)
        payload['action'] = action
        payload['agentActivity']['id'] = prompt.id
        before, stored = list(w.order), dict(w.record.tables.prompts)
        response = await deliver(self.client, delivery(payload, w.clock.at))
        assert response.status_code == 200
        assert w.order == before
        assert w.record.tables.prompts == stored


@pytest.fixture
async def hooked(world: World) -> AsyncIterator[Hooked]:
    worker = await world.started()
    app = create_app(world.record, worker.wake, world.clock, WEBHOOK_SECRET, released=worker.released)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://linear') as client:
        yield Hooked(world, worker, client)


def keyed(w: World) -> list[str]:
    """The activities Linear took, but the ephemeral ones."""
    return [post for post in w.posts() if not post.startswith('ephemeral')]


def status_reads(w: World) -> int:
    return len(w.linear.reads('AgentSessionStatus'))


def released_key(prompt: LinearPromptRow) -> str:
    return prompt_key(RELEASED_POST, prompt.id)


async def a_held_reply_and_the_end(h: Hooked) -> tuple[UUID, LinearPromptRow]:
    """D5, O5: a reply written during a job, stored by the sweep, gets D5's note; the task ends, and the pass posts
    the end, a `response`, which is what releases the reply in Linear."""
    w = h.world
    task_id = w.task('running')
    reply = w.prompt('and add a test', came_by='sweep')
    await h.worker.tick()
    assert w.outcome(reply.id) == 'noted'
    assert keyed(w) == [f'thought: {JOB_RUNNING}']
    w.update(task_id, state='done')
    await h.worker.tick()
    assert keyed(w) == [f'thought: {JOB_RUNNING}', DONE_END]
    return task_id, reply


# --- R18b: the released reply and the released stop ---


async def test_a_released_reply_closes_its_session_once(hooked: Hooked) -> None:
    """R18b, D22: the held reply delivered again as `prompted` with the session `pending`: one `response` with R18a's
    ended text, keyed `released:<id>`, after one read of the session's status. A third delivery reads and posts
    nothing."""
    w = hooked.world
    _, reply = await a_held_reply_and_the_end(hooked)
    w.linear.session_statuses[SESSION] = 'pending'
    await hooked.again(reply)
    assert hooked.worker.woken
    await hooked.worker.checkpoint()
    assert keyed(w) == [f'thought: {JOB_RUNNING}', DONE_END, RELEASED_REPLY]
    assert released_key(reply) in w.record.tables.posts
    assert w.linear.reads('AgentSessionStatus') == [{'id': SESSION}]
    activities = len(w.linear.calls('AgentActivityCreate'))
    await hooked.again(reply)
    await hooked.worker.checkpoint()
    await hooked.worker.tick()
    assert keyed(w)[-1] == RELEASED_REPLY
    assert len(w.linear.calls('AgentActivityCreate')) == activities
    assert status_reads(w) == 1


async def test_a_released_stop_gets_nothing_is_running(hooked: Hooked) -> None:
    """R18b, decision 13: a `/stop` typed while a job runs, stored by the sweep, cancels the task, and the pass posts
    the end; the same activity delivered again with the session `pending` gets one `response`, R16's "Nothing is
    running here.", keyed `released:<id>`. A third delivery posts nothing."""
    w = hooked.world
    task_id = w.task('running')
    cancel = message_view('cancel', text='Stopped in Linear', source='linear')

    def cancelled(operation: str) -> None:
        if operation == 'cancel':
            w.update(task_id, state='cancelled', messages=[cancel])

    w.api.after = cancelled
    stop = w.prompt('/stop', came_by='sweep')
    await hooked.worker.tick()
    assert w.outcome(stop.id) == 'forwarded'
    assert keyed(w) == [f'response: {STOPPED}']
    w.linear.session_statuses[SESSION] = 'pending'
    await hooked.again(stop)
    await hooked.worker.checkpoint()
    assert keyed(w) == [f'response: {STOPPED}', RELEASED_STOP]
    assert released_key(stop) in w.record.tables.posts
    await hooked.again(stop)
    await hooked.worker.checkpoint()
    assert keyed(w) == [f'response: {STOPPED}', RELEASED_STOP]
    assert status_reads(w) == 1


@pytest.mark.parametrize('status', ['complete', 'awaitingInput', 'active'])
async def test_a_session_that_is_not_pending_gets_nothing(hooked: Hooked, status: str) -> None:
    """R18b: only a `pending` session gets the `response`; the ID is dropped either way."""
    w = hooked.world
    _, reply = await a_held_reply_and_the_end(hooked)
    w.linear.session_statuses[SESSION] = status
    await hooked.again(reply)
    await hooked.worker.checkpoint()
    await hooked.worker.tick()
    assert keyed(w) == [f'thought: {JOB_RUNNING}', DONE_END]
    assert released_key(reply) not in w.record.tables.posts
    assert status_reads(w) == 1


async def test_a_repeated_created_delivery_reads_and_posts_nothing(hooked: Hooked) -> None:
    """R18b, D22: a `created` delivery stored already changes nothing: no wake, no read, no post. The same activity
    delivered as `prompted` would get the `response`."""
    w = hooked.world
    w.session()
    prompt = w.prompt('Fix it', handled_at=w.clock(), outcome='started')
    w.linear.session_statuses[SESSION] = 'pending'
    await hooked.again(prompt, action='created')
    assert not hooked.worker.woken
    await hooked.worker.round()
    assert (status_reads(w), keyed(w)) == (0, [])
    await hooked.again(prompt)
    await hooked.worker.checkpoint()
    assert (status_reads(w), keyed(w)) == (1, [RELEASED_REPLY])


@pytest.mark.parametrize('state', ['running', 'waiting'])
async def test_a_session_with_an_unfinished_task_gets_nothing(hooked: Hooked, state: str) -> None:
    """R18b: a session whose task is `running` or `waiting` gets nothing: no read of its status, no post, and the ID is
    dropped, so that the task's end, later, brings no `response` of R18b."""
    w = hooked.world
    task_id = w.task(state)
    prompt = w.prompt('a reply', handled_at=w.clock(), outcome='noted')
    w.linear.session_statuses[SESSION] = 'pending'
    await hooked.again(prompt)
    await hooked.worker.checkpoint()
    assert w.api.ops() == ['read t1']
    assert (status_reads(w), keyed(w)) == (0, [])
    w.update(task_id, state='done')
    await hooked.worker.tick()
    assert keyed(w) == [DONE_END]
    assert status_reads(w) == 0
    assert released_key(prompt) not in w.record.tables.posts


# --- R18b: the failures ---


@pytest.mark.parametrize(
    ('fake', 'failing'),
    [('linear', 'AgentSessionStatus'), ('linear', 'AgentActivityCreate'), ('api', 'read')],
    ids=['AgentSessionStatus', 'AgentActivityCreate', 'api-read'],
)
async def test_failing_for_now_is_tried_at_the_next_tick(hooked: Hooked, fake: str, failing: str) -> None:
    """R18b, R8 (linear A3): the read of the session's status, the post, or the API's read of the session's tasks
    failing for now posts nothing and keeps the ID; a wake doesn't try it again, the next tick does, and posts the
    `response` once. The tasks are read before the status (R18b's order), so a failing API read reads no status."""
    w = hooked.world
    _, reply = await a_held_reply_and_the_end(hooked)
    w.linear.session_statuses[SESSION] = 'pending'
    if fake == 'linear':
        w.linear.fail(failing, too_many())
    else:
        w.api.fail(failing, api_refused())
    reads = 1 if fake == 'linear' else 0
    task_reads = w.api.ops().count('read t1')
    await hooked.again(reply)
    await hooked.worker.checkpoint()
    assert keyed(w) == [f'thought: {JOB_RUNNING}', DONE_END]
    assert status_reads(w) == reads
    assert w.api.ops().count('read t1') == task_reads + 1  # the check ran, at the checkpoint
    hooked.worker.wake()
    await hooked.worker.checkpoint()
    assert status_reads(w) == reads
    assert w.api.ops().count('read t1') == task_reads + 1  # not again on a wake
    await hooked.worker.tick()
    await hooked.worker.tick()
    assert keyed(w) == [f'thought: {JOB_RUNNING}', DONE_END, RELEASED_REPLY]
    assert status_reads(w) == reads + 1


@pytest.mark.parametrize('failing', ['AgentSessionStatus', 'AgentActivityCreate'])
async def test_r26s_error_drops_the_id(hooked: Hooked, caplog: pytest.LogCaptureFixture, failing: str) -> None:
    """R18b, R26: Linear's error on the read drops the ID, logged; on the post, a prompt's own, it is logged and not
    tried again. Either way nothing is posted, and the next tick neither reads nor posts."""
    w = hooked.world
    _, reply = await a_held_reply_and_the_end(hooked)
    w.linear.session_statuses[SESSION] = 'pending'
    w.linear.fail(failing, graphql_error('Entity not found: AgentSession', 'INVALID_INPUT'))
    await hooked.again(reply)
    await hooked.worker.checkpoint()
    assert keyed(w) == [f'thought: {JOB_RUNNING}', DONE_END]
    assert any(r.levelno == logging.WARNING and reply.id in r.getMessage() for r in caplog.records)
    activities = len(w.linear.calls('AgentActivityCreate'))
    await hooked.worker.tick()
    assert status_reads(w) == 1
    assert len(w.linear.calls('AgentActivityCreate')) == activities
    assert released_key(reply) not in w.record.tables.posts


async def test_a_session_held_back_by_a_failing_prompt_keeps_the_id(hooked: Hooked) -> None:
    """R18b, R8: a newer prompt of the session fails for now, so the round holds the session back, and the check
    keeps the ID rather than overtake the session's own answer. At the next tick the newer prompt starts a task (the
    issue closed, D24), which runs, so the released reply gets nothing."""
    w = hooked.world
    _, reply = await a_held_reply_and_the_end(hooked)
    w.linear.issue_states[ISSUE] = STATE_OF_TYPE['completed']
    w.linear.session_statuses[SESSION] = 'pending'
    w.linear.fail('Issue', too_many())
    newer = w.prompt('one more thing')
    await hooked.again(reply)
    await hooked.worker.checkpoint()
    assert w.outcome(newer.id) is None
    assert status_reads(w) == 0
    await hooked.worker.tick()
    assert w.outcome(newer.id) == 'started'
    await hooked.worker.tick()
    assert status_reads(w) == 0
    assert released_key(reply) not in w.record.tables.posts


@pytest.mark.parametrize('during', ['read', 'AgentSessionStatus'])
async def test_a_prompt_stored_while_the_check_runs_keeps_the_id(hooked: Hooked, during: str) -> None:
    """R18b, R8: a new reply the webhook stores while the check reads the session's task or its status is an answer
    the session still owes, so the check keeps the ID rather than close the session before it. At the next tick the
    new reply has started a task (the issue closed, D24), which runs, so the released reply gets nothing."""
    w = hooked.world
    _, reply = await a_held_reply_and_the_end(hooked)
    w.linear.issue_states[ISSUE] = STATE_OF_TYPE['completed']
    w.linear.session_statuses[SESSION] = 'pending'
    stored: list[LinearPromptRow] = []

    def store() -> None:
        if not stored:
            stored.append(w.prompt('one more thing'))  # the webhook stores it meanwhile

    if during == 'read':
        w.api.after = lambda operation: store() if operation == 'read' else None
    else:
        statuses = w.linear.answers['AgentSessionStatus']
        w.linear.answers['AgentSessionStatus'] = lambda variables: (store(), statuses(variables))[1]
    await hooked.again(reply)
    await hooked.worker.checkpoint()
    assert stored
    assert w.outcome(stored[0].id) is None
    assert keyed(w) == [f'thought: {JOB_RUNNING}', DONE_END]
    w.api.after = None
    await hooked.worker.tick()
    assert w.outcome(stored[0].id) == 'started'
    await hooked.worker.tick()
    assert released_key(reply) not in w.record.tables.posts
    assert RELEASED_REPLY not in keyed(w)


async def test_a_repeated_stop_before_its_end_is_posted_waits_for_it(hooked: Hooked) -> None:
    """R18b, R16, D21: a typed `/stop` under a question, delivered at once (the session `awaitingInput`, then
    `pending`), cancels the waiting task and is `forwarded`, and the pass owes its end, "Stopped.". A repeat of its
    delivery before that end is posted keeps the ID, with no status read and no post, rather than say "Nothing is
    running here." before "Stopped.". Once the end closed the session, the check drops the ID."""
    w = hooked.world
    task_id = w.task('waiting')
    cancel = message_view('cancel', text='Stopped in Linear', source='linear')
    w.api.after = lambda operation: (
        w.update(task_id, state='cancelled', messages=[cancel]) if operation == 'cancel' else None
    )
    stop = w.prompt('/stop')
    await hooked.worker.round()
    assert w.outcome(stop.id) == 'forwarded'
    assert keyed(w) == []
    w.linear.session_statuses[SESSION] = 'pending'
    await hooked.again(stop)
    await hooked.worker.checkpoint()
    assert (keyed(w), status_reads(w)) == ([], 0)
    await hooked.worker.tick()  # its round keeps the ID again, and its pass posts the end
    assert (keyed(w), status_reads(w)) == ([f'response: {STOPPED}'], 0)
    w.linear.session_statuses[SESSION] = 'complete'  # what the end's `response` leaves
    await hooked.worker.tick()
    await hooked.worker.tick()
    assert keyed(w) == [f'response: {STOPPED}']
    assert status_reads(w) == 1


async def test_an_unhandled_prompt_is_handled_as_any_other_and_the_id_goes(hooked: Hooked) -> None:
    """R18b: a delivery of a prompt stored and still unhandled (its handling failed for now) drops the ID: the prompt
    is handled at the next tick by its own rules, and no check follows."""
    w = hooked.world
    w.session()
    w.linear.session_statuses[SESSION] = 'pending'
    w.linear.fail('AgentActivityCreate', too_many())  # its note
    prompt = w.prompt('/approve')
    await hooked.again(prompt)
    await hooked.worker.checkpoint()
    assert w.outcome(prompt.id) is None
    await hooked.worker.tick()
    assert w.outcome(prompt.id) == 'noted'
    assert keyed(w) == [f'response: {NOTHING_TO_APPROVE}']
    assert status_reads(w) == 0
    assert released_key(prompt) not in w.record.tables.posts


async def test_a_bug_in_the_check_keeps_the_id(
    hooked: Hooked, caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    """R18b, R8 (decision 7): a bug's exception in the check is logged with its traceback and keeps the ID; the next
    tick posts."""
    w = hooked.world
    _, reply = await a_held_reply_and_the_end(hooked)
    w.linear.session_statuses[SESSION] = 'pending'
    real = Prompts.release
    tripped: list[bool] = []

    async def release(self: Prompts, activity_id: str) -> Any:
        if not tripped:
            tripped.append(True)
            raise KeyError('a bug')
        return await real(self, activity_id)

    monkeypatch.setattr(Prompts, 'release', release)
    await hooked.again(reply)
    await hooked.worker.checkpoint()
    [record] = [r for r in caplog.records if r.exc_info and reply.id in r.getMessage()]
    assert record.levelno == logging.ERROR
    assert keyed(w) == [f'thought: {JOB_RUNNING}', DONE_END]
    await hooked.worker.tick()
    assert keyed(w) == [f'thought: {JOB_RUNNING}', DONE_END, RELEASED_REPLY]
