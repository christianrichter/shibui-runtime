"""The minimal orchestrator's state machine (docs/specs/orchestrator.md): one unit at a time (D1, R2), each a
transaction, then the jobs it publishes, then its events, then the message's acknowledgement.

The broker is behind `Publisher` and `Delivery`, so the tests run every unit with fakes (orchestrator A1 to A5).
"""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import Awaitable
from collections.abc import Callable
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
from shibui_runtime.factory.store import ACTIVE_JOB_STATES
from shibui_runtime.factory.store import Effect
from shibui_runtime.factory.store import JobRow
from shibui_runtime.factory.store import MessageRow
from shibui_runtime.factory.store import ReceivedRow
from shibui_runtime.factory.store import Store
from shibui_runtime.factory.store import TaskRow
from shibui_runtime.factory.store import Tx
from shibui_runtime.factory.template import JobTemplate
from shibui_runtime.factory.template import render_job

log = logging.getLogger(__name__)

LEASE_HEARTBEATS = 5  # D5: the lease is 5 × heartbeat_s (contracts R13: at least three)
DB_RETRY_S = 5.0  # D9: a database failure requeues the message after 5 seconds

COMMANDS: TypeAdapter[Any] = TypeAdapter(c.Command)
RESULTS: TypeAdapter[Any] = TypeAdapter(c.ResultMessage)


def utcnow() -> datetime:
    return datetime.now(UTC)


def short(value: UUID) -> str:
    """store D2: clients show the first 8 hex digits."""
    return str(value)[:8]


def started_twice_question(job: JobRow, second_worker: str) -> str:
    """R13's question."""
    return (
        f'Job {short(job.id)} attempt {job.attempt} was started twice, by {job.worker} and {second_worker}, and both '
        "runs write its session. Once both have ended, reply to resume the task's latest session, or cancel the task. "
        f'A run that ends without a final message is counted as ended at least {LEASE_HEARTBEATS} × '
        f'{job.heartbeat_s} s after the last message of that attempt (later after an orchestrator restart or outage); '
        "`docker ps` shows whether it still runs (a worker's name is its container's ID)."
    )


def both_ended_question(job: JobRow) -> str:
    """R17's question."""
    return (
        f"Both runs of job {short(job.id)} have ended. Reply to resume the task's latest session, or cancel the task."
    )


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


Work = Callable[[Tx, Effects], Awaitable[None]]


