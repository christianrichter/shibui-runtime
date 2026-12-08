"""The orchestrator (docs/specs/orchestrator.md A1 to A20): every unit with the in-memory store, a fake publisher and
fake deliveries, and the router's call through a stub `claude` (tests/factory_router.py) that records its command line,
environment and stdin and answers what a test sets, or else by the `job` and `question` playbooks' prose; the
broker's wiring with aio-pika's robust channel over a mocked one. From M7 the Kubernetes client against httpx's mock
transport, its fake beside the other fakes (tests/factory_fakes.py), the sync call through httpx's ASGI transport or
served by uvicorn, and the management API's fake. From M8 S3 through the fake S3 (`FakeS3`)."""

from __future__ import annotations

import asyncio
import gc
import json
import logging
import re
import socket
import threading
import weakref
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
import aiormq
import asyncpg
import httpx
import pytest
from aio_pika.robust_channel import RobustChannel
from aio_pika.tools import CallbackCollection
from asyncpg.exceptions._base import DataError as ClientDataError

from shibui_runtime.factory import contracts as c
from shibui_runtime.factory.orchestrator import main as orchestrator_main
from shibui_runtime.factory.orchestrator.core import QUEUED_LEASE
from shibui_runtime.factory.orchestrator.core import JobRefusedError
from shibui_runtime.factory.orchestrator.core import Orchestrator
from shibui_runtime.factory.orchestrator.core import default_db_failure
from shibui_runtime.factory.orchestrator.core import job_name
from shibui_runtime.factory.orchestrator.core import parse_job_name
from shibui_runtime.factory.orchestrator.k8s import K8sFactoryJobs
from shibui_runtime.factory.orchestrator.k8s import factory_job
from shibui_runtime.factory.orchestrator.main import AmqpPublisher
from shibui_runtime.factory.orchestrator.main import Config
from shibui_runtime.factory.orchestrator.main import consume
from shibui_runtime.factory.orchestrator.main import credentials
from shibui_runtime.factory.orchestrator.main import run
from shibui_runtime.factory.orchestrator.main import watch_connection
from shibui_runtime.factory.orchestrator.questions import invalid_spec_question
from shibui_runtime.factory.orchestrator.questions import user_words
from shibui_runtime.factory.orchestrator.sync import create_sync_app
from shibui_runtime.factory.orchestrator.sync import serving
from shibui_runtime.factory.router.decision import DECISION_SCHEMA_JSON
from shibui_runtime.factory.store import DecisionRow
from shibui_runtime.factory.store import InputRow
from shibui_runtime.factory.store import JobRow
from shibui_runtime.factory.store import MemoryStore
from shibui_runtime.factory.store import StoreUnavailableError
from shibui_runtime.factory.store import Trigger
from shibui_runtime.factory.store.postgres import PgStore
from shibui_runtime.factory.store.postgres import is_db_failure
from shibui_runtime.factory.testing import TEMPLATE
from shibui_runtime.factory.testing import job_row
from shibui_runtime.factory.testing import message_row
from shibui_runtime.factory.testing import task_row
from tests.factory_fakes import FakeFactoryJobs
from tests.factory_fakes import FakeManagement
from tests.factory_fakes import FakeS3
from tests.factory_fakes import job_spec
from tests.factory_fakes import make_job
from tests.factory_http import serve
from tests.factory_samples import sample
from tests.factory_world import HB
from tests.factory_world import LEASE
from tests.factory_world import PLAYBOOKS
from tests.factory_world import ROUTER
from tests.factory_world import World

# --- helpers ---


@pytest.fixture
async def world(tmp_path: Path) -> World:
    w = World(tmp_path)
    await w.start()
    return w


NAMES = ['README.md', 'api.md', 'clients.md']
COMPLETE = {'action': 'complete', 'reason': 'the rule', 'summary': 'Done.'}
COUNT = {'files': 3, 'names': NAMES}
CORE_LOG = 'shibui_runtime.factory.orchestrator.core'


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


def ask(question: str = 'Approve?', approve: UUID | None = None, reason: str = 'rule 3') -> dict[str, Any]:
    out: dict[str, Any] = {'action': 'ask_user', 'reason': reason, 'question': question}
    if approve is not None:
        out['approve_job'] = str(approve)
    return out


def begin(template: str, reason: str = 'the rule', **fields: Any) -> dict[str, Any]:
    return {'action': 'start_job', 'reason': reason, 'template': template, **fields}


async def count_finished(world: World, **task: Any) -> tuple[UUID, JobRow]:
    task_id, count = await world.submit('test-flow', **task)
    return task_id, count


async def lose(world: World, job: JobRow) -> None:
    await world.result(world.started(job))
    world.clock.advance(LEASE.total_seconds() + 1)
    await world.orch.tick()


# --- the commands and replies (R6 to R10a, R12, R41; A1, A5, A11, A14) ---


async def test_task_created_starts_the_templates_job(world: World) -> None:
    task_id = await world.new_task()
    command = c.TaskCreated(**world.cmd(task_id))
    log = await world.command(command)
    [job] = await world.jobs(task_id)
    assert job.state == 'queued'
    # R2, A4: the commit, the job's `FactoryJob` and its record (R20), the events in seq order, the ack
    assert log == [
        'commit',
        f'factoryjob {str(job.id)[:8]}',
        'commit',
        'event task_status 0',
        'event job_status 1',
        'ack',
        'commit',
    ]
    assert world.status_events(task_id) == [('task_status', 0, 'running'), ('job_status', 1, 'queued')]
    assert (await world.task(task_id)).status_seq == 2
    assert job.published_at is not None  # R20: the creation is recorded
    assert (await world.messages(task_id))[0].job_id == job.id
    assert await world.effect(command) == 'applied'
    assert world.cluster.jobs[0].job_id == job.id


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
    assert log == ['commit', 'ack', 'commit']  # R30, R38: the decisions due read after the ack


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
    assert world.cluster.jobs == []
    assert world.status_events(task_id) == []
    assert log == ['commit', 'ack', 'commit']  # R30, R38: the decisions due read after the ack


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


async def test_a_reply_is_taken_and_marks_the_decision_due(world: World) -> None:
    """R8, R30: the message taken, the task running, the decision due in the unit; the decision under the lock
    after the ack, its input built from the store, the due cleared once applied."""
    task_id, job = await world.submit('question', 'What does the operator do?')
    await world.run_job(job, {'answer': 'It starts workers.'})  # the stub's rule: complete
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
    assert (task.decision_trigger.kind, task.decision_trigger.message_id) == ('reply', reply_id)  # store R18
    taken = next(m for m in seen['messages'] if m.id == reply_id)
    assert taken.taken_at is not None
    new = (await world.jobs(task_id))[-1]
    spec = c.ClaudeJob.model_validate(new.spec)
    assert (new.template, spec.prompt, spec.session.mode) == ('answer', 'And the orchestrator?\n', 'resume')
    assert spec.model == world.orch.playbooks['question'].templates['answer'].front.model
    assert (await message(world, reply_id)).job_id == new.id
    assert (await world.task(task_id)).decision_due_at is None
    assert world.router.inputs()[-1]['trigger'] == {
        'kind': 'reply',
        'text': 'And the orchestrator?',
        'source': 'api',
        'inputs': [],  # inputs R11
    }


async def attach(world: World, message: Any, *names: str) -> list[InputRow]:
    """What the API writes with a message's files (inputs R6, R8): their rows, the message written first."""
    rows = [
        InputRow(
            task_id=message.task_id, message_id=message.id, name=name, key=c.input_key(message.task_id, message.id, name),
            sha256='d' * 64, bytes=len(name), created_at=message.created_at,
        )
        for name in names
    ]  # fmt: skip
    async with world.store.transaction() as tx:
        if await tx.get_message(message.id) is None:
            await tx.insert_message(message)
        for row in rows:
            await tx.insert_input(row)
    return rows


async def test_the_first_job_gets_its_prompts_inputs_alone(world: World) -> None:
    """inputs A3, R10 (orchestrator D29): a reply stored before `task_created` was taken."""
    task_id = await world.new_task('question', 'What does the PNG show?')
    [prompt] = await world.messages(task_id)
    await attach(world, prompt, 'shot.png', 'notes.txt')
    await attach(world, message_row(task_id, world.clock(), kind='reply', text='early'), 'early.log')
    await world.created(task_id)
    [job] = await world.jobs(task_id)
    spec = c.ClaudeJob.model_validate(job.spec)
    assert [(i.name, i.key) for i in spec.inputs] == [
        ('notes.txt', c.input_key(task_id, prompt.id, 'notes.txt')),
        ('shot.png', c.input_key(task_id, prompt.id, 'shot.png')),
    ]


async def test_a_decision_sees_the_replys_inputs_and_its_job_gets_them(world: World) -> None:
    """inputs A3, R10, R11."""
    task_id = await world.new_task('question', 'What does the PNG show?')
    [prompt] = await world.messages(task_id)
    await attach(world, prompt, 'shot.png')
    await world.created(task_id)
    [first] = await world.jobs(task_id)
    await world.run_job(first, {'answer': 'A heron.'})
    reply = message_row(task_id, world.clock(), kind='reply', text='And in this one?')
    await attach(world, reply, 'second.png')
    await world.command(c.UserMessage(**world.cmd(task_id), user_message_id=reply.id))
    sent = world.router.inputs()[-1]
    assert sent['trigger']['inputs'] == [{'name': 'second.png', 'bytes': len('second.png')}]
    assert [m['inputs'] for m in sent['messages'] if m['kind'] in ('prompt', 'reply')] == [
        [{'name': 'shot.png', 'bytes': len('shot.png')}],
        [{'name': 'second.png', 'bytes': len('second.png')}],
    ]
    job = (await world.jobs(task_id))[-1]
    assert job.id != first.id
    assert [i.name for i in c.ClaudeJob.model_validate(job.spec).inputs] == ['shot.png', 'second.png']


async def test_a_retry_keeps_its_first_attempts_inputs(world: World) -> None:
    """inputs A3, R10 (orchestrator R29): the task holds another input by the retry."""
    task_id = await world.new_task('test-flow', 'Count the specs.')
    [prompt] = await world.messages(task_id)
    await attach(world, prompt, 'list.txt')
    await world.created(task_id)
    [count] = await world.jobs(task_id)
    await attach(world, message_row(task_id, world.clock(), kind='reply', text='later'), 'later.txt')
    await lose(world, count)
    row = await world.job(count.id)
    assert row.attempt == 2
    assert [i.name for i in c.ClaudeJob.model_validate(row.spec).inputs] == ['list.txt']


async def test_a_reply_while_a_decision_is_due_is_refused(world: World) -> None:
    task_id, job = await world.submit('question')
    await world.run_job(job, {'answer': 'a'})
    async with world.store.transaction() as tx:
        await tx.update_task(
            task_id,
            state='running',
            decision_due_at=world.clock(),
            decision_trigger={'kind': 'lost', 'job_id': str(job.id), 'attempt': 1},
        )
    reply_id, _ = await world.reply(task_id)
    assert (await message(world, reply_id)).refused is True
    assert (await world.task(task_id)).stint_started_at is None  # a refused message starts no stint (R41)


