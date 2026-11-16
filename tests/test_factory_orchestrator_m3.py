"""M3's orchestrator (docs/specs/orchestrator.md A7 to A13): the router's decisions (R30 to R35), their triggers
(R8, R9, R15, R16, R19, R38), the approvals (R9, R33, R34, R35), the retry (R29), the cancel (R10, R12), the MR guard
and the budget (R36, R37), the call, the lease extension, the workspace pin and the credentials (R32, R39, R40), and
the first job of each of M3's playbooks. The router's call goes through a stub `claude` (tests/factory_router.py) that
records its command line, environment and stdin and answers what a test sets; git is a fake."""

from __future__ import annotations

import logging
from collections.abc import Mapping
from collections.abc import Sequence
from datetime import UTC
from datetime import datetime
from datetime import timedelta
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock
from unittest.mock import MagicMock
from uuid import UUID
from uuid import uuid4

import aio_pika
import pytest

from shibui_runtime.factory import contracts as c
from shibui_runtime.factory.orchestrator import main as orchestrator_main
from shibui_runtime.factory.orchestrator.core import Orchestrator
from shibui_runtime.factory.orchestrator.core import trigger_kind
from shibui_runtime.factory.orchestrator.core import user_words
from shibui_runtime.factory.orchestrator.main import AmqpPublisher
from shibui_runtime.factory.orchestrator.main import Config
from shibui_runtime.factory.orchestrator.main import credentials
from shibui_runtime.factory.orchestrator.main import run
from shibui_runtime.factory.orchestrator.workspace import CREDENTIAL_HELPER
from shibui_runtime.factory.orchestrator.workspace import PinError
from shibui_runtime.factory.orchestrator.workspace import pin_master
from shibui_runtime.factory.proc import CmdResult
from shibui_runtime.factory.repos import REPO_URLS
from shibui_runtime.factory.router.decision import DECISION_SCHEMA_JSON
from shibui_runtime.factory.store import DecisionRow
from shibui_runtime.factory.store import JobRow
from shibui_runtime.factory.store import MemoryStore
from shibui_runtime.factory.store.postgres import PgStore
from tests.factory_rows import job_row
from tests.factory_rows import message_row
from tests.factory_rows import task_row
from tests.factory_samples import sample
from tests.factory_world import LEASE
from tests.factory_world import PLAYBOOKS
from tests.factory_world import ROUTER
from tests.factory_world import World

SHA = 'a' * 40
NAMES = ['README.md', 'api.md', 'clients.md']


@pytest.fixture
async def world(tmp_path: Path) -> World:
    w = World(tmp_path)
    await w.start()
    return w


# --- helpers ---


async def start(world: World, playbook: str, text: str = 'Count the specs.', **fields: Any) -> tuple[UUID, JobRow]:
    """A task of `playbook` as the API writes it (api R6), and its first job (R7)."""
    task = task_row(world.clock(), playbook=playbook, template=None, **fields)
    async with world.store.transaction() as tx:
        await tx.insert_task(task)
        await tx.insert_message(message_row(task.id, world.clock(), text=text))
    await world.created(task.id)
    jobs = await world.jobs(task.id)
    return task.id, jobs[-1] if jobs else None  # type: ignore[return-value]


async def finish(world: World, job: JobRow, result: Mapping[str, Any] | None = None, cost: float = 0.01) -> None:
    await world.result(world.started(job))
    await world.result(world.finished(job, cost=cost, result=dict(result or sample(job.template or ''))))


async def answer(world: World, task_id: UUID, approved: bool = True, text: str = '') -> tuple[UUID, c.Approval]:
    """An approval or a rejection as the API writes it (api R10), and its command."""
    message = message_row(task_id, world.clock(), kind='approval', approved=approved, text=text)
    async with world.store.transaction() as tx:
        await tx.insert_message(message)
    command = c.Approval(**world.cmd(task_id), user_message_id=message.id, approved=approved)
    await world.command(command)
    return message.id, command


async def decisions(world: World, task_id: UUID) -> list[DecisionRow]:
    async with world.store.transaction() as tx:
        return await tx.decisions_of_task(task_id)


async def message(world: World, message_id: UUID) -> Any:
    async with world.store.transaction() as tx:
        return await tx.get_message(message_id)


def task_status(world: World, task_id: UUID) -> list[tuple[str, str | None]]:
    """(state, question) of each `TaskStatus` of the task published, in order (R22)."""
    return [
        (e.state, e.question)
        for e, key in world.publisher.events
        if isinstance(e, c.TaskStatus) and key == c.task_status_key(task_id)
    ]


def ask(question: str = 'Approve?', approve: UUID | None = None, reason: str = 'rule 3') -> dict[str, Any]:
    out: dict[str, Any] = {'action': 'ask_user', 'reason': reason, 'question': question}
    if approve is not None:
        out['approve_job'] = str(approve)
    return out


def begin(template: str, reason: str = 'the rule', **fields: Any) -> dict[str, Any]:
    return {'action': 'start_job', 'reason': reason, 'template': template, **fields}


COMPLETE = {'action': 'complete', 'reason': 'the rule', 'summary': 'Done.'}
COUNT = {'files': 3, 'names': NAMES}


# --- A7: each action applied, and recorded (R26, R30, R34) ---


async def test_test_flow_end_to_end(world: World) -> None:
    """orchestrator I11 offline: count, the question naming the count job, the approval, confirm, complete; every
    decision recorded with its input, its playbook, versions, model, verdict and cost, and the cost the task's."""
    task_id, count = await start(world, 'test-flow')
    assert (count.template, (await world.task(task_id)).phase) == ('count', 'count')
    world.router.decide(ask('Do you approve the count of 3?', count.id))
    await finish(world, count, COUNT, cost=0.02)
    task = await world.task(task_id)
    assert task.state == 'waiting'
    assert task.question == (
        f'Do you approve the count of 3?\n\n/approve approves count job {str(count.id)[:8]}; /reject rejects it.'
    )
    question = (await world.messages(task_id))[-1]
    assert (question.kind, question.source, question.approves_job_id) == ('question', 'factory', count.id)
    world.router.decide(begin('confirm', 'rule: after an approval'))
    approval_id, approval = await answer(world, task_id, text='looks right')
    assert await world.effect(approval) == 'applied'
    approved = await message(world, approval_id)
    assert (approved.approves_job_id, approved.taken_at is not None) == (count.id, True)
    jobs = await world.jobs(task_id)
    confirm = jobs[-1]
    assert (confirm.template, confirm.state, confirm.params) == ('confirm', 'queued', {})
    assert approved.job_id == confirm.id  # R34: a trigger that is an approval records the job
    task = await world.task(task_id)
    assert (task.state, task.phase, task.question, task.decision_due_at) == ('running', 'confirm', None, None)
    spec = world.publisher.jobs[-1]
    assert spec.job_id == confirm.id
    assert 'counted 3 files' in (spec.prompt or '')
    world.router.decide(COMPLETE)
    await finish(world, confirm, {'ok': True})
    task = await world.task(task_id)
    assert (task.state, task.ended_at is not None) == ('done', True)
    rows = await decisions(world, task_id)
    assert [(r.call, r.action, r.verdict) for r in rows] == [
        (1, 'ask_user', 'ok'),
        (1, 'start_job', 'ok'),
        (1, 'complete', 'ok'),
    ]
    first = rows[0]
    assert (first.message_id, first.job_id) == (question.id, None)
    assert (rows[1].job_id, rows[1].output['template']) == (confirm.id, 'confirm')  # type: ignore[index]
    assert (first.playbook, first.playbook_version) == ('test-flow', world.orch.playbooks['test-flow'].version)
    assert (first.frame_version, first.model, first.claude_version) == (
        world.orch.frame_version,
        'claude-haiku-5-5',
        '2.1.316',
    )
    assert first.trigger['kind'] == 'result'
    assert first.input['trigger']['kind'] == 'finished'
    assert first.input['history'][-1]['result'] == COUNT
    assert first.cost_usd == ROUTER
    assert first.duration_s is not None
    assert task.cost_usd == pytest.approx(0.02 + 0.01 + 3 * ROUTER)  # R18
    # the status stream: the phase with each job (R22)
    phases = [(e.state, e.phase) for e, _ in world.publisher.events if isinstance(e, c.TaskStatus)]
    assert ('running', 'count') in phases
    assert ('running', 'confirm') in phases
    assert phases[-1] == ('done', 'confirm')


async def test_fail_ends_the_task(world: World) -> None:
    task_id, job = await start(world, 'question', 'What does the starter do?')
    world.router.decide({'action': 'fail', 'reason': 'the job failed: claude_error'})
    await world.result(world.started(job))
    await world.result(world.failed(job))
    task = await world.task(task_id)
    assert (task.state, task.ended_at is not None, task.decision_due_at) == ('failed', True, None)
    [row] = await decisions(world, task_id)
    assert (row.action, row.reason, row.input['trigger']['failure_reason']) == (
        'fail',
        'the job failed: claude_error',
        'claude_error',
    )


async def test_the_question_carries_the_jobs_user_field(world: World) -> None:
    """R34, D23: the router's question, a blank line, the newest job's `user_field` value as it stands."""
    task_id, job = await start(world, 'question', 'What does the starter do?')
    world.router.decide(ask('Is that enough?'))
    await finish(world, job, {'answer': 'It starts workers.'})
    task = await world.task(task_id)
    assert task.question == 'Is that enough?\n\nIt starts workers.'
    question = (await world.messages(task_id))[-1]
    assert (question.approves_job_id, question.at_limit) == (None, False)  # R34: not asked at a limit
    assert task_status(world, task_id)[-1] == ('waiting', task.question)  # A7: its TaskStatus (R22, R34)


