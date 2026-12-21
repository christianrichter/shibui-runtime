"""The pass and the running line (docs/specs/linear.md A7: R30 to R32, R34), over the World: the fake Linear, the fake
API and the in-memory record, through a worker's tick (a round, then the pass). Also the readers the pass needs (R30,
R29), and the cases A3 and A5 leave to the MR that builds the pass: R18a's "the next pass then posting it", the
repeated question that reaches the chat through R18a's reset, the end a pass posts after a stop, and `seen_seq` held
while the next post goes out. A restart is a new worker over the same record and fakes."""

from __future__ import annotations

import json
import logging
from datetime import timedelta
from typing import Any
from uuid import UUID
from uuid import uuid4

import httpx
import pytest

from shibui_runtime.factory.api_client import ApiClient
from shibui_runtime.factory.api_models import JobView
from shibui_runtime.factory.linear import follow as follow_module
from shibui_runtime.factory.linear.client import GRAPHQL_URL
from shibui_runtime.factory.linear.follow import DECIDING
from shibui_runtime.factory.linear.follow import running_line
from shibui_runtime.factory.linear.for_now import FailsForNowError
from shibui_runtime.factory.linear.posts import HOLD_S
from shibui_runtime.factory.linear.posts import end_key
from shibui_runtime.factory.linear.posts import in_review_key
from shibui_runtime.factory.linear.posts import line_key
from shibui_runtime.factory.linear.posts import question_key
from shibui_runtime.factory.linear.prompts import BEFORE_END
from shibui_runtime.factory.linear.prompts import BEFORE_QUESTION
from shibui_runtime.factory.linear.render import APPROVE_IT
from shibui_runtime.factory.linear.render import DONE
from shibui_runtime.factory.linear.render import DONE_LINE
from shibui_runtime.factory.linear.render import FAILED_LINE
from shibui_runtime.factory.linear.render import STOPPED
from shibui_runtime.factory.linear.render import job_line
from shibui_runtime.factory.linear.timeline import TaskGoneError
from shibui_runtime.factory.linear.timeline import read_decisions
from shibui_runtime.factory.linear.timeline import read_task
from shibui_runtime.factory.linear.timeline import read_tasks
from shibui_runtime.factory.linear.worker import Worker
from shibui_runtime.factory.testing import T0
from tests.factory_http import API_TOKEN
from tests.factory_linear import ISSUE
from tests.factory_linear import SESSION
from tests.factory_linear import START
from tests.factory_linear import World
from tests.factory_linear import api_answer
from tests.factory_linear import api_read_timeout
from tests.factory_linear import api_refused
from tests.factory_linear import api_text
from tests.factory_linear import decision_detail
from tests.factory_linear import decision_view
from tests.factory_linear import graphql_error
from tests.factory_linear import job_view
from tests.factory_linear import message_view
from tests.factory_linear import post_row
from tests.factory_linear import timeline
from tests.factory_linear import too_many
from tests.factory_samples import sample

MR_1 = sample('implement')['mr_url']
MR_2 = 'https://gitlab.com/example-org/runtime/-/merge_requests/100'
DONE_END = f'response: {DONE}\n\n{DONE_LINE}'


def seen(w: World, task_id: UUID) -> int:
    return w.record.tables.links[task_id].seen_seq


def comments(w: World) -> list[str]:
    """Each comment's first line, in the order Linear took them."""
    return [values['body'].split('\n')[0] for values in w.linear.comments.values()]


def head(job: dict[str, Any], task_id: UUID) -> str:
    return f'**{job["template"]}** job {job["id"][:8]}, task {str(task_id)[:8]}'


def line(job: dict[str, Any]) -> str:
    return f'thought: {job_line(JobView.model_validate(job))}'


def keyed(w: World) -> list[str]:
    """The activities Linear took, but the ephemeral ones."""
    return [post for post in w.posts() if not post.startswith('ephemeral')]


def finished(job: dict[str, Any], template: str | None = None, **fields: Any) -> dict[str, Any]:
    """The job, finished with its template's sample result."""
    return job | {'state': 'finished', 'result': sample(template or job['template'])} | fields


def no_doubles(w: World) -> None:
    """R25, D16: every create Linear got made something: no key went out twice, not even one Linear refused by its
    ID."""
    assert len(w.linear.calls('AgentActivityCreate')) == len(w.linear.activities)
    assert len(w.linear.calls('CommentCreate')) == len(w.linear.comments)


# --- R30, R29: the readers ---


async def test_the_readers_take_the_apis_shapes(world: World) -> None:
    """R30: `GET /tasks?limit=500` and the timeline's `status_seq`; R28, R29: the jobs', messages' and decisions'
    fields; api R23: the decisions with their output."""
    job = job_view(
        'shape',
        'failed',
        attempt=2,
        started_at=T0,
        ended_at=T0 + timedelta(hours=1),
        failure_reason='timeout',
        cost_usd=0.5,
    )
    cancel = message_view('cancel', text='wrong repo', source='api')
    decision = decision_view('fail', reason='gave up')
    task_id = world.task('failed', jobs=[job], messages=[cancel], decisions=[decision], status_seq=9)
    world.api.decisions[task_id] = [decision_detail('complete', {'action': 'complete', 'summary': 'S'})]
    api = world.api_client()
    [listed] = await read_tasks(api)
    assert (listed.id, listed.state, listed.status_seq) == (task_id, 'failed', 9)
    view = await read_task(api, task_id)
    assert view.status_seq == 9
    [found] = view.jobs
    assert (found.attempt, found.started_at, found.ended_at, found.failure_reason, found.cost_usd) == (
        2,
        T0,
        T0 + timedelta(hours=1),
        'timeout',
        0.5,
    )
    [message] = view.messages
    assert (message.text, message.source, message.approved, message.refused) == ('wrong repo', 'api', None, False)
    [made] = view.decisions
    assert (made.action, made.reason, made.verdict) == ('fail', 'gave up', 'ok')
    [detail] = await read_decisions(api, task_id)
    assert (detail.action, detail.verdict, detail.output) == ('complete', 'ok', {'action': 'complete', 'summary': 'S'})
    assert world.api.ops() == ['list', 'read t1', 'decisions t1']
    assert world.api.limits == [500]