async def test_the_rendered_job_carries_the_templates_fields(world: World) -> None:
    task_id, job = await world.submit()
    spec = world.cluster.jobs[-1]
    assert c.ClaudeJob.model_validate(spec.model_dump(mode='json')) == spec
    assert (spec.repo, spec.ref, spec.model, spec.effort, spec.pool) == (
        'alpha',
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
    await world.run_job(job)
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
    # R10, R15: the job runs to its end, its result is recorded, nothing follows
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
    published = len(world.cluster.jobs)
    world.publisher.events.clear()
    start = world.clock.at
    cancel = c.Cancel(**world.cmd(task_id), reason='not needed')
    log = await world.command(cancel)
    assert await world.effect(cancel) == effect
    assert await world.job(job.id) == job_before  # R10: the job's row stays as it is
    assert len(world.cluster.jobs) == published
    assert await world.messages(task_id) == messages  # the orchestrator marks no message for a cancel (R6a)
    task = await world.task(task_id)
    if effect == 'refused':
        assert task == before
        assert world.status_events(task_id) == []
        assert log == ['commit', 'ack', 'commit']  # R30, R38: the decisions due read after the ack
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
    assert log[-2:] == ['ack', 'commit']  # R30, R38: the decisions due read after the ack
    assert await world.effect(message) == 'applied'
    row = await world.job(job.id)
    assert (row.state, row.failure_reason, row.cost_usd) == ('failed', 'cancelled', 0.02)
    task = await world.task(task_id)
    assert (task.state, task.cost_usd) == ('cancelled', 0.02)


async def test_a_started_of_a_cancelled_tasks_job_repeats_the_cancel(world: World) -> None:
    task_id, job = await world.submit('question')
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


async def test_a_command_for_a_task_without_a_row(world: World) -> None:
    command = c.Cancel(**world.cmd(uuid4()))
    log = await world.command(command)
    assert await world.effect(command) == 'unknown'
    assert log == ['commit', 'ack', 'commit']  # R30, R38: the decisions due read after the ack


@pytest.mark.parametrize('end', ['done', 'failed'])
async def test_a_reply_to_an_ended_task_starts_a_stint(world: World, end: str) -> None:
    """A14 (R8, R18, R31, R41, D32): a reply to a `done` or `failed` task at `question`'s limits."""
    task_id, job = await world.submit('question')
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
    [row] = [r for r in await decisions(world, task_id) if r.trigger.kind == 'reply']
    assert (row.action, row.verdict, row.job_id) == ('start_job', 'ok', jobs[-1].id)
    assert (len(jobs), jobs[-1].state) == (21, 'queued')
    sent = world.router.inputs()[-1]['task']
    assert sent['left'] == {'jobs': 20, 'cost_usd': 10.0, 'per_template': {}}
    assert (sent['cost_usd'], sent['stint_cost_usd'], sent['stint_started_at']) == (10.0, 0.0, taken.isoformat())
    await world.run_job(jobs[-1], {'answer': 'b'}, cost=0.5)  # the stub's rule: complete
    sent = world.router.inputs()[-1]['task']
    assert sent['cost_usd'] == pytest.approx(10.0 + ROUTER + 0.5)  # the total goes on rising (R18)
    assert sent['stint_cost_usd'] == pytest.approx(ROUTER + 0.5)
    assert sent['left']['jobs'] == 19
    task = await world.task(task_id)
    assert (task.state, task.cost_usd) == ('done', pytest.approx(10.0 + 2 * ROUTER + 0.5))


QUESTIONS = {
    'router': 'Go on?',  # the router's own `ask_user` (R34)
    'factory': "The router's decisions broke the guards twice: 1. limit: the stint cost $10.00",  # R35's
}


@pytest.mark.parametrize('asker', ['router', 'factory'])
async def test_a_reply_to_a_waiting_task_starts_a_stint(world: World, asker: str) -> None:
    """A14 (R8, R35, R41, D32): a reply to a `waiting` task at `question`'s cost limit, whatever question it answers:
    the router's, or the factory's own after guard 3 refused both of the router's starts."""
    task_id, job = await world.submit('question')
    first = [ask(QUESTIONS['router'])] if asker == 'router' else [begin('answer'), begin('answer')]
    world.router.decide(*first)
    await world.run_job(job, {'answer': 'a'}, cost=10.0)  # question's $10
    assert len(world.router.calls()) == len(first)  # every answer queued so far is used
    task = await world.task(task_id)
    question = (await world.messages(task_id))[-1]
    assert (task.state, question.kind, question.text.startswith(QUESTIONS[asker])) == ('waiting', 'question', True)
    world.router.decide(begin('answer'))
    reply_id, _ = await world.reply(task_id, 'Go on.')
    after = await world.task(task_id)
    taken = (await message(world, reply_id)).taken_at
    assert (after.stint_started_at, after.stint_base_cost_usd) == (taken, task.cost_usd)
    row = (await decisions(world, task_id))[-1]
    assert (row.trigger.kind, row.action, row.verdict) == ('reply', 'start_job', 'ok')
    assert (await world.jobs(task_id))[-1].state == 'queued'


@pytest.mark.parametrize('approved', [True, False])
async def test_an_approval_or_a_rejection_starts_no_stint(world: World, approved: bool) -> None:
    """A14 (R9, R41, D32): an approval, and a rejection, of a waiting task's question."""
    task_id, count = await count_finished(world)
    world.router.decide(ask('Approve?', count.id))
    await world.run_job(count, COUNT)
    world.router.decide(begin('confirm') if approved else {'action': 'fail', 'reason': 'the user rejected it'})
    _, command = await answer(world, task_id, approved=approved)
    assert await world.effect(command) == 'applied'
    assert (await world.task(task_id)).stint_started_at is None


# --- approvals (R9, R33.2, R33.4, R34, R35; A9) ---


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
    assert log == ['commit', 'ack', 'commit']  # R30, R38: the decisions due read after the ack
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
    assert log == ['commit', 'ack', 'commit']  # R30, R38: the decisions due read after the ack
    assert world.router.calls() == []


async def test_an_approval_of_a_task_that_isnt_waiting_is_refused(world: World) -> None:
    task_id, _count = await count_finished(world)
    _, command = await answer(world, task_id)  # count is queued
    assert await world.effect(command) == 'refused'


async def test_an_approval_to_a_question_that_names_no_job_is_refused(world: World) -> None:
    """R9, D15: also while an older question named one; the message marked refused (R6a)."""
    task_id, count = await count_finished(world)
    world.router.decide(ask('Approve?', count.id))
    await world.run_job(count, COUNT)
    world.router.decide(ask('What do you mean?'))  # an ask_user that names no job
    await world.reply(task_id, 'hm')
    assert (await world.task(task_id)).state == 'waiting'
    for approved in (True, False):
        message_id, command = await answer(world, task_id, approved)
        assert await world.effect(command) == 'refused'
        assert (await message(world, message_id)).refused is True
    assert (await world.task(task_id)).state == 'waiting'


async def counted(world: World) -> tuple[UUID, JobRow]:
    """A test-flow task whose `count` finished, waiting for the approval of its count (R34)."""
    task_id, count = await world.submit('test-flow', 'Count the specs.')
    world.router.decide(ask('Approve the count?', count.id))
    await world.run_job(count, COUNT)
    return task_id, count


async def recounted(world: World, task_id: UUID) -> JobRow:
    """A reply, and the router's second `count` (R8)."""
    world.router.decide(begin('count'))
    await world.reply(task_id, 'Count again.')
    recount = (await world.jobs(task_id))[-1]
    assert recount.template == 'count'
    return recount


async def test_a_rejected_count_is_recounted_and_keeps_confirm_refused(world: World) -> None:
    """A9 (R9, R33.4): after a rejection the router's `confirm` is refused, and a `count` again passes."""
    task_id, count = await counted(world)
    world.router.decide(begin('confirm'), begin('count', notes='Count again.'))
    _, command = await answer(world, task_id, approved=False, text='count again')
    assert await world.effect(command) == 'applied'
    rows = await decisions(world, task_id)
    assert rows[-2].verdict.startswith(
        f'approval: confirm needs the approval of the newest count job, {str(count.id)[:8]}'
    )
    assert rows[-2].verdict.endswith('the user rejected it')
    assert rows[-1].verdict == 'ok'
    recount = (await world.jobs(task_id))[-1]
    assert (recount.template, recount.id != count.id) == ('count', True)
    assert (world.cluster.jobs[-1].prompt or '').endswith('## Notes from the router\n\nCount again.\n')


async def test_a_failed_newest_count_counts_for_nothing(world: World) -> None:
    """A9 (R33.4): the newest `count` failed, so `confirm` is refused."""
    task_id, _count = await counted(world)
    recount = await recounted(world, task_id)
    world.router.decide(begin('confirm'), ask('The count failed. Again?'))
    await world.result(world.started(recount))
    await world.result(world.failed(recount))
    rows = await decisions(world, task_id)
    assert rows[-2].verdict.endswith('which is failed')


async def test_a_lost_newest_count_counts_for_nothing(world: World) -> None:
    """A9: the count is approved, and a newer count, lost on both attempts, leaves `confirm` refused: the approval of
    the older count doesn't carry over (R33.4: the newest count job must have finished)."""
    task_id, count = await counted(world)
    world.router.decide(begin('count'))  # the router counts again, though the user approved the count
    approval_id, _ = await answer(world, task_id, text='Yes, but count again.')
    approval = await message(world, approval_id)
    assert (approval.approved, approval.approves_job_id) == (True, count.id)
    recount = (await world.jobs(task_id))[-1]
    assert (recount.template, recount.id != count.id) == ('count', True)
    await lose(world, recount)  # attempt 1 lost: retried (fresh)
    world.router.decide(begin('confirm'), ask('The count was lost. Again?'))
    await lose(world, await world.job(recount.id))  # attempt 2 lost: the router
    assert (await world.jobs(task_id))[-1].id == recount.id  # no confirm
    assert (await world.task(task_id)).state == 'waiting'
    rows = await decisions(world, task_id)
    assert rows[-2].verdict == (
        f'approval: confirm needs the approval of the newest count job, {str(recount.id)[:8]}, which is lost'
    )


async def test_an_approve_job_that_isnt_the_newest_finished_one_is_refused(world: World) -> None:
    """A9 (R33.2, R35): an `approve_job` of an older count, or of no job of the task, is refused, and R35's question
    names no job."""
    task_id, count = await counted(world)
    recount = await recounted(world, task_id)
    stranger = uuid4()
    world.router.decide(ask('Approve?', count.id), ask('Approve?', stranger))
    await world.run_job(recount, COUNT)
    rows = await decisions(world, task_id)
    assert rows[-2].verdict == f'template: approve_job {str(count.id)[:8]} is not the newest count job'
    assert rows[-1].verdict == f'template: approve_job {stranger} is not a job of the task'
    task = await world.task(task_id)
    assert (await world.messages(task_id))[-1].approves_job_id is None  # R35: no approval: verdict, nothing named
    assert task.question is not None
    assert '/approve' not in task.question


async def test_r35s_question_names_the_job_the_second_approval_verdict_lacked(world: World) -> None:
    """A9 (R35): a second `approval:` verdict names the newest count, with R34's last line, and an approval then
    starts `confirm`."""
    task_id, _count = await counted(world)
    recount = await recounted(world, task_id)
    world.router.decide(begin('forbidden'), begin('confirm'))
    await world.run_job(recount, COUNT)
    task = await world.task(task_id)
    assert task.question is not None
    assert task.question.endswith(f'\n\n/approve approves count job {str(recount.id)[:8]}; /reject rejects it.')
    assert (await world.messages(task_id))[-1].approves_job_id == recount.id
    world.router.decide(begin('confirm'))
    await answer(world, task_id)
    assert (await world.jobs(task_id))[-1].template == 'confirm'


async def test_a_first_approval_verdict_alone_names_nothing(world: World) -> None:
    """A9 (R35): an `approval:` verdict of the first call only names no job."""
    task_id, _count = await counted(world)
    recount = await recounted(world, task_id)
    world.router.decide(begin('confirm'), begin('forbidden'))
    await world.run_job(recount, COUNT)
    assert (await world.messages(task_id))[-1].approves_job_id is None


async def to_plan(world: World, **fields: Any) -> tuple[UUID, JobRow, JobRow]:
    """A software-change task with its spec approved and its plan finished, waiting for the plan's approval; `fields`
    change the task."""
    task_id, shape = await world.submit('software-change', 'Make srt session pull fail cleanly.', **fields)
    world.router.decide(ask('Do you approve the spec?', shape.id))
    await world.run_job(shape)
    world.router.decide(begin('plan'))
    await answer(world, task_id, text='go')
    plan = (await world.jobs(task_id))[-1]
    assert plan.template == 'plan'
    assert '## Notes from the router' not in (world.cluster.jobs[-1].prompt or '')
    world.router.decide(ask('Do you approve the plan?', plan.id))
    await world.run_job(plan)
    return task_id, shape, plan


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


async def test_a_replys_decision_starts_a_plan_that_resumes_the_newest_plan(world: World) -> None:
    """A9 (playbooks R9, D18): a reply's decision starts a plan that resumes the newest plan's session."""
    task_id, _shape, plan = await to_plan(world)
    world.router.decide(begin('plan'))
    await world.reply(task_id, 'Split step 2.')
    replan = (await world.jobs(task_id))[-1]
    spec = c.ClaudeJob.model_validate(replan.spec)
    assert (replan.template, replan.resumes_job_id, replan.session_id) == ('plan', plan.id, plan.session_id)
    assert spec.session == c.SessionSpec(mode='resume', source_session_id=plan.session_id)
    assert (spec.prompt or '').startswith('The user answered:\n\nSplit step 2.\n')


async def test_a_rejections_decision_starts_a_plan_that_resumes_the_rejected_plan(world: World) -> None:
    """A9 (playbooks R9, D18): plan resumes the newest plan's session on every decision, a rejection's included, and
    its prompt opens with the rejection's text."""
    task_id, _shape, plan = await to_plan(world)
    world.router.decide(begin('plan', notes='Smaller steps.'))
    await answer(world, task_id, approved=False, text='smaller steps')
    replan = (await world.jobs(task_id))[-1]
    spec = c.ClaudeJob.model_validate(replan.spec)
    assert (replan.template, replan.resumes_job_id, replan.session_id) == ('plan', plan.id, plan.session_id)
    assert spec.session == c.SessionSpec(mode='resume', source_session_id=plan.session_id)
    assert (spec.prompt or '').startswith('The user answered:\n\nsmaller steps\n')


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
    await world.run_job(asked)
    row = (await decisions(world, task_id))[-1]
    assert (row.action, row.verdict) == ('ask_user', 'ok')
    assert 'From the plan session:\n\nBecause the spec says so.' in ((await world.task(task_id)).question or '')
    await approve_after_the_answer(world, task_id, plan)


# --- results and costs (R11 to R18; A2) ---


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
    first `started` after that came late (R12): `after_end`, no `JobStatus`, and the job as it was."""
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
    world.publisher.events.clear()
    published = len(world.cluster.jobs)
    world.clock.advance(1)
    started = world.started(job)
    await world.result(started)
    assert await world.effect(started) == 'after_end'
    assert world.status_events(task_id) == []
    assert len(world.cluster.jobs) == published
    assert await world.job(job.id) == before


async def test_a_repeat_by_id_changes_nothing(world: World) -> None:
    """R4, contracts R10: a message takes effect once; a repeat of its ID changes nothing and is acknowledged."""
    task_id, job = await world.submit()
    started = world.started(job)
    await world.result(started)
    before = await world.job(job.id)
    log = await world.result(started)
    assert log == ['commit', 'ack', 'commit']  # R4; R30, R38: the decisions due read after the ack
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


R13_QUESTION = (
    'Job {job} attempt 1 was started twice, by w1 and w2, and both runs write its session. `kubectl --context microk8s '
    "-n factory get pod <worker>` shows whether a run still goes (a worker's name is its pod's name, k8s D11); once "
    'both have ended, reply, or cancel the task.'
)


async def test_a_job_started_twice_waits_with_r13s_question(world: World) -> None:
    """R13, R15, R17 (contracts R15): a second `started` records the second worker, and the running task waits with
    R13's question; the first run's end leaves it waiting, the second run's final message is `after_end` with its cost
    unrecorded, and a reply resumes the task."""
    task_id, job = await world.submit()
    await world.result(world.started(job, worker='w1'))
    await world.result(world.started(job, worker='w2'))
    task = await world.task(task_id)
    assert (task.state, task.question) == ('waiting', R13_QUESTION.format(job=str(job.id)[:8]))
    assert (await world.messages(task_id))[-1].kind == 'question'
    assert (await world.job(job.id)).second_worker == 'w2'
    await world.result(world.finished(job, cost=0.1))
    task = await world.task(task_id)
    assert (task.state, task.question, task.decision_due_at) == (
        'waiting',
        R13_QUESTION.format(job=str(job.id)[:8]),
        None,
    )
    final = world.failed(job, cost_usd=0.2)
    await world.result(final)
    assert await world.effect(final) == 'after_end'
    assert (await world.task(task_id)).cost_usd == pytest.approx(0.1)
    assert (await world.job(job.id)).cost_usd == pytest.approx(0.1)
    await world.reply(task_id)
    assert (await world.jobs(task_id))[-1].resumes_job_id == job.id


async def test_a_second_started_leaves_an_ended_task_as_it_is(world: World) -> None:
    """R13 (D32): a second `started` of a job of a task that is done records the second worker and leaves the task as
    it is, so a later reply still starts a stint."""
    task_id, job = await world.submit()
    await world.run_job(job)
    assert (await world.task(task_id)).state == 'done'
    world.publisher.events.clear()
    second = world.started(job, worker='w2')
    await world.result(second)
    assert await world.effect(second) == 'applied'
    assert (await world.job(job.id)).second_worker == 'w2'
    task = await world.task(task_id)
    assert (task.state, task.question) == ('done', None)
    assert world.status_events(task_id) == []
    await world.reply(task_id)
    assert (await world.task(task_id)).stint_started_at is not None


async def test_a_second_started_clears_a_decision_due(world: World) -> None:
    task_id, job = await world.submit('question')
    await world.result(world.started(job, worker='w1'))
    async with world.store.transaction() as tx:
        await tx.update_task(
            task_id,
            decision_due_at=world.clock(),
            decision_trigger={'kind': 'lost', 'job_id': str(job.id), 'attempt': 1},
        )
    await world.result(world.started(job, worker='w2'))
    task = await world.task(task_id)
    assert (task.state, task.decision_due_at) == ('waiting', None)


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


async def test_a_jobs_cost_is_the_own_cost_its_stream_gave(world: World) -> None:
    """R18, D30 (A2): a final message's `own_cost_usd` is the job's cost and is added to the task's; its `cost_usd`,
    for a resume the session's running total, is the job's `session_cost_usd`; a `finished` and a `failed` alike."""
    task_id, job = await world.submit()
    await world.result(world.started(job))
    await world.result(world.finished(job, cost=1.0))
    resume = await resumed(world, task_id)
    await world.result(world.started(resume))
    await world.result(world.finished(resume, cost=1.6, own_cost_usd=0.6))
    again = await resumed(world, task_id, 'Again.')
    await world.result(world.started(again))
    await world.result(world.failed(again, cost_usd=2.5, own_cost_usd=0.9))
    assert await own_costs(world, task_id) == [(1.0, 1.0), (1.6, 0.6), (2.5, 0.9)]


async def test_a_final_message_without_an_own_cost_records_no_cost(world: World) -> None:
    """R18 (contracts D14): an older worker's final message, without `own_cost_usd`: the job's total is recorded as
    `session_cost_usd`, its cost stays unset and the task's cost doesn't change, with no fallback."""
    task_id, job = await world.submit()
    await world.result(world.started(job))
    await world.result(world.finished(job, cost=1.0).model_copy(update={'own_cost_usd': None}))
    assert await own_costs(world, task_id) == [(1.0, None)]


async def test_a_session_found_missing_is_passed_over(world: World) -> None:
    task_id, job = await world.submit()
    await world.run_job(job)
    await world.reply(task_id)
    resume = (await world.jobs(task_id))[-1]
    await world.result(world.started(resume))
    await world.result(world.failed(resume, reason='session_restore', session=False))
    # the only reported session is missing: the next reply starts a new session (D10)
    await world.reply(task_id, 'Try again.')
    latest = c.ClaudeJob.model_validate((await world.jobs(task_id))[-1].spec)
    assert latest.session.mode == 'new'
    assert latest.prompt == 'Try again.'


async def test_the_spec_follows_the_spec_field(world: World) -> None:
    """R15, playbooks R10: shape's `spec` becomes the task's spec, and the input's."""
    task_id, shape = await world.submit('software-change', 'Make srt session pull fail cleanly.')
    assert (shape.template, (await world.task(task_id)).phase) == ('shape', 'shape')
    world.router.decide(ask('Do you approve the spec?', shape.id))
    await world.run_job(shape, {**sample('shape'), 'spec': '## The task\nA clean error.'})
    task = await world.task(task_id)
    assert task.spec == '## The task\nA clean error.'
    assert world.router.inputs()[-1]['task']['spec'] == '## The task\nA clean error.'
    assert task.question is not None
    assert task.question.startswith('Do you approve the spec?\n\nTwo questions.\n\n/approve approves shape job')


async def test_a_late_result_of_an_older_job_leaves_the_spec(world: World) -> None:
    """R15, playbooks D5 and R10: the spec is the newest value of a `spec_field`; a lost shape's late result, after a
    newer shape gave one, is recorded on its job and changes no spec."""
    task_id, lost = await world.submit('software-change', 'Make srt session pull fail cleanly.')
    await lose(world, lost)  # attempt 1 lost: retried (resume)
    world.router.decide(ask('The shape job was lost twice. Again?'))
    await lose(world, await world.job(lost.id))  # attempt 2 lost: the router asks
    world.router.decide(begin('shape'))
    await world.reply(task_id, 'Again.')
    newer = (await world.jobs(task_id))[-1]
    assert newer.id != lost.id
    world.router.decide(ask('Do you approve the spec?', newer.id))
    await world.run_job(newer, {**sample('shape'), 'spec': 'the newer spec'})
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
    task_id, lost = await world.submit('software-change', 'Make srt session pull fail cleanly.')
    await lose(world, lost)
    world.router.decide(ask('The shape job was lost twice. Again?'))
    await lose(world, await world.job(lost.id))
    world.router.decide(begin('research', params={'question': 'How does S3 fail?'}))
    await world.reply(task_id, 'Research first.')
    research = (await world.jobs(task_id))[-1]
    assert research.template == 'research'
    world.router.decide(ask('Research done. Shape again?'))
    await world.run_job(research)  # a newer job that finished, of a template without a `spec_field`
    calls = len(world.router.calls())
    late = world.finished(await world.job(lost.id), result={**sample('shape'), 'spec': 'the late spec'})
    await world.result(late)
    task = await world.task(task_id)
    assert (task.spec, task.state) == ('the late spec', 'waiting')
    assert len(world.router.calls()) == calls
    # The user approves that shape, and the plan reads its spec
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
    task_id, lost = await world.submit('software-change', 'Make srt session pull fail cleanly.')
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
    task_id, shape = await world.submit('software-change', 'Make srt session pull fail cleanly.')
    handed: list[Any] = []
    mark_due = world.orch._mark_due

    async def spy(tx: Any, fx: Any, task: Any, trigger: dict[str, Any]) -> Any:
        handed.append(task)
        return await mark_due(tx, fx, task, trigger)

    monkeypatch.setattr(world.orch, '_mark_due', spy)
    world.router.decide(ask('Do you approve the spec?', shape.id))
    await world.run_job(shape, {**sample('shape'), 'spec': 'The spec\x00 here.'})
    assert [task.spec for task in handed] == ['The spec� here.']
    assert (await world.task(task_id)).spec == 'The spec� here.'


async def test_a_question_with_a_nul_gives_a_status_event_with_u_fffd(world: World) -> None:
    """store R12a, orchestrator R22: a question with a NUL that reaches `_set_task` gives a `TaskStatus` whose
    `question` holds U+FFFD, as the stored task and message do. The router's own question is the one that can: a
    result's `questions` reach the question read back from the store, which replaced the NUL already."""
    task_id, count = await world.submit('test-flow')
    world.router.decide(ask('Which count?\x00'))
    await world.run_job(count, COUNT)
    assert world.task_statuses(task_id)[-1] == ('waiting', 'Which count?�')
    assert (await world.task(task_id)).question == 'Which count?�'
    assert (await world.messages(task_id))[-1].text == 'Which count?�'


# --- lost jobs and retries (R19, R29; A3, A10) ---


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


async def test_a_fresh_retry(world: World) -> None:
    task_id, count = await world.submit('test-flow')
    world.publisher.events.clear()
    calls = len(world.router.calls())
    await lose(world, count)
    row = await world.job(count.id)
    spec = c.ClaudeJob.model_validate(row.spec)
    assert (row.state, row.attempt, spec.attempt) == ('queued', 2, 2)
    assert spec.session.mode == 'new'
    assert spec.session.session_id != count.session_id
    assert row.session_id == spec.session.session_id
    assert (row.started_at, row.ended_at, row.lease_until, row.worker) == (None,) * 4
    assert row.published_at is not None  # published after the commit (R20)
    assert world.cluster.jobs[-1] == spec
    assert spec.created_at == world.cluster.jobs[-1].created_at
    states = [(e.state, e.attempt) for e, _ in world.publisher.events if isinstance(e, c.JobStatus)]
    assert states == [('running', 1), ('lost', 1), ('queued', 2)]
    assert (await world.task(task_id)).state == 'running'
    assert len(world.router.calls()) == calls  # code, not the router (D12)
    # attempt 1's late message is stale; attempt 2 runs on
    late = world.finished(count, attempt=1, result=COUNT)
    await world.result(late)
    assert await world.effect(late) == 'stale_attempt'
    world.router.decide(ask('Approve?', count.id))
    await world.run_job(await world.job(count.id), COUNT)
    assert (await world.task(task_id)).state == 'waiting'


async def test_a_resume_retry_and_attempt_2_lost_goes_to_the_router(world: World) -> None:
    task_id, shape = await world.submit('software-change', 'Make srt session pull fail cleanly.')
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
    """A10, R29 (R20, R22): attempt 1 left every field R29 names set, a second worker among them (seeded: through
    messages, a job started twice puts its task into waiting, R13, and R19 retries no waiting task's job). The sweep's
    retry gives attempt 2, `queued`, with the new spec and session; its publication is attempt 2's own (R20), and the
    start, end, lease, heartbeat, worker and second worker are gone; `JobStatus` (`queued`, attempt 2), the
    spec published, the task as it was, the router not called."""
    task_id, job = await world.submit(playbook, text)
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
            second_worker='w2',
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
        row.second_worker,
    )
    assert reset == (None,) * 6
    states = [(e.state, e.attempt) for e, _ in world.publisher.events if isinstance(e, c.JobStatus)]
    assert states == [('lost', 1), ('queued', 2)]
    assert world.cluster.jobs[-1] == spec
    task = await world.task(task_id)
    fields = ('state', 'phase', 'question', 'decision_due_at', 'decision_trigger')
    assert [getattr(task, f) for f in fields] == [getattr(before, f) for f in fields]
    assert task.state == 'running'
    assert len(world.router.calls()) == calls


