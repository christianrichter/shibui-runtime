"""The orchestrator (docs/specs/orchestrator.md A1 to A5, as M3 changes their requirements): every unit with the
in-memory store, a fake publisher and fake deliveries, and the router's call through a stub `claude` that answers by
the `job` playbook's prose unless a test sets its answers; the broker's wiring with aio-pika's robust channel over a
mocked one. M3's own tests (A7 to A13) are in test_factory_orchestrator_m3.py."""

from __future__ import annotations

import gc
import json
import logging
import weakref
from datetime import timedelta
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock
from unittest.mock import MagicMock
from uuid import UUID
from uuid import uuid4

import aiormq
import asyncpg
import pytest
from aio_pika.robust_channel import RobustChannel
from aio_pika.tools import CallbackCollection
from asyncpg.exceptions._base import DataError as ClientDataError

from shibui_runtime.factory import contracts as c
from shibui_runtime.factory.orchestrator.core import default_db_failure
from shibui_runtime.factory.orchestrator.core import invalid_spec_question
from shibui_runtime.factory.orchestrator.main import AmqpPublisher
from shibui_runtime.factory.orchestrator.main import consume
from shibui_runtime.factory.orchestrator.main import watch_connection
from shibui_runtime.factory.store import JobRow
from shibui_runtime.factory.store import StoreUnavailableError
from shibui_runtime.factory.store.postgres import is_db_failure
from tests.factory_rows import I2_JOBS
from tests.factory_rows import I2_OWN
from tests.factory_rows import I2_RECORDED
from tests.factory_rows import TEMPLATE
from tests.factory_rows import i2_rows
from tests.factory_rows import job_row
from tests.factory_rows import message_row
from tests.factory_rows import session_job
from tests.factory_samples import sample
from tests.factory_world import HB
from tests.factory_world import LEASE
from tests.factory_world import ROUTER
from tests.factory_world import World


@pytest.fixture
async def world(tmp_path: Path) -> World:
    w = World(tmp_path)
    await w.start()
    return w


# --- A1: the commands for each task state (R7 to R10a) ---


async def test_task_created_starts_the_templates_job(world: World) -> None:
    task_id = await world.new_task()
    command = c.TaskCreated(**world.cmd(task_id))
    log = await world.command(command)
    [job] = await world.jobs(task_id)
    assert job.state == 'queued'
    # R2, A4: the commit, the job and its confirm recorded (R20), the events in seq order, the ack
    assert log == ['commit', f'job {str(job.id)[:8]}', 'commit', 'event task_status 0', 'event job_status 1', 'ack']
    assert world.status_events(task_id) == [('task_status', 0, 'running'), ('job_status', 1, 'queued')]
    assert (await world.task(task_id)).status_seq == 2
    assert job.published_at is not None  # R20: the confirm is recorded
    assert (await world.messages(task_id))[0].job_id == job.id
    assert await world.effect(command) == 'applied'
    assert world.publisher.jobs[0].job_id == job.id


async def test_task_created_twice_or_after_a_cancel_is_refused(world: World) -> None:
    task_id, _job = await world.submit()
    again = c.TaskCreated(**world.cmd(task_id))
    await world.command(again)
    assert await world.effect(again) == 'refused'
    assert len(await world.jobs(task_id)) == 1
    assert (await world.messages(task_id))[0].refused is True  # R6a: the prompt shows it

    cancelled = await world.new_task(state='cancelled')
    command = c.TaskCreated(**world.cmd(cancelled))
    log = await world.command(command)
    assert await world.effect(command) == 'refused'
    assert await world.jobs(cancelled) == []
    assert log == ['commit', 'ack']


@pytest.mark.parametrize(
    ('state', 'job_state', 'effect'),
    [
        ('done', 'finished', 'applied'),
        ('failed', 'failed', 'applied'),
        ('waiting', 'finished', 'applied'),
        ('running', 'running', 'refused'),
        ('running', 'queued', 'refused'),
        ('cancelled', 'finished', 'refused'),
        ('done', 'running', 'refused'),  # R10a: a job runs, whatever the task's state says
    ],
)
async def test_a_reply_for_each_task_state(world: World, state: str, job_state: str, effect: str) -> None:
    task_id, job = await world.submit()
    async with world.store.transaction() as tx:
        await tx.update_job(job.id, state=job_state, reported_session_id=job.session_id)
        await tx.update_task(task_id, state=state, question='?' if state == 'waiting' else None)
    world.publisher.events.clear()
    reply = message_row(task_id, world.clock(), kind='reply', text='And now?')
    async with world.store.transaction() as tx:
        await tx.insert_message(reply)
    command = c.UserMessage(**world.cmd(task_id), user_message_id=reply.id)
    await world.command(command)
    assert await world.effect(command) == effect  # A1, R8: the effect in `received`
    message_id = reply.id
    jobs = await world.jobs(task_id)
    async with world.store.transaction() as tx:
        message = await tx.get_message(message_id)
    assert message is not None
    if effect == 'refused':
        assert len(jobs) == 1
        assert message.refused is True  # R6a
        assert world.status_events(task_id) == []
        return
    new = jobs[-1]
    assert (new.state, new.resumes_job_id, new.session_id) == ('queued', job.id, job.session_id)
    spec = c.ClaudeJob.model_validate(new.spec)
    assert spec.session.mode == 'resume'
    assert spec.session.source_session_id == job.session_id
    assert spec.prompt == 'And now?'
    task = await world.task(task_id)
    assert (task.state, task.question, task.ended_at) == ('running', None, None)
    assert message.job_id == new.id
    assert [e[0] for e in world.status_events(task_id)] == ['task_status', 'job_status']


async def test_an_approval_of_a_running_task_is_refused(world: World) -> None:
    """R9 (M3): an approval is a decision's trigger only for a waiting task (A8, A9 in the M3 tests); this one is
    refused, its message marked (R6a), and nothing else changes."""
    task_id, _ = await world.submit()
    message = message_row(task_id, world.clock(), kind='approval', approved=True)
    async with world.store.transaction() as tx:
        await tx.insert_message(message)
    approval = c.Approval(**world.cmd(task_id), user_message_id=message.id, approved=True)
    before = await world.task(task_id)
    log = await world.command(approval)
    assert await world.effect(approval) == 'refused'
    assert (await world.task(task_id)).state == before.state
    assert (await world.messages(task_id))[-1].refused is True
    assert log == ['commit', 'ack']
    assert world.router.calls() == []


@pytest.mark.parametrize(
    ('state', 'job_state'), [('done', 'finished'), ('failed', 'failed'), ('cancelled', 'finished')]
)
async def test_an_approval_of_an_ended_task_is_refused(world: World, state: str, job_state: str) -> None:
    """A1, R9, R6a: an approval to a `done`, `failed` or `cancelled` task is refused, even when the task's newest
    question names a job; its message is marked refused, and nothing else changes."""
    task_id, job = await world.submit()
    question = message_row(
        task_id, world.clock(), kind='question', text='Approve?', source='factory', approves_job_id=job.id
    )
    async with world.store.transaction() as tx:
        await tx.update_job(job.id, state=job_state, ended_at=world.clock(), reported_session_id=job.session_id)
        await tx.update_task(task_id, state=state, ended_at=world.clock())
        await tx.insert_message(question)
    message = message_row(task_id, world.clock(), kind='approval', approved=True)
    async with world.store.transaction() as tx:
        await tx.insert_message(message)
    before, job_before = await world.task(task_id), await world.job(job.id)
    world.publisher.events.clear()
    approval = c.Approval(**world.cmd(task_id), user_message_id=message.id, approved=True)
    log = await world.command(approval)
    assert await world.effect(approval) == 'refused'
    assert (await world.messages(task_id))[-1].refused is True
    assert await world.task(task_id) == before
    assert await world.job(job.id) == job_before
    assert world.status_events(task_id) == []
    assert log == ['commit', 'ack']
    assert world.router.calls() == []


