"""The orchestrator's state machine (docs/specs/orchestrator.md): one unit at a time (D1, R2), each a transaction, then
the jobs it publishes, then its events, then the message's acknowledgement; and from M3, after each message's unit, the
decisions due, each under the lock on its own (D12, D13, R30 to R35, R38).

The broker is behind `Publisher` and `Delivery`, the router's call behind `Call`, the workspace pin behind `Pin`, so the
tests run every unit with fakes and a stub `claude` (orchestrator A1 to A13). The code names no playbook, template or
result field (DESIGN.md principle 7): what a workflow needs comes from the playbooks' front matter.
"""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import Awaitable
from collections.abc import Callable
from collections.abc import Mapping
from collections.abc import Sequence
from dataclasses import dataclass
from dataclasses import field
from datetime import UTC
from datetime import datetime
from datetime import timedelta
from typing import Any
from typing import Protocol
from uuid import UUID
from uuid import uuid4

from pydantic import BaseModel
from pydantic import TypeAdapter
from pydantic import ValidationError

from shibui_runtime.factory import contracts as c
from shibui_runtime.factory.orchestrator.questions import approve_line
from shibui_runtime.factory.orchestrator.questions import broke_twice_question
from shibui_runtime.factory.orchestrator.questions import decision_failed_question
from shibui_runtime.factory.orchestrator.questions import first_job_question
from shibui_runtime.factory.orchestrator.questions import invalid_spec_question
from shibui_runtime.factory.orchestrator.questions import pin_question
from shibui_runtime.factory.orchestrator.questions import started_twice_question
from shibui_runtime.factory.orchestrator.questions import user_words
from shibui_runtime.factory.orchestrator.workspace import PinError
from shibui_runtime.factory.playbooks import Playbook
from shibui_runtime.factory.playbooks import RenderedJob
from shibui_runtime.factory.playbooks import RenderError
from shibui_runtime.factory.playbooks import Template
from shibui_runtime.factory.playbooks import render_job
from shibui_runtime.factory.playbooks import validation_errors
from shibui_runtime.factory.playbooks.render import short
from shibui_runtime.factory.router.attempt import Attempt
from shibui_runtime.factory.router.attempt import Call
from shibui_runtime.factory.router.attempt import Check
from shibui_runtime.factory.router.attempt import make_attempt
from shibui_runtime.factory.router.call import MODEL
from shibui_runtime.factory.router.decision import Decision
from shibui_runtime.factory.router.guards import OK
from shibui_runtime.factory.router.guards import JobFact
from shibui_runtime.factory.router.guards import Verdict
from shibui_runtime.factory.router.guards import check_approval
from shibui_runtime.factory.router.guards import check_limit
from shibui_runtime.factory.router.guards import check_mr
from shibui_runtime.factory.router.guards import check_template
from shibui_runtime.factory.router.guards import mr_verdict
from shibui_runtime.factory.router.guards import newest_of
from shibui_runtime.factory.router.input import build_input
from shibui_runtime.factory.router.input import frame_version
from shibui_runtime.factory.router.input import stint_jobs
from shibui_runtime.factory.router.input import with_broken
from shibui_runtime.factory.store import DecisionRow
from shibui_runtime.factory.store import Effect
from shibui_runtime.factory.store import JobRow
from shibui_runtime.factory.store import MessageRow
from shibui_runtime.factory.store import ReceivedRow
from shibui_runtime.factory.store import Store
from shibui_runtime.factory.store import TaskRow
from shibui_runtime.factory.store import Trigger
from shibui_runtime.factory.store import Tx
from shibui_runtime.factory.store import busy
from shibui_runtime.factory.store import newest_question
from shibui_runtime.factory.store.base import scrub

log = logging.getLogger(__name__)

LEASE_HEARTBEATS = 5  # D5: the lease is 5 × heartbeat_s (contracts R13: at least three)
DB_RETRY_S = 5.0  # D9: a database failure requeues the message after 5 seconds
RETRIED = ('fresh', 'resume')  # R29: the retries a template may declare (playbooks D4)

COMMANDS: TypeAdapter[Any] = TypeAdapter(c.Command)
RESULTS: TypeAdapter[Any] = TypeAdapter(c.ResultMessage)

Pin = Callable[[], Awaitable[str]]  # R39: shibuihq's master, or PinError


def utcnow() -> datetime:
    return datetime.now(UTC)


class Publisher(Protocol):
    @property
    def connected(self) -> bool:
        """Whether the broker connection is up (R19a)."""
        ...

    async def publish_job(self, job: c.ClaudeJob) -> None:
        """R20: persistent, to `factory.jobs.<pool>`, waiting for the confirm; raises without it."""
        ...

    async def publish_event(self, event: BaseModel, routing_key: str) -> None:
        """R22: transient, without a confirm; never raises."""
        ...


class Delivery(Protocol):
    body: bytes

    async def ack(self) -> None: ...

    async def reject(self, requeue: bool) -> None: ...


@dataclass
class Effects:
    """What a unit does after its commit: the jobs it publishes, then its events (R2)."""

    jobs: list[c.ClaudeJob] = field(default_factory=list)
    events: list[tuple[BaseModel, str]] = field(default_factory=list)


@dataclass(frozen=True)
class Pinned:
    """R39: the pin made before a unit's transaction: the commit, or the error; and how long it held the lock."""

    commit: str | None
    error: str | None
    held: timedelta


Work = Callable[[Tx, Effects], Awaitable[None]]