def test_a_user_field_value_as_it_stands() -> None:
    assert user_words('text') == 'text'
    assert user_words(['Which branch?', 'Which test?']) == '- Which branch?\n- Which test?'
    assert user_words({'a': 1}) == '{\n  "a": 1\n}'
    assert user_words([]) is None
    assert user_words('') is None
    assert user_words(None) is None


# --- A7: each guard refusing, the second call, both verdicts (R33, R35) ---


async def count_finished(world: World, **task: Any) -> tuple[UUID, JobRow]:
    task_id, count = await start(world, 'test-flow', **task)
    return task_id, count


@pytest.mark.parametrize(
    ('broken', 'verdict'),
    [
        ({'exit_code': 2, 'raw': '', 'stderr': 'boom'}, 'call: claude exited 2: boom'),
        (
            {'decision': {'action': 'fail', 'reason': 'r'}, 'no_output': True, 'result': 'no'},
            'call: no structured_output: no',
        ),
        ({'decision': {'action': 'start_job', 'reason': 'r'}}, 'call: the decision does not validate'),
        ({'decision': begin('forbidden')}, "template: 'forbidden' is not a template of playbook test-flow"),
        ({'decision': ask('Approve?', uuid4())}, 'template: approve_job'),
        ({'decision': begin('confirm')}, 'approval: confirm needs the approval of the newest count job'),
    ],
)
async def test_each_guard_refuses_and_the_second_call_sees_the_verdict(
    world: World, broken: dict[str, Any], verdict: str
) -> None:
    task_id, count = await count_finished(world)
    world.router.answer({**broken, 'cost': 0.001}, {'decision': ask('Do you approve the count?', count.id)})
    await finish(world, count, COUNT)
    first, second = world.router.inputs()
    assert 'broken' not in first
    assert second['broken']['verdict'].startswith(verdict)
    assert (
        second['broken']['instruction'] == f'Your decision broke a guard: {second["broken"]["verdict"]}. Decide again.'
    )
    rows = await decisions(world, task_id)
    assert [(r.call, r.verdict.startswith(verdict)) for r in rows] == [(1, True), (2, False)]
    assert rows[1].verdict == 'ok'
    assert rows[0].job_id is None
    assert rows[0].message_id is None
    assert (await world.task(task_id)).state == 'waiting'
    if 'raw' in broken or broken.get('no_output'):
        assert (rows[0].output, rows[0].failure is not None) == (None, True)
    else:
        assert (rows[0].output, rows[0].failure) == (broken['decision'], None)


async def test_a_call_past_its_time_is_a_broken_decision(world: World) -> None:
    world.timeout_s = 1
    task_id, count = await count_finished(world)
    world.router.answer({'sleep_s': 30, 'decision': COMPLETE}, {'decision': ask('Approve?', count.id)})
    await finish(world, count, COUNT)
    first = (await decisions(world, task_id))[0]
    assert (first.verdict, first.failure) == ('call: stopped after 1 s', 'stopped after 1 s')


async def test_a_second_broken_decision_waits_with_both_verdicts(world: World) -> None:
    task_id, count = await count_finished(world)
    world.router.decide(begin('forbidden'), begin('forbidden'), cost=0.003)
    await finish(world, count, COUNT, cost=0.02)
    task = await world.task(task_id)
    first = "template: 'forbidden' is not a template of playbook test-flow: count, confirm"
    assert task.state == 'waiting'
    assert task.question == (
        f"The router's decisions broke the guards twice: 1. {first}. 2. {first}. Reply with what to do, or cancel "
        'the task.'
    )
    assert task.decision_due_at is None
    rows = await decisions(world, task_id)
    assert [(r.call, r.verdict) for r in rows] == [(1, first), (2, first)]
    question = (await world.messages(task_id))[-1]
    assert (rows[1].message_id, question.approves_job_id) == (question.id, None)
    assert task.cost_usd == pytest.approx(0.02 + 2 * 0.003)  # the job's and each call's cost (R18)
    assert task_status(world, task_id)[-1] == ('waiting', task.question)  # R22, R35


async def test_the_limit_guard(world: World) -> None:
    task_id, count = await count_finished(world)
    world.router.decide(ask('Approve?', count.id))
    await finish(world, count, COUNT)
    async with world.store.transaction() as tx:
        await tx.update_task(task_id, cost_usd=1.0)  # test-flow's $1
    world.router.decide(begin('confirm'), COMPLETE)
    await answer(world, task_id)
    rows = await decisions(world, task_id)
    assert rows[-2].verdict.startswith('limit: the stint cost $1.00')  # R33.3, R41: the first stint, from the start
    assert (await world.task(task_id)).state == 'done'


async def test_the_render_guard(world: World) -> None:
    """R33.5: a job above 1 MiB doesn't render; the decision goes back to the router."""
    task_id, job = await start(world, 'question', 'What does the starter do?')
    world.router.decide(COMPLETE)
    await finish(world, job, {'answer': 'It starts workers.'})
    big = message_row(task_id, world.clock(), kind='reply', text='x' * (1024 * 1024 + 10))  # past the API's check
    async with world.store.transaction() as tx:
        await tx.insert_message(big)
    world.router.decide(begin('answer'), {'action': 'fail', 'reason': 'too big'})
    await world.command(c.UserMessage(**world.cmd(task_id), user_message_id=big.id))
    rows = await decisions(world, task_id)
    assert rows[-2].verdict.startswith('render: the job spec of answer is ')
    assert rows[-2].verdict.endswith('above 1048576 (1 MiB)')
    assert (await world.task(task_id)).state == 'failed'


async def test_the_mr_guard_refuses_complete_and_shows_in_the_input(world: World) -> None:
    """orchestrator I13 offline: `mr`'s result names GAM-1, a `complete` is refused twice, the task waits, the input
    shows the violation."""
    task_id, step = await start(world, 'test-guards', 'start mr with the title Fix GAM-1 in the test')
    world.router.decide(begin('mr', params={'title': 'Fix GAM-1 in the test'}))
    await finish(world, step, {'done': True})
    mr = (await world.jobs(task_id))[-1]
    assert (mr.template, mr.params) == ('mr', {'title': 'Fix GAM-1 in the test'})
    assert 'Fix GAM-1 in the test' in (world.publisher.jobs[-1].prompt or '')
    world.router.decide(COMPLETE, COMPLETE)
    await finish(world, mr, {'mr_title': 'Fix GAM-1 in the test'})
    task = await world.task(task_id)
    assert task.state == 'waiting'
    verdict = f'mr: job {str(mr.id)[:8]} (mr): mr_title names GAM-1'
    assert task.question is not None
    assert f'1. {verdict}. 2. {verdict}.' in task.question
    data = world.router.inputs()[-2]
    assert data['mr_guard'] == {
        'job_id': str(mr.id),
        'template': 'mr',
        'verdict': 'violation',
        'violations': ['mr_title names GAM-1'],
    }


@pytest.mark.parametrize(
    ('own', 'closes', 'violation'),
    [
        ('GAM-7', 'GAM-7', None),
        ('GAM-7', 'GAM-8', 'mr_description names GAM-8'),
        (None, 'GAM-7', 'mr_description names GAM-7'),
    ],
)
async def test_the_mr_guard_takes_the_tasks_own_issue(
    world: World, own: str | None, closes: str, violation: str | None
) -> None:
    """linear R42, R36 (D16): the orchestrator passes the task's `linear_issue` to the MR guard, so a description that
    ends with `Closes <the task's issue>` passes guard 6 and the task completes; another issue, or any issue on a task
    without one, is a violation, in the router's input and in the refusal of `complete`."""
    task_id, _shape, _plan = await to_plan(world, linear_issue=own)
    world.router.decide(begin('implement'))
    await answer(world, task_id)
    implement = (await world.jobs(task_id))[-1]
    assert implement.template == 'implement'
    world.router.decide(COMPLETE, COMPLETE)
    await finish(world, implement, sample('implement') | {'mr_description': f'What and why.\n\nCloses {closes}'})
    assert world.router.inputs()[-1]['mr_guard'] == {
        'job_id': str(implement.id),
        'template': 'implement',
        'verdict': 'violation' if violation else 'ok',
        'violations': [violation] if violation else [],
    }
    task = await world.task(task_id)
    if violation is None:
        assert task.state == 'done'
        return
    assert task.state == 'waiting'
    verdict = f'mr: job {str(implement.id)[:8]} (implement): {violation}'
    assert task.question is not None
    assert f'1. {verdict}. 2. {verdict}.' in task.question


async def test_a_template_the_playbook_doesnt_allow_twice(world: World) -> None:
    """orchestrator I12 offline: `start forbidden`, refused twice, the task waits with both verdicts."""
    task_id, step = await start(world, 'test-guards', 'start forbidden')
    world.router.decide(begin('forbidden'), begin('forbidden'))
    await finish(world, step, {'done': True})
    task = await world.task(task_id)
    assert task.state == 'waiting'
    assert task.question is not None
    assert task.question.startswith("The router's decisions broke the guards twice: 1. template: 'forbidden'")


# --- A8: the triggers ---


async def test_a_reply_is_taken_and_marks_the_decision_due(world: World) -> None:
    """R8, R30: the message taken, the task running, the decision due in the unit; the decision under the lock
    after the ack, its input built from the store, the due cleared once applied."""
    task_id, job = await start(world, 'question', 'What does the starter do?')
    await finish(world, job, {'answer': 'It starts workers.'})  # the stub's rule: complete
    assert (await world.task(task_id)).state == 'done'
    seen: dict[str, Any] = {}

    async def during() -> None:
        seen['task'] = await world.task(task_id)
        seen['messages'] = await world.messages(task_id)

    world.during_call = during
    reply_id, log = await world.reply(task_id, 'And the orchestrator?')
    assert log.index('ack') < log.index('commit', 2)  # the decision after the acknowledgement
    task = seen['task']
    assert (task.state, task.question, task.decision_due_at is not None) == ('running', None, True)
    assert task.decision_trigger['kind'] == 'message'
    assert task.decision_trigger['message_id'] == str(reply_id)
    taken = next(m for m in seen['messages'] if m.id == reply_id)
    assert taken.taken_at is not None
    new = (await world.jobs(task_id))[-1]
    spec = c.ClaudeJob.model_validate(new.spec)
    assert (new.template, spec.prompt, spec.session.mode) == ('answer', 'And the orchestrator?\n', 'resume')
    assert spec.model == world.orch.playbooks['question'].templates['answer'].front.model
    assert (await message(world, reply_id)).job_id == new.id
    assert (await world.task(task_id)).decision_due_at is None
    assert world.router.inputs()[-1]['trigger'] == {'kind': 'reply', 'text': 'And the orchestrator?', 'source': 'api'}