@pytest.mark.parametrize('state', ['waiting', 'done', 'failed'])
async def test_task_created_for_a_task_that_isnt_running_is_refused(world: World, state: str) -> None:
    """A1, R7, R6a: a `task_created` for a task without a job that isn't `running` is refused, its prompt message
    marked refused, and no job starts (a cancelled one: test_task_created_twice_or_after_a_cancel_is_refused)."""
    fields: dict[str, Any] = {'state': state}
    if state == 'waiting':
        fields['question'] = '?'
    else:
        fields['ended_at'] = world.clock()
    task_id = await world.new_task(**fields)
    before = await world.task(task_id)
    command = c.TaskCreated(**world.cmd(task_id))
    log = await world.command(command)
    assert await world.effect(command) == 'refused'
    assert await world.jobs(task_id) == []
    [prompt] = await world.messages(task_id)
    assert (prompt.kind, prompt.refused) == ('prompt', True)
    assert await world.task(task_id) == before
    assert world.publisher.jobs == []
    assert world.status_events(task_id) == []
    assert log == ['commit', 'ack']


async def test_a_cancel_ends_the_task_and_leaves_its_job(world: World) -> None:
    task_id, job = await world.submit()
    await world.result(world.started(job))
    world.publisher.events.clear()
    cancel = c.Cancel(**world.cmd(task_id), reason='not needed')
    await world.command(cancel)
    task = await world.task(task_id)
    assert (task.state, task.ended_at is not None) == ('cancelled', True)
    assert (await world.job(job.id)).state == 'running'
    assert world.status_events(task_id) == [('task_status', 3, 'cancelled')]
    # D4: the job runs to its end, its result is recorded, nothing follows
    await world.result(world.finished(job))
    assert (await world.job(job.id)).state == 'finished'
    assert (await world.task(task_id)).state == 'cancelled'
    # R6a: a refused cancel is only in `received`
    again = c.Cancel(**world.cmd(task_id))
    messages_before = await world.messages(task_id)
    await world.command(again)
    assert await world.effect(again) == 'refused'
    assert await world.messages(task_id) == messages_before


@pytest.mark.parametrize(
    ('state', 'job_state', 'due', 'effect'),
    [
        pytest.param('running', 'queued', False, 'applied', id='running-queued'),
        pytest.param('running', 'running', False, 'applied', id='running-running'),
        pytest.param('running', 'finished', True, 'applied', id='running-due'),
        pytest.param('waiting', 'finished', False, 'applied', id='waiting'),
        pytest.param('done', 'finished', False, 'applied', id='done'),
        pytest.param('failed', 'failed', False, 'applied', id='failed'),
        pytest.param('cancelled', 'finished', False, 'refused', id='cancelled'),
    ],
)
async def test_a_cancel_for_each_task_state(world: World, state: str, job_state: str, due: bool, effect: str) -> None:
    """A1, R10 (store R6): a cancel of a task not yet cancelled makes it `cancelled` and ends it at the cancel's time,
    its question (store R6: only while it waits) and its decision due cleared, with one `TaskStatus` that takes the old
    `status_seq`; its job's row stays as it is and nothing is published. A `done` or `failed` task ends again at the
    cancel: its earlier `ended_at` is replaced (orchestrator R10, api R11, and linear R28's end key, which a new
    `ended_at` lets the chat post again). A cancelled task refuses it: nothing changes, and no message is marked
    (R6a)."""
    task_id, job = await world.submit()
    at = world.clock()
    job_fields: dict[str, Any] = {'state': job_state}
    if job_state != 'queued':
        job_fields |= {'started_at': at, 'worker': 'w1', 'heartbeat_s': HB, 'lease_until': at + LEASE}
    if job_state == 'finished':
        job_fields |= {'ended_at': world.clock(), 'result': {'answer': 'heron'}, 'reported_session_id': job.session_id}
    elif job_state == 'failed':
        job_fields |= {'ended_at': world.clock(), 'failure_reason': 'claude_error', 'failure_detail': 'it broke'}
    task_fields: dict[str, Any] = {'state': state}
    if state == 'waiting':
        task_fields['question'] = '?'
    if state in ('done', 'failed', 'cancelled'):
        task_fields['ended_at'] = world.clock()  # the earlier end
    if due:
        trigger = {'kind': 'result', 'received_id': str(uuid4()), 'job_id': str(job.id), 'attempt': 1}
        task_fields |= {'decision_due_at': world.clock(), 'decision_trigger': trigger}
    async with world.store.transaction() as tx:
        await tx.update_job(job.id, **job_fields)
        await tx.update_task(task_id, **task_fields)
    world.clock.advance(60)
    before, job_before, messages = await world.task(task_id), await world.job(job.id), await world.messages(task_id)
    published = len(world.publisher.jobs)
    world.publisher.events.clear()
    start = world.clock.at
    cancel = c.Cancel(**world.cmd(task_id), reason='not needed')
    log = await world.command(cancel)
    assert await world.effect(cancel) == effect
    assert await world.job(job.id) == job_before  # R10: the job's row stays as it is
    assert len(world.publisher.jobs) == published
    assert await world.messages(task_id) == messages  # the orchestrator marks no message for a cancel (R6a)
    task = await world.task(task_id)
    if effect == 'refused':
        assert task == before
        assert world.status_events(task_id) == []
        assert log == ['commit', 'ack']
        return
    assert (task.state, task.question, task.decision_due_at, task.decision_trigger) == ('cancelled', None, None, None)
    assert task.ended_at is not None
    assert start < task.ended_at <= world.clock.at  # the cancel's time
    if before.ended_at is not None:
        assert before.ended_at < task.ended_at  # orchestrator R10, api R11, linear R28: the earlier end replaced
    assert task.status_seq == before.status_seq + 1
    assert world.status_events(task_id) == [('task_status', before.status_seq, 'cancelled')]


async def test_a_failure_with_the_reason_cancelled_is_taken_like_any_other(world: World) -> None:
    """contracts D7 and R9: the orchestrator takes `cancelled` before any worker sends it (one image runs both)."""
    task_id, job = await world.submit()
    await world.result(world.started(job))
    await world.command(c.Cancel(**world.cmd(task_id)))
    message = world.failed(job, reason='cancelled', cost_usd=0.02)
    log = await world.result(message)
    assert log[-1] == 'ack'
    assert await world.effect(message) == 'applied'
    row = await world.job(job.id)
    assert (row.state, row.failure_reason, row.cost_usd) == ('failed', 'cancelled', 0.02)
    task = await world.task(task_id)
    assert (task.state, task.cost_usd) == ('cancelled', 0.02)


async def test_a_command_for_a_task_without_a_row(world: World) -> None:
    command = c.Cancel(**world.cmd(uuid4()))
    log = await world.command(command)
    assert await world.effect(command) == 'unknown'
    assert log == ['commit', 'ack']


# --- A2: the result messages for each job state (R11 to R18) ---


async def test_started_runs_the_job_with_a_lease(world: World) -> None:
    task_id, job = await world.submit()
    world.publisher.events.clear()
    started = world.started(job)
    await world.result(started)
    row = await world.job(job.id)
    assert (row.state, row.worker, row.claude_version, row.heartbeat_s) == ('running', 'w1', '2.1.316', HB)
    assert row.lease_until == row.started_at + LEASE  # type: ignore[operator]
    assert world.status_events(task_id) == [('job_status', 2, 'running')]
    await world.result(world.heartbeat(job))
    renewed = await world.job(job.id)
    assert renewed.lease_until is not None
    assert renewed.lease_until > row.lease_until  # type: ignore[operator]
    assert renewed.last_heartbeat_at is not None


async def test_finished_and_failed_end_the_job_and_the_task(world: World) -> None:
    task_id, job = await world.submit()
    await world.result(world.started(job))
    await world.result(world.finished(job, cost=0.25))
    row = await world.job(job.id)
    assert (row.state, row.result, row.reported_session_id, row.cost_usd) == (
        'finished',
        {'answer': 'heron'},
        job.session_id,
        0.25,
    )
    assert (row.num_turns, row.duration_s, row.artifact_keys, row.warnings) == (
        3,
        4.2,
        ['artifacts/x/y/result.json'],
        ['w'],
    )
    assert row.session_cost_usd == 0.25  # R18: a new session's own cost is its total, as before
    task = await world.task(task_id)
    assert (task.state, task.cost_usd) == ('done', pytest.approx(0.25 + ROUTER))  # the router's `complete`
    assert [e[2] for e in world.status_events(task_id)][-2:] == ['finished', 'done']

    other, job2 = await world.submit()
    await world.result(world.started(job2))
    await world.result(world.failed(job2, reason='setup', session=False, cost_usd=None))
    row2 = await world.job(job2.id)
    assert (row2.state, row2.failure_reason, row2.failure_detail, row2.reported_session_id) == (
        'failed',
        'setup',
        'it broke',
        None,
    )
    assert (row2.cost_usd, row2.session_cost_usd) == (None, None)  # R18: no cost, neither changes
    assert (await world.task(other)).state == 'failed'