class Orchestrator:
    def __init__(
        self,
        store: Store,
        publisher: Publisher,
        *,
        playbooks: Mapping[str, Playbook],
        call: Call,
        claude_version: str = 'unknown',
        linear_keys: Sequence[str] = ('GAM',),
        workspace_rules: str | None = None,
        pin: Pin | None = None,
        now: Callable[[], datetime] = utcnow,
        db_retry_s: float = DB_RETRY_S,
        is_db_failure: Callable[[BaseException], bool] | None = None,
    ) -> None:
        if workspace_rules is not None and pin is None:
            raise ValueError('FACTORY_WORKSPACE_RULES needs a pin (R39)')
        self.store = store
        self.publisher = publisher
        self.playbooks = dict(playbooks)
        self.call = call
        self.claude_version = claude_version
        self.frame_version = frame_version()
        self.linear_keys = tuple(linear_keys)
        self.workspace_rules = workspace_rules
        self.pin = pin
        self.now = now
        self.db_retry_s = db_retry_s
        self.is_db_failure = is_db_failure or default_db_failure
        self.lock = asyncio.Lock()
        # R19a: the outages counted, and the last one a committed fresh lease covered; they differ while the sweep is off
        self._outages = 1  # the start counts as one (R1, D8)
        self._leased = 0

    # --- the sweep's switch (R19a) ---

    @property
    def needs_fresh_lease(self) -> bool:
        return self._outages != self._leased

    def outage(self, what: str) -> None:
        """The broker connection was lost, or a unit hit a database failure: no sweep until a fresh lease."""
        if not self.needs_fresh_lease:
            log.warning('%s: the sweep stops until every running job has a fresh lease', what)
        self._outages += 1

    # --- units ---

    async def _unit(self, work: Work) -> Effects:
        effects = Effects()
        outages = self._outages
        fresh = self.needs_fresh_lease
        async with self.store.transaction() as tx:
            if fresh:
                await self._fresh_lease(tx)  # D8, R19a: a message's unit gives the fresh lease first
            await work(tx, effects)
        if fresh:
            self._leased = outages
            log.info('every running job has a fresh lease')
        return effects

    async def _after(self, effects: Effects) -> None:
        """R2, R20, R22: the unit's jobs, then its events."""
        for job in effects.jobs:
            await self._publish_job(job)
        for event, key in effects.events:
            await self.publisher.publish_event(event, key)

    async def _publish_job(self, job: c.ClaudeJob) -> None:
        try:
            await self.publisher.publish_job(job)
        except Exception as e:
            log.warning('job %s not confirmed, it goes out in the next sweep: %r', job.job_id, e)  # D7
            return
        try:
            async with self.store.transaction() as tx:
                await tx.update_job(job.job_id, published_at=self.now())
        except Exception as e:
            # the job is out; unrecorded, it goes out again and contracts R15 catches the second run (D7)
            log.error('recording the publish of job %s failed: %r', job.job_id, e)
            if self.is_db_failure(e):
                self.outage('the database failed')

    async def publish_unpublished(self) -> None:
        """R21: the queued jobs not yet published, oldest first; R21a: a stored spec that no longer validates fails its
        job, and the others go out."""
        async with self.store.transaction() as tx:
            rows = await tx.unpublished_jobs()
        for row in rows:
            try:
                spec = c.ClaudeJob.model_validate(row.spec)
            except ValidationError as e:
                error = validation_errors(e)
                log.error('job %s: its stored spec no longer validates, it fails: %s', row.id, error)
                await self._fail_invalid(row, error)
                continue
            await self._publish_job(spec)

    async def _fail_invalid(self, job: JobRow, error: str) -> None:
        """R21a, as one unit: the job `failed` (`invalid_spec`), and a `running` task waits with R21a's question."""

        async def work(tx: Tx, fx: Effects) -> None:
            await tx.update_job(
                job.id, state='failed', ended_at=self.now(), failure_reason='invalid_spec', failure_detail=error
            )
            await self._job_status(tx, fx, job, 'failed')
            task = await tx.get_task(job.task_id)
            if task is not None and task.state == 'running':
                await self._ask(tx, fx, task, invalid_spec_question(job, error))

        await self._after(await self._unit(work))

    async def start(self) -> None:
        """R1, after the migrations and the declarations: the fresh lease, then the unpublished jobs. The decisions due
        follow once the consumers run (`take_due`, R38)."""
        async with self.lock:
            await self._unit(_nothing)
            await self.publish_unpublished()

    async def tick(self) -> None:
        """Every FACTORY_SWEEP_S seconds: the sweep (R19), or while it is off, the fresh lease that brings it back
        (R19a), which needs the broker up; then the decisions due (R38), each under the lock on its own."""
        async with self.lock:
            if not self.publisher.connected:
                return
            try:
                if self.needs_fresh_lease:
                    await self._unit(_nothing)
                    return
                effects = await self._unit(self._sweep)
                await self._after(effects)
                await self.publish_unpublished()
            except Exception as e:
                if self.is_db_failure(e):
                    log.error('the sweep hit a database failure: %r', e)
                    self.outage('the database failed')
                else:
                    log.exception('the sweep failed')
                return
        await self.take_due()

    async def take_due(self) -> None:
        """R38: every task with a decision due, oldest first, each under the lock on its own, so that a message
        waiting meanwhile goes in between; each only if it is still due when its turn comes."""
        try:
            async with self.store.transaction() as tx:
                due = await tx.due_tasks()
        except Exception as e:
            log.error('reading the decisions due failed: %r', e)
            if self.is_db_failure(e):
                self.outage('the database failed')
            return
        for task in due:
            async with self.lock:
                if self.needs_fresh_lease or not self.publisher.connected:
                    return  # R19a: the sweep is off; the decisions due wait for it
                await self._decide_safely(task.id)

    async def handle(self, queue: str, delivery: Delivery) -> None:
        """One command or result message, as one unit (R2 to R5); then the decisions due, as R38 takes them (R30)."""
        async with self.lock:
            adapter = COMMANDS if queue == c.COMMANDS_QUEUE else RESULTS
            try:
                message = adapter.validate_json(delivery.body)
            except ValidationError as e:
                log.error('%s: a message that does not validate is dead-lettered: %s', queue, e)  # R3
                await _reject(delivery, requeue=False)
                return
            try:
                pinned = await self._pin_first(queue, message)
                effects = await self._unit(lambda tx, fx: self._apply(queue, message, delivery.body, tx, fx, pinned))
            except Exception as e:
                if self.is_db_failure(e):
                    log.error('%s: a database failure, requeued in %.0f s: %r', queue, self.db_retry_s, e)  # D9
                    self.outage('the database failed')
                    await asyncio.sleep(self.db_retry_s)
                    await _reject(delivery, requeue=True)
                else:
                    log.exception('%s: the message failed and is dead-lettered', queue)  # R5
                    await _reject(delivery, requeue=False)
                return
            await self._after(effects)
            try:
                await delivery.ack()
            except Exception as e:  # redelivered, then recognised by its ID (R4)
                log.warning('the acknowledgement failed: %r', e)
        await self.take_due()

    # --- every message (R4, R6) ---

    async def _apply(self, queue: str, message: Any, body: bytes, tx: Tx, fx: Effects, pinned: Pinned | None) -> None:
        is_command = queue == c.COMMANDS_QUEUE
        message_id: UUID = message.command_id if is_command else message.message_id
        row = ReceivedRow(
            id=message_id,
            queue=queue,
            type=message.type,
            task_id=message.task_id,
            job_id=None if is_command else message.job_id,
            attempt=None if is_command else message.attempt,
            body=json.loads(body),
            received_at=self.now(),
        )
        if not await tx.insert_received(row):  # R4, contracts R10: a repeat by its ID changes nothing
            log.info('%s %s is a repeat: no change', message.type, message_id)
            return
        if is_command:
            effect = await self._command(tx, fx, message, pinned)
        else:
            effect = await self._result(tx, fx, message)
        if effect != 'applied':
            await tx.set_received_effect(message_id, effect)
        level = logging.INFO if effect in ('applied', 'after_end') else logging.WARNING
        log.log(level, '%s %s of task %s: %s', message.type, message_id, message.task_id, effect)

    # --- events (R22) ---

    async def _job_status(self, tx: Tx, fx: Effects, job: JobRow, state: c.JobState) -> None:
        event = c.JobStatus(
            task_id=job.task_id,
            seq=await tx.next_status_seq(job.task_id),
            sent_at=self.now(),
            job_id=job.id,
            attempt=job.attempt,
            state=state,
            template=job.template,
        )
        fx.events.append((event, c.task_status_key(job.task_id)))

    async def _task_status(self, tx: Tx, fx: Effects, task: TaskRow) -> None:
        event = c.TaskStatus(
            task_id=task.id,
            seq=await tx.next_status_seq(task.id),
            sent_at=self.now(),
            state=task.state,
            phase=task.phase,
            question=task.question,
        )
        fx.events.append((event, c.task_status_key(task.id)))

    async def _set_task(self, tx: Tx, fx: Effects, task: TaskRow, **fields: Any) -> TaskRow:
        """Changes the task; a change of its state, phase or question is a TaskStatus (R22)."""
        now = self.now()
        await tx.update_task(task.id, updated_at=now, **fields)
        new = task.model_copy(update=scrub({**fields, 'updated_at': now}))  # store R12a: the text as written
        if (new.state, new.phase, new.question) != (task.state, task.phase, task.question):
            await self._task_status(tx, fx, new)
        return new

    async def _end_task(self, tx: Tx, fx: Effects, task: TaskRow, state: c.TaskState) -> TaskRow:
        return await self._set_task(
            tx, fx, task, state=state, question=None, ended_at=self.now(), decision_due_at=None, decision_trigger=None
        )

    async def _ask(
        self,
        tx: Tx,
        fx: Effects,
        task: TaskRow,
        question: str,
        approves: UUID | None = None,
        at_limit: bool = False,
    ) -> tuple[TaskRow, MessageRow]:
        """The task waits for Christian: the question as a message (R9: every question a task waits on), flagged when
        the router asked it at a limit (R34, R41), and on the task; a decision due is cleared."""
        message = MessageRow(
            id=uuid4(),
            task_id=task.id,
            kind='question',
            text=question,
            source='factory',
            created_at=self.now(),
            approves_job_id=approves,
            at_limit=at_limit,
        )
        await tx.insert_message(message)
        new = await self._set_task(
            tx, fx, task, state='waiting', question=question, ended_at=None, decision_due_at=None, decision_trigger=None
        )
        return new, message

    async def _mark_due(self, tx: Tx, fx: Effects, task: TaskRow, trigger: Trigger, **task_fields: Any) -> TaskRow:
        """R30: the decision due, marked in the change's own transaction; the task `running`, its question cleared;
        with `task_fields`, a new stint's start too (R8, R41)."""
        new = await self._set_task(
            tx,
            fx,
            task,
            state='running',
            question=None,
            ended_at=None,
            decision_due_at=self.now(),
            decision_trigger=trigger.model_dump(),  # store R26: as JSON
            **task_fields,
        )
        return new

    # --- the playbooks (principle 7: what a workflow needs comes from their front matter) ---

    def _template(self, task: TaskRow, job: JobRow) -> Template | None:
        playbook = self.playbooks.get(task.playbook)
        return playbook.templates.get(job.template or '') if playbook is not None else None

    async def _insert_rendered(self, tx: Tx, task: TaskRow, rendered: RenderedJob) -> JobRow:
        spec = rendered.spec
        row = JobRow(
            id=spec.job_id,
            task_id=task.id,
            kind=spec.kind,
            template=rendered.template,
            state='queued',
            attempt=spec.attempt,
            spec=spec.model_dump(mode='json'),
            session_id=rendered.session_id,
            resumes_job_id=rendered.resumes_job_id,
            params=rendered.params,
            created_at=self.now(),
        )
        await tx.insert_job(row)
        return row

    async def _start_rendered(
        self, tx: Tx, fx: Effects, task: TaskRow, rendered: RenderedJob, **task_fields: Any
    ) -> tuple[TaskRow, JobRow]:
        """R7, R34: the job `queued`, the task `running` with the template's phase (playbooks R10) and no question;
        the job published after the commit (R20)."""
        job = await self._insert_rendered(tx, task, rendered)
        task = await self._set_task(
            tx, fx, task, state='running', phase=rendered.phase, question=None, ended_at=None, **task_fields
        )
        await self._job_status(tx, fx, job, 'queued')
        fx.jobs.append(rendered.spec)
        return task, job

    # --- commands (R7 to R10a) ---

    async def _command(self, tx: Tx, fx: Effects, command: Any, pinned: Pinned | None) -> Effect:
        task = await tx.get_task(command.task_id)  # R10a: the task as it is now
        if task is None:
            return 'unknown'  # R6
        if isinstance(command, c.TaskCreated):
            return await self._task_created(tx, fx, task, pinned)
        if isinstance(command, c.UserMessage):
            return await self._reply(tx, fx, task, command, pinned)
        if isinstance(command, c.Approval):
            return await self._approval(tx, fx, task, command)
        assert isinstance(command, c.Cancel)
        if task.state == 'cancelled':
            return 'refused'  # R6a: only in `received`
        await self._end_task(tx, fx, task, 'cancelled')  # R10: its jobs stay as they are until their final messages
        return 'applied'

    async def _pin_first(self, queue: str, message: Any) -> Pinned | None:
        """R39, R8: the workspace pin, under the lock and before the unit's transaction, for a `task_created` of a new
        task and for a reply to a task whose pin failed; none when FACTORY_WORKSPACE_RULES is unset."""
        if self.workspace_rules is None or self.pin is None or queue != c.COMMANDS_QUEUE:
            return None
        if not isinstance(message, c.TaskCreated | c.UserMessage):
            return None
        async with self.store.transaction() as tx:
            if await tx.get_received(message.command_id) is not None:
                return None  # a repeat (R4)
            task = await tx.get_task(message.task_id)
            if task is None or task.workspace is not None or await tx.jobs_of_task(task.id):
                return None
            wanted = 'running' if isinstance(message, c.TaskCreated) else 'waiting'
            if task.state != wanted:
                return None
        started = self.now()
        try:
            commit, error = await self.pin(), None
        except PinError as e:
            commit, error = None, str(e)
        log.info('task %s: the workspace pin %s', short(message.task_id), commit or f'failed: {error}')
        return Pinned(commit, error, self.now() - started)

    async def _pin_into(self, tx: Tx, fx: Effects, task: TaskRow, pinned: Pinned) -> TaskRow | None:
        """R39: the pin's hold extends the leases; the task stores the commit and the path, or waits with the
        question. Returns the pinned task, or None when it waits."""
        await self._extend(tx, pinned.held)
        if pinned.commit is None:
            await self._ask(tx, fx, task, pin_question(pinned.error or 'unknown'))
            return None
        workspace = c.Workspace(commit=pinned.commit, path=self.workspace_rules or '').model_dump(mode='json')
        await tx.update_task(task.id, workspace=workspace, updated_at=self.now())
        return task.model_copy(update={'workspace': workspace})

    def _needs_pin(self, task: TaskRow) -> bool:
        return self.workspace_rules is not None and task.workspace is None

    async def _task_created(self, tx: Tx, fx: Effects, task: TaskRow, pinned: Pinned | None) -> Effect:
        """R7: the pin first when FACTORY_WORKSPACE_RULES is set, then the playbook's first template, rendered with
        no decision."""
        messages = await tx.messages_of_task(task.id)
        prompt_message = next((m for m in messages if m.kind == 'prompt'), None)
        if await tx.jobs_of_task(task.id) or task.state != 'running':
            if prompt_message is not None:
                await tx.update_message(prompt_message.id, refused=True)  # R6a
            return 'refused'
        if self._needs_pin(task):
            assert pinned is not None  # R39: `_pin_first` pinned for this task, under the same lock
            pinned_task = await self._pin_into(tx, fx, task, pinned)
            if pinned_task is None:
                return 'applied'
            task = pinned_task
        job = await self._first_job(tx, fx, task, messages)
        if job is not None and prompt_message is not None:
            await tx.update_message(prompt_message.id, job_id=job.id)
        return 'applied'

    async def _first_job(self, tx: Tx, fx: Effects, task: TaskRow, messages: list[MessageRow]) -> JobRow | None:
        """R7: the first template of the task's playbook (playbooks R7 to R9; R4 for a `task_template` playbook); a
        job that doesn't render or validate puts the task into waiting with R7's question.

        It renders from the task's prompt alone, as at the task's creation: before its first job, a task's other
        messages are the workspace pin's questions and the replies that pin again (R8, D29), not the task's own, and a
        template that takes the newest message would answer "try again"."""
        playbook = self.playbooks.get(task.playbook)
        prompt_only = [m for m in messages if m.kind == 'prompt']
        try:
            if playbook is None:
                raise RenderError(f'playbook {task.playbook} is not loaded')
            rendered = render_job(
                playbook, playbook.front.first, task=task, messages=prompt_only, jobs=[], created_at=self.now()
            )
        except RenderError as e:
            await self._ask(tx, fx, task, first_job_question(task.playbook, str(e)))
            return None
        _, job = await self._start_rendered(tx, fx, task, rendered)
        return job

    async def _reply(self, tx: Tx, fx: Effects, task: TaskRow, command: c.UserMessage, pinned: Pinned | None) -> Effect:
        """R8: a reply is the trigger of a decision, and a new stint's start to a task that ended or waits on a
        question asked at a limit (R41); to a task whose pin failed, the pin again and the first job, and no stint."""
        message = await tx.get_message(command.user_message_id)
        if message is None or message.task_id != task.id:
            return 'unknown'
        jobs = await tx.jobs_of_task(task.id)
        if pinned is not None and self._needs_pin(task) and not jobs and task.state == 'waiting':
            await tx.update_message(message.id, taken_at=self.now())
            pinned_task = await self._pin_into(tx, fx, task, pinned)
            if pinned_task is not None:
                job = await self._first_job(tx, fx, pinned_task, await tx.messages_of_task(task.id))
                if job is not None:
                    await tx.update_message(message.id, job_id=job.id)
            return 'applied'
        if task.state not in ('done', 'failed', 'waiting') or busy(jobs) or task.decision_due_at is not None:
            await tx.update_message(message.id, refused=True)  # R6a
            return 'refused'
        now = self.now()
        await tx.update_message(message.id, taken_at=now)  # store R19
        trigger = Trigger(kind='reply', received_id=command.command_id, message_id=message.id)
        stint: dict[str, Any] = {}
        if await self._starts_stint(tx, task):
            stint = {'stint_started_at': now, 'stint_base_cost_usd': task.cost_usd}  # R41, store R24
        await self._mark_due(tx, fx, task, trigger, **stint)
        return 'applied'

    @staticmethod
    async def _starts_stint(tx: Tx, task: TaskRow) -> bool:
        """R8, R41: a reply to a task that is `done` or `failed`, or whose newest question has `at_limit`."""
        if task.state in ('done', 'failed'):
            return True
        question = newest_question(await tx.messages_of_task(task.id))
        return question is not None and question.at_limit

    async def _approval(self, tx: Tx, fx: Effects, task: TaskRow, command: c.Approval) -> Effect:
        """R9 (D15): an approval or a rejection of a waiting task whose newest question names a job is the trigger of
        a decision, and approves (or rejects) that job; any other is refused."""
        message = await tx.get_message(command.user_message_id)
        if message is None or message.task_id != task.id:
            return 'unknown'
        busy_now = busy(await tx.jobs_of_task(task.id))
        question = newest_question(await tx.messages_of_task(task.id))
        names = question.approves_job_id if question is not None else None
        if task.state != 'waiting' or busy_now or task.decision_due_at is not None or names is None:
            await tx.update_message(message.id, refused=True)  # R6a
            return 'refused'
        await tx.update_message(message.id, approves_job_id=names, taken_at=self.now())  # store R19
        trigger = Trigger(
            kind='rejection' if message.approved is False else 'approval',
            received_id=command.command_id,
            message_id=message.id,
        )
        await self._mark_due(tx, fx, task, trigger)
        return 'applied'

    # --- results (R11 to R18) ---

    async def _result(self, tx: Tx, fx: Effects, message: Any) -> Effect:
        job = await tx.get_job(message.job_id)
        if job is None or job.task_id != message.task_id:
            return 'unknown'  # R6
        if message.attempt != job.attempt:
            return 'stale_attempt'  # R11, contracts R14
        if isinstance(message, c.JobStarted):
            return await self._started(tx, fx, job, message)
        if isinstance(message, c.JobHeartbeat):
            if job.state != 'running':
                return 'after_end'  # contracts R12
            assert job.heartbeat_s is not None
            now = self.now()
            await tx.update_job(job.id, lease_until=self._lease(now, job.heartbeat_s), last_heartbeat_at=now)
            return 'applied'
        return await self._final(tx, fx, job, message)

    @staticmethod
    def _lease(now: datetime, heartbeat_s: int) -> datetime:
        return now + timedelta(seconds=LEASE_HEARTBEATS * heartbeat_s)

    async def _started(self, tx: Tx, fx: Effects, job: JobRow, message: c.JobStarted) -> Effect:
        task = await tx.get_task(job.task_id)
        assert task is not None
        if job.started_at is None:
            if job.state != 'queued':
                return 'after_end'  # R12: it came late
            now = self.now()
            await tx.update_job(
                job.id,
                state='running',
                worker=message.worker,
                claude_version=message.claude_version,
                heartbeat_s=message.heartbeat_s,
                started_at=now,
                lease_until=self._lease(now, message.heartbeat_s),
            )
            await self._job_status(tx, fx, job, 'running')
            if task.state == 'cancelled':
                # R12, D17: the cancel again, which the job's worker, bound since before `started`, takes
                await self._task_status(tx, fx, task)
            return 'applied'
        # R13, contracts R15: a second `started` of this attempt; an ended task is left as it is (D32)
        log.error('job %s attempt %d was started twice: %s and %s', job.id, job.attempt, job.worker, message.worker)
        await tx.update_job(job.id, second_worker=message.worker)
        if task.state in ('running', 'waiting'):
            await self._ask(tx, fx, task, started_twice_question(job, message.worker))  # clears a decision due too
        return 'applied'

    async def _final(self, tx: Tx, fx: Effects, job: JobRow, message: c.JobFinished | c.JobFailed) -> Effect:
        task = await tx.get_task(job.task_id)
        assert task is not None
        if job.state in ('queued', 'running', 'lost'):  # R15, R16 (D5: a lost job's late result is taken)
            return await self._ended(tx, fx, task, job, message)
        return 'after_end'  # R17: the job has ended; its cost goes unrecorded

    async def _ended(
        self, tx: Tx, fx: Effects, task: TaskRow, job: JobRow, message: c.JobFinished | c.JobFailed
    ) -> Effect:
        """R15, R16: the job's end, with its own cost from its stream (R18, D30); the task's spec from a
        `spec_field` unless a newer job of the task gave one already (playbooks D5, R10: the newest value, so a lost
        job's late result never puts back an older spec); a decision due when the job is the task's newest and the task
        is running, or waiting for another reason than this job's second `started` (R13)."""
        now = self.now()
        if isinstance(message, c.JobFinished):
            state: c.JobState = 'finished'
            fields: dict[str, Any] = {
                'result': message.result,
                'reported_session_id': message.session_id,
                'num_turns': message.num_turns,
                'duration_s': message.duration_s,
                'warnings': list(message.warnings),
            }
        else:
            state = 'failed'
            fields = {
                'failure_reason': message.reason,
                'failure_detail': message.detail,
                'reported_session_id': message.session_id,
            }
        if message.cost_usd is not None:
            fields['session_cost_usd'] = message.cost_usd  # R18: the session's running total
        if message.own_cost_usd is not None:  # R18: an older worker's message without it records no cost
            fields['cost_usd'] = message.own_cost_usd
        jobs = await tx.jobs_of_task(task.id)  # read for their order and the newer jobs, which the update doesn't write
        await tx.update_job(job.id, state=state, ended_at=now, artifact_keys=list(message.artifact_keys), **fields)
        await self._job_status(tx, fx, job, state)
        newest = jobs[-1].id == job.id
        task = await self._add_cost(tx, task, message.own_cost_usd)  # R18; a cost alone is a change too (store R6)
        template = self._template(task, job)
        newer = jobs[[j.id for j in jobs].index(job.id) + 1 :]
        if isinstance(message, c.JobFinished) and template is not None and not self._gave_spec(task, newer):
            spec = template.spec_of(message.result)
            if spec is not None:
                task = await self._set_task(tx, fx, task, spec=spec)  # R15, playbooks R10
        if newest and (task.state == 'running' or (task.state == 'waiting' and job.second_worker is None)):
            trigger = Trigger(kind='result', received_id=message.message_id, job_id=job.id, attempt=job.attempt)
            await self._mark_due(tx, fx, task, trigger)
        return 'applied'

    def _gave_spec(self, task: TaskRow, jobs: Sequence[JobRow]) -> bool:
        """playbooks D5: whether one of these jobs finished with a value of its template's `spec_field`."""
        for job in jobs:
            template = self._template(task, job)
            if job.state == 'finished' and template is not None and template.spec_of(job.result) is not None:
                return True
        return False

    # --- the sweep and the fresh lease (R19, R19a, R29, D8) ---

    async def _sweep(self, tx: Tx, fx: Effects) -> None:
        now = self.now()
        for job in await tx.expired_jobs(now):  # R19
            log.warning('job %s lost: its lease ran out at %s', job.id, job.lease_until)
            await tx.update_job(job.id, state='lost', ended_at=now)
            await self._job_status(tx, fx, job, 'lost')
            task = await tx.get_task(job.task_id)
            assert task is not None
            if task.state in ('cancelled', 'waiting'):
                continue
            template = self._template(task, job)
            retry = template.front.retry if template is not None else 'none'
            if job.attempt == 1 and retry in RETRIED:
                await self._retry(tx, fx, job, retry)
            else:
                trigger = Trigger(kind='lost', job_id=job.id, attempt=job.attempt)
                await self._mark_due(tx, fx, task, trigger)  # taken after the sweep (R38)

    async def _retry(self, tx: Tx, fx: Effects, job: JobRow, mode: str) -> None:
        """R29: attempt 2 of the same job, a new session (`fresh`) or a resume of the session attempt 1 wrote to."""
        now = self.now()
        if mode == 'fresh':
            session = c.SessionSpec(mode='new', session_id=uuid4())
        else:
            assert job.session_id is not None
            session = c.SessionSpec(mode='resume', source_session_id=job.session_id)
        spec = c.ClaudeJob.model_validate(
            {**job.spec, 'attempt': 2, 'created_at': now, 'session': session.model_dump(mode='json')}
        )
        retried = {
            'attempt': 2,
            'state': 'queued',
            'spec': spec.model_dump(mode='json'),
            'session_id': session.session_id or session.source_session_id,
            'published_at': None,
            'started_at': None,
            'ended_at': None,
            'lease_until': None,
            'last_heartbeat_at': None,
            'worker': None,
            'second_worker': None,
        }
        await tx.update_job(job.id, **retried)
        log.warning('job %s retried as attempt 2 (%s)', job.id, mode)
        await self._job_status(tx, fx, job.model_copy(update=retried), 'queued')
        fx.jobs.append(spec)

    async def _fresh_lease(self, tx: Tx) -> None:
        """D8, R1, R19a: every running job's lease from now."""
        now = self.now()
        for job in await tx.running_jobs():
            assert job.heartbeat_s is not None
            await tx.update_job(job.id, lease_until=self._lease(now, job.heartbeat_s))

    async def _extend(self, tx: Tx, held: timedelta) -> None:
        """D13, R30, R39: a decision or a pin held the lock, and no heartbeat could be taken meanwhile: every running
        job's lease moves by that time."""
        if held <= timedelta(0):
            return
        for job in await tx.running_jobs():
            if job.lease_until is not None:
                await tx.update_job(job.id, lease_until=job.lease_until + held)

    # --- a decision, step by step (R30 to R35, R38) ---

    async def _decide_safely(self, task_id: UUID) -> None:
        """R30: a database failure leaves the decision due set and counts as an outage (R19a), and R38 takes it up
        again; any other error puts the task into waiting with R30's question, its decision due cleared."""
        started = self.now()
        try:
            await self._decide(task_id, started)
        except Exception as e:
            if self.is_db_failure(e):
                log.error('task %s: the decision hit a database failure, it stays due: %r', short(task_id), e)
                self.outage('the database failed')
                return
            log.exception('task %s: the decision failed', short(task_id))
            try:
                await self._decision_failed(task_id, f'{type(e).__name__}: {e}', started)
            except Exception as e2:
                log.error('task %s: recording the failed decision failed: %r', short(task_id), e2)
                if self.is_db_failure(e2):
                    self.outage('the database failed')

    async def _decision_failed(self, task_id: UUID, error: str, started: datetime) -> None:
        fx = Effects()
        async with self.store.transaction() as tx:
            task = await tx.get_task(task_id)
            if task is None or task.decision_due_at is None:
                return
            await self._extend(tx, self.now() - started)
            await self._ask(tx, fx, task, decision_failed_question(error))
        await self._after(fx)

    @staticmethod
    def _still_due(task: TaskRow | None, jobs: Sequence[JobRow]) -> bool:
        """R38: still `running` with its decision due, and no job queued or running."""
        if task is None or task.state != 'running' or task.decision_due_at is None:
            return False
        return not busy(jobs)

    async def _decide(self, task_id: UUID, started: datetime) -> None:
        async with self.store.transaction() as tx:
            task = await tx.get_task(task_id)
            jobs = await tx.jobs_of_task(task_id)
            messages = await tx.messages_of_task(task_id)
            decisions = await tx.decisions_of_task(task_id)
        if not self._still_due(task, jobs):
            log.info('task %s: no decision is due any more', short(task_id))
            return
        assert task is not None
        playbook = self.playbooks.get(task.playbook)
        if playbook is None:
            raise LookupError(f'playbook {task.playbook} is not loaded')
        trigger = task.decision_trigger
        assert trigger is not None  # R30: marked with the decision due
        mr = mr_verdict(playbook, jobs, self.linear_keys, task.linear_issue)  # R36: the task's own issue, linear R42
        full = build_input(
            playbook, task=task, jobs=jobs, messages=messages, decisions=decisions, trigger=trigger, mr_guard=mr
        )
        guards = self._guards(playbook, task, jobs, messages, mr, task.cost_usd)
        first = await make_attempt(full, self.call, MODEL, guards)
        if first.verdict.ok:
            await self._carry_out(task_id, playbook, trigger, first, 1, started)
            return
        await self._record_broken(task_id, playbook, trigger, first)  # R26: in a transaction of its own
        spent = task.cost_usd + (first.result.cost_usd or 0.0)
        second_full = with_broken(full, first.result.output, first.result.failure, first.verdict.text)
        guards = self._guards(playbook, task, jobs, messages, mr, spent)
        second = await make_attempt(second_full, self.call, MODEL, guards)
        if second.verdict.ok:
            await self._carry_out(task_id, playbook, trigger, second, 2, started)
            return
        await self._broke_twice(task_id, playbook, trigger, first, second, started)

    def _guards(
        self,
        playbook: Playbook,
        task: TaskRow,
        jobs: list[JobRow],
        messages: list[MessageRow],
        mr: Mapping[str, Any] | None,
        spent: float,
    ) -> list[Check]:
        """R33's guards 2 to 6, in order, for `make_attempt`. `spent` is the task's cost before the call, which the
        call's own adds to: guard 3 counts the stint's jobs and cost (R41), and a job renders with every job of the
        task and its budget from that cost (R33's `render`, R37)."""
        facts = [JobFact.of(j) for j in jobs]
        stint = stint_jobs(jobs, task.stint_started_at)

        def render(decision: Decision, cost: float) -> Verdict | RenderedJob:
            if decision.action != 'start_job':
                return OK
            try:
                return render_job(
                    playbook,
                    decision.template or '',
                    task=task.model_copy(update={'cost_usd': spent + cost}),
                    messages=messages,
                    jobs=jobs,
                    created_at=self.now(),
                    params=decision.params,
                    source_job=decision.source_job,
                    notes=decision.notes,
                )
            except RenderError as e:
                return Verdict('render', str(e))

        return [
            lambda decision, cost: check_template(decision, playbook, facts),
            lambda decision, cost: check_limit(decision, playbook, stint, spent + cost - task.stint_base_cost_usd),
            lambda decision, cost: check_approval(decision, playbook, jobs, messages),
            render,
            lambda decision, cost: check_mr(decision, mr),
        ]

    def _decision_row(
        self,
        task_id: UUID,
        playbook: Playbook,
        trigger: Trigger,
        attempt: Attempt,
        call: int,
        *,
        job_id: UUID | None = None,
        message_id: UUID | None = None,
    ) -> DecisionRow:
        """R26: the call's record."""
        output = attempt.result.output
        if output is not None and not isinstance(output, dict):
            output = {'structured_output': output}
        raw = output or {}
        action = attempt.decision.action if attempt.decision else raw.get('action')
        reason = attempt.decision.reason if attempt.decision else raw.get('reason')
        return DecisionRow(
            id=uuid4(),
            task_id=task_id,
            trigger=trigger,
            call=1 if call == 1 else 2,
            input=attempt.sent,
            playbook=playbook.name,
            playbook_version=playbook.version,
            frame_version=self.frame_version,
            model=MODEL,
            claude_version=self.claude_version,
            output=output,
            failure=attempt.result.failure,
            action=action if isinstance(action, str) else None,
            reason=reason if isinstance(reason, str) else None,
            verdict=attempt.verdict.text,
            job_id=job_id,
            message_id=message_id,
            cost_usd=attempt.result.cost_usd,
            duration_s=attempt.result.duration_s,
            created_at=self.now(),
        )

    async def _add_cost(self, tx: Tx, task: TaskRow, cost: float | None) -> TaskRow:
        """R18: a cost added to the task's: a job's own cost with its final message, a router call's when the call
        ends."""
        if not cost:
            return task
        now = self.now()
        await tx.update_task(task.id, cost_usd=task.cost_usd + cost, updated_at=now)
        return task.model_copy(update={'cost_usd': task.cost_usd + cost, 'updated_at': now})

    async def _record_broken(self, task_id: UUID, playbook: Playbook, trigger: Trigger, attempt: Attempt) -> None:
        async with self.store.transaction() as tx:
            task = await tx.get_task(task_id)
            assert task is not None
            await self._add_cost(tx, task, attempt.result.cost_usd)
            await tx.insert_decision(self._decision_row(task_id, playbook, trigger, attempt, 1))
        log.warning('task %s: the decision broke a guard: %s', short(task_id), attempt.verdict.text)

    async def _carry_out(
        self, task_id: UUID, playbook: Playbook, trigger: Trigger, attempt: Attempt, call: int, started: datetime
    ) -> None:
        """R34: an `ok` decision, applied in one transaction with its record; the decision due cleared; the leases
        extended by the time the decision held the lock (D13, R30)."""
        decision = attempt.decision
        assert decision is not None
        fx = Effects()
        async with self.store.transaction() as tx:
            task = await tx.get_task(task_id)
            assert task is not None
            await self._extend(tx, self.now() - started)
            task = await self._add_cost(tx, task, attempt.result.cost_usd)
            job_id = message_id = None
            cleared = {'decision_due_at': None, 'decision_trigger': None}
            if decision.action == 'start_job':
                assert attempt.rendered is not None
                task, job = await self._start_rendered(tx, fx, task, attempt.rendered, **cleared)
                job_id = job.id
                if trigger.message_id is not None:  # R34: a reply, an approval or a rejection records the job
                    await tx.update_message(trigger.message_id, job_id=job.id)  # store R8
            elif decision.action == 'ask_user':
                jobs = await tx.jobs_of_task(task_id)
                text, approves = self._question(decision, jobs, task)
                task, question = await self._ask(tx, fx, task, text, approves, decision.at_limit)  # R34
                message_id = question.id
            elif decision.action == 'complete':
                task = await self._end_task(tx, fx, task, 'done')
            else:
                task = await self._end_task(tx, fx, task, 'failed')
            row = self._decision_row(task_id, playbook, trigger, attempt, call, job_id=job_id, message_id=message_id)
            await tx.insert_decision(row)
        log.info('task %s: %s (%s)', short(task_id), decision.action, decision.reason)
        await self._after(fx)

    def _question(self, decision: Decision, jobs: Sequence[JobRow], task: TaskRow) -> tuple[str, UUID | None]:
        """R34's question: the router's, the newest job's `user_field` value (D23), and R34's last line when it asks
        for an approval."""
        parts = [(decision.question or '').strip()]
        if jobs:
            newest = jobs[-1]
            template = self._template(task, newest)
            name = template.front.user_field if template is not None else None
            if name is not None and newest.result is not None:
                words = user_words(newest.result.get(name))
                if words is not None:
                    parts.append(words)
        approved = next((j for j in jobs if j.id == decision.approve_job), None) if decision.approve_job else None
        if approved is not None:
            parts.append(approve_line(approved))
        return '\n\n'.join(p for p in parts if p), approved.id if approved is not None else None

    async def _broke_twice(
        self,
        task_id: UUID,
        playbook: Playbook,
        trigger: Trigger,
        first: Attempt,
        second: Attempt,
        started: datetime,
    ) -> None:
        """R35: the second broken call recorded, and the task waits with both verdicts; a second `approval:` verdict
        names the newest job of its rule's `after` to approve, when it has finished."""
        fx = Effects()
        async with self.store.transaction() as tx:
            task = await tx.get_task(task_id)
            assert task is not None
            await self._extend(tx, self.now() - started)
            task = await self._add_cost(tx, task, second.result.cost_usd)
            text = broke_twice_question(first.verdict.text, second.verdict.text)
            approves = None
            if second.verdict.guard == 'approval' and second.verdict.approval_after:
                jobs = await tx.jobs_of_task(task_id)
                newest = newest_of(jobs, second.verdict.approval_after)
                if newest is not None and newest.state == 'finished':
                    text = f'{text}\n\n{approve_line(newest)}'
                    approves = newest.id
            _, question = await self._ask(tx, fx, task, text, approves)
            await tx.insert_decision(self._decision_row(task_id, playbook, trigger, second, 2, message_id=question.id))
        log.warning('task %s: the decisions broke the guards twice, it waits', short(task_id))
        await self._after(fx)


async def _nothing(tx: Tx, fx: Effects) -> None:
    """The unit of a fresh lease alone (R1, R19a)."""


async def _reject(delivery: Delivery, *, requeue: bool) -> None:
    try:
        await delivery.reject(requeue=requeue)
    except Exception as e:  # the broker requeues an unacknowledged message by itself
        log.warning('the reject failed: %r', e)


def default_db_failure(error: BaseException) -> bool:
    from shibui_runtime.factory.store import is_db_failure

    return is_db_failure(error)