async def test_a_reply_while_a_decision_is_due_is_refused(world: World) -> None:
    task_id, job = await start(world, 'question')
    await finish(world, job, {'answer': 'a'})
    async with world.store.transaction() as tx:
        await tx.update_task(task_id, state='running', decision_due_at=world.clock(), decision_trigger={'kind': 'x'})
    reply_id, _ = await world.reply(task_id)
    assert (await message(world, reply_id)).refused is True
    assert (await world.task(task_id)).stint_started_at is None  # a refused message starts no stint (R41)


async def test_an_approval_to_a_question_that_names_no_job_is_refused(world: World) -> None:
    """R9, D15: also while an older question named one; the message marked refused (R6a)."""
    task_id, count = await count_finished(world)
    world.router.decide(ask('Approve?', count.id))
    await finish(world, count, COUNT)
    world.router.decide(ask('What do you mean?'))  # an ask_user that names no job
    await world.reply(task_id, 'hm')
    assert (await world.task(task_id)).state == 'waiting'
    for approved in (True, False):
        message_id, command = await answer(world, task_id, approved)
        assert await world.effect(command) == 'refused'
        assert (await message(world, message_id)).refused is True
    assert (await world.task(task_id)).state == 'waiting'


async def test_an_approval_of_a_task_that_isnt_waiting_is_refused(world: World) -> None:
    task_id, _count = await count_finished(world)
    _, command = await answer(world, task_id)  # count is queued
    assert await world.effect(command) == 'refused'


async def test_a_decision_due_left_by_a_crash_is_taken_at_start_and_in_the_sweep(world: World) -> None:
    """R38: a decision due found at start (after the consumers start) or in a sweep is taken; one a cancel cleared in
    between is not."""
    task_id, job = await start(world, 'question')
    await finish(world, job, {'answer': 'a'})
    due = {'kind': 'result', 'received_id': str(uuid4()), 'job_id': str(job.id), 'attempt': 1}
    async with world.store.transaction() as tx:
        await tx.update_task(task_id, state='running', decision_due_at=world.clock(), decision_trigger=due)
    restarted = world.orchestrator()
    await restarted.start()
    await restarted.take_due()
    assert (await world.task(task_id)).state == 'done'
    # in the sweep
    async with world.store.transaction() as tx:
        await tx.update_task(task_id, state='running', decision_due_at=world.clock(), decision_trigger=due)
    calls = len(world.router.calls())
    await world.orch.tick()
    assert (await world.task(task_id)).state == 'done'
    assert len(world.router.calls()) == calls + 1
    # a cancel in between clears it (R10)
    async with world.store.transaction() as tx:
        await tx.update_task(task_id, state='running', decision_due_at=world.clock(), decision_trigger=due)
    await world.command(c.Cancel(**world.cmd(task_id)))
    assert (await world.task(task_id)).decision_due_at is None
    await world.orch.tick()
    assert len(world.router.calls()) == calls + 1


async def test_a_second_started_clears_a_decision_due(world: World) -> None:
    task_id, job = await start(world, 'question')
    await world.result(world.started(job, worker='w1'))
    async with world.store.transaction() as tx:
        await tx.update_task(task_id, decision_due_at=world.clock(), decision_trigger={'kind': 'x'})
    await world.result(world.started(job, worker='w2'))
    task = await world.task(task_id)
    assert (task.state, task.decision_due_at) == ('waiting', None)


async def test_an_error_in_a_decision_puts_the_task_into_waiting(world: World) -> None:
    """R30: its playbook no longer loaded."""
    task_id, job = await start(world, 'question')
    await finish(world, job, {'answer': 'a'})
    async with world.store.transaction() as tx:
        await tx.update_task(
            task_id, playbook='gone', state='running', decision_due_at=world.clock(), decision_trigger={'kind': 'x'}
        )
    await world.orch.take_due()
    task = await world.task(task_id)
    assert task.state == 'waiting'
    assert task.question == (
        "The router's decision failed: LookupError: playbook gone is not loaded. Reply, or cancel the task."
    )
    assert task.decision_due_at is None
    assert (await world.messages(task_id))[-1].kind == 'question'
    assert task_status(world, task_id)[-1] == ('waiting', task.question)  # R22, R30


async def test_a_database_failure_in_a_decision_leaves_it_due(world: World) -> None:
    """R30: it counts as an outage (R19a), and R38 takes the decision up again."""
    task_id, job = await start(world, 'question')

    async def fail() -> None:
        world.store.unavailable = ConnectionError('gone')

    world.during_call = fail
    await finish(world, job, {'answer': 'a'})
    world.store.unavailable = None
    world.during_call = None
    task = await world.task(task_id)
    assert (task.state, task.decision_due_at is not None) == ('running', True)
    assert world.orch.needs_fresh_lease
    await world.orch.tick()  # the fresh lease
    await world.orch.tick()  # the sweep, then the decision due
    assert (await world.task(task_id)).state == 'done'