async def test_messages_that_change_nothing(world: World) -> None:
    task_id, job = await world.submit()
    await world.result(world.started(job))
    stale = world.heartbeat(job).model_copy(update={'attempt': 2})
    await world.result(stale)
    assert await world.effect(stale) == 'stale_attempt'  # R11
    await world.result(world.finished(job))
    late = world.heartbeat(job)
    await world.result(late)
    assert await world.effect(late) == 'after_end'  # R14
    unknown = c.JobHeartbeat(message_id=uuid4(), job_id=uuid4(), task_id=task_id, attempt=1, sent_at=world.clock())
    await world.result(unknown)
    assert await world.effect(unknown) == 'unknown'  # R6
    again = world.finished(job)
    await world.result(again)
    assert await world.effect(again) == 'after_end'  # R17: no second run


@pytest.mark.parametrize('end', ['finished', 'failed'])
async def test_a_final_message_of_a_queued_job_and_a_started_after_it(world: World, end: str) -> None:
    """A2, R15, R16: a `finished` or `failed` of a job that is still `queued` ends it, its start never recorded; a
    first `started` after that came late (R12): `after_end`, no `JobStatus`, and the job as it was but for the time of
    its attempt's last message (R14)."""
    task_id, job = await world.submit()
    final = world.finished(job) if end == 'finished' else world.failed(job)
    await world.result(final)
    assert await world.effect(final) == 'applied'
    before = await world.job(job.id)
    assert (before.state, before.started_at, before.worker, before.ended_at is not None) == (end, None, None, True)
    if end == 'finished':
        assert before.result == {'answer': 'heron'}
    else:
        assert (before.failure_reason, before.failure_detail) == ('claude_error', 'it broke')
    assert before.last_message_at is not None
    world.publisher.events.clear()
    published = len(world.publisher.jobs)
    world.clock.advance(1)
    started = world.started(job)
    await world.result(started)
    assert await world.effect(started) == 'after_end'
    assert world.status_events(task_id) == []
    assert len(world.publisher.jobs) == published
    after = await world.job(job.id)
    assert after.model_copy(update={'last_message_at': None}) == before.model_copy(update={'last_message_at': None})
    assert after.last_message_at is not None
    assert after.last_message_at > before.last_message_at


async def test_a_repeat_by_id_changes_nothing(world: World) -> None:
    """R4, contracts R10: a message takes effect once; a repeat of its ID changes nothing and is acknowledged."""
    task_id, job = await world.submit()
    started = world.started(job)
    await world.result(started)
    before = await world.job(job.id)
    log = await world.result(started)
    assert log == ['commit', 'ack']  # R4
    assert await world.job(job.id) == before
    repeat = c.TaskCreated(**world.cmd(task_id))
    await world.command(repeat)
    await world.command(repeat)
    assert await world.effect(repeat) == 'refused'


async def test_a_late_result_of_a_lost_job(world: World) -> None:
    task_id, job = await world.submit()
    await world.result(world.started(job))
    world.clock.advance(LEASE.total_seconds() + 1)
    await world.orch.tick()  # `job` doesn't retry (playbooks R12): the router has the loss, and fails the task
    assert (await world.job(job.id)).state == 'lost'
    assert (await world.task(task_id)).state == 'failed'
    # the newest job: its late `finished` is taken; a failed task is only recorded (R15)
    await world.result(world.finished(job))
    assert (await world.job(job.id)).state == 'finished'
    assert (await world.task(task_id)).state == 'failed'


async def test_a_late_result_of_a_lost_job_after_the_router_asked(world: World) -> None:
    """R15: a lost job's late result, after the router asked about the loss, is the trigger of a decision (D5)."""
    task_id, job = await world.submit()
    await world.result(world.started(job))
    world.router.decide({'action': 'ask_user', 'reason': 'the job was lost', 'question': 'Lost. Again?'})
    world.clock.advance(LEASE.total_seconds() + 1)
    await world.orch.tick()
    assert (await world.task(task_id)).state == 'waiting'
    await world.result(world.finished(job))  # the stub's rule: finished, so complete
    assert (await world.task(task_id)).state == 'done'
    assert [i['trigger']['kind'] for i in world.router.inputs()] == ['lost', 'finished']


async def test_a_late_result_of_a_lost_job_that_is_not_the_newest(world: World) -> None:
    task_id, job = await world.submit()
    await world.result(world.started(job, worker='w1'))
    world.clock.advance(LEASE.total_seconds() + 1)
    await world.orch.tick()
    _, _log = await world.reply(task_id)  # no session reported: a new one (D10)
    second = (await world.jobs(task_id))[-1]
    assert c.ClaudeJob.model_validate(second.spec).session.mode == 'new'
    before = (await world.task(task_id)).updated_at
    world.clock.advance(5)
    await world.result(world.failed(job, reason='claude_error', cost_usd=0.2))
    assert (await world.job(job.id)).state == 'failed'
    task = await world.task(task_id)
    assert task.state == 'running'  # D5: a reply started another job meanwhile
    assert task.cost_usd == pytest.approx(0.2 + 2 * ROUTER)  # R18: the job's, and the router's two calls
    assert task.updated_at > before  # a cost alone is a change (store R6)


async def test_a_job_started_twice_waits_for_both_runs(world: World) -> None:
    task_id, job = await world.submit()
    await world.result(world.started(job, worker='w1'))
    second = world.started(job, worker='w2')
    await world.result(second)
    task = await world.task(task_id)
    assert task.state == 'waiting'
    assert task.question is not None
    assert task.question.startswith(f'Job {str(job.id)[:8]} attempt 1 was started twice, by w1 and w2')
    assert '5 × 60 s' in task.question
    # R13's last sentence: how to see on the cluster whether a run still goes
    assert task.question.endswith(
        "`kubectl --context microk8s -n factory get pod <worker>` shows whether it still runs (a worker's name is its "
        "pod's name, k8s D11)."
    )
    assert (await world.messages(task_id))[-1].kind == 'question'
    assert (await world.job(job.id)).second_worker == 'w2'
    # the first run ends: the task stays waiting, and a reply is refused while the second run goes (R8, R13)
    await world.result(world.finished(job, cost=0.1))
    assert (await world.task(task_id)).state == 'waiting'
    message_id, _ = await world.reply(task_id)
    async with world.store.transaction() as tx:
        assert (await tx.get_message(message_id)).refused is True  # type: ignore[union-attr]
    # the second run's final message: the question changes, its cost counts (R17, R18)
    final = world.failed(job, cost_usd=0.2)
    await world.result(final)
    assert await world.effect(final) == 'applied'
    task = await world.task(task_id)
    assert task.question == f'Both runs of job {str(job.id)[:8]} have ended. Reply, or cancel the task.'  # R17 (M3)
    assert task.cost_usd == pytest.approx(0.3)
    row = await world.job(job.id)
    assert (row.second_run_ended, row.cost_usd, row.state) == (True, pytest.approx(0.3), 'finished')
    # a third final message changes nothing; a reply now resumes
    third = world.finished(job)
    await world.result(third)
    assert await world.effect(third) == 'after_end'
    await world.reply(task_id)
    assert (await world.jobs(task_id))[-1].resumes_job_id == job.id