@pytest.mark.parametrize('operation', ['list', 'read', 'decisions'])
@pytest.mark.parametrize(
    'failure',
    [
        api_refused(),
        api_read_timeout(),
        api_answer(503, 'down'),
        api_answer(404, 'no such task'),
        api_text(404, 'Not Found'),
        api_text(404, '[]'),
        api_text(404, '"not found"'),
        api_text(404, '{"detail": ["not found"]}'),
        api_text(503, '[]'),
    ],
    ids=[
        'refused',
        'timeout',
        '5xx',
        '4xx',
        '404-text',
        '404-json-array',
        '404-json-string',
        '404-detail-list',
        '5xx-json-array',
    ],
)
async def test_every_read_failure_is_r8s(world: World, operation: str, failure: Any) -> None:
    """R8, R30: a read that fails is R8's, a 404 too that isn't the API's own (D31), whatever JSON its body holds."""
    task_id = world.task('done')
    world.api.fail(operation, failure)
    api = world.api_client()
    reads = {'list': lambda: read_tasks(api), 'read': lambda: read_task(api, task_id)}
    read = reads.get(operation, lambda: read_decisions(api, task_id))
    with pytest.raises(FailsForNowError):
        await read()


async def test_d31_the_apis_own_404_is_told_by_its_text(world: World) -> None:
    """D31, api R29: a task's read answered 404 with a JSON `detail` of `no task <id>`, or starting with `task <id>: `,
    its full ID, is `TaskGoneError` with that detail; any other 404 is R8's: another text, another task's ID, or the
    same text without JSON."""
    task_id = world.task('done')
    other = uuid4()
    api = world.api_client()
    gone = [f'no task {task_id}', f'task {task_id}: its run is refused: no playbook named software-change']
    for detail in gone:
        world.api.fail('read', api_answer(404, detail))
        with pytest.raises(TaskGoneError) as caught:
            await read_task(api, task_id)
        assert (caught.value.task_id, caught.value.detail) == (task_id, detail)
    for failure in (
        api_answer(404, 'Not Found'),
        api_answer(404, f'no task {other}'),
        api_answer(404, f'task {other}: its run is refused: no playbook named software-change'),
        api_answer(404, f'no task {task_id}.'),
        api_answer(404, f'task {task_id}:its run is refused'),
        api_answer(404, f'no task {str(task_id)[:8]}'),
        api_text(404, f'no task {task_id}'),
        api_answer(410, f'no task {task_id}'),
    ):
        world.api.fail('read', failure)
        with pytest.raises(FailsForNowError):
            await read_task(api, task_id)


async def test_an_answer_that_is_not_a_list_or_a_timeline_is_r8s() -> None:
    """R8: an answer of another shape is R8's too, with no text of it in the error."""
    transport = httpx.MockTransport(lambda request: httpx.Response(200, json={'unexpected': 'answer text'}))
    api = ApiClient('http://api', token=API_TOKEN, source='linear', transport=transport)
    for read in (read_tasks(api), read_task(api, uuid4()), read_decisions(api, uuid4())):
        with pytest.raises(FailsForNowError) as caught:
            await read
        assert 'answer text' not in str(caught.value)
    await api.close()


async def test_the_fake_lists_newest_first_and_honours_the_limit(world: World) -> None:
    old = world.api.add(timeline(at=T0))
    new = world.api.add(timeline(at=T0 + timedelta(hours=1)))
    same = world.api.add(timeline(at=T0 + timedelta(hours=1)))
    api = world.api_client()
    assert [t.id for t in await read_tasks(api)] == [same, new, old]
    assert [t.id for t in await read_tasks(api, limit=2)] == [same, new]


# --- R30: what the pass reads ---


async def test_no_links_no_call(world: World) -> None:
    """R30: with no linked task, the pass calls neither the API nor Linear."""
    worker = await world.started()
    await worker.following.run()
    assert (world.api.requests, world.linear.requests) == ([], [])


async def test_an_unchanged_status_seq_reads_no_timeline(world: World) -> None:
    """A7, R30: a linked task whose `status_seq` is its link's `seen_seq` isn't read (a running one is, for R34)."""
    worker = await world.started()
    for state in ('waiting', 'done', 'failed', 'cancelled'):
        world.task(state)
    await worker.tick()
    assert world.api.ops() == ['list']
    assert world.linear.requests == []


async def test_a_linked_task_beyond_the_500_newest_is_not_read(world: World) -> None:
    """R30, D15, D31: only the 500 newest tasks are looked at; a linked task the list leaves out is ignored once it was
    worked through (`seen_seq` isn't -1), or once something of it was posted, also when R18a reset its `seen_seq` to
    -1."""
    worker = await world.started()
    worked = world.task('done')
    reset = world.task('done', seen=-1)
    world.record.tables.posts[f'started:{reset}'] = post_row(f'started:{reset}', SESSION, START, task_id=reset)
    for n in range(500):
        world.api.add(timeline(at=START + timedelta(seconds=n)))
    await worker.tick()
    assert world.api.ops() == ['list']
    assert world.api.limits == [500]
    assert (seen(world, worked), seen(world, reset)) == (3, -1)