async def test_retry_none_goes_to_the_router(world: World) -> None:
    task_id, count = await count_finished(world)
    world.router.decide(ask('Approve?', count.id))
    await world.run_job(count, COUNT)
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
    task_id, job = await world.submit('question')
    await world.result(world.started(job, worker='w1'))
    await world.result(world.started(job, worker='w2'))
    assert (await world.task(task_id)).state == 'waiting'
    world.cluster.jobs.clear()
    calls = len(world.router.calls())
    world.clock.advance(LEASE.total_seconds() + 1)
    await world.orch.tick()
    row = await world.job(job.id)
    assert (row.state, row.attempt) == ('lost', 1)
    task = await world.task(task_id)
    assert (task.state, task.decision_due_at) == ('waiting', None)
    assert world.cluster.jobs == []
    assert len(world.router.calls()) == calls


# --- the sweep and the fresh lease (R2 to R5, R19, R19a, R20 to R21a, D8, D9; A3, A4) ---


async def test_a_job_not_created_stays_unpublished_for_the_sweep(world: World) -> None:
    """R20, R21, D7: a `FactoryJob` not created leaves its job for the next sweep."""
    world.cluster.down = True
    _task_id, job = await world.submit()
    assert (await world.job(job.id)).published_at is None
    await world.orch.tick()
    assert (await world.job(job.id)).published_at is None
    world.cluster.down = False
    await world.orch.tick()
    assert (await world.job(job.id)).published_at is not None
    assert [j.job_id for j in world.cluster.jobs] == [job.id]


async def test_a_create_whose_record_fails_goes_out_again_in_the_sweep(world: World) -> None:
    """R20, D7, R19a: the `FactoryJob` is created, but its creation can't be recorded: the job stays unpublished, the
    database failure stops the sweep, and once the fresh lease brings the sweep back the create goes out again (D35: one
    that exists already counts as created)."""
    task_id = await world.new_task()
    create = world.cluster.create

    async def then_the_database_fails(job: c.ClaudeJob) -> None:
        await create(job)
        world.store.unavailable = StoreUnavailableError('down')

    world.cluster.create = then_the_database_fails  # type: ignore[method-assign]
    await world.created(task_id)
    world.cluster.create = create  # type: ignore[method-assign]
    world.store.unavailable = None
    [job] = await world.jobs(task_id)
    assert (job.state, job.published_at, len(world.cluster.jobs)) == ('queued', None, 1)
    assert world.orch.needs_fresh_lease
    await world.orch.tick()  # the fresh lease (R19a)
    await world.orch.tick()  # the sweep, which creates it again (R21)
    assert [j.job_id for j in world.cluster.jobs] == [job.id, job.id]
    assert (await world.job(job.id)).published_at is not None


async def test_the_unpublished_jobs_go_out_at_start_oldest_first(tmp_path: Path) -> None:
    """R1, R21: the jobs whose `FactoryJob` isn't created yet, oldest first."""
    w = World(tmp_path)
    w.cluster.down = True
    _first, job1 = await w.submit()
    _second, job2 = await w.submit()
    w.cluster.down = False
    restarted = w.orchestrator()
    await restarted.start()
    assert [j.job_id for j in w.cluster.jobs] == [job1.id, job2.id]


STALE = 'version: Input should be 1'  # what validation_errors makes of a spec of contract version 2


async def stored_by_an_older_image(w: World, job: JobRow) -> None:
    """The job's stored spec no longer validates as a `ClaudeJob`."""
    async with w.store.transaction() as tx:
        await tx.update_job(job.id, spec={**job.spec, 'version': 2})


async def unpublished(w: World) -> tuple[UUID, JobRow]:
    w.cluster.down = True
    task_id, job = await w.submit()
    w.cluster.down = False
    return task_id, job


async def test_a_stored_spec_that_no_longer_validates_fails_at_start(tmp_path: Path) -> None:
    """Orchestrator R21a, at start (R1)."""
    w = World(tmp_path)
    task_id, stale = await unpublished(w)
    _other, valid = await unpublished(w)
    await stored_by_an_older_image(w, stale)
    w.publisher.events.clear()
    await w.orchestrator().start()
    assert [j.job_id for j in w.cluster.jobs] == [valid.id]
    row = await w.job(stale.id)
    assert (row.state, row.failure_reason, row.failure_detail, row.published_at) == (
        'failed',
        'invalid_spec',
        STALE,
        None,
    )
    assert row.ended_at is not None
    question = f"The job job {str(stale.id)[:8]} couldn't be started: its stored spec no longer validates: {STALE}."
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
    await world.run_job(job)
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
        f"The job {str(job.id)[:8]} couldn't be started: its stored spec no longer validates: x."
    )


async def test_the_fresh_lease_at_start(tmp_path: Path) -> None:
    w = World(tmp_path)
    await w.start()
    _task_id, job = await w.submit()
    await w.result(w.started(job))
    w.clock.advance(3600)  # the orchestrator was down for an hour
    restarted = w.orchestrator()
    await restarted.start()
    row = await w.job(job.id)
    assert row.lease_until is not None
    assert row.lease_until > w.clock.at + LEASE - timedelta(seconds=1)
    await restarted.tick()
    assert (await w.job(job.id)).state == 'running'  # never lost for the time it was down (D8)


