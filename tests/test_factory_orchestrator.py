"""The orchestrator (docs/specs/orchestrator.md A1 to A24): every unit with the in-memory store, and the main scenarios
(`ON_BOTH_STORES`) also with a `PgStore` on the suites' Postgres (store I2), each task a run and each reply, approval
or cancel a `RunMessage` brought by the operator's run call (R47 to R53), from M10 each workspace playbook a
`Playbook` brought by its playbook call (R57), from M12 each `Workspace` brought by its workspace call (R64), and the
router's call through a stub `claude` (tests/factory_router.py) that records its command line, environment and stdin
and answers what a test sets, or else by the `job` and `question` playbooks' prose; the sync calls through httpx's ASGI
transport or served by uvicorn; the status events from the record (R54)."""

from __future__ import annotations

import asyncio
import contextlib
import copy
import hashlib
import json
import logging
import os
import socket
import tempfile
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any
from typing import get_args
from unittest.mock import AsyncMock
from uuid import UUID
from uuid import uuid4

import asyncpg
import httpx
import pytest

from shibui_runtime.factory import contracts as c
from shibui_runtime.factory import repos
from shibui_runtime.factory import workspaces
from shibui_runtime.factory.orchestrator import core as core_module
from shibui_runtime.factory.orchestrator import main as orchestrator_main
from shibui_runtime.factory.orchestrator.core import PLAYBOOK_WAIT
from shibui_runtime.factory.orchestrator.core import Orchestrator
from shibui_runtime.factory.orchestrator.core import PlaybookMissingError
from shibui_runtime.factory.orchestrator.core import WorkspaceMissingError
from shibui_runtime.factory.orchestrator.core import default_db_failure
from shibui_runtime.factory.orchestrator.core import job_name
from shibui_runtime.factory.orchestrator.core import parse_job_name
from shibui_runtime.factory.orchestrator.main import Config
from shibui_runtime.factory.orchestrator.main import credentials
from shibui_runtime.factory.orchestrator.main import run
from shibui_runtime.factory.orchestrator.questions import invalid_spec_question
from shibui_runtime.factory.orchestrator.questions import refused_question
from shibui_runtime.factory.orchestrator.questions import user_words
from shibui_runtime.factory.orchestrator.sync import create_sync_app
from shibui_runtime.factory.orchestrator.sync import serving
from shibui_runtime.factory.playbooks import Playbook
from shibui_runtime.factory.playbooks import PlaybookError
from shibui_runtime.factory.playbooks import RenderError
from shibui_runtime.factory.playbooks import Workspace
from shibui_runtime.factory.playbooks import files as files_module
from shibui_runtime.factory.playbooks import load_playbook
from shibui_runtime.factory.playbooks.files import NAME_CHECK
from shibui_runtime.factory.playbooks.files import check_playbook_files
from shibui_runtime.factory.playbooks.files import kept_files
from shibui_runtime.factory.playbooks.load import read_folder
from shibui_runtime.factory.playbooks.load import version_of
from shibui_runtime.factory.playbooks.render import short
from shibui_runtime.factory.router.decision import DECISION_SCHEMA_JSON
from shibui_runtime.factory.store import DecisionRow
from shibui_runtime.factory.store import InputRow
from shibui_runtime.factory.store import JobRow
from shibui_runtime.factory.store import MemoryStore
from shibui_runtime.factory.store import PlaybookRow
from shibui_runtime.factory.store import PlaybookVersionRow
from shibui_runtime.factory.store import StoreUnavailableError
from shibui_runtime.factory.store import Trigger
from shibui_runtime.factory.store import WorkspaceRow
from shibui_runtime.factory.store import WorkspaceVersionRow
from shibui_runtime.factory.store.memory import MemoryTx
from shibui_runtime.factory.store.postgres import PgStore
from shibui_runtime.factory.store.postgres import is_db_failure
from shibui_runtime.factory.template import JobTemplate
from shibui_runtime.factory.testing import T0
from shibui_runtime.factory.testing import TEMPLATE
from shibui_runtime.factory.testing import job_row
from shibui_runtime.factory.testing import message_row
from tests.factory_http import serve
from tests.factory_pg import postgres_store
from tests.factory_samples import disposition
from tests.factory_samples import finding
from tests.factory_samples import fix_result
from tests.factory_samples import review_result
from tests.factory_samples import sample
from tests.factory_workspaces import FIXTURE_NAME
from tests.factory_workspaces import SPEC
from tests.factory_workspaces import fixture_held
from tests.factory_workspaces import spec as spec_with
from tests.factory_workspaces import workspace_spec
from tests.factory_world import BOOKS
from tests.factory_world import PLAYBOOKS
from tests.factory_world import ROUTER
from tests.factory_world import SAMPLE
from tests.factory_world import World
from tests.factory_world import ended
from tests.factory_world import report
from tests.factory_world import result_text
from tests.factory_world import run_file
from tests.factory_world import run_message
from tests.factory_world import run_spec
from tests.factory_world import sha256_of

# --- helpers ---


@pytest.fixture
async def world(tmp_path: Path, request: pytest.FixtureRequest) -> AsyncIterator[World]:
    """The memory store's world; with `ON_BOTH_STORES`, also one over a `PgStore` on the suites' Postgres (store I2),
    whose test reads through the store."""
    if getattr(request, 'param', 'memory') == 'memory':
        yield World(tmp_path)
        return
    async with postgres_store() as pg:
        yield World(tmp_path, store=pg)


# store I2: the scenarios that run on the memory store and, in CI, on Postgres
ON_BOTH_STORES = pytest.mark.parametrize('world', ['memory', 'postgres'], indirect=True)


NAMES = ['README.md', 'api.md', 'clients.md']
COMPLETE = {'action': 'complete', 'reason': 'the rule', 'summary': 'Done.'}
COUNT = {'files': 3, 'names': NAMES}
CORE_LOG = 'shibui_runtime.factory.orchestrator.core'


async def answer(world: World, task_id: UUID, approved: bool = True, text: str = '') -> tuple[UUID, c.MessageVerdict]:
    """An approval or a rejection as a `RunMessage` (R9, R50), and its verdict."""
    return await world.approve(task_id, approved, text)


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
    """The job's start report, then its end without an outcome: lost at once (R44)."""
    await world.started(job)
    await world.lost(job)


# --- a run's task and its inputs (R6a to R10, R41; A1, A5, A11, A14) ---


async def test_a_runs_task_starts_its_templates_job(world: World) -> None:
    """A1, R7, R2: the run's unit records the task and its first job, `queued`, in one transaction, with its status
    events in `seq` order; the prompt names the job; the answer names its `FactoryJob` (R53, R56)."""
    task_id, uid = uuid4(), uuid4()
    answer = await world.run_call(task_id, run_spec('job', source='api'), uid=uid)
    assert world.log == ['commit']  # R2: the unit's transaction, then the answer
    [job] = await world.jobs(task_id)
    assert job.state == 'queued'
    assert [j.name for j in answer.factory_jobs] == [fj(job)]
    assert world.status_events(task_id) == [('task_status', 0, 'running'), ('job_status', 1, 'queued')]
    assert (await world.task(task_id)).status_seq == 2
    assert (await world.messages(task_id))[0].job_id == job.id


@pytest.mark.parametrize(
    ('state', 'job_state', 'verdict'),
    [
        ('done', 'finished', 'accepted'),
        ('failed', 'failed', 'accepted'),
        ('waiting', 'finished', 'accepted'),
        ('running', 'running', 'refused'),
        ('running', 'queued', 'refused'),
        ('cancelled', 'finished', 'refused'),
        ('done', 'running', 'refused'),  # R50: a job runs, whatever the task's state says
    ],
)
async def test_a_reply_for_each_task_state(world: World, state: str, job_state: str, verdict: str) -> None:
    task_id, job = await world.submit()
    async with world.store.transaction() as tx:
        await tx.update_job(job.id, state=job_state, reported_session_id=job.session_id)
        await tx.update_task(task_id, state=state, question='?' if state == 'waiting' else None)
    world.clear_events()
    message_id, taken = await world.reply(task_id)
    assert taken.verdict == verdict  # A1, R8, R50
    jobs = await world.jobs(task_id)
    async with world.store.transaction() as tx:
        message = await tx.get_message(message_id)
    assert message is not None
    if verdict == 'refused':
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
    after the answer, its input built from the store, the due cleared once applied."""
    task_id, job = await world.submit('question', 'What does the operator do?')
    await world.run_job(job, {'answer': 'It starts workers.'})  # the stub's rule: complete
    assert (await world.task(task_id)).state == 'done'
    seen: dict[str, Any] = {}

    async def during() -> None:
        seen['task'] = await world.task(task_id)
        seen['messages'] = await world.messages(task_id)

    world.during_call = during
    reply_id, _ = await world.reply(task_id, 'And the orchestrator?')
    task = seen['task']  # the decision after the unit's commit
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
    """A message's files' rows, written by hand (inputs R8), the message written first."""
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


async def test_the_first_job_gets_its_prompts_inputs(world: World) -> None:
    """inputs A3, R10, A7 (orchestrator R7, R48): the run's files are its prompt's, by name."""
    task_id, job = await world.submit('question', 'What does the PNG show?', files=('shot.png', 'notes.txt'))
    spec = c.ClaudeJob.model_validate(job.spec)
    assert [(i.name, i.key) for i in spec.inputs] == [
        ('notes.txt', c.input_key(task_id, task_id, 'notes.txt')),
        ('shot.png', c.input_key(task_id, task_id, 'shot.png')),
    ]


async def test_a_decision_sees_the_replys_inputs_and_its_job_gets_them(world: World) -> None:
    """inputs A3, R10, R11."""
    task_id, first = await world.submit('question', 'What does the PNG show?', files=('shot.png',))
    await world.run_job(first, {'answer': 'A heron.'})
    reply_id = uuid4()
    files = [run_file(task_id, reply_id, 'second.png', len('second.png'))]
    await world.reply(task_id, 'And in this one?', message_id=reply_id, files=files)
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
    task_id, count = await world.submit('test-flow', 'Count the specs.', files=('list.txt',))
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
    """R7, R53: the job the answer names to the operator."""
    task_id, job = await world.submit()
    [created] = (await world.run_call(task_id, uid=await world.uid(task_id))).factory_jobs
    spec = c.ClaudeJob.model_validate(created.job)
    assert created.name == fj(job)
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
    await world.started(second)
    await world.failed(second, reason='no_structured_output')  # with its session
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
    await world.started(job)
    await world.failed(job, reason='setup', session=False)
    await world.reply(task_id, 'Use master.')
    spec = c.ClaudeJob.model_validate((await world.jobs(task_id))[-1].spec)
    assert spec.session.mode == 'new'
    assert spec.session.session_id is not None
    assert spec.prompt == 'Use master.'


async def test_a_cancel_ends_the_task_and_leaves_its_job(world: World) -> None:
    """R10, R55: a cancel ends the task and leaves its running job, whose `FactoryJob` the call lists; a second cancel
    is recorded refused (R6a)."""
    task_id, job = await world.submit()
    await world.started(job)
    world.clear_events()
    _, cancelled = await world.cancel(task_id, text='not needed')
    assert cancelled.verdict == 'accepted'
    task = await world.task(task_id)
    assert (task.state, task.ended_at is not None) == ('cancelled', True)
    assert (await world.job(job.id)).state == 'running'
    assert world.status_events(task_id) == [('task_status', 3, 'cancelled')]
    # R10, R15: the job runs to its end, its result is recorded, nothing follows
    await world.finished(job)
    assert (await world.job(job.id)).state == 'finished'
    assert (await world.task(task_id)).state == 'cancelled'
    # R6a: a run's cancel is a message, and a refused one is marked
    again_id, again = await world.cancel(task_id)
    assert again.verdict == 'refused'
    assert (await message(world, again_id)).refused is True


@pytest.mark.parametrize(
    ('state', 'job_state', 'due', 'verdict'),
    [
        pytest.param('running', 'queued', False, 'accepted', id='running-queued'),
        pytest.param('running', 'running', False, 'accepted', id='running-running'),
        pytest.param('running', 'finished', True, 'accepted', id='running-due'),
        pytest.param('waiting', 'finished', False, 'accepted', id='waiting'),
        pytest.param('done', 'finished', False, 'accepted', id='done'),
        pytest.param('failed', 'failed', False, 'accepted', id='failed'),
        pytest.param('cancelled', 'finished', False, 'refused', id='cancelled'),
    ],
)
async def test_a_cancel_for_each_task_state(world: World, state: str, job_state: str, due: bool, verdict: str) -> None:
    """A1, R10 (store R6): a cancel of a task not yet cancelled makes it `cancelled` and ends it at the cancel's time,
    its question (store R6: only while it waits) and its decision due cleared, with one `TaskStatus` that takes the old
    `status_seq`; its job's row stays as it is, its `FactoryJob` listed (R55). A `done` or `failed` task ends again at
    the cancel: its earlier `ended_at` is replaced (orchestrator R10, api R11, and linear R28's end key, which a new
    `ended_at` lets the chat post again). A cancelled task refuses it: nothing changes but the cancel's message,
    recorded refused (R6a)."""
    task_id, job = await world.submit()
    at = world.clock()
    job_fields: dict[str, Any] = {'state': job_state}
    if job_state != 'queued':
        job_fields |= {'started_at': at, 'worker': 'w1'}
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
        trigger = {'kind': 'result', 'job_id': str(job.id), 'attempt': 1}
        task_fields |= {'decision_due_at': world.clock(), 'decision_trigger': trigger}
    async with world.store.transaction() as tx:
        await tx.update_job(job.id, **job_fields)
        await tx.update_task(task_id, **task_fields)
    world.clock.advance(60)
    before, job_before, messages = await world.task(task_id), await world.job(job.id), await world.messages(task_id)
    world.clear_events()
    start = world.clock.at
    cancel_id, cancelled = await world.cancel(task_id, text='not needed')
    log = list(world.log)
    assert cancelled.verdict == verdict
    assert await world.job(job.id) == job_before  # R10: the job's row stays as it is
    *same, cancel = await world.messages(task_id)
    assert same == messages
    assert (cancel.id, cancel.kind, cancel.text, cancel.refused) == (
        cancel_id,
        'cancel',
        'not needed',
        verdict == 'refused',
    )
    assert log == ['commit']  # R2: one unit, and no decision follows a cancel
    task = await world.task(task_id)
    if verdict == 'refused':
        assert task == before
        assert world.status_events(task_id) == []
        return
    assert (task.state, task.question, task.decision_due_at, task.decision_trigger) == ('cancelled', None, None, None)
    assert task.ended_at is not None
    assert start < task.ended_at <= world.clock.at  # the cancel's time
    if before.ended_at is not None:
        assert before.ended_at < task.ended_at  # orchestrator R10, api R11, linear R28: the earlier end replaced
    assert task.status_seq == before.status_seq + 1
    assert world.status_events(task_id) == [('task_status', before.status_seq, 'cancelled')]


async def test_a_failure_with_the_reason_cancelled_is_taken_like_any_other(world: World) -> None:
    """contracts D7 and R9: the orchestrator takes `cancelled` before any worker sends it (one image runs both); R16,
    R44: an outcome like any other."""
    task_id, job = await world.submit()
    await world.started(job)
    await world.cancel(task_id)
    await world.failed(job, reason='cancelled', cost_usd=0.02)
    row = await world.job(job.id)
    assert (row.state, row.failure_reason, row.cost_usd) == ('failed', 'cancelled', 0.02)
    task = await world.task(task_id)
    assert (task.state, task.cost_usd) == ('cancelled', 0.02)


@pytest.mark.parametrize('end', ['done', 'failed'])
async def test_a_reply_to_an_ended_task_starts_a_stint(world: World, end: str) -> None:
    """A14 (R8, R18, R31, R41, D32): a reply to a `done` or `failed` task at `question`'s limits."""
    task_id, job = await world.submit('question')
    await world.started(job)
    if end == 'done':
        await world.finished(job, cost=None, result={'answer': 'a'})  # the stub's rule: complete
    else:
        await world.failed(job)  # the stub's rule: fail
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
    _, taken = await answer(world, task_id, approved=approved)
    assert taken.verdict == 'accepted'
    assert (await world.task(task_id)).stint_started_at is None


# --- approvals (R9, R33.2, R33.4, R34, R35; A9) ---


async def test_an_approval_of_a_running_task_is_refused(world: World) -> None:
    """R9 (M3): an approval is a decision's trigger only for a waiting task (A8, A9 in the M3 tests); this one is
    refused, its message marked (R6a), and nothing else changes."""
    task_id, _ = await world.submit()
    before = await world.task(task_id)
    message_id, approval = await world.approve(task_id)
    assert world.log == ['commit']  # R2: one unit, and no decision follows
    assert approval.verdict == 'refused'
    assert (await world.task(task_id)).state == before.state
    assert (await message(world, message_id)).refused is True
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
    before, job_before = await world.task(task_id), await world.job(job.id)
    world.clear_events()
    message_id, approval = await world.approve(task_id)
    assert world.log == ['commit']  # R2: one unit, and no decision follows
    assert approval.verdict == 'refused'
    assert (await message(world, message_id)).refused is True
    assert await world.task(task_id) == before
    assert await world.job(job.id) == job_before
    assert world.status_events(task_id) == []
    assert world.router.calls() == []


async def test_an_approval_of_a_task_that_isnt_waiting_is_refused(world: World) -> None:
    task_id, _count = await count_finished(world)
    _, approval = await answer(world, task_id)  # count is queued
    assert approval.verdict == 'refused'


async def test_an_approval_to_a_question_that_names_no_job_is_refused(world: World) -> None:
    """R9, D15: also while an older question named one; the message marked refused (R6a)."""
    task_id, count = await count_finished(world)
    world.router.decide(ask('Approve?', count.id))
    await world.run_job(count, COUNT)
    world.router.decide(ask('What do you mean?'))  # an ask_user that names no job
    await world.reply(task_id, 'hm')
    assert (await world.task(task_id)).state == 'waiting'
    for approved in (True, False):
        message_id, approval = await answer(world, task_id, approved)
        assert approval.verdict == 'refused'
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
    _, rejection = await answer(world, task_id, approved=False, text='count again')
    assert rejection.verdict == 'accepted'
    rows = await decisions(world, task_id)
    assert rows[-2].verdict.startswith(
        f'approval: confirm needs the approval of the newest count job, {str(count.id)[:8]}'
    )
    assert rows[-2].verdict.endswith('the user rejected it')
    assert rows[-1].verdict == 'ok'
    recount = (await world.jobs(task_id))[-1]
    assert (recount.template, recount.id != count.id) == ('count', True)
    assert (c.ClaudeJob.model_validate(recount.spec).prompt or '').endswith(
        '## Notes from the router\n\nCount again.\n'
    )


async def test_a_failed_newest_count_counts_for_nothing(world: World) -> None:
    """A9 (R33.4): the newest `count` failed, so `confirm` is refused."""
    task_id, _count = await counted(world)
    recount = await recounted(world, task_id)
    world.router.decide(begin('confirm'), ask('The count failed. Again?'))
    await world.started(recount)
    await world.failed(recount)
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
    add to its run's spec."""
    task_id, shape = await world.submit('software-change', 'Make srt session pull fail cleanly.', **fields)
    world.router.decide(ask('Do you approve the spec?', shape.id))
    await world.run_job(shape)
    world.router.decide(begin('plan'))
    await answer(world, task_id, text='go')
    plan = (await world.jobs(task_id))[-1]
    assert plan.template == 'plan'
    assert '## Notes from the router' not in (c.ClaudeJob.model_validate(plan.spec).prompt or '')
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


# --- small-change's walks (playbooks A11: R20 to R23, D63), the router's decisions given ---

SMALL = 'Make `srt session pull` exit with 3 when the session is missing.'  # the task's text, its spec (playbooks D5)
OPEN = finding('src/b.py', 'test', 'no test of the exit code')  # what the second review finds, left open


def prompt_of(job: JobRow) -> str:
    return c.ClaudeJob.model_validate(job.spec).prompt or ''


async def newest(world: World, task_id: UUID, template: str) -> JobRow:
    """The task's newest job, of `template`."""
    job = (await world.jobs(task_id))[-1]
    assert job.template == template, job.template
    return job


async def small_change_to_its_end(world: World) -> tuple[UUID, JobRow, JobRow]:
    """A small-change task from its text to its end: implement, a review with a finding, the fix that names it, a
    second review from the first one's head with a finding, then the report at fix's limit (the router's first pick,
    a second fix, refused by the limit guard), which lists that finding as open, and `complete`. Returns the task,
    its fix and its second review."""
    task_id, implement = await world.submit('small-change', SMALL)
    spec = c.ClaudeJob.model_validate(implement.spec)
    assert (implement.template, spec.session.mode, SMALL in (spec.prompt or '')) == ('implement', 'new', True)
    world.router.decide(begin('review'))
    await world.run_job(implement)
    r1 = await newest(world, task_id, 'review')
    world.router.decide(begin('fix'))
    await world.run_job(r1, review_result('1' * 40))
    fix = await newest(world, task_id, 'fix')
    assert (str(r1.id) in prompt_of(fix), fix.resumes_job_id) == (True, implement.id)
    world.router.decide(begin('review'))
    await world.run_job(fix, fix_result(str(r1.id), [disposition('fix')], commit='e' * 40, head='e' * 40))
    r2 = await newest(world, task_id, 'review')
    assert f'git reset --soft {"1" * 40}' in ' '.join(prompt_of(r2).split())  # only the fix's commit
    world.router.decide(begin('fix'), begin('report'))
    await world.run_job(r2, review_result('e' * 40, [OPEN]))
    refused, taken = (await decisions(world, task_id))[-2:]
    assert (refused.verdict, taken.verdict) == ('limit: the stint has 1 fix jobs, the limit is 1', 'ok')
    report = await newest(world, task_id, 'report')
    assert '- `src/b.py` (test): no test of the exit code' in prompt_of(report)
    world.router.decide(COMPLETE)
    await world.run_job(report)
    assert (await world.task(task_id)).state == 'done'
    return task_id, fix, r2


async def test_a_small_change_goes_from_its_text_to_its_report_with_the_second_reviews_findings_open(
    world: World,
) -> None:
    """playbooks A11 (R20 to R23, D63): no approval anywhere, and the task's jobs in their order."""
    task_id, _fix, _r2 = await small_change_to_its_end(world)
    templates = [j.template for j in await world.jobs(task_id)]
    assert templates == ['implement', 'review', 'fix', 'review', 'report']
    assert [m.kind for m in await world.messages(task_id)] == ['prompt']


async def test_a_small_changes_implement_asks_and_the_reply_resumes_its_session(world: World) -> None:
    """playbooks A11 (R21, R22, D63): implement's questions make the task wait; the reply leads to an implement that
    resumes the first one's session, repeats nothing of the text, and takes the reply as the router's notes."""
    task_id, implement = await world.submit('small-change', SMALL)
    world.router.decide(ask('The implement job asks:', reason='rule 4'))
    await world.run_job(implement, sample('implement') | {'mr_url': '', 'questions': ['Exit 3 or 4?']})
    task = await world.task(task_id)
    assert (task.state, 'Exit 3 or 4?' in (task.question or '')) == ('waiting', True)
    world.router.decide(begin('implement', reason='rule 5', notes='Exit 3.'))
    await world.reply(task_id, 'Exit 3.')
    again = await newest(world, task_id, 'implement')
    spec = c.ClaudeJob.model_validate(again.spec)
    assert (again.resumes_job_id, again.session_id) == (implement.id, implement.session_id)
    assert spec.session == c.SessionSpec(mode='resume', source_session_id=implement.session_id)
    prompt = spec.prompt or ''
    assert (SMALL in prompt, prompt.rstrip().endswith('## Notes from the router\n\nExit 3.')) == (False, True)


async def test_a_reply_after_a_small_changes_end_gets_a_fix_its_review_and_a_report(world: World) -> None:
    """playbooks A11 (R21 to R23, D63): a reply to the done task starts a new stint: a fix that resumes the newest
    fix's session and takes the open review as its review, a review of its commit from that review's head, and the
    report."""
    task_id, fix, r2 = await small_change_to_its_end(world)
    world.router.decide(begin('fix', reason='rule 5', notes='Add the test.'))
    await world.reply(task_id, 'Add the test.')
    again = await newest(world, task_id, 'fix')
    assert (again.resumes_job_id, str(r2.id) in prompt_of(again)) == (fix.id, True)
    world.router.decide(begin('review'))
    fixed = [disposition('fix', kind='test', file='src/b.py', finding='no test of the exit code')]
    await world.run_job(again, fix_result(str(r2.id), fixed, commit='f' * 40, head='f' * 40))
    r3 = await newest(world, task_id, 'review')
    assert f'git reset --soft {"e" * 40}' in ' '.join(prompt_of(r3).split())
    world.router.decide(begin('report'))
    await world.run_job(r3, review_result('f' * 40, []))
    report = await newest(world, task_id, 'report')
    assert '- `src/b.py` (test): no test of the exit code' not in prompt_of(report)  # the reply's fix sorted it
    world.router.decide(COMPLETE)
    await world.run_job(report)
    assert (await world.task(task_id)).state == 'done'
    templates = [j.template for j in await world.jobs(task_id)]
    assert templates[5:] == ['fix', 'review', 'report']


async def test_a_small_changes_fix_without_a_commit_before_the_first_review_gets_a_review(world: World) -> None:
    """playbooks A11 (R23, D63): the MR's title names another issue, so the MR guard's fix renames it, with no commit
    and no review; with no review since the implement, a review of the whole MR follows, from the merge-base, then the
    report."""
    task_id, implement = await world.submit('small-change', SMALL)
    world.router.decide(begin('fix', reason='rule 1', notes='mr_title names ENG-9: change the title.'))
    await world.run_job(implement, sample('implement') | {'mr_title': 'Exit 3, as ENG-9 asks'})
    assert world.router.inputs()[-1]['mr_guard']['violations'] == ['mr_title names ENG-9']
    fix = await newest(world, task_id, 'fix')
    assert '## No review this round' in prompt_of(fix)
    world.router.decide(begin('review', reason='rule 6'))
    await world.run_job(fix, fix_result('', [], commit='', head='c' * 40, outcome='nothing_to_fix'))
    review = await newest(world, task_id, 'review')
    assert '$(git merge-base origin/master HEAD)' in prompt_of(review)
    world.router.decide(begin('report'))
    await world.run_job(review, review_result('c' * 40, []))
    report = await newest(world, task_id, 'report')
    world.router.decide(COMPLETE)
    await world.run_job(report)
    task = await world.task(task_id)
    assert (task.state, [j.template for j in await world.jobs(task_id)]) == (
        'done',
        ['implement', 'fix', 'review', 'report'],
    )