async def test_a_read_that_fails_ends_the_pass(world: World) -> None:
    """R30, R8: a task the API doesn't answer for ends the pass; the next one reads every task again."""
    worker = await world.started()
    first, second = world.task('done', seen=-1), world.task('done', seen=-1)
    world.api.fail('read', api_refused())
    await worker.tick()
    assert world.api.ops() == ['list', 'read t1']
    assert world.linear.requests == []
    assert (seen(world, first), seen(world, second)) == (-1, -1)
    await worker.tick()
    assert world.api.ops()[2:] == ['list', 'read t1', 'decisions t1', 'read t2', 'decisions t2']
    assert (seen(world, first), seen(world, second)) == (3, 3)
    assert world.posts() == [DONE_END, DONE_END]


# --- D31: a task not yet recorded, a task the API answers 404 ---


async def test_d31_a_task_not_yet_recorded_posts_nothing_keyed(world: World) -> None:
    """D31, R30, R34: a task linked at the API's 201, not yet recorded (api R29: not listed, `status_seq` 0): the pass
    reads it and posts its running line, and nothing keyed, no issue move, no `seen_seq`. Once it is recorded, the
    next pass moves the issue and writes `seen_seq`."""
    worker = await world.started()
    world.session()
    world.api.lag = True
    start = world.prompt('Fix it')
    await worker.round()
    assert world.outcome(start.id) == 'started'
    [task_id] = world.api.tasks
    await worker.tick()
    assert world.api.ops() == ['repos', 'submit', 'list', 'read t1']  # R49: the start's repo from the labels
    assert world.posts() == [f'ephemeral thought: {DECIDING}']
    assert (world.linear.reads('IssueState'), world.linear.calls('IssueUpdate')) == ([], [])
    assert world.record.tables.posts == {}
    assert seen(world, task_id) == -1
    world.api.record(task_id)
    await worker.tick()
    assert list(world.record.tables.posts) == [f'started:{task_id}']
    assert len(world.linear.calls('IssueUpdate')) == 1
    assert seen(world, task_id) == 1


@pytest.mark.parametrize(
    'text',
    ['task {id}: its run is refused: no playbook named software-change', 'no task {id}'],
    ids=['refused', 'gone'],
)
async def test_d31_a_refused_run_is_posted_once(world: World, text: str) -> None:
    """D31, R30, R25: a task linked at the 201 whose run is refused, or gone, before its record: the pass posts the
    API's reason once, an `error` activity keyed `gone:<task>` with the task's ID, and goes on with the next link;
    `seen_seq` stays. The next pass, and one after a restart, don't read it again. The next start on the issue, in a
    new session, goes through (R20)."""
    worker = await world.started()
    world.session()
    world.api.lag = True
    start = world.prompt('Fix it')
    await worker.round()
    [task_id] = world.api.tasks
    detail = text.format(id=task_id)
    world.api.gone[task_id] = detail
    other = world.task('done', seen=-1)
    await worker.tick()
    error = f'error: The factory refused the task: {detail}'
    assert keyed(world) == [error, DONE_END]
    assert world.record.tables.posts[f'gone:{task_id}'].task_id == task_id
    assert (seen(world, task_id), seen(world, other)) == (-1, 3)
    asked = len(world.api.requests)
    await worker.tick()
    restarted = await world.started()
    await restarted.tick()
    assert world.api.ops()[asked:] == ['list', 'list']
    assert keyed(world) == [error, DONE_END]
    assert world.outcome(start.id) == 'started'
    again = world.prompt('Fix it again', session_id='session-3')
    await restarted.round()
    assert world.outcome(again.id) == 'started'
    no_doubles(world)


async def test_d31_linears_error_on_the_refused_runs_post_is_tried_again_after_5_minutes(world: World) -> None:
    """D31, R30, R26: Linear's error on the `gone:` post holds it for 5 minutes, as any of R28's posts; the pass goes
    on with the next task meanwhile, and posts it after the hold."""
    worker = await world.started()
    task_id = world.task('running', seen=-1)
    world.api.gone[task_id] = f'no task {task_id}'
    other = world.task('done', seen=-1)
    world.linear.fail('AgentActivityCreate', graphql_error('Something broke', 'INTERNAL_ERROR'))
    await worker.tick()
    assert keyed(world) == [DONE_END]
    assert f'gone:{task_id}' not in world.record.tables.posts
    assert seen(world, other) == 3
    await worker.tick()
    assert keyed(world) == [DONE_END]
    world.clock.advance(HOLD_S)
    await worker.tick()
    assert keyed(world) == [DONE_END, f'error: The factory refused the task: no task {task_id}']
    assert seen(world, task_id) == -1


@pytest.mark.parametrize('failure', [api_answer(404, 'Not Found'), api_text(404, 'Not Found')], ids=['json', 'text'])
async def test_d31_another_404_in_the_pass_fails_for_now(world: World, failure: Any) -> None:
    """D31, R30, R8: a 404 that isn't the API's own ends the pass, with nothing posted and `seen_seq` unchanged."""
    worker = await world.started()
    first, second = world.task('done', seen=-1), world.task('done', seen=-1)
    world.api.fail('read', failure)
    await worker.tick()
    assert world.api.ops() == ['list', 'read t1']
    assert (world.linear.requests, world.posts()) == ([], [])
    assert (seen(world, first), seen(world, second)) == (-1, -1)


# --- R31, R26: left for later ---