async def test_a_second_run_without_a_final_message_ends_after_five_heartbeats(world: World) -> None:
    task_id, job = await world.submit()
    await world.result(world.started(job, worker='w1'))
    await world.result(world.finished(job))
    await world.result(world.started(job, worker='w2'))  # after the job ended
    assert (await world.task(task_id)).state == 'waiting'
    world.clock.advance(LEASE.total_seconds() - 10)
    await world.orch.tick()
    assert (await world.job(job.id)).second_run_ended is False
    world.clock.advance(20)
    await world.orch.tick()  # R19b
    assert (await world.job(job.id)).second_run_ended is True
    task = await world.task(task_id)
    assert task.question is not None
    assert task.question.startswith('Both runs')
    asked = len(await world.messages(task_id))
    # R17 after R19b: only the cost, no question, no TaskStatus; without a cost, after_end
    world.publisher.events.clear()
    before = (await world.task(task_id)).updated_at
    world.clock.advance(5)
    late = world.finished(job, cost=0.5)
    await world.result(late)
    assert await world.effect(late) == 'applied'
    assert (await world.task(task_id)).cost_usd == pytest.approx(0.51 + ROUTER)  # the first run's `complete`
    assert (await world.task(task_id)).updated_at > before  # a cost alone is a change (store R6)
    assert world.status_events(task_id) == []
    assert len(await world.messages(task_id)) == asked
    nothing = world.failed(job, cost_usd=None)
    await world.result(nothing)
    assert await world.effect(nothing) == 'after_end'


async def test_a_second_run_without_cost_after_r19b_is_after_end(world: World) -> None:
    _task_id, job = await world.submit()
    await world.result(world.started(job, worker='w1'))
    await world.result(world.finished(job))
    await world.result(world.started(job, worker='w2'))
    world.clock.advance(LEASE.total_seconds() + 1)
    await world.orch.tick()
    final = world.failed(job, cost_usd=None)
    await world.result(final)
    assert await world.effect(final) == 'after_end'


# --- A2: a job's own cost (R17, R18, D30) ---

CORE_LOG = 'shibui_runtime.factory.orchestrator.core'


async def run(world: World, job: JobRow, cost: float | None, *, end: str = 'finished', **kw: Any) -> None:
    """The job's `started` and its final message, which reports `cost` as Claude Code's total."""
    await world.result(world.started(job))
    if end == 'finished':
        await world.result(world.finished(job, cost=cost, result=sample(job.template or ''), **kw))
    else:
        await world.result(world.failed(job, cost_usd=cost, **kw))


async def resumed(world: World, task_id: UUID, text: str = 'And now?') -> JobRow:
    """A reply, and the job the `job` playbook starts for it, which resumes the newest reported session."""
    await world.reply(task_id, text)
    job = (await world.jobs(task_id))[-1]
    assert c.ClaudeJob.model_validate(job.spec).session.mode == 'resume'
    return job


async def own_costs(world: World, task_id: UUID) -> list[tuple[float | None, float | None]]:
    """Each job's (reported total, own cost), oldest first; and R18: the task's cost is the sum of its jobs' own costs
    and its router calls'."""
    jobs = await world.jobs(task_id)
    async with world.store.transaction() as tx:
        calls = sum(d.cost_usd or 0.0 for d in await tx.decisions_of_task(task_id))
    own = sum(j.cost_usd or 0.0 for j in jobs)
    assert (await world.task(task_id)).cost_usd == pytest.approx(own + calls)
    return [(j.session_cost_usd, j.cost_usd) for j in jobs]


async def insert_jobs(world: World, *rows: JobRow) -> None:
    async with world.store.transaction() as tx:
        for row in rows:
            await tx.insert_job(row)


async def test_a_resume_costs_its_total_less_the_newest_report_of_its_session(world: World) -> None:
    """R18: a new session costs its total; each resume its total less the newest total reported for its session."""
    task_id, job = await world.submit()
    await run(world, job, 1.0)
    await run(world, await resumed(world, task_id), 1.6)
    await run(world, await resumed(world, task_id), 2.5)
    assert await own_costs(world, task_id) == [(1.0, 1.0), (1.6, pytest.approx(0.6)), (2.5, pytest.approx(0.9))]


async def test_a_resume_based_on_another_templates_report(world: World) -> None:
    """R18, D30: implement 2 resumes plan's session, which implement 1 wrote to last: its base is implement 1's total,
    not plan's, whatever the template."""
    task_id = await world.new_task(playbook='software-change', template=None)
    s = uuid4()
    plan = session_job(task_id, world.clock(), 'new', s, template='plan')
    first = session_job(task_id, world.clock(), 'resume', s, s, template='implement', resumes_job_id=plan.id)
    second = session_job(task_id, world.clock(), 'resume', s, s, template='implement', resumes_job_id=plan.id)
    await insert_jobs(world, plan, first, second)
    for job, cost in ((plan, 1.76), (first, 5.09), (second, 5.64)):
        await run(world, job, cost)
    assert await own_costs(world, task_id) == [
        (1.76, 1.76),
        (5.09, pytest.approx(5.09 - 1.76)),
        (5.64, pytest.approx(5.64 - 5.09)),
    ]


async def test_a_fork_costs_its_total_less_the_newest_report_of_its_source_session(world: World) -> None:
    """R18, D30: software-change's `ask` forks shape 1's session; its base is the newest total reported for that
    session: shape 1's while it is the newest reporter, shape 2's once shape 2 resumed it (not the source job's)."""
    task_id = await world.new_task(playbook='software-change', template=None)
    await world.created(task_id)
    shape = (await world.jobs(task_id))[-1]
    question = {'question': 'Why that order?'}
    ask = {'action': 'start_job', 'reason': 'rule 9', 'template': 'ask', 'params': question}
    world.router.decide(
        {**ask, 'source_job': str(shape.id)},
        {'action': 'start_job', 'reason': 'rule 2', 'template': 'shape'},
        {**ask, 'source_job': str(shape.id)},
    )
    await run(world, shape, 0.7)
    first_ask = (await world.jobs(task_id))[-1]
    assert c.ClaudeJob.model_validate(first_ask.spec).session.mode == 'fork'
    await run(world, first_ask, 0.9)
    second_shape = (await world.jobs(task_id))[-1]
    assert c.ClaudeJob.model_validate(second_shape.spec).session.source_session_id == shape.session_id
    await run(world, second_shape, 1.1)
    second_ask = (await world.jobs(task_id))[-1]
    assert (second_ask.template, second_ask.resumes_job_id) == ('ask', shape.id)
    await run(world, second_ask, 1.5)
    assert await own_costs(world, task_id) == [
        (0.7, 0.7),
        (0.9, pytest.approx(0.2)),  # shape 1's total
        (1.1, pytest.approx(0.4)),  # shape 1's total: the fork reported its copy
        (1.5, pytest.approx(0.4)),  # shape 2's total, the newest upload of shape 1's session
    ]


@pytest.mark.parametrize('end', ['failed', 'finished'])
async def test_a_reporter_without_a_cost_is_passed_over(world: World, end: str) -> None:
    """R18: a `failed`, or from contracts D10 a `finished`, with its session and no cost changes neither cost, the
    task's cost stays its jobs' own costs and its router calls', and the next resume's base passes over it, so its
    spend counts as the next job's own."""
    task_id, job = await world.submit()
    await run(world, job, 1.0)
    await run(world, await resumed(world, task_id), None, end=end)
    await run(world, await resumed(world, task_id, 'Again.'), 1.8)
    assert await own_costs(world, task_id) == [(1.0, 1.0), (None, None), (1.8, pytest.approx(0.8))]


async def test_a_resume_after_a_failure_with_its_upload(world: World) -> None:
    """R18: a `failed` with its session and its total is the next resume's base, like a `finished`."""
    task_id, job = await world.submit()
    await run(world, job, 1.0)
    await run(world, await resumed(world, task_id), 1.4, end='failed')
    await run(world, await resumed(world, task_id, 'Again.'), 2.0)
    assert await own_costs(world, task_id) == [(1.0, 1.0), (1.4, pytest.approx(0.4)), (2.0, pytest.approx(0.6))]


async def test_without_a_base_the_whole_total_counts_and_a_warning_names_the_job(
    world: World, caplog: pytest.LogCaptureFixture
) -> None:
    """R18: a resume whose session no earlier job of the task reported with a total: its base is 0, with a warning."""
    task_id = await world.new_task()
    s = uuid4()
    job = session_job(task_id, world.clock(), 'resume', s, s, template='job')
    await insert_jobs(world, job)
    with caplog.at_level(logging.WARNING, logger=CORE_LOG):
        await run(world, job, 0.7)
    assert await own_costs(world, task_id) == [(0.7, 0.7)]
    assert [r.message for r in caplog.records if r.name == CORE_LOG and str(job.id) in r.message]


