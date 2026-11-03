"""The orchestrator (docs/specs/orchestrator.md A1 to A5, as M3 changes their requirements): every unit with the
in-memory store, a fake publisher and fake deliveries, and the router's call through a stub `claude` that answers by
the `job` playbook's prose unless a test sets its answers; the broker's wiring with aio-pika's robust channel over a
mocked one. M3's own tests (A7 to A13) are in test_factory_orchestrator_m3.py."""

from __future__ import annotations

import gc
import json
import weakref
from datetime import timedelta
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock
from unittest.mock import MagicMock
from uuid import uuid4

import aiormq
import asyncpg
import pytest
from aio_pika.robust_channel import RobustChannel
from aio_pika.tools import CallbackCollection
from asyncpg.exceptions._base import DataError as ClientDataError

from shibui_runtime.factory import contracts as c
from shibui_runtime.factory.orchestrator.core import default_db_failure
from shibui_runtime.factory.orchestrator.main import AmqpPublisher
from shibui_runtime.factory.orchestrator.main import consume
from shibui_runtime.factory.orchestrator.main import watch_connection
from shibui_runtime.factory.store import StoreUnavailableError
from shibui_runtime.factory.store.postgres import is_db_failure
from tests.factory_rows import TEMPLATE
from tests.factory_rows import message_row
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
    message_id, _ = await world.reply(task_id)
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


async def test_a_repeat_by_id_changes_nothing(world: World) -> None:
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