async def test_a_post_that_fails_for_now_ends_the_pass_and_the_next_pass_posts_it_and_nothing_else(
    world: World,
) -> None:
    """A7, R8, R31: a post that fails for now ends the pass with `seen_seq` unchanged; the next pass posts it and what
    followed it, and nothing that went out before."""
    worker = await world.started()
    implement = finished(job_view('implement'))
    task_id = world.task('done', seen=-1, jobs=[implement])
    other = world.task('done', seen=-1)
    world.linear.fail('CommentCreate', too_many())
    await worker.tick()
    assert (world.linear.comments, world.posts()) == ({}, [])
    assert world.api.ops() == ['list', 'read t1', 'decisions t1']  # the pass ended before t2
    assert (seen(world, task_id), seen(world, other)) == (-1, -1)
    assert len(world.linear.calls('IssueUpdate')) == 1  # the move went out before the comment
    await worker.tick()
    assert comments(world) == [head(implement, task_id)]
    assert world.posts() == [line(implement), f'response: {DONE}\n\nMR: {MR_1}\n\n{DONE_LINE}', DONE_END]
    assert world.linear.external_urls == {SESSION: [{'label': 'MR', 'url': MR_1}]}
    assert len(world.linear.calls('IssueUpdate')) == 1  # t2's issue is the same, started already
    assert len(world.linear.calls('CommentCreate')) == 2  # the one that failed, and the one that went out
    assert (seen(world, task_id), seen(world, other)) == (3, 3)
    assert len(world.linear.activities) == len(world.linear.calls('AgentActivityCreate'))


async def test_seen_seq_held_while_the_next_post_goes_out(world: World) -> None:
    """A5, A7, R26, R30: a comment Linear answers with an error is held; the line, the MR link and the question go
    out meanwhile, and `seen_seq` stays; within the 5 minutes no call, after them the comment, then `seen_seq`."""
    worker = await world.started()
    implement = finished(job_view('implement'))
    question = message_view('question', text='Which name?')
    task_id = world.task('waiting', seen=-1, jobs=[implement], messages=[question])
    world.linear.fail('CommentCreate', graphql_error('Something broke', 'INTERNAL_ERROR'))
    await worker.tick()
    assert world.linear.comments == {}
    assert world.posts() == [line(implement), 'elicitation: Which name?']
    assert world.linear.external_urls == {SESSION: [{'label': 'MR', 'url': MR_1}]}
    assert seen(world, task_id) == -1
    await worker.tick()
    assert len(world.linear.calls('CommentCreate')) == 1
    assert seen(world, task_id) == -1
    world.clock.advance(HOLD_S)
    await worker.tick()
    assert comments(world) == [head(implement, task_id)]
    assert seen(world, task_id) == 3
    assert world.posts() == [line(implement), 'elicitation: Which name?']
    assert len(world.linear.calls('CommentCreate')) == 2  # the one Linear refused, and the one after the hold
    assert len(world.linear.calls('AgentActivityCreate')) == len(world.linear.activities)


async def test_options_left_for_later_when_the_question_fails(world: World) -> None:
    """R28 item 4: the options require their question's text; while it is held, they are left for later
    too, and never sent alone."""
    worker = await world.started()
    shape = finished(job_view('shape'))
    question = message_view('question', text='Approve the spec?', approves_job_id=shape['id'])
    task_id = world.task('waiting', seen=-1, jobs=[shape], messages=[question])
    world.post(line_key(UUID(shape['id']), 1), START)  # its line went out before
    world.linear.fail('AgentActivityCreate', graphql_error('Something broke', 'INTERNAL_ERROR'))
    await worker.tick()
    assert world.posts() == []
    assert len(world.linear.calls('AgentActivityCreate')) == 1
    assert seen(world, task_id) == -1
    world.clock.advance(HOLD_S)
    await worker.tick()
    assert world.posts() == ['elicitation: Approve the spec?\n\n## The task\n…', f'elicitation[select]: {APPROVE_IT}']
    assert seen(world, task_id) == 3


# --- R31: restarts and catching up ---


async def tick_restarted(w: World) -> None:
    """A step's tick by a new worker, then another new worker's: a restart after each step."""
    for _ in range(2):
        worker = await w.started()
        await worker.tick()


async def test_a_restart_after_each_step_posts_nothing_twice(world: World) -> None:
    """A7, R31: a whole task, step by step, a new worker after each: every post goes out once, each move once, the MR
    link once; only the running line comes again after a restart."""
    shape = job_view('shape', 'running', started_at=START)
    task_id = world.task('running', seen=-1, jobs=[shape])
    await tick_restarted(world)
    assert keyed(world) == []

    shape = finished(shape)
    spec_question = message_view('question', START, text='Approve the spec?', approves_job_id=shape['id'])
    world.update(task_id, state='waiting', jobs=[shape], messages=[spec_question])
    await tick_restarted(world)
    assert keyed(world) == [
        line(shape),
        'elicitation: Approve the spec?\n\n## The task\n…',
        f'elicitation[select]: {APPROVE_IT}',
    ]

    plan_job = job_view('plan', 'running', started_at=START)
    messages = [spec_question, message_view('approval', START, approves_job_id=shape['id'], approved=True)]
    world.update(task_id, state='running', jobs=[shape, plan_job], messages=messages)
    await tick_restarted(world)
    assert comments(world) == [head(shape, task_id)]

    plan_job = finished(plan_job)
    plan_question = message_view('question', START, text='Approve the plan?', approves_job_id=plan_job['id'])
    messages.append(plan_question)
    world.update(task_id, state='waiting', jobs=[shape, plan_job], messages=messages)
    await tick_restarted(world)

    rest = [finished(job_view(template)) for template in ('implement', 'review', 'fix', 'report')]
    messages.append(message_view('approval', START, approves_job_id=plan_job['id'], approved=True))
    world.update(task_id, state='done', jobs=[shape, plan_job, *rest], messages=messages)
    world.api.decisions[task_id] = [decision_detail('complete', {'action': 'complete', 'summary': 'Fixed the pull.'})]
    await tick_restarted(world)

    assert keyed(world) == [
        line(shape),
        'elicitation: Approve the spec?\n\n## The task\n…',
        f'elicitation[select]: {APPROVE_IT}',
        line(plan_job),
        'elicitation: Approve the plan?',
        f'elicitation[select]: {APPROVE_IT}',
        *[line(job) for job in rest],
        f'response: Fixed the pull.\n\nMR: {MR_1}\n\n{DONE_LINE}',
    ]
    assert comments(world) == [head(job, task_id) for job in (shape, plan_job, *rest)]
    assert len(world.linear.calls('IssueUpdate')) == 2  # to In Progress, and to In Review after the ready report (D29)
    assert len(world.linear.calls('AgentSessionUpdate')) == 1
    assert world.posts().count('ephemeral thought: shape is running, 0 min') == 2  # once per restart
    no_doubles(world)
    assert seen(world, task_id) == 7