@pytest.mark.parametrize('first', [0.7, None])
async def test_a_job_without_a_base_started_twice_warns_once(
    world: World, caplog: pytest.LogCaptureFixture, first: float | None
) -> None:
    """R17, R18: the second run's base is computed again, and warns only when the first run's didn't, that is when the
    first final message carried no cost (review round 1)."""
    task_id = await world.new_task()
    s = uuid4()
    job = session_job(task_id, world.clock(), 'resume', s, s, template='job')
    await insert_jobs(world, job)
    with caplog.at_level(logging.WARNING, logger=CORE_LOG):
        await world.result(world.started(job, worker='w1'))
        await world.result(world.started(job, worker='w2'))
        if first is None:
            await world.result(world.failed(job, cost_usd=None))
        else:
            await world.result(world.finished(job, cost=first))
        second = world.failed(job, cost_usd=0.9)
        await world.result(second)
    assert await world.effect(second) == 'applied'
    expected = (0.7, pytest.approx(0.7 + 0.9)) if first is not None else (0.9, pytest.approx(0.9))
    assert await own_costs(world, task_id) == [expected]
    warnings = [r for r in caplog.records if r.name == CORE_LOG and 'its whole total' in r.message]
    assert len(warnings) == 1
    assert str(job.id) in warnings[0].message


async def test_the_resume_retry_of_a_lost_fork_takes_the_forks_base(
    world: World, caplog: pytest.LogCaptureFixture
) -> None:
    """R18, R29: attempt 2 of a fork resumes the copy nobody reported; its base is the fork's own, the newest total
    reported for the session the job it names (`resumes_job_id`) reported."""
    task_id = await world.new_task()
    s, copy = uuid4(), uuid4()
    done = {'state': 'finished', 'reported_session_id': s}
    source = session_job(task_id, world.clock(), 'new', s, template='job', session_cost_usd=1.0, cost_usd=1.0, **done)
    later = session_job(
        task_id, world.clock(), 'resume', s, s, template='job', session_cost_usd=1.4, cost_usd=0.4, **done
    )
    retry = session_job(
        task_id, world.clock(), 'resume', copy, copy, template='job', attempt=2, resumes_job_id=source.id
    )
    await insert_jobs(world, source, later, retry)
    with caplog.at_level(logging.WARNING, logger=CORE_LOG):
        await run(world, retry, 1.9)
    row = await world.job(retry.id)
    assert (row.session_cost_usd, row.cost_usd) == (1.9, pytest.approx(0.5))
    assert not [r for r in caplog.records if r.name == CORE_LOG and 'its whole total' in r.message]


async def test_the_resume_retry_of_a_fork_whose_source_has_no_total(
    world: World, caplog: pytest.LogCaptureFixture
) -> None:
    """R18, R29 (review round 2): the fork's source failed without a cost, and reported a session other than the one
    it writes to. The retry reads only the session the source reported, the one the fork continued (playbooks R9: a
    fork's source is the session its source job reported), and its base is that session's newest total."""
    task_id = await world.new_task()
    own, reported, copy = uuid4(), uuid4(), uuid4()
    source = session_job(
        task_id, world.clock(), 'new', own, template='job', state='failed', reported_session_id=reported,
        failure_reason='claude_error',
    )  # fmt: skip
    resumed = session_job(
        task_id, world.clock(), 'resume', reported, reported, template='job', resumes_job_id=source.id,
        state='finished', reported_session_id=reported, session_cost_usd=0.6, cost_usd=0.6,
    )  # fmt: skip
    retry = session_job(
        task_id, world.clock(), 'resume', copy, copy, template='job', attempt=2, resumes_job_id=source.id
    )
    await insert_jobs(world, source, resumed, retry)
    with caplog.at_level(logging.WARNING, logger=CORE_LOG):
        await run(world, retry, 0.75)
    row = await world.job(retry.id)
    assert (row.session_cost_usd, row.cost_usd) == (0.75, pytest.approx(0.15))
    # the base came from the session the source reported, not from the warning's 0 (review round 3)
    assert not [r for r in caplog.records if r.name == CORE_LOG and 'its whole total' in r.message]


async def test_the_resume_retry_of_a_new_session_costs_its_total_without_a_warning(
    world: World, caplog: pytest.LogCaptureFixture
) -> None:
    """R18, R29: shape 1 wrote a new session and was lost; attempt 2 resumes it, nobody reported it: base 0, by rule,
    so no warning."""
    task_id = await world.new_task(playbook='software-change', template=None)
    await world.created(task_id)
    shape = (await world.jobs(task_id))[-1]
    assert c.ClaudeJob.model_validate(shape.spec).session.mode == 'new'
    await world.result(world.started(shape))
    world.clock.advance(LEASE.total_seconds() + 1)
    await world.orch.tick()  # lost; shape's `retry: resume`
    retried = await world.job(shape.id)
    assert (retried.attempt, c.ClaudeJob.model_validate(retried.spec).session.mode) == (2, 'resume')
    with caplog.at_level(logging.WARNING, logger=CORE_LOG):
        await run(world, retried, 0.8)
    assert await own_costs(world, task_id) == [(0.8, 0.8)]
    assert not [r for r in caplog.records if r.name == CORE_LOG and 'its whole total' in r.message]


async def test_the_base_reads_a_source_in_each_form_0003_takes(world: World) -> None:
    """R18, store D8 (review round 4): a source in the forms 0003 takes (the store's session_cases and
    test_0003_bases_of_a_source_in_another_form) names the same session to session_base, so the bases are the same: a
    hyphenless resume 0.4, a braced fork in capitals 0.2."""
    task_id = await world.new_task()
    s, copy = uuid4(), uuid4()

    def written(job: JobRow, source: str) -> JobRow:
        return job.model_copy(
            update={'spec': {**job.spec, 'session': {**job.spec['session'], 'source_session_id': source}}}
        )

    reporter = session_job(task_id, world.clock(), 'new', s, template='job')
    hyphenless = written(session_job(task_id, world.clock(), 'resume', s, s, template='job'), s.hex)
    braced = written(session_job(task_id, world.clock(), 'fork', copy, s, template='job'), '{' + str(s).upper() + '}')
    await insert_jobs(world, reporter, hyphenless, braced)
    for job, cost in ((reporter, 1.0), (hyphenless, 1.4), (braced, 1.6)):
        await run(world, job, cost)
    assert await own_costs(world, task_id) == [(1.0, 1.0), (1.4, pytest.approx(0.4)), (1.6, pytest.approx(0.2))]


async def test_a_base_above_the_total_is_clamped_to_zero(world: World) -> None:
    """R18, D30: after a failed session upload the next resume restores an older copy, whose total starts below the
    base: its own cost is 0, not negative, and the task's cost doesn't fall."""
    task_id, job = await world.submit()
    await run(world, job, 1.0)
    before = (await world.task(task_id)).cost_usd
    await run(world, await resumed(world, task_id), 0.7)
    assert await own_costs(world, task_id) == [(1.0, 1.0), (0.7, 0.0)]
    assert (await world.task(task_id)).cost_usd >= before


async def started_twice(world: World) -> tuple[UUID, JobRow]:
    """A resume of a first job's session (total 1.0), started twice (R13)."""
    task_id, job = await world.submit()
    await run(world, job, 1.0)
    second = await resumed(world, task_id)
    await world.result(world.started(second, worker='w1'))
    await world.result(world.started(second, worker='w2'))
    assert (await world.task(task_id)).state == 'waiting'
    return task_id, second


async def test_a_second_run_counts_against_the_same_base(world: World) -> None:
    """R17, R18: both runs restored the same transcript: the second's own cost is its total less the first's base; the
    job keeps the first total it reported."""
    task_id, job = await started_twice(world)
    await world.result(world.finished(job, cost=1.5))
    second = world.failed(job, cost_usd=1.8)
    await world.result(second)
    assert await world.effect(second) == 'applied'
    assert await own_costs(world, task_id) == [(1.0, 1.0), (1.5, pytest.approx(0.5 + 0.8))]