# --- ends and costs (R15, R16, R18, R44; A2) ---


async def test_finished_and_failed_end_the_job_and_the_task(world: World) -> None:
    task_id, job = await world.submit()
    await world.started(job)
    await world.finished(job, cost=0.25)
    row = await world.job(job.id)
    assert (row.state, row.result, row.reported_session_id, row.cost_usd) == (
        'finished',
        {'answer': 'heron'},
        job.session_id,
        0.25,
    )
    assert (row.num_turns, row.duration_s, row.warnings) == (3, 4.2, ['w'])
    assert row.session_cost_usd == 0.25  # R18: a new session's own cost is its total, as before
    task = await world.task(task_id)
    assert (task.state, task.cost_usd) == ('done', pytest.approx(0.25 + ROUTER))  # the router's `complete`
    assert [e[2] for e in world.status_events(task_id)][-2:] == ['finished', 'done']

    other, job2 = await world.submit()
    await world.started(job2)
    await world.failed(job2, reason='setup', session=False, cost_usd=None)
    row2 = await world.job(job2.id)
    assert (row2.state, row2.failure_reason, row2.failure_detail, row2.reported_session_id) == (
        'failed',
        'setup',
        'it broke',
        None,
    )
    assert (row2.cost_usd, row2.session_cost_usd) == (None, None)  # R18: no cost, neither changes
    assert (await world.task(other)).state == 'failed'


NOT_RUNNING = ['cancelled', 'waiting', 'done', 'failed']


async def leave_running(world: World, task_id: UUID, state: str) -> None:
    """The task, whose job runs, leaves `running` for `state`: a cancel (R10), or the state set by hand."""
    if state == 'cancelled':
        await world.cancel(task_id)
        return
    fields: dict[str, Any] = {'question': 'Which one?'} if state == 'waiting' else {'ended_at': world.clock()}
    async with world.store.transaction() as tx:
        await tx.update_task(task_id, state=state, **fields)


@pytest.mark.parametrize('state', NOT_RUNNING)
@pytest.mark.parametrize('end', ['finished', 'failed'])
async def test_an_end_in_a_task_that_isnt_running_is_recorded_with_its_cost_and_marks_no_decision(
    world: World, end: str, state: str
) -> None:
    """R15, R16, R18, R30, store R6: a `finished` or a `failed` end, with its own cost, in a task that is `cancelled`,
    `waiting`, `done` or `failed`."""
    task_id, job = await world.submit()
    await world.started(job)
    await leave_running(world, task_id, state)
    before = await world.task(task_id)
    calls = len(world.router.calls())
    world.clock.advance(5)
    world.clear_events()
    if end == 'finished':
        await world.finished(job, cost=0.2)
    else:
        await world.failed(job, cost_usd=0.2)
    row = await world.job(job.id)
    assert (row.state, row.cost_usd) == (end, 0.2)
    task = await world.task(task_id)
    assert (task.state, task.question, task.decision_due_at, task.decision_trigger) == (
        state,
        before.question,
        None,
        None,
    )
    assert task.cost_usd == pytest.approx(before.cost_usd + 0.2)
    assert task.updated_at > before.updated_at
    assert len(world.router.calls()) == calls
    assert [(e[0], e[2]) for e in world.status_events(task_id)] == [('job_status', end)]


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
    """R18, D30 (A2): an outcome's `own_cost_usd` is the job's cost and is added to the task's; its `cost_usd`,
    for a resume the session's running total, is the job's `session_cost_usd`; a `finished` and a `failed` alike."""
    task_id, job = await world.submit()
    await world.started(job)
    await world.finished(job, cost=1.0)
    resume = await resumed(world, task_id)
    await world.started(resume)
    await world.finished(resume, cost=1.6, own_cost_usd=0.6)
    again = await resumed(world, task_id, 'Again.')
    await world.started(again)
    await world.failed(again, cost_usd=2.5, own_cost_usd=0.9)
    assert await own_costs(world, task_id) == [(1.0, 1.0), (1.6, 0.6), (2.5, 0.9)]


async def test_an_outcome_without_an_own_cost_records_no_cost(world: World) -> None:
    """R18 (contracts D14): an outcome without `own_cost_usd`: the job's total is recorded as `session_cost_usd`, its
    cost stays unset and the task's cost doesn't change, with no fallback."""
    task_id, job = await world.submit()
    await world.started(job)
    text = result_text()
    outcome = world.outcome(job, cost_usd=1.0, own_cost_usd=None, result_sha256=sha256_of(text))
    await world.observe(job, ended(outcome, result=text))
    assert await own_costs(world, task_id) == [(1.0, None)]


async def test_a_session_found_missing_is_passed_over(world: World) -> None:
    task_id, job = await world.submit()
    await world.run_job(job)
    await world.reply(task_id)
    resume = (await world.jobs(task_id))[-1]
    await world.started(resume)
    await world.failed(resume, reason='session_restore', session=False)
    # the only reported session is missing: the next reply starts a new session (D10)
    await world.reply(task_id, 'Try again.')
    latest = c.ClaudeJob.model_validate((await world.jobs(task_id))[-1].spec)
    assert latest.session.mode == 'new'
    assert latest.prompt == 'Try again.'


async def test_the_spec_follows_the_spec_field(world: World) -> None:
    """R30, D55, playbooks R10: shape's `spec` becomes the task's spec at the decision after it, and that decision's
    input's."""
    task_id, shape = await world.submit('software-change', 'Make srt session pull fail cleanly.')
    assert (shape.template, (await world.task(task_id)).phase) == ('shape', 'shape')
    world.router.decide(ask('Do you approve the spec?', shape.id))
    await world.run_job(shape, {**sample('shape'), 'spec': '## The task\nA clean error.'})
    task = await world.task(task_id)
    assert task.spec == '## The task\nA clean error.'
    assert world.router.inputs()[-1]['task']['spec'] == '## The task\nA clean error.'
    assert task.question is not None
    assert task.question.startswith('Do you approve the spec?\n\nTwo questions.\n\n/approve approves shape job')


@ON_BOTH_STORES
async def test_a_run_to_its_end_with_a_result_and_a_spec(world: World) -> None:
    """A2: R7, R15, R18, R30, R54, D55, playbooks R10, store I2: software-change's shape job, then the router's
    `fail`."""
    task_id, shape = await world.submit('software-change', 'Make srt session pull fail cleanly.')
    spec = c.ClaudeJob.model_validate(shape.spec)
    assert (spec.job_id, spec.task_id, spec.attempt, shape.template) == (shape.id, task_id, 1, 'shape')
    result = {**sample('shape'), 'spec': '## The task\nA clean error.'}
    world.router.decide({'action': 'fail', 'reason': 'not now'})
    await world.run_job(shape, result, cost=0.02)
    row = await world.job(shape.id)
    assert (row.state, row.result, row.cost_usd) == ('finished', result, 0.02)
    task = await world.task(task_id)
    assert (task.state, task.spec, task.ended_at is not None) == ('failed', '## The task\nA clean error.', True)
    assert task.cost_usd == pytest.approx(0.02 + ROUTER)
    [decision] = await decisions(world, task_id)
    assert (decision.action, decision.input['task']['spec']) == ('fail', '## The task\nA clean error.')
    events = [(e['kind'], e['state']) for e in await world.recorded_events(task_id)]
    assert events[-2:] == [('job_status', 'finished'), ('task_status', 'failed')]


async def test_a_spec_with_a_nul_leaves_u_fffd_in_the_task_copy(world: World) -> None:
    """store R12a, playbooks R10, D55: the decision's in-memory copy of the task, whose spec it took, holds the spec as
    the store does, its NUL replaced by U+FFFD; the router's input is built from that copy."""
    task_id, shape = await world.submit('software-change', 'Make srt session pull fail cleanly.')
    world.router.decide(ask('Do you approve the spec?', shape.id))
    await world.run_job(shape, {**sample('shape'), 'spec': 'The spec\x00 here.'})
    assert world.router.inputs()[-1]['task']['spec'] == 'The spec� here.'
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


# --- lost jobs and retries (R29, R44; A10, A17) ---


@pytest.mark.parametrize('state', NOT_RUNNING)
async def test_a_lost_job_of_a_task_that_isnt_running_is_neither_retried_nor_decided(world: World, state: str) -> None:
    """A17, R44, R29, R30: a lost job of a `retry: fresh` template (question's `answer`) whose task isn't `running` is
    neither retried nor the trigger of a decision; the task stays as it was but for the `seq` its `JobStatus` took
    (R22)."""
    task_id, job = await world.submit('question')
    await world.started(job)
    await leave_running(world, task_id, state)
    before = await world.task(task_id)
    calls = len(world.router.calls())
    await world.lost(job, 'OOMKilled', exit_code=137)
    row = await world.job(job.id)
    assert (row.state, row.attempt, row.failure_detail) == ('lost', 1, 'OOMKilled, exit 137: ')  # no retry
    assert await world.task(task_id) == before.model_copy(update={'status_seq': before.status_seq + 1})
    assert len(world.router.calls()) == calls


async def test_a_fresh_retry(world: World) -> None:
    """R29, R44, R53: attempt 2, `queued`, in a new session; its `FactoryJob`, `<job id>-a2`, is named in the run
    call's next answer (R56)."""
    task_id, count = await world.submit('test-flow')
    world.clear_events()
    calls = len(world.router.calls())
    await lose(world, count)
    row = await world.job(count.id)
    spec = c.ClaudeJob.model_validate(row.spec)
    assert (row.state, row.attempt, spec.attempt) == ('queued', 2, 2)
    assert spec.session.mode == 'new'
    assert spec.session.session_id != count.session_id
    assert row.session_id == spec.session.session_id
    assert (row.started_at, row.ended_at, row.worker, row.failure_detail) == (None,) * 4
    [created] = (await world.run_call(task_id, uid=await world.uid(task_id))).factory_jobs
    assert (created.name, c.ClaudeJob.model_validate(created.job)) == (fj(count, 2), spec)
    states = [(e['state'], e['attempt']) for e in world.rows(task_id) if e['kind'] == 'job_status']
    assert states == [('running', 1), ('lost', 1), ('queued', 2)]
    assert (await world.task(task_id)).state == 'running'
    assert len(world.router.calls()) == calls  # code, not the router (D12)
    # attempt 1's late report changes nothing (R44); attempt 2 runs on
    before = await world.job(count.id)
    await world.finished(count, attempt=1, result=COUNT)
    assert await world.job(count.id) == before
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
async def test_a_retry_resets_what_attempt_1_left(
    world: World, caplog: pytest.LogCaptureFixture, playbook: str, text: str, mode: str
) -> None:
    """A10, R29 (R22, R44, R53): attempt 1 left every field R29 names set, and R44's loss its failure detail. The retry
    gives attempt 2, `queued`, with the new spec and session; the start, end, worker and failure detail are gone; R44's
    WARNING line keeps attempt 1's detail; `JobStatus` (`queued`, attempt 2), the spec named in the next answer (R56),
    the task as it was, the router not called."""
    task_id, job = await world.submit(playbook, text)
    at = world.clock()
    async with world.store.transaction() as tx:
        await tx.update_job(job.id, state='running', started_at=at, worker='w1', claude_version='2.1.316')
    world.clock.advance(1)
    before = await world.task(task_id)
    calls = len(world.router.calls())
    world.clear_events()
    with caplog.at_level(logging.WARNING, logger=CORE_LOG):
        await world.lost(job, 'Hung', exit_code=137)
    assert f'the report of {fj(job)} (Hung): the job is lost: Hung, exit 137: ' in caplog.messages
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
    fields = ('started_at', 'ended_at', 'worker', 'failure_detail')
    assert [getattr(row, f) for f in fields] == [None] * 4
    states = [(e['state'], e['attempt']) for e in world.rows(task_id) if e['kind'] == 'job_status']
    assert states == [('lost', 1), ('queued', 2)]
    [created] = (await world.run_call(task_id, uid=await world.uid(task_id))).factory_jobs
    assert (created.name, c.ClaudeJob.model_validate(created.job)) == (fj(job, 2), spec)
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


@ON_BOTH_STORES
@pytest.mark.parametrize(
    ('playbook', 'text', 'mode'),
    [
        ('test-flow', 'Count the specs.', 'fresh'),
        ('software-change', 'Make srt session pull fail cleanly.', 'resume'),
    ],
    ids=['fresh', 'resume'],
)
async def test_a_retrys_factoryjob_is_attempt_1s_claudejob_with_attempt_2s_fields(
    world: World, playbook: str, text: str, mode: str
) -> None:
    """A10: R29, R53, R56, store I2: a `fresh` and a `resume` retry."""
    task_id, job = await world.submit(playbook, text)
    old = c.ClaudeJob.model_validate(job.spec)
    world.clock.advance(60)
    before = world.clock()
    await lose(world, job)
    row = await world.job(job.id)
    created_at = c.ClaudeJob.model_validate(row.spec).created_at
    assert created_at > before
    if mode == 'fresh':
        assert row.session_id not in (None, job.session_id)
        session = c.SessionSpec(mode='new', session_id=row.session_id)
    else:
        session = c.SessionSpec(mode='resume', source_session_id=job.session_id)
    expected = old.model_copy(update={'attempt': 2, 'created_at': created_at, 'session': session})
    [created] = (await world.run_call(task_id, uid=await world.uid(task_id))).factory_jobs
    assert (created.name, created.job) == (fj(job, 2), expected.model_dump(mode='json'))


# --- a stored spec that no longer validates (R21a, R53), the sweep (R19, R38), D9; A3, A4 ---


STALE = 'version: Input should be 1'  # what validation_errors makes of a spec of contract version 2


async def stored_by_an_older_image(w: World, job: JobRow) -> None:
    """The job's stored spec no longer validates as a `ClaudeJob`."""
    async with w.store.transaction() as tx:
        await tx.update_job(job.id, spec={**job.spec, 'version': 2})


async def unlisted(w: World) -> tuple[UUID, UUID, JobRow]:
    """A `job` run whose first job's `FactoryJob` the operator hasn't created yet: its task, its uid and that job."""
    task_id, uid, _ = await w.new_run('job')
    [job] = await w.jobs(task_id)
    return task_id, uid, job


async def test_a_stored_spec_that_no_longer_validates_fails_at_the_run_call(world: World) -> None:
    """Orchestrator R21a, R53: the job fails in the call's unit, `invalid_spec` with the validation's errors, and isn't
    named in the answer; the running task waits with R21a's question, a `question` message that names no job."""
    task_id, uid, stale = await unlisted(world)
    await stored_by_an_older_image(world, stale)
    world.clear_events()
    answer = await world.run_call(task_id, uid=uid)
    assert answer.factory_jobs == ()
    row = await world.job(stale.id)
    assert (row.state, row.failure_reason, row.failure_detail) == ('failed', 'invalid_spec', STALE)
    assert row.ended_at is not None
    question = f"The job job {str(stale.id)[:8]} couldn't be started: its stored spec no longer validates: {STALE}."
    task = await world.task(task_id)
    assert (task.state, task.question) == ('waiting', question)
    message = (await world.messages(task_id))[-1]
    assert (message.kind, message.source, message.text, message.approves_job_id) == (
        'question',
        'factory',
        question,
        None,
    )
    assert world.status_events(task_id) == [('job_status', 2, 'failed'), ('task_status', 3, 'waiting')]


async def test_a_reply_to_r21as_question_goes_to_the_router(world: World) -> None:
    """Orchestrator R21a, R53, R8."""
    task_id, uid, stale = await unlisted(world)
    await stored_by_an_older_image(world, stale)
    await world.run_call(task_id, uid=uid)
    calls = len(world.router.calls())
    message_id, _ = await world.reply(task_id, 'Start it again.')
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
    """Orchestrator R21a, R53."""
    task_id, uid, stale = await unlisted(world)
    await stored_by_an_older_image(world, stale)
    async with world.store.transaction() as tx:
        await tx.update_task(task_id, state=state, question=question)
    messages = await world.messages(task_id)
    world.clear_events()
    await world.run_call(task_id, uid=uid)
    row = await world.job(stale.id)
    assert (row.state, row.failure_reason, row.failure_detail) == ('failed', 'invalid_spec', STALE)
    task = await world.task(task_id)
    assert (task.state, task.question) == (state, question)
    assert await world.messages(task_id) == messages
    assert [(e[0], e[2]) for e in world.status_events(task_id)] == [('job_status', 'failed')]


@ON_BOTH_STORES
async def test_a_lost_first_attempt_whose_stored_spec_no_longer_validates_is_retried_then_failed(world: World) -> None:
    """A10: R29, R44, R53, R21a, store I2: test-flow's `count` (`retry: fresh`), its stored spec of contract version
    2."""
    task_id, count = await world.submit('test-flow')  # `count`: a fresh retry
    await stored_by_an_older_image(world, count)
    await lose(world, count)
    row = await world.job(count.id)
    assert (row.state, row.attempt, row.spec['attempt'], row.spec['version']) == ('queued', 2, 2, 2)
    assert row.spec['session'] == {'mode': 'new', 'session_id': str(row.session_id), 'source_session_id': None}
    last = (await world.recorded_events(task_id))[-1]
    assert (last['kind'], last['state'], last['attempt']) == ('job_status', 'queued', 2)
    answer = await world.run_call(task_id, uid=await world.uid(task_id))
    assert answer.factory_jobs == ()
    row = await world.job(count.id)
    assert (row.state, row.attempt, row.failure_reason, row.failure_detail) == ('failed', 2, 'invalid_spec', STALE)
    task = await world.task(task_id)
    assert (task.state, task.question) == ('waiting', invalid_spec_question(row, STALE))


def test_r21as_question_for_a_job_without_a_template() -> None:
    """Orchestrator R21a."""
    job = job_row(uuid4(), template=None)
    assert invalid_spec_question(job, 'x') == (
        f"The job {str(job.id)[:8]} couldn't be started: its stored spec no longer validates: x."
    )


async def test_a_failing_read_of_the_decisions_due_is_logged_and_the_next_sweep_takes_them(
    world: World, caplog: pytest.LogCaptureFixture
) -> None:
    """R19, R38: a sweep whose read of the decisions due fails is logged, and the next sweep takes them."""
    task_id, job = await world.submit('question')
    await world.run_job(job, {'answer': 'a'})
    due = {'kind': 'result', 'job_id': str(job.id), 'attempt': 1}
    async with world.store.transaction() as tx:
        await tx.update_task(task_id, state='running', decision_due_at=world.clock(), decision_trigger=due)
    world.store.unavailable = StoreUnavailableError('down')
    caplog.clear()
    with caplog.at_level(logging.ERROR, logger=CORE_LOG):
        await world.orch.take_due()
    world.store.unavailable = None
    [line] = [r.getMessage() for r in caplog.records if r.name == CORE_LOG]
    assert line.startswith('reading the decisions due failed: ')
    assert (await world.task(task_id)).decision_due_at is not None
    await world.orch.take_due()
    assert (await world.task(task_id)).state == 'done'


async def test_each_unit_writes_its_events_in_its_transaction_in_seq_order(world: World) -> None:
    """R2, R22, R54, R30, R38: a unit is its transaction, its status events written in it; then the answer, and the
    decisions due, each under the lock: its reads and the transaction that applies it. Nothing else follows a
    commit."""
    task_id, job = await world.submit()
    await world.started(job)
    world.clear_events()
    log = await world.finished(job)
    assert log == ['commit', 'commit', 'commit', 'commit']  # the report's unit, the decision's read, call and record
    assert world.status_events(task_id) == [('job_status', 3, 'finished'), ('task_status', 4, 'done')]
    await world.reply(task_id)
    assert world.log == ['commit', 'commit', 'commit', 'commit']  # the run call's unit, then the decision's
    new = (await world.jobs(task_id))[-1]
    assert world.status_events(task_id)[2:] == [('task_status', 5, 'running'), ('job_status', 6, 'queued')]
    assert new.state == 'queued'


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
        (asyncpg.exceptions.DataError('invalid input for query argument $1'), False),  # 22000, class 22
        (asyncpg.exceptions.ClientConfigurationError('x'), False),  # an InterfaceError and a ValueError
        (ValueError('x'), False),
    ],
)
def test_the_stores_classifier_of_database_failures(error: BaseException, failure: bool) -> None:
    assert is_db_failure(error) is failure
    assert default_db_failure(error) is failure  # the orchestrator's default is the store's


@pytest.mark.parametrize(
    ('error', 'status'),
    [
        (asyncpg.exceptions.AdminShutdownError('terminating connection'), 503),
        (asyncpg.exceptions.UntranslatableCharacterError('unsupported Unicode escape sequence'), 500),
    ],
)
async def test_the_default_classifier_answers_a_lost_database_503_and_a_data_error_500(
    error: BaseException, status: int, tmp_path: Path
) -> None:
    """D9, R47: with D9's own classifier, a run call whose unit hits a lost database is answered 503, and one whose
    unit hits an error about the data 500; neither changes anything."""
    w = World(tmp_path)
    w.orch = w.orchestrator(is_db_failure=None)  # D9's own classifier
    task_id, _job = await w.submit()
    body = run_body(task_id, await w.uid(task_id), messages=[run_message('cancel')])
    before = await tables(w)
    w.store.unavailable = error  # type: ignore[assignment]
    async with sync_client(w) as client:
        response = await client.post(f'/runs/{task_id}/sync', json=body, headers=BEARER)
    w.store.unavailable = None
    assert response.status_code == status
    assert await tables(w) == before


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
    assert approval.verdict == 'accepted'
    approved = await message(world, approval_id)
    assert (approved.approves_job_id, approved.taken_at is not None) == (count.id, True)
    jobs = await world.jobs(task_id)
    confirm = jobs[-1]
    assert (confirm.template, confirm.state, confirm.params) == ('confirm', 'queued', {})
    assert approved.job_id == confirm.id  # R34: a trigger that is an approval records the job
    task = await world.task(task_id)
    assert (task.state, task.phase, task.question, task.decision_due_at) == ('running', 'confirm', None, None)
    spec = c.ClaudeJob.model_validate(confirm.spec)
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
    phases = [(e['state'], e['phase']) for e in world.rows(task_id) if e['kind'] == 'task_status']
    assert ('running', 'count') in phases
    assert ('running', 'confirm') in phases
    assert phases[-1] == ('done', 'confirm')