async def test_a_catch_up_over_a_whole_task_leaves_out_its_answered_questions(world: World) -> None:
    """A7, R31: a pass after a long absence posts a whole task in R28's order, with no question nobody waits on."""
    worker = await world.started()
    shape, plan_job = finished(job_view('shape')), finished(job_view('plan'))
    rest = [finished(job_view(template)) for template in ('implement', 'review', 'fix', 'report')]
    messages = [
        message_view('question', approves_job_id=shape['id']),
        message_view('approval', approves_job_id=shape['id'], approved=True),
        message_view('question', approves_job_id=plan_job['id']),
        message_view('approval', approves_job_id=plan_job['id'], approved=True),
    ]
    task_id = world.task('done', seen=-1, jobs=[shape, plan_job, *rest], messages=messages)
    await worker.tick()
    assert keyed(world) == [
        *[line(job) for job in (shape, plan_job, *rest)],
        f'response: {DONE}\n\nMR: {MR_1}\n\n{DONE_LINE}',
    ]
    assert comments(world) == [head(job, task_id) for job in (shape, plan_job, *rest)]
    assert world.linear.external_urls == {SESSION: [{'label': 'MR', 'url': MR_1}]}
    assert seen(world, task_id) == 3


async def test_the_issue_follows_the_mr_to_in_review(world: World) -> None:
    """R28 items 1 and 6, D29: over a whole task, the issue moves from Todo to In Progress when the task starts, and to
    In Review when it ends after a report that marked the MR ready; a reply's stint leaves it In Review, and the
    stint's own ready report records its key with no move."""

    def state() -> tuple[str, int]:
        found = world.linear.state_of(ISSUE)
        assert found is not None
        return found['name'], len(world.linear.calls('IssueUpdate'))

    worker = await world.started()
    assert state() == ('Todo', 0)
    implement = job_view('implement', 'running', started_at=START)
    task_id = world.task('running', seen=-1, jobs=[implement])
    await worker.tick()
    assert state() == ('In Progress', 1)

    implement, report = finished(implement), finished(job_view('report'))
    world.update(task_id, state='done', jobs=[implement, report])
    await worker.tick()
    assert state() == ('In Review', 2)

    fix = job_view('fix', 'running', started_at=START)
    world.update(task_id, state='running', jobs=[implement, report, fix])
    await worker.tick()
    assert state() == ('In Review', 2)

    world.clock.advance(3600)
    second = finished(job_view('report'))
    world.update(task_id, state='done', jobs=[implement, report, finished(fix), second])
    await worker.tick()
    assert state() == ('In Review', 2)
    assert {in_review_key(UUID(job['id'])) for job in (report, second)} <= set(world.record.tables.posts)
    assert seen(world, task_id) == world.api.tasks[task_id]['status_seq']


async def test_a_task_that_came_back_and_ended_between_two_passes(world: World) -> None:
    """A7, R31, D15: a task that came back after a reply and ended again between two passes: the new job's comment
    and line, then the new end."""
    worker = await world.started()
    implement = finished(job_view('implement'))
    task_id = world.task('done', seen=-1, jobs=[implement])
    world.api.decisions[task_id] = [decision_detail('complete', {'action': 'complete', 'summary': 'First.'})]
    await worker.tick()
    first_end = world.ended_at(task_id)
    fix = finished(job_view('fix'))
    world.update(task_id, jobs=[implement, fix], ended_at=first_end + timedelta(hours=2), status_seq=6)
    world.api.decisions[task_id].append(decision_detail('complete', {'action': 'complete', 'summary': 'Second.'}))
    await worker.tick()
    assert keyed(world) == [
        line(implement),
        f'response: First.\n\nMR: {MR_1}\n\n{DONE_LINE}',
        line(fix),
        f'response: Second.\n\nMR: {MR_1}\n\n{DONE_LINE}',
    ]
    assert comments(world) == [head(implement, task_id), head(fix, task_id)]
    assert end_key(task_id, first_end) in world.record.tables.posts
    assert seen(world, task_id) == 6


async def test_a_job_that_ends_after_the_cancel(world: World) -> None:
    """A7, R28 item 2: a job a cancel didn't reach ends after the task's end: its comment and its MR link go out, and
    no `thought` after the end."""
    worker = await world.started()
    implement = job_view('implement', 'running', started_at=START)
    cancel = message_view('cancel', text='Stopped in Linear', source='linear')
    task_id = world.task('cancelled', seen=-1, jobs=[implement], messages=[cancel])
    await worker.tick()
    assert world.posts() == [f'response: {STOPPED}']
    world.update(task_id, jobs=[finished(implement)])
    await worker.tick()
    assert world.posts() == [f'response: {STOPPED}']
    assert comments(world) == [head(implement, task_id)]
    assert world.linear.external_urls == {SESSION: [{'label': 'MR', 'url': MR_1}]}
    assert seen(world, task_id) == 4