async def test_a_second_run_after_a_first_final_without_a_cost(world: World) -> None:
    """R17, R18: a first final message without a cost changes neither cost; the second's total becomes the job's."""
    task_id, job = await started_twice(world)
    await world.result(world.failed(job, cost_usd=None))
    assert await own_costs(world, task_id) == [(1.0, 1.0), (None, None)]
    await world.result(world.finished(job, cost=1.6))
    assert await own_costs(world, task_id) == [(1.0, 1.0), (1.6, pytest.approx(0.6))]


async def test_i2s_jobs_record_their_own_costs(world: World) -> None:
    """D30: playbooks I2's eleven jobs, shape 1 to report, as I2 recorded them (each `finished` with its running total):
    each job's own cost is D30's, $14.37 in all where M3's code recorded $36.47."""
    task_id = await world.new_task(playbook='software-change', template=None)
    rows = i2_rows(task_id, world.clock())
    await insert_jobs(world, *rows)
    for row, (_, _, total, _) in zip(rows, I2_JOBS, strict=True):
        await run(world, row, total)
    found = await own_costs(world, task_id)
    for (total_found, own_found), (template, _, total, own) in zip(found, I2_JOBS, strict=True):
        assert (total_found, own_found) == (total, pytest.approx(own, abs=1e-9)), template
    assert sum(t for t, _ in found if t is not None) == pytest.approx(I2_RECORDED, abs=1e-9)
    assert sum(o for _, o in found if o is not None) == pytest.approx(I2_OWN, abs=1e-9)


async def test_a_session_found_missing_is_passed_over(world: World) -> None:
    task_id, job = await world.submit()
    await world.run_job(task_id, job)
    await world.reply(task_id)
    resume = (await world.jobs(task_id))[-1]
    await world.result(world.started(resume))
    await world.result(world.failed(resume, reason='session_restore', session=False))
    # the only reported session is missing: the next reply starts a new session (D10)
    await world.reply(task_id, 'Try again.')
    latest = c.ClaudeJob.model_validate((await world.jobs(task_id))[-1].spec)
    assert latest.session.mode == 'new'
    assert latest.prompt == 'Try again.'


# --- A3: the sweep, the publishing, the fresh lease (R19 to R21, D8) ---


async def test_heartbeats_in_time_keep_the_job_running(world: World) -> None:
    task_id, job = await world.submit()
    await world.result(world.started(job))
    for _ in range(4):
        world.clock.advance(HB)
        await world.result(world.heartbeat(job))
        await world.orch.tick()
    assert (await world.job(job.id)).state == 'running'
    world.clock.advance(LEASE.total_seconds() + 1)
    world.publisher.events.clear()
    await world.orch.tick()
    assert (await world.job(job.id)).state == 'lost'
    assert (await world.task(task_id)).state == 'failed'
    assert [(e[0], e[2]) for e in world.status_events(task_id)] == [('job_status', 'lost'), ('task_status', 'failed')]


async def test_a_lost_job_of_a_waiting_or_cancelled_task(world: World) -> None:
    task_id, job = await world.submit()
    await world.result(world.started(job))
    await world.command(c.Cancel(**world.cmd(task_id)))
    world.clock.advance(LEASE.total_seconds() + 1)
    await world.orch.tick()
    assert (await world.job(job.id)).state == 'lost'
    assert (await world.task(task_id)).state == 'cancelled'


async def test_an_unconfirmed_publish_stays_unpublished_for_the_sweep(world: World) -> None:
    world.publisher.fail_jobs = True
    _task_id, job = await world.submit()
    assert (await world.job(job.id)).published_at is None
    await world.orch.tick()
    assert (await world.job(job.id)).published_at is None
    world.publisher.fail_jobs = False
    await world.orch.tick()
    assert (await world.job(job.id)).published_at is not None
    assert [j.job_id for j in world.publisher.jobs] == [job.id]


async def test_the_unpublished_jobs_go_out_at_start_oldest_first(tmp_path: Path) -> None:
    w = World(tmp_path)
    w.publisher.fail_jobs = True
    _first, job1 = await w.submit()
    _second, job2 = await w.submit()
    w.publisher.fail_jobs = False
    restarted = w.orchestrator()
    await restarted.start()
    assert [j.job_id for j in w.publisher.jobs] == [job1.id, job2.id]


STALE = 'version: Input should be 1'  # what validation_errors makes of a spec of contract version 2


async def stored_by_an_older_image(w: World, job: JobRow) -> None:
    """The job's stored spec no longer validates as a `ClaudeJob`."""
    async with w.store.transaction() as tx:
        await tx.update_job(job.id, spec={**job.spec, 'version': 2})


async def unpublished(w: World) -> tuple[UUID, JobRow]:
    w.publisher.fail_jobs = True
    task_id, job = await w.submit()
    w.publisher.fail_jobs = False
    return task_id, job


async def test_a_stored_spec_that_no_longer_validates_fails_at_start(tmp_path: Path) -> None:
    """Orchestrator R21a, at start (R1)."""
    w = World(tmp_path)
    task_id, stale = await unpublished(w)
    _other, valid = await unpublished(w)
    await stored_by_an_older_image(w, stale)
    w.publisher.events.clear()
    await w.orchestrator().start()
    assert [j.job_id for j in w.publisher.jobs] == [valid.id]
    row = await w.job(stale.id)
    assert (row.state, row.failure_reason, row.failure_detail, row.published_at) == (
        'failed',
        'invalid_spec',
        STALE,
        None,
    )
    assert row.ended_at is not None
    question = f"The job job {str(stale.id)[:8]} couldn't be published: its stored spec no longer validates: {STALE}."
    task = await w.task(task_id)
    assert (task.state, task.question) == ('waiting', question)
    message = (await w.messages(task_id))[-1]
    assert (message.kind, message.source, message.text, message.approves_job_id) == (
        'question',
        'factory',
        question,
        None,
    )
    assert w.status_events(task_id) == [('job_status', 2, 'failed'), ('task_status', 3, 'waiting')]


async def test_a_stored_spec_that_no_longer_validates_fails_in_the_sweep_and_the_decisions_due_follow(
    world: World,
) -> None:
    """Orchestrator R21a, in the sweep (R19, R38)."""
    task_id, stale = await unpublished(world)
    await stored_by_an_older_image(world, stale)
    other, job = await world.submit()
    await world.run_job(other, job)
    due = {'kind': 'result', 'received_id': str(uuid4()), 'job_id': str(job.id), 'attempt': 1}
    async with world.store.transaction() as tx:
        await tx.update_task(other, state='running', decision_due_at=world.clock(), decision_trigger=due)
    calls = len(world.router.calls())
    await world.orch.tick()
    row = await world.job(stale.id)
    assert (row.state, row.failure_reason) == ('failed', 'invalid_spec')
    assert (await world.task(task_id)).state == 'waiting'
    assert len(world.router.calls()) == calls + 1
    task = await world.task(other)
    assert (task.state, task.decision_due_at) == ('done', None)


async def test_a_reply_to_r21as_question_goes_to_the_router(world: World) -> None:
    """Orchestrator R21a, R8."""
    task_id, stale = await unpublished(world)
    await stored_by_an_older_image(world, stale)
    await world.orch.tick()
    calls = len(world.router.calls())
    message_id, _log = await world.reply(task_id, 'Start it again.')
    async with world.store.transaction() as tx:
        message = await tx.get_message(message_id)
    assert message is not None
    assert message.taken_at is not None
    assert len(world.router.calls()) == calls + 1
    sent = world.router.inputs()[-1]
    assert sent['trigger']['kind'] == 'reply'
    assert [(j['id'], j['state'], j['failure_reason']) for j in sent['history']] == [
        (str(stale.id), 'failed', 'invalid_spec')
    ]
    jobs = await world.jobs(task_id)
    assert (len(jobs), jobs[-1].state) == (2, 'queued')  # the router started the template again, rendered afresh