async def test_a_sweep_failure_that_isnt_the_databases_keeps_the_sweep_on(
    world: World, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """R19, R19a: an error in the sweep that isn't a database failure is logged, and the sweep stays on: the next one
    runs."""
    _task_id, job = await world.submit()
    await world.result(world.started(job))
    sweep = world.orch._sweep

    async def broken(tx: Any, fx: Any) -> None:
        raise RuntimeError('a bug')

    monkeypatch.setattr(world.orch, '_sweep', broken)
    world.clock.advance(LEASE.total_seconds() + 1)
    with caplog.at_level(logging.ERROR, logger=CORE_LOG):
        await world.orch.tick()
    assert [r.message for r in caplog.records if r.name == CORE_LOG] == ['the sweep failed']
    assert not world.orch.needs_fresh_lease
    assert (await world.job(job.id)).state == 'running'
    monkeypatch.setattr(world.orch, '_sweep', sweep)
    await world.orch.tick()
    assert (await world.job(job.id)).state == 'lost'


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
    """R2, R30, R38: the unit's commit, its jobs and events, its ack; then the decisions due, read, each under the lock:
    its read, the transaction that applies it, its job, the job's confirm, its events."""
    task_id, job = await world.submit()
    await world.result(world.started(job))
    log = await world.result(world.finished(job))
    assert log == ['commit', 'event job_status 3', 'ack', 'commit', 'commit', 'commit', 'event task_status 4']
    _, log = await world.reply(task_id)
    new = (await world.jobs(task_id))[-1]
    assert log == [
        'commit',
        'event task_status 5',
        'ack',
        'commit',
        'commit',
        'commit',
        f'factoryjob {str(new.id)[:8]}',
        'commit',
        'event job_status 6',
    ]
    seqs = [e[1] for e in world.status_events(task_id)]
    assert seqs == sorted(seqs)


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


async def test_a_reconnect_restores_both_consumers(tmp_path: Path) -> None:
    """R1, R19a: aio-pika's robust channel restores only the queues declared on it: a queue only looked up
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


# --- decisions (R24 to R38, R41; A7, A8, A12, A13) ---


async def test_test_flow_end_to_end(world: World) -> None:
    """orchestrator I11 offline: count, the question naming the count job, the approval, confirm, complete; every
    decision recorded with its input, its playbook, versions, model, verdict and cost, and the cost the task's."""
    task_id, count = await world.submit('test-flow')
    assert (count.template, (await world.task(task_id)).phase) == ('count', 'count')
    world.router.decide(ask('Do you approve the count of 3?', count.id))
    await world.run_job(count, COUNT, cost=0.02)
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
    spec = world.cluster.jobs[-1]
    assert spec.job_id == confirm.id
    assert 'counted 3 files' in (spec.prompt or '')
    world.router.decide(COMPLETE)
    await world.run_job(confirm, {'ok': True})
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
    assert first.trigger.kind == 'result'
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
    task_id, job = await world.submit('question', 'What does the operator do?')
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
    task_id, job = await world.submit('question', 'What does the operator do?')
    world.router.decide(ask('Is that enough?'))
    await world.run_job(job, {'answer': 'It starts workers.'})
    task = await world.task(task_id)
    assert task.question == 'Is that enough?\n\nIt starts workers.'
    question = (await world.messages(task_id))[-1]
    assert question.approves_job_id is None  # R34: it asks for no approval
    assert world.task_statuses(task_id)[-1] == ('waiting', task.question)  # A7: its TaskStatus (R22, R34)


def test_a_user_field_value_as_it_stands() -> None:
    assert user_words('text') == 'text'
    assert user_words(['Which branch?', 'Which test?']) == '- Which branch?\n- Which test?'
    assert user_words({'a': 1}) == '{\n  "a": 1\n}'
    assert user_words([]) is None
    assert user_words('') is None
    assert user_words(None) is None


async def test_each_change_stores_its_triggers_kind(world: World) -> None:
    """store R18 (orchestrator R8, R9, R15, R19, R26, R30): a result's, a rejection's, a reply's, an approval's and a
    loss's trigger, each with what it names, as each decision records it."""
    task_id, count = await count_finished(world)
    world.router.decide(ask('Approve?', count.id), ask('Approve now?', count.id), ask('And now?', count.id))
    await world.result(world.started(count))
    finished = world.finished(count, result=COUNT)
    await world.result(finished)
    rejection_id, rejection = await answer(world, task_id, approved=False)
    reply_id, _ = await world.reply(task_id, 'Count again?')
    world.router.decide(begin('confirm'))
    approval_id, approval = await answer(world, task_id)
    confirm = (await world.jobs(task_id))[-1]
    world.router.decide({'action': 'fail', 'reason': 'confirm was lost'})
    await lose(world, confirm)
    triggers = [r.trigger for r in await decisions(world, task_id)]
    assert triggers[2].received_id is not None  # the reply's command, which World.reply makes
    assert triggers == [
        Trigger(kind='result', received_id=finished.message_id, job_id=count.id, attempt=1),
        Trigger(kind='rejection', received_id=rejection.command_id, message_id=rejection_id),
        Trigger(kind='reply', received_id=triggers[2].received_id, message_id=reply_id),
        Trigger(kind='approval', received_id=approval.command_id, message_id=approval_id),
        Trigger(kind='lost', job_id=confirm.id, attempt=1),
    ]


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
    await world.run_job(count, COUNT)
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
    await world.run_job(count, COUNT)
    first = (await decisions(world, task_id))[0]
    assert (first.verdict, first.failure) == ('call: stopped after 1 s', 'stopped after 1 s')


async def test_a_second_broken_decision_waits_with_both_verdicts(world: World) -> None:
    task_id, count = await count_finished(world)
    world.router.decide(begin('forbidden'), begin('forbidden'), cost=0.003)
    await world.run_job(count, COUNT, cost=0.02)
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
    assert world.task_statuses(task_id)[-1] == ('waiting', task.question)  # R22, R35


async def test_the_limit_guard(world: World) -> None:
    task_id, count = await count_finished(world)
    world.router.decide(ask('Approve?', count.id))
    await world.run_job(count, COUNT)
    async with world.store.transaction() as tx:
        await tx.update_task(task_id, cost_usd=1.0)  # test-flow's $1
    world.router.decide(begin('confirm'), COMPLETE)
    await answer(world, task_id)
    rows = await decisions(world, task_id)
    assert rows[-2].verdict.startswith('limit: the stint cost $1.00')  # R33.3, R41: the first stint, from the start
    assert (await world.task(task_id)).state == 'done'


async def test_the_render_guard(world: World) -> None:
    """R33.5: a job above 256 KiB doesn't render; the decision goes back to the router."""
    task_id, job = await world.submit('question', 'What does the operator do?')
    world.router.decide(COMPLETE)
    await world.run_job(job, {'answer': 'It starts workers.'})
    big = message_row(task_id, world.clock(), kind='reply', text='x' * (256 * 1024 + 10))  # past the API's check
    async with world.store.transaction() as tx:
        await tx.insert_message(big)
    world.router.decide(begin('answer'), {'action': 'fail', 'reason': 'too big'})
    await world.command(c.UserMessage(**world.cmd(task_id), user_message_id=big.id))
    rows = await decisions(world, task_id)
    assert rows[-2].verdict.startswith('render: the job spec of answer is ')
    assert rows[-2].verdict.endswith('above 262144 (256 KiB)')
    assert (await world.task(task_id)).state == 'failed'


async def test_the_mr_guard_refuses_complete_and_shows_in_the_input(world: World) -> None:
    """orchestrator I13 offline: `mr`'s result names ENG-1, a `complete` is refused twice, the task waits, the input
    shows the violation."""
    task_id, step = await world.submit('test-guards', 'start mr with the title Fix ENG-1 in the test')
    world.router.decide(begin('mr', params={'title': 'Fix ENG-1 in the test'}))
    await world.run_job(step, {'done': True})
    mr = (await world.jobs(task_id))[-1]
    assert (mr.template, mr.params) == ('mr', {'title': 'Fix ENG-1 in the test'})
    assert 'Fix ENG-1 in the test' in (world.cluster.jobs[-1].prompt or '')
    world.router.decide(COMPLETE, COMPLETE)
    await world.run_job(mr, {'mr_title': 'Fix ENG-1 in the test'})
    task = await world.task(task_id)
    assert task.state == 'waiting'
    verdict = f'mr: job {str(mr.id)[:8]} (mr): mr_title names ENG-1'
    assert task.question is not None
    assert f'1. {verdict}. 2. {verdict}.' in task.question
    data = world.router.inputs()[-2]
    assert data['mr_guard'] == {
        'job_id': str(mr.id),
        'template': 'mr',
        'verdict': 'violation',
        'violations': ['mr_title names ENG-1'],
    }


@pytest.mark.parametrize(
    ('own', 'closes', 'violation'),
    [
        ('ENG-7', 'ENG-7', None),
        ('ENG-7', 'ENG-8', 'mr_description names ENG-8'),
        (None, 'ENG-7', 'mr_description names ENG-7'),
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
    await world.run_job(implement, sample('implement') | {'mr_description': f'What and why.\n\nCloses {closes}'})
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


async def test_without_linear_keys_the_mr_guard_finds_no_issue(tmp_path: Path) -> None:
    """orchestrator R36, D34: with no keys, `mr`'s result naming ENG-1 gets the verdict `ok`, and the first `complete`
    is applied."""
    world = World(tmp_path, linear_keys=())
    await world.start()
    task_id, step = await world.submit('test-guards', 'start mr with the title Fix ENG-1 in the test')
    world.router.decide(begin('mr', params={'title': 'Fix ENG-1 in the test'}))
    await world.run_job(step, {'done': True})
    mr = (await world.jobs(task_id))[-1]
    world.router.decide(COMPLETE)
    await world.run_job(mr, {'mr_title': 'Fix ENG-1 in the test'})
    assert world.router.inputs()[-1]['mr_guard'] == {
        'job_id': str(mr.id),
        'template': 'mr',
        'verdict': 'ok',
        'violations': [],
    }
    assert (await world.task(task_id)).state == 'done'


def test_an_orchestrator_built_without_linear_keys_has_none() -> None:
    """orchestrator D34."""
    orchestrator = Orchestrator(
        MemoryStore(), MagicMock(), playbooks={}, call=AsyncMock(), factory_jobs=FakeFactoryJobs(), s3=MagicMock()
    )
    assert orchestrator.linear_keys == ()


async def test_a_template_the_playbook_doesnt_allow_twice(world: World) -> None:
    """orchestrator I12 offline: `start forbidden`, refused twice, the task waits with both verdicts."""
    task_id, step = await world.submit('test-guards', 'start forbidden')
    world.router.decide(begin('forbidden'), begin('forbidden'))
    await world.run_job(step, {'done': True})
    task = await world.task(task_id)
    assert task.state == 'waiting'
    assert task.question is not None
    assert task.question.startswith("The router's decisions broke the guards twice: 1. template: 'forbidden'")


async def test_a_jobs_budget_is_what_is_left_of_the_stints(world: World) -> None:
    """A12, A14 (R37, R41): a job's budget, in the task's first stint and in the stint a reply to it started."""
    task_id, job = await world.submit('question')
    assert c.ClaudeJob.model_validate(job.spec).limits.max_budget_usd == 10.0  # question's $10, nothing spent
    await world.run_job(job, {'answer': 'a'}, cost=9.5)
    world.router.decide(begin('answer'), cost=0.25)
    await world.reply(task_id, 'More?')
    spec = c.ClaudeJob.model_validate((await world.jobs(task_id))[-1].spec)
    assert spec.limits.max_budget_usd == pytest.approx(10 - 0.25)
    assert (await world.task(task_id)).cost_usd == pytest.approx(9.5 + ROUTER + 0.25)  # the total (R18)


async def test_an_input_that_cannot_be_shrunk_is_a_failed_call(world: World) -> None:
    """R31: the stub is never called; both calls fail, and the task waits."""
    task_id, job = await world.submit('question')
    world.router.decide(COMPLETE)
    await world.run_job(job, {'answer': 'a'})
    async with world.store.transaction() as tx:
        for _ in range(250):
            await tx.insert_message(message_row(task_id, world.clock(), kind='reply', text='m' * 600))
    calls = len(world.router.calls())
    await world.reply(task_id, 'And?')
    assert len(world.router.calls()) == calls
    rows = await decisions(world, task_id)
    assert [r.verdict for r in rows[-2:]] == ['call: the input is above 100,000 characters'] * 2
    assert rows[-1].input['shrunk']


async def test_the_orchestrators_call(world: World) -> None:
    """R32 as the orchestrator makes it: the playbook's router model, the token, the frame and the input."""
    task_id, job = await world.submit('question')
    await world.run_job(job, {'answer': 'a'})
    [record] = world.router.calls()
    argv = record['argv']
    assert argv[argv.index('--model') + 1] == 'claude-haiku-5-5'
    assert argv[argv.index('--json-schema') + 1] == DECISION_SCHEMA_JSON
    assert record['env']['CLAUDE_CODE_OAUTH_TOKEN'] == 'oauth-secret'  # noqa: S105 (the fake's)
    assert record['home_entries'] == ['.claude.json']
    assert record['stdin'].startswith("# The factory's router")
    assert world.router.inputs()[0] == (await decisions(world, task_id))[0].input  # the stored input is what was sent


async def test_a_decision_extends_the_leases_by_its_hold(world: World) -> None:
    """D13, R30: every running job's lease moves by the time the decision held the lock."""
    _running_task, running = await world.submit('question')
    await world.result(world.started(running))
    lease = (await world.job(running.id)).lease_until
    deciding, job = await world.submit('question')
    world.call_takes = 90
    await world.run_job(job, {'answer': 'a'})
    assert lease is not None
    moved = (await world.job(running.id)).lease_until
    assert moved is not None
    assert timedelta(seconds=90) <= moved - lease < timedelta(seconds=91)
    assert (await world.task(deciding)).state == 'done'


async def test_a_decision_due_left_by_a_crash_is_taken_at_start_and_in_the_sweep(world: World) -> None:
    """R38: a decision due found at start (after the consumers start) or in a sweep is taken; one a cancel cleared in
    between is not."""
    task_id, job = await world.submit('question')
    await world.run_job(job, {'answer': 'a'})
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


async def test_a_decision_due_no_longer_due_when_its_turn_comes_is_not_taken(world: World) -> None:
    """R38: each decision due is taken only while it is still due: the second task, cancelled during the first's call
    (as a message in between would cancel it, R10), gets no call and stays as the cancel left it."""
    started = [await world.submit('question') for _ in range(2)]
    for _task_id, job in started:
        await world.run_job(job, {'answer': 'a'})
    for task_id, job in started:
        due = {'kind': 'result', 'received_id': str(uuid4()), 'job_id': str(job.id), 'attempt': 1}
        async with world.store.transaction() as tx:
            await tx.update_task(task_id, state='running', decision_due_at=world.clock(), decision_trigger=due)
        world.clock.advance(1)
    (first, _), (second, _) = started

    async def cancel_the_second() -> None:
        world.during_call = None
        async with world.store.transaction() as tx:
            await tx.update_task(second, state='cancelled', decision_due_at=None, decision_trigger=None)

    world.during_call = cancel_the_second
    calls = len(world.router.calls())
    await world.orch.take_due()
    assert len(world.router.calls()) == calls + 1
    assert [(await world.task(t)).state for t in (first, second)] == ['done', 'cancelled']
    assert (await world.task(second)).decision_due_at is None


async def test_no_decision_due_is_taken_while_the_sweep_is_off(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    """R38, D29: a database failure in one decision due stops the sweep (R19a), and the next decision due waits for the
    fresh lease, though the database is back at once; so does every decision due while the broker is gone."""
    started = [await world.submit('question') for _ in range(2)]
    for (_task_id, job), answer_ in zip(started, ('a', 'b'), strict=True):
        await world.run_job(job, {'answer': answer_})
    tasks = []
    for task_id, job in started:  # both due once both finished: a message's unit takes the decisions due (R30)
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


async def test_an_error_in_a_decision_puts_the_task_into_waiting(world: World) -> None:
    """R30: its playbook no longer loaded."""
    task_id, job = await world.submit('question')
    await world.run_job(job, {'answer': 'a'})
    async with world.store.transaction() as tx:
        await tx.update_task(
            task_id,
            playbook='gone',
            state='running',
            decision_due_at=world.clock(),
            decision_trigger={'kind': 'lost', 'job_id': str(job.id), 'attempt': 1},
        )
    await world.orch.take_due()
    task = await world.task(task_id)
    assert task.state == 'waiting'
    assert task.question == (
        "The router's decision failed: LookupError: playbook gone is not loaded. Reply, or cancel the task."
    )
    assert task.decision_due_at is None
    assert (await world.messages(task_id))[-1].kind == 'question'
    assert world.task_statuses(task_id)[-1] == ('waiting', task.question)  # R22, R30


async def test_a_database_failure_in_a_decision_leaves_it_due(world: World) -> None:
    """R30: it counts as an outage (R19a), and R38 takes the decision up again."""
    task_id, job = await world.submit('question')

    async def fail() -> None:
        world.store.unavailable = ConnectionError('gone')

    world.during_call = fail
    await world.run_job(job, {'answer': 'a'})
    world.store.unavailable = None
    world.during_call = None
    task = await world.task(task_id)
    assert (task.state, task.decision_due_at is not None) == ('running', True)
    assert world.orch.needs_fresh_lease
    await world.orch.tick()  # the fresh lease
    await world.orch.tick()  # the sweep, then the decision due
    assert (await world.task(task_id)).state == 'done'


async def test_a_failure_to_record_a_failed_decision_is_logged(
    world: World, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """R30: a decision that fails, and whose question can't be recorded since the database failed meanwhile: both are
    logged, the decision stays due for R38, and the database failure stops the sweep (R19a)."""
    task_id, job = await world.submit('question')

    async def failing(task: UUID, started: datetime) -> None:
        world.store.unavailable = StoreUnavailableError('down')
        raise RuntimeError('a bug in the decision')

    monkeypatch.setattr(world.orch, '_decide', failing)
    with caplog.at_level(logging.ERROR, logger=CORE_LOG):
        await world.run_job(job, {'answer': 'a'})
    world.store.unavailable = None
    messages = [r.message for r in caplog.records if r.name == CORE_LOG]
    assert [m.split(':')[1].strip() for m in messages] == [
        'the decision failed',
        'recording the failed decision failed',
    ]
    assert world.orch.needs_fresh_lease
    task = await world.task(task_id)
    assert (task.state, task.decision_due_at is not None) == ('running', True)


# --- the first job's render and the credential (R7, D29, R40; A13) ---


async def test_a_cancel_stored_before_task_created_stays_out_of_the_first_prompt(world: World) -> None:
    """orchestrator R7, D29: the API stores a cancel's message for a running task (api R11); one stored before
    `task_created` is taken isn't the task's text, so shape's prompt, which lists every message, doesn't show it."""
    task_id = await world.new_task('software-change', 'Count the specs.')
    cancel = message_row(task_id, world.clock(), kind='cancel', text='Stop it.')
    async with world.store.transaction() as tx:
        await tx.insert_message(cancel)
    await world.created(task_id)
    [first] = await world.jobs(task_id)
    prompt = c.ClaudeJob.model_validate(first.spec).prompt
    assert 'Count the specs.' in prompt
    assert 'Stop it.' not in prompt


OTHERS = 'GITHUB_TOKEN=gh-1\nGITLAB_TOKEN=gl-2\nX_BEARER_TOKEN=x-4\n'  # the file's other variables
BOTH = 'CLAUDE_CODE_OAUTH_TOKEN and ANTHROPIC_API_KEY'


@pytest.mark.parametrize(
    ('lines', 'expected'),
    [
        ('CLAUDE_CODE_OAUTH_TOKEN=oa-3\n', ('CLAUDE_CODE_OAUTH_TOKEN', 'oa-3')),
        ('ANTHROPIC_API_KEY=sk-5\n', ('ANTHROPIC_API_KEY', 'sk-5')),
        ('CLAUDE_CODE_OAUTH_TOKEN=oa-3\nANTHROPIC_API_KEY=\n', ('CLAUDE_CODE_OAUTH_TOKEN', 'oa-3')),
        ('CLAUDE_CODE_OAUTH_TOKEN=\nANTHROPIC_API_KEY=sk-5\n', ('ANTHROPIC_API_KEY', 'sk-5')),
        ('CLAUDE_CODE_OAUTH_TOKEN=oa-3\nANTHROPIC_API_KEY=sk-5\n', f'sets both of {BOTH}'),
        ('', f'sets neither of {BOTH}'),
        ('CLAUDE_CODE_OAUTH_TOKEN=\nANTHROPIC_API_KEY=\n', f'sets neither of {BOTH}'),
    ],
)
def test_exactly_one_credential_is_read_and_never_logged(
    tmp_path: Path, caplog: pytest.LogCaptureFixture, lines: str, expected: tuple[str, str] | str
) -> None:
    """orchestrator R40, D19: beside the file's other variables, each credential alone, each beside the other set empty,
    both, neither, and both empty."""
    env = tmp_path / '.env.docker'
    env.write_text(OTHERS + lines)
    base = OPERATOR_ENV | {'FACTORY_ENV_FILE': str(env)}
    caplog.set_level(logging.DEBUG)
    if isinstance(expected, tuple):
        assert credentials(Config.from_env(base)) == expected
        message = ''
    else:
        with pytest.raises(SystemExit, match=expected) as raised:
            credentials(Config.from_env(base))
        message = str(raised.value)
        assert message == f'the env file {env} {expected}; it must set exactly one (an empty value counts as unset)'
    for secret in ('gh-1', 'gl-2', 'oa-3', 'sk-5', 'x-4'):
        assert secret not in caplog.text
        assert secret not in message


# --- start and readiness (R1, R7, R42; A13, A15) ---


def test_the_configuration(tmp_path: Path) -> None:
    """R1, R40: FACTORY_ENV_FILE is required, the defaults as R1 names; D34: no Linear keys by default. From M8 the
    bucket, `AWS_REGION` (eu-central-1 when unset or empty) and the role, none by default (D43)."""
    base = OPERATOR_ENV | {'FACTORY_ENV_FILE': str(tmp_path / 'env')}
    config = Config.from_env(base)
    assert (config.linear_keys, config.router_timeout_s, config.sweep_s) == ((), 60.0, 30.0)
    assert str(config.playbooks_dir) == '/opt/factory/playbooks'
    assert (config.bucket, config.region, config.role_arn) == ('factory-test', 'eu-central-1', '')
    assert Config.from_env(base | {'AWS_REGION': ''}).region == 'eu-central-1'
    aws = Config.from_env(base | {'AWS_REGION': 'eu-west-1', 'FACTORY_AWS_ROLE_ARN': 'arn:aws:iam::1:role/r'})
    assert (aws.region, aws.role_arn) == ('eu-west-1', 'arn:aws:iam::1:role/r')
    for none in ('', ' , '):
        assert Config.from_env(base | {'FACTORY_LINEAR_KEYS': none}).linear_keys == (), none
    other = Config.from_env(base | {'FACTORY_LINEAR_KEYS': 'ENG, OPS'})
    assert other.linear_keys == ('ENG', 'OPS')
    with pytest.raises(SystemExit, match='FACTORY_ENV_FILE'):
        Config.from_env({k: v for k, v in base.items() if k != 'FACTORY_ENV_FILE'})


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
    env = OPERATOR_ENV | {
        'DATABASE_URL': 'postgresql://nowhere',
        'AMQP_URL': 'amqp://admin:x@nowhere/',
        'FACTORY_ENV_FILE': str(tmp_path / 'env'),
        'FACTORY_PLAYBOOKS_DIR': str(tmp_path / 'playbooks'),
    }
    with pytest.raises(SystemExit, match=r'a playbook fails its checks: .*broken/playbook\.md'):
        await run(env)
    (bad / 'playbook.md').unlink()
    bad.rmdir()
    with pytest.raises(SystemExit, match=r'CLAUDE_CODE_OAUTH_TOKEN and ANTHROPIC_API_KEY|cannot be read'):
        await run(env)
    assert not ready.exists()


@pytest.mark.parametrize(
    'lines',
    [
        'CLAUDE_CODE_OAUTH_TOKEN=oa-1\nANTHROPIC_API_KEY=sk-2\n',
        '',
        'CLAUDE_CODE_OAUTH_TOKEN=\nANTHROPIC_API_KEY=\n',
        'GITHUB_TOKEN=gh-3\n',
    ],
)
async def test_a_doubled_or_missing_credential_stops_the_start(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, lines: str
) -> None:
    """R1, R40, R42: the built-in playbooks, and an env file with both credentials, neither, both empty, or only another
    variable."""
    ready = tmp_path / 'ready'
    monkeypatch.setattr(orchestrator_main, 'READY_FILE', ready)
    connected: list[str] = []

    async def connect(url: str) -> MemoryStore:
        connected.append(url)
        return MemoryStore()

    monkeypatch.setattr(PgStore, 'connect', connect)
    env_file = tmp_path / '.env.docker'
    env_file.write_text(lines)
    env = OPERATOR_ENV | {
        'DATABASE_URL': 'postgresql://nowhere',
        'AMQP_URL': 'amqp://admin:x@nowhere/',
        'FACTORY_ENV_FILE': str(env_file),
        'FACTORY_PLAYBOOKS_DIR': str(PLAYBOOKS),
    }
    with pytest.raises(SystemExit, match=BOTH) as raised:
        await run(env)
    for secret in ('oa-1', 'sk-2', 'gh-3'):
        assert secret not in str(raised.value)
    assert connected == []
    assert not ready.exists()


async def test_a_name_in_both_directories_stops_the_start(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """R1, R42 (playbooks R1, R5): a built-in name copied into a workspace."""
    import shutil

    ready = tmp_path / 'ready'
    workspace = tmp_path / 'conf' / 'playbooks'
    monkeypatch.setattr(orchestrator_main, 'READY_FILE', ready)
    monkeypatch.setattr(orchestrator_main, 'WORKSPACE_PLAYBOOKS_DIR', workspace)
    shutil.copytree(PLAYBOOKS / 'question', workspace / 'question')
    env = OPERATOR_ENV | {
        'DATABASE_URL': 'postgresql://nowhere',
        'AMQP_URL': 'amqp://admin:x@nowhere/',
        'FACTORY_ENV_FILE': str(tmp_path / 'env'),
        'FACTORY_PLAYBOOKS_DIR': str(PLAYBOOKS),
    }
    with pytest.raises(SystemExit, match='a playbook fails its checks') as raised:
        await run(env)
    assert str(workspace / 'question') in str(raised.value)
    assert str(PLAYBOOKS / 'question') in str(raised.value)
    assert not ready.exists()


@pytest.mark.parametrize('workspace', ['the fixture workspace', 'missing'])
@pytest.mark.parametrize(
    'credential', [('CLAUDE_CODE_OAUTH_TOKEN', 'oa-1'), ('ANTHROPIC_API_KEY', 'sk-1')], ids=['token', 'api key']
)
async def test_the_ready_file_once_the_consumers_run(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    workspace: str,
    credential: tuple[str, str],
) -> None:
    """R42, R1, k8s D29: the start runs (the in-memory store, a broker connection that answers), and the file exists
    once the consumers run, before the decisions due; the start's log (R1; playbooks R1), with the fixture workspace
    and without a workspace directory. R40, R32: with each credential."""
    ready = tmp_path / 'ready'
    monkeypatch.setattr(orchestrator_main, 'READY_FILE', ready)
    workspace_dir = orchestrator_main.WORKSPACE_PLAYBOOKS_DIR
    if workspace == 'missing':
        workspace_dir = tmp_path / 'conf' / 'playbooks'
        monkeypatch.setattr(orchestrator_main, 'WORKSPACE_PLAYBOOKS_DIR', workspace_dir)
    given: list[Any] = []  # the workspace directory the loader was given
    load = orchestrator_main.load_playbooks

    def load_and_record(*args: Any, **kwargs: Any) -> Any:
        given.append(kwargs.get('workspace'))
        return load(*args, **kwargs)

    monkeypatch.setattr(orchestrator_main, 'load_playbooks', load_and_record)
    seen: dict[str, Any] = {}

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
        seen['credential'] = self.call.credential  # type: ignore[attr-defined]  # the RouterCall run made
        raise RuntimeError('the test ends the run here')

    monkeypatch.setattr(PgStore, 'connect', connect)
    monkeypatch.setattr(aio_pika, 'connect_robust', connect_robust)
    monkeypatch.setattr(AmqpPublisher, 'setup', setup)
    monkeypatch.setattr(AmqpPublisher, 'consume', consume)
    monkeypatch.setattr(Orchestrator, 'take_due', take_due)
    monkeypatch.setattr(orchestrator_main, 'ManagementClient', FakeManagement().client)  # R45
    monkeypatch.setattr(orchestrator_main, 'K8sFactoryJobs', lambda **_: FakeFactoryJobs())  # D39
    monkeypatch.setattr(orchestrator_main, 'SYNC_PORT', free_port())  # R43
    built: list[bool] = []  # R1: whether the ready file existed at each S3 client's build

    def build(region: str, role_arn: str) -> FakeS3:
        built.append(ready.exists())
        return FakeS3()

    monkeypatch.setattr(orchestrator_main, 'limited_s3_client', build)
    env_file = tmp_path / '.env.docker'
    env_file.write_text(f'{credential[0]}={credential[1]}\n')
    no_claude = tmp_path / 'bin'  # `claude --version` can't run: the version is `unknown` (R26)
    no_claude.mkdir()
    env = OPERATOR_ENV | {
        'DATABASE_URL': 'postgresql://nowhere',
        'AMQP_URL': 'amqp://admin:x@nowhere/',
        'FACTORY_ENV_FILE': str(env_file),
        'FACTORY_PLAYBOOKS_DIR': str(PLAYBOOKS),
        'PATH': str(no_claude),
    }
    caplog.set_level(logging.INFO, logger=orchestrator_main.__name__)
    with pytest.raises(RuntimeError, match='ends the run here'):
        await run(env)
    assert seen == {'consume': False, 'take_due': True, 'credential': credential}
    assert all(built)
    assert credential[1] not in caplog.text
    [started] = [r.getMessage() for r in caplog.records if r.getMessage().startswith('playbooks ')]
    names, read = started.split(', looked up in ', 1)
    assert given == [workspace_dir]
    assert read.split(';')[0] == f'{PLAYBOOKS} and {workspace_dir}'  # a missing one too, the built-in one first
    assert ('sample' in names) == (workspace != 'missing')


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
    task_id, job = await world.submit(playbook, 'Make srt session pull fail cleanly.')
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
    assert world.task_statuses(task.id)[-1] == ('waiting', waiting.question)  # R22, R7
    assert await world.jobs(task.id) == []
    world.router.decide({'action': 'fail', 'reason': 'no template'})
    await world.reply(task.id, 'Then fail.')
    assert (await world.task(task.id)).state == 'failed'
    assert world.router.inputs()[-1]['history'] == []


@pytest.mark.parametrize('url', ['amqp://nouser/', 'amqp://factory-worker:x@rabbitmq/'])
def test_another_broker_user_is_refused_at_the_start(url: str) -> None:
    """Contracts R4a: the broker would refuse every status event's `user_id`, and followers would see none."""
    env = OPERATOR_ENV | {'AMQP_URL': url}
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


# --- M7: the FactoryJobs (R1, R2, R7, R19 to R21a, R29, R34, D35, D39, D41; A16) ---


def fj(job: JobRow, attempt: int = 1) -> str:
    """A job's `FactoryJob` name (R20)."""
    return f'{job.id}-a{attempt}'


K8S_ENV = {'KUBERNETES_SERVICE_HOST': '10.152.183.1', 'KUBERNETES_SERVICE_PORT': '16443'}
REFUSAL = 'FactoryJob.shibui-runtime.crichter.io "x-a1" is invalid: spec.extra: Invalid value: field not declared'


def service_account(tmp_path: Path) -> Path:
    """The pod's ServiceAccount files, without the CA (a test that needs no transport of its own has none)."""
    path = tmp_path / 'serviceaccount'
    path.mkdir()
    (path / 'token').write_text('sa-token-1\n')
    (path / 'namespace').write_text('factory\n')
    return path


def test_a_jobs_factoryjob() -> None:
    """R20, operator R4, D35: the name `<job id>-a<attempt>` and no other metadata; `spec.job` the job's spec, its
    IDs, attempt, repo and pool beside it."""
    job = make_job()
    assert factory_job(job) == {
        'apiVersion': 'shibui-runtime.crichter.io/v1alpha1',
        'kind': 'FactoryJob',
        'metadata': {'name': f'{job.job_id}-a1'},
        'spec': {
            'job': json.loads(job.model_dump_json()),
            'taskId': str(job.task_id),
            'jobId': str(job.job_id),
            'attempt': 1,
            'repo': 'alpha',
            'pool': 'default',
        },
    }
    retried = make_job(attempt=2)
    assert factory_job(retried)['metadata'] == {'name': f'{retried.job_id}-a2'}
    assert factory_job(retried)['spec']['attempt'] == 2


def test_a_factoryjob_name_parses_only_as_r44_names_it() -> None:
    """R44: a UUID as the job's ID gives it, `-a` and a positive integer."""
    job_id = uuid4()
    assert job_name(job_id, 1) == f'{job_id}-a1'
    assert parse_job_name(job_name(job_id, 1)) == (job_id, 1)
    assert parse_job_name(f'{job_id}-a12') == (job_id, 12)
    for bad in (
        str(job_id),
        f'{job_id}-a',
        f'{job_id}-a0',
        f'{job_id}-a01',
        f'{job_id}-a1x',
        f'{job_id}-b1',
        f'{str(job_id).upper()}-a1',
        f'{str(job_id)[:-1]}-a1',
        f' {job_id}-a1',
        f'{job_id}-a1\n',
        'x-a1',
        '',
    ):
        assert parse_job_name(bad) is None, bad


async def test_the_client_creates_with_strict_validation(tmp_path: Path) -> None:
    """D39, R20, k8s R2: one `POST` of the `FactoryJob` to the namespace's `factoryjobs`, with `fieldValidation=Strict`,
    the pod's token, read again for each call, and a timeout of 30 seconds."""
    account = service_account(tmp_path)
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(201, json={'kind': 'FactoryJob'})

    client = K8sFactoryJobs(environ=K8S_ENV, service_account=account, transport=httpx.MockTransport(handler))
    job = make_job()
    await client.create(job)
    (account / 'token').write_text('sa-token-2\n')  # the kubelet rotated it
    await client.create(make_job(attempt=2))
    first, _second = requests
    assert (first.method, str(first.url)) == (
        'POST',
        'https://10.152.183.1:16443/apis/shibui-runtime.crichter.io/v1alpha1/namespaces/factory/factoryjobs'
        '?fieldValidation=Strict',
    )
    assert json.loads(first.content) == factory_job(job)
    assert [r.headers['authorization'] for r in requests] == ['Bearer sa-token-1', 'Bearer sa-token-2']
    assert first.extensions['timeout'] == {'connect': 30.0, 'read': 30.0, 'write': 30.0, 'pool': 30.0}


@pytest.mark.parametrize(
    ('status', 'body', 'refused'),
    [
        (201, {'kind': 'FactoryJob'}, None),
        (200, {'kind': 'FactoryJob'}, None),
        (409, {'kind': 'Status', 'reason': 'AlreadyExists'}, None),
        (400, {'kind': 'Status', 'message': REFUSAL}, REFUSAL),
        (422, {'kind': 'Status', 'message': REFUSAL}, REFUSAL),
        (422, 'spec.attempt: Required value', 'spec.attempt: Required value'),
        (400, '{"kind": "Status", "message": ""}', '{"kind": "Status", "message": ""}'),  # an empty message: none
        (422, '{"kind": "Status", "reason": "Invalid"}', '{"kind": "Status", "reason": "Invalid"}'),  # no message
        (401, {'kind': 'Status'}, 'other'),
        (403, {'kind': 'Status', 'message': 'forbidden'}, 'other'),
        (404, {'kind': 'Status'}, 'other'),
        (500, 'internal', 'other'),
        (503, 'unavailable', 'other'),
        (None, None, 'other'),  # no answer within the timeout
    ],
)
async def test_each_answer_of_the_api_server(
    tmp_path: Path, status: int | None, body: Any, refused: str | None
) -> None:
    """R20, D35: 201, 200 and 409 are created; 400 and 422 refuse the object with the API server's message, the
    `Status` object's, or the body's text when it has none (no `message`, or an empty one); anything else is a failure
    that isn't a refusal."""

    def handler(request: httpx.Request) -> httpx.Response:
        if status is None:
            raise httpx.ReadTimeout('no answer', request=request)
        if isinstance(body, str):
            return httpx.Response(status, text=body)
        return httpx.Response(status, json=body)

    client = K8sFactoryJobs(
        environ=K8S_ENV, service_account=service_account(tmp_path), transport=httpx.MockTransport(handler)
    )
    if refused is None:
        await client.create(make_job())
        return
    with pytest.raises(Exception) as raised:  # noqa: PT011 (any failure but a refusal)
        await client.create(make_job())
    if refused == 'other':
        assert not isinstance(raised.value, JobRefusedError)
    else:
        assert isinstance(raised.value, JobRefusedError)
        assert str(raised.value) == refused


@pytest.mark.parametrize(
    'missing', ['token', 'namespace', 'ca.crt', 'KUBERNETES_SERVICE_HOST', 'KUBERNETES_SERVICE_PORT']
)
async def test_a_missing_file_or_variable_creates_nothing(tmp_path: Path, missing: str) -> None:
    """D39, R20: without its token, CA or namespace file, or the in-cluster variables, no call goes out, and the create
    fails, not as a refusal."""
    account = service_account(tmp_path)
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(201)

    if missing in ('token', 'namespace'):
        (account / missing).unlink()
    environ = {k: v for k, v in K8S_ENV.items() if k != missing}
    transport = None if missing == 'ca.crt' else httpx.MockTransport(handler)  # the CA is read without a transport
    client = K8sFactoryJobs(environ=environ, service_account=account, transport=transport)
    with pytest.raises((OSError, LookupError)):
        await client.create(make_job())
    assert requests == []


async def test_a_new_job_gets_its_factoryjob_before_the_events(world: World) -> None:
    """D35, R2, R7, R20: the unit's commit, the job's `FactoryJob`, its record as the job's publication, the events,
    the acknowledgement."""
    w = world
    task_id = await w.new_task()
    log = await w.created(task_id)
    [job] = await w.jobs(task_id)
    assert log[: log.index('ack') + 1] == [
        'commit',
        f'factoryjob {str(job.id)[:8]}',
        'commit',
        'event task_status 0',
        'event job_status 1',
        'ack',
    ]
    assert job.published_at is not None
    assert list(w.cluster.objects) == [fj(job)]
    assert w.cluster.objects[fj(job)]['spec']['job'] == job.spec


async def test_a_routers_start_job_gets_its_factoryjob(world: World) -> None:
    """R34, R20: the job a decision starts gets its `FactoryJob` after the commit."""
    w = world
    task_id, job = await w.submit('question', 'What does the operator do?')
    w.router.decide(COMPLETE)
    await w.run_job(job, {'answer': 'It starts workers.'})
    w.router.decide(begin('answer'))
    await w.reply(task_id, 'And the worker?')
    new = (await w.jobs(task_id))[-1]
    assert (new.id != job.id, new.state, new.published_at is not None) == (True, 'queued', True)
    assert list(w.cluster.objects) == [fj(job), fj(new)]


async def test_a_retry_gets_the_factoryjob_of_attempt_2(world: World) -> None:
    """R29, R20, operator D6: attempt 2 is a new `FactoryJob`, `<job id>-a2`, with attempt 2's spec."""
    w = world
    _task_id, count = await w.submit('test-flow')
    await lose(w, count)
    row = await w.job(count.id)
    assert (row.attempt, row.state, row.published_at is not None) == (2, 'queued', True)
    assert list(w.cluster.objects) == [fj(count), fj(count, 2)]
    spec = w.cluster.objects[fj(count, 2)]['spec']
    assert (spec['attempt'], spec['job']) == (2, row.spec)


async def test_a_create_answered_already_exists_runs_no_job_twice(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """D35, D7, R19a, R21: the `FactoryJob` is created but its record fails; once the fresh lease brings the sweep back,
    the create goes out again, the cluster answers that it exists, and that counts as created: one `FactoryJob`."""
    w = world
    task_id = await w.new_task()
    create = w.cluster.create

    async def then_the_database_fails(job: c.ClaudeJob) -> None:
        await create(job)
        w.store.unavailable = StoreUnavailableError('down')

    monkeypatch.setattr(w.cluster, 'create', then_the_database_fails)
    await w.created(task_id)
    monkeypatch.setattr(w.cluster, 'create', create)
    w.store.unavailable = None
    [job] = await w.jobs(task_id)
    assert job.published_at is None
    await w.orch.tick()  # the fresh lease (R19a)
    await w.orch.tick()  # the sweep's creates (R21)
    assert w.cluster.creates == [fj(job), fj(job)]
    assert list(w.cluster.objects) == [fj(job)]
    assert (await w.job(job.id)).published_at is not None


async def test_a_refused_factoryjob_fails_its_job_after_the_events(world: World) -> None:
    """R20, D1, contracts R16: a `FactoryJob` the cluster refuses fails its job as R21a does, with the API server's
    message, in a unit of its own after the creating unit's events; a running task waits with R20's question, which
    names no job."""
    w = world
    w.cluster.refusal = REFUSAL
    task_id = await w.new_task()
    log = await w.created(task_id)
    [job] = await w.jobs(task_id)
    assert log[: log.index('ack') + 1] == [
        'commit',
        f'factoryjob refused {str(job.id)[:8]}',
        'event task_status 0',
        'event job_status 1',
        'commit',
        'event job_status 2',
        'event task_status 3',
        'ack',
    ]
    assert (job.state, job.failure_reason, job.failure_detail, job.published_at) == (
        'failed',
        'invalid_spec',
        REFUSAL,
        None,
    )
    assert job.ended_at is not None
    question = f"The job job {str(job.id)[:8]} couldn't be started: the cluster refused its FactoryJob: {REFUSAL}."
    task = await w.task(task_id)
    assert (task.state, task.question) == ('waiting', question)
    message = (await w.messages(task_id))[-1]
    assert (message.kind, message.source, message.text, message.approves_job_id) == (
        'question',
        'factory',
        question,
        None,
    )
    assert w.cluster.objects == {}


async def test_a_refused_job_whose_failing_hits_a_database_failure_waits_for_the_sweep(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """R20, D9, R19a: failing a refused job is a unit of its own; a database failure there counts as an outage, the
    message is still acknowledged, and the job stays not created, so the sweep tries again and fails it then."""
    w = world
    w.cluster.refusal = REFUSAL
    fail = w.orch._fail_unstarted

    async def down(*args: Any) -> None:
        raise StoreUnavailableError('down')

    monkeypatch.setattr(w.orch, '_fail_unstarted', down)
    task_id = await w.new_task()
    log = await w.created(task_id)
    assert 'ack' in log
    [job] = await w.jobs(task_id)
    assert (job.state, job.published_at) == ('queued', None)
    assert w.orch.needs_fresh_lease
    monkeypatch.setattr(w.orch, '_fail_unstarted', fail)
    await w.orch.tick()  # the fresh lease (R19a)
    await w.orch.tick()  # the sweep's creates (R21): refused again
    assert (await w.job(job.id)).state == 'failed'


async def test_a_refused_factoryjob_of_a_task_that_isnt_running_asks_nothing(world: World) -> None:
    """R20, R21a: the job fails; a cancelled task is left as it is, without a question."""
    w = world
    w.cluster.down = True
    task_id, job = await w.submit()
    await w.command(c.Cancel(**w.cmd(task_id)))
    w.cluster.down = False
    w.cluster.refuse[job.id] = 'refused'
    messages = await w.messages(task_id)
    w.publisher.events.clear()
    await w.orch.tick()
    row = await w.job(job.id)
    assert (row.state, row.failure_reason, row.failure_detail) == ('failed', 'invalid_spec', 'refused')
    task = await w.task(task_id)
    assert (task.state, task.question) == ('cancelled', None)
    assert await w.messages(task_id) == messages
    assert [(e[0], e[2]) for e in w.status_events(task_id)] == [('job_status', 'failed')]


async def test_a_create_that_fails_otherwise_waits_for_the_sweep(
    world: World, caplog: pytest.LogCaptureFixture
) -> None:
    """R20, R21, D7: a create that gets no answer is logged as an error, and the job stays not created until the next
    sweep creates it."""
    w = world
    w.cluster.down = True
    with caplog.at_level(logging.ERROR, logger=CORE_LOG):
        _task_id, job = await w.submit()
    assert (await w.job(job.id)).published_at is None
    [record] = [r for r in caplog.records if r.name == CORE_LOG]
    assert record.levelno == logging.ERROR
    assert record.getMessage().startswith(f'job {job.id}: its FactoryJob is not created, the next sweep tries again')
    w.cluster.down = False
    await w.orch.tick()
    assert (await w.job(job.id)).published_at is not None
    assert w.cluster.creates == [fj(job)]


async def test_the_outbox_at_start_oldest_first_and_the_others_go_on(tmp_path: Path) -> None:
    """R1, R21, R21a, R20: at start the jobs whose `FactoryJob` isn't created yet, oldest first; a stored spec that no
    longer validates fails its job with R21a's question, which says it couldn't be started; a refused one fails; the
    others are created."""
    w = World(tmp_path)
    w.cluster.down = True
    _first, first = await w.submit()
    _refused, refused = await w.submit()
    stale_task, stale = await w.submit()
    _last, last = await w.submit()
    await stored_by_an_older_image(w, stale)
    w.cluster.down = False
    w.cluster.refuse[refused.id] = REFUSAL
    await w.orchestrator().start()
    assert w.cluster.creates == [fj(first), fj(last)]
    assert [(await w.job(j.id)).state for j in (first, refused, stale, last)] == [
        'queued',
        'failed',
        'failed',
        'queued',
    ]
    assert (await w.job(refused.id)).failure_detail == REFUSAL
    question = f"The job job {str(stale.id)[:8]} couldn't be started: its stored spec no longer validates: {STALE}."
    assert (await w.task(stale_task)).question == question


@pytest.mark.parametrize('at', ['start', 'sweep'])
async def test_a_create_that_fails_otherwise_ends_the_round(world: World, at: str) -> None:
    """Orchestrator R21, D41, at start (R1) and in the sweep (R19); the next sweep creates them all, oldest first."""
    w = world
    w.cluster.down = True
    jobs = [(await w.submit())[1] for _ in range(3)]
    orch = w.orchestrator() if at == 'start' else w.orch
    w.log.clear()
    await (orch.start() if at == 'start' else orch.tick())
    assert w.log.count('factoryjob not created') == 1
    assert [(await w.job(j.id)).published_at for j in jobs] == [None, None, None]
    w.cluster.down = False
    await orch.tick()
    assert w.cluster.creates == [fj(j) for j in jobs]


async def test_a_refused_job_fails_and_the_round_ends_at_the_failing_create(world: World) -> None:
    """Orchestrator R21, D41, R20; the next sweep tries the failing job first."""
    w = world
    w.cluster.down = True
    _refused_task, refused = await w.submit()
    _failing_task, failing = await w.submit()
    _last_task, last = await w.submit()
    w.cluster.down = False
    w.cluster.refuse[refused.id] = REFUSAL
    w.cluster.fail.add(failing.id)
    w.log.clear()
    await w.orch.tick()
    assert [e for e in w.log if e.startswith('factoryjob')] == [
        f'factoryjob refused {str(refused.id)[:8]}',
        'factoryjob not created',
    ]
    row = await w.job(refused.id)
    assert (row.state, row.failure_detail) == ('failed', REFUSAL)
    rows = [await w.job(j.id) for j in (failing, last)]
    assert [(r.state, r.published_at) for r in rows] == [('queued', None), ('queued', None)]
    assert w.cluster.creates == []
    w.cluster.fail.clear()
    await w.orch.tick()
    assert w.cluster.creates == [fj(failing), fj(last)]


async def test_the_round_logs_the_jobs_it_left(world: World, caplog: pytest.LogCaptureFixture) -> None:
    """Orchestrator R21, D41: the count of the jobs after the failing one, none when it is the last."""
    w = world
    w.cluster.down = True
    first, second, third = [(await w.submit())[1] for _ in range(3)]
    with caplog.at_level(logging.WARNING, logger=CORE_LOG):
        caplog.clear()
        await w.orch.tick()
        failure, left = [r for r in caplog.records if r.name == CORE_LOG]
        assert failure.levelno == logging.ERROR
        assert failure.getMessage().startswith(f'job {first.id}: its FactoryJob is not created')
        assert (left.levelno, left.getMessage()) == (
            logging.WARNING,
            f'job {first.id}: the jobs after it wait for the next sweep: 2',
        )
        w.cluster.down = False
        w.cluster.fail.add(third.id)
        caplog.clear()
        await w.orch.tick()
        assert [r.getMessage() for r in caplog.records if 'the jobs after it' in r.getMessage()] == []
    assert w.cluster.creates == [fj(first), fj(second)]


async def test_a_units_own_failing_create_ends_nothing_for_its_other_jobs(world: World) -> None:
    """Orchestrator R21, D41, R20: a sweep that retries two lost jobs (R29) creates the second after the first fails;
    its round then tries the first again."""
    w = world
    first, second = [(await w.submit('test-flow'))[1] for _ in range(2)]
    for job in (first, second):
        await w.result(w.started(job))
    w.clock.advance(LEASE.total_seconds() + 1)
    w.cluster.fail.add(first.id)
    w.cluster.creates.clear()
    w.log.clear()
    await w.orch.tick()
    assert w.log.count('factoryjob not created') == 2  # in the unit's creates, then in the round
    assert w.cluster.creates == [fj(second, 2)]
    rows = [await w.job(j.id) for j in (first, second)]
    assert [(r.attempt, r.published_at is not None) for r in rows] == [(2, False), (2, True)]


async def test_a_stale_spec_after_the_failing_create_waits_for_the_next_sweep(world: World) -> None:
    """Orchestrator R21, D41, R21a: it fails when a later round reaches it."""
    w = world
    w.cluster.down = True
    _failing_task, failing = await w.submit()
    stale_task, stale = await w.submit()
    await stored_by_an_older_image(w, stale)
    w.cluster.down = False
    w.cluster.fail.add(failing.id)
    await w.orch.tick()
    row = await w.job(stale.id)
    assert (row.state, row.failure_reason) == ('queued', None)
    task = await w.task(stale_task)
    assert (task.state, task.question) == ('running', None)
    w.cluster.fail.clear()
    await w.orch.tick()
    assert w.cluster.creates == [fj(failing)]
    row = await w.job(stale.id)
    assert (row.state, row.failure_reason, row.failure_detail) == ('failed', 'invalid_spec', STALE)


# --- M7: a FactoryJob's end (R1, R19, R19a, R30, R43, R44, D36, D37; A17) ---


def report(reason: str = 'Error', message: str = '', **fields: Any) -> c.JobObserved:
    """What the operator reports of a `FactoryJob` that ended (contracts R19)."""
    values: dict[str, Any] = {'phase': 'Failed', 'exit_code': 1, 'reason': reason, 'message': message, 'restarts': 0}
    return c.JobObserved.model_validate(values | fields)


NO_CHANGE = ['no parse', 'no row', 'a later attempt', 'an earlier attempt', 'finished', 'failed', 'lost']


@pytest.mark.parametrize('reason', ['InvalidJobFile', 'Error'])
@pytest.mark.parametrize(
    ('case', 'with_outcome'),
    [(case, False) for case in NO_CHANGE] + [(case, True) for case in NO_CHANGE if case != 'lost'],
)
async def test_reports_that_change_nothing(
    world: World, caplog: pytest.LogCaptureFixture, case: str, with_outcome: bool, reason: str
) -> None:
    """R44's first two cases: no change, logged at WARNING, or at INFO for a job that is `finished` or `failed`, or
    `lost` without an outcome (D42); with a `finished` outcome too, which reads no S3 (R46). A `lost` job's outcome
    ends it (test_a_lost_jobs_outcome_ends_it)."""
    _task_id, job = await world.submit()
    name = {'no parse': str(job.id), 'no row': f'{uuid4()}-a1', 'a later attempt': fj(job, 2)}.get(case, fj(job))
    if case in ('finished', 'failed', 'lost'):
        async with world.store.transaction() as tx:
            await tx.update_job(job.id, state=case, ended_at=world.clock())
    if case == 'an earlier attempt':
        async with world.store.transaction() as tx:
            await tx.update_job(job.id, attempt=2)
    outcome = world.outcome(job, result_sha256=world.result_file(job)) if with_outcome else None
    before = await world.job(job.id)
    world.publisher.events.clear()
    with caplog.at_level(logging.INFO, logger=CORE_LOG):
        assert await world.orch.observe(name, report(reason, 'bad', outcome=outcome)) is False
    assert await world.job(job.id) == before
    assert world.publisher.events == []
    assert world.s3.calls == []
    why = {
        'no parse': 'the name does not parse',
        'no row': 'no such job',
        'a later attempt': 'its current attempt is 1',
        'an earlier attempt': 'its current attempt is 2',
    }.get(case, f'the job is {case}')
    level = logging.INFO if case in ('finished', 'failed', 'lost') else logging.WARNING
    assert [(r.levelno, r.getMessage()) for r in caplog.records if r.name == CORE_LOG] == [
        (level, f'the report of {name} ({reason}): no change: {why}')
    ]


@pytest.mark.parametrize('started', [False, True], ids=['queued', 'running'])
@pytest.mark.parametrize(
    ('reason', 'failure'), [('InvalidJobFile', 'invalid_spec'), ('TooManyRestarts', 'setup'), ('Deleted', 'deleted')]
)
async def test_a_failed_factoryjob_fails_its_job_and_marks_a_decision_due(
    world: World, reason: str, failure: str, started: bool
) -> None:
    """R44, D37, D42: `InvalidJobFile`, `TooManyRestarts` and from M8 `Deleted` fail the job at once, `queued` or
    `running`, with the report's message, then a decision due on R16's conditions; store R18: its `result` trigger
    names the job and its attempt, and no received message. The caller takes the decision (R30, R38)."""
    task_id, job = await world.submit()
    if started:
        await world.result(world.started(job))
    world.publisher.events.clear()
    calls = len(world.router.calls())
    assert await world.orch.observe(fj(job), report(reason, 'the end of its log')) is True
    row = await world.job(job.id)
    assert (row.state, row.failure_reason, row.failure_detail) == ('failed', failure, 'the end of its log')
    assert row.ended_at is not None
    task = await world.task(task_id)
    assert task.decision_due_at is not None
    assert task.decision_trigger is not None
    assert task.decision_trigger.model_dump() == {'kind': 'result', 'job_id': str(job.id), 'attempt': 1}
    assert [(e[0], e[2]) for e in world.status_events(task_id)] == [('job_status', 'failed')]
    assert len(world.router.calls()) == calls
    world.router.decide({'action': 'fail', 'reason': 'its job file'})
    await world.orch.take_due()
    assert (await world.task(task_id)).state == 'failed'
    trigger = world.router.inputs()[-1]['trigger']
    assert (trigger['kind'], trigger['job_id']) == ('failed', str(job.id))  # R31: the result's job, failed


@pytest.mark.parametrize('reason', ['Completed', 'Error', 'OOMKilled', 'DeadlineExceeded', 'JobGone', 'Hung'])
async def test_another_end_of_a_queued_job_gives_it_a_lease(world: World, reason: str) -> None:
    """R44, D37: any other end without an outcome (from M8 `Hung` too) of a `queued` job without a lease gives it one
    of 300 seconds; a report of a job with a lease, or of a running one, changes nothing; a `started` then runs the job
    with R12's lease."""
    _task_id, job = await world.submit()
    world.publisher.events.clear()
    before = world.clock.at
    assert await world.orch.observe(fj(job), report(reason)) is False
    row = await world.job(job.id)
    assert row.state == 'queued'
    assert row.lease_until is not None
    assert before < row.lease_until - QUEUED_LEASE <= world.clock.at
    assert QUEUED_LEASE == timedelta(seconds=300)
    world.clock.advance(60)
    assert await world.orch.observe(fj(job), report(reason)) is False  # sent again: nothing more
    assert await world.job(job.id) == row
    assert world.publisher.events == []
    await world.result(world.started(job))
    running = await world.job(job.id)
    assert running.state == 'running'
    assert running.started_at is not None
    assert running.lease_until == running.started_at + LEASE  # R12
    await world.orch.observe(fj(job), report(reason))
    assert await world.job(job.id) == running


async def test_a_report_sent_again_changes_nothing_more(world: World) -> None:
    """R44: a report sent again after its answer was lost finds its job changed already."""
    task_id, job = await world.submit()
    assert await world.orch.observe(fj(job), report('InvalidJobFile', 'bad')) is True
    row = await world.job(job.id)
    events = list(world.publisher.events)
    assert await world.orch.observe(fj(job), report('InvalidJobFile', 'bad')) is False
    assert await world.job(job.id) == row
    assert world.publisher.events == events
    assert (await world.task(task_id)).decision_due_at is not None


async def test_a_queued_jobs_lease_is_renewed_at_start_and_after_an_outage(tmp_path: Path) -> None:
    """R1, R19a, D8, R44: the fresh lease gives a `queued` job with a lease 300 seconds from now, so a restart or an
    outage loses none of them; a `queued` job without a lease keeps none."""
    w = World(tmp_path)
    await w.start()
    _task_id, job = await w.submit()
    _other, unleased = await w.submit()
    await w.orch.observe(fj(job), report())
    w.clock.advance(3600)  # the orchestrator was down for an hour
    restarted = w.orchestrator()
    await restarted.start()
    lease = (await w.job(job.id)).lease_until
    assert lease is not None
    assert lease > w.clock.at + QUEUED_LEASE - timedelta(seconds=1)
    assert (await w.job(unleased.id)).lease_until is None
    await restarted.tick()
    assert (await w.job(job.id)).state == 'queued'
    restarted.outage('the broker connection was lost')
    w.clock.advance(3600)
    await restarted.tick()  # the fresh lease (R19a)
    lease = (await w.job(job.id)).lease_until
    assert lease is not None
    assert lease > w.clock.at + QUEUED_LEASE - timedelta(seconds=1)
    await restarted.tick()
    assert (await w.job(job.id)).state == 'queued'


async def test_a_decision_extends_a_queued_jobs_lease(world: World) -> None:
    """R30, D13, R44: a decision moves a `queued` job's lease by the time it held the lock, as a running job's."""
    _waiting, queued = await world.submit('question')
    await world.orch.observe(fj(queued), report())
    lease = (await world.job(queued.id)).lease_until
    deciding, job = await world.submit('question')
    world.call_takes = 90
    await world.run_job(job, {'answer': 'a'})
    assert lease is not None
    moved = (await world.job(queued.id)).lease_until
    assert moved is not None
    assert timedelta(seconds=90) <= moved - lease < timedelta(seconds=91)
    assert (await world.task(deciding)).state == 'done'


async def test_a_queued_job_whose_lease_ran_out_is_lost_then_retried_or_decided(world: World) -> None:
    """R19, R29, D37, R44: a `queued` job whose lease ran out is lost; a template that retries starts attempt 2 without
    a lease, and any other goes to the router."""
    job_task, job = await world.submit()  # `job`'s template: no retry
    flow_task, count = await world.submit('test-flow')  # `count`: a fresh retry
    for row in (job, count):
        await world.orch.observe(fj(row), report())
    world.clock.advance(QUEUED_LEASE.total_seconds() + 1)
    world.publisher.events.clear()
    await world.orch.tick()
    assert ((await world.job(job.id)).state, (await world.task(job_task)).state) == ('lost', 'failed')
    retried = await world.job(count.id)
    assert (retried.state, retried.attempt, retried.lease_until) == ('queued', 2, None)
    assert (await world.task(flow_task)).state == 'running'
    assert [(e[0], e[2]) for e in world.status_events(flow_task)] == [('job_status', 'lost'), ('job_status', 'queued')]


async def test_a_database_failure_in_a_reports_unit_is_an_outage(world: World) -> None:
    """D9, R19a: a report's unit that hits a database failure raises it and stops the sweep; a report's unit gives the
    fresh lease first, as a message's does."""
    _task_id, job = await world.submit()
    world.store.unavailable = StoreUnavailableError('down')
    with pytest.raises(StoreUnavailableError):
        await world.orch.observe(fj(job), report())
    assert world.orch.needs_fresh_lease
    world.store.unavailable = None
    await world.orch.observe(fj(job), report())
    assert not world.orch.needs_fresh_lease
    assert (await world.job(job.id)).lease_until is not None


# --- M8: a report's outcome and its result (R44, R46, D42; A20) ---


def ended(outcome: c.JobOutcome) -> c.JobObserved:
    """An end report with the worker's outcome (contracts D22): `Succeeded` for a `finished` one, else `Failed`."""
    if outcome.state == 'finished':
        return report('Completed', phase='Succeeded', exit_code=0, outcome=outcome)
    return report('Error', outcome=outcome)


@pytest.mark.parametrize('started', [False, True], ids=['queued', 'running'])
async def test_a_finished_outcome_ends_the_job_with_its_result(world: World, started: bool) -> None:
    """A20: R44, R46, R15, R18, D42: a `finished` outcome whose hash matches ends a `queued` or `running` job as
    `finished`, its result `result.json`'s `structured_output`, with the outcome's fields, its Claude Code version and
    its own cost, added to the task's; a decision due, its `result` trigger without a received message. A `queued`
    job ends as a `running` one does, with no start recorded."""
    task_id, job = await world.submit()
    if started:
        await world.result(world.started(job))
    world.publisher.events.clear()
    sha = world.result_file(job, {'answer': 'kestrel'})
    assert await world.orch.observe(fj(job), ended(world.outcome(job, result_sha256=sha))) is True
    row = await world.job(job.id)
    assert (row.state, row.result, row.reported_session_id) == ('finished', {'answer': 'kestrel'}, job.session_id)
    assert (row.num_turns, row.duration_s, row.warnings, row.artifact_keys) == (
        3,
        4.2,
        ['w'],
        ['artifacts/x/y/result.json'],
    )
    assert (row.claude_version, row.cost_usd, row.session_cost_usd) == ('2.1.400', 0.02, 0.03)
    assert row.ended_at is not None
    assert (row.started_at is not None, row.worker) == (started, 'w1' if started else None)
    task = await world.task(task_id)
    assert task.cost_usd == pytest.approx(0.02)
    assert task.decision_due_at is not None
    assert task.decision_trigger is not None
    assert task.decision_trigger.model_dump() == {'kind': 'result', 'job_id': str(job.id), 'attempt': 1}
    assert [(e[0], e[2]) for e in world.status_events(task_id)] == [('job_status', 'finished')]
    assert world.s3.calls == [('get_object', c.artifact_key(task_id, job.id, 'result.json'))]


async def test_a_failed_outcome_ends_the_job_without_reading_s3(world: World) -> None:
    """A20: R44, R16, R18, R46, D42: a `failed` outcome ends the job as R16 says, with its reason, detail, session ID,
    costs, artifact keys and Claude Code version, and a decision due; S3 is neither read nor its client built."""
    task_id, job = await world.submit()
    await world.result(world.started(job))
    outcome = world.outcome(job, 'failed', reason='max_turns', detail='error_max_turns')
    assert await world.orch.observe(fj(job), ended(outcome)) is True
    row = await world.job(job.id)
    assert (row.state, row.failure_reason, row.failure_detail, row.reported_session_id) == (
        'failed',
        'max_turns',
        'error_max_turns',
        job.session_id,
    )
    assert (row.cost_usd, row.session_cost_usd, row.artifact_keys, row.claude_version, row.result) == (
        0.02,
        0.03,
        ['artifacts/x/y/result.json'],
        '2.1.400',
        None,
    )
    assert (await world.task(task_id)).decision_due_at is not None
    assert (world.s3.calls, world.s3_builds) == ([], 0)


@pytest.mark.parametrize('state', ['finished', 'failed'])
async def test_a_lost_jobs_outcome_ends_it(world: World, state: str) -> None:
    """A20: R44, R15, R16, D5: a `lost` job's outcome ends it as the outcome says."""
    _task_id, job = await world.submit()
    await lose(world, job)  # `job` doesn't retry: the router has the loss
    assert (await world.job(job.id)).state == 'lost'
    outcome = world.outcome(job, state, result_sha256=world.result_file(job))
    assert await world.orch.observe(fj(job), ended(outcome)) is True
    row = await world.job(job.id)
    assert (row.state, row.claude_version, row.cost_usd) == (state, '2.1.400', 0.02)
    if state == 'finished':
        assert row.result == {'answer': 'heron'}
    else:
        assert (row.failure_reason, row.failure_detail) == ('claude_error', 'it broke')


@pytest.mark.parametrize(
    ('case', 'detail'),
    [
        ('another hash', "the SHA-256 of {key} is {sha}, not the outcome's " + 'ab' * 32),
        ('missing', '{key} is missing'),
        ('no hash', 'the outcome has no result_sha256'),
        ('not json', '{key} is not JSON'),
        ('not an object', "{key}'s structured_output is not a JSON object"),
        ('no structured_output', "{key}'s structured_output is not a JSON object"),
    ],
)
async def test_a_result_that_fails_r46s_check_fails_the_job(world: World, case: str, detail: str) -> None:
    """A20: R46, R16, D42: a hash that differs, a missing object, an outcome without `result_sha256` (S3 not read), a
    file that isn't JSON or whose `structured_output` isn't a JSON object: the job `failed` with `result_mismatch`, a
    detail naming which, and the outcome's session ID, costs and artifact keys; a decision due."""
    task_id, job = await world.submit()
    await world.result(world.started(job))
    key = c.artifact_key(task_id, job.id, 'result.json')
    raw = {
        'not json': b'{"structured_output": ',
        'not an object': b'{"structured_output": ["heron"]}',
        'no structured_output': b'["heron"]',
    }.get(case)
    sha = world.result_file(job, raw=raw)
    if case == 'missing':
        del world.s3.objects[key]
    given = {'another hash': 'ab' * 32, 'no hash': None}.get(case, sha)
    assert await world.orch.observe(fj(job), ended(world.outcome(job, result_sha256=given))) is True
    row = await world.job(job.id)
    assert (row.state, row.failure_reason, row.failure_detail) == (
        'failed',
        'result_mismatch',
        detail.format(key=key, sha=sha),
    )
    assert (row.reported_session_id, row.cost_usd, row.session_cost_usd, row.artifact_keys, row.result) == (
        job.session_id,
        0.02,
        0.03,
        ['artifacts/x/y/result.json'],
        None,
    )
    assert (await world.task(task_id)).decision_due_at is not None
    assert world.s3.calls == ([] if case == 'no hash' else [('get_object', key)])


async def test_the_result_is_read_by_the_rows_key_outside_the_lock(world: World) -> None:
    """A20: R46, R43: the read takes its key from the row's IDs, not from the outcome's artifact keys, and happens
    before the unit, outside the lock: another unit runs while the held `get_object` waits."""
    task_id, job = await world.submit()
    sha = world.result_file(job)
    forged = c.artifact_key(uuid4(), uuid4(), 'result.json')
    world.s3.objects[forged] = b'{"structured_output": {"answer": "forged"}}'
    outcome = world.outcome(job, result_sha256=sha, artifact_keys=(forged,))
    world.s3.held_gets = threading.Event()
    observing = asyncio.create_task(world.orch.observe(fj(job), ended(outcome)))
    for _ in range(500):
        if world.s3.calls:
            break
        await asyncio.sleep(0.01)
    _other_task, other = await world.submit()  # a unit of its own, under the lock, while the get waits
    assert other.state == 'queued'
    assert not observing.done()
    world.s3.held_gets.set()
    assert await observing is True
    assert (await world.job(job.id)).result == {'answer': 'heron'}
    assert world.s3.calls == [('get_object', c.artifact_key(task_id, job.id, 'result.json'))]


@pytest.mark.parametrize('started', [False, True], ids=['queued', 'running'])
async def test_a_running_report_changes_nothing(world: World, caplog: pytest.LogCaptureFixture, started: bool) -> None:
    """A20: R44, D42: until M8's cleanup the start report changes nothing, with an outcome too, and reads no S3."""
    _task_id, job = await world.submit()
    if started:
        await world.result(world.started(job))
    before = await world.job(job.id)
    world.publisher.events.clear()
    outcome = world.outcome(job, result_sha256=world.result_file(job))
    start_report = report(
        'Started', phase='Running', exit_code=None, pod='factory-worker-x', started_at=world.clock(), outcome=outcome
    )
    with caplog.at_level(logging.INFO, logger=CORE_LOG):
        assert await world.orch.observe(fj(job), start_report) is False
    assert await world.job(job.id) == before
    assert world.publisher.events == []
    assert (world.s3.calls, world.s3_builds) == ([], 0)
    assert [(r.levelno, r.getMessage()) for r in caplog.records if r.name == CORE_LOG] == [
        (logging.INFO, f'the report of {fj(job)} (Started): no change: its phase is Running')
    ]


async def test_a_deleted_factoryjob_is_not_retried(world: World) -> None:
    """A20: R44, D42: `Deleted` fails the job with `deleted`, without a retry, a template's that retries too (R29)."""
    task_id, count = await world.submit('test-flow')  # `count`: a fresh retry
    await world.result(world.started(count))
    creates = list(world.cluster.creates)
    assert await world.orch.observe(fj(count), report('Deleted', 'deleted by hand')) is True
    row = await world.job(count.id)
    assert (row.state, row.attempt, row.failure_reason, row.failure_detail) == (
        'failed',
        1,
        'deleted',
        'deleted by hand',
    )
    assert world.cluster.creates == creates
    assert (await world.task(task_id)).decision_due_at is not None


# --- M7: the sync call (R43, D36; A17) ---

OPERATOR_TOKEN = 'operator-token-' + 'y' * 24  # the tests' own, never a real one
BEARER = {'Authorization': f'Bearer {OPERATOR_TOKEN}'}


def observed(reason: str = 'Error', **fields: Any) -> dict[str, Any]:
    """A `JobObserved` as the operator's Java client sends it."""
    return {'phase': 'Failed', 'exit_code': 1, 'reason': reason, 'message': '', 'restarts': 0} | fields


def sync_client(world: World) -> httpx.AsyncClient:
    app = create_sync_app(world.orch, OPERATOR_TOKEN)
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://orchestrator')


@pytest.mark.parametrize(
    'headers',
    [
        {},
        {'Authorization': 'Bearer wrong'},
        {'Authorization': f'bearer {OPERATOR_TOKEN}'},
        {'Authorization': OPERATOR_TOKEN},
        {'Authorization': f'Bearer {OPERATOR_TOKEN}x'},
        {'Authorization': f'Basic {OPERATOR_TOKEN}'},
    ],
    ids=['none', 'wrong', 'lower-case scheme', 'no scheme', 'longer', 'basic'],
)
async def test_the_sync_call_asks_for_its_token(world: World, headers: dict[str, str]) -> None:
    """R43: a request without `Bearer <FACTORY_OPERATOR_TOKEN>` gets 401, before its body is read (one that isn't a
    report too), and changes nothing."""
    _task_id, job = await world.submit()
    before = await world.job(job.id)
    async with sync_client(world) as client:
        for content in (json.dumps(observed()), 'not json'):
            response = await client.post(f'/jobs/{fj(job)}/observed', content=content, headers=headers)
            assert response.status_code == 401
    assert await world.job(job.id) == before


@pytest.mark.parametrize(
    'content',
    [
        'not json',
        '{}',
        json.dumps(observed('Evicted')),
        json.dumps(observed('Evicted', outcome={'state': 'lost'})),  # errors beside the outcome's (contracts D19)
        json.dumps(observed(phase='Pending')),
        json.dumps(observed(restarts=-1)),
        json.dumps({k: v for k, v in observed().items() if k != 'reason'}),
    ],
)
async def test_a_body_that_isnt_job_observed_gets_422(world: World, content: str) -> None:
    """R43, contracts R19: a body that doesn't validate as a `JobObserved` gets 422 and changes nothing."""
    _task_id, job = await world.submit()
    before = await world.job(job.id)
    async with sync_client(world) as client:
        response = await client.post(f'/jobs/{fj(job)}/observed', content=content, headers=BEARER)
    assert response.status_code == 422
    assert await world.job(job.id) == before


async def test_a_report_is_answered_200_recorded(world: World) -> None:
    """R43, R2, contracts R19: a valid report is a unit under the lock, answered 200 with `recorded` true once it has
    committed; one without `exit_code`, which the operator's client leaves out, is taken."""
    _task_id, job = await world.submit()
    world.log.clear()
    body = {k: v for k, v in observed('Completed', phase='Succeeded').items() if k != 'exit_code'}
    async with sync_client(world) as client:
        response = await client.post(f'/jobs/{fj(job)}/observed', json=body, headers=BEARER)
    assert (response.status_code, response.json()) == (200, {'version': 1, 'recorded': True})
    assert world.log == ['commit']
    assert (await world.job(job.id)).lease_until is not None


async def test_a_database_failure_is_answered_503(world: World) -> None:
    """R43, D9, R19a: a database failure is answered 503, and counts as an outage."""
    _task_id, job = await world.submit()
    world.store.unavailable = StoreUnavailableError('down')
    async with sync_client(world) as client:
        response = await client.post(f'/jobs/{fj(job)}/observed', json=observed(), headers=BEARER)
    assert response.status_code == 503
    assert world.orch.needs_fresh_lease


SYNC_LOG = 'shibui_runtime.factory.orchestrator.sync'


@pytest.mark.parametrize('failure', ['S3 500', 'client build', 'database'])
async def test_a_failed_read_is_answered_503_and_the_next_report_is_recorded(
    world: World, caplog: pytest.LogCaptureFixture, failure: str
) -> None:
    """A20: R43, R46, R1, decision 11 of the task: a read of S3 that fails other than by a missing object, a client
    whose build fails, or the database in the row's read: 503, logged, nothing changed and no outage; the operator's
    next report builds the client again after a failed build, and is recorded."""
    task_id, job = await world.submit()
    await world.result(world.started(job))
    key = c.artifact_key(task_id, job.id, 'result.json')
    body = ended(world.outcome(job, result_sha256=world.result_file(job))).model_dump(mode='json')
    before = await world.job(job.id)
    if failure == 'S3 500':
        world.s3.failing_gets[key] = 1
    world.s3_build_fails = failure == 'client build'
    if failure == 'database':
        world.store.unavailable = StoreUnavailableError('down')
    with caplog.at_level(logging.ERROR, logger=CORE_LOG):
        async with sync_client(world) as client:
            response = await client.post(f'/jobs/{fj(job)}/observed', json=body, headers=BEARER)
    detail = 'the database failed' if failure == 'database' else 'S3 failed'
    assert (response.status_code, response.json()) == (503, {'detail': detail})
    world.store.unavailable = None
    world.s3_build_fails = False
    assert await world.job(job.id) == before
    assert not world.orch.needs_fresh_lease
    what = 'job' if failure == 'database' else 'result'
    [line] = [r.getMessage() for r in caplog.records if r.name == CORE_LOG]
    assert line.startswith(f'the report of {fj(job)}: its {what} could not be read, no change: ')
    async with sync_client(world) as client:
        response = await client.post(f'/jobs/{fj(job)}/observed', json=body, headers=BEARER)
    assert response.status_code == 200
    assert (await world.job(job.id)).state == 'finished'
    assert world.s3_builds == (2 if failure == 'client build' else 1)


@pytest.mark.parametrize(
    'outcome',
    [
        {'version': 1, 'state': 'failed', 'reason': 'oops', 'detail': 'x'},
        {'version': 1, 'state': 'finished', 'num_turns': 'many'},
        {'version': 2, 'state': 'failed', 'reason': 'setup', 'detail': 'x'},
        'an outcome',
        {'version': 1, 'state': 'failed', 'reason': 'claude_error'},
        {'version': 1, 'state': 'finished', 'session_id': str(uuid4()), 'duration_s': 1.0, 'result_sha256': 'ab' * 32},
    ],
    ids=['unknown reason', 'wrong type', 'version 2', 'not an object', 'failed without detail', 'no num_turns'],
)
async def test_an_outcome_that_is_none_by_d19_is_taken_without_it(
    world: World, caplog: pytest.LogCaptureFixture, outcome: Any
) -> None:
    """A20: R44, contracts D19: a report whose outcome doesn't validate while the rest does, or lacks its state's
    fields, is taken without it and logged at WARNING; as one without an outcome, it gives a `queued` job D37's
    lease, and reads no S3."""
    _task_id, job = await world.submit()
    with caplog.at_level(logging.WARNING, logger=SYNC_LOG):
        async with sync_client(world) as client:
            content = json.dumps(observed(outcome=outcome))
            response = await client.post(f'/jobs/{fj(job)}/observed', content=content, headers=BEARER)
    assert (response.status_code, response.json()) == (200, {'version': 1, 'recorded': True})
    row = await world.job(job.id)
    assert (row.state, row.lease_until is not None) == ('queued', True)
    assert world.s3.calls == []
    [line] = [r.getMessage() for r in caplog.records if r.name == SYNC_LOG]
    assert line.startswith(f'the report of {fj(job)}: its ')
    assert 'taken without it' in line


async def test_any_other_error_is_answered_500_with_its_traceback(
    world: World, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """R43, operator R17: any other error is answered 500 and logged with its traceback; the operator asks again."""
    _task_id, job = await world.submit()

    async def broken(*args: Any) -> bool:
        raise RuntimeError('a bug')

    monkeypatch.setattr(world.orch, '_observed', broken)
    with caplog.at_level(logging.ERROR):
        async with sync_client(world) as client:
            response = await client.post(f'/jobs/{fj(job)}/observed', json=observed(), headers=BEARER)
    assert response.status_code == 500
    [record] = [r for r in caplog.records if r.getMessage() == f'the report of {fj(job)} failed']
    assert record.exc_info is not None
    assert 'a bug' in caplog.text


async def test_the_sync_call_has_no_other_route(world: World) -> None:
    """R43: no other route, FastAPI's docs pages and a health check included."""
    async with sync_client(world) as client:
        for path in ('/docs', '/redoc', '/openapi.json', '/health', '/'):
            assert (await client.get(path, headers=BEARER)).status_code == 404, path
        assert (await client.post('/jobs/observed', json=observed(), headers=BEARER)).status_code == 404


async def test_the_decisions_due_follow_the_answer(world: World) -> None:
    """R30, R38, D36: a report that marks a decision due is answered first; the decision runs after the answer, so the
    operator's call doesn't wait for the router."""
    task_id, job = await world.submit()
    answered = asyncio.Event()
    seen: list[bool] = []

    async def during_call() -> None:
        try:
            await asyncio.wait_for(answered.wait(), 5)
        except TimeoutError:
            pass
        seen.append(answered.is_set())

    world.during_call = during_call
    world.router.decide({'action': 'fail', 'reason': 'its job file'})
    app = create_sync_app(world.orch, OPERATOR_TOKEN)
    async with serve(app) as base, httpx.AsyncClient(base_url=base, headers=BEARER, timeout=10) as client:
        response = await client.post(f'/jobs/{fj(job)}/observed', json=observed('InvalidJobFile'))
        assert response.status_code == 200
        answered.set()
        for _ in range(500):
            if (await world.task(task_id)).state == 'failed':
                break
            await asyncio.sleep(0.01)
    assert seen == [True]
    assert (await world.task(task_id)).state == 'failed'


def free_port() -> int:
    with socket.socket() as sock:
        sock.bind(('127.0.0.1', 0))
        return int(sock.getsockname()[1])


def listening(port: int) -> bool:
    try:
        socket.create_connection(('127.0.0.1', port), timeout=1).close()
    except OSError:
        return False
    return True


async def test_no_log_line_holds_the_token(world: World, caplog: pytest.LogCaptureFixture) -> None:
    """R43: no log line holds the token or the header, uvicorn's included, for a right and a wrong one."""
    _task_id, job = await world.submit()
    port = free_port()
    caplog.set_level(logging.DEBUG)
    async with serving(create_sync_app(world.orch, OPERATOR_TOKEN), port):
        async with httpx.AsyncClient(base_url=f'http://127.0.0.1:{port}') as client:
            for headers in (BEARER, {'Authorization': f'Bearer {OPERATOR_TOKEN}x'}):
                await client.post(f'/jobs/{fj(job)}/observed', json=observed(), headers=headers)
    assert caplog.records
    assert OPERATOR_TOKEN not in caplog.text
    assert 'Bearer' not in caplog.text


# --- M7: the start (R1, R42, R45, D38; A16, A18) ---

# R1's required variables (the start's tests above take them too)
OPERATOR_ENV = {
    'DATABASE_URL': 'postgresql://x',
    'AMQP_URL': 'amqp://admin:x@x/',
    'FACTORY_ENV_FILE': '/x',
    'FACTORY_OPERATOR_TOKEN': OPERATOR_TOKEN,
    'RABBITMQ_MANAGEMENT_URL': 'http://admin:mgmt-pw@rabbitmq:15672',
    'FACTORY_WORKER_AMQP_URL': 'amqp://factory-worker:worker-pw@rabbitmq/',
    'FACTORY_S3_BUCKET': 'factory-test',  # D43, from M8
}


def test_the_operators_variables() -> None:
    """R1, R43, R45: the sync call's token, the management API's URL and the workers' login, out of the repr."""
    config = Config.from_env(OPERATOR_ENV)
    assert config.operator_token == OPERATOR_TOKEN
    assert config.management_url == 'http://admin:mgmt-pw@rabbitmq:15672'
    assert config.worker_credentials == ('factory-worker', 'worker-pw')
    for secret in (OPERATOR_TOKEN, 'mgmt-pw', 'worker-pw'):
        assert secret not in repr(config)


@pytest.mark.parametrize('value', [None, ''], ids=['missing', 'empty'])
@pytest.mark.parametrize('name', list(OPERATOR_ENV))
def test_each_required_variable_stops_the_start(name: str, value: str | None) -> None:
    """R1: each required variable, the operator's three and from M8 the bucket among them, missing or empty stops the
    start, named."""
    env = {k: v for k, v in OPERATOR_ENV.items() if k != name} | ({} if value is None else {name: value})
    with pytest.raises(SystemExit, match=f'^missing configuration: {name}$'):
        Config.from_env(env)


@pytest.mark.parametrize(
    ('management', 'worker', 'message'),
    [
        (None, 'amqp://rabbitmq/', 'FACTORY_WORKER_AMQP_URL names no user and password'),
        (None, 'amqp://factory-worker@rabbitmq/', 'FACTORY_WORKER_AMQP_URL names no user and password'),
        (None, 'amqp://factory-worker:@rabbitmq/', 'FACTORY_WORKER_AMQP_URL names no user and password'),
        (None, 'amqp://admin:secret-pw@rabbitmq/', 'FACTORY_WORKER_AMQP_URL names the privileged user admin'),
        (
            'http://ops:mgmt-pw@rabbitmq:15672',
            'amqp://ops:secret-pw@rabbitmq/',
            'FACTORY_WORKER_AMQP_URL names the privileged user ops',
        ),
    ],
)
def test_the_workers_url_is_checked(management: str | None, worker: str, message: str) -> None:
    """R45: the workers' URL names a user and a password, and a user other than the orchestrator's and the management
    API's; the message names no password."""
    env = OPERATOR_ENV | {'FACTORY_WORKER_AMQP_URL': worker}
    if management is not None:
        env['RABBITMQ_MANAGEMENT_URL'] = management
    with pytest.raises(SystemExit) as raised:
        Config.from_env(env)
    assert str(raised.value) == message
    assert 'secret-pw' not in message
    assert 'mgmt-pw' not in message


class Start:
    """`run()` up to the decisions due (R1, R42): the in-memory store, a broker connection that answers, the fake
    management API and cluster, the sync call on a free port; `steps` records the start's order. From M8 each S3
    client built (R1, R46) is `s3`, and `builds` records its region, its role and whether the ready file existed;
    a build waits for `held` when it is set, and fails while `build_fails` is set."""

    def __init__(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        self.steps: list[str] = []
        self.ready = tmp_path / 'ready'
        self.port = free_port()
        self.store = MemoryStore()
        self.management = FakeManagement(self.steps)
        self.cluster = FakeFactoryJobs(self.steps)
        self.orchestrator: Orchestrator | None = None
        self.s3 = FakeS3()
        self.builds: list[tuple[str, str, bool]] = []
        self.held: threading.Event | None = None
        self.build_fails = False
        env_file = tmp_path / '.env.docker'
        env_file.write_text('CLAUDE_CODE_OAUTH_TOKEN=oa-1\n')
        no_claude = tmp_path / 'bin'  # `claude --version` can't run: the version is `unknown` (R26)
        no_claude.mkdir()
        self.env = {'FACTORY_ENV_FILE': str(env_file), 'FACTORY_PLAYBOOKS_DIR': str(PLAYBOOKS), 'PATH': str(no_claude)}
        start = self

        async def connect(url: str) -> MemoryStore:
            return start.store

        async def connect_robust(url: str, **_: Any) -> MagicMock:
            return MagicMock(is_closed=False)

        async def setup(self: AmqpPublisher) -> None:
            start.steps.append('declarations')

        async def consume(self: AmqpPublisher, orchestrator: Orchestrator) -> None:
            start.steps.append(f'consume: listening {listening(start.port)}, ready {start.ready.exists()}')

        async def take_due(self: Orchestrator) -> None:
            start.orchestrator = self
            async with httpx.AsyncClient(base_url=f'http://127.0.0.1:{start.port}', headers=BEARER) as client:
                try:
                    status = (await client.post(f'/jobs/{uuid4()}-a1/observed', json=observed())).status_code
                except httpx.ConnectError:
                    status = None
            start.steps.append(f'take_due: ready {start.ready.exists()}, a report answered {status}')
            raise RuntimeError('the test ends the run here')

        def build(region: str, role_arn: str) -> FakeS3:
            start.builds.append((region, role_arn, start.ready.exists()))
            if start.held is not None:
                start.held.wait(10)
            if start.build_fails:
                raise RuntimeError('no credentials')
            return start.s3

        monkeypatch.setattr(orchestrator_main, 'READY_FILE', self.ready)
        monkeypatch.setattr(orchestrator_main, 'SYNC_PORT', self.port)
        monkeypatch.setattr(orchestrator_main, 'limited_s3_client', build)
        monkeypatch.setattr(orchestrator_main, 'ManagementClient', self.management.client)
        monkeypatch.setattr(orchestrator_main, 'K8sFactoryJobs', lambda **_: self.cluster)
        monkeypatch.setattr(PgStore, 'connect', connect)
        monkeypatch.setattr(aio_pika, 'connect_robust', connect_robust)
        monkeypatch.setattr(AmqpPublisher, 'setup', setup)
        monkeypatch.setattr(AmqpPublisher, 'consume', consume)
        monkeypatch.setattr(Orchestrator, 'take_due', take_due)

    async def run(self, env: dict[str, str]) -> None:
        with pytest.raises(RuntimeError, match='ends the run here'):
            await run(env | self.env)

    async def unsent_job(self) -> JobRow:
        """A queued job whose `FactoryJob` isn't created yet (R21)."""
        task = task_row()
        job_id = uuid4()
        spec = job_spec(job_id=str(job_id), task_id=str(task.id))
        job = job_row(task.id, id=job_id, spec=spec)
        async with self.store.transaction() as tx:
            await tx.insert_task(task)
            await tx.insert_job(job)
        return job


@pytest.fixture
def start(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Start:
    return Start(tmp_path, monkeypatch)


async def test_the_operators_start_in_order(start: Start) -> None:
    """R1, R42, R45, D38: the declarations, the workers' account with its three `PUT`s (contracts R5a, whose read is
    the events and the workers' own queues alone, contracts D16), the fresh lease and the `FactoryJob`s not yet
    created, the sync call's server listening with the consumers, the ready file, then the decisions due, a report
    answered meanwhile; at the stop the server and the management client are closed."""
    job = await start.unsent_job()
    await start.run(OPERATOR_ENV)
    assert start.steps == [
        'declarations',
        'PUT /api/users/factory-worker',
        'PUT /api/topic-permissions/%2F/factory-worker',
        'PUT /api/permissions/%2F/factory-worker',
        f'factoryjob {str(job.id)[:8]}',
        'consume: listening True, ready False',
        'take_due: ready True, a report answered 200',
    ]
    bodies = [body for _, _, body in start.management.requests]
    assert bodies == [
        {'password': 'worker-pw', 'tags': ''},
        {'exchange': c.EVENTS_EXCHANGE, 'write': c.WORKER_TOPIC_WRITE, 'read': c.WORKER_TOPIC_READ},
        {'configure': c.WORKER_CONFIGURE, 'write': c.WORKER_WRITE, 'read': c.WORKER_READ},
    ]
    read = bodies[-1]['read']  # contracts R5a, D16: the events and the workers' own queues, nothing else
    assert re.match(read, c.EVENTS_EXCHANGE)
    assert re.match(read, 'factory.worker.0a1b2c3d.0a1b2c3d')  # worker D23
    for name in (c.COMMANDS_QUEUE, c.RESULTS_QUEUE, c.RESULTS_EXCHANGE, c.DEAD_LETTER_QUEUE, 'factory.other.default'):
        assert not re.match(read, name), name
    assert start.orchestrator is not None
    assert start.orchestrator.factory_jobs is start.cluster
    [management] = start.management.clients
    assert management.client.is_closed
    assert not listening(start.port)


@pytest.mark.parametrize('failure', ['down', 'refused'])
async def test_a_failing_account_call_fails_the_start(start: Start, failure: str) -> None:
    """R45, R42: a management API that doesn't answer, or refuses a `PUT`, stops the start before the fresh leases,
    with no ready file and no password in the message."""
    start.management.down = failure == 'down'
    start.management.status = 500
    await start.unsent_job()
    with pytest.raises(SystemExit, match=r"^the workers' broker account \(R45\) could not be made: ") as raised:
        await run(OPERATOR_ENV | start.env)
    for secret in ('worker-pw', 'mgmt-pw', OPERATOR_TOKEN):
        assert secret not in str(raised.value)
    assert start.steps[0] == 'declarations'
    assert start.cluster.creates == []
    assert not start.ready.exists()
    assert start.management.clients[0].client.is_closed


async def test_a_taken_port_fails_the_start(start: Start) -> None:
    """R42, R43: a port the sync call can't listen on stops the start, naming the port, before the consumers and with
    no ready file."""
    with socket.socket() as taken:
        taken.bind(('0.0.0.0', start.port))  # noqa: S104
        taken.listen()
        with pytest.raises(SystemExit, match=f'^the sync call cannot listen on port {start.port}: '):
            await run(OPERATOR_ENV | start.env)
    assert not any(step.startswith('consume') for step in start.steps)
    assert not start.ready.exists()


# --- M8: the bucket check (R1, D43; A20) ---

ROLE_ARN = 'arn:aws:iam::123456789012:role/factory-s3'


@pytest.mark.parametrize('check', ['passed', 'refused', 'no client'])
async def test_the_bucket_check_after_the_ready_file(
    start: Start, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, check: str
) -> None:
    """A20: R1, D43: one `HeadBucket` in the background once the ready file is written, with a client of its own built
    then, in the start's region and role; the decisions due and the sweep run while it waits; its result only logged,
    the INFO line when it passes, else an ERROR line with the error, a failed build of the client included."""
    start.s3.head_fails = check == 'refused'
    start.build_fails = check == 'no client'
    start.held = threading.Event()

    def checked() -> list[tuple[str, str]]:
        return [(r.levelname, r.getMessage()) for r in caplog.records if r.getMessage().startswith('S3 bucket check')]

    async def take_due(self: Orchestrator) -> None:
        start.steps.append(f'take_due: checked {checked()}')

    async def tick(self: Orchestrator) -> None:
        start.steps.append(f'tick: checked {checked()}')
        assert start.held is not None
        start.held.set()
        for _ in range(500):
            if checked():
                break
            await asyncio.sleep(0.01)
        raise RuntimeError('the test ends the run here')

    monkeypatch.setattr(Orchestrator, 'take_due', take_due)
    monkeypatch.setattr(Orchestrator, 'tick', tick)
    caplog.set_level(logging.INFO, logger=orchestrator_main.__name__)
    await start.run(
        OPERATOR_ENV | {'FACTORY_SWEEP_S': '0.01', 'AWS_REGION': 'eu-west-1', 'FACTORY_AWS_ROLE_ARN': ROLE_ARN}
    )
    assert start.steps[-2:] == ['take_due: checked []', 'tick: checked []']
    assert start.builds == [('eu-west-1', ROLE_ARN, True)]  # nothing of S3 before the ready file
    [(level, line)] = checked()
    if check == 'passed':
        assert (level, line) == ('INFO', 'S3 bucket check passed')
    else:
        error = (
            'no credentials' if check == 'no client' else 'bucket factory-test does not answer: An error occurred (403)'
        )
        assert (level, line) == ('ERROR', f'S3 bucket check failed: {error}')
    assert start.s3.calls == ([] if check == 'no client' else [('head_bucket', 'factory-test')])