async def test_two_mrs_in_a_session_both_kept(world: World) -> None:
    """A6, R28 item 3: a session's tasks' MRs, each added to the session's header, so the earlier ones stay."""
    worker = await world.started()
    world.task('done', seen=-1, jobs=[finished(job_view('implement'))])
    world.task(
        'running', seen=-1, jobs=[finished(job_view('implement'), result=sample('implement') | {'mr_url': MR_2})]
    )
    await worker.tick()
    assert world.linear.external_urls == {SESSION: [{'label': 'MR', 'url': MR_1}, {'label': 'MR', 'url': MR_2}]}


# --- A3's cases that the pass completes (R18a, R32, R16) ---


@pytest.mark.parametrize(
    ('state', 'end'),
    [('done', DONE_END), ('failed', f'error: {FAILED_LINE}'), ('cancelled', f'response: {STOPPED}')],
)
async def test_r18a_the_next_pass_posts_the_end(world: World, state: str, end: str) -> None:
    """A3, R18a: a reply written before the task's end reached the chat gets the note, and the link's `seen_seq` goes
    back to -1; the tick's pass then posts the end."""
    worker = await world.started()
    task_id = world.task(state)
    reply = world.prompt('one more thing')
    await worker.tick()
    assert world.outcome(reply.id) == 'noted'
    assert world.posts() == [f'response: {BEFORE_END}', end]
    assert seen(world, task_id) == 3


async def test_r18a_a_repeated_question_reaches_the_chat(world: World) -> None:
    """A3, R32, R18a: a question that repeats the one the task waits on moves no `status_seq` (orchestrator R8), so no
    pass reads it; a reply written before it reached the chat gets the note, and R18a's reset makes the next pass
    post it."""
    worker = await world.started()
    first = message_view('question', START - timedelta(hours=2), text='Which layout?')
    task_id = world.task('waiting', messages=[first])
    world.post(question_key(UUID(first['id'])), START - timedelta(hours=1))
    await worker.tick()
    repeat = message_view('question', START, text='Which layout, A or B?')
    world.update(task_id, messages=[first, repeat], status_seq=3)
    await worker.tick()
    assert world.posts() == []
    assert world.api.ops() == ['list', 'list']
    reply = world.prompt('retry')
    await worker.tick()
    assert world.outcome(reply.id) == 'noted'
    assert world.posts() == [
        f'elicitation: {BEFORE_QUESTION}',
        'elicitation: Which layout, A or B?',
    ]
    assert seen(world, task_id) == 3


async def test_the_end_a_pass_posts_after_a_stop(world: World) -> None:
    """A3, R16, R29: a stop is `forwarded` with no post of its own; the orchestrator cancels the task, and the tick's
    pass posts the stopped job's line and the end, "Stopped.", without the reason of a cancel from Linear."""
    worker = await world.started()
    implement = job_view('implement', 'running', started_at=START)
    task_id = world.task('running', jobs=[implement])
    stopped = implement | {'state': 'failed', 'failure_reason': 'cancelled'}
    cancel = message_view('cancel', text='Stopped in Linear', source='linear')

    def cancelled(operation: str) -> None:
        if operation == 'cancel':
            world.update(task_id, state='cancelled', jobs=[stopped], messages=[cancel])

    world.api.after = cancelled
    stop = world.prompt('stop', signal='stop')
    await worker.tick()
    assert world.outcome(stop.id) == 'forwarded'
    assert world.posts() == [line(stopped), f'response: {STOPPED}']


@pytest.mark.parametrize('before', [-1, 3])
async def test_the_r18a_reset_survives_a_pass_that_read_the_timeline_before_it(world: World, before: int) -> None:
    """R18a, R30: a prompt handled at a checkpoint of the turn, after the pass read the timeline."""
    worker = await world.started()
    question = message_view('question', START, text='Which name?')
    task_id = world.task('waiting', seen=before, messages=[question], status_seq=4)
    arrived = []
    handler = world.linear.handler

    def during(request: httpx.Request) -> httpx.Response:
        if not arrived and str(request.url) == GRAPHQL_URL:
            if json.loads(request.content)['operationName'] == 'IssueState':  # the move, before the question
                arrived.append(world.prompt('a reply'))
                worker.wake()
        return handler(request)

    world.linear.handler = during  # type: ignore[method-assign]
    await worker.tick()
    [reply] = arrived
    assert world.outcome(reply.id) == 'noted'
    assert world.posts() == [f'elicitation: {BEFORE_QUESTION}']
    assert seen(world, task_id) == -1
    await worker.tick()
    assert seen(world, task_id) == 4
    assert world.posts() == [f'elicitation: {BEFORE_QUESTION}', 'elicitation: Which name?']


async def test_the_r18a_reset_survives_a_round_the_woken_flag_never_showed(world: World) -> None:
    """R30, R18a: a round without a wake, run in the middle of the move's call."""
    worker = await world.started()
    question = message_view('question', START, text='Which name?')
    task_id = world.task('waiting', seen=-1, messages=[question], status_seq=4)
    arrived = []
    handler = world.linear.handler

    async def during(request: httpx.Request) -> httpx.Response:
        if not arrived and str(request.url) == GRAPHQL_URL:
            if json.loads(request.content)['operationName'] == 'IssueState':  # the move, before the question
                arrived.append(world.prompt('a reply'))
                assert not worker.woken
                await worker.round()
        return handler(request)

    world.linear.handler = during  # type: ignore[assignment,method-assign]
    await worker.tick()
    [reply] = arrived
    assert world.outcome(reply.id) == 'noted'
    assert world.posts() == [f'elicitation: {BEFORE_QUESTION}']
    assert seen(world, task_id) == -1
    await worker.tick()
    assert seen(world, task_id) == 4
    assert world.posts() == [f'elicitation: {BEFORE_QUESTION}', 'elicitation: Which name?']