@pytest.mark.parametrize(('state', 'question'), [('cancelled', None), ('waiting', 'Which one?')])
async def test_a_stored_spec_that_no_longer_validates_fails_without_a_question(
    world: World, state: str, question: str | None
) -> None:
    """Orchestrator R21a."""
    task_id, stale = await unpublished(world)
    await stored_by_an_older_image(world, stale)
    async with world.store.transaction() as tx:
        await tx.update_task(task_id, state=state, question=question)
    messages = await world.messages(task_id)
    world.publisher.events.clear()
    await world.orch.tick()
    row = await world.job(stale.id)
    assert (row.state, row.failure_reason, row.failure_detail) == ('failed', 'invalid_spec', STALE)
    task = await world.task(task_id)
    assert (task.state, task.question) == (state, question)
    assert await world.messages(task_id) == messages
    assert [(e[0], e[2]) for e in world.status_events(task_id)] == [('job_status', 'failed')]


def test_r21as_question_for_a_job_without_a_template() -> None:
    """Orchestrator R21a."""
    job = job_row(uuid4(), template=None)
    assert invalid_spec_question(job, 'x') == (
        f"The job {str(job.id)[:8]} couldn't be published: its stored spec no longer validates: x."
    )


async def test_the_fresh_lease_at_start(tmp_path: Path) -> None:
    w = World(tmp_path)
    await w.start()
    _task_id, job = await w.submit()
    await w.result(w.started(job, worker='w1'))
    await w.result(w.started(job, worker='w2'))
    _other, ended = await w.submit()
    await w.result(w.started(ended, worker='w1'))
    await w.result(w.finished(ended))
    await w.result(w.started(ended, worker='w2'))
    w.clock.advance(3600)  # the orchestrator was down for an hour
    restarted = w.orchestrator()
    await restarted.start()
    row = await w.job(job.id)
    assert row.lease_until is not None
    assert row.lease_until > w.clock.at + LEASE - timedelta(seconds=1)
    await restarted.tick()
    assert (await w.job(job.id)).state == 'running'  # never lost for the time it was down (D8)
    assert (await w.job(ended.id)).second_run_ended is False  # R19b's clock restarted too


async def test_no_sweep_during_a_broker_outage_and_back_without_a_message(world: World) -> None:
    _task_id, job = await world.submit()
    await world.result(world.started(job))
    world.publisher.connected = False
    world.orch.outage('the broker connection was lost')
    world.clock.advance(LEASE.total_seconds() * 2)
    await world.orch.tick()  # no sweep while the broker is away
    assert (await world.job(job.id)).state == 'running'
    world.publisher.connected = True
    await world.orch.tick()  # the fresh lease, no sweep yet (R19a)
    assert not world.orch.needs_fresh_lease
    assert (await world.job(job.id)).state == 'running'
    await world.orch.tick()
    assert (await world.job(job.id)).state == 'running'
    world.clock.advance(LEASE.total_seconds() + 1)
    await world.orch.tick()  # the sweep is back, without any message
    assert (await world.job(job.id)).state == 'lost'


async def test_no_sweep_after_a_database_failure_until_a_fresh_lease(world: World) -> None:
    _task_id, job = await world.submit()
    await world.result(world.started(job))
    world.store.unavailable = StoreUnavailableError('down')
    log = await world.result(world.heartbeat(job))
    assert log == ['reject requeue=True']  # D9
    assert world.orch.needs_fresh_lease
    world.clock.advance(LEASE.total_seconds() * 2)
    await world.orch.tick()  # the fresh lease fails: still off
    world.store.unavailable = None
    await world.orch.tick()  # the fresh lease
    assert (await world.job(job.id)).state == 'running'
    assert not world.orch.needs_fresh_lease
    # a message's unit gives the fresh lease first when it is due
    world.orch.outage('test')
    world.clock.advance(LEASE.total_seconds() * 2)
    await world.result(world.heartbeat(job))
    assert not world.orch.needs_fresh_lease
    await world.orch.tick()
    assert (await world.job(job.id)).state == 'running'


@pytest.mark.parametrize('outage', ['broker', 'database'])
async def test_a_fresh_lease_restarts_the_clock_of_a_second_run(world: World, outage: str) -> None:
    _task_id, job = await world.submit()
    await world.result(world.started(job, worker='w1'))
    await world.result(world.finished(job))
    await world.result(world.started(job, worker='w2'))
    world.clock.advance(LEASE.total_seconds() - 10)
    if outage == 'broker':
        world.publisher.connected = False
        world.orch.outage('the broker connection was lost')
    else:
        world.store.unavailable = StoreUnavailableError('down')
        await world.orch.tick()  # the sweep hits the database failure (D9): it stops (R19a)
        assert world.orch.needs_fresh_lease
    world.clock.advance(600)
    world.publisher.connected = True
    world.store.unavailable = None
    await world.orch.tick()  # the fresh lease: the second run's clock starts now
    await world.orch.tick()
    assert (await world.job(job.id)).second_run_ended is False
    world.clock.advance(LEASE.total_seconds() + 1)
    await world.orch.tick()
    assert (await world.job(job.id)).second_run_ended is True


# --- A4: one unit at a time; invalid messages; database failures (R2 to R5, D9) ---


async def test_an_invalid_message_is_dead_lettered(world: World) -> None:
    assert await world.deliver(c.COMMANDS_QUEUE, b'{"type": "task_created"}') == ['reject requeue=False']
    body = json.loads(c.Cancel(**world.cmd(uuid4())).model_dump_json()) | {'version': 2}
    assert await world.deliver(c.COMMANDS_QUEUE, json.dumps(body).encode()) == ['reject requeue=False']
    assert await world.deliver(c.RESULTS_QUEUE, b'{"type": "paused"}') == ['reject requeue=False']
    assert await world.deliver(c.RESULTS_QUEUE, b'not json') == ['reject requeue=False']


async def test_a_lost_database_requeues_and_a_data_error_dead_letters(world: World) -> None:
    task_id, job = await world.submit()
    world.store.unavailable = ConnectionError('connection reset')
    assert await world.result(world.started(job)) == ['reject requeue=True']
    world.store.unavailable = None
    await world.command(c.Cancel(**world.cmd(task_id)))
    message_id = uuid4()
    async with world.store.transaction() as tx:
        await tx.insert_message(message_row(task_id, world.clock(), id=message_id, kind='reply'))
    world.store.unavailable = ValueError('a value the database refuses')  # an error about the data
    log = await world.command(c.UserMessage(**world.cmd(task_id), user_message_id=message_id))
    assert log == ['reject requeue=False']  # D9
    world.store.unavailable = None
    async with world.store.transaction() as tx:
        assert (await tx.get_message(message_id)).refused is False  # type: ignore[union-attr]  # rolled back


async def test_events_follow_the_jobs_and_precede_the_ack_in_seq_order(world: World) -> None:
    """R2, R30: the unit's commit, its jobs and events, its ack; then the decision under the lock: its read, the
    transaction that applies it, its job, the job's confirm, its events."""
    task_id, job = await world.submit()
    await world.result(world.started(job))
    log = await world.result(world.finished(job))
    assert log == ['commit', 'event job_status 3', 'ack', 'commit', 'commit', 'event task_status 4']
    _, log = await world.reply(task_id)
    new = (await world.jobs(task_id))[-1]
    assert log == [
        'commit',
        'event task_status 5',
        'ack',
        'commit',
        'commit',
        f'job {str(new.id)[:8]}',
        'commit',
        'event job_status 6',
    ]
    seqs = [e[1] for e in world.status_events(task_id)]
    assert seqs == sorted(seqs)


# --- A5: the rendering (R7, R8, D10) ---


async def test_the_rendered_job_carries_the_templates_fields(world: World) -> None:
    task_id, job = await world.submit()
    spec = world.publisher.jobs[-1]
    assert c.ClaudeJob.model_validate(spec.model_dump(mode='json')) == spec
    assert (spec.repo, spec.ref, spec.model, spec.effort, spec.pool) == (
        'runtime',
        'master',
        'haiku',
        'medium',
        'default',
    )
    assert spec.tools.disallowed_tools == ('Edit', 'Write', 'NotebookEdit')
    assert (spec.limits.timeout_s, spec.limits.max_turns) == (1800, 50)
    assert spec.result_schema == TEMPLATE['result_schema']
    assert (spec.attempt, spec.task_id, spec.session.mode) == (1, task_id, 'new')
    assert spec.session.session_id == job.session_id
    assert spec.prompt == TEMPLATE['prompt']