async def test_no_decision_due_is_taken_while_the_sweep_is_off(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    """R38, D29: a database failure in one decision due stops the sweep (R19a), and the next decision due waits for the
    fresh lease, though the database is back at once; so does every decision due while the broker is gone."""
    tasks = []
    for answer_ in ('a', 'b'):
        task_id, job = await start(world, 'question')
        await finish(world, job, {'answer': answer_})
        due = {'kind': 'result', 'received_id': str(uuid4()), 'job_id': str(job.id), 'attempt': 1}
        async with world.store.transaction() as tx:
            await tx.update_task(task_id, state='running', decision_due_at=world.clock(), decision_trigger=due)
        world.clock.advance(1)
        tasks.append(task_id)
    calls = len(world.router.calls())
    world.publisher.connected = False
    await world.orch.take_due()
    assert len(world.router.calls()) == calls
    world.publisher.connected = True

    async def fail_once() -> None:
        world.during_call = None
        world.store.unavailable = ConnectionError('gone')

    outage = world.orch.outage

    def back_at_once(what: str) -> None:
        outage(what)
        world.store.unavailable = None  # only R19a's switch keeps the next decision out

    monkeypatch.setattr(world.orch, 'outage', back_at_once)
    world.during_call = fail_once
    await world.orch.take_due()
    assert len(world.router.calls()) == calls + 1
    assert [(await world.task(t)).decision_due_at is not None for t in tasks] == [True, True]
    await world.orch.tick()  # the fresh lease
    assert len(world.router.calls()) == calls + 1
    await world.orch.tick()  # the sweep, then both
    assert [(await world.task(t)).state for t in tasks] == ['done', 'done']


async def test_the_spec_follows_the_spec_field(world: World) -> None:
    """R15, playbooks R10: shape's `spec` becomes the task's spec, and the input's."""
    task_id, shape = await start(world, 'software-change', 'Make srt session pull fail cleanly.')
    assert (shape.template, (await world.task(task_id)).phase) == ('shape', 'shape')
    world.router.decide(ask('Do you approve the spec?', shape.id))
    await finish(world, shape, {**sample('shape'), 'spec': '## The task\nA clean error.'})
    task = await world.task(task_id)
    assert task.spec == '## The task\nA clean error.'
    assert world.router.inputs()[-1]['task']['spec'] == '## The task\nA clean error.'
    assert task.question is not None
    assert task.question.startswith('Do you approve the spec?\n\nTwo questions.\n\n/approve approves shape job')


async def test_a_late_result_of_an_older_job_leaves_the_spec(world: World) -> None:
    """R15, playbooks D5 and R10: the spec is the newest value of a `spec_field`; a lost shape's late result, after a
    newer shape gave one, is recorded on its job and changes no spec."""
    task_id, lost = await start(world, 'software-change', 'Make srt session pull fail cleanly.')
    await lose(world, lost)  # attempt 1 lost: retried (resume)
    world.router.decide(ask('The shape job was lost twice. Again?'))
    await lose(world, await world.job(lost.id))  # attempt 2 lost: the router asks
    world.router.decide(begin('shape'))
    await world.reply(task_id, 'Again.')
    newer = (await world.jobs(task_id))[-1]
    assert newer.id != lost.id
    world.router.decide(ask('Do you approve the spec?', newer.id))
    await finish(world, newer, {**sample('shape'), 'spec': 'the newer spec'})
    calls = len(world.router.calls())
    late = world.finished(await world.job(lost.id), result={**sample('shape'), 'spec': 'the older spec'})
    await world.result(late)
    assert (await world.job(lost.id)).result == {**sample('shape'), 'spec': 'the older spec'}
    task = await world.task(task_id)
    assert (task.spec, task.state) == ('the newer spec', 'waiting')
    assert len(world.router.calls()) == calls


async def test_a_late_result_sets_the_spec_when_no_newer_job_gave_one(world: World) -> None:
    """R15, playbooks D5: with only a finished `research` job after it (no `spec_field`), a lost shape's late result is
    the newest value and sets the spec, with no decision; the plan an approval of that shape starts reads it."""
    task_id, lost = await start(world, 'software-change', 'Make srt session pull fail cleanly.')
    await lose(world, lost)
    world.router.decide(ask('The shape job was lost twice. Again?'))
    await lose(world, await world.job(lost.id))
    world.router.decide(begin('research', params={'question': 'How does S3 fail?'}))
    await world.reply(task_id, 'Research first.')
    research = (await world.jobs(task_id))[-1]
    assert research.template == 'research'
    world.router.decide(ask('Research done. Shape again?'))
    await finish(world, research)  # a newer job that finished, of a template without a `spec_field`
    calls = len(world.router.calls())
    late = world.finished(await world.job(lost.id), result={**sample('shape'), 'spec': 'the late spec'})
    await world.result(late)
    task = await world.task(task_id)
    assert (task.spec, task.state) == ('the late spec', 'waiting')
    assert len(world.router.calls()) == calls
    # Christian approves that shape, and the plan reads its spec
    world.router.decide(ask('Do you approve the spec?', lost.id))
    await world.reply(task_id, 'The late shape is fine.')
    world.router.decide(begin('plan'))
    await answer(world, task_id, text='go')
    plan = (await world.jobs(task_id))[-1]
    assert plan.template == 'plan'
    assert 'the late spec' in (c.ClaudeJob.model_validate(plan.spec).prompt or '')


async def test_a_newer_shape_that_gave_no_spec_yet_leaves_the_late_one(world: World) -> None:
    """R15, playbooks D5: a newer shape still running has given no value, so the lost shape's late result sets the
    spec; the newer shape's own, once it finishes, replaces it."""
    task_id, lost = await start(world, 'software-change', 'Make srt session pull fail cleanly.')
    await lose(world, lost)
    world.router.decide(ask('The shape job was lost twice. Again?'))
    await lose(world, await world.job(lost.id))
    world.router.decide(begin('shape'))
    await world.reply(task_id, 'Again.')
    newer = (await world.jobs(task_id))[-1]
    await world.result(world.started(newer))
    late = world.finished(await world.job(lost.id), result={**sample('shape'), 'spec': 'the late spec'})
    await world.result(late)
    assert (await world.task(task_id)).spec == 'the late spec'
    world.router.decide(ask('Do you approve the spec?', newer.id))
    await world.result(world.finished(newer, result={**sample('shape'), 'spec': 'the newer spec'}))
    assert (await world.task(task_id)).spec == 'the newer spec'


async def test_a_spec_with_a_nul_leaves_u_fffd_in_the_task_copy(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    """store R12a, playbooks R10: the unit's in-memory copy of the task it wrote holds the spec as the store does, its
    NUL replaced by U+FFFD. Nothing later in the unit reads the spec, so the copy is checked where `_ended` hands it on,
    to the decision it marks due."""
    task_id, shape = await start(world, 'software-change', 'Make srt session pull fail cleanly.')
    handed: list[Any] = []
    mark_due = world.orch._mark_due

    async def spy(tx: Any, fx: Any, task: Any, trigger: dict[str, Any]) -> Any:
        handed.append(task)
        return await mark_due(tx, fx, task, trigger)

    monkeypatch.setattr(world.orch, '_mark_due', spy)
    world.router.decide(ask('Do you approve the spec?', shape.id))
    await finish(world, shape, {**sample('shape'), 'spec': 'The spec\x00 here.'})
    assert [task.spec for task in handed] == ['The spec� here.']
    assert (await world.task(task_id)).spec == 'The spec� here.'


async def test_a_question_with_a_nul_gives_a_status_event_with_u_fffd(world: World) -> None:
    """store R12a, orchestrator R22: a question with a NUL that reaches `_set_task` gives a `TaskStatus` whose
    `question` holds U+FFFD, as the stored task and message do. The router's own question is the one that can: a
    result's `questions` reach the question read back from the store, which replaced the NUL already."""
    task_id, count = await start(world, 'test-flow')
    world.router.decide(ask('Which count?\x00'))
    await finish(world, count, COUNT)
    assert task_status(world, task_id)[-1] == ('waiting', 'Which count?�')
    assert (await world.task(task_id)).question == 'Which count?�'
    assert (await world.messages(task_id))[-1].text == 'Which count?�'


# --- A9: the approvals (R9, R33.2, R33.4, R34, R35) ---


async def to_plan(world: World, **fields: Any) -> tuple[UUID, JobRow, JobRow]:
    """A software-change task with its spec approved and its plan finished, waiting for the plan's approval; `fields`
    change the task."""
    task_id, shape = await start(world, 'software-change', 'Make srt session pull fail cleanly.', **fields)
    world.router.decide(ask('Do you approve the spec?', shape.id))
    await finish(world, shape)
    world.router.decide(begin('plan'))
    await answer(world, task_id, text='go')
    plan = (await world.jobs(task_id))[-1]
    assert plan.template == 'plan'
    assert '## Notes from the router' not in (world.publisher.jobs[-1].prompt or '')
    world.router.decide(ask('Do you approve the plan?', plan.id))
    await finish(world, plan)
    return task_id, shape, plan


async def test_a_rejected_plan_is_replanned_and_keeps_implement_refused(world: World) -> None:
    task_id, _shape, plan = await to_plan(world)
    # the router tries implement after the rejection: refused; plan again: the spec's approval still counts
    world.router.decide(begin('implement'), begin('plan', notes='Smaller steps.'))
    _, command = await answer(world, task_id, approved=False, text='smaller steps')
    assert await world.effect(command) == 'applied'
    rows = await decisions(world, task_id)
    assert rows[-2].verdict.startswith(
        f'approval: implement needs the approval of the newest plan job, {str(plan.id)[:8]}'
    )
    assert rows[-2].verdict.endswith('Christian rejected it')
    assert rows[-1].verdict == 'ok'
    replan = (await world.jobs(task_id))[-1]
    assert (replan.template, replan.id != plan.id) == ('plan', True)
    assert (world.publisher.jobs[-1].prompt or '').endswith('## Notes from the router\n\nSmaller steps.\n')


async def test_an_approval_of_the_plan_starts_implement(world: World) -> None:
    task_id, _shape, plan = await to_plan(world)
    world.router.decide(begin('implement', notes='go'))
    approval_id, _ = await answer(world, task_id)
    assert (await message(world, approval_id)).approves_job_id == plan.id
    implement = (await world.jobs(task_id))[-1]
    assert (implement.template, implement.resumes_job_id) == ('implement', plan.id)  # resumes the plan's session
    spec = c.ClaudeJob.model_validate(implement.spec)
    front = world.orch.playbooks['software-change'].templates['implement'].front
    assert (spec.session.mode, spec.model, spec.effort) == ('resume', front.model, front.effort)


async def test_a_failed_newest_plan_counts_for_nothing(world: World) -> None:
    task_id, _shape, _plan = await to_plan(world)
    world.router.decide(begin('plan'))
    await world.reply(task_id, 'Plan again, please.')  # a reply: no approval
    replan = (await world.jobs(task_id))[-1]
    world.router.decide(begin('implement'), ask('The plan failed. Again?'))
    await world.result(world.started(replan))
    await world.result(world.failed(replan))
    rows = await decisions(world, task_id)
    assert rows[-2].verdict.endswith('which is failed')


async def test_a_lost_newest_plan_counts_for_nothing(world: World) -> None:
    """A9: the plan is approved, and a newer plan, lost on both attempts, leaves `implement` refused: the approval of
    the older plan doesn't carry over (R33.4: the newest plan job must have finished)."""
    task_id, _shape, plan = await to_plan(world)
    world.router.decide(begin('plan'))  # the router plans again, though Christian approved the plan
    approval_id, _ = await answer(world, task_id, text='Yes, but plan the tests too.')
    approval = await message(world, approval_id)
    assert (approval.approved, approval.approves_job_id) == (True, plan.id)
    replan = (await world.jobs(task_id))[-1]
    assert (replan.template, replan.id != plan.id) == ('plan', True)
    await lose(world, replan)  # attempt 1 lost: retried (fresh)
    world.router.decide(begin('implement'), ask('The plan was lost. Again?'))
    await lose(world, await world.job(replan.id))  # attempt 2 lost: the router
    assert (await world.jobs(task_id))[-1].id == replan.id  # no implement
    assert (await world.task(task_id)).state == 'waiting'
    rows = await decisions(world, task_id)
    assert rows[-2].verdict == (
        f'approval: implement needs the approval of the newest plan job, {str(replan.id)[:8]}, which is lost'
    )


async def test_an_approve_job_that_isnt_the_newest_finished_one_is_refused(world: World) -> None:
    task_id, _shape, plan = await to_plan(world)  # the plan's question was asked
    world.router.decide(begin('plan'))
    await world.reply(task_id, 'Plan again.')
    replan = (await world.jobs(task_id))[-1]
    stranger = uuid4()
    world.router.decide(ask('Approve?', plan.id), ask('Approve?', stranger))
    await finish(world, replan)
    rows = await decisions(world, task_id)
    assert rows[-2].verdict == f'template: approve_job {str(plan.id)[:8]} is not the newest plan job'
    assert rows[-1].verdict == f'template: approve_job {stranger} is not a job of the task'
    task = await world.task(task_id)
    assert (await world.messages(task_id))[-1].approves_job_id is None  # R35: no approval: verdict, nothing named
    assert task.question is not None
    assert '/approve' not in task.question


async def test_r35s_question_names_the_job_the_second_approval_verdict_lacked(world: World) -> None:
    task_id, _shape, _plan = await to_plan(world)
    world.router.decide(begin('plan'))
    await world.reply(task_id, 'Plan again.')
    replan = (await world.jobs(task_id))[-1]
    world.router.decide(begin('forbidden'), begin('implement'))
    await finish(world, replan)
    task = await world.task(task_id)
    assert task.question is not None
    assert task.question.endswith(f'\n\n/approve approves plan job {str(replan.id)[:8]}; /reject rejects it.')
    assert (await world.messages(task_id))[-1].approves_job_id == replan.id
    # an approval now answers it, and counts for the newest plan
    world.router.decide(begin('implement'))
    await answer(world, task_id)
    assert (await world.jobs(task_id))[-1].template == 'implement'


async def approve_after_the_answer(world: World, task_id: UUID, plan: JobRow) -> None:
    """The answer kept the gate (playbooks D26): the question names the plan, and `/approve` starts implement, which
    resumes the plan's session."""
    question = (await world.messages(task_id))[-1]
    assert (question.kind, question.approves_job_id) == ('question', plan.id)
    task = await world.task(task_id)
    assert task.state == 'waiting'
    assert (task.question or '').endswith(f'\n\n/approve approves plan job {str(plan.id)[:8]}; /reject rejects it.')
    world.router.decide(begin('implement', notes='go'))
    approval_id, _ = await answer(world, task_id)
    assert (await message(world, approval_id)).approves_job_id == plan.id
    implement = (await world.jobs(task_id))[-1]
    assert (implement.template, implement.resumes_job_id) == ('implement', plan.id)
    assert (await decisions(world, task_id))[-1].verdict == 'ok'


async def test_a_reply_that_only_asks_is_answered_and_keeps_the_plans_gate(world: World) -> None:
    """A9 (playbooks R18, D26): while the task waits on the plan's approval, a reply that only asks a question is
    answered from the input with `ask_user`, naming the same plan as `approve_job`: guard 2 lets it pass, no job
    starts, and `/approve` still approves the plan."""
    task_id, _shape, plan = await to_plan(world)
    world.router.decide(ask("No, it isn't truncated: plan job's summary, its risks.", plan.id, reason='D26'))
    await world.reply(task_id, 'Is it truncated?')
    row = (await decisions(world, task_id))[-1]
    assert (row.action, row.verdict) == ('ask_user', 'ok')
    assert (await world.jobs(task_id))[-1].id == plan.id  # no job started
    assert ((await world.task(task_id)).question or '').startswith("No, it isn't truncated")
    await approve_after_the_answer(world, task_id, plan)


async def test_a_reply_that_only_asks_is_answered_through_an_ask_job_and_keeps_the_gate(world: World) -> None:
    """A9 (playbooks R18, D26): the input doesn't hold the answer, so an `ask` job forks the plan's session; after it,
    `ask_user` names the plan again, which guard 2 still accepts (the plan is still the newest plan job), its answer
    follows the question, and `/approve` still approves the plan."""
    task_id, _shape, plan = await to_plan(world)
    world.router.decide(begin('ask', reason='D26', source_job=str(plan.id), params={'question': 'Is it truncated?'}))
    await world.reply(task_id, 'Is it truncated?')
    asked = (await world.jobs(task_id))[-1]
    spec = c.ClaudeJob.model_validate(asked.spec)
    assert (asked.template, asked.resumes_job_id) == ('ask', plan.id)
    assert (spec.session.mode, spec.session.source_session_id) == ('fork', plan.session_id)
    world.router.decide(ask('From the plan session:', plan.id, reason='D26, after the ask job'))
    await finish(world, asked)
    row = (await decisions(world, task_id))[-1]
    assert (row.action, row.verdict) == ('ask_user', 'ok')
    assert 'From the plan session:\n\nBecause the spec says so.' in ((await world.task(task_id)).question or '')
    await approve_after_the_answer(world, task_id, plan)


async def test_a_first_approval_verdict_alone_names_nothing(world: World) -> None:
    task_id, _shape, _plan = await to_plan(world)
    world.router.decide(begin('plan'))
    await world.reply(task_id, 'Plan again.')
    replan = (await world.jobs(task_id))[-1]
    world.router.decide(begin('implement'), begin('forbidden'))
    await finish(world, replan)
    assert (await world.messages(task_id))[-1].approves_job_id is None


def test_the_trigger_kind_of_each_stored_trigger() -> None:
    """playbooks R9 (D18): the kind a job renders with, from the trigger R8, R9, R15, R16 and R19 store."""
    task_id = uuid4()
    approved, rejected, unanswered = (message_row(task_id, kind='approval', approved=a) for a in (True, False, None))
    messages = [approved, rejected, unanswered]
    triggers: list[tuple[dict[str, Any], str | None]] = [
        ({'kind': 'message', 'received_id': str(uuid4()), 'message_id': str(uuid4())}, 'reply'),
        ({'kind': 'approval', 'message_id': str(approved.id)}, 'approval'),
        ({'kind': 'approval', 'message_id': str(rejected.id)}, 'rejection'),
        ({'kind': 'approval', 'message_id': str(unanswered.id)}, None),  # no `approved`
        ({'kind': 'approval', 'message_id': str(uuid4())}, None),  # not among the task's messages
        ({'kind': 'result', 'job_id': str(uuid4()), 'attempt': 1}, 'result'),
        ({'kind': 'lost', 'job_id': str(uuid4()), 'attempt': 2}, 'lost'),
        ({'kind': 'nudge'}, None),
        ({}, None),
    ]
    for trigger, kind in triggers:
        assert trigger_kind(trigger, messages) == kind, trigger


async def test_a_replys_decision_starts_a_plan_that_resumes_the_newest_plan(world: World) -> None:
    """A9 (playbooks R9, D18): a reply to the plan's question resumes the newest plan's session."""
    task_id, _shape, plan = await to_plan(world)
    world.router.decide(begin('plan'))
    await world.reply(task_id, 'Split step 2.')
    replan = (await world.jobs(task_id))[-1]
    spec = c.ClaudeJob.model_validate(replan.spec)
    assert (replan.template, replan.resumes_job_id, replan.session_id) == ('plan', plan.id, plan.session_id)
    assert spec.session == c.SessionSpec(mode='resume', source_session_id=plan.session_id)
    assert (spec.prompt or '').startswith('Christian answered:\n\nSplit step 2.\n')


async def test_a_rejections_decision_starts_a_plan_with_a_new_session(world: World) -> None:
    """A9 (playbooks R9, D18): a rejected plan's session isn't resumed."""
    task_id, _shape, plan = await to_plan(world)
    world.router.decide(begin('plan', notes='Smaller steps.'))
    await answer(world, task_id, approved=False, text='smaller steps')
    replan = (await world.jobs(task_id))[-1]
    spec = c.ClaudeJob.model_validate(replan.spec)
    assert (replan.template, replan.resumes_job_id, spec.session.mode) == ('plan', None, 'new')
    assert replan.session_id == spec.session.session_id != plan.session_id


async def test_a_trigger_of_an_unknown_kind_renders_a_new_session_for_a_template_with_on(world: World) -> None:
    """A9 (playbooks R9): a trigger kind the mapping doesn't know is none, so plan's `on: [reply]` starts a new
    session, today's behaviour."""
    task_id, _shape, plan = await to_plan(world)
    async with world.store.transaction() as tx:
        await tx.update_task(
            task_id, state='running', decision_due_at=world.clock(), decision_trigger={'kind': 'nudge'}
        )
    world.router.decide(begin('plan'))
    await world.orch.tick()  # R38: the decision due, taken in the sweep
    replan = (await world.jobs(task_id))[-1]
    spec = c.ClaudeJob.model_validate(replan.spec)
    assert (replan.id != plan.id, replan.template, replan.resumes_job_id) == (True, 'plan', None)
    assert spec.session.mode == 'new'


# --- A10: the retry of a lost job (R29) ---


async def lose(world: World, job: JobRow) -> None:
    await world.result(world.started(job))
    world.clock.advance(LEASE.total_seconds() + 1)
    await world.orch.tick()


async def test_a_fresh_retry(world: World) -> None:
    task_id, count = await start(world, 'test-flow')
    world.publisher.events.clear()
    calls = len(world.router.calls())
    await lose(world, count)
    row = await world.job(count.id)
    spec = c.ClaudeJob.model_validate(row.spec)
    assert (row.state, row.attempt, spec.attempt) == ('queued', 2, 2)
    assert spec.session.mode == 'new'
    assert spec.session.session_id != count.session_id
    assert row.session_id == spec.session.session_id
    assert (row.started_at, row.ended_at, row.lease_until, row.worker, row.last_message_at) == (None,) * 5
    assert row.published_at is not None  # published after the commit (R20)
    assert world.publisher.jobs[-1] == spec
    assert spec.created_at == world.publisher.jobs[-1].created_at
    states = [(e.state, e.attempt) for e, _ in world.publisher.events if isinstance(e, c.JobStatus)]
    assert states == [('running', 1), ('lost', 1), ('queued', 2)]
    assert (await world.task(task_id)).state == 'running'
    assert len(world.router.calls()) == calls  # code, not the router (D12)
    # attempt 1's late message is stale; attempt 2 runs on
    late = world.finished(count, attempt=1, result=COUNT)
    await world.result(late)
    assert await world.effect(late) == 'stale_attempt'
    world.router.decide(ask('Approve?', count.id))
    await finish(world, await world.job(count.id), COUNT)
    assert (await world.task(task_id)).state == 'waiting'


async def test_a_resume_retry_and_attempt_2_lost_goes_to_the_router(world: World) -> None:
    task_id, shape = await start(world, 'software-change', 'Make srt session pull fail cleanly.')
    await lose(world, shape)
    row = await world.job(shape.id)
    spec = c.ClaudeJob.model_validate(row.spec)
    assert (row.attempt, spec.session.mode, spec.session.source_session_id) == (2, 'resume', shape.session_id)
    assert row.session_id == shape.session_id
    world.router.decide(ask('The shape job was lost twice. Again?'))
    await lose(world, row)
    assert (await world.job(shape.id)).state == 'lost'
    assert (await world.task(task_id)).state == 'waiting'
    assert world.router.inputs()[-1]['trigger'] == {
        'kind': 'lost',
        'job_id': str(shape.id),
        'template': 'shape',
        'attempt': 2,
    }


@pytest.mark.parametrize(
    ('playbook', 'text', 'mode'),
    [
        ('test-flow', 'Count the specs.', 'fresh'),
        ('software-change', 'Make srt session pull fail cleanly.', 'resume'),
    ],
    ids=['fresh', 'resume'],
)
async def test_a_retry_resets_what_attempt_1_left(world: World, playbook: str, text: str, mode: str) -> None:
    """A10, R29 (R20, R22): attempt 1 left every field R29 names set, a second run among them (seeded: through
    messages, a job started twice puts its task into waiting, R13, and R19 retries no waiting task's job). The sweep's
    retry gives attempt 2, `queued`, with the new spec and session; its publication is attempt 2's own (R20), and the
    start, end, lease, heartbeat, worker, last message and second run are gone; `JobStatus` (`queued`, attempt 2), the
    spec published, the task as it was, the router not called."""
    task_id, job = await start(world, playbook, text)
    at = world.clock()
    async with world.store.transaction() as tx:
        await tx.update_job(
            job.id,
            state='running',
            published_at=at,
            started_at=at,
            lease_until=at,
            last_heartbeat_at=at,
            worker='w1',
            heartbeat_s=60,
            claude_version='2.1.316',
            last_message_at=at,
            second_worker='w2',
            second_run_ended=True,
            second_final_at=at,
        )
    world.clock.advance(1)  # the lease has passed
    before = await world.task(task_id)
    calls = len(world.router.calls())
    world.publisher.events.clear()
    await world.orch.tick()
    row = await world.job(job.id)
    spec = c.ClaudeJob.model_validate(row.spec)
    old = c.ClaudeJob.model_validate(job.spec)
    assert (row.state, row.attempt, spec.attempt) == ('queued', 2, 2)
    assert spec.created_at > at
    unchanged = {'attempt', 'created_at', 'session'}
    assert spec.model_dump(mode='json', exclude=unchanged) == old.model_dump(mode='json', exclude=unchanged)
    if mode == 'fresh':
        assert spec.session.mode == 'new'
        assert spec.session.session_id not in (None, job.session_id)
        assert row.session_id == spec.session.session_id
    else:
        assert (spec.session.mode, spec.session.source_session_id) == ('resume', job.session_id)
        assert row.session_id == job.session_id
    assert row.published_at is not None
    assert row.published_at > at  # published again, after the sweep's commit (R20)
    reset = (
        row.started_at,
        row.ended_at,
        row.lease_until,
        row.last_heartbeat_at,
        row.worker,
        row.last_message_at,
        row.second_worker,
        row.second_final_at,
    )
    assert reset == (None,) * 8
    assert row.second_run_ended is False
    states = [(e.state, e.attempt) for e, _ in world.publisher.events if isinstance(e, c.JobStatus)]
    assert states == [('lost', 1), ('queued', 2)]
    assert world.publisher.jobs[-1] == spec
    task = await world.task(task_id)
    fields = ('state', 'phase', 'question', 'decision_due_at', 'decision_trigger')
    assert [getattr(task, f) for f in fields] == [getattr(before, f) for f in fields]
    assert task.state == 'running'
    assert len(world.router.calls()) == calls


async def test_retry_none_goes_to_the_router(world: World) -> None:
    task_id, count = await count_finished(world)
    world.router.decide(ask('Approve?', count.id))
    await finish(world, count, COUNT)
    world.router.decide(begin('confirm'))
    await answer(world, task_id)
    confirm = (await world.jobs(task_id))[-1]
    world.router.decide({'action': 'fail', 'reason': 'confirm was lost'})
    await lose(world, confirm)
    row = await world.job(confirm.id)
    assert (row.state, row.attempt) == ('lost', 1)
    assert (await world.task(task_id)).state == 'failed'
    assert world.router.inputs()[-1]['trigger']['kind'] == 'lost'


async def test_a_job_lost_while_its_task_waits_is_not_retried(world: World) -> None:
    """R19: unless its task is `cancelled` or `waiting` (here R13's question: the job started twice), a lost job is
    retried or decided; this one, of a `retry: fresh` template, is neither."""
    task_id, job = await start(world, 'question')
    await world.result(world.started(job, worker='w1'))
    await world.result(world.started(job, worker='w2'))
    assert (await world.task(task_id)).state == 'waiting'
    world.publisher.jobs.clear()
    calls = len(world.router.calls())
    world.clock.advance(LEASE.total_seconds() + 1)
    await world.orch.tick()
    row = await world.job(job.id)
    assert (row.state, row.attempt) == ('lost', 1)
    task = await world.task(task_id)
    assert (task.state, task.decision_due_at) == ('waiting', None)
    assert world.publisher.jobs == []
    assert len(world.router.calls()) == calls


# --- A11: the cancel (R10, R12, D17) ---


async def test_a_started_of_a_cancelled_tasks_job_repeats_the_cancel(world: World) -> None:
    task_id, job = await start(world, 'question')
    await world.command(c.Cancel(**world.cmd(task_id)))
    world.publisher.events.clear()
    await world.result(world.started(job))
    events = [(e.kind, e.seq, e.state) for e, _ in world.publisher.events]  # type: ignore[attr-defined]
    seq = events[0][1]
    assert events == [('job_status', seq, 'running'), ('task_status', seq + 1, 'cancelled')]
    task = await world.task(task_id)
    assert (task.state, task.status_seq) == ('cancelled', seq + 2)
    calls = len(world.router.calls())
    await world.result(world.failed(job, reason='cancelled'))
    assert (await world.task(task_id)).state == 'cancelled'
    assert len(world.router.calls()) == calls  # nothing follows


# --- A14: the stints (R8, R34, R35, R41, D32) ---


AT_LIMIT = {
    'action': 'ask_user',
    'reason': 'rule 7: the cost limit',
    'question': 'The limit is reached. Go on?',
    'at_limit': True,
}


@pytest.mark.parametrize('end', ['done', 'failed'])
async def test_a_reply_to_an_ended_task_starts_a_stint(world: World, end: str) -> None:
    """A14 (R8, R18, R31, R41, D32): a reply to a `done` or `failed` task at `question`'s limits."""
    task_id, job = await start(world, 'question')
    await world.result(world.started(job))
    if end == 'done':
        await world.result(world.finished(job, cost=None, result={'answer': 'a'}))  # the stub's rule: complete
    else:
        await world.result(world.failed(job))  # the stub's rule: fail
    assert (await world.task(task_id)).state == end
    async with world.store.transaction() as tx:  # the playbook's limits, all reached
        for _ in range(19):
            await tx.insert_job(job_row(task_id, world.clock(), template='answer', state='finished'))
        await tx.update_task(task_id, cost_usd=10.0)
    world.router.decide(begin('answer'))
    reply_id, _ = await world.reply(task_id, 'Go on.')
    task = await world.task(task_id)
    taken = (await message(world, reply_id)).taken_at
    jobs = await world.jobs(task_id)
    assert (task.stint_started_at, task.stint_base_cost_usd) == (taken, 10.0)
    assert all(j.created_at < taken for j in jobs[:-1])
    [row] = [r for r in await decisions(world, task_id) if r.trigger['kind'] == 'message']
    assert (row.action, row.verdict, row.job_id) == ('start_job', 'ok', jobs[-1].id)
    assert (len(jobs), jobs[-1].state) == (21, 'queued')
    sent = world.router.inputs()[-1]['task']
    assert sent['left'] == {'jobs': 20, 'cost_usd': 10.0, 'per_template': {}}
    assert (sent['cost_usd'], sent['stint_cost_usd'], sent['stint_started_at']) == (10.0, 0.0, taken.isoformat())
    await finish(world, jobs[-1], {'answer': 'b'}, cost=0.5)  # the stub's rule: complete
    sent = world.router.inputs()[-1]['task']
    assert sent['cost_usd'] == pytest.approx(10.0 + ROUTER + 0.5)  # the total goes on rising (R18)
    assert sent['stint_cost_usd'] == pytest.approx(ROUTER + 0.5)
    assert sent['left']['jobs'] == 19
    task = await world.task(task_id)
    assert (task.state, task.cost_usd) == ('done', pytest.approx(10.0 + 2 * ROUTER + 0.5))


async def test_a_reply_to_a_question_asked_at_a_limit_starts_a_stint(world: World) -> None:
    """A14 (R8, R34, R41): the router's `ask_user` with `at_limit`, and a reply to it."""
    task_id, job = await start(world, 'question')
    world.router.decide(AT_LIMIT)
    await finish(world, job, {'answer': 'a'}, cost=10.0)  # question's $10
    task = await world.task(task_id)
    question = (await world.messages(task_id))[-1]
    assert (task.state, question.kind, question.at_limit) == ('waiting', 'question', True)
    world.router.decide(begin('answer'))
    await world.reply(task_id, 'Go on.')
    after = await world.task(task_id)
    assert (after.stint_started_at is not None, after.stint_base_cost_usd) == (True, task.cost_usd)
    row = (await decisions(world, task_id))[-1]
    assert (row.action, row.verdict) == ('start_job', 'ok')
    assert (await world.jobs(task_id))[-1].state == 'queued'


async def test_an_unflagged_newest_question_starts_no_stint(world: World) -> None:
    """A14 (R8, R35, R41, D32): a reply to an unflagged newest question after a flagged one, and R35's question after
    it."""
    task_id, job = await start(world, 'question')
    world.router.decide(AT_LIMIT)
    await finish(world, job, {'answer': 'a'}, cost=10.0)
    async with world.store.transaction() as tx:  # a newer question of the factory's own, unflagged (R9)
        await tx.insert_message(
            message_row(task_id, world.clock(), kind='question', text='Something else?', source='factory')
        )
    world.router.decide(begin('answer'), begin('answer'))
    await world.reply(task_id, 'Go on.')
    task = await world.task(task_id)
    assert (task.stint_started_at, task.stint_base_cost_usd, task.state) == (None, 0.0, 'waiting')
    rows = await decisions(world, task_id)
    assert [r.verdict[: len('limit: the stint cost $10.00')] for r in rows[-2:]] == ['limit: the stint cost $10.00'] * 2
    question = (await world.messages(task_id))[-1]
    assert question.text.startswith("The router's decisions broke the guards twice: 1. limit: the stint cost $10.00")
    assert (question.source, question.at_limit) == ('factory', False)


async def test_an_approval_starts_no_stint(world: World) -> None:
    """A14 (R9, R41, D32): an approval of a question asked at a limit."""
    task_id, count = await count_finished(world)
    world.router.decide(AT_LIMIT | {'approve_job': str(count.id)})
    await finish(world, count, COUNT)
    assert (await world.messages(task_id))[-1].at_limit is True
    world.router.decide(begin('confirm'))
    _, approval = await answer(world, task_id)
    assert await world.effect(approval) == 'applied'
    assert (await world.task(task_id)).stint_started_at is None


# --- A12: the budget (R37) ---


async def test_a_jobs_budget_is_what_is_left_of_the_stints(world: World) -> None:
    """A12, A14 (R37, R41): a job's budget, in the task's first stint and in the stint a reply to it started."""
    task_id, job = await start(world, 'question')
    assert c.ClaudeJob.model_validate(job.spec).limits.max_budget_usd == 10.0  # question's $10, nothing spent
    await finish(world, job, {'answer': 'a'}, cost=9.5)
    world.router.decide(begin('answer'), cost=0.25)
    await world.reply(task_id, 'More?')
    spec = c.ClaudeJob.model_validate((await world.jobs(task_id))[-1].spec)
    assert spec.limits.max_budget_usd == pytest.approx(10 - 0.25)
    assert (await world.task(task_id)).cost_usd == pytest.approx(9.5 + ROUTER + 0.25)  # the total (R18)


async def test_an_input_that_cannot_be_shrunk_is_a_failed_call(world: World) -> None:
    """R31: the stub is never called; both calls fail, and the task waits."""
    task_id, job = await start(world, 'question')
    world.router.decide(COMPLETE)
    await finish(world, job, {'answer': 'a'})
    async with world.store.transaction() as tx:
        for _ in range(250):
            await tx.insert_message(message_row(task_id, world.clock(), kind='reply', text='m' * 600))
    calls = len(world.router.calls())
    await world.reply(task_id, 'And?')
    assert len(world.router.calls()) == calls
    rows = await decisions(world, task_id)
    assert [r.verdict for r in rows[-2:]] == ['call: the input is above 100,000 characters'] * 2
    assert rows[-1].input['shrunk']


# --- A13: the call, the lease extension, the pin, the credentials ---


async def test_the_orchestrators_call(world: World) -> None:
    """R32 as the orchestrator makes it: the playbook's router model, the token, the frame and the input."""
    task_id, job = await start(world, 'question')
    await finish(world, job, {'answer': 'a'})
    [record] = world.router.calls()
    argv = record['argv']
    assert argv[argv.index('--model') + 1] == 'claude-haiku-5-5'
    assert argv[argv.index('--json-schema') + 1] == DECISION_SCHEMA_JSON
    assert record['env']['CLAUDE_CODE_OAUTH_TOKEN'] == 'oauth-secret'  # noqa: S105 (the fake's)
    assert record['home_entries'] == ['.claude.json']
    assert record['stdin'].startswith("# The factory's router")
    assert world.router.inputs()[0] == (await decisions(world, task_id))[0].input  # the stored input is what was sent


async def test_a_decision_extends_the_leases_by_its_hold(world: World) -> None:
    """D13, R30: every running job's lease, and R19b's clock of an ended job whose second run goes, move by the time
    the decision held the lock."""
    _running_task, running = await start(world, 'question')
    await world.result(world.started(running))
    lease = (await world.job(running.id)).lease_until
    _second_task, second = await start(world, 'question')
    await world.result(world.started(second, worker='w1'))
    await world.result(world.finished(second, result={'answer': 'a'}))
    await world.result(world.started(second, worker='w2'))  # its second run goes on
    clock = (await world.job(second.id)).last_message_at
    deciding, job = await start(world, 'question')
    world.call_takes = 90
    await finish(world, job, {'answer': 'a'})
    assert lease is not None
    assert clock is not None
    moved = (await world.job(running.id)).lease_until
    assert moved is not None
    assert timedelta(seconds=90) <= moved - lease < timedelta(seconds=91)
    later = (await world.job(second.id)).last_message_at
    assert later is not None
    assert timedelta(seconds=90) <= later - clock < timedelta(seconds=91)
    assert (await world.task(deciding)).state == 'done'


class FakeGit:
    """`git ls-remote` for the pin (R39): records its command line and environment."""

    def __init__(self, world: World, takes_s: float = 0.0, fails: bool = False) -> None:
        self.world = world
        self.takes_s = takes_s
        self.fails = fails
        self.calls: list[tuple[list[str], Mapping[str, str] | None, float]] = []

    async def __call__(
        self,
        args: Sequence[str],
        *,
        cwd: Path | None = None,
        env: Mapping[str, str] | None = None,
        timeout_s: float = 0,
    ) -> CmdResult:
        self.calls.append((list(args), env, timeout_s))
        self.world.clock.advance(self.takes_s)
        if self.fails:
            return CmdResult(128, '', 'fatal: could not read from https://x-access-token:gh-secret@github.com/')
        return CmdResult(0, f'{SHA}\trefs/heads/master\n', '')


async def pinning(world: World, git: FakeGit) -> None:
    world.orch = world.orchestrator(
        workspace_rules='rules/shared.md',
        pin=lambda: pin_master(git, 'gh-secret', '/home/richter', '/usr/bin'),
    )
    await world.orch.start()  # its fresh lease (R1)


async def test_the_workspace_pin(world: World) -> None:
    """R39, R40: `git ls-remote` against the repo map's URL, the token through the environment only, the commit and
    the path on the task and in every job spec; the pin's hold extends the leases and R19b's clock (A13)."""
    _other, running = await start(world, 'question')
    await world.result(world.started(running))
    lease = (await world.job(running.id)).lease_until
    _second_task, second = await start(world, 'question')
    await world.result(world.started(second, worker='w1'))
    await world.result(world.finished(second, result={'answer': 'a'}))
    await world.result(world.started(second, worker='w2'))  # its second run goes on (R13)
    git = FakeGit(world, takes_s=30)
    await pinning(world, git)
    clock = (await world.job(second.id)).last_message_at
    task_id, job = await start(world, 'question')
    [(args, env, timeout)] = git.calls
    assert args == [
        'git',
        '-c',
        'credential.helper=',
        '-c',
        f'credential.helper={CREDENTIAL_HELPER}',
        'ls-remote',
        REPO_URLS['shibuihq'],
        'refs/heads/master',
    ]
    assert not any('gh-secret' in a for a in args)
    assert env == {'HOME': '/home/richter', 'PATH': '/usr/bin', 'GITHUB_TOKEN': 'gh-secret'}
    assert timeout == 30
    task = await world.task(task_id)
    assert task.workspace == {'commit': SHA, 'path': 'rules/shared.md'}
    assert c.ClaudeJob.model_validate(job.spec).workspace == c.Workspace(commit=SHA, path='rules/shared.md')
    moved = (await world.job(running.id)).lease_until
    assert lease is not None
    assert moved is not None
    assert timedelta(seconds=30) <= moved - lease < timedelta(seconds=31)
    later = (await world.job(second.id)).last_message_at
    assert clock is not None
    assert later is not None
    assert timedelta(seconds=30) <= later - clock < timedelta(seconds=31)
    # every later job carries it too, and nothing pins again
    await finish(world, job, {'answer': 'a'})
    await world.reply(task_id, 'More?')
    assert c.ClaudeJob.model_validate((await world.jobs(task_id))[-1].spec).workspace is not None
    assert len(git.calls) == 1


async def test_a_failed_pin_waits_and_a_reply_pins_again(world: World) -> None:
    git = FakeGit(world, fails=True)
    await pinning(world, git)
    task_id, job = await start(world, 'question')
    assert job is None
    task = await world.task(task_id)
    assert task.state == 'waiting'
    assert task.question is not None
    assert task.question.startswith("The workspace rules couldn't be pinned: git ls-remote ")
    assert task.question.endswith('. Reply to try again, or cancel.')
    assert 'gh-secret' not in task.question
    assert '***' in task.question
    assert task_status(world, task_id)[-1] == ('waiting', task.question)  # R22
    # an approval is refused: the pin's question names no job (R9)
    _, approval = await answer(world, task_id)
    assert await world.effect(approval) == 'refused'
    # a reply pins again, failing: the task waits again
    reply_id, _ = await world.reply(task_id, 'Try again.')
    assert (await message(world, reply_id)).taken_at is not None
    assert (await world.task(task_id)).state == 'waiting'
    # and once the pin works, the first job as R7 starts it, without the router
    git.fails = False
    calls = len(world.router.calls())
    reply_id, _ = await world.reply(task_id, 'Again.')
    [first] = await world.jobs(task_id)
    assert (first.template, (await message(world, reply_id)).job_id) == ('answer', first.id)
    spec = c.ClaudeJob.model_validate(first.spec)
    assert spec.workspace == c.Workspace(commit=SHA, path='rules/shared.md')
    # rendered from the task's prompt alone (R8, D29): `answer` takes the newest prompt or reply, not "Again."
    assert spec.prompt.strip() == 'Count the specs.'
    assert len(world.router.calls()) == calls
    assert len(git.calls) == 3
    assert (await world.task(task_id)).stint_started_at is None  # R8's re-pin starts no stint (R41)


async def test_pin_master_fails_cleanly() -> None:
    async def raising(args: Sequence[str], **kw: Any) -> CmdResult:
        raise OSError('no git with gh-secret')

    with pytest.raises(PinError, match=r'git ls-remote failed: OSError\(.no git with \*\*\*') as raised:
        await pin_master(raising, 'gh-secret', '/h', '/p')
    assert 'gh-secret' not in str(raised.value)

    async def empty(args: Sequence[str], **kw: Any) -> CmdResult:
        return CmdResult(0, '', '')

    with pytest.raises(PinError, match='gave no commit for refs/heads/master'):
        await pin_master(empty, 'gh-secret', '/h', '/p')


def test_the_configuration(tmp_path: Path) -> None:
    """R1, R40: FACTORY_ENV_FILE is required, FACTORY_WORKSPACE_RULES a relative path, the defaults as R1 names."""
    base = {
        'DATABASE_URL': 'postgresql://x',
        'AMQP_URL': 'amqp://admin:x@x/',
        'FACTORY_ENV_FILE': str(tmp_path / 'env'),
    }
    config = Config.from_env(base)
    assert (config.workspace_rules, config.linear_keys, config.router_timeout_s, config.sweep_s) == (
        None,
        ('GAM',),
        60.0,
        30.0,
    )
    assert str(config.playbooks_dir) == '/home/richter/factory/playbooks'
    other = Config.from_env(base | {'FACTORY_LINEAR_KEYS': 'GAM, OPS', 'FACTORY_WORKSPACE_RULES': 'rules/a.md'})
    assert (other.linear_keys, other.workspace_rules) == (('GAM', 'OPS'), 'rules/a.md')
    with pytest.raises(SystemExit, match='FACTORY_ENV_FILE'):
        Config.from_env({k: v for k, v in base.items() if k != 'FACTORY_ENV_FILE'})
    for bad in ('/etc/passwd', '../x.md', '-x'):
        with pytest.raises(SystemExit, match='FACTORY_WORKSPACE_RULES'):
            Config.from_env(base | {'FACTORY_WORKSPACE_RULES': bad})


def test_only_the_two_credentials_are_read_and_neither_logged(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    env = tmp_path / '.env.docker'
    env.write_text('GITHUB_TOKEN=gh-1\nGITLAB_TOKEN=gl-2\nCLAUDE_CODE_OAUTH_TOKEN=oa-3\nX_BEARER_TOKEN=x-4\n')
    base = {'DATABASE_URL': 'postgresql://x', 'AMQP_URL': 'amqp://admin:x@x/', 'FACTORY_ENV_FILE': str(env)}
    caplog.set_level(logging.DEBUG)
    assert credentials(Config.from_env(base)) == {'CLAUDE_CODE_OAUTH_TOKEN': 'oa-3'}
    pinned = Config.from_env(base | {'FACTORY_WORKSPACE_RULES': 'rules/a.md'})
    assert credentials(pinned) == {'CLAUDE_CODE_OAUTH_TOKEN': 'oa-3', 'GITHUB_TOKEN': 'gh-1'}
    env.write_text('GITLAB_TOKEN=gl-2\nCLAUDE_CODE_OAUTH_TOKEN=oa-3\n')
    with pytest.raises(SystemExit, match='has no GITHUB_TOKEN'):
        credentials(pinned)
    env.write_text('GITHUB_TOKEN=gh-1\n')
    with pytest.raises(SystemExit, match='has no CLAUDE_CODE_OAUTH_TOKEN'):
        credentials(Config.from_env(base))
    for secret in ('gh-1', 'gl-2', 'oa-3', 'x-4'):
        assert secret not in caplog.text


async def test_a_playbook_that_fails_its_checks_stops_the_start(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """R1: the playbooks are checked before anything else, the database included; R42: a failed start writes no ready
    file."""
    ready = tmp_path / 'ready'
    monkeypatch.setattr(orchestrator_main, 'READY_FILE', ready)
    bad = tmp_path / 'playbooks' / 'broken'
    bad.mkdir(parents=True)
    (bad / 'playbook.md').write_text('no front matter\n')
    env = {
        'DATABASE_URL': 'postgresql://nowhere',
        'AMQP_URL': 'amqp://admin:x@nowhere/',
        'FACTORY_ENV_FILE': str(tmp_path / 'env'),
        'FACTORY_PLAYBOOKS_DIR': str(tmp_path / 'playbooks'),
    }
    with pytest.raises(SystemExit, match=r'a playbook fails its checks: .*broken/playbook\.md'):
        await run(env)
    (bad / 'playbook.md').unlink()
    bad.rmdir()
    with pytest.raises(SystemExit, match=r'has no CLAUDE_CODE_OAUTH_TOKEN|cannot be read'):
        await run(env)
    assert not ready.exists()


async def test_the_ready_file_once_the_consumers_run(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """R42, R1, k8s D29: the start runs (the in-memory store, a broker connection that answers), and the file exists
    once the consumers run, before the decisions due."""
    ready = tmp_path / 'ready'
    monkeypatch.setattr(orchestrator_main, 'READY_FILE', ready)
    seen: dict[str, bool] = {}

    async def connect(url: str) -> MemoryStore:
        return MemoryStore()

    async def connect_robust(url: str, **_: Any) -> MagicMock:
        return MagicMock(is_closed=False)

    async def setup(self: AmqpPublisher) -> None:
        pass

    async def consume(self: AmqpPublisher, orchestrator: Orchestrator) -> None:
        seen['consume'] = ready.exists()

    async def take_due(self: Orchestrator) -> None:
        seen['take_due'] = ready.exists()
        raise RuntimeError('the test ends the run here')

    monkeypatch.setattr(PgStore, 'connect', connect)
    monkeypatch.setattr(aio_pika, 'connect_robust', connect_robust)
    monkeypatch.setattr(AmqpPublisher, 'setup', setup)
    monkeypatch.setattr(AmqpPublisher, 'consume', consume)
    monkeypatch.setattr(Orchestrator, 'take_due', take_due)
    env_file = tmp_path / '.env.docker'
    env_file.write_text('CLAUDE_CODE_OAUTH_TOKEN=oa-1\n')
    no_claude = tmp_path / 'bin'  # `claude --version` can't run: the version is `unknown` (R26)
    no_claude.mkdir()
    env = {
        'DATABASE_URL': 'postgresql://nowhere',
        'AMQP_URL': 'amqp://admin:x@nowhere/',
        'FACTORY_ENV_FILE': str(env_file),
        'FACTORY_PLAYBOOKS_DIR': str(PLAYBOOKS),
        'PATH': str(no_claude),
    }
    with pytest.raises(RuntimeError, match='ends the run here'):
        await run(env)
    assert seen == {'consume': False, 'take_due': True}


# --- A13: the first job of each of M3's playbooks (playbooks R7 to R9) ---


@pytest.mark.parametrize(
    ('playbook', 'template', 'phase'),
    [
        ('question', 'answer', 'answer'),
        ('test-flow', 'count', 'count'),
        ('test-guards', 'step', 'step'),
        ('software-change', 'shape', 'shape'),
    ],
)
async def test_the_first_job_of_each_playbook(world: World, playbook: str, template: str, phase: str) -> None:
    task_id, job = await start(world, playbook, 'Make srt session pull fail cleanly.')
    spec = c.ClaudeJob.model_validate(job.spec)
    model = world.orch.playbooks[playbook].templates[template].front.model
    assert (job.template, spec.model, spec.session.mode, spec.attempt) == (template, model, 'new', 1)
    assert (await world.task(task_id)).phase == phase
    assert spec.result_schema == world.orch.playbooks[playbook].templates[template].schema
    assert world.router.calls() == []  # the first job is code (D12, D21)


async def test_the_first_job_of_the_job_playbook_is_the_tasks_template(world: World) -> None:
    task_id, job = await world.submit()  # M2's template, through `job` (playbooks R4, R12)
    spec = c.ClaudeJob.model_validate(job.spec)
    assert (job.template, spec.model, spec.prompt) == ('job', 'haiku', 'Read note.txt and report the code word.')
    assert (await world.task(task_id)).phase == 'job'


async def test_a_first_job_that_doesnt_render_waits(world: World) -> None:
    """R7: its question, which a reply hands to the router."""
    task = task_row(world.clock(), playbook='job', template=None)  # `job` runs the task's template: there is none
    async with world.store.transaction() as tx:
        await tx.insert_task(task)
        await tx.insert_message(message_row(task.id, world.clock(), text='hi'))
    await world.created(task.id)
    waiting = await world.task(task.id)
    assert waiting.state == 'waiting'
    assert waiting.question == (
        "The first job of playbook job couldn't be rendered: playbook job runs the task template, and the task "
        'carries none.'
    )
    assert task_status(world, task.id)[-1] == ('waiting', waiting.question)  # R22, R7
    assert await world.jobs(task.id) == []
    world.router.decide({'action': 'fail', 'reason': 'no template'})
    await world.reply(task.id, 'Then fail.')
    assert (await world.task(task.id)).state == 'failed'
    assert world.router.inputs()[-1]['history'] == []


@pytest.mark.parametrize('url', ['amqp://nouser/', 'amqp://factory-worker:x@rabbitmq/'])
def test_another_broker_user_is_refused_at_the_start(url: str) -> None:
    """Contracts R4a: the broker would refuse every status event's `user_id`, and followers would see none."""
    env = {'DATABASE_URL': 'postgresql://x', 'AMQP_URL': url, 'FACTORY_ENV_FILE': '/x'}
    with pytest.raises(SystemExit, match='AMQP_URL must name the user admin'):
        Config.from_env(env)


async def test_every_status_event_carries_the_orchestrators_stamp() -> None:
    """Contracts R4a: without it the API and the workers drop the event."""
    publisher = AmqpPublisher.__new__(AmqpPublisher)
    publisher._events = MagicMock(publish=AsyncMock())
    event = c.TaskStatus(task_id=uuid4(), seq=0, sent_at=datetime.now(UTC), state='cancelled')
    await publisher.publish_event(event, c.task_status_key(event.task_id))
    message = publisher._events.publish.call_args.args[0]
    assert message.user_id == c.ORCHESTRATOR_USER
