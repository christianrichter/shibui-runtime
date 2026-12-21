"""The Linear adapter and the API's token (docs/specs/linear.md A11: R48, D23, with R8, R10 and R21), over the fake
Linear, the fake API and the in-memory record. The fake API answers 401 to a request without `Authorization: Bearer
<its token>` (tests/factory_linear.py), so every adapter test shows that the header is sent; here the API takes another
token than the adapter's (`world.api.token`), or answers one call 401 (`api_token_refused`).

The API's 401 is a call that fails for now (R8), never a refusal: the prompt stays unhandled, nothing ends `refused`
or `noted`, the call is sent again with the same ID (R10), a stop's cancel too, and the line that says so is an ERROR
naming FACTORY_API_TOKEN, never its value. A prompt gets R21's notice once, as for a 5xx (D31); the pass posts
nothing. Linear R1's required variable is test_factory_linear_webhook.py's."""

from __future__ import annotations

import logging
from datetime import timedelta
from uuid import UUID

import pytest

from shibui_runtime.factory.api_client import ApiTokenError
from shibui_runtime.factory.linear.for_now import FailsForNowError
from shibui_runtime.factory.linear.for_now import token_refused
from shibui_runtime.factory.linear.prompts import API_DOWN
from shibui_runtime.factory.linear.render import STOPPED
from shibui_runtime.factory.linear.timeline import read_task
from shibui_runtime.factory.testing import T0
from tests.factory_http import API_TOKEN
from tests.factory_linear import SESSION
from tests.factory_linear import World
from tests.factory_linear import api_refused
from tests.factory_linear import api_token_refused
from tests.factory_linear import job_view
from tests.factory_linear import message_view
from tests.factory_linear import prompt_pages

OTHER_TOKEN = 'other-token-' + 'y' * 32  # the tests' own
GOT_IT = 'ephemeral thought: Got it.'
NOTICE = f'thought: {API_DOWN}'  # R21, D31


def waiting(w: World) -> UUID:
    """A task waiting on a question that names a job; its question posted (so R18a lets a reply through)."""
    shape = job_view('shape')
    question = message_view('question', T0 - timedelta(days=2), approves_job_id=shape['id'])
    task_id = w.task('waiting', jobs=[shape], messages=[question])
    w.post(f'question:{question["id"]}', T0 - timedelta(days=1), SESSION)
    return task_id


def errors(caplog: pytest.LogCaptureFixture) -> list[str]:
    return [r.getMessage() for r in caplog.records if r.levelno == logging.ERROR]


def nothing_ended(world: World) -> None:
    """R48: no refusal was posted, so nothing ended `refused` or `noted`."""
    assert not [post for post in world.posts() if 'refused' in post]


def one_id(world: World, operation: str) -> None:
    """R10: every call of the write carried the same ID."""
    assert len({body['request_id'] for body in world.api.bodies(operation)}) == 1


async def test_the_fake_api_refuses_a_call_without_the_token(world: World) -> None:
    """A11, R48: the adapter's calls pass only with the token (so every adapter test shows the header); with another,
    a read fails for now with the API's 401 kept as its cause."""
    task_id = world.task('done')
    api = world.api_client()
    assert (await read_task(api, task_id)).id == task_id
    world.api.token = OTHER_TOKEN
    with pytest.raises(FailsForNowError) as caught:
        await read_task(api, task_id)
    assert isinstance(caught.value.__cause__, ApiTokenError)
    assert token_refused(caught.value)
    assert 'FACTORY_API_TOKEN' in str(caught.value)
    assert API_TOKEN not in str(caught.value)


@pytest.mark.parametrize(('body', 'operation'), [('a reply', 'reply'), ('/approve', 'approve')])
async def test_a_reply_and_an_approval_answered_401_stay_unhandled(world: World, body: str, operation: str) -> None:
    """A11, R48, R10: the API's 401 fails for now: the prompt stays unhandled, with no note (neither `refused` nor
    `noted`) but R21's notice once (D31), and the next tick sends it again with the same ID."""
    worker = await world.started()
    waiting(world)
    world.api.fail(operation, api_token_refused())
    prompt = world.prompt(body)
    await worker.round()
    assert world.outcome(prompt.id) is None
    assert world.posts() == [NOTICE]
    await worker.tick()
    assert world.outcome(prompt.id) == 'forwarded'
    assert world.api.ops()[:4] == ['read t1', f'{operation} t1', 'read t1', f'{operation} t1']
    one_id(world, operation)
    assert world.posts() == [NOTICE, GOT_IT]
    nothing_ended(world)


async def test_a_new_tasks_401_posts_r21s_notice_once_and_starts_once_it_passes(world: World) -> None:
    """A11, R48, R21: a new task's call answered 401 gets R21's notice once, by its key, as an API that doesn't answer
    does; the prompt waits, and starts its task once the token passes, each call with the same ID (R10)."""
    worker = await world.started()
    world.session()
    world.api.fail('submit', api_token_refused(), times=2)
    prompt = world.prompt('Fix it')
    await worker.round()
    assert world.outcome(prompt.id) is None
    await worker.tick()
    assert world.outcome(prompt.id) is None
    await worker.tick()
    assert world.outcome(prompt.id) == 'started'
    assert world.posts()[0] == f'thought: {API_DOWN}'
    assert world.posts().count(f'thought: {API_DOWN}') == 1
    assert world.api.ops()[:6] == ['repos', 'submit'] * 3  # linear R49: the names read again at each try
    one_id(world, 'submit')
    assert len(world.api.tasks) == 1
    nothing_ended(world)