async def test_a_resume_names_the_latest_job_that_reported_a_session(world: World) -> None:
    task_id, job = await world.submit()
    await world.run_job(task_id, job)
    await world.reply(task_id)
    second = (await world.jobs(task_id))[-1]
    await world.result(world.started(second))
    await world.result(world.failed(second, reason='no_structured_output'))  # with its session
    await world.reply(task_id)
    third_row = (await world.jobs(task_id))[-1]
    third = c.ClaudeJob.model_validate(third_row.spec)
    assert third.session.mode == 'resume'
    assert third.session.source_session_id == second.session_id
    # both jobs report the same session (a resume writes the session it resumes): the job it names tells them apart
    assert second.resumes_job_id == job.id
    assert third_row.resumes_job_id == second.id


async def test_without_a_reported_session_the_reply_starts_a_new_one(world: World) -> None:
    task_id, job = await world.submit()
    await world.result(world.started(job))
    await world.result(world.failed(job, reason='setup', session=False))
    await world.reply(task_id, 'Use master.')
    spec = c.ClaudeJob.model_validate((await world.jobs(task_id))[-1].spec)
    assert spec.session.mode == 'new'
    assert spec.session.session_id is not None
    assert spec.prompt == 'Use master.'


# --- A4: D9's classification, by the store's own classifier ---


@pytest.mark.parametrize(
    ('error', 'failure'),
    [
        (StoreUnavailableError('down'), True),
        (ConnectionResetError('reset'), True),
        (TimeoutError(), True),
        (asyncpg.exceptions.ConnectionDoesNotExistError('gone'), True),  # class 08
        (asyncpg.exceptions.TooManyConnectionsError('full'), True),  # class 53
        (asyncpg.exceptions.DiskFullError('full'), True),
        (asyncpg.exceptions.PostgresIOError('io'), True),  # class 58
        (asyncpg.exceptions.AdminShutdownError('bye'), True),  # 57P01
        (asyncpg.exceptions.CrashShutdownError('crash'), True),  # 57P02
        (asyncpg.exceptions.CannotConnectNowError('starting'), True),  # 57P03
        (asyncpg.InterfaceError('the pool is closing'), True),
        (asyncpg.exceptions.QueryCanceledError('cancelled'), False),  # 57014: not one of D9's
        (asyncpg.exceptions.UntranslatableCharacterError('NUL'), False),  # class 22
        (asyncpg.exceptions.UniqueViolationError('duplicate'), False),  # class 23
        (ClientDataError('a parameter it cannot encode'), False),  # asyncpg's own, a ValueError
        (ValueError('x'), False),
    ],
)
def test_the_stores_classifier_of_database_failures(error: BaseException, failure: bool) -> None:
    assert is_db_failure(error) is failure
    assert default_db_failure(error) is failure  # the orchestrator's default is the store's


@pytest.mark.parametrize(
    ('error', 'log'),
    [
        (asyncpg.exceptions.AdminShutdownError('terminating connection'), ['reject requeue=True']),
        (
            asyncpg.exceptions.UntranslatableCharacterError('unsupported Unicode escape sequence'),
            ['reject requeue=False'],
        ),
    ],
)
async def test_the_default_classifier_requeues_a_lost_database_and_dead_letters_a_data_error(
    error: BaseException, log: list[str], tmp_path: Path
) -> None:
    w = World(tmp_path)
    w.orch = w.orchestrator(is_db_failure=None)  # D9's own classifier
    await w.start()
    _task_id, job = await w.submit()
    w.store.unavailable = error  # type: ignore[assignment]
    assert await w.result(w.started(job)) == log


# --- A3: the broker's loss and return, as main.py wires them (R1, R19a) ---


async def test_a_reconnect_restores_both_consumers(tmp_path: Path) -> None:
    """aio-pika's robust channel restores only the queues declared on it: a queue only looked up
    (`get_queue(ensure=False)`) kept no consumer after a reconnect, and the orchestrator consumed nothing."""
    underlay = MagicMock()
    underlay.basic_qos = AsyncMock()
    underlay.queue_declare = AsyncMock(side_effect=lambda queue, **_: aiormq.spec.Queue.DeclareOk(queue=queue))
    underlay.basic_consume = AsyncMock(return_value=aiormq.spec.Basic.ConsumeOk(consumer_tag='ctag'))
    channels: list[RobustChannel] = []

    class Connection:
        async def channel(self, **_: Any) -> RobustChannel:
            channel = RobustChannel(MagicMock())
            channel.ready = AsyncMock()  # type: ignore[method-assign]
            channel.get_underlay_channel = AsyncMock(return_value=underlay)  # type: ignore[method-assign]
            channels.append(channel)
            return channel

    w = World(tmp_path)
    for queue in (c.COMMANDS_QUEUE, c.RESULTS_QUEUE):
        await consume(Connection(), queue, w.orch)  # type: ignore[arg-type]
    for channel in channels:
        await channel._on_open()  # what aio-pika runs on each channel once the connection is back
    consumed = [call.kwargs['queue'] for call in underlay.basic_consume.await_args_list]
    assert consumed == [c.COMMANDS_QUEUE, c.RESULTS_QUEUE, c.COMMANDS_QUEUE, c.RESULTS_QUEUE]
    declared = underlay.queue_declare.await_args_list[0].kwargs
    assert (declared['durable'], declared['arguments']) == (True, dict(c.DURABLE_QUEUE_ARGUMENTS))  # contracts R2


async def test_the_consumers_channels_outlive_a_garbage_collection(tmp_path: Path) -> None:
    """R19a: aio-pika's robust connection holds its channels in a WeakSet and restores after a reconnect only those
    still alive. Nothing but the publisher refers to a consumer's channel once the connection drops, so after a broker
    outage long enough for a garbage collection the orchestrator consumed nothing (orchestrator I10's run, Nov 2 2026:
    2 channels of 4 restored, `factory.commands` and `factory.results` without a consumer)."""
    underlay = MagicMock()
    underlay.basic_qos = AsyncMock()
    underlay.queue_declare = AsyncMock(side_effect=lambda queue, **_: aiormq.spec.Queue.DeclareOk(queue=queue))
    underlay.basic_consume = AsyncMock(return_value=aiormq.spec.Basic.ConsumeOk(consumer_tag='ctag'))

    class Connection:
        """As aio-pika's RobustConnection: its channels in a WeakSet, nothing else held."""

        def __init__(self) -> None:
            self.channels: weakref.WeakSet[RobustChannel] = weakref.WeakSet()

        async def channel(self, **_: Any) -> RobustChannel:
            channel = RobustChannel(MagicMock(spec=[]))
            channel.ready = AsyncMock()  # type: ignore[method-assign]
            channel.get_underlay_channel = AsyncMock(return_value=underlay)  # type: ignore[method-assign]
            self.channels.add(channel)
            return channel

    w = World(tmp_path)
    connection = Connection()
    publisher = AmqpPublisher(connection)  # type: ignore[arg-type]
    await publisher.consume(w.orch)
    underlay.basic_consume.reset_mock()
    gc.collect()  # the outage: the old connection's references are gone
    assert len(connection.channels) == 2
    for channel in list(connection.channels):
        await channel._on_open()  # the reconnect
    consumed = sorted(call.kwargs['queue'] for call in underlay.basic_consume.await_args_list)
    assert consumed == [c.COMMANDS_QUEUE, c.RESULTS_QUEUE]


async def test_a_lost_connection_stops_the_sweep_until_it_is_back(tmp_path: Path) -> None:
    class Connection:
        is_closed = False

        def __init__(self) -> None:
            self.close_callbacks = CallbackCollection(self)
            self.reconnect_callbacks = CallbackCollection(self)

    w = World(tmp_path)
    await w.start()
    connection = Connection()
    publisher = AmqpPublisher(connection)  # type: ignore[arg-type]
    watch_connection(connection, publisher, w.orch)  # type: ignore[arg-type]
    await connection.close_callbacks(ConnectionError('gone'))
    assert not publisher.connected
    assert w.orch.needs_fresh_lease
    await connection.reconnect_callbacks()
    assert publisher.connected
    assert w.orch.needs_fresh_lease  # until a unit gives the fresh lease (R19a)