async def test_fail_ends_the_task(world: World) -> None:
    task_id, job = await world.submit('question', 'What does the operator do?')
    world.router.decide({'action': 'fail', 'reason': 'the job failed: claude_error'})
    await world.started(job)
    await world.failed(job)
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
    """store R18 (orchestrator R8, R9, R15, R26, R30, R44, R50): a result's, a rejection's, a reply's, an approval's and
    a loss's trigger, each with what it names, as each decision records it: a message its message, a report its job and
    attempt."""
    task_id, count = await count_finished(world)
    world.router.decide(ask('Approve?', count.id), ask('Approve now?', count.id), ask('And now?', count.id))
    await world.started(count)
    await world.finished(count, result=COUNT)
    rejection_id, _ = await answer(world, task_id, approved=False)
    reply_id, _ = await world.reply(task_id, 'Count again?')
    world.router.decide(begin('confirm'))
    approval_id, _ = await answer(world, task_id)
    confirm = (await world.jobs(task_id))[-1]
    world.router.decide({'action': 'fail', 'reason': 'confirm was lost'})
    await lose(world, confirm)
    triggers = [r.trigger for r in await decisions(world, task_id)]
    assert triggers == [
        Trigger(kind='result', job_id=count.id, attempt=1),
        Trigger(kind='rejection', message_id=rejection_id),
        Trigger(kind='reply', message_id=reply_id),
        Trigger(kind='approval', message_id=approval_id),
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


async def test_a_decision_whose_call_cannot_make_its_folders_is_a_broken_call_not_a_database_failure(
    world: World, caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    """R32, R35, D9: a router call whose temporary folder can't be made is a failed call like any other: both calls
    break, the task waits with R35's question, its decision due cleared, and nothing is logged as a database
    failure."""
    real = tempfile.mkdtemp

    def mkdtemp(suffix: str | None = None, prefix: str | None = None, parent: str | None = None) -> str:
        if (prefix or '').startswith('factory-router-'):
            raise OSError(28, 'No space left on device')
        return real(suffix, prefix, parent)

    task_id, count = await count_finished(world)
    monkeypatch.setattr(tempfile, 'mkdtemp', mkdtemp)
    with caplog.at_level(logging.INFO):
        await world.run_job(count, COUNT)
    monkeypatch.undo()
    verdict = 'call: the call could not run: [Errno 28] No space left on device'
    assert [(r.call, r.verdict) for r in await decisions(world, task_id)] == [(1, verdict), (2, verdict)]
    task = await world.task(task_id)
    assert (task.state, task.decision_due_at) == ('waiting', None)
    assert task.question == (
        f"The router's decisions broke the guards twice: 1. {verdict}. 2. {verdict}. Reply with what to do, or cancel "
        'the task.'
    )
    assert world.router.calls() == []
    assert not [r for r in caplog.records if 'database failure' in r.getMessage()]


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
    """R33.5: a job above 256 KiB doesn't render; the decision goes back to the router. Its trigger is a reply that
    the run call's check would refuse (R50), written by hand with its decision due."""
    task_id, job = await world.submit('question', 'What does the operator do?')
    world.router.decide(COMPLETE)
    await world.run_job(job, {'answer': 'It starts workers.'})
    big = message_row(task_id, world.clock(), kind='reply', text='x' * (256 * 1024 + 10))
    due = {'kind': 'reply', 'message_id': str(big.id)}
    async with world.store.transaction() as tx:
        await tx.insert_message(big)
        await tx.update_task(task_id, state='running', decision_due_at=world.clock(), decision_trigger=due)
    world.router.decide(begin('answer'), {'action': 'fail', 'reason': 'too big'})
    await world.orch.take_due()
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
    assert 'Fix ENG-1 in the test' in (c.ClaudeJob.model_validate(mr.spec).prompt or '')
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
    task_id, _shape, _plan = await to_plan(world, linearIssue=own)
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
    orchestrator = Orchestrator(MemoryStore(), call=AsyncMock())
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


async def test_a_decision_due_left_by_a_crash_is_taken_at_start_and_in_the_sweep(world: World) -> None:
    """R1, R19, R38: a decision due found at start (once the sync calls' server listens) or in a sweep is taken; one a
    cancel cleared in between is not. A stored trigger that names a received command, one from before M9's cleanup,
    is taken too (store R18)."""
    task_id, job = await world.submit('question')
    await world.run_job(job, {'answer': 'a'})
    due = {'kind': 'result', 'received_id': str(uuid4()), 'job_id': str(job.id), 'attempt': 1}
    async with world.store.transaction() as tx:
        await tx.update_task(task_id, state='running', decision_due_at=world.clock(), decision_trigger=due)
    restarted = world.orchestrator()
    await restarted.take_due()
    assert (await world.task(task_id)).state == 'done'
    # in the sweep
    async with world.store.transaction() as tx:
        await tx.update_task(task_id, state='running', decision_due_at=world.clock(), decision_trigger=due)
    calls = len(world.router.calls())
    await world.orch.take_due()  # the sweep (R19)
    assert (await world.task(task_id)).state == 'done'
    assert len(world.router.calls()) == calls + 1
    # a cancel in between clears it (R10)
    async with world.store.transaction() as tx:
        await tx.update_task(task_id, state='running', decision_due_at=world.clock(), decision_trigger=due)
    await world.cancel(task_id)
    assert (await world.task(task_id)).decision_due_at is None
    await world.orch.take_due()
    assert len(world.router.calls()) == calls + 1


async def test_a_decision_due_no_longer_due_when_its_turn_comes_is_not_taken(world: World) -> None:
    """R38: each decision due is taken only while it is still due: the second task, cancelled during the first's call
    (as a message in between would cancel it, R10), gets no call and stays as the cancel left it."""
    started = [await world.submit('question') for _ in range(2)]
    for _task_id, job in started:
        await world.run_job(job, {'answer': 'a'})
    for task_id, job in started:
        due = {'kind': 'result', 'job_id': str(job.id), 'attempt': 1}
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
    """R30: the decision stays due, and R38 takes it up again in the next sweep (R19)."""
    task_id, job = await world.submit('question')

    async def fail() -> None:
        world.store.unavailable = ConnectionError('gone')

    world.during_call = fail
    await world.run_job(job, {'answer': 'a'})
    world.store.unavailable = None
    world.during_call = None
    task = await world.task(task_id)
    assert (task.state, task.decision_due_at is not None) == ('running', True)
    await world.orch.take_due()  # the sweep (R19)
    assert (await world.task(task_id)).state == 'done'


async def test_a_failure_to_record_a_failed_decision_is_logged(
    world: World, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """R30: a decision that fails, and whose question can't be recorded since the database failed meanwhile: both are
    logged, and the decision stays due for R38."""
    task_id, job = await world.submit('question')

    async def failing(task: UUID) -> None:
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
    task = await world.task(task_id)
    assert (task.state, task.decision_due_at is not None) == ('running', True)


# --- the credential (R40; A13) ---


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
    """R1, R40: FACTORY_ENV_FILE is required, the defaults as R1 names; D34: no Linear keys by default."""
    base = OPERATOR_ENV | {'FACTORY_ENV_FILE': str(tmp_path / 'env')}
    config = Config.from_env(base)
    assert (config.linear_keys, config.router_timeout_s, config.sweep_s) == ((), 60.0, 30.0)
    for none in ('', ' , '):
        assert Config.from_env(base | {'FACTORY_LINEAR_KEYS': none}).linear_keys == (), none
    other = Config.from_env(base | {'FACTORY_LINEAR_KEYS': 'ENG, OPS'})
    assert other.linear_keys == ('ENG', 'OPS')
    with pytest.raises(SystemExit, match='FACTORY_ENV_FILE'):
        Config.from_env({k: v for k, v in base.items() if k != 'FACTORY_ENV_FILE'})


# R1, api D36: the variables of the image's playbooks, which an older orchestrator and API read
OLD_PLAYBOOK_ENV = {'FACTORY_PLAYBOOKS_DIR': '/opt/factory/playbooks', 'FACTORY_DEFAULT_PLAYBOOK': 'job'}


def test_the_old_playbook_variables_are_ignored(tmp_path: Path) -> None:
    """R1: a directory of playbooks and a default playbook, still set, change no setting."""
    base = OPERATOR_ENV | {'FACTORY_ENV_FILE': str(tmp_path / 'env')}
    assert Config.from_env(base | OLD_PLAYBOOK_ENV) == Config.from_env(base)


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
    """R1, R40, R42: an env file with both credentials, neither, both empty, or only another variable."""
    ready = tmp_path / 'ready'
    monkeypatch.setattr(orchestrator_main, 'READY_FILE', ready)
    connected: list[str] = []

    async def connect(url: str) -> MemoryStore:
        connected.append(url)
        return MemoryStore()

    monkeypatch.setattr(PgStore, 'connect', connect)
    env_file = tmp_path / '.env.docker'
    env_file.write_text(lines)
    env = OPERATOR_ENV | {'DATABASE_URL': 'postgresql://nowhere', 'FACTORY_ENV_FILE': str(env_file)}
    with pytest.raises(SystemExit, match=BOTH) as raised:
        await run(env)
    for secret in ('oa-1', 'sk-2', 'gh-3'):
        assert secret not in str(raised.value)
    assert connected == []
    assert not ready.exists()


@pytest.mark.parametrize(
    'credential', [('CLAUDE_CODE_OAUTH_TOKEN', 'oa-1'), ('ANTHROPIC_API_KEY', 'sk-1')], ids=['token', 'api key']
)
async def test_the_ready_file_once_the_sync_server_listens(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    credential: tuple[str, str],
) -> None:
    """R42, R1, k8s D29: the start runs (the in-memory store), and the file exists once the sync calls' server listens,
    before the decisions due; the start's log names Claude Code's version, and with an empty record, the fixture conf
    directory's `playbooks/` in place, no playbook (R1, R62). R40, R32: with each credential."""
    ready = tmp_path / 'ready'
    monkeypatch.setattr(orchestrator_main, 'READY_FILE', ready)
    seen: dict[str, Any] = {}
    port = free_port()

    async def connect(url: str) -> MemoryStore:
        return MemoryStore()

    async def take_due(self: Orchestrator) -> None:
        seen['take_due'] = (ready.exists(), listening(port))
        seen['credential'] = self.call.credential  # type: ignore[attr-defined]  # the RouterCall run made
        raise RuntimeError('the test ends the run here')

    monkeypatch.setattr(PgStore, 'connect', connect)
    monkeypatch.setattr(Orchestrator, 'take_due', take_due)
    monkeypatch.setattr(orchestrator_main, 'SYNC_PORT', port)  # R43
    env_file = tmp_path / '.env.docker'
    env_file.write_text(f'{credential[0]}={credential[1]}\n')
    no_claude = tmp_path / 'bin'  # `claude --version` can't run: the version is `unknown` (R26)
    no_claude.mkdir()
    env = OPERATOR_ENV | {
        'DATABASE_URL': 'postgresql://nowhere',
        'FACTORY_ENV_FILE': str(env_file),
        'PATH': str(no_claude),
    }
    caplog.set_level(logging.INFO, logger=orchestrator_main.__name__)
    caplog.set_level(logging.INFO, logger=CORE_LOG)
    with pytest.raises(RuntimeError, match='ends the run here'):
        await run(env)
    assert seen == {'take_due': (True, True), 'credential': credential}
    assert credential[1] not in caplog.text
    assert SAMPLE.is_relative_to(repos.CONF_DIR)  # the fixture conf directory's `playbooks/sample`, in place
    messages = [r.getMessage() for r in caplog.records]
    assert 'Claude Code unknown' in messages
    assert 'deciding with no playbook' in messages


@pytest.mark.parametrize(
    ('playbook', 'template', 'phase'),
    [
        ('question', 'answer', 'answer'),
        ('test-flow', 'count', 'count'),
        ('test-guards', 'step', 'step'),
        ('software-change', 'shape', 'shape'),
        ('small-change', 'implement', 'implement'),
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


async def test_a_first_job_that_doesnt_render_waits(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    """R7: its question, which a reply hands to the router."""

    def broken(*args: Any, **kwargs: Any) -> Any:
        raise RenderError('it does not render')

    monkeypatch.setattr(core_module, 'render_job', broken)
    task_id, job = await world.submit('question', 'hi')
    monkeypatch.undo()
    assert job is None
    waiting = await world.task(task_id)
    assert waiting.state == 'waiting'
    assert waiting.question == "The first job of playbook question couldn't be rendered: it does not render."
    assert world.task_statuses(task_id)[-1] == ('waiting', waiting.question)  # R22, R7
    assert await world.jobs(task_id) == []
    world.router.decide({'action': 'fail', 'reason': 'no job'})
    await world.reply(task_id, 'Then fail.')
    assert (await world.task(task_id)).state == 'failed'
    assert world.router.inputs()[-1]['history'] == []


# --- the FactoryJobs' names, a retry's, a refusal (R29, R44, R51, R53, R56; A16) ---


def fj(job: JobRow, attempt: int = 1) -> str:
    """A job's `FactoryJob` name (R44, operator R4)."""
    return f'{job.id}-a{attempt}'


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


async def test_a_retry_is_named_as_the_factoryjob_of_attempt_2(world: World) -> None:
    """R29, R53, operator D6: attempt 2 is a new `FactoryJob`, `<job id>-a2`, with attempt 2's spec, which the next
    answer names, attempt 1's listed one no longer."""
    task_id, count = await world.submit('test-flow')
    await lose(world, count)
    row = await world.job(count.id)
    assert (row.attempt, row.state) == (2, 'queued')
    listed = [{'name': fj(count), 'phase': 'Failed'}]
    [created] = (await world.run_call(task_id, uid=await world.uid(task_id), factory_jobs=listed)).factory_jobs
    assert (created.name, created.job) == (fj(count, 2), row.spec)


async def test_a_refused_factoryjob_of_a_task_that_isnt_running_asks_nothing(world: World) -> None:
    """R51, R20, R21a: the job fails; a cancelled task is left as it is, without a question."""
    task_id, job = await world.submit()
    await world.cancel(task_id)  # its `FactoryJob` listed: the job stays queued (R55)
    assert (await world.job(job.id)).state == 'queued'
    messages = await world.messages(task_id)
    world.clear_events()
    await world.run_call(task_id, uid=await world.uid(task_id), factory_jobs=[{'name': fj(job), 'refused': 'refused'}])
    row = await world.job(job.id)
    assert (row.state, row.failure_reason, row.failure_detail) == ('failed', 'invalid_spec', 'refused')
    task = await world.task(task_id)
    assert (task.state, task.question) == ('cancelled', None)
    assert await world.messages(task_id) == messages
    assert [(e[0], e[2]) for e in world.status_events(task_id)] == [('job_status', 'failed')]


# --- M7: a FactoryJob's end (R30, R43, R44, D36, D42; A17) ---


NO_CHANGE = ['no parse', 'no row', 'a later attempt', 'an earlier attempt', 'finished', 'failed', 'lost']


@pytest.mark.parametrize('reason', ['InvalidJobFile', 'Error'])
@pytest.mark.parametrize(
    ('case', 'with_outcome'),
    [(case, False) for case in NO_CHANGE] + [(case, True) for case in NO_CHANGE],
)
async def test_reports_that_change_nothing(
    world: World, caplog: pytest.LogCaptureFixture, case: str, with_outcome: bool, reason: str
) -> None:
    """A17, A20, A21: R44's first two cases, a lost job's report with an outcome among them, D42, R46."""
    _task_id, job = await world.submit()
    name = {'no parse': str(job.id), 'no row': f'{uuid4()}-a1', 'a later attempt': fj(job, 2)}.get(case, fj(job))
    if case in ('finished', 'failed', 'lost'):
        async with world.store.transaction() as tx:
            await tx.update_job(job.id, state=case, ended_at=world.clock())
    if case == 'an earlier attempt':
        async with world.store.transaction() as tx:
            await tx.update_job(job.id, attempt=2)
    text = result_text()
    outcome = world.outcome(job, result_sha256=sha256_of(text)) if with_outcome else None
    before = await world.job(job.id)
    world.clear_events()
    with caplog.at_level(logging.INFO, logger=CORE_LOG):
        sent = report(reason, 'bad', outcome=outcome, result=text if with_outcome else None)
        assert await world.orch.observe(name, sent) is False
    assert await world.job(job.id) == before
    assert world.events() == []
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


@pytest.mark.parametrize(
    ('reason', 'level'),
    [('InvalidJobFile', logging.ERROR), ('TooManyRestarts', logging.ERROR), ('Deleted', logging.WARNING)],
)
async def test_a_failed_factoryjobs_end_is_logged_at_its_level(
    world: World, caplog: pytest.LogCaptureFixture, reason: str, level: int
) -> None:
    """D42."""
    _, job = await world.submit()
    with caplog.at_level(logging.INFO, logger=CORE_LOG):
        assert await world.orch.observe(fj(job), report(reason, 'the end of its log')) is True
    message = f'job {job.id}: its FactoryJob failed ({reason}), the job fails: the end of its log'
    assert [
        (r.levelno, r.getMessage())
        for r in caplog.records
        if r.name == CORE_LOG and 'FactoryJob failed' in r.getMessage()
    ] == [(level, message)]


@pytest.mark.parametrize('started', [False, True], ids=['queued', 'running'])
@pytest.mark.parametrize(
    ('reason', 'failure'), [('InvalidJobFile', 'invalid_spec'), ('TooManyRestarts', 'setup'), ('Deleted', 'deleted')]
)
async def test_a_failed_factoryjob_fails_its_job_and_marks_a_decision_due(
    world: World, reason: str, failure: str, started: bool
) -> None:
    """A17, A20: R44, D42, R16, R30, R38; store R18."""
    task_id, job = await world.submit()
    if started:
        await world.started(job)
    world.clear_events()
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


@pytest.mark.parametrize('started', [False, True], ids=['queued', 'running'])
@pytest.mark.parametrize(
    ('reason', 'exit_code', 'detail'),
    [
        ('Completed', 0, 'Completed, exit 0: the end of its log'),
        ('Error', 1, 'Error, exit 1: the end of its log'),
        ('OOMKilled', 137, 'OOMKilled, exit 137: the end of its log'),
        ('DeadlineExceeded', None, 'DeadlineExceeded: the end of its log'),
        ('JobGone', None, 'JobGone: the end of its log'),
        ('Hung', 137, 'Hung, exit 137: the end of its log'),
    ],
)
async def test_an_end_without_an_outcome_makes_the_job_lost(
    world: World, reason: str, exit_code: int | None, detail: str, started: bool
) -> None:
    """A17, A20: R44's last case, D42, R30, R38: the job, `queued` or `running`, is `lost` at once, with
    `<reason>, exit <code>: <message>` as its detail (no exit code when there is none) and a `JobStatus` (`lost`); the
    `job` template doesn't retry, so the loss is the trigger of a decision, marked due in the report's unit and taken
    after it."""
    task_id, job = await world.submit()
    if started:
        await world.started(job)
    world.clear_events()
    calls = len(world.router.calls())
    end = report(reason, 'the end of its log', exit_code=exit_code)
    assert await world.orch.observe(fj(job), end) is True
    row = await world.job(job.id)
    assert (row.state, row.failure_reason, row.failure_detail) == ('lost', None, detail)
    assert row.ended_at is not None
    task = await world.task(task_id)
    assert task.decision_trigger is not None
    assert task.decision_trigger.model_dump() == {'kind': 'lost', 'job_id': str(job.id), 'attempt': 1}
    assert [(e[0], e[2]) for e in world.status_events(task_id)] == [('job_status', 'lost')]
    assert len(world.router.calls()) == calls
    world.router.decide({'action': 'fail', 'reason': 'the job was lost'})
    await world.orch.take_due()
    assert (await world.task(task_id)).state == 'failed'
    assert world.router.inputs()[-1]['trigger']['kind'] == 'lost'


async def test_a_report_sent_again_changes_nothing_more(world: World) -> None:
    """R44: a report sent again after its answer was lost finds its job changed already."""
    task_id, job = await world.submit()
    assert await world.orch.observe(fj(job), report('InvalidJobFile', 'bad')) is True
    row = await world.job(job.id)
    events = world.events()
    assert await world.orch.observe(fj(job), report('InvalidJobFile', 'bad')) is False
    assert await world.job(job.id) == row
    assert world.events() == events
    assert (await world.task(task_id)).decision_due_at is not None


async def test_a_database_failure_in_a_reports_unit_changes_nothing(world: World) -> None:
    """D9, R43: a report's unit that hits a database failure raises it and changes nothing; the report sent again is
    recorded."""
    _task_id, job = await world.submit()
    before = await world.job(job.id)
    world.store.unavailable = StoreUnavailableError('down')
    with pytest.raises(StoreUnavailableError):
        await world.orch.observe(fj(job), report())
    world.store.unavailable = None
    assert await world.job(job.id) == before
    assert await world.orch.observe(fj(job), report()) is True
    assert (await world.job(job.id)).state == 'lost'


# --- M8: a report's outcome, and from M8b its result (R44, R46, D42, D44; A20, A21) ---


@pytest.mark.parametrize('started', [False, True], ids=['queued', 'running'])
async def test_a_finished_outcome_ends_the_job_with_its_result(world: World, started: bool) -> None:
    """A20, A21: R44, R46, R15, R18, R30, D42, D44; store R18."""
    task_id, job = await world.submit()
    if started:
        await world.started(job)
    world.clear_events()
    text = result_text({'answer': 'kestrel'})
    outcome = world.outcome(job, result_sha256=sha256_of(text))
    assert await world.orch.observe(fj(job), ended(outcome, result=text)) is True
    row = await world.job(job.id)
    assert (row.state, row.result, row.reported_session_id) == ('finished', {'answer': 'kestrel'}, job.session_id)
    assert (row.num_turns, row.duration_s, row.warnings) == (3, 4.2, ['w'])
    assert (row.claude_version, row.cost_usd, row.session_cost_usd) == ('2.1.400', 0.02, 0.03)
    assert row.ended_at is not None
    assert (row.started_at is not None, row.worker) == (started, 'w1' if started else None)
    task = await world.task(task_id)
    assert task.cost_usd == pytest.approx(0.02)
    assert task.decision_due_at is not None
    assert task.decision_trigger is not None
    assert task.decision_trigger.model_dump() == {'kind': 'result', 'job_id': str(job.id), 'attempt': 1}
    assert [(e[0], e[2]) for e in world.status_events(task_id)] == [('job_status', 'finished')]


async def test_a_failed_outcome_ignores_the_result(world: World) -> None:
    """A20, A21: R44, R16, R18, R46, D42: a `failed` outcome ignores a `result` the report carries."""
    task_id, job = await world.submit()
    await world.started(job)
    outcome = world.outcome(job, 'failed', reason='max_turns', detail='error_max_turns')
    assert await world.orch.observe(fj(job), ended(outcome, result='{"structured_output": ')) is True
    row = await world.job(job.id)
    assert (row.state, row.failure_reason, row.failure_detail, row.reported_session_id) == (
        'failed',
        'max_turns',
        'error_max_turns',
        job.session_id,
    )
    assert (row.cost_usd, row.session_cost_usd, row.claude_version, row.result) == (0.02, 0.03, '2.1.400', None)
    assert (await world.task(task_id)).decision_due_at is not None


@pytest.mark.parametrize('state', ['finished', 'failed'])
async def test_a_lost_jobs_outcome_changes_nothing(world: World, caplog: pytest.LogCaptureFixture, state: str) -> None:
    """A17, A20: R44, R43, R15, R16, R18: a report with an outcome for a job that is `lost` changes neither the job, nor
    its task, nor its cost, and is answered as recorded, logged at INFO as any report of an ended job."""
    task_id, job = await world.submit()
    world.router.decide(ask('The job was lost. Again?'))
    await lose(world, job)  # `job` doesn't retry: the router has the loss, and asks
    lost, before = await world.job(job.id), await world.task(task_id)
    assert (lost.state, before.state) == ('lost', 'waiting')
    calls = len(world.router.calls())
    world.clear_events()
    text = result_text()
    body = ended(world.outcome(job, state, result_sha256=sha256_of(text)), result=text).model_dump(mode='json')
    caplog.clear()
    with caplog.at_level(logging.INFO, logger=CORE_LOG):
        async with sync_client(world) as client:
            response = await client.post(f'/jobs/{fj(job)}/observed', json=body, headers=BEARER)
    assert (response.status_code, response.json()) == (200, {'version': 1, 'recorded': True})
    assert (await world.job(job.id), await world.task(task_id)) == (lost, before)
    assert world.events() == []
    assert len(world.router.calls()) == calls
    reason = 'Completed' if state == 'finished' else 'Error'
    assert [(r.levelno, r.getMessage()) for r in caplog.records if r.name == CORE_LOG] == [
        (logging.INFO, f'the report of {fj(job)} ({reason}): no change: the job is lost')
    ]


SURROGATE = '\ud800'  # a lone surrogate: a text without UTF-8 bytes
NOT_AN_OBJECT = "the result's structured_output is not a JSON object"


@pytest.mark.parametrize(
    ('case', 'detail'),
    [
        ('no hash', 'the outcome has no result_sha256'),
        ('no result', 'the report has no result'),
        ('another hash', "the result's SHA-256 is {sha}, not the outcome's {given}"),
        ('a lone surrogate', "the result's SHA-256 is {sha}, not the outcome's {given}"),
        ('not json', 'the result is not JSON'),
        ('not an object', NOT_AN_OBJECT),
        ('a list document', NOT_AN_OBJECT),
        ('no structured_output', NOT_AN_OBJECT),
    ],
)
async def test_a_result_that_fails_r46s_check_fails_the_job(world: World, case: str, detail: str) -> None:
    """A21: R46, R16, D42, D44; contracts D21."""
    task_id, job = await world.submit()
    await world.started(job)
    text = {
        'no result': None,
        'a lone surrogate': SURROGATE,
        'not json': '{"structured_output": ',
        'not an object': '{"structured_output": ["heron"]}',
        'a list document': '["heron"]',
        'no structured_output': '{"answer": "heron"}',
    }.get(case, result_text())
    sha = hashlib.sha256((text or result_text()).encode('utf-8', 'surrogatepass')).hexdigest()
    given = {'another hash': 'ab' * 32, 'a lone surrogate': sha256_of(result_text()), 'no hash': None}.get(case, sha)
    # model_copy: the report as the sync call would hand it on; its validation refuses a lone surrogate (422)
    sent = ended(world.outcome(job, result_sha256=given)).model_copy(update={'result': text})
    assert await world.orch.observe(fj(job), sent) is True
    row = await world.job(job.id)
    expected = detail.format(sha=sha, given=given)
    assert (row.state, row.failure_reason, row.failure_detail) == ('failed', 'result_mismatch', expected)
    assert (row.reported_session_id, row.cost_usd, row.session_cost_usd, row.result) == (
        job.session_id,
        0.02,
        0.03,
        None,
    )
    assert row.claude_version == '2.1.400'
    assert (await world.task(task_id)).decision_due_at is not None


HIGH, LOW = chr(0xD83D), chr(0xDC00)  # each a lone surrogate, which the result's JSON escapes as `\ud83d`, `\udc00`
OWL = '\U0001f989'  # a whole emoji, which the JSON escapes as a pair and `json.loads` joins again


@ON_BOTH_STORES
async def test_a_result_with_a_lone_surrogate_ends_the_job_finished_with_u_fffd(world: World) -> None:
    """A21: R46, R15, R30, store R12a, I2: a lone surrogate in a value and in a key, and a whole emoji, in the result's
    JSON escapes."""
    task_id, job = await world.submit('question')
    sent = {'answer': f'A {HIGH} heron {OWL}', LOW: 'k'}
    assert '\\ud83d' in result_text(sent)  # the escape, as a worker's result.json holds it
    await world.run_job(job, sent)
    expected = {'answer': f'A � heron {OWL}', '�': 'k'}
    row = await world.job(job.id)
    assert (row.state, row.result) == ('finished', expected)
    [decision] = await decisions(world, task_id)
    assert decision.input['history'][-1]['result'] == expected
    assert (await world.task(task_id)).state == 'done'  # the stub's rule: complete


async def test_a_start_report_makes_a_queued_job_running(world: World, caplog: pytest.LogCaptureFixture) -> None:
    """A20, A21: R44's start report (operator R17a), D42: a `queued` job becomes `running`, with the report's `pod` as
    its worker and its `started_at` as its start, and a `JobStatus` (`running`); its Claude Code version comes only
    from its outcome; R46 checks nothing, even for an outcome and a result the report carries."""
    task_id, job = await world.submit()
    world.clear_events()
    at = world.clock()
    text = result_text()
    outcome = world.outcome(job, result_sha256=sha256_of(text))
    start = report(
        'Started', phase='Running', exit_code=None, pod='factory-worker-x', started_at=at, outcome=outcome, result=text
    )
    with caplog.at_level(logging.INFO, logger=CORE_LOG):
        assert await world.orch.observe(fj(job), start) is False
    row = await world.job(job.id)
    assert (row.state, row.worker, row.started_at, row.claude_version, row.ended_at) == (
        'running',
        'factory-worker-x',
        at,
        None,
        None,
    )
    assert world.status_events(task_id) == [('job_status', 2, 'running')]
    assert [(r.levelno, r.getMessage()) for r in caplog.records if r.name == CORE_LOG] == [
        (logging.INFO, f'the report of {fj(job)} (Started): the job is running, its worker factory-worker-x')
    ]


@pytest.mark.parametrize('state', ['running', 'finished', 'failed', 'lost'])
async def test_a_start_report_of_a_job_in_any_other_state_changes_nothing(
    world: World, caplog: pytest.LogCaptureFixture, state: str
) -> None:
    """A20: R44's start report of a job that isn't `queued`: no change, logged at INFO."""
    _task_id, job = await world.submit()
    async with world.store.transaction() as tx:
        await tx.update_job(job.id, state=state, started_at=world.clock(), worker='w1')
    before = await world.job(job.id)
    world.clear_events()
    world.clock.advance(5)
    start = report('Started', phase='Running', exit_code=None, pod='w2', started_at=world.clock())
    with caplog.at_level(logging.INFO, logger=CORE_LOG):
        assert await world.orch.observe(fj(job), start) is False
    assert await world.job(job.id) == before
    assert world.events() == []
    assert [(r.levelno, r.getMessage()) for r in caplog.records if r.name == CORE_LOG] == [
        (logging.INFO, f'the report of {fj(job)} (Started): no change: the job is {state}')
    ]


async def test_a_report_records_its_pod_and_start_before_the_retry(world: World) -> None:
    """A20: R44 records a report's `pod` and `started_at`, when the job has none, before anything else it changes, so
    before R29's retry: attempt 2 has no worker, start or failure detail; a lost job that isn't retried keeps them."""
    _flow_task, count = await world.submit('test-flow')  # `count`: a fresh retry
    _job_task, job = await world.submit()  # `job`: no retry
    at = world.clock()
    for row in (count, job):
        await world.lost(row, 'Hung', pod='w9', started_at=at, exit_code=137)
    retried = await world.job(count.id)
    assert (retried.attempt, retried.state, retried.worker, retried.started_at, retried.failure_detail) == (
        2,
        'queued',
        None,
        None,
        None,
    )
    kept = await world.job(job.id)
    assert (kept.state, kept.worker, kept.started_at, kept.failure_detail) == ('lost', 'w9', at, 'Hung, exit 137: ')


@pytest.mark.parametrize('end', ['lost', 'failed'])
async def test_an_end_report_keeps_the_worker_and_start_the_job_has(world: World, end: str) -> None:
    """A20: R44 records a report's `pod` and `started_at` only when the job has none: an end report that names another
    pod and start, with or without an outcome, leaves the start report's worker and start."""
    _task_id, job = await world.submit()  # `job`: no retry, so the lost job keeps them
    await world.started(job, pod='w1')
    first = await world.job(job.id)
    world.clock.advance(60)
    fields = {'pod': 'w2', 'started_at': world.clock()}
    if end == 'lost':
        await world.lost(job, 'Hung', exit_code=137, **fields)
    else:
        await world.observe(job, ended(world.outcome(job, 'failed'), **fields))
    row = await world.job(job.id)
    assert (row.state, row.worker, row.started_at) == (end, 'w1', first.started_at)
    assert first.started_at is not None
    assert first.started_at < fields['started_at']


async def test_a_deleted_factoryjob_is_not_retried(world: World) -> None:
    """A20: R44, D42, R29."""
    task_id, count = await world.submit('test-flow')  # `count`: a fresh retry
    await world.started(count)
    assert await world.orch.observe(fj(count), report('Deleted', 'deleted by hand')) is True
    row = await world.job(count.id)
    assert (row.state, row.attempt, row.failure_reason, row.failure_detail) == (
        'failed',
        1,
        'deleted',
        'deleted by hand',
    )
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
    committed; one without `exit_code`, which the operator's client leaves out, is taken: here a start report (R44)."""
    _task_id, job = await world.submit()
    world.log.clear()
    start = observed('Started', phase='Running', pod='w1', started_at=world.clock().isoformat())
    body = {k: v for k, v in start.items() if k != 'exit_code'}
    async with sync_client(world) as client:
        response = await client.post(f'/jobs/{fj(job)}/observed', json=body, headers=BEARER)
    assert (response.status_code, response.json()) == (200, {'version': 1, 'recorded': True})
    assert world.log == ['commit']
    assert ((await world.job(job.id)).state, (await world.job(job.id)).worker) == ('running', 'w1')


async def test_a_database_failure_is_answered_503(world: World) -> None:
    """R43, D9: a database failure is answered 503, and changes nothing."""
    _task_id, job = await world.submit()
    before = await world.job(job.id)
    world.store.unavailable = StoreUnavailableError('down')
    async with sync_client(world) as client:
        response = await client.post(f'/jobs/{fj(job)}/observed', json=observed(), headers=BEARER)
    assert response.status_code == 503
    world.store.unavailable = None
    assert await world.job(job.id) == before


SYNC_LOG = 'shibui_runtime.factory.orchestrator.sync'


async def test_a_database_failure_of_a_finished_report_is_answered_503_and_the_next_is_recorded(
    world: World, caplog: pytest.LogCaptureFixture
) -> None:
    """A21: R43, D9, D44: a `finished` report is one unit, read nothing before it; a database failure is its only
    503, changes nothing, and the report sent again is recorded."""
    _task_id, job = await world.submit()
    await world.started(job)
    text = result_text()
    body = ended(world.outcome(job, result_sha256=sha256_of(text)), result=text).model_dump(mode='json')
    before = await world.job(job.id)
    world.store.unavailable = StoreUnavailableError('down')
    with caplog.at_level(logging.ERROR, logger=CORE_LOG):
        async with sync_client(world) as client:
            response = await client.post(f'/jobs/{fj(job)}/observed', json=body, headers=BEARER)
    assert (response.status_code, response.json()) == (503, {'detail': 'the database failed'})
    world.store.unavailable = None
    assert await world.job(job.id) == before
    [line] = [r.getMessage() for r in caplog.records if r.name == CORE_LOG]
    assert line.startswith(f'the report of {fj(job)} hit a database failure: ')
    async with sync_client(world) as client:
        response = await client.post(f'/jobs/{fj(job)}/observed', json=body, headers=BEARER)
    assert response.status_code == 200
    row = await world.job(job.id)
    assert (row.state, row.result) == ('finished', {'answer': 'heron'})


async def test_an_older_workers_outcome_with_artifact_keys_is_taken(world: World) -> None:
    """A21: R43, R44, R15; contracts R9, D19: the `finished` outcome of a worker from before the keys went, which still
    holds `artifact_keys`, is taken, and the job's row leaves the column empty (store R7)."""
    _task_id, job = await world.submit()
    await world.started(job)
    text = result_text()
    body = ended(world.outcome(job, result_sha256=sha256_of(text)), result=text).model_dump(mode='json')
    body['outcome']['artifact_keys'] = [c.artifact_key(job.task_id, job.id, 'result.json')]
    async with sync_client(world) as client:
        response = await client.post(f'/jobs/{fj(job)}/observed', json=body, headers=BEARER)
    assert (response.status_code, response.json()) == (200, {'version': 1, 'recorded': True})
    row = await world.job(job.id)
    assert (row.state, row.result, row.artifact_keys) == ('finished', {'answer': 'heron'}, [])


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
    """A20, A21: R44, D42, R46; contracts D19: taken as an end without an outcome, so the job is lost, its result
    ignored."""
    _task_id, job = await world.submit()
    with caplog.at_level(logging.WARNING, logger=SYNC_LOG):
        async with sync_client(world) as client:
            content = json.dumps(observed(outcome=outcome, result=result_text()))
            response = await client.post(f'/jobs/{fj(job)}/observed', content=content, headers=BEARER)
    assert (response.status_code, response.json()) == (200, {'version': 1, 'recorded': True})
    row = await world.job(job.id)
    assert (row.state, row.failure_detail, row.result) == ('lost', 'Error, exit 1: ', None)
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
    """R43, R47, R57, R64: no other route but the per-job call's, the run call's, the playbook call's and the workspace
    call's, FastAPI's docs pages and a health check included."""
    async with sync_client(world) as client:
        for path in ('/docs', '/redoc', '/openapi.json', '/health', '/'):
            assert (await client.get(path, headers=BEARER)).status_code == 404, path
        assert (await client.post('/jobs/observed', json=observed(), headers=BEARER)).status_code == 404
        assert (await client.post('/runs/sync', json={}, headers=BEARER)).status_code == 404
        assert (await client.post('/playbooks/sync', json={}, headers=BEARER)).status_code == 404
        assert (await client.post('/workspaces/sync', json={}, headers=BEARER)).status_code == 404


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


# --- the start (R1, R42, D49; A16, A22) ---

# R1's required variables (the start's tests above take them too)
OPERATOR_ENV = {
    'DATABASE_URL': 'postgresql://x',
    'FACTORY_ENV_FILE': '/x',
    'FACTORY_OPERATOR_TOKEN': OPERATOR_TOKEN,
}
# what an older chart gave the orchestrator, which it no longer reads (D49)
BROKER_ENV = {
    'AMQP_URL': 'amqp://factory-worker:x@rabbitmq/',  # not even the admin user
    'RABBITMQ_MANAGEMENT_URL': 'http://admin:mgmt-pw@rabbitmq:15672',
    'FACTORY_WORKER_AMQP_URL': 'amqp://admin:worker-pw@rabbitmq/',  # a privileged user
}


def test_the_operators_variables() -> None:
    """R1, R43: the sync call's token, out of the repr."""
    config = Config.from_env(OPERATOR_ENV)
    assert config.operator_token == OPERATOR_TOKEN
    assert OPERATOR_TOKEN not in repr(config)


@pytest.mark.parametrize('value', [None, ''], ids=['missing', 'empty'])
@pytest.mark.parametrize('name', list(OPERATOR_ENV))
def test_each_required_variable_stops_the_start(name: str, value: str | None) -> None:
    """R1: each of the three required variables missing or empty stops the start, named."""
    env = {k: v for k, v in OPERATOR_ENV.items() if k != name} | ({} if value is None else {name: value})
    with pytest.raises(SystemExit, match=f'^missing configuration: {name}$'):
        Config.from_env(env)


def test_the_brokers_variables_are_ignored() -> None:
    """R1, D49: `AMQP_URL`, `RABBITMQ_MANAGEMENT_URL` and `FACTORY_WORKER_AMQP_URL`, still set, change nothing."""
    assert Config.from_env(OPERATOR_ENV | BROKER_ENV) == Config.from_env(OPERATOR_ENV)


class Start:
    """`run()` up to the decisions due (R1, R42): the in-memory store, the sync calls' server on a free port, no
    Kubernetes variables and no ServiceAccount token; `steps` records the start's order."""

    def __init__(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        self.steps: list[str] = []
        self.ready = tmp_path / 'ready'
        self.port = free_port()
        self.store = MemoryStore()
        self.orchestrator: Orchestrator | None = None
        env_file = tmp_path / '.env.docker'
        env_file.write_text('CLAUDE_CODE_OAUTH_TOKEN=oa-1\n')
        no_claude = tmp_path / 'bin'  # `claude --version` can't run: the version is `unknown` (R26)
        no_claude.mkdir()
        self.env = {'FACTORY_ENV_FILE': str(env_file), 'PATH': str(no_claude)}
        start = self

        async def connect(url: str) -> MemoryStore:
            start.steps.append('migrations')
            return start.store

        async def take_due(self: Orchestrator) -> None:
            start.orchestrator = self
            task_id, uid = uuid4(), uuid4()
            async with httpx.AsyncClient(base_url=f'http://127.0.0.1:{start.port}', headers=BEARER) as client:
                try:
                    report = (await client.post(f'/jobs/{uuid4()}-a1/observed', json=observed())).status_code
                    run = (await client.post(f'/runs/{task_id}/sync', json=run_body(task_id, uid))).status_code
                    deleted = {'files': {}, 'deleted': True}  # of a name never recorded: it changes nothing
                    playbook = (await client.post('/playbooks/none-such/sync', json=deleted)).status_code
                    gone = {'spec': {'repos': {}}, 'deleted': True}  # of a name never recorded too (R68)
                    workspace = (await client.post('/workspaces/none-such/sync', json=gone)).status_code
                except httpx.ConnectError:
                    report = run = playbook = workspace = None
            start.steps.append(
                f'take_due: ready {start.ready.exists()}, a report answered {report}, a run {run}, a playbook '
                f'{playbook}, a workspace {workspace}'
            )
            raise RuntimeError('the test ends the run here')

        load_record = Orchestrator.load_record

        async def loaded(self: Orchestrator) -> None:
            await load_record(self)
            start.steps.append(f'record: ready {start.ready.exists()}')

        for name in [name for name in os.environ if name.startswith('KUBERNETES_')]:
            monkeypatch.delenv(name)
        monkeypatch.setattr(orchestrator_main, 'READY_FILE', self.ready)
        monkeypatch.setattr(orchestrator_main, 'SYNC_PORT', self.port)
        monkeypatch.setattr(PgStore, 'connect', connect)
        monkeypatch.setattr(Orchestrator, 'take_due', take_due)
        monkeypatch.setattr(Orchestrator, 'load_record', loaded)

    async def run(self, env: dict[str, str]) -> None:
        with pytest.raises(RuntimeError, match='ends the run here'):
            await run(env | self.env)


@pytest.fixture
def start(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Start:
    return Start(tmp_path, monkeypatch)


@pytest.mark.parametrize('extra', [{}, BROKER_ENV], ids=['three', 'with-the-broker'])
async def test_the_operators_start_in_order(start: Start, extra: dict[str, str]) -> None:
    """R1, R42, D49, R64, R69 (A22, A23, A24): with its three variables alone, no Kubernetes variables and no token
    file, the migrations, the record's playbooks and workspaces, the sync calls' server, the ready file, then the
    decisions due, a report, a run call, a playbook call and a workspace call answered meanwhile; the broker's variables
    of an older chart change nothing; at the stop the server is closed."""
    await start.run(OPERATOR_ENV | extra)
    assert start.steps == [
        'migrations',
        'record: ready False',
        'take_due: ready True, a report answered 200, a run 200, a playbook 200, a workspace 200',
    ]
    assert not any(name.startswith('KUBERNETES_') for name in os.environ)
    assert start.orchestrator is not None
    assert not listening(start.port)


async def test_a_taken_port_fails_the_start(start: Start) -> None:
    """R42, R43: a port the sync calls can't listen on stops the start, naming the port, with no ready file."""
    with socket.socket() as taken:
        taken.bind(('0.0.0.0', start.port))  # noqa: S104
        taken.listen()
        with pytest.raises(SystemExit, match=f'^the sync call cannot listen on port {start.port}: '):
            await run(OPERATOR_ENV | start.env)
    assert not any(step.startswith('take_due') for step in start.steps)
    assert not start.ready.exists()


# --- M8b: the start without S3 (R1, D44; A21) ---


async def test_the_start_needs_no_s3(
    start: Start, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """A21: R1, R19, R42, D44: without FACTORY_S3_BUCKET or any AWS variable the start succeeds and its sweeps, which
    take the decisions due, follow its ready file; its log holds no bucket check."""
    taken: list[bool] = []

    async def take_due(self: Orchestrator) -> None:
        taken.append(start.ready.exists())
        if len(taken) == 2:
            raise RuntimeError('the test ends the run here')

    monkeypatch.setattr(Orchestrator, 'take_due', take_due)
    caplog.set_level(logging.INFO)
    env = OPERATOR_ENV | {'FACTORY_SWEEP_S': '0.01'}
    assert not [name for name in env | start.env if name.startswith('AWS_') or 'S3' in name]
    await start.run(env)
    assert taken == [True, True]  # at start, then the sweep's
    assert not [r.getMessage() for r in caplog.records if 'bucket check' in r.getMessage()]


# --- M9: the status events in the record (R22, R54, D47; A22) ---


async def test_every_status_event_is_recorded_with_its_seq(world: World) -> None:
    """A22: R54, D47, R22: each `JobStatus` and `TaskStatus` is in `status_events` with its `seq`, without a gap, and
    the start report of a cancelled task's job repeats no `cancelled` (R44)."""
    task_id, job = await world.submit()
    await world.run_job(job, {'answer': 'heron'})
    assert (await world.task(task_id)).state == 'done'
    await world.reply(task_id)
    second = (await world.jobs(task_id))[-1]
    assert second.state == 'queued'
    await world.cancel(task_id)  # its `FactoryJob` listed: the job stays, for its `Deleted` report (R55)
    await world.started(second)
    await world.failed(second, reason='cancelled')
    recorded = await world.recorded_events(task_id)
    assert recorded == world.rows(task_id)
    assert [e['seq'] for e in recorded] == list(range((await world.task(task_id)).status_seq))
    assert [(e['kind'], e['state']) for e in recorded][-3:] == [
        ('task_status', 'cancelled'),
        ('job_status', 'running'),
        ('job_status', 'failed'),
    ]


async def test_a_rolled_back_unit_leaves_no_status_event(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    """A22: R54: a unit that fails after its `JobStatus` writes none."""
    task_id, job = await world.submit()
    await world.started(job)
    before = await world.recorded_events(task_id)

    async def broken(*args: Any, **kwargs: Any) -> None:
        raise RuntimeError('a bug')

    monkeypatch.setattr(world.orch, '_mark_due', broken)
    with pytest.raises(RuntimeError, match='a bug'):
        await world.finished(job)
    assert await world.recorded_events(task_id) == before
    assert (await world.job(job.id)).state == 'running'


# --- M9: the paths a run changes for every task (R44, R55; A22) ---


@pytest.mark.parametrize('started', [False, True], ids=['queued', 'running'])
async def test_a_deleted_report_of_a_cancelled_tasks_job_fails_it_as_cancelled(
    world: World, caplog: pytest.LogCaptureFixture, started: bool
) -> None:
    """A22: R55, R44: a `Deleted` report of a job whose task is cancelled fails it with `cancelled` in place of
    `deleted`, without a retry, logged at INFO; nothing follows."""
    task_id, job = await world.submit('test-flow')  # `count`: a fresh retry
    if started:
        await world.started(job)
    await world.cancel(task_id)  # its `FactoryJob` listed, which the operator deletes
    calls = len(world.router.calls())
    with caplog.at_level(logging.INFO, logger=CORE_LOG):
        assert await world.orch.observe(fj(job), report('Deleted', 'deleted by hand')) is True
    row = await world.job(job.id)
    assert (row.state, row.attempt, row.failure_reason, row.failure_detail) == (
        'failed',
        1,
        'cancelled',
        'deleted by hand',
    )
    task = await world.task(task_id)
    assert (task.state, task.decision_due_at) == ('cancelled', None)
    assert len(world.router.calls()) == calls
    assert [r.levelno for r in caplog.records if r.name == CORE_LOG and str(job.id) in r.getMessage()] == [logging.INFO]


# --- M9: the run call (R47 to R56, D45 to D50; A22, inputs A7) ---

LOADED = 'job, question, small-change, software-change, test-flow, test-guards'


async def tables(world: World) -> Any:
    """The whole record as the memory store holds it, to compare before and after a unit."""
    return copy.deepcopy(world.store.tables)


async def inputs(world: World, task_id: UUID) -> list[InputRow]:
    async with world.store.transaction() as tx:
        return await tx.inputs_of_task(task_id)


async def done_run(world: World, playbook: str = 'question', **fields: Any) -> tuple[UUID, UUID, JobRow]:
    """A run whose first job finished, its task `done` by the router's rule (R48, R15, R34)."""
    task_id, uid, _ = await world.new_run(playbook, **fields)
    [job] = await world.jobs(task_id)
    await world.run_job(job, {'answer': 'heron'})
    assert (await world.task(task_id)).state == 'done'
    return task_id, uid, job


def verdicts(answer: c.RunAnswer) -> list[tuple[str, str, str | None]]:
    return [(v.name, v.verdict, v.reason) for v in answer.messages]


async def test_a_new_run_is_recorded_with_its_uid_prompt_inputs_and_first_job(world: World) -> None:
    """A22, inputs A7: R48, R7, R53, R54, R56, D50, inputs R8, R23, D18: the task, `running`, its ID the run's name and
    its `run_uid` the run's uid, recorded as R48 has it; its prompt under the task's ID, with its files' rows;
    R7's first job `queued` without a `FactoryJob` from the orchestrator; the answer names that job's `FactoryJob` with
    its stored spec; its status events recorded."""
    task_id, uid = uuid4(), uuid4()
    files = [run_file(task_id, task_id, 'note.txt', 5), run_file(task_id, task_id, 'a.png', 0)]
    spec = run_spec(files=files, linearIssue='ENG-7', source='tui', template=None)
    answer = await world.run_call(task_id, spec, uid=uid)
    task = await world.task(task_id)
    assert (task.run_uid, task.state, task.playbook, task.repo, task.ref) == (
        uid,
        'running',
        'question',
        'alpha',
        'master',
    )
    assert (task.source, task.linear_issue, task.template, task.phase) == ('tui', 'ENG-7', None, 'answer')
    [job] = await world.jobs(task_id)
    [prompt] = await world.messages(task_id)
    assert (prompt.id, prompt.kind, prompt.text, prompt.source) == (task_id, 'prompt', 'What does note.txt say?', 'tui')
    assert (prompt.job_id, prompt.refused) == (job.id, False)
    assert [(i.message_id, i.name, i.key, i.bytes, i.sha256) for i in await inputs(world, task_id)] == [
        (task_id, 'a.png', f'inputs/{task_id}/{task_id}/a.png', 0, 'a' * 64),
        (task_id, 'note.txt', f'inputs/{task_id}/{task_id}/note.txt', 5, 'a' * 64),
    ]
    assert (job.state, job.attempt, job.template) == ('queued', 1, 'answer')
    assert [i['name'] for i in job.spec['inputs']] == ['a.png', 'note.txt']  # inputs R10: by name
    assert answer == c.RunAnswer(
        recorded=True,
        state='running',
        phase='answer',
        cost_usd=0.0,
        factory_jobs=(
            c.FactoryJobToCreate(name=fj(job), job=c.ClaudeJob.model_validate(job.spec).model_dump(mode='json')),
        ),
        workspace=FIXTURE_NAME,
    )
    assert [(e['kind'], e['seq'], e['state']) for e in await world.recorded_events(task_id)] == [
        ('task_status', 0, 'running'),
        ('job_status', 1, 'queued'),
    ]


async def test_a_job_run_takes_its_template_and_its_spec_wins(world: World) -> None:
    """A22: R48: the `template`'s fields that are api R4's, the spec's own `repo`, `ref` and `prompt` over them, a
    null counting as absent; the task carries the template as `POST /tasks` stores it, and its first job runs it."""
    task_id, uid = uuid4(), uuid4()
    template = TEMPLATE | {'ref': 'dev', 'prompt': 'the template one', 'model': None}
    answer = await world.run_call(task_id, run_spec('job', template=template, ref='v1', prompt='the spec one'), uid=uid)
    assert answer.recorded
    task = await world.task(task_id)
    assert task.template is not None
    assert (task.ref, task.template['ref'], task.template['prompt'], task.template['model']) == (
        'v1',
        'v1',
        'the spec one',
        None,
    )
    [job] = await world.jobs(task_id)
    assert (job.spec['ref'], job.spec['prompt']) == ('v1', 'the spec one')


async def test_a_template_as_the_api_writes_it_is_taken(world: World) -> None:
    """A22: R48 (api D35, R27): a template the API wrote into a run, `JobTemplate`'s dump with every field of `tools`
    and `limits`, holds no unknown field, and the task records it as it is."""
    template = JobTemplate.model_validate(TEMPLATE | {'limits': {'timeout_s': 60, 'max_budget_usd': 1}})
    written = template.model_dump(mode='json')
    assert set(written['tools']) == set(c.ToolPolicy.model_fields)
    assert set(written['limits']) == set(c.Limits.model_fields)
    task_id, _, answer = await world.new_run('job', template=written)
    assert answer.factory_jobs
    assert (await world.task(task_id)).template == written


async def test_a_reply_to_a_task_whose_stored_template_holds_unknown_fields_is_taken(world: World) -> None:
    """A22: R50 (api D35): a task's stored template is read as before, its unknown fields ignored, so a reply to a task
    stored with them is taken and its next job renders."""
    task_id, uid, _ = await done_run(world, 'job')
    stored = dict((await world.task(task_id)).template or {})
    stored |= {'session': {'mode': 'new'}, 'tools': {**stored['tools'], 'disallowed': ['Bash']}}
    async with world.store.transaction() as tx:
        await tx.update_task(task_id, template=stored)
    answer = await world.run_call(task_id, uid=uid, messages=[run_message('reply', text='Go on.')])
    assert [verdict for _, verdict, _ in verdicts(answer)] == ['accepted']
    job = (await world.jobs(task_id))[-1]
    assert (job.state, job.spec['prompt']) == ('queued', 'Go on.')


async def test_a_reply_to_a_task_whose_stored_template_no_longer_validates_is_refused_and_a_cancel_after_it_is_taken(
    world: World,
) -> None:
    """A22: R50, R6a, R10 (api R9): a reply to a task whose stored template no longer validates is refused, with the
    validation's errors as its reason, and recorded refused without its files' rows; a cancel after it in the same
    call is taken."""
    task_id, uid, _ = await done_run(world, 'job')
    stored = {k: v for k, v in ((await world.task(task_id)).template or {}).items() if k != 'result_schema'}
    async with world.store.transaction() as tx:
        await tx.update_task(task_id, template=stored)
    reply_id, cancel_id = uuid4(), uuid4()
    reply = run_message('reply', name=reply_id, text='Go on.', files=[run_file(task_id, reply_id, 'log.txt')])
    answer = await world.run_call(task_id, uid=uid, messages=[reply, run_message('cancel', name=cancel_id)])
    reason = "the task's job template does not validate: result_schema: Field required"
    assert verdicts(answer) == [(str(reply_id), 'refused', reason), (str(cancel_id), 'accepted', None)]
    row = await message(world, reply_id)
    assert (row.kind, row.refused, row.taken_at) == ('reply', True, None)
    assert await inputs(world, task_id) == []
    assert (await world.task(task_id)).state == 'cancelled'
    assert len(await world.jobs(task_id)) == 1


async def test_the_same_run_call_again_changes_nothing(world: World) -> None:
    """A22: R49, R53: a call sent again after its answer was lost finds its run recorded, changes nothing, and is
    answered from the record as it is then."""
    task_id, uid = uuid4(), uuid4()
    spec = run_spec(files=[run_file(task_id, task_id)])
    first = await world.run_call(task_id, spec, uid=uid)
    before = await tables(world)
    again = await world.run_call(task_id, spec, uid=uid)
    assert await tables(world) == before
    assert again == first


async def test_a_run_without_source_is_recorded_as_kubectl(world: World) -> None:
    """A22: R48, R50, contracts D26: a run, and a message, that name no `source` are recorded as `kubectl`."""
    task_id, uid, _ = await done_run(world)
    task = await world.task(task_id)
    assert task.source == 'kubectl'
    reply = run_message('reply')
    answer = await world.run_call(task_id, uid=uid, messages=[reply])
    assert verdicts(answer) == [(reply['name'], 'accepted', None)]
    assert [(m.kind, m.source) for m in await world.messages(task_id) if m.kind in ('prompt', 'reply')] == [
        ('prompt', 'kubectl'),
        ('reply', 'kubectl'),
    ]


def big_files(task_id: UUID, sizes: list[int]) -> list[dict[str, Any]]:
    return [run_file(task_id, task_id, f'f{i}.bin', size) for i, size in enumerate(sizes)]


MIB = 2**20
REFUSED_RUNS = [
    pytest.param(lambda t: run_spec('nope'), f"no playbook 'nope': the orchestrator loaded {LOADED}", id='playbook'),
    pytest.param(lambda t: run_spec(''), f"no playbook '': the orchestrator loaded {LOADED}", id='empty playbook'),
    pytest.param(  # R70: the record holds no workspace, so the list is the mounted file's repos (D60)
        lambda t: run_spec(repo='nope'),
        "no workspace has the repo 'nope': recorded: alpha, beta, delta, gamma",
        id='repo',
    ),
    pytest.param(lambda t: run_spec(repo=None), 'repo: Field required', id='no repo'),
    pytest.param(lambda t: run_spec(prompt=None), 'prompt: Field required', id='no prompt'),
    pytest.param(lambda t: run_spec(ref='-x'), 'ref: String should match pattern', id='ref'),
    pytest.param(
        lambda t: run_spec(template={'model': 'haiku'}),
        "playbook question declares its templates: model is a job template's field",
        id='template field',
    ),
    pytest.param(
        lambda t: run_spec(template={'model': None}),
        'a template for a playbook without task_template',
        id='template of none',
    ),
    pytest.param(
        lambda t: run_spec(template={'other': None}),
        'the template holds unknown fields: other',
        id='unknown template key',
    ),
    pytest.param(
        lambda t: run_spec('job', template=TEMPLATE | {'credential': False}),
        'the template holds unknown fields: credential',
        id='unknown template field',
    ),
    pytest.param(
        lambda t: run_spec('job', template=TEMPLATE | {'tools': {'disallowed': ['Bash'], 'credential': False}}),
        'the job template holds unknown fields: tools.disallowed, tools.credential',
        id='unknown tools field',
    ),
    pytest.param(
        lambda t: run_spec('job', template=TEMPLATE | {'limits': {'timeout_s': 60, 'max_budget': 1}}),
        'the job template holds unknown fields: limits.max_budget',
        id='unknown limits field',
    ),
    pytest.param(
        lambda t: run_spec(template={}), 'a template for a playbook without task_template', id='empty template'
    ),
    pytest.param(lambda t: run_spec('job', template=None), 'repo: Field required', id='job without template'),
    pytest.param(
        lambda t: run_spec('job', template=TEMPLATE | {'pool': 'gpu'}),
        "pool 'gpu': only 'default' exists",
        id='pool',
    ),
    pytest.param(
        lambda t: run_spec('job', template=TEMPLATE | {'limits': {'timeout_s': 20_000}}),
        'the job template does not validate: limits.timeout_s: Input should be less than or equal to 10800',
        id='timeout',
    ),
    pytest.param(
        lambda t: run_spec('job', template=TEMPLATE | {'prompt': 'x' * 300_000}),
        'the job spec is ',
        id='spec size',
    ),
    pytest.param(lambda t: run_spec(prompt='x' * (64 * 1024 + 1)), 'the prompt is above 64 KiB of UTF-8', id='prompt'),
    pytest.param(lambda t: run_spec(linearIssue='eng-7'), 'linear_issue: String should match pattern', id='issue'),
    pytest.param(
        lambda t: run_spec(source='cli'),
        "source: Input should be 'tui', 'web', 'linear', 'api' or 'kubectl'",
        id='source',
    ),
    pytest.param(
        lambda t: run_spec(files=[run_file(t, t, 'CLAUDE.md')]),
        'file CLAUDE.md: name: Value error, ',
        id='file name',
    ),
    pytest.param(
        lambda t: run_spec(files=[{'name': 'a.txt', 'key': f'inputs/{t}/{t}/a.txt', 'bytes': 1}]),
        'file a.txt: sha256: Field required',
        id='file sha256',
    ),
    pytest.param(
        lambda t: run_spec(files=[run_file(t, uuid4(), 'a.txt')]),
        'file a.txt: its key is not inputs/{t}/{t}/a.txt',
        id='file key',
    ),
    pytest.param(
        lambda t: run_spec(files=[run_file(t, t, 'a.txt'), run_file(t, t, 'a.txt')]),
        'file a.txt: the name is given twice',
        id='file twice',
    ),
    pytest.param(
        lambda t: run_spec(files=big_files(t, [21 * MIB])),
        'file f0.bin: bytes: Input should be less than or equal to 20971520',
        id='file size',
    ),
    pytest.param(
        lambda t: run_spec(files=big_files(t, [1] * 21)),
        'file f20.bin: a request holds at most 20 files',
        id='21 files',
    ),
    pytest.param(
        lambda t: run_spec(files=big_files(t, [15 * MIB, 6 * MIB])),
        'file f1.bin: the files are above 20 MiB in all',
        id='20 MiB',
    ),
]


@pytest.mark.parametrize(('make', 'reason'), REFUSED_RUNS)
async def test_each_check_of_post_tasks_refuses_a_run_with_the_apis_reason(
    world: World, make: Any, reason: str
) -> None:
    """A22, inputs A7: R48, D46, R53, inputs R23: each check of `POST /tasks` (api R4's body, api R5), run by the same
    code, and each file reference's, refuses the run with its reason in the API's words, an unknown playbook at once
    (D55); nothing is written, and the answer carries `recorded` false and `refused` alone."""
    task_id = uuid4()
    before = await tables(world)
    answer = await world.run_call(task_id, make(task_id), uid=uuid4())
    assert answer.refused is not None
    assert answer.refused.startswith(reason.replace('{t}', str(task_id)))
    assert answer == c.RunAnswer(recorded=False, refused=answer.refused)
    assert await tables(world) == before


async def test_a_run_whose_name_is_a_task_of_another_uid_or_of_none_is_refused(world: World) -> None:
    """A22: R49, D50, R52: a run named after a task recorded with another uid, or after a task without a run, is
    refused, deleted or not, and nothing is written."""
    task_id, _, _ = await world.new_run()
    plain = await world.new_task()  # a task from before M9
    before = await tables(world)
    for name in (task_id, plain):
        for deleted in (False, True):
            answer = await world.run_call(name, uid=uuid4(), deleted=deleted, messages=[run_message('cancel')])
            assert answer == c.RunAnswer(recorded=False, refused=f'the task {name} belongs to another run')
    assert await tables(world) == before


async def test_a_run_whose_name_isnt_a_uuid_or_is_a_messages_id_is_refused(world: World) -> None:
    """A22: R48, D50: a name that isn't a UUID in its lower-case form, or that is a recorded message's ID (its prompt
    would take it), refuses the run; nothing is written."""
    task_id = await world.new_task()  # a task from before M9, whose prompt's ID isn't the task's
    [prompt] = await world.messages(task_id)
    before = await tables(world)
    upper = str(uuid4()).upper()
    for name, reason in [
        ('not-a-uuid', 'the name not-a-uuid is not a UUID in lower case'),
        (upper, f'the name {upper} is not a UUID in lower case'),
        (str(prompt.id), f'the name {prompt.id} is the ID of a recorded message'),
    ]:
        assert await world.run_call(name, uid=uuid4()) == c.RunAnswer(recorded=False, refused=reason)
    assert await tables(world) == before


async def test_a_deleted_run_naming_no_task_is_answered_recorded(world: World) -> None:
    """A22: R52, R53: nothing is recorded, and the answer is `recorded` alone."""
    before = await tables(world)
    for name in (str(uuid4()), 'not-a-uuid'):
        answer = await world.run_call(name, uid=uuid4(), deleted=True, messages=[run_message()])
        assert answer == c.RunAnswer(recorded=True)
    assert await tables(world) == before


async def test_a_listed_factoryjob_that_wasnt_refused_changes_nothing(world: World) -> None:
    """A22: R51, R53: a listed `FactoryJob` of a `queued` job's current attempt that the cluster didn't refuse changes
    nothing, whatever its `phase`, and the answer no longer names it; a name that doesn't parse or names another
    attempt or no job changes nothing, refused or not."""
    task_id, uid, _ = await world.new_run()
    [job] = await world.jobs(task_id)
    others = [{'name': 'x'}, {'name': fj(job, 2), 'refused': 'no'}, {'name': f'{uuid4()}-a1', 'phase': 'Running'}]
    before = await tables(world)
    answer = await world.run_call(task_id, uid=uid, factory_jobs=[{'name': fj(job), 'phase': 'Pending'}, *others])
    assert answer.factory_jobs == ()
    world.clock.advance(5)
    await world.run_call(task_id, uid=uid, factory_jobs=[{'name': fj(job), 'phase': 'Running'}])
    assert await tables(world) == before  # R51: a job's start comes from R43's reports alone


async def test_a_listed_factoryjob_of_another_tasks_job_changes_nothing(world: World) -> None:
    """A22: R51: a listed `FactoryJob` that names a `queued` job of another task, a run's or one without a run, listed
    or refused, changes nothing of that job or its task."""
    task_id, uid, _ = await world.new_run()
    other_id, _, _ = await world.new_run()
    [theirs] = await world.jobs(other_id)
    plain_id = await world.new_task()  # a task from before M9, with a queued job
    plain = job_row(plain_id, world.clock())
    async with world.store.transaction() as tx:
        await tx.insert_job(plain)
    before = [await world.task(other_id), theirs, await world.task(plain_id), await world.job(plain.id)]
    for job in (theirs, plain):
        for listed in ({'name': fj(job), 'phase': 'Pending'}, {'name': fj(job), 'refused': 'no'}):
            await world.run_call(task_id, uid=uid, factory_jobs=[listed])
    assert [await world.task(other_id), await world.job(theirs.id)] == before[:2]
    assert [await world.task(plain_id), await world.job(plain.id)] == before[2:]


async def test_a_refused_factoryjob_fails_its_job_with_the_api_servers_message_and_r20s_question(world: World) -> None:
    """A22: R51, R20: a create the cluster refused fails its job, `invalid_spec` with the API server's message, and the
    running task waits with R20's question; the answer names no `FactoryJob` to create."""
    task_id, uid, _ = await world.new_run()
    [job] = await world.jobs(task_id)
    message = 'FactoryJob.shibui-runtime.crichter.io "x" is invalid: spec.job: unknown field'
    answer = await world.run_call(task_id, uid=uid, factory_jobs=[{'name': fj(job), 'refused': message}])
    row = await world.job(job.id)
    assert (row.state, row.failure_reason, row.failure_detail) == ('failed', 'invalid_spec', message)
    question = refused_question(row, message)
    assert (answer.state, answer.question, answer.factory_jobs) == ('waiting', question, ())
    assert (await world.task(task_id)).question == question


async def test_a_stored_spec_that_no_longer_validates_is_failed_and_not_listed(world: World) -> None:
    """A22: R53, R21a: a `queued` job whose stored spec no longer validates fails in the call's unit, with R21a's
    question, and isn't named in the answer."""
    task_id, uid, _ = await world.new_run()
    [job] = await world.jobs(task_id)
    async with world.store.transaction() as tx:
        await tx.update_job(job.id, spec={**job.spec, 'attempt': 0})
    answer = await world.run_call(task_id, uid=uid)
    row = await world.job(job.id)
    assert (row.state, row.failure_reason) == ('failed', 'invalid_spec')
    assert row.failure_detail is not None
    assert row.failure_detail.startswith('attempt: ')
    assert (answer.state, answer.question, answer.factory_jobs) == (
        'waiting',
        invalid_spec_question(row, row.failure_detail),
        (),
    )


async def test_two_messages_in_one_call_are_taken_in_order(world: World) -> None:
    """A22: R50, R8, R38: the second judged on the task as the first left it: the first reply is taken and marks
    a decision due, so the second is refused, recorded as refused (R6a); the answer says `deciding`; the decision
    follows the answer, and its job gets no `FactoryJob` from the orchestrator (R56)."""
    task_id, uid, _ = await done_run(world)
    first, second = run_message('reply', text='Go on.'), run_message('reply', text='And this too.')
    answer = await world.run_call(task_id, uid=uid, messages=[first, second])
    assert verdicts(answer) == [
        (first['name'], 'accepted', None),
        (second['name'], 'refused', f'task {task_id} is running: a reply waits for its end'),
    ]
    assert (answer.state, answer.deciding) == ('running', True)
    replies = [
        (str(m.id), m.refused, m.taken_at is not None) for m in await world.messages(task_id) if m.kind == 'reply'
    ]
    assert replies == [(first['name'], False, True), (second['name'], True, False)]
    jobs = await world.jobs(task_id)
    assert [j.state for j in jobs] == ['finished', 'queued']  # the router's `start_job` after the answer (R38)
    later = await world.run_call(task_id, uid=uid)
    assert (later.deciding, [j.name for j in later.factory_jobs]) == (False, [fj(jobs[1])])


async def test_a_message_sent_again_gets_its_first_verdict(world: World) -> None:
    """A22: R50: a message the record holds, of this task and of its type's kind, is a repeat: its recorded verdict,
    and no change."""
    task_id, uid, _ = await done_run(world)
    first, second = run_message('reply'), run_message('reply')
    await world.run_call(task_id, uid=uid, messages=[first, second])
    before = await tables(world)
    answer = await world.run_call(task_id, uid=uid, messages=[second, first])
    assert verdicts(answer) == [
        (second['name'], 'refused', 'refused when it was recorded'),
        (first['name'], 'accepted', None),
    ]
    assert await tables(world) == before


async def test_messages_of_another_task_or_kind_or_name_or_type_are_refused_and_not_recorded(world: World) -> None:
    """A22: R50: a name that is a message of another task or kind, a name that isn't a UUID, or an unknown `type` is
    refused, and not recorded."""
    task_id, uid, _ = await done_run(world)
    other_id, other_uid, _ = await done_run(world)
    theirs = run_message('reply')
    await world.run_call(other_id, uid=other_uid, messages=[theirs])
    before = await tables(world)
    messages = [
        run_message('reply', name=theirs['name']),
        run_message('cancel', name=theirs['name']),
        run_message('cancel', name=task_id),  # its prompt's ID
        run_message('reply', name='not-a-uuid'),
        run_message('note', text='?'),
    ]
    answer = await world.run_call(task_id, uid=uid, messages=messages)
    assert verdicts(answer) == [
        (theirs['name'], 'refused', f'the name {theirs["name"]} names a reply of task {other_id}, not a reply'),
        (theirs['name'], 'refused', f'the name {theirs["name"]} names a reply of task {other_id}, not a cancel'),
        (str(task_id), 'refused', f'the name {task_id} names a prompt of task {task_id}, not a cancel'),
        ('not-a-uuid', 'refused', 'the name not-a-uuid is not a UUID in lower case'),
        (messages[4]['name'], 'refused', "the type 'note' is not reply, approval or cancel"),
    ]
    assert await tables(world) == before


REFUSED_MESSAGES = [
    pytest.param('reply', {'text': None}, 'text: Field required', id='reply without text'),
    pytest.param('reply', {'text': None, 'source': 'tui'}, 'text: Field required', id='reply from tui without text'),
    pytest.param('reply', {'approved': True}, 'approved: Extra inputs are not permitted', id='reply approved'),
    pytest.param('cancel', {'approved': False}, 'approved: Extra inputs are not permitted', id='cancel approved'),
    pytest.param('reply', {'text': 'x' + 'é' * 40_000}, 'the reply is above 64 KiB of UTF-8', id='reply size'),
    pytest.param('approval', {'approved': None}, 'approved: Field required', id='approval without approved'),
    pytest.param('approval', {'text': 'x' * (64 * 1024 + 1)}, 'the text is above 64 KiB of UTF-8', id='approval size'),
    pytest.param('cancel', {'text': 'x' * (64 * 1024 + 1)}, 'the reason is above 64 KiB of UTF-8', id='cancel size'),
    pytest.param(
        'reply',
        {'source': 'cli'},
        "source: Input should be 'tui', 'web', 'linear', 'api' or 'kubectl'",
        id='source',
    ),
    pytest.param('approval', {'files': 'one'}, 'files: Extra inputs are not permitted', id='approval files'),
    pytest.param('cancel', {'files': 'one'}, 'files: Extra inputs are not permitted', id='cancel files'),
    pytest.param(
        'reply', {'files': 'held'}, 'file note.txt: the task holds a file of that name already', id='file held'
    ),
    pytest.param('reply', {'files': 'key'}, 'file a.txt: its key is not ', id='file key'),
]


@pytest.mark.parametrize(('kind', 'fields', 'reason'), REFUSED_MESSAGES)
async def test_a_messages_422_checks_refuse_it_with_the_apis_reason(
    world: World, kind: str, fields: dict[str, Any], reason: str
) -> None:
    """A22, inputs A7: R50's 422 checks of a message and its row recorded as refused (D46, R6a, inputs R23)."""
    task_id, uid, _ = await done_run(world)
    async with world.store.transaction() as tx:  # the prompt's file, inputs D5
        await tx.insert_input(
            InputRow(
                task_id=task_id, message_id=task_id, name='note.txt', key=f'inputs/{task_id}/{task_id}/note.txt',
                sha256='a' * 64, bytes=3, created_at=world.clock(),
            )
        )  # fmt: skip
    name = uuid4()
    files = {
        'one': [run_file(task_id, name, 'a.txt')],
        'held': [run_file(task_id, name, 'b.txt'), run_file(task_id, name, 'note.txt')],
        'key': [run_file(task_id, task_id, 'a.txt')],
    }
    if 'files' in fields:
        fields = fields | {'files': files[fields['files']]}
    message = run_message(kind, name=name, **fields)
    before_task = await world.task(task_id)
    answer = await world.run_call(task_id, uid=uid, messages=[message])
    [(_, verdict, got)] = verdicts(answer)
    assert verdict == 'refused'
    assert got is not None
    assert got.startswith(reason)
    row = (await world.messages(task_id))[-1]
    text = message.get('text') or ''
    if len(text.encode()) > 64 * 1024:  # cut to 64 KiB of UTF-8, the last `é` not cut in two
        text = 'x' * 64 * 1024 if text.startswith('xx') else 'x' + 'é' * 32_767
    assert (row.id, row.kind, row.refused, row.text, row.taken_at) == (name, kind, True, text, None)
    assert len(row.text.encode()) <= 64 * 1024
    source = fields.get('source')
    assert row.source == (source if source in get_args(c.Source) else 'kubectl')
    assert row.approved == (message.get('approved') if kind == 'approval' else None)
    assert [i.name for i in await inputs(world, task_id)] == ['note.txt']
    assert await world.task(task_id) == before_task


async def test_a_job_runs_reply_whose_job_fails_its_check_is_refused(world: World) -> None:
    """A22: R50, D46: for a task with a job template, a reply whose job fails api R5's checks is refused with the
    API's reason, as `POST /tasks/{id}/messages` refuses it (api R9)."""
    task_id, uid, _ = await done_run(world, 'job')
    answer = await world.run_call(task_id, uid=uid, messages=[run_message('reply', text='x' * 300_000)])
    [(_, verdict, reason)] = verdicts(answer)
    assert verdict == 'refused'
    assert reason is not None
    assert reason.startswith('the job spec is ')
    assert reason.endswith(' bytes, above 256 KiB')


async def test_a_run_replys_trigger_has_its_message(world: World) -> None:
    """A22: R50, R8, R34, R41, store R18: a run's reply with files is recorded with its files' rows under its own ID,
    starts a stint and is the trigger of a decision that names its message; the job it leads to is recorded on it."""
    task_id, uid, _ = await done_run(world)
    name = uuid4()
    reply = run_message('reply', name=name, text='Look at this.', files=[run_file(task_id, name, 'log.txt')])
    answer = await world.run_call(task_id, uid=uid, messages=[reply])
    assert verdicts(answer) == [(str(name), 'accepted', None)]
    decision = (await decisions(world, task_id))[-1]
    assert decision.trigger == Trigger(kind='reply', message_id=name)
    row = await message(world, name)
    job = (await world.jobs(task_id))[-1]
    assert (row.kind, row.text, row.taken_at is not None, row.job_id) == ('reply', 'Look at this.', True, job.id)
    assert (await world.task(task_id)).stint_started_at == row.taken_at
    assert [(i.message_id, i.name) for i in await inputs(world, task_id)] == [(name, 'log.txt')]
    assert [i['name'] for i in job.spec['inputs']] == ['log.txt']


async def refused_while_running(world: World, task_id: UUID, uid: UUID, file: dict[str, Any]) -> None:
    """A reply with `file`, refused by R8 for the running task's state, recorded refused (R6a)."""
    name = uuid4()
    file = file | {'key': c.input_key(task_id, name, file['name'])}
    answer = await world.run_call(task_id, uid=uid, messages=[run_message('reply', name=name, files=[file])])
    assert verdicts(answer) == [(str(name), 'refused', f'task {task_id} is running: a reply waits for its end')]
    assert (await message(world, name)).refused


async def wait_after_first_job(world: World, task_id: UUID) -> None:
    """The running task's first job finishes, and the router asks: the task waits."""
    [job] = await world.jobs(task_id)
    world.router.decide(ask('Anything else?'))
    await world.run_job(job, {'answer': 'heron'})
    assert (await world.task(task_id)).state == 'waiting'


async def test_a_reply_refused_for_its_state_leaves_its_file_name_free(world: World) -> None:
    """A22, inputs A7: R50, inputs R23, D5: a reply with a file that R8 refuses, the task running, gets no `inputs`
    row; once the task waits, the same file name in a new reply is accepted, its row written as before, and the next
    job's spec lists the file."""
    task_id, uid, _ = await world.new_run()
    await refused_while_running(world, task_id, uid, run_file(task_id, task_id, 'log.txt', 4))
    assert await inputs(world, task_id) == []
    await wait_after_first_job(world, task_id)
    name = uuid4()
    file = run_file(task_id, name, 'log.txt', 4)
    answer = await world.run_call(task_id, uid=uid, messages=[run_message('reply', name=name, files=[file])])
    assert verdicts(answer) == [(str(name), 'accepted', None)]
    row = await message(world, name)
    assert [(i.message_id, i.name, i.key, i.bytes, i.sha256, i.created_at) for i in await inputs(world, task_id)] == [
        (name, 'log.txt', file['key'], 4, 'a' * 64, row.created_at)
    ]
    job = (await world.jobs(task_id))[-1]
    assert (job.state, row.job_id) == ('queued', job.id)
    assert [(i['name'], i['key']) for i in job.spec['inputs']] == [('log.txt', file['key'])]


@pytest.mark.parametrize(('held', 'size'), [(49, 1), (1, 100 * MIB - 1)], ids=['50 files', '100 MiB'])
async def test_a_refused_replys_files_count_towards_no_limit(world: World, held: int, size: int) -> None:
    """A22, inputs A7: R50, inputs R23, D7: a reply refused by R8 holds no file, so it takes nothing of the task's 50
    files and 100 MiB: a task one file, or one byte, below a limit takes a refused reply's file and then an accepted
    one's, which would pass the limit if the refused one counted."""
    task_id, uid, _ = await world.new_run()
    async with world.store.transaction() as tx:  # the prompt's files, written by hand (inputs R8)
        for i in range(held):
            name = f'p{i}.txt'
            await tx.insert_input(
                InputRow(
                    task_id=task_id, message_id=task_id, name=name, key=c.input_key(task_id, task_id, name),
                    sha256='a' * 64, bytes=size, created_at=world.clock(),
                )
            )  # fmt: skip
    await refused_while_running(world, task_id, uid, run_file(task_id, task_id, 'refused.txt', 1))
    await wait_after_first_job(world, task_id)
    name = uuid4()
    answer = await world.run_call(
        task_id, uid=uid, messages=[run_message('reply', name=name, files=[run_file(task_id, name, 'new.txt', 1)])]
    )
    assert verdicts(answer) == [(str(name), 'accepted', None)]
    assert len(await inputs(world, task_id)) == held + 1


@pytest.mark.parametrize('approved', [True, False])
async def test_a_run_approval_is_taken_as_r9_takes_one(world: World, approved: bool) -> None:
    """A22: R50, R9, store R18: an approval or a rejection of a waiting task whose question names a job is the trigger
    of a decision, which names its message alone; one of a task that doesn't wait is refused, its message marked."""
    task_id, uid, _ = await world.new_run('test-flow', prompt='Count the specs.')
    [count] = await world.jobs(task_id)
    world.router.decide(ask('Approve the count?', count.id))
    await world.run_job(count, COUNT)
    world.router.decide(ask('And now?'))
    name = uuid4()
    answer = await world.run_call(task_id, uid=uid, messages=[run_message('approval', name=name, approved=approved)])
    assert verdicts(answer) == [(str(name), 'accepted', None)]
    assert (answer.state, answer.deciding) == ('running', True)
    trigger = (await decisions(world, task_id))[-1].trigger
    assert trigger == Trigger(kind='approval' if approved else 'rejection', message_id=name)
    assert (await message(world, name)).approves_job_id == count.id
    again = uuid4()
    answer = await world.run_call(task_id, uid=uid, messages=[run_message('approval', name=again)])
    assert verdicts(answer) == [
        (str(again), 'refused', f'the question task {task_id} waits on names no job to approve: reply to it instead')
    ]
    assert (await message(world, again)).refused


@ON_BOTH_STORES
async def test_a_cancel_of_a_run_ends_its_queued_job_without_a_factoryjob(world: World) -> None:
    """A22: R50, R10, R55: a run's cancel ends its task, and each `queued` job whose `FactoryJob` the call doesn't
    list fails, `cancelled`, with a `JobStatus`; a listed one stays for its `Deleted` report; a second cancel is
    refused and its message marked (R6a). Also on Postgres (store I2)."""
    task_id, uid, _ = await world.new_run()
    [job] = await world.jobs(task_id)
    name = uuid4()
    answer = await world.run_call(task_id, uid=uid, messages=[run_message('cancel', name=name, text='not needed')])
    assert verdicts(answer) == [(str(name), 'accepted', None)]
    assert (answer.state, answer.factory_jobs) == ('cancelled', ())
    row = await world.job(job.id)
    assert (row.state, row.failure_reason, row.failure_detail) == (
        'failed',
        'cancelled',
        'cancelled before its FactoryJob was created',
    )
    assert row.ended_at is not None
    assert [(e['kind'], e['state']) for e in await world.recorded_events(task_id)][-2:] == [
        ('task_status', 'cancelled'),
        ('job_status', 'failed'),
    ]
    cancel = await message(world, name)
    assert (cancel.kind, cancel.text, cancel.refused) == ('cancel', 'not needed', False)
    again = uuid4()
    answer = await world.run_call(task_id, uid=uid, messages=[run_message('cancel', name=again)])
    assert verdicts(answer) == [(str(again), 'refused', f'task {task_id} is cancelled already')]
    assert (await message(world, again)).refused


async def test_a_listed_job_stays_at_a_cancel_and_fails_cancelled_at_its_delete(world: World) -> None:
    """A22: R55, R44, D48: a cancel leaves a job whose `FactoryJob` the call lists, which the operator deletes; its
    start report repeats no `cancelled`; its `Deleted` report fails it with `cancelled`, without a retry."""
    task_id, uid, _ = await world.new_run('test-flow')  # `count`: a fresh retry
    [count] = await world.jobs(task_id)
    listed = [{'name': fj(count), 'phase': 'Pending'}]
    await world.run_call(task_id, uid=uid, factory_jobs=listed, messages=[run_message('cancel')])
    assert ((await world.task(task_id)).state, (await world.job(count.id)).state) == ('cancelled', 'queued')
    world.clear_events()
    await world.started(count)
    assert [(e['kind'], e['state']) for e in world.events()] == [('job_status', 'running')]
    assert await world.orch.observe(fj(count), report('Deleted', 'deleted by the operator')) is True
    row = await world.job(count.id)
    assert (row.state, row.attempt, row.failure_reason) == ('failed', 1, 'cancelled')
    assert (await world.task(task_id)).decision_due_at is None


async def test_a_deleted_run_cancels_its_unended_task_and_its_queued_job(world: World) -> None:
    """A22: R52, R55: after its messages, a deleted run's task that hasn't ended is cancelled as R10 cancels one,
    without a message, and its `queued` job without a `FactoryJob` fails; an ended task stays as it is."""
    task_id, uid, _ = await world.new_run()
    [job] = await world.jobs(task_id)
    answer = await world.run_call(task_id, uid=uid, deleted=True)
    assert (answer.recorded, answer.state) == (True, 'cancelled')
    assert ((await world.job(job.id)).state, (await world.job(job.id)).failure_reason) == ('failed', 'cancelled')
    assert [m.kind for m in await world.messages(task_id)] == ['prompt']
    ended_id, ended_uid, _ = await done_run(world)
    before = await tables(world)
    answer = await world.run_call(ended_id, uid=ended_uid, deleted=True)
    assert (answer.recorded, answer.state) == (True, 'done')
    assert await tables(world) == before


async def test_a_run_gets_no_factoryjob_from_the_orchestrator_for_a_retry_or_a_start_job(world: World) -> None:
    """A22: R56, R29, R34, R53: the orchestrator creates no `FactoryJob` (it has no Kubernetes client, D49): a retry's
    and a router's `start_job`'s are named in the run call's next answer."""
    task_id, uid, _ = await world.new_run('test-flow')  # `count`: a fresh retry
    [count] = await world.jobs(task_id)
    await world.started(count)
    await world.lost(count)
    retried = await world.job(count.id)
    assert (retried.state, retried.attempt) == ('queued', 2)
    answer = await world.run_call(task_id, uid=uid)
    assert [j.name for j in answer.factory_jobs] == [fj(count, 2)]
    reply_id, reply_uid, _ = await done_run(world)
    await world.run_call(reply_id, uid=reply_uid, messages=[run_message('reply')])
    jobs = await world.jobs(reply_id)
    assert [j.state for j in jobs] == ['finished', 'queued']  # the router's `start_job`
    assert [j.name for j in (await world.run_call(reply_id, uid=reply_uid)).factory_jobs] == [fj(jobs[1])]


# --- M9: the run call's route (R47; A22) ---


def run_body(task_id: UUID, uid: UUID, **fields: Any) -> dict[str, Any]:
    """A `RunObserved` as the operator's Java client sends it (contracts R22)."""
    return {'uid': str(uid), 'spec': run_spec(), 'deleted': False, 'messages': [], 'factory_jobs': []} | fields


async def test_a_run_call_is_answered_200_with_its_answer(world: World) -> None:
    """A22: R47, R53, contracts R22: a valid call is answered 200 with the `RunAnswer`."""
    task_id, uid = uuid4(), uuid4()
    async with sync_client(world) as client:
        response = await client.post(f'/runs/{task_id}/sync', json=run_body(task_id, uid), headers=BEARER)
    assert response.status_code == 200
    answer = c.RunAnswer.model_validate(response.json())
    [job] = await world.jobs(task_id)
    assert (answer.recorded, answer.state, [j.name for j in answer.factory_jobs]) == (True, 'running', [fj(job)])
    refused = run_body(task_id, uuid4())
    async with sync_client(world) as client:
        response = await client.post(f'/runs/{task_id}/sync', json=refused, headers=BEARER)
    assert (response.status_code, response.json()['recorded'], response.json()['refused']) == (
        200,
        False,
        f'the task {task_id} belongs to another run',
    )


@pytest.mark.parametrize(
    'headers',
    [{}, {'Authorization': 'Bearer wrong'}, {'Authorization': f'Bearer {OPERATOR_TOKEN}x'}],
    ids=['none', 'wrong', 'longer'],
)
async def test_the_run_call_asks_for_its_token(world: World, headers: dict[str, str]) -> None:
    """A22: R47: a request without `Bearer <FACTORY_OPERATOR_TOKEN>` gets 401, before its body is read, and changes
    nothing."""
    task_id, uid = uuid4(), uuid4()
    before = await tables(world)
    async with sync_client(world) as client:
        for content in (json.dumps(run_body(task_id, uid)), 'not json'):
            response = await client.post(f'/runs/{task_id}/sync', content=content, headers=headers)
            assert response.status_code == 401
    assert await tables(world) == before


@pytest.mark.parametrize(
    'body',
    [
        'not json',
        '{}',
        json.dumps({k: v for k, v in run_body(UUID(int=1), UUID(int=2)).items() if k != 'uid'}),
        json.dumps(run_body(UUID(int=1), UUID(int=2), spec={'repo': 'alpha'})),
        json.dumps(run_body(UUID(int=1), UUID(int=2), messages=[{'name': 'x'}])),
        json.dumps(run_body(UUID(int=1), UUID(int=2), deleted='maybe')),
    ],
    ids=['not json', 'empty', 'no uid', 'no playbook', 'message without type', 'deleted'],
)
async def test_a_body_that_isnt_run_observed_gets_422(world: World, body: str) -> None:
    """A22: R47, contracts R22: a body that doesn't validate as a `RunObserved` gets 422, and changes nothing."""
    before = await tables(world)
    async with sync_client(world) as client:
        response = await client.post(f'/runs/{UUID(int=1)}/sync', content=body, headers=BEARER)
    assert response.status_code == 422
    assert await tables(world) == before


async def test_a_run_calls_database_failure_is_answered_503(world: World) -> None:
    """A22: R47, D9: a database failure is answered 503, changes nothing, and the call sent again is recorded."""
    task_id, uid = uuid4(), uuid4()
    world.store.unavailable = StoreUnavailableError('down')
    async with sync_client(world) as client:
        response = await client.post(f'/runs/{task_id}/sync', json=run_body(task_id, uid), headers=BEARER)
    assert (response.status_code, response.json()) == (503, {'detail': 'the database failed'})
    world.store.unavailable = None
    assert await world.jobs(task_id) == []
    async with sync_client(world) as client:
        response = await client.post(f'/runs/{task_id}/sync', json=run_body(task_id, uid), headers=BEARER)
    assert (response.status_code, response.json()['recorded']) == (200, True)


async def test_any_other_run_call_error_is_answered_500_with_its_traceback(
    world: World, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """A22: R47: any other error is answered 500 and logged with its traceback; the operator asks again."""
    task_id, uid = uuid4(), uuid4()

    async def broken(*args: Any) -> Any:
        raise RuntimeError('a bug')

    monkeypatch.setattr(world.orch, '_run', broken)
    with caplog.at_level(logging.ERROR):
        async with sync_client(world) as client:
            response = await client.post(f'/runs/{task_id}/sync', json=run_body(task_id, uid), headers=BEARER)
    assert response.status_code == 500
    [record] = [r for r in caplog.records if r.getMessage() == f'the run call of {task_id} failed']
    assert record.exc_info is not None


async def test_a_run_calls_decisions_follow_its_answer(world: World) -> None:
    """A22: R47, R38: a call that takes a reply is answered with `deciding` true first; the decision runs after the
    answer."""
    task_id, uid, _ = await done_run(world)
    answered = asyncio.Event()
    seen: list[bool] = []

    async def during_call() -> None:
        try:
            await asyncio.wait_for(answered.wait(), 5)
        except TimeoutError:
            pass
        seen.append(answered.is_set())

    world.during_call = during_call
    world.router.decide({'action': 'fail', 'reason': 'the reply'})
    body = run_body(task_id, uid, messages=[run_message('reply')])
    async with serve(create_sync_app(world.orch, OPERATOR_TOKEN)) as base:
        async with httpx.AsyncClient(base_url=base, headers=BEARER, timeout=10) as client:
            response = await client.post(f'/runs/{task_id}/sync', json=body)
            assert (response.status_code, response.json()['deciding']) == (200, True)
            answered.set()
            for _ in range(500):
                if (await world.task(task_id)).state == 'failed':
                    break
                await asyncio.sleep(0.01)
    assert seen == [True]
    assert (await world.task(task_id)).state == 'failed'


# --- M10: the versions, R58's check, the playbook call, the record's playbooks at the start (R57 to R63, D51 to D53;
# A23) ---

FILES = read_folder(SAMPLE)  # the fixture workspace's `sample`, as a `Playbook` holds it
V1 = version_of(SAMPLE)
CHANGED = FILES | {'playbook.md': FILES['playbook.md'] + '\nA second version.\n'}
BROKEN = FILES | {'playbook.md': 'no front matter\n'}
BROKEN_TEXT = 'playbook.md: no front matter: the file must start with a line `---`'
LONG = 'a' * 297 + '.md'  # 300 bytes, above the 255 a file system takes for a file's name


def version_of_files(files: dict[str, str], name: str = 'sample') -> str:
    loaded = check_playbook_files(name, files)
    assert isinstance(loaded, Playbook), loaded
    return loaded.version


V2 = version_of_files(CHANGED)
# `question`'s files, as the chart's `Playbook` holds them (k8s D51), and a version of its own
QUESTION = read_folder(PLAYBOOKS / 'question')
QUESTION_2 = QUESTION | {'playbook.md': QUESTION['playbook.md'] + '\nA version of the workspace.\n'}
Q1 = BOOKS['question'].version
Q2 = version_of_files(QUESTION_2, 'question')
# software-change's files under another name, as a workspace copies a playbook (D55)
CHANGE = read_folder(PLAYBOOKS / 'software-change')
MISSING = "the orchestrator doesn't hold the recorded version of the playbook {} yet"  # D55's 503 and WARNING
GONE = "The router's decision failed: LookupError: playbook {} is not loaded. Reply, or cancel the task."  # R30's


async def recorded(world: World, name: str = 'sample') -> Any:
    """The name's row of `playbooks` (store R38)."""
    async with world.store.transaction() as tx:
        return await tx.get_playbook(name)


# R63's versions


async def test_a_new_tasks_and_its_first_jobs_playbook_version(world: World) -> None:
    """A23: R63, R48, R7."""
    for playbook in ('question', 'job'):
        task_id, job = await world.submit(playbook)
        version = BOOKS[playbook].version
        assert ((await world.task(task_id)).playbook_version, job.playbook_version) == (version, version), playbook


async def test_a_start_jobs_playbook_version(world: World) -> None:
    """A23: R63, R34."""
    task_id, uid, _ = await done_run(world)
    await world.run_call(task_id, uid=uid, messages=[run_message('reply')])
    version = BOOKS['question'].version
    assert [j.playbook_version for j in await world.jobs(task_id)] == [version, version]
    assert [d.playbook_version for d in await decisions(world, task_id)] == [version, version]


@ON_BOTH_STORES
async def test_a_changed_playbook_is_used_by_the_next_decision_and_start_job(world: World) -> None:
    """A23: R59, R63, D51: a version made current while a job runs. Also on Postgres (store I2)."""
    await world.playbook()
    task_id, first = await world.submit('sample')
    assert first.playbook_version == V1
    assert await world.playbook(files=CHANGED) == c.PlaybookAnswer(ready=True, playbook_version=V2)
    world.router.decide(begin('note'))
    await world.run_job(first, {'note': 'n'})
    [decision] = await decisions(world, task_id)
    assert (decision.action, decision.playbook_version) == ('start_job', V2)
    assert world.router.inputs()[-1]['playbook']['version'] == V2
    assert [j.playbook_version for j in await world.jobs(task_id)] == [V1, V2]
    assert (await world.task(task_id)).playbook_version == V1


async def test_a_retry_keeps_attempt_1s_playbook_version(world: World) -> None:
    """A23: R63, R29: a retry after a change."""
    await world.playbook()
    _task_id, job = await world.submit('sample')
    await world.playbook(files=CHANGED)
    await lose(world, job)
    retried = await world.job(job.id)
    assert (retried.attempt, retried.state, retried.playbook_version) == (2, 'queued', V1)


async def test_a_task_and_a_job_from_before_0014_have_no_version(world: World) -> None:
    """A23: R63, store R39."""
    task_id = await world.new_task()
    async with world.store.transaction() as tx:
        await tx.insert_job(job_row(task_id, world.clock()))
    [job] = await world.jobs(task_id)
    await world.started(job)
    assert (await world.task(task_id)).playbook_version is None
    row = await world.job(job.id)
    assert (row.state, row.playbook_version) == ('running', None)


# R58's check


@pytest.mark.parametrize(
    ('name', 'files', 'text'),
    [
        ('question', FILES | {'': 'x'}, "the key '' is no file name"),
        ('..', FILES | {'': 'x'}, f'..: {NAME_CHECK}'),
        ('.', FILES | {'': 'x'}, f'.: {NAME_CHECK}'),
        ('Sample', FILES | {'': 'x'}, f'Sample: {NAME_CHECK}'),
        ('a.b', FILES, f'a.b: {NAME_CHECK}'),
        ('sample', FILES | {'': 'x', 'note.md': 'a\x00'}, "the key '' is no file name"),
        ('sample', FILES | {'.': 'x'}, "the key '.' is no file name"),
        ('sample', FILES | {'..': 'x'}, "the key '..' is no file name"),
        ('sample', FILES | {'a/b': 'x'}, "the key 'a/b' is no file name"),
        ('sample', FILES | {'a\x00b': 'x'}, "the key 'a\\x00b' is no file name"),
        (
            'sample',
            FILES | {'note.md': 'a\x00b', LONG: 'x'},
            'note.md: its text holds a NUL character, which the record cannot hold (store R12a)',
        ),
        ('sample', FILES | {LONG: 'x', 'playbook.md': 'broken'}, BROKEN_TEXT),
        (
            'sample',
            FILES | {'notes.txt': 'x'},
            "notes.txt: neither the playbook's file nor a template's prompt or result schema (R1)",
        ),
        ('sample', BROKEN, BROKEN_TEXT),
        ('sample', {k: v for k, v in FILES.items() if k != 'playbook.md'}, 'playbook.md: missing'),
    ],
    ids=[
        'the name question',
        'name ..',
        'name .',
        'name upper case',
        'name with a dot',
        'an empty key',
        'key .',
        'key ..',
        'key a/b',
        'a NUL in a key',
        'a NUL in a text',
        'a 300-byte key, then the loader',
        'a key the loader refuses',
        "the loader's check",
        'a missing file',
    ],
)
def test_r58s_checks_in_order(name: str, files: dict[str, str], text: str) -> None:
    """A23: R58, D55, playbooks D61: each case holds a later failure too; `question` is checked as any other name; a
    key of 300 bytes is no file system's to refuse."""
    assert check_playbook_files(name, files) == text


def test_a_300_byte_key_is_taken() -> None:
    """A23: R58, playbooks D61: a template whose files' names are 300 bytes and more passes the checks."""
    stem = LONG.removesuffix('.md')
    named = FILES['playbook.md'].replace('first: note\ntemplates: [note]', f'first: {stem}\ntemplates: [{stem}]')
    files = {
        'playbook.md': named,
        LONG: FILES['note.md'],
        f'{stem}.schema.json': FILES['note.schema.json'],
    }
    loaded = check_playbook_files('sample', files)
    assert isinstance(loaded, Playbook), loaded
    assert list(loaded.templates) == [stem]


def test_a_name_that_isnt_r1s_pattern_fails_with_the_loaders_own_text(tmp_path: Path) -> None:
    """A23: R58, playbooks R1."""
    with pytest.raises(PlaybookError) as raised:
        load_playbook(tmp_path / 'Sample')
    assert raised.value.check == NAME_CHECK


def test_a_failure_of_the_playbook_itself_names_the_playbook(monkeypatch: pytest.MonkeyPatch) -> None:
    """A23: R58: a loader's failure on the playbook itself, not on one of its files."""

    def failing(name: str, files: dict[str, str]) -> Playbook:
        raise PlaybookError(Path(), 'a check of the playbook')

    monkeypatch.setattr(files_module, 'load_files', failing)
    assert check_playbook_files('sample', FILES) == 'sample: a check of the playbook'


async def test_a_dot_key_is_left_out(world: World) -> None:
    """A23: R58, playbooks D60, store R37."""
    files = FILES | {'.hidden': 'x', '..data': 'y'}
    assert kept_files(files) == FILES
    assert version_of_files(files) == V1
    assert await world.playbook(files=files) == c.PlaybookAnswer(ready=True, playbook_version=V1)
    assert world.store.tables.playbook_versions['sample', V1].files == FILES


# the route (R57)


def playbook_body(files: dict[str, str] | None = None, deleted: bool = False) -> dict[str, Any]:
    """A `PlaybookObserved` as the operator's Java client sends it (contracts R23)."""
    return {'files': FILES if files is None else files, 'deleted': deleted}


async def test_a_playbook_call_is_answered_200_with_its_answer(world: World) -> None:
    """A23: R57, R59, R60, contracts R23."""
    async with sync_client(world) as client:
        valid = await client.post('/playbooks/sample/sync', json=playbook_body(), headers=BEARER)
        invalid = await client.post('/playbooks/sample/sync', json=playbook_body(BROKEN), headers=BEARER)
    assert (valid.status_code, valid.json()) == (
        200,
        {'version': 1, 'ready': True, 'playbook_version': V1, 'message': None},
    )
    assert (invalid.status_code, invalid.json()) == (
        200,
        {'version': 1, 'ready': False, 'playbook_version': V1, 'message': BROKEN_TEXT},
    )


@pytest.mark.parametrize(
    'headers',
    [{}, {'Authorization': 'Bearer wrong'}, {'Authorization': f'Bearer {OPERATOR_TOKEN}x'}],
    ids=['none', 'wrong', 'longer'],
)
async def test_the_playbook_call_asks_for_its_token(world: World, headers: dict[str, str]) -> None:
    """A23: R57."""
    before = await tables(world)
    async with sync_client(world) as client:
        for content in (json.dumps(playbook_body()), 'not json'):
            response = await client.post('/playbooks/sample/sync', content=content, headers=headers)
            assert response.status_code == 401
    assert await tables(world) == before
    assert 'sample' not in world.orch.playbooks


@pytest.mark.parametrize(
    'body',
    [
        'not json',
        '{}',
        json.dumps({'files': [], 'deleted': False}),
        json.dumps({'files': {'playbook.md': 1}, 'deleted': False}),
        json.dumps({'files': {}}),
    ],
    ids=['not json', 'empty', 'files a list', 'a text a number', 'no deleted'],
)
async def test_a_body_that_isnt_playbook_observed_gets_422(world: World, body: str) -> None:
    """A23: R57, contracts R23."""
    before = await tables(world)
    async with sync_client(world) as client:
        response = await client.post('/playbooks/sample/sync', content=body, headers=BEARER)
    assert response.status_code == 422
    assert await tables(world) == before


async def test_a_playbook_calls_database_failure_is_answered_503(world: World) -> None:
    """A23: R57, D9."""
    await world.playbook()
    held = world.orch.playbooks['sample']
    before = await tables(world)
    world.store.unavailable = StoreUnavailableError('down')
    async with sync_client(world) as client:
        response = await client.post('/playbooks/sample/sync', json=playbook_body(CHANGED), headers=BEARER)
    world.store.unavailable = None
    assert (response.status_code, response.json()) == (503, {'detail': 'the database failed'})
    assert world.orch.playbooks['sample'] is held
    assert await tables(world) == before


@pytest.mark.parametrize(
    ('first', 'second'),
    [('changed', 'broken'), ('changed', 'changed'), ('deleted', 'broken'), ('deleted', 'deleted')],
)
async def test_after_a_commit_answered_503_the_next_call_follows_the_record(
    world: World, monkeypatch: pytest.MonkeyPatch, first: str, second: str
) -> None:
    """A23: R57: a commit answered 503, then the next call for the name."""
    calls: dict[str, dict[str, Any]] = {
        'changed': {'files': CHANGED},
        'broken': {'files': BROKEN},
        'deleted': {'files': {}, 'deleted': True},
    }
    await world.playbook()
    real = world.store.transaction

    @contextlib.asynccontextmanager
    async def committed_then_lost(*, read_only: bool = False) -> Any:
        async with real(read_only=read_only) as tx:
            yield tx
        raise StoreUnavailableError('the connection went before the commit was answered')

    monkeypatch.setattr(world.store, 'transaction', committed_then_lost)
    with pytest.raises(StoreUnavailableError):
        await world.playbook(**calls[first])
    monkeypatch.undo()
    assert world.orch.playbooks['sample'].version == V1
    current = V2 if first == 'changed' else None
    assert (await recorded(world)).version == current
    answer = await world.playbook(**calls[second])
    held = world.orch.playbooks.get('sample')
    assert (held.version if held is not None else None, answer.playbook_version) == (current, current)


async def test_an_error_that_is_no_database_failure_is_answered_500(
    world: World, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """A23: R57: a bug in the check, with the store's own classifier of database failures."""
    world.orch = world.orchestrator(is_db_failure=None)

    def broken(name: str, files: dict[str, str]) -> Playbook | str:
        raise RuntimeError('a bug')

    monkeypatch.setattr(core_module, 'check_playbook_files', broken)
    with caplog.at_level(logging.ERROR):
        async with sync_client(world) as client:
            response = await client.post('/playbooks/sample/sync', json=playbook_body(), headers=BEARER)
    assert (response.status_code, response.json()) == (500, {'detail': 'the playbook call failed'})
    [record] = [r for r in caplog.records if r.getMessage() == 'the playbook call of sample failed']
    assert record.exc_info is not None
    assert world.store.tables.playbook_versions == {}
    assert 'sample' not in world.orch.playbooks


# valid, invalid and deleted versions (R59 to R61)


async def test_a_valid_version_is_recorded_once_and_used(world: World) -> None:
    """A23: R59, R48, R7, R30, store R37, R38."""
    assert await world.playbook() == c.PlaybookAnswer(ready=True, playbook_version=V1)
    assert world.log == ['commit']
    assert list(world.store.tables.playbook_versions) == [('sample', V1)]
    assert world.store.tables.playbook_versions['sample', V1].files == FILES
    assert (await recorded(world)).version == V1
    assert world.orch.playbooks['sample'].version == V1
    task_id, job = await world.submit('sample', 'A note, please.')
    assert ((await world.task(task_id)).playbook_version, job.playbook_version) == (V1, V1)
    await world.run_job(job, {'note': 'n'})
    [decision] = await decisions(world, task_id)
    assert (decision.playbook, decision.playbook_version, decision.action) == ('sample', V1, 'complete')


async def test_the_same_version_again_writes_nothing(world: World) -> None:
    """A23: R59."""
    await world.playbook()
    before = await tables(world)
    world.clock.advance(60)
    assert await world.playbook() == c.PlaybookAnswer(ready=True, playbook_version=V1)
    assert await tables(world) == before


async def test_an_invalid_version_leaves_the_previous_one(world: World, caplog: pytest.LogCaptureFixture) -> None:
    """A23: R60, D52."""
    await world.playbook()
    held = world.orch.playbooks['sample']
    before = await tables(world)
    with caplog.at_level(logging.WARNING, logger=CORE_LOG):
        answer = await world.playbook(files=BROKEN)
    assert answer == c.PlaybookAnswer(ready=False, message=BROKEN_TEXT, playbook_version=V1)
    assert f'the playbook sample fails its checks, nothing written: {BROKEN_TEXT}' in caplog.text
    assert await tables(world) == before
    assert world.orch.playbooks['sample'] is held
    _task_id, job = await world.submit('sample')
    assert job.playbook_version == V1
    assert await world.playbook('other', BROKEN) == c.PlaybookAnswer(ready=False, message=BROKEN_TEXT)
    assert 'other' not in world.orch.playbooks


async def test_question_is_checked_recorded_used_and_deleted_like_any_other(tmp_path: Path) -> None:
    """A23: D55, R57 to R61, R48, R30, R63, contracts R23: an orchestrator that holds no playbook. A broken call of
    `question` brings none; a valid one is recorded and used, and a broken one after it leaves it in use; a deleted
    one leaves no playbook under the name, so a new run is refused and a running task asks at its next decision. Each
    answer carries the version decided with, none when none."""
    world = World(tmp_path, books={})
    broken = QUESTION | {'playbook.md': 'no front matter\n'}
    assert await world.playbook('question', broken) == c.PlaybookAnswer(ready=False, message=BROKEN_TEXT)
    assert 'question' not in world.orch.playbooks
    assert await world.playbook('question', QUESTION) == c.PlaybookAnswer(ready=True, playbook_version=Q1)
    assert (await recorded(world, 'question')).version == Q1
    task_id, job = await world.submit('question')
    assert ((await world.task(task_id)).playbook_version, job.playbook_version) == (Q1, Q1)
    await world.started(job)
    answer = await world.playbook('question', broken)
    assert answer == c.PlaybookAnswer(ready=False, message=BROKEN_TEXT, playbook_version=Q1)
    assert world.orch.playbooks['question'].version == Q1
    assert await world.playbook('question', {}, deleted=True) == c.PlaybookAnswer(ready=False)
    assert (await recorded(world, 'question')).version is None
    assert world.orch.playbooks == {}
    refused = await world.run_call(uuid4(), run_spec('question'), uid=uuid4())
    assert (refused.recorded, refused.refused) == (False, "no playbook 'question': the orchestrator loaded ")
    await world.finished(job)
    task = await world.task(task_id)
    assert (task.state, task.question) == ('waiting', GONE.format('question'))
    assert world.router.calls() == []


async def test_a_delete_clears_the_current_version(world: World) -> None:
    """A23: R61, R48, R30, D55: a deleted playbook isn't missing for now, so a new run is refused and a decision fails
    at once."""
    await world.playbook()
    task_id, job = await world.submit('sample')
    await world.started(job)
    assert await world.playbook(files={}, deleted=True) == c.PlaybookAnswer(ready=False)
    row = await recorded(world)
    assert (row.name, row.version) == ('sample', None)
    assert list(world.store.tables.playbook_versions) == [('sample', V1)]
    assert 'sample' not in world.orch.playbooks
    refused = await world.run_call(uuid4(), run_spec('sample'), uid=uuid4())
    assert (refused.recorded, refused.refused) == (False, f"no playbook 'sample': the orchestrator loaded {LOADED}")
    await world.finished(job, result={'note': 'n'})
    task = await world.task(task_id)
    assert (task.state, task.question) == ('waiting', GONE.format('sample'))
    assert world.router.calls() == []
    before = await tables(world)
    assert await world.playbook(files={}, deleted=True) == c.PlaybookAnswer(ready=False)
    assert await world.playbook('never', {}, deleted=True) == c.PlaybookAnswer(ready=False)
    assert await tables(world) == before


async def test_a_recorded_version_that_fails_to_load_at_a_call_is_missing_for_now(
    world: World, caplog: pytest.LogCaptureFixture
) -> None:
    """A23: R57, R60, D52, D55: a current version memory doesn't hold, which fails to load at a call, with the fixture
    conf directory's folder `sample` in place: the name leaves the playbooks it decides with, so a new run of it waits
    until `PLAYBOOK_WAIT` has passed, and is refused then."""
    assert SAMPLE.is_relative_to(repos.CONF_DIR)
    bad = 'b' * 64  # a version an earlier image took, whose files this one's checks refuse
    async with world.store.transaction() as tx:
        await tx.insert_playbook_version(
            PlaybookVersionRow(name='sample', version=bad, files=BROKEN, recorded_at=world.clock())
        )
        await tx.set_playbook(PlaybookRow(name='sample', version=bad, changed_at=world.clock()))
    invalid = FILES | {'notes.txt': 'x'}
    text = "notes.txt: neither the playbook's file nor a template's prompt or result schema (R1)"
    with caplog.at_level(logging.WARNING, logger=CORE_LOG):
        answer = await world.playbook(files=invalid)
    assert answer == c.PlaybookAnswer(ready=False, message=text)
    skipped = f"the playbook sample: the record's current version {bad} fails its checks and is skipped: {BROKEN_TEXT}"
    assert skipped in [r.getMessage() for r in caplog.records if r.levelno == logging.WARNING]
    assert 'sample' not in world.orch.playbooks
    before = await tables(world)
    with pytest.raises(PlaybookMissingError, match=MISSING.format('sample')):
        await world.run_call(uuid4(), run_spec('sample'), uid=uuid4())
    assert await tables(world) == before
    world.clock.advance(PLAYBOOK_WAIT.total_seconds())
    refused = await world.run_call(uuid4(), run_spec('sample'), uid=uuid4())
    assert (refused.recorded, refused.refused) == (False, f"no playbook 'sample': the orchestrator loaded {LOADED}")


# the start (R62, R1, R42)


async def preload(start: Start, *versions: tuple[str, str, dict[str, str]]) -> None:
    """Each (name, version, files) recorded as the name's current version, as an earlier start's calls left it."""
    async with start.store.transaction() as tx:
        for name, version, files in versions:
            await tx.insert_playbook_version(
                PlaybookVersionRow(name=name, version=version, files=files, recorded_at=T0)
            )
            await tx.set_playbook(PlaybookRow(name=name, version=version, changed_at=T0))


def start_lines(caplog: pytest.LogCaptureFixture) -> list[str]:
    """R62's and R69's log lines, in their order."""
    return [r.getMessage() for r in caplog.records if r.getMessage().startswith('deciding with ')]


def started_with(caplog: pytest.LogCaptureFixture) -> str:
    """R62's log line, the first of the two."""
    [line, _] = start_lines(caplog)
    return line


def deciding(*names: str) -> str:
    """R62's log line: the playbooks it decides with, by name, or none."""
    return f'deciding with the playbooks {", ".join(sorted(names))}' if names else 'deciding with no playbook'


async def test_a_start_with_an_empty_record_decides_with_no_playbook_until_a_call_brings_one(
    start: Start, caplog: pytest.LogCaptureFixture, tmp_path: Path
) -> None:
    """A23: R62, R1, R48, R57, R59, D55: a start with an empty record, the old variables still set (a directory that
    holds a broken playbook, and a default) and the fixture conf directory's `playbooks/sample` in place, records
    nothing and holds no playbook; a run of `question` is refused as unknown; a playbook call brings `question`, and
    the next run is recorded with its version."""
    assert SAMPLE.is_relative_to(repos.CONF_DIR)
    broken = tmp_path / 'playbooks' / 'question'
    broken.mkdir(parents=True)
    (broken / 'playbook.md').write_text('no front matter\n')
    caplog.set_level(logging.INFO, logger=CORE_LOG)
    await start.run(OPERATOR_ENV | OLD_PLAYBOOK_ENV | {'FACTORY_PLAYBOOKS_DIR': str(tmp_path / 'playbooks')})
    assert (start.store.tables.playbook_versions, start.store.tables.playbooks) == ({}, {})
    orchestrator = start.orchestrator
    assert orchestrator is not None
    assert orchestrator.playbooks == {}
    assert started_with(caplog) == deciding()
    task_id, uid = uuid4(), uuid4()
    run = c.RunObserved.model_validate(run_body(task_id, uid))
    answer, _ = await orchestrator.run_sync(str(task_id), run)
    assert (answer.recorded, answer.refused) == (False, "no playbook 'question': the orchestrator loaded ")
    observed = c.PlaybookObserved(files=QUESTION, deleted=False)
    assert await orchestrator.playbook_sync('question', observed) == c.PlaybookAnswer(ready=True, playbook_version=Q1)
    answer, _ = await orchestrator.run_sync(str(task_id), run)
    assert answer.recorded
    async with start.store.transaction() as tx:
        task = await tx.get_task(task_id)
    assert task is not None
    assert (task.playbook, task.playbook_version) == ('question', Q1)


async def test_the_start_records_no_version(start: Start, caplog: pytest.LogCaptureFixture) -> None:
    """A23: R62, D55, store R37, R38: the record holds a current version of `question`, which the start decides with,
    and nothing else; it records nothing."""
    await preload(start, ('question', Q2, QUESTION_2))
    preloaded = copy.deepcopy(start.store.tables)
    caplog.set_level(logging.INFO, logger=CORE_LOG)
    await start.run(OPERATOR_ENV)
    assert (start.store.tables.playbook_versions, start.store.tables.playbooks) == (
        preloaded.playbook_versions,
        preloaded.playbooks,
    )
    assert start.orchestrator is not None
    assert list(start.orchestrator.playbooks) == ['question']
    assert start.orchestrator.playbooks['question'].version == Q2
    assert started_with(caplog) == deciding('question')


async def test_the_records_current_versions_are_loaded_at_the_start(
    start: Start, caplog: pytest.LogCaptureFixture
) -> None:
    """A23: R62: two names, one of them `sample`, which the fixture conf directory holds as a folder too, whose own
    version (V1) is never recorded."""
    await preload(start, ('other', V1, FILES), ('sample', V2, CHANGED))
    caplog.set_level(logging.INFO, logger=CORE_LOG)
    await start.run(OPERATOR_ENV)
    assert start.orchestrator is not None
    playbooks = start.orchestrator.playbooks
    assert (playbooks['other'].version, playbooks['sample'].version) == (V1, V2)
    assert ('sample', V1) not in start.store.tables.playbook_versions
    assert started_with(caplog) == deciding('other', 'sample')


async def test_a_recorded_version_that_fails_a_check_is_skipped_at_the_start(
    start: Start, caplog: pytest.LogCaptureFixture
) -> None:
    """A23: R62, D52, D55: three names, one of them `sample`, which the fixture conf directory holds as a folder too,
    and one `question`: none of them is in the playbooks it decides with, whatever its name."""
    bad = 'b' * 64
    await preload(start, ('other', bad, BROKEN), ('question', bad, BROKEN), ('sample', bad, BROKEN))
    caplog.set_level(logging.INFO, logger=CORE_LOG)
    await start.run(OPERATOR_ENV)
    assert start.steps[-1].startswith('take_due: ready True')
    warnings = [r.getMessage() for r in caplog.records if r.levelno == logging.WARNING and 'skipped' in r.getMessage()]
    assert warnings == [
        f"the playbook {name}: the record's current version {bad} fails its checks and is skipped: {BROKEN_TEXT}"
        for name in ('other', 'question', 'sample')
    ]
    assert start.orchestrator is not None
    assert start.orchestrator.playbooks == {}
    assert started_with(caplog) == deciding()


# a playbook missing for now (D55)


def restarted(world: World) -> None:
    """A start whose R62 skipped every recorded version (D55): a new orchestrator over the same record and clock that
    holds the world's playbooks alone (none of the record's), its `PLAYBOOK_WAIT` counting from now."""
    world.orch = world.orchestrator()


def logged(caplog: pytest.LogCaptureFixture, level: int) -> list[str]:
    return [r.getMessage() for r in caplog.records if r.levelno == level]


async def test_a_shape_that_ends_while_its_playbook_is_missing_gives_the_spec_once_it_is_back(
    world: World, caplog: pytest.LogCaptureFixture
) -> None:
    """A23: D55, R30, R38, R53, playbooks D5: a `shape` job of a playbook missing for now ends; its decision stays due,
    logged as a WARNING and not as an error, with no router call and no spec; once the playbook is back, the sweep's
    decision takes the spec, and the `plan` an approval starts holds it."""
    assert (await world.playbook('change', CHANGE)).ready
    task_id, shape = await world.submit('change', 'Make srt session pull fail cleanly.')
    await world.started(shape)
    restarted(world)
    calls = len(world.router.calls())
    with caplog.at_level(logging.WARNING):
        await world.finished(shape, result={**sample('shape'), 'spec': 'The shaped spec.'})
    task = await world.task(task_id)
    assert (task.state, task.decision_due_at is not None, task.spec) == ('running', True, None)
    assert len(world.router.calls()) == calls
    stays = f'task {short(task_id)}: its decision stays due: {MISSING.format("change")}'
    assert logged(caplog, logging.WARNING) == [stays]
    assert [r for r in caplog.records if r.levelno >= logging.ERROR] == []
    assert (await world.run_call(task_id, uid=await world.uid(task_id))).deciding
    assert (await world.playbook('change', CHANGE)).ready
    world.router.decide(ask('Do you approve the spec?', shape.id))
    await world.orch.take_due()  # the sweep (R19)
    task = await world.task(task_id)
    assert (task.spec, task.state) == ('The shaped spec.', 'waiting')
    assert world.router.inputs()[-1]['task']['spec'] == 'The shaped spec.'
    world.router.decide(begin('plan'))
    await answer(world, task_id, text='go')
    plan = (await world.jobs(task_id))[-1]
    assert plan.template == 'plan'
    assert 'The shaped spec.' in (c.ClaudeJob.model_validate(plan.spec).prompt or '')


async def test_a_shape_of_a_deleted_playbook_gives_the_spec_after_it_is_applied_again(world: World) -> None:
    """A23: D55, R30, R61, playbooks D5: a `shape` job of a deleted playbook ends; its decision asks R30's question at
    once and takes no spec; the `Playbook` applied again, a reply's decision takes the spec, and the `plan` an approval
    starts holds it."""
    await world.playbook('change', CHANGE)
    task_id, shape = await world.submit('change', 'Make srt session pull fail cleanly.')
    await world.started(shape)
    await world.playbook('change', {}, deleted=True)
    await world.finished(shape, result={**sample('shape'), 'spec': 'The shaped spec.'})
    task = await world.task(task_id)
    assert (task.state, task.question, task.spec) == ('waiting', GONE.format('change'), None)
    assert (await world.playbook('change', CHANGE)).ready
    world.router.decide(ask('Do you approve the spec?', shape.id))
    await world.reply(task_id, 'The playbook is back.')
    assert world.router.inputs()[-1]['task']['spec'] == 'The shaped spec.'
    assert (await world.task(task_id)).spec == 'The shaped spec.'
    world.router.decide(begin('plan'))
    await answer(world, task_id, text='go')
    plan = (await world.jobs(task_id))[-1]
    assert plan.template == 'plan'
    assert 'The shaped spec.' in (c.ClaudeJob.model_validate(plan.spec).prompt or '')


async def test_a_new_run_of_a_playbook_missing_for_now_waits_then_is_refused(
    world: World, caplog: pytest.LogCaptureFixture
) -> None:
    """A23: D55, R47, R48: a new run of a playbook missing for now is answered 503 with nothing written, logged as a
    WARNING and not as a database failure; the call again once the playbook is back records it; once `PLAYBOOK_WAIT`
    has passed, such a run is refused with R48's reason."""
    await world.playbook()
    restarted(world)
    task_id, uid = uuid4(), uuid4()
    body = run_body(task_id, uid, spec=run_spec('sample'))
    before = await tables(world)
    with caplog.at_level(logging.WARNING):
        async with sync_client(world) as client:
            response = await client.post(f'/runs/{task_id}/sync', json=body, headers=BEARER)
    assert (response.status_code, response.json()) == (503, {'detail': MISSING.format('sample')})
    assert await tables(world) == before
    assert logged(caplog, logging.WARNING) == [f'the run call of {task_id} is answered 503: {MISSING.format("sample")}']
    assert [r for r in caplog.records if r.levelno >= logging.ERROR] == []
    await world.playbook()
    async with sync_client(world) as client:
        response = await client.post(f'/runs/{task_id}/sync', json=body, headers=BEARER)
    assert (response.status_code, response.json()['recorded']) == (200, True)
    task = await world.task(task_id)
    assert (task.playbook, task.playbook_version) == ('sample', V1)
    restarted(world)
    world.clock.advance(PLAYBOOK_WAIT.total_seconds() - 1)
    with pytest.raises(PlaybookMissingError):
        await world.run_call(uuid4(), run_spec('sample'), uid=uuid4())
    world.clock.advance(1)
    refused = await world.run_call(uuid4(), run_spec('sample'), uid=uuid4())
    assert (refused.recorded, refused.refused) == (False, f"no playbook 'sample': the orchestrator loaded {LOADED}")


async def test_a_lost_first_attempt_waits_for_its_playbook_then_is_lost_without_a_retry(
    world: World, caplog: pytest.LogCaptureFixture
) -> None:
    """A23: D55, R43, R44, R29: the end report of a lost first attempt (`sample`'s `note`, `retry: fresh`) of a running
    task whose playbook is missing for now is answered 503 with nothing written, its pod and start included; the
    report again, once the playbook is back, retries the job; once `PLAYBOOK_WAIT` has passed, such a job is lost
    without a retry, and its decision asks R30's question."""
    await world.playbook()
    _task_id, job = await world.submit('sample')
    restarted(world)
    lost = observed(pod='w1', started_at=world.clock().isoformat())
    before = await tables(world)
    with caplog.at_level(logging.WARNING):
        async with sync_client(world) as client:
            response = await client.post(f'/jobs/{fj(job)}/observed', json=lost, headers=BEARER)
    assert (response.status_code, response.json()) == (503, {'detail': MISSING.format('sample')})
    assert await tables(world) == before
    assert logged(caplog, logging.WARNING) == [f'the report of {fj(job)} is answered 503: {MISSING.format("sample")}']
    assert [r for r in caplog.records if r.levelno >= logging.ERROR] == []
    await world.playbook()
    async with sync_client(world) as client:
        response = await client.post(f'/jobs/{fj(job)}/observed', json=lost, headers=BEARER)
    assert response.status_code == 200
    row = await world.job(job.id)
    assert (row.state, row.attempt) == ('queued', 2)
    task_id, other = await world.submit('sample')
    restarted(world)
    world.clock.advance(PLAYBOOK_WAIT.total_seconds())
    await lose(world, other)
    row = await world.job(other.id)
    assert (row.state, row.attempt) == ('lost', 1)
    task = await world.task(task_id)
    assert (task.state, task.question) == ('waiting', GONE.format('sample'))


async def test_a_due_decision_asks_once_the_wait_is_over(world: World) -> None:
    """A23: D55, R30, R19, R38: a decision due that waits for its playbook stays due through the sweeps within
    `PLAYBOOK_WAIT`, and gets R30's question at the first sweep after it."""
    await world.playbook()
    task_id, job = await world.submit('sample')
    await world.started(job)
    restarted(world)
    await world.finished(job, result={'note': 'n'})
    world.clock.advance(PLAYBOOK_WAIT.total_seconds() - 1)
    await world.orch.take_due()  # a sweep (R19)
    task = await world.task(task_id)
    assert (task.state, task.decision_due_at is not None) == ('running', True)
    world.clock.advance(1)
    await world.orch.take_due()
    task = await world.task(task_id)
    assert (task.state, task.question, task.decision_due_at) == ('waiting', GONE.format('sample'), None)
    assert world.router.calls() == []


async def test_a_recorded_software_change_the_loader_refuses_is_missing_for_now_after_a_start(
    world: World, caplog: pytest.LogCaptureFixture
) -> None:
    """A23: D55, D52, R62, R48, R44, R30: the record's current version of `software-change` is one the loader refuses,
    and the orchestrator starts again: the start skips it, and within `PLAYBOOK_WAIT` it is missing for now, like any
    other name. A new run of it is answered 503 with nothing written, and so is the end report of its running task's
    lost first attempt; a finished job's decision stays due."""
    task_id, shape = await world.submit('software-change', 'Make srt session pull fail cleanly.')
    await world.started(shape)
    bad = 'b' * 64
    async with world.store.transaction() as tx:
        row = PlaybookVersionRow(name='software-change', version=bad, files=BROKEN, recorded_at=world.clock())
        await tx.insert_playbook_version(row)
        await tx.set_playbook(PlaybookRow(name='software-change', version=bad, changed_at=world.clock()))
    world.orch = world.orchestrator(books={})
    with caplog.at_level(logging.WARNING, logger=CORE_LOG):
        await world.orch.load_record()
    assert world.orch.playbooks == {}
    skipped = f"the record's current version {bad} fails its checks and is skipped: {BROKEN_TEXT}"
    assert logged(caplog, logging.WARNING) == [f'the playbook software-change: {skipped}']
    before = await tables(world)
    run_id = uuid4()
    body = run_body(run_id, uuid4(), spec=run_spec('software-change'))
    async with sync_client(world) as client:
        run = await client.post(f'/runs/{run_id}/sync', json=body, headers=BEARER)
        lost = await client.post(f'/jobs/{fj(shape)}/observed', json=observed(), headers=BEARER)
    missing = (503, {'detail': MISSING.format('software-change')})
    assert ((run.status_code, run.json()), (lost.status_code, lost.json())) == (missing, missing)
    assert await tables(world) == before
    await world.finished(shape, result={**sample('shape'), 'spec': 'The shaped spec.'})
    task = await world.task(task_id)
    assert (task.state, task.decision_due_at is not None, task.spec) == ('running', True, None)
    assert world.router.calls() == []


async def test_a_cancel_goes_through_while_the_playbook_is_missing(world: World) -> None:
    """A23: D55, R10, R50: a cancel of a recorded task whose playbook is missing for now is accepted."""
    await world.playbook()
    task_id, _job = await world.submit('sample')
    restarted(world)
    _, verdict = await world.cancel(task_id)
    assert verdict.verdict == 'accepted'
    assert (await world.task(task_id)).state == 'cancelled'


async def test_a_lost_job_of_a_cancelled_task_goes_through_while_its_playbook_is_missing(world: World) -> None:
    """A23: D55, R44, R29: the end report of a lost first attempt (`sample`'s `note`, `retry: fresh`) of a task that
    is `cancelled` is no retry's, so it is recorded while its playbook is missing for now: the job is lost, neither
    retried nor decided, and the task stays as it was."""
    await world.playbook()
    task_id, job = await world.submit('sample')
    await world.started(job)
    restarted(world)
    await world.cancel(task_id)
    before = await world.task(task_id)
    await world.lost(job, 'OOMKilled', exit_code=137)
    row = await world.job(job.id)
    assert (row.state, row.attempt) == ('lost', 1)
    task = await world.task(task_id)
    assert (task.state, task.question, task.decision_due_at) == (before.state, before.question, None)
    assert world.router.calls() == []


NUL_NAME = 'a\x00b'  # no playbook name (playbooks R1), and a text Postgres refuses (store R12a)


async def test_a_run_naming_no_playbook_name_is_refused_at_once_without_a_read(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A23: D55, R48, R58: a run whose playbook isn't playbooks R1's pattern names an unknown playbook, which has no
    row, since R58 records none: it is refused at once, as before, its row not read, since Postgres refuses a NUL in
    the name it would look up (SQLSTATE 22021), as the memory store is made to here."""
    real = MemoryTx.get_playbook

    async def as_postgres(self: MemoryTx, name: str) -> PlaybookRow | None:
        if '\x00' in name:
            raise asyncpg.exceptions.CharacterNotInRepertoireError('invalid byte sequence for encoding "UTF8": 0x00')
        return await real(self, name)

    monkeypatch.setattr(MemoryTx, 'get_playbook', as_postgres)
    before = await tables(world)
    refused = await world.run_call(uuid4(), run_spec(NUL_NAME), uid=uuid4())
    assert (refused.recorded, refused.refused) == (False, f'no playbook {NUL_NAME!r}: the orchestrator loaded {LOADED}')
    assert await tables(world) == before


async def test_a_decision_writes_the_spec_only_when_it_differs(world: World) -> None:
    """A23: D55, R30, playbooks R10: a decision whose newest value of a `spec_field` is the task's spec already writes
    no spec: when the router is called, the task is as the unit before the decision left it."""
    task_id, shape = await world.submit('software-change', 'Make srt session pull fail cleanly.')
    world.router.decide(ask('Do you approve the spec?', shape.id))
    await world.run_job(shape, {**sample('shape'), 'spec': 'The shaped spec.'})
    due = {'kind': 'result', 'job_id': str(shape.id), 'attempt': 1}
    async with world.store.transaction() as tx:
        await tx.update_task(task_id, state='running', decision_due_at=world.clock(), decision_trigger=due)
    before = await world.task(task_id)
    assert before.spec == 'The shaped spec.'
    seen = []

    async def read_the_task() -> None:
        world.during_call = None
        seen.append(await world.task(task_id))

    world.during_call = read_the_task
    world.router.decide(ask('Do you approve the spec?', shape.id))
    await world.orch.take_due()  # the sweep (R19)
    assert seen == [before]


# --- M12: the workspace call (R64 to R68), the start's (R69), a repo's workspace (R70), the versions (R71; A24) ---

WV = workspaces.version(workspace_spec())  # R65's version of `factory_workspaces.SPEC`
WEB_APP = SPEC['repos']['web-app']['url']
READY = c.WorkspaceAnswer(ready=True, workspace_version=WV, repos=2, context_repos=1, mcp_servers=1)
ANOTHER_RULE = spec_with(lambda s: s.update(rules='- Another rule.\n'))
WV2 = workspaces.version(c.WorkspaceSpec.model_validate(ANOTHER_RULE))
HEADING = spec_with(lambda s: s.update(rules='# Rules\n'))  # R65's item 8 fails
HEADING_TEXT = '`rules`: line 1 is a heading: the rules are a bullet list without one'
FILE_REPOS = 'alpha, beta, delta, gamma'  # the fixture workspace's repos.toml
UNHELD = "the orchestrator doesn't hold the recorded version of the workspace 'example' of the repo 'web-app' yet"
NOT_HELD = "the workspace 'example' of the repo 'web-app': the orchestrator doesn't hold its recorded version"
WIKI = {'type': 'stdio', 'command': 'wiki-mcp'}
LACKING = "the MCP server 'wiki' is not in the catalog of the workspace 'example'"


def none_has(repo: str, names: str) -> str:
    """R70's first reason."""
    return f"no workspace has the repo '{repo}': recorded: {names}"


def failed_decision(reason: str) -> str:
    """R30's question for a decision whose repo R70 refused."""
    return f"The router's decision failed: LookupError: {reason}. Reply, or cancel the task."


def web_app_template(servers: tuple[str, ...] = ('docs-search',)) -> dict[str, Any]:
    """A job template on web-app that names `servers` (R48, playbooks R4)."""
    return TEMPLATE | {'repo': 'web-app', 'tools': {'allowed_tools': ['Read'], 'mcp_servers': list(servers)}}


def workspace_body(data: dict[str, Any] | None = None, deleted: bool = False) -> dict[str, Any]:
    """A `WorkspaceObserved` as the operator's Java client sends it (contracts R24)."""
    return {'spec': SPEC if data is None else data, 'deleted': deleted}


async def current_workspaces(world: World) -> dict[str, tuple[str, dict[str, Any]]]:
    """The record's current version of each workspace, with its spec (store R42, R43)."""
    async with world.store.transaction() as tx:
        return {row.name: (row.version, row.spec) for row in await tx.current_workspace_versions()}


async def record_workspace(store: Any, name: str, version: str, data: dict[str, Any]) -> None:
    """The version recorded and made the name's current one, as an earlier image's call left it."""
    async with store.transaction() as tx:
        await tx.insert_workspace_version(WorkspaceVersionRow(name=name, version=version, spec=data, recorded_at=T0))
        await tx.set_workspace(WorkspaceRow(name=name, version=version, changed_at=T0))


def job_spec_of(job: JobRow) -> c.ClaudeJob:
    return c.ClaudeJob.model_validate(job.spec)


# the route (R64)


async def test_a_workspace_call_is_answered_200_with_its_answer(world: World) -> None:
    """A24: R64, R66, R67, contracts R24."""
    async with sync_client(world) as client:
        valid = await client.post('/workspaces/example/sync', json=workspace_body(), headers=BEARER)
        invalid = await client.post('/workspaces/example/sync', json=workspace_body(HEADING), headers=BEARER)
    counts = {'version': 1, 'repos': 2, 'context_repos': 1, 'mcp_servers': 1}
    assert (valid.status_code, valid.json()) == (
        200,
        {'ready': True, 'workspace_version': WV, 'message': None, **counts},
    )
    assert (invalid.status_code, invalid.json()) == (
        200,
        {'ready': False, 'workspace_version': WV, 'message': HEADING_TEXT, **counts},
    )


@pytest.mark.parametrize(
    'headers',
    [{}, {'Authorization': 'Bearer wrong'}, {'Authorization': f'Bearer {OPERATOR_TOKEN}x'}],
    ids=['none', 'wrong', 'longer'],
)
async def test_the_workspace_call_asks_for_its_token(world: World, headers: dict[str, str]) -> None:
    """A24: R64."""
    before = await tables(world)
    async with sync_client(world) as client:
        for content in (json.dumps(workspace_body()), 'not json'):
            response = await client.post('/workspaces/example/sync', content=content, headers=headers)
            assert response.status_code == 401
    assert await tables(world) == before
    assert world.orch.workspaces == fixture_held()


@pytest.mark.parametrize(
    'body',
    [
        'not json',
        '{}',
        json.dumps({'spec': {'repos': {}}}),
        json.dumps({'deleted': False}),
        json.dumps({'spec': {'repos': []}, 'deleted': False}),
        json.dumps({'spec': SPEC, 'deleted': 'maybe'}),
    ],
    ids=['not json', 'empty', 'no deleted', 'no spec', 'repos a list', 'deleted a text'],
)
async def test_a_body_that_isnt_workspace_observed_gets_422(world: World, body: str) -> None:
    """A24: R64, contracts R24."""
    before = await tables(world)
    async with sync_client(world) as client:
        response = await client.post('/workspaces/example/sync', content=body, headers=BEARER)
    assert response.status_code == 422
    assert await tables(world) == before


async def test_a_workspace_calls_database_failure_is_answered_503(world: World) -> None:
    """A24: R64, D9."""
    await world.workspace()
    held = world.orch.workspaces['example']
    before = await tables(world)
    world.store.unavailable = StoreUnavailableError('down')
    async with sync_client(world) as client:
        response = await client.post('/workspaces/example/sync', json=workspace_body(ANOTHER_RULE), headers=BEARER)
    world.store.unavailable = None
    assert (response.status_code, response.json()) == (503, {'detail': 'the database failed'})
    assert world.orch.workspaces['example'] is held
    assert await tables(world) == before


@pytest.mark.parametrize(
    ('first', 'second'),
    [('changed', 'broken'), ('changed', 'changed'), ('deleted', 'broken'), ('deleted', 'deleted')],
)
async def test_after_a_commit_answered_503_the_next_workspace_call_follows_the_record(
    world: World, monkeypatch: pytest.MonkeyPatch, first: str, second: str
) -> None:
    """A24: R64: a commit answered 503, then the next call for the name."""
    calls: dict[str, dict[str, Any]] = {
        'changed': {'spec': ANOTHER_RULE},
        'broken': {'spec': HEADING},
        'deleted': {'deleted': True},
    }
    await world.workspace()
    real = world.store.transaction

    @contextlib.asynccontextmanager
    async def committed_then_lost(*, read_only: bool = False) -> Any:
        async with real(read_only=read_only) as tx:
            yield tx
        raise StoreUnavailableError('the connection went before the commit was answered')

    monkeypatch.setattr(world.store, 'transaction', committed_then_lost)
    with pytest.raises(StoreUnavailableError):
        await world.workspace(**calls[first])
    monkeypatch.undo()
    assert world.orch.workspaces['example'].version == WV
    current = WV2 if first == 'changed' else None
    assert (await current_workspaces(world)).get('example', (None, {}))[0] == current
    answer = await world.workspace(**calls[second])
    held = world.orch.workspaces.get('example')
    assert (held.version if held is not None else None, answer.workspace_version) == (current, current)


async def test_a_workspace_call_error_that_is_no_database_failure_is_answered_500(
    world: World, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """A24: R64: a bug in the check, with the store's own classifier of database failures."""
    world.orch = world.orchestrator(is_db_failure=None)

    def broken(*args: Any, **kwargs: Any) -> list[str]:
        raise RuntimeError('a bug')

    monkeypatch.setattr(workspaces, 'check', broken)
    with caplog.at_level(logging.ERROR):
        async with sync_client(world) as client:
            response = await client.post('/workspaces/example/sync', json=workspace_body(), headers=BEARER)
    assert (response.status_code, response.json()) == (500, {'detail': 'the workspace call failed'})
    [record] = [r for r in caplog.records if r.getMessage() == 'the workspace call of example failed']
    assert record.exc_info is not None
    assert world.store.tables.workspace_versions == {}
    assert world.orch.workspaces == fixture_held()


# the call's outcomes (R66 to R68)


@ON_BOTH_STORES
async def test_a_valid_workspace_is_recorded_once_made_current_and_cleared_by_a_delete(world: World) -> None:
    """A24: R66, R68, store R42, R43: a valid spec recorded under its name and version as `spec_object` gives it, and
    held; the same spec again; a delete, which leaves no current version and holds none; a delete again and one of a
    name never recorded; the spec applied again, its version recorded already."""
    recorded = {'example': (WV, workspaces.spec_object(workspace_spec()))}
    assert await world.workspace() == READY
    assert await current_workspaces(world) == recorded
    assert world.orch.workspaces == fixture_held() | {'example': Workspace('example', WV, workspace_spec())}
    assert await world.workspace() == READY
    assert await current_workspaces(world) == recorded
    for name in ('example', 'example', 'never'):
        assert await world.workspace(name, deleted=True) == c.WorkspaceAnswer(ready=False)
        assert await current_workspaces(world) == {}
        assert world.orch.workspaces == fixture_held()
    assert await world.workspace() == READY
    assert await current_workspaces(world) == recorded


async def test_a_valid_workspace_writes_its_version_once(world: World) -> None:
    """A24: R66, store R42, R43: the first call writes the version and the name's row; the same spec again writes
    nothing; a delete again, and one of a name without a row, write nothing; the spec applied again writes the name's
    row alone."""
    await world.workspace()
    assert world.log == ['commit']
    assert list(world.store.tables.workspace_versions) == [('example', WV)]
    assert world.store.tables.workspace_versions['example', WV].spec == workspaces.spec_object(workspace_spec())
    before = await tables(world)
    world.clock.advance(60)
    assert await world.workspace() == READY
    assert await tables(world) == before
    await world.workspace(deleted=True)
    assert world.store.tables.workspaces['example'].version is None
    before = await tables(world)
    await world.workspace(deleted=True)
    await world.workspace('never', deleted=True)
    assert await tables(world) == before
    await world.workspace()
    assert list(world.store.tables.workspace_versions) == [('example', WV)]
    assert world.store.tables.workspaces['example'].version == WV


async def test_an_invalid_workspace_writes_nothing_and_answers_the_version_in_use(
    world: World, caplog: pytest.LogCaptureFixture
) -> None:
    """A24: R67: with no version in use, then after a valid one, which stays in use."""
    with caplog.at_level(logging.WARNING, logger=CORE_LOG):
        assert await world.workspace(spec=HEADING) == c.WorkspaceAnswer(ready=False, message=HEADING_TEXT)
    assert f'the workspace example fails its check, nothing written: {HEADING_TEXT}' in caplog.text
    assert (world.store.tables.workspace_versions, world.store.tables.workspaces) == ({}, {})
    await world.workspace()
    held = world.orch.workspaces['example']
    before = await tables(world)
    answer = await world.workspace(spec=HEADING)
    assert answer == c.WorkspaceAnswer(
        ready=False, message=HEADING_TEXT, workspace_version=WV, repos=2, context_repos=1, mcp_servers=1
    )
    assert await tables(world) == before
    assert world.orch.workspaces['example'] is held
    task_id, _job = await world.submit('question', repo='web-app')
    assert (await world.task(task_id)).workspace_version == WV


@ON_BOTH_STORES
async def test_a_target_of_another_workspace_is_refused_until_that_one_is_deleted(world: World) -> None:
    """A24: R65's item 9 against the record's other current versions, read in the call's transaction (R64)."""
    other = {'repos': {'web-app': {'url': WEB_APP}}}
    await world.workspace()
    refused = c.WorkspaceAnswer(ready=False, message="repo 'web-app' is a target of the workspace 'example'")
    assert await world.workspace('other', other) == refused
    assert list(await current_workspaces(world)) == ['example']
    await world.workspace(deleted=True)
    version = workspaces.version(c.WorkspaceSpec.model_validate(other))
    assert await world.workspace('other', other) == c.WorkspaceAnswer(
        ready=True, workspace_version=version, repos=1, context_repos=0, mcp_servers=0
    )
    assert list(await current_workspaces(world)) == ['other']


# the start (R69)


async def test_the_records_current_workspaces_are_held_at_the_start(
    start: Start, caplog: pytest.LogCaptureFixture
) -> None:
    """A24: R69, R1, R42, store R42, R43: each held with its recorded version, not computed again; a name whose version
    a delete cleared is held by none; the log line after the playbooks', before the ready file; nothing recorded."""
    recorded = 'c' * 64  # a version an earlier image took
    other = {'repos': {'api': {'url': 'https://github.com/example-org/api.git'}}}
    await record_workspace(start.store, 'example', recorded, SPEC)
    await record_workspace(start.store, 'other', WV, other)
    await record_workspace(start.store, 'gone', WV, {'repos': {'old': {'url': 'https://github.com/example-org/o.git'}}})
    async with start.store.transaction() as tx:
        await tx.set_workspace(WorkspaceRow(name='gone', version=None, changed_at=T0))
    preloaded = copy.deepcopy(start.store.tables)
    caplog.set_level(logging.INFO, logger=CORE_LOG)
    await start.run(OPERATOR_ENV)
    assert start.orchestrator is not None
    assert start.orchestrator.workspaces == {
        'example': Workspace('example', recorded, workspace_spec()),
        'other': Workspace('other', WV, c.WorkspaceSpec.model_validate(other)),
    }
    assert start_lines(caplog) == [deciding(), 'deciding with the workspaces example, other']
    assert start.steps == [
        'migrations',
        'record: ready False',
        'take_due: ready True, a report answered 200, a run 200, a playbook 200, a workspace 200',
    ]
    assert (start.store.tables.workspace_versions, start.store.tables.workspaces) == (
        preloaded.workspace_versions,
        preloaded.workspaces,
    )


async def test_a_recorded_workspace_that_fails_a_check_is_skipped_at_the_start(
    start: Start, caplog: pytest.LogCaptureFixture
) -> None:
    """A24: R69, D57 (decision 13): one that fails R65's item 8, and one whose spec no longer validates; the start goes
    on without them."""
    bad = 'b' * 64
    await record_workspace(start.store, 'broken', bad, HEADING)
    await record_workspace(start.store, 'stale', bad, {'repos': []})
    caplog.set_level(logging.INFO, logger=CORE_LOG)
    await start.run(OPERATOR_ENV)
    assert start.steps[-1].startswith('take_due: ready True')
    assert [line for line in logged(caplog, logging.WARNING) if line.startswith('the workspace ')] == [
        f"the workspace broken: the record's current version {bad} fails its check and is skipped: {HEADING_TEXT}",
        f"the workspace stale: the record's current version {bad} fails its check and is skipped: repos: Input should "
        'be a valid dictionary',
    ]
    assert start.orchestrator is not None
    assert start.orchestrator.workspaces == {}
    assert start_lines(caplog) == [deciding(), 'deciding with no workspace']


# a run on a target, and the versions (R70, R71, R7, R34, R29, R53; D59)


@ON_BOTH_STORES
async def test_a_run_on_a_target_records_its_workspace_and_its_jobs_carry_its_part(world: World) -> None:
    """A24: R70, R71, R48, R7, R34, R53, D56, D59, playbooks D65, contracts R25: a `job` run on web-app, its job
    template naming docs-search; then a change of the workspace, and a reply's `start_job` takes the new version while
    the task keeps its own."""
    assert await world.workspace() == READY
    task_id, uid, answer = await world.new_run('job', template=web_app_template())
    assert answer.workspace == 'example'
    task = await world.task(task_id)
    assert (task.repo, task.workspace, task.workspace_version) == ('web-app', 'example', WV)
    [job] = await world.jobs(task_id)
    assert (job.workspace, job.workspace_version) == ('example', WV)
    spec = job_spec_of(job)
    assert spec.workspace == c.JobWorkspace(
        name='example',
        version=WV,
        url=WEB_APP,
        context=(
            c.JobContextRepo(name='shared-lib', url=SPEC['repos']['shared-lib']['url']),
            c.JobContextRepo(name='style-guide', url=SPEC['contextRepos']['style-guide']['url']),
        ),
        mcp_servers={'docs-search': SPEC['mcpServers']['docs-search']},
        rules=SPEC['rules'],
    )
    assert (spec.tools.mcp_servers, spec.tools.allowed_tools) == (('docs-search',), ('Read',))
    await world.run_job(job, {'answer': 'heron'})
    assert (await world.workspace(spec=ANOTHER_RULE)).workspace_version == WV2
    _, verdict = await world.reply(task_id, 'Once more.')
    assert verdict.verdict == 'accepted'
    second = (await world.jobs(task_id))[-1]
    assert (second.id != job.id, second.workspace, second.workspace_version) == (True, 'example', WV2)
    second_spec = job_spec_of(second).workspace
    assert second_spec is not None
    assert (second_spec.version, second_spec.rules) == (WV2, '- Another rule.\n')
    task = await world.task(task_id)
    assert (task.workspace, task.workspace_version) == ('example', WV)
    assert (await world.run_call(task_id, uid=uid)).workspace == 'example'


async def test_a_retry_keeps_attempt_1s_workspace(world: World) -> None:
    """A24: R71, R29, D56: attempt 2 of `question`'s `answer` (`retry: fresh`) on web-app, after a change of the
    workspace, keeps attempt 1's part of its spec and its columns."""
    await world.workspace()
    _task_id, job = await world.submit('question', repo='web-app')
    await world.workspace(spec=ANOTHER_RULE)
    await lose(world, job)
    retried = await world.job(job.id)
    assert (retried.attempt, retried.state) == (2, 'queued')
    assert (retried.workspace, retried.workspace_version) == ('example', WV)
    assert retried.spec['workspace'] == job.spec['workspace']
    assert job.spec['workspace']['version'] == WV


async def test_a_workspace_and_the_mounted_file_side_by_side(world: World, tmp_path: Path) -> None:
    """A24: R70, D60, R71, playbooks D65 (decision 4): beta, which the fixture's repos.toml holds with the context repo
    alpha and the server example, as a target with other ones serves it whole; alpha, which only the file holds,
    renders as before, without the field and with no workspace recorded; deleted, beta is the file's again, whole."""
    world.orch.workspaces.clear()  # without the fixture workspace
    data = spec_with(
        lambda s: s['repos'].update(
            beta={
                'url': 'https://gitlab.com/example-org/beta.git',
                'context': ['style-guide'],
                'mcpServers': ['docs-search'],
            }
        )
    )
    await world.workspace(spec=data)
    version = workspaces.version(c.WorkspaceSpec.model_validate(data))
    task_id, job = await world.submit('question', repo='beta')
    spec = job_spec_of(job)
    assert spec.workspace is not None
    assert (spec.workspace.version, spec.workspace.url) == (version, 'https://gitlab.com/example-org/beta.git')
    assert spec.workspace.context == (
        c.JobContextRepo(name='style-guide', url=SPEC['contextRepos']['style-guide']['url']),
    )
    assert (spec.tools.mcp_servers, list(spec.workspace.mcp_servers)) == (('docs-search',), ['docs-search'])
    assert spec.workspace.rules == SPEC['rules']
    assert ((await world.task(task_id)).workspace, job.workspace) == ('example', 'example')
    (tmp_path / 'plain').mkdir()
    plain = World(tmp_path / 'plain', held={})  # an orchestrator without a workspace, its jobs rendered as before M12
    for repo in ('alpha', 'beta'):
        _, before = await plain.submit('question', repo=repo)
        if repo == 'beta':
            await world.workspace(deleted=True)
        task_id, job = await world.submit('question', repo=repo)
        task = await world.task(task_id)
        assert (task.workspace, task.workspace_version, job.workspace, job.workspace_version) == (None,) * 4
        spec, expected = job_spec_of(job), job_spec_of(before)
        assert (spec.workspace, spec.tools, spec.prompt) == (None, expected.tools, expected.prompt)
    assert job_spec_of(job).tools.mcp_servers == ('example',)


# a repo with none, one missing for now, a deleted workspace (R70, D58, D60)


async def test_a_repo_with_no_workspace_is_refused_at_once(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    """A24: R70, R48, R50, R30, R6a, D58: within `PLAYBOOK_WAIT` of the start, a new run, a reply to a `job` task and a
    decision of a repo no workspace and no file has; the list names the record's targets and the file's repos, each
    once and sorted, or none."""
    world.orch.workspaces.clear()  # without the fixture workspace
    world.clock.advance(PLAYBOOK_WAIT.total_seconds() - 60)
    await world.workspace()
    task_id, uid, _ = await done_run(world, 'job')  # on alpha
    asker, job = await world.submit('question')  # on alpha too
    await world.started(job)
    calls = len(world.router.calls())
    monkeypatch.setattr(repos, 'REPO_URLS', {k: v for k, v in repos.REPO_URLS.items() if k != 'alpha'})  # a copy
    reason = none_has('alpha', 'beta, delta, gamma, shared-lib, web-app')
    refused = await world.run_call(uuid4(), run_spec('question'), uid=uuid4())
    assert (refused.recorded, refused.refused, refused.workspace) == (False, reason, None)
    answer = await world.run_call(task_id, uid=uid, messages=[run_message('reply')])
    assert verdicts(answer)[0][1:] == ('refused', reason)
    assert (await world.messages(task_id))[-1].refused
    await world.finished(job)
    assert (await world.task(asker)).question == failed_decision(reason)
    assert len(world.router.calls()) == calls
    monkeypatch.setattr(repos, 'REPO_URLS', {})
    await world.workspace(deleted=True)
    refused = await world.run_call(uuid4(), run_spec('question', repo='web-app'), uid=uuid4())
    assert (refused.recorded, refused.refused) == (False, none_has('web-app', 'none'))


async def test_after_a_start_without_a_recorded_workspace_its_target_waits_then_is_refused(
    world: World, caplog: pytest.LogCaptureFixture
) -> None:
    """A24: D58, R70, R47, R48, R50, R30, R38, sync's 503 (decision 15): the record's current version isn't held after
    a start. Within `PLAYBOOK_WAIT` a new run on its target is answered 503 with nothing written and a WARNING; a reply
    to a done `job` task on it is taken, and its decision stays due with a WARNING naming the task and the repo. After
    it, a new run is refused with R70's second reason, the decision asks with it, and a reply is refused with it."""
    await world.workspace()
    task_id, uid, _ = await done_run(world, 'job', template=web_app_template())
    restarted(world)
    run_id = uuid4()
    body = run_body(run_id, uuid4(), spec=run_spec('question', repo='web-app'))
    before = await tables(world)
    with caplog.at_level(logging.WARNING):
        async with sync_client(world) as client:
            response = await client.post(f'/runs/{run_id}/sync', json=body, headers=BEARER)
    assert (response.status_code, response.json()) == (503, {'detail': UNHELD})
    assert await tables(world) == before
    assert logged(caplog, logging.WARNING) == [f'the run call of {run_id} is answered 503: {UNHELD}']
    caplog.clear()
    calls = len(world.router.calls())
    with caplog.at_level(logging.WARNING):
        _, verdict = await world.reply(task_id, 'Once more.')
    assert verdict.verdict == 'accepted'
    task = await world.task(task_id)
    assert (task.state, task.decision_due_at is not None) == ('running', True)
    assert logged(caplog, logging.WARNING) == [f'task {short(task_id)}: its decision stays due: {UNHELD}']
    assert [r for r in caplog.records if r.levelno >= logging.ERROR] == []
    assert len(world.router.calls()) == calls
    world.clock.advance(PLAYBOOK_WAIT.total_seconds())
    refused = await world.run_call(uuid4(), run_spec('question', repo='web-app'), uid=uuid4())
    assert (refused.recorded, refused.refused) == (False, NOT_HELD)
    await world.orch.take_due()  # the sweep (R19)
    task = await world.task(task_id)
    assert (task.state, task.question) == ('waiting', failed_decision(NOT_HELD))
    answer = await world.run_call(task_id, uid=uid, messages=[run_message('reply')])
    assert verdicts(answer)[0][1:] == ('refused', NOT_HELD)


async def test_a_recorded_spec_that_does_not_load_still_names_its_targets(world: World) -> None:
    """A24: R70, D58 (decision 13): the keys of a recorded spec's `repos` that doesn't validate, zeta among them:
    missing for now, then refused."""
    await record_workspace(world.store, 'example', 'b' * 64, {'repos': {'zeta': {'url': 'x', 'owner': 'y'}}})
    restarted(world)
    with pytest.raises(WorkspaceMissingError, match="the workspace 'example' of the repo 'zeta' yet"):
        await world.run_call(uuid4(), run_spec('question', repo='zeta'), uid=uuid4())
    world.clock.advance(PLAYBOOK_WAIT.total_seconds())
    refused = await world.run_call(uuid4(), run_spec('question', repo='zeta'), uid=uuid4())
    assert refused.refused == NOT_HELD.replace('web-app', 'zeta')


async def test_a_deleted_workspaces_target_is_refused_waits_and_its_running_job_goes_on(world: World) -> None:
    """A24: R68, R70, R30, R48, D56, D58: a deleted workspace isn't missing for now: a new run on its target is
    refused at once; its task's running job keeps its spec and is taken when it ends, and its decision asks R30's
    question."""
    await world.workspace()
    task_id, job = await world.submit('question', repo='web-app')
    await world.started(job)
    await world.workspace(deleted=True)
    reason = none_has('web-app', FILE_REPOS)
    refused = await world.run_call(uuid4(), run_spec('question', repo='web-app'), uid=uuid4())
    assert (refused.recorded, refused.refused) == (False, reason)
    running = await world.job(job.id)
    assert (running.state, running.spec) == ('running', job.spec)
    await world.finished(job)
    assert (await world.job(job.id)).state == 'finished'
    task = await world.task(task_id)
    assert (task.state, task.question) == ('waiting', failed_decision(reason))
    assert world.router.calls() == []


# a server the catalog lacks (D59, playbooks D65)


async def test_a_server_the_catalog_lacks_gives_the_first_jobs_question_and_a_render_verdict(world: World) -> None:
    """A24: D59, R7, R33, playbooks D65: a template's own server and a task's job template's give R7's question
    naming it; a decision's job whose server a change took out of the catalog gets the `render` verdict."""
    sample_md = FILES['note.md'].replace('phase: note\n', 'phase: note\ntools: {mcp_servers: [wiki]}\n')
    assert (await world.playbook(files=FILES | {'note.md': sample_md})).ready
    await world.workspace()
    question = f"couldn't be rendered: {LACKING}."
    task_id, job = await world.submit('sample', repo='web-app')
    assert job is None
    assert (await world.task(task_id)).question == f'The first job of playbook sample {question}'
    task_id, job = await world.submit('job', template=web_app_template(('wiki',)))
    assert job is None
    assert (await world.task(task_id)).question == f'The first job of playbook job {question}'
    await world.workspace(spec=spec_with(lambda s: s['mcpServers'].update(wiki=WIKI)))
    task_id, _uid, job = await done_run(world, 'job', template=web_app_template(('wiki',)))
    rendered = job_spec_of(job).workspace
    assert rendered is not None
    assert rendered.mcp_servers == {'wiki': WIKI}
    await world.workspace()
    world.router.decide(begin('job'), {'action': 'fail', 'reason': 'no server'})
    await world.reply(task_id, 'Once more.')
    rows = await decisions(world, task_id)
    assert rows[-2].verdict == f'render: {LACKING}'
    assert (await world.task(task_id)).state == 'failed'