async def test_a_read_answered_401_fails_for_now(world: World) -> None:
    """A11, R48, R8: a prompt's read answered 401 leaves it unhandled, with nothing posted but R21's notice once
    (D31); the next tick handles it."""
    worker = await world.started()
    waiting(world)
    world.api.fail('read', api_token_refused())
    prompt = world.prompt('a reply')
    await worker.round()
    assert world.outcome(prompt.id) is None
    assert world.posts() == [NOTICE]
    await worker.tick()
    assert world.outcome(prompt.id) == 'forwarded'
    assert world.posts() == [NOTICE, GOT_IT]


async def test_a_stops_cancel_answered_401_is_sent_again_and_answered_once(
    world: World, caplog: pytest.LogCaptureFixture
) -> None:
    """A11, R48, R10, R16: a stop's cancel answered 401 isn't answered but by R21's notice once (D31): the stop stays
    unhandled and the cancel goes again at each tick, with the same ID, until it passes; then `forwarded`, and the
    pass posts the end once."""
    worker = await world.started()
    task_id = world.task('running')
    world.api.fail('cancel', api_token_refused(), times=2)
    stop = world.prompt('stop', signal='stop')
    await worker.round()
    assert world.outcome(stop.id) is None
    await worker.tick()
    assert world.outcome(stop.id) is None
    await worker.tick()
    assert world.outcome(stop.id) == 'forwarded'
    assert world.api.ops().count('cancel t1') == 3
    one_id(world, 'cancel')
    assert [m for m in errors(caplog) if stop.id in m and 'FACTORY_API_TOKEN' in m]
    world.update(task_id, state='cancelled')
    await worker.tick()
    await worker.tick()
    assert [post for post in world.posts() if not post.startswith('ephemeral')] == [NOTICE, f'response: {STOPPED}']


async def test_the_pass_answered_401_posts_nothing_and_keeps_seen_seq(world: World) -> None:
    """A11, R48, R30: the pass's list or read answered 401 ends it with nothing posted and `seen_seq` unchanged; the
    next pass, the token passing, posts the task's end."""
    worker = await world.started()
    task_id = world.task('done', seen=-1)
    world.api.token = OTHER_TOKEN
    await worker.tick()
    assert world.api.ops() == ['list']
    world.api.token = API_TOKEN
    world.api.fail('read', api_token_refused())
    await worker.tick()
    assert world.api.ops() == ['list', 'list', 'read t1']
    assert (world.linear.requests, world.posts()) == ([], [])
    assert world.record.tables.links[task_id].seen_seq == -1
    await worker.tick()
    assert world.record.tables.links[task_id].seen_seq == 3
    assert [post.split(':')[0] for post in world.posts()] == ['response']


async def test_a_401_is_logged_at_error_naming_the_variable_without_the_value(
    world: World, caplog: pytest.LogCaptureFixture
) -> None:
    """A11, R48, R1: every 401 the adapter meets is an ERROR naming FACTORY_API_TOKEN, a prompt's in a tick's round
    and in the sweep's, and the pass's (a stop's cancel: the test above); neither token is in any log line; R8's other
    failures stay warnings."""
    caplog.set_level(logging.DEBUG)
    worker = await world.started()
    waiting(world)
    world.task('done', seen=-1)
    world.api.token = OTHER_TOKEN
    reply = world.prompt('a reply')
    await worker.tick()
    logged = errors(caplog)
    assert [m for m in logged if reply.id in m and 'FACTORY_API_TOKEN' in m]
    assert [m for m in logged if m.startswith('the pass ends here') and 'FACTORY_API_TOKEN' in m]
    caplog.clear()
    world.linear.answers['PromptActivities'] = prompt_pages([])
    stop = world.prompt('stop', signal='stop')  # a stop goes past the failed reply (R8)
    worker.wake()
    await worker.sweep_once()  # its checkpoint runs a round, in which the stop's read of the tasks is answered 401
    assert [m for m in errors(caplog) if stop.id in m and 'FACTORY_API_TOKEN' in m]
    caplog.clear()
    await worker.tick()  # the stop again, and the pass
    assert [m for m in errors(caplog) if stop.id in m and 'FACTORY_API_TOKEN' in m]
    assert [m for m in errors(caplog) if m.startswith('the pass ends here') and 'FACTORY_API_TOKEN' in m]
    for value in (API_TOKEN, OTHER_TOKEN):
        assert value not in caplog.text
    world.api.token = API_TOKEN
    world.api.fail('read', api_refused(), times=10)
    caplog.clear()
    await worker.tick()
    assert errors(caplog) == []
    assert [r for r in caplog.records if r.levelno == logging.WARNING and 'fails for now' in r.getMessage()]