async def test_a_round_at_a_posts_checkpoint_ends_the_turn_and_no_stale_question_goes_out(world: World) -> None:
    """R30, R18a: the round at the checkpoint before the question's post."""
    worker = await world.started()
    stale = message_view('question', START - timedelta(hours=1), text='Which name?')
    task_id = world.task('waiting', seen=-1, messages=[stale], status_seq=4)
    current = message_view('question', START, text='Which layout?')
    arrived = []
    handler = world.linear.handler

    def during(request: httpx.Request) -> httpx.Response:
        if not arrived and str(request.url) == GRAPHQL_URL:
            if json.loads(request.content)['operationName'] == 'IssueState':  # the move, before the question
                world.update(task_id, messages=[stale, current], status_seq=6)  # the task asked again meanwhile
                arrived.append(world.prompt('a reply'))
                worker.wake()
        return handler(request)

    world.linear.handler = during  # type: ignore[method-assign]
    await worker.tick()
    [reply] = arrived
    assert world.outcome(reply.id) == 'noted'  # R18a, against the question the task waits on now
    assert world.posts() == [f'elicitation: {BEFORE_QUESTION}']
    assert seen(world, task_id) == -1
    await worker.tick()
    assert world.posts() == [f'elicitation: {BEFORE_QUESTION}', 'elicitation: Which layout?']
    assert seen(world, task_id) == 6
    no_doubles(world)


async def test_a_round_at_the_running_lines_checkpoint_ends_the_turn(world: World) -> None:
    """R30, R34: the round at the running line's checkpoint, the move being the turn's only post."""
    worker = await world.started()
    task_id = world.task('running', seen=-1, jobs=[job_view('implement', 'running', started_at=START)], status_seq=4)
    woken = []
    handler = world.linear.handler

    def during(request: httpx.Request) -> httpx.Response:
        if not woken and str(request.url) == GRAPHQL_URL:
            if json.loads(request.content)['operationName'] == 'IssueState':  # the move
                woken.append(worker.rounds)
                worker.wake()
        return handler(request)

    world.linear.handler = during  # type: ignore[method-assign]
    await worker.tick()
    [before] = woken
    assert worker.rounds == before + 1  # the round ran, at the running line's checkpoint
    assert world.posts() == []
    assert seen(world, task_id) == -1
    await worker.tick()
    assert world.posts() == ['ephemeral thought: implement is running, 0 min']
    assert seen(world, task_id) == 4


# --- R34: the running line ---


def test_the_running_line_texts() -> None:
    """R34: the newest queued or running job, the minutes since it started, the attempt above 1; with none, deciding."""
    now = START

    def job(*args: Any, **fields: Any) -> JobView:
        return JobView.model_validate(job_view(*args, **fields))

    assert running_line(None, now) == DECIDING == 'Deciding what comes next'
    assert running_line(job('review', 'queued'), now) == 'review is queued'
    assert running_line(job('review', 'queued', attempt=3), now) == 'review is queued, attempt 3'
    started = now - timedelta(minutes=12, seconds=30)
    assert running_line(job('implement', 'running', started_at=started), now) == 'implement is running, 12 min'
    assert (
        running_line(job('implement', 'running', started_at=started, attempt=2), now)
        == 'implement is running, 12 min, attempt 2'
    )
    assert running_line(job('fix', 'running'), now) == 'fix is running, 0 min'
    assert running_line(JobView.model_validate(job_view('x', 'queued') | {'template': None}), now) == 'a job is queued'


async def test_the_running_line_repeats_after_10_minutes_not_before(world: World) -> None:
    """R34, D17: the line goes out once, and again only after 10 minutes without an activity in its session; the
    task is read for it though its `status_seq` didn't move."""
    worker = await world.started()
    world.task('running', jobs=[job_view('implement', 'running', started_at=START - timedelta(minutes=5))])
    await worker.tick()
    assert world.posts() == ['ephemeral thought: implement is running, 5 min']
    assert world.api.ops() == ['list', 'read t1']
    world.clock.advance(9 * 60)
    await worker.tick()
    assert len(world.posts()) == 1
    assert world.api.ops()[2:] == ['list']
    world.clock.advance(60)
    await worker.tick()
    assert world.posts()[1:] == ['ephemeral thought: implement is running, 15 min']
    assert world.api.ops()[3:] == ['list', 'read t1']


async def test_the_running_line_follows_a_change(world: World) -> None:
    """R34: a new job, or a job's new state, changes the line at once."""
    worker = await world.started()
    implement = job_view('implement', 'running', started_at=START)
    task_id = world.task('running', jobs=[implement])
    await worker.tick()
    review = job_view('review', 'queued')
    world.update(task_id, jobs=[finished(implement), review])
    await worker.tick()
    assert world.posts() == [
        'ephemeral thought: implement is running, 0 min',
        line(finished(implement)),
        'ephemeral thought: review is queued',
    ]
    world.update(task_id, jobs=[finished(implement), review | {'state': 'running', 'started_at': START}])
    await worker.tick()
    assert world.posts()[-1] == 'ephemeral thought: review is running, 0 min'
    posted = len(world.posts())
    world.update(task_id)  # the task moved on (its status_seq), and its job didn't: no new line
    await worker.tick()
    assert len(world.posts()) == posted
    assert seen(world, task_id) == 6