class Orchestrator:
    def __init__(
        self,
        store: Store,
        publisher: Publisher,
        *,
        now: Callable[[], datetime] = utcnow,
        db_retry_s: float = DB_RETRY_S,
        is_db_failure: Callable[[BaseException], bool] | None = None,
    ) -> None:
        self.store = store
        self.publisher = publisher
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
        """R21: the queued jobs not yet published, oldest first."""
        async with self.store.transaction() as tx:
            rows = await tx.unpublished_jobs()
        for row in rows:
            await self._publish_job(c.ClaudeJob.model_validate(row.spec))

    async def start(self) -> None:
        """R1, after the migrations and the declarations: the fresh lease, then the unpublished jobs."""
        async with self.lock:
            await self._unit(_nothing)
            await self.publish_unpublished()

    async def tick(self) -> None:
        """Every FACTORY_SWEEP_S seconds: the sweep (R19), or while it is off, the fresh lease that brings it back
        (R19a), which needs the broker up."""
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

    async def handle(self, queue: str, delivery: Delivery) -> None:
        """One command or result message, as one unit (R2 to R5)."""
        async with self.lock:
            adapter = COMMANDS if queue == c.COMMANDS_QUEUE else RESULTS
            try:
                message = adapter.validate_json(delivery.body)
            except ValidationError as e:
                log.error('%s: a message that does not validate is dead-lettered: %s', queue, e)  # R3
                await _reject(delivery, requeue=False)
                return
            try:
                effects = await self._unit(lambda tx, fx: self._apply(queue, message, delivery.body, tx, fx))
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

    # --- every message (R4, R6) ---

    async def _apply(self, queue: str, message: Any, body: bytes, tx: Tx, fx: Effects) -> None:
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
        if not await tx.insert_received(row):
            log.info('%s %s is a repeat: no change', message.type, message_id)
            return
        effect = await (self._command(tx, fx, message) if is_command else self._result(tx, fx, message))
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

    async def _set_task(self, tx: Tx, fx: Effects, task: TaskRow, **fields: Any) -> TaskRow:
        """Changes the task; a change of its state or question is a TaskStatus."""
        now = self.now()
        await tx.update_task(task.id, updated_at=now, **fields)
        new = task.model_copy(update=fields)
        if new.state != task.state or new.question != task.question:
            event = c.TaskStatus(
                task_id=task.id,
                seq=await tx.next_status_seq(task.id),
                sent_at=now,
                state=new.state,
                phase=new.phase,
                question=new.question,
            )
            fx.events.append((event, c.task_status_key(task.id)))
        return new

    async def _end_task(self, tx: Tx, fx: Effects, task: TaskRow, state: c.TaskState) -> TaskRow:
        return await self._set_task(tx, fx, task, state=state, question=None, ended_at=self.now())

    async def _ask(self, tx: Tx, fx: Effects, task: TaskRow, question: str) -> None:
        """The task waits for Christian: the question as a message, and on the task (D6)."""
        await tx.insert_message(
            MessageRow(
                id=uuid4(), task_id=task.id, kind='question', text=question, source='factory', created_at=self.now()
            )
        )
        await self._set_task(tx, fx, task, state='waiting', question=question, ended_at=None)

    # --- commands (R7 to R10a) ---

    async def _command(self, tx: Tx, fx: Effects, command: Any) -> Effect:
        task = await tx.get_task(command.task_id)  # R10a: the task as it is now
        if task is None:
            return 'unknown'  # R6
        if isinstance(command, c.TaskCreated):
            return await self._task_created(tx, fx, task)
        if isinstance(command, c.UserMessage):
            return await self._reply(tx, fx, task, command.user_message_id)
        if isinstance(command, c.Approval):
            return 'applied'  # R9: stored by the API, no change (D6)
        assert isinstance(command, c.Cancel)
        if task.state == 'cancelled':
            return 'refused'  # R6a: only in `received`
        await self._end_task(tx, fx, task, 'cancelled')  # R10: its jobs stay as they are (D4)
        return 'applied'

    async def _task_created(self, tx: Tx, fx: Effects, task: TaskRow) -> Effect:
        """R7: the task's first job, from its template."""
        messages = await tx.messages_of_task(task.id)
        prompt = next((m for m in messages if m.kind == 'prompt'), None)
        if await tx.jobs_of_task(task.id) or task.state != 'running':
            if prompt is not None:
                await tx.update_message(prompt.id, refused=True)  # R6a
            return 'refused'
        session = c.SessionSpec(mode='new', session_id=uuid4())
        job = await self._new_job(tx, task, session, prompt=None, resumes=None)
        if prompt is not None:
            await tx.update_message(prompt.id, job_id=job.id)
        await self._announce(tx, fx, task, job)
        return 'applied'

    async def _reply(self, tx: Tx, fx: Effects, task: TaskRow, message_id: UUID) -> Effect:
        """R8: a job that resumes the task's latest reported session (D3), or a new session without one (D10)."""
        message = await tx.get_message(message_id)
        if message is None or message.task_id != task.id:
            return 'unknown'
        jobs = await tx.jobs_of_task(task.id)
        busy = any(j.state in ACTIVE_JOB_STATES or j.second_run_going for j in jobs)
        if task.state not in ('done', 'failed', 'waiting') or busy:
            await tx.update_message(message.id, refused=True)  # R6a
            return 'refused'
        source = await tx.latest_session_job(task.id)
        if source is not None:
            session = c.SessionSpec(mode='resume', source_session_id=source.reported_session_id)
        else:
            session = c.SessionSpec(mode='new', session_id=uuid4())
        job = await self._new_job(tx, task, session, prompt=message.text, resumes=source.id if source else None)
        await tx.update_message(message.id, job_id=job.id)
        await self._announce(tx, fx, task, job)
        return 'applied'

    async def _new_job(
        self, tx: Tx, task: TaskRow, session: c.SessionSpec, *, prompt: str | None, resumes: UUID | None
    ) -> JobRow:
        now = self.now()
        spec = render_job(
            JobTemplate.model_validate(task.template),
            job_id=uuid4(),
            task_id=task.id,
            session=session,
            created_at=now,
            prompt=prompt,
        )
        row = JobRow(
            id=spec.job_id,
            task_id=task.id,
            kind=spec.kind,
            state='queued',
            attempt=spec.attempt,
            spec=spec.model_dump(mode='json'),
            session_id=session.session_id or session.source_session_id,
            resumes_job_id=resumes,
            created_at=now,
        )
        await tx.insert_job(row)
        return row

    async def _announce(self, tx: Tx, fx: Effects, task: TaskRow, job: JobRow) -> None:
        """R7, R8: the task runs (its question cleared), the job is queued and published after the commit (R20)."""
        changed = await self._set_task(tx, fx, task, state='running', question=None, ended_at=None)
        if changed.state == task.state and task.question is None:  # R7: a new task is running already
            event = c.TaskStatus(
                task_id=task.id, seq=await tx.next_status_seq(task.id), sent_at=self.now(), state='running'
            )
            fx.events.append((event, c.task_status_key(task.id)))
        await self._job_status(tx, fx, job, 'queued')
        fx.jobs.append(c.ClaudeJob.model_validate(job.spec))

    # --- results (R11 to R18) ---

    async def _result(self, tx: Tx, fx: Effects, message: Any) -> Effect:
        job = await tx.get_job(message.job_id)
        if job is None or job.task_id != message.task_id:
            return 'unknown'  # R6
        if message.attempt != job.attempt:
            return 'stale_attempt'  # R11, contracts R14
        now = self.now()
        await tx.update_job(job.id, last_message_at=now)  # R14: every message of the current attempt, after the end too
        if isinstance(message, c.JobStarted):
            return await self._started(tx, fx, job, message)
        if isinstance(message, c.JobHeartbeat):
            if job.state != 'running':
                return 'after_end'  # contracts R12
            assert job.heartbeat_s is not None
            await tx.update_job(job.id, lease_until=self._lease(now, job.heartbeat_s), last_heartbeat_at=now)
            return 'applied'
        return await self._final(tx, fx, job, message)

    @staticmethod
    def _lease(now: datetime, heartbeat_s: int) -> datetime:
        return now + timedelta(seconds=LEASE_HEARTBEATS * heartbeat_s)

    async def _started(self, tx: Tx, fx: Effects, job: JobRow, message: c.JobStarted) -> Effect:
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
            return 'applied'
        # R13, contracts R15: a second `started` of this attempt
        log.error('job %s attempt %d was started twice: %s and %s', job.id, job.attempt, job.worker, message.worker)
        await tx.update_job(job.id, second_worker=message.worker, second_run_ended=False, second_final_at=None)
        task = await tx.get_task(job.task_id)
        assert task is not None
        if task.state != 'cancelled':
            await self._ask(tx, fx, task, started_twice_question(job, message.worker))
        return 'applied'

    async def _final(self, tx: Tx, fx: Effects, job: JobRow, message: c.JobFinished | c.JobFailed) -> Effect:
        task = await tx.get_task(job.task_id)
        assert task is not None
        cost = message.cost_usd
        if job.state in ('queued', 'running', 'lost'):  # R15, R16 (D5: a lost job's late result is taken)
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
            await tx.update_job(
                job.id, state=state, ended_at=now, cost_usd=cost, artifact_keys=list(message.artifact_keys), **fields
            )
            await self._job_status(tx, fx, job, state)
            if cost:
                # R18; a cost alone is a change too (store R6's "last changed")
                await tx.update_task(task.id, cost_usd=task.cost_usd + cost, updated_at=now)
                task = task.model_copy(update={'cost_usd': task.cost_usd + cost, 'updated_at': now})
            newest = (await tx.latest_jobs([task.id]))[task.id].id == job.id
            if task.state not in ('cancelled', 'waiting') and newest:
                await self._end_task(tx, fx, task, 'done' if state == 'finished' else 'failed')
            return 'applied'
        # R17: the job has ended; the second run's final message is the only one that counts
        if job.second_worker is None or job.second_final_at is not None:
            return 'after_end'
        if job.second_run_ended and cost is None:
            return 'after_end'  # R19b counted the run as ended already, and this message brings nothing
        now = self.now()
        await tx.update_job(
            job.id, second_run_ended=True, second_final_at=now, cost_usd=(job.cost_usd or 0.0) + (cost or 0.0)
        )
        if cost:
            await tx.update_task(task.id, cost_usd=task.cost_usd + cost, updated_at=now)  # R18, store R6
            task = task.model_copy(update={'cost_usd': task.cost_usd + cost, 'updated_at': now})
        if not job.second_run_ended and task.state == 'waiting':
            await self._ask(tx, fx, task, both_ended_question(job))
        return 'applied'

    # --- the sweep and the fresh lease (R19 to R19b, D8) ---

    async def _sweep(self, tx: Tx, fx: Effects) -> None:
        now = self.now()
        for job in await tx.expired_jobs(now):  # R19
            log.warning('job %s lost: its lease ran out at %s', job.id, job.lease_until)
            await tx.update_job(job.id, state='lost', ended_at=now)
            await self._job_status(tx, fx, job, 'lost')
            task = await tx.get_task(job.task_id)
            assert task is not None
            if task.state not in ('cancelled', 'waiting'):
                await self._end_task(tx, fx, task, 'failed')
        for job in await tx.silent_second_runs(now):  # R19b
            log.warning('job %s: its second run sent nothing for 5 heartbeats, counted as ended', job.id)
            await tx.update_job(job.id, second_run_ended=True)
            task = await tx.get_task(job.task_id)
            assert task is not None
            if task.state == 'waiting':
                await self._ask(tx, fx, task, both_ended_question(job))

    async def _fresh_lease(self, tx: Tx) -> None:
        """D8, R1, R19a: every running job's lease from now; R19b: the clock of every ended job whose second run
        counts as going starts now too, since no message could arrive meanwhile."""
        now = self.now()
        for job in await tx.running_jobs():
            assert job.heartbeat_s is not None
            await tx.update_job(job.id, lease_until=self._lease(now, job.heartbeat_s), last_message_at=now)
        for job in await tx.ended_second_runs():
            await tx.update_job(job.id, last_message_at=now)


async def _nothing(tx: Tx, fx: Effects) -> None:
    """The unit of a fresh lease alone (R1, R19a)."""


async def _reject(delivery: Delivery, *, requeue: bool) -> None:
    try:
        await delivery.reject(requeue=requeue)
    except Exception as e:  # the broker requeues an unacknowledged message by itself
        log.warning('the reject failed: %r', e)


def default_db_failure(error: BaseException) -> bool:
    from shibui_runtime.factory.store.postgres import is_db_failure

    return is_db_failure(error)