async def test_no_running_line_while_waiting_or_ended(world: World) -> None:
    """R34, D17: only while the task runs; nothing after its end, which would reopen the session (O3)."""
    worker = await world.started()
    world.task('waiting', seen=-1, messages=[message_view('question', text='Which name?')])
    world.task('done', seen=-1, jobs=[job_view('implement', 'running')])
    world.task('failed')
    await worker.tick()
    assert not [post for post in world.posts() if post.startswith('ephemeral')]


async def stopped_running(w: World, worker: Worker, between: str) -> tuple[UUID, dict[str, Any]]:
    """A running task whose line showed `implement is queued`, then read by a pass, a minute later, `waiting` on a
    question or `done`; the task and its first job, finished."""
    first = job_view('implement', 'queued')
    task_id = w.task('running', jobs=[first])
    await worker.tick()
    assert w.posts() == ['ephemeral thought: implement is queued']
    assert task_id in worker.following._shown
    messages = [message_view('question', START, text='Which name?')] if between == 'waiting' else []
    w.update(task_id, state=between, jobs=[first | {'state': 'finished'}], messages=messages)
    w.clock.advance(60)
    await worker.tick()
    return task_id, first


@pytest.mark.parametrize('between', ['waiting', 'done'])
async def test_a_task_that_stops_running_is_forgotten(world: World, between: str) -> None:
    """R34: a pass that reads the task in another state than `running` forgets what its line showed."""
    worker = await world.started()
    task_id, _ = await stopped_running(world, worker, between)
    assert task_id not in worker.following._shown
    assert not [post for post in world.posts()[1:] if post.startswith('ephemeral')]


@pytest.mark.parametrize('between', ['waiting', 'done'])
async def test_a_task_that_comes_back_gets_its_running_line_at_once(world: World, between: str) -> None:
    """A7, R34: a task that comes back, its first job of the same template, state and attempt as the one its line
    showed before, gets the line in the first pass that reads it, though the session's last activity is a minute
    old."""
    worker = await world.started()
    task_id, first = await stopped_running(world, worker, between)
    posted = len(world.posts())
    world.update(task_id, state='running', jobs=[first | {'state': 'finished'}, job_view('implement', 'queued')])
    world.clock.advance(60)
    await worker.tick()
    assert world.posts()[posted:] == ['ephemeral thought: implement is queued']
    assert worker.following._shown[task_id] == ('implement', 'queued', 1)


async def test_the_running_line_returns_after_a_restart_with_status_seq_unchanged(world: World) -> None:
    """R34: the times are in memory, so the first pass after a start reads every running linked task once and posts
    the line again."""
    worker = await world.started()
    task_id = world.task('running', jobs=[job_view('implement', 'running', started_at=START)])
    await worker.tick()
    await worker.tick()
    assert world.posts() == ['ephemeral thought: implement is running, 0 min']
    restarted = await world.started()
    await restarted.tick()
    assert world.posts() == ['ephemeral thought: implement is running, 0 min'] * 2
    assert world.api.ops() == ['list', 'read t1', 'list', 'list', 'read t1']
    assert seen(world, task_id) == 3


# --- failures ---


async def test_a_bug_in_one_task_does_not_stop_the_pass(
    world: World, caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    """R30, R8: an error that isn't R8's or a database's, in one task's turn, is logged with its traceback; the pass
    goes on with the next task, and that task's `seen_seq` stays."""
    worker = await world.started()
    first, second = world.task('done', seen=-1), world.task('done', seen=-1)
    real = follow_module.plan

    def broken(task: Any, **fields: Any) -> Any:
        if task.id == first:
            raise KeyError('a bug')
        return real(task, **fields)

    monkeypatch.setattr(follow_module, 'plan', broken)
    await worker.tick()
    assert (seen(world, first), seen(world, second)) == (-1, 3)
    assert world.posts() == [DONE_END]
    [record] = [r for r in caplog.records if r.exc_info and str(first) in r.getMessage()]
    assert record.levelno == logging.ERROR


async def test_a_database_failure_in_the_pass_reaches_the_loop(world: World, caplog: pytest.LogCaptureFixture) -> None:
    """R8, orchestrator D9: a database failure in the pass goes to the loop, which waits and goes on."""
    worker = await world.started()
    task_id = world.task('done', seen=-1)

    def down(operation: str) -> None:
        if operation == 'read':
            world.record.unavailable = OSError('the database went away')

    world.api.after = down
    await worker.guarded(worker.tick, 'the tick')
    assert 'a database failure' in caplog.text
    world.record.unavailable, world.api.after = None, None
    await worker.tick()
    assert world.posts() == [DONE_END]
    assert seen(world, task_id) == 3


async def test_the_pass_logs_no_posted_text(world: World, caplog: pytest.LogCaptureFixture) -> None:
    """R1: at DEBUG across all loggers, no record of a pass holds a text it posted."""
    caplog.set_level(logging.DEBUG)
    worker: Worker = await world.started()
    jobs = [finished(job_view(template)) for template in ('implement', 'review', 'fix')]
    question = message_view('question', text='Which of the two names, the long one or the short one?')
    world.task('waiting', seen=-1, jobs=jobs, messages=[question])
    world.task('running', seen=-1, jobs=[job_view('report', 'running', started_at=START)])
    await worker.tick()
    bodies = world.linear.posted_bodies()
    assert len(bodies) == 8  # three comments, three lines, the question and the running line
    logged = '\n'.join(logging.Formatter('%(name)s %(levelname)s %(message)s').format(r) for r in caplog.records)
    for body in bodies:
        assert body not in logged
