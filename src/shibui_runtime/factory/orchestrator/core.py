"""The orchestrator's state machine (docs/specs/orchestrator.md): one unit at a time (D1, R2), each a transaction, then
the jobs it sends, then its events, then the message's acknowledgement or the sync call's answer; and from M3, after
each message's unit, the decisions due, each under the lock on its own (D12, D13, R30 to R35, R38).

A job goes out as its `FactoryJob` (D35, R20, R21), and a create the cluster refuses fails the job after the unit's
events. The operator reports each `FactoryJob`'s start and end (R43, R44, D42): the start report makes a `queued` job
`running`; an end with the worker's outcome ends the job as the outcome says, a `finished` one's result taken from the
report and checked against the outcome's hash in the unit (R46, D44); an end without one fails the job (its job file,
its restarts, its delete) or makes it lost at once, retried or decided as its template says (R29, R30).

From M9 each status event is also written into `status_events` in its unit's transaction (R54, D47), and the
operator's run call (R47 to R53) records a `PlaybookRun` as a task and each of its `RunMessage`s as a message, checked
again with the API's checks (`checks.py`, D46), and answers which `FactoryJob`s the operator should create: a task
with a run gets none from the orchestrator (R56), and its cancel fails its jobs not yet created (R55).

The broker is behind `Publisher` and `Delivery`, Kubernetes behind `FactoryJobs` (D39) and the router's call behind
`Call`, so the tests run every unit with fakes and a stub `claude` (orchestrator A1 to A22).
The code names no playbook, template or result field (DESIGN.md principle 7): what a workflow needs comes from the
playbooks' front matter.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import re
from collections.abc import Callable
from collections.abc import Mapping
from collections.abc import Sequence
from dataclasses import dataclass
from dataclasses import field
from datetime import UTC
from datetime import datetime
from typing import Any
from typing import Protocol
from typing import cast
from typing import get_args
from uuid import UUID
from uuid import uuid4

from pydantic import BaseModel
from pydantic import TypeAdapter
from pydantic import ValidationError

from shibui_runtime.factory import checks
from shibui_runtime.factory import contracts as c
from shibui_runtime.factory.orchestrator.questions import approve_line
from shibui_runtime.factory.orchestrator.questions import broke_twice_question
from shibui_runtime.factory.orchestrator.questions import decision_failed_question
from shibui_runtime.factory.orchestrator.questions import first_job_question
from shibui_runtime.factory.orchestrator.questions import invalid_spec_question
from shibui_runtime.factory.orchestrator.questions import refused_question
from shibui_runtime.factory.orchestrator.questions import user_words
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
from shibui_runtime.factory.store import InputRow
from shibui_runtime.factory.store import JobRow
from shibui_runtime.factory.store import MessageRow
from shibui_runtime.factory.store import ReceivedRow
from shibui_runtime.factory.store import StatusEventRow
from shibui_runtime.factory.store import Store
from shibui_runtime.factory.store import TaskRow
from shibui_runtime.factory.store import Trigger
from shibui_runtime.factory.store import Tx
from shibui_runtime.factory.store import busy
from shibui_runtime.factory.store import newest_question
from shibui_runtime.factory.store.base import MessageKind
from shibui_runtime.factory.store.base import scrub

log = logging.getLogger(__name__)

DB_RETRY_S = 5.0  # D9: a database failure requeues the message after 5 seconds
RETRIED = ('fresh', 'resume')  # R29: the retries a template may declare (playbooks D4)
# R44, D42: the reasons that fail the job at once, without a retry (operator R13, R14, R15b), and the failure reason
# each gives
FAILING_REASONS = {'InvalidJobFile': 'invalid_spec', 'TooManyRestarts': 'setup', 'Deleted': 'deleted'}
ENDED: tuple[c.JobState, ...] = ('finished', 'failed', 'lost')
CANCELLED_BEFORE_CREATE = 'cancelled before its FactoryJob was created'  # R55's failure detail
_UUID = r'[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}'
_JOB_NAME = re.compile(rf'({_UUID})-a([1-9][0-9]*)')
_NAME = re.compile(_UUID)
SOURCES = frozenset(get_args(c.Source))

COMMANDS: TypeAdapter[Any] = TypeAdapter(c.Command)


def utcnow() -> datetime:
    return datetime.now(UTC)


def name_id(name: str) -> UUID | None:
    """R48, R50, D50 (operator D27): the ID a run's or a message's name gives, a UUID in its lower-case form; None for
    any other name."""
    return UUID(name) if _NAME.fullmatch(name) else None


def cut_text(text: str) -> str:
    """R50: a refused message's text, at most 64 KiB of UTF-8, no character cut in two."""
    data = text.encode()
    return data[: checks.MAX_TEXT_BYTES].decode(errors='ignore') if len(data) > checks.MAX_TEXT_BYTES else text


def job_name(job_id: UUID, attempt: int) -> str:
    """R20, R44, operator R4: a job's `FactoryJob` is named `<job id>-a<attempt>`."""
    return f'{job_id}-a{attempt}'


def parse_job_name(name: str) -> tuple[UUID, int] | None:
    """R44: the job and the attempt a `FactoryJob`'s name gives; None for a name that doesn't parse."""
    match = _JOB_NAME.fullmatch(name)
    return (UUID(match[1]), int(match[2])) if match else None


def check_result(outcome: c.JobOutcome, text: str | None) -> dict[str, Any] | str:
    """R46, D44: a `finished` outcome's result, `text`, the report's `result` (contracts D23), checked against the
    outcome's `result_sha256`. Returns its `structured_output`, or a `result_mismatch`'s detail naming which check
    failed. A text that can't be encoded as UTF-8 (a lone surrogate) is encoded with `surrogatepass`, into bytes that
    aren't UTF-8 and so never those a worker wrote: a hash that differs, never an error."""
    if outcome.result_sha256 is None:
        return 'the outcome has no result_sha256'
    if text is None:
        return 'the report has no result'
    digest = hashlib.sha256(text.encode('utf-8', 'surrogatepass')).hexdigest()
    if digest != outcome.result_sha256:
        return f"the result's SHA-256 is {digest}, not the outcome's {outcome.result_sha256}"
    try:
        document = json.loads(text)
    except ValueError:
        return 'the result is not JSON'
    result = document.get('structured_output') if isinstance(document, dict) else None
    if not isinstance(result, dict):
        return "the result's structured_output is not a JSON object"
    return result


class JobRefusedError(Exception):
    """R20: the cluster refused the `FactoryJob` (a 400 or 422); its text is the API server's message."""


class FactoryJobs(Protocol):
    async def create(self, job: c.ClaudeJob) -> None:
        """R20, D35, D39: the job's `FactoryJob`, created; one that exists already counts as created. Raises
        `JobRefusedError` when the cluster refuses it, and anything else when it isn't created."""
        ...


class Publisher(Protocol):
    async def publish_event(self, event: BaseModel, routing_key: str) -> None:
        """R22: transient, without a confirm; never raises."""
        ...


class Delivery(Protocol):
    body: bytes

    async def ack(self) -> None: ...

    async def reject(self, requeue: bool) -> None: ...


@dataclass
class Effects:
    """What a unit does after its commit: the jobs it sends (their `FactoryJob`s), then its events (R2)."""

    jobs: list[c.ClaudeJob] = field(default_factory=list)
    events: list[tuple[BaseModel, str]] = field(default_factory=list)


class Orchestrator:
    def __init__(
        self,
        store: Store,
        publisher: Publisher,
        *,
        playbooks: Mapping[str, Playbook],
        call: Call,
        claude_version: str = 'unknown',
        linear_keys: Sequence[str] = (),
        now: Callable[[], datetime] = utcnow,
        db_retry_s: float = DB_RETRY_S,
        is_db_failure: Callable[[BaseException], bool] | None = None,
        factory_jobs: FactoryJobs,
    ) -> None:
        """`factory_jobs`: where a job's `FactoryJob` is created (D35, D39)."""
        self.store = store
        self.publisher = publisher
        self.factory_jobs = factory_jobs
        self.playbooks = dict(playbooks)
        self.call = call
        self.claude_version = claude_version
        self.frame_version = frame_version()
        self.linear_keys = tuple(linear_keys)
        self.now = now
        self.db_retry_s = db_retry_s
        self.is_db_failure = is_db_failure or default_db_failure
        self.lock = asyncio.Lock()

    # --- units: a transaction, then its jobs and events (`_after`, R2) ---

    async def _after(self, effects: Effects) -> None:
        """R2, R20, R22: the unit's jobs, then its events; then each job whose `FactoryJob` the cluster refused fails,
        each in a unit of its own, so the status events keep their `seq` order (D1, contracts R16)."""
        refused = []
        for job in effects.jobs:
            failure = await self._send_job(job)
            if isinstance(failure, JobRefusedError):
                refused.append((job.job_id, str(failure)))
        for event, key in effects.events:
            await self.publisher.publish_event(event, key)
        for job_id, message in refused:
            await self._fail_refused(job_id, message)

    async def _send_job(self, job: c.ClaudeJob) -> Exception | None:
        """D35, R20: the job's `FactoryJob` is created, and recorded as its publication. Returns None once it is
        created, whether or not its record worked; the `JobRefusedError` when the cluster refused it; and any other
        failure, which leaves the job for the next sweep (R21, D7) and ends R21's round (D41)."""
        try:
            await self.factory_jobs.create(job)
        except JobRefusedError as e:
            log.error('job %s: the cluster refused its FactoryJob, the job fails: %s', job.job_id, e)
            return e
        except Exception as e:
            log.error('job %s: its FactoryJob is not created, the next sweep tries again: %r', job.job_id, e)
            return e
        try:
            async with self.store.transaction() as tx:
                await tx.update_job(job.job_id, published_at=self.now())
        except Exception as e:
            # the `FactoryJob` is created; unrecorded, it is created again, and one that exists already counts as
            # created (D7, D35)
            log.error('recording the publish of job %s failed: %r', job.job_id, e)
        return None

    async def publish_unpublished(self) -> None:
        """R21: the queued jobs whose `FactoryJob` isn't created yet, oldest first; R21a: a stored spec that no longer
        validates fails its job, and the others go out. R20: a job whose `FactoryJob` the cluster refuses fails, and the
        others go on. D41: any other failure ends the round, and the jobs after it wait for the next sweep."""
        async with self.store.transaction() as tx:
            rows = await tx.unpublished_jobs()
        for i, row in enumerate(rows):
            try:
                spec = c.ClaudeJob.model_validate(row.spec)
            except ValidationError as e:
                error = validation_errors(e)
                log.error('job %s: its stored spec no longer validates, it fails: %s', row.id, error)
                await self._fail_unstarted(row.id, error, invalid_spec_question)
                continue
            failure = await self._send_job(spec)
            if isinstance(failure, JobRefusedError):
                await self._fail_refused(spec.job_id, str(failure))
            elif failure is not None:
                left = len(rows) - i - 1
                if left:
                    log.warning('job %s: the jobs after it wait for the next sweep: %d', spec.job_id, left)
                return

    async def _fail_refused(self, job_id: UUID, message: str) -> None:
        """R20: a job whose `FactoryJob` the cluster refused fails as R21a fails it, with the API server's message. A
        failure here leaves the job not created, for the next sweep."""
        try:
            await self._fail_unstarted(job_id, message, refused_question)
        except Exception as e:
            log.error('job %s: failing it failed, the next sweep tries again: %r', job_id, e)

    async def _fail_unstarted(self, job_id: UUID, detail: str, question: Callable[[JobRow, str], str]) -> None:
        """R20, R21a, as one unit: a queued job that gets no `FactoryJob` becomes
        `failed` (`invalid_spec`), with `detail`; a `running` task waits with the question about it, which names no
        job."""
        fx = Effects()
        async with self.store.transaction() as tx:
            job = await tx.get_job(job_id)
            assert job is not None
            await self._fail_unstarted_in(tx, fx, job, detail, question)
        await self._after(fx)

    async def _fail_unstarted_in(
        self, tx: Tx, fx: Effects, job: JobRow, detail: str, question: Callable[[JobRow, str], str]
    ) -> None:
        """`_fail_unstarted`'s change in the caller's unit: R51's refused `FactoryJob` and R53's stored spec that no
        longer validates fail their job in the run call's transaction."""
        await tx.update_job(
            job.id, state='failed', ended_at=self.now(), failure_reason='invalid_spec', failure_detail=detail
        )
        await self._job_status(tx, fx, job, 'failed')
        task = await tx.get_task(job.task_id)
        if task is not None and task.state == 'running':
            await self._ask(tx, fx, task, question(job, detail))

    async def start(self) -> None:
        """R1, after the migrations, the declarations and the workers' account: the jobs not yet sent (R21). The
        decisions due follow once the consumers run (`take_due`, R38)."""
        async with self.lock:
            await self.publish_unpublished()

    async def tick(self) -> None:
        """Every FACTORY_SWEEP_S seconds, the sweep (R19): the `FactoryJob`s not yet created (R21), then the decisions
        due (R38), each under the lock on its own. A sweep that fails is logged, and the next one tries again."""
        async with self.lock:
            try:
                await self.publish_unpublished()
            except Exception as e:
                if self.is_db_failure(e):
                    log.error('the sweep hit a database failure: %r', e)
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
            return
        for task in due:
            async with self.lock:
                await self._decide_safely(task.id)

    async def handle(self, queue: str, delivery: Delivery) -> None:
        """One command, as one unit (R2 to R5); then the decisions due, as R38 takes them (R30)."""
        async with self.lock:
            try:
                message = COMMANDS.validate_json(delivery.body)
            except ValidationError as e:
                log.error('%s: a message that does not validate is dead-lettered: %s', queue, e)  # R3
                await _reject(delivery, requeue=False)
                return
            effects = Effects()
            try:
                async with self.store.transaction() as tx:
                    await self._apply(queue, message, delivery.body, tx, effects)
            except Exception as e:
                if self.is_db_failure(e):
                    log.error('%s: a database failure, requeued in %.0f s: %r', queue, self.db_retry_s, e)  # D9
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

    async def observe(self, name: str, report: c.JobObserved) -> bool:
        """R43, R44 (D36, D42): the start or the end of the `FactoryJob` `name`, as one unit (R2) under the lock: its
        transaction, with R46's check of a `finished` outcome's result (D44), then its events; the caller answers.
        Returns whether it ended the job, so that the caller takes the decisions due after its answer (R30, R38). A
        database failure in the unit changes nothing, and is logged and raised (D9)."""
        async with self.lock:
            effects = Effects()
            try:
                async with self.store.transaction() as tx:
                    ended = await self._observed(tx, effects, name, report)
            except Exception as e:
                if self.is_db_failure(e):
                    log.error('the report of %s hit a database failure: %r', name, e)
                raise
            await self._after(effects)
        return ended

    async def _observed(self, tx: Tx, fx: Effects, name: str, report: c.JobObserved) -> bool:
        """R44's cases in order, by the name `<job id>-a<attempt>`. A report that changes its job records its pod and
        start first (`_record_start`), so before R29's retry."""
        parsed = parse_job_name(name)
        if parsed is None:
            log.warning('the report of %s (%s): no change: the name does not parse', name, report.reason)
            return False
        job = await tx.get_job(parsed[0])
        if job is None:
            log.warning('the report of %s (%s): no change: no such job', name, report.reason)
            return False
        if parsed[1] != job.attempt:
            log.warning('the report of %s (%s): no change: its current attempt is %d', name, report.reason, job.attempt)
            return False
        outcome = report.outcome
        if job.state in ENDED and (job.state != 'lost' or outcome is None):  # D42: a normal end logs no WARNING
            log.info('the report of %s (%s): no change: the job is %s', name, report.reason, job.state)
            return False
        task = await tx.get_task(job.task_id)
        assert task is not None
        if report.phase == 'Running':  # the start report (operator R17a)
            if job.state != 'queued':
                log.info('the report of %s (%s): no change: the job is %s', name, report.reason, job.state)
                return False
            job = await self._record_start(tx, job, report)
            await tx.update_job(job.id, state='running')
            await self._job_status(tx, fx, job, 'running')
            if task.state == 'cancelled' and task.run_uid is None:
                # D17: the cancel again, which the job's worker, subscribed before its ready file (worker R38), takes;
                # a task with a run's cancel deletes its `FactoryJob`s instead (D48)
                await self._task_status(tx, fx, task)
            log.info('the report of %s (%s): the job is running, its worker %s', name, report.reason, job.worker)
            return False
        job = await self._record_start(tx, job, report)
        if outcome is not None:
            state = await self._outcome_end(tx, fx, task, job, outcome, report.result)
            log.info('the report of %s (%s): the job is %s by its outcome', name, report.reason, state)
            return True
        reason = FAILING_REASONS.get(report.reason)
        if reason is not None and report.reason == 'Deleted' and task.state == 'cancelled':
            # R55: the delete of a cancelled task's `FactoryJob`, a run's cancel (D48) or one by hand; no retry
            log.info(
                'job %s: its FactoryJob was deleted, its task cancelled, the job fails: %s', job.id, report.message
            )
            fields = {'failure_reason': 'cancelled', 'failure_detail': report.message}
            await self._end(tx, fx, task, job, 'failed', fields, None, None)
            return True
        if reason is not None:  # D42: its job file, its restarts or its delete; no retry
            # D42: a delete is someone's deliberate act, a warning; a bad job file or too many restarts, an error
            level = logging.WARNING if report.reason == 'Deleted' else logging.ERROR
            log.log(
                level, 'job %s: its FactoryJob failed (%s), the job fails: %s', job.id, report.reason, report.message
            )
            fields = {'failure_reason': reason, 'failure_detail': report.message}
            await self._end(tx, fx, task, job, 'failed', fields, None, None)
            return True
        await self._lose(tx, fx, task, job, name, report)
        return True

    async def _record_start(self, tx: Tx, job: JobRow, report: c.JobObserved) -> JobRow:
        """R44: the report's `pod` and `started_at` as the job's worker and start, each when the job has none and the
        report carries it. Returns the job as it is now."""
        fields: dict[str, Any] = {}
        if job.worker is None and report.pod is not None:
            fields['worker'] = report.pod
        if job.started_at is None and report.started_at is not None:
            fields['started_at'] = report.started_at
        if not fields:
            return job
        await tx.update_job(job.id, **fields)
        return job.model_copy(update=scrub(fields))  # store R12a: the text as written

    async def _lose(self, tx: Tx, fx: Effects, task: TaskRow, job: JobRow, name: str, report: c.JobObserved) -> None:
        """R44's end without an outcome of a job that may have run (D42): the job, `queued` or `running`, is `lost` at
        once, with `<reason>, exit <code>: <message>` as its detail; then, unless its task is `cancelled` or
        `waiting`, attempt 1 of a `fresh` or `resume` template is retried (R29), and any other lost job is the trigger
        of a decision (R30), marked due in this unit and taken after it (R38)."""
        code = '' if report.exit_code is None else f', exit {report.exit_code}'
        detail = f'{report.reason}{code}: {report.message}'
        log.warning('the report of %s (%s): the job is lost: %s', name, report.reason, detail)
        await tx.update_job(job.id, state='lost', ended_at=self.now(), failure_detail=detail)
        await self._job_status(tx, fx, job, 'lost')
        if task.state in ('cancelled', 'waiting'):
            return
        template = self._template(task, job)
        retry = template.front.retry if template is not None else 'none'
        if job.attempt == 1 and retry in RETRIED:
            await self._retry(tx, fx, task, job, retry)
        else:
            await self._mark_due(tx, fx, task, Trigger(kind='lost', job_id=job.id, attempt=job.attempt))

    async def _outcome_end(
        self, tx: Tx, fx: Effects, task: TaskRow, job: JobRow, outcome: c.JobOutcome, text: str | None
    ) -> c.JobState:
        """R44's end with an outcome (D42): R15 for a `finished` one whose result passes R46's check (D44), the report's
        `result` its text; R16 for a `failed` one, which ignores `text`, and for a `finished` one whose result fails
        the check, as `result_mismatch`; each with the outcome's session ID, costs (R18), artifact keys and Claude Code
        version. A `queued` job ends as a `running` one does. Returns the job's state."""
        fields = self._end_fields(outcome)
        if outcome.claude_version is not None:
            fields['claude_version'] = outcome.claude_version
        result = None
        checked = check_result(outcome, text) if outcome.state == 'finished' else None
        if outcome.state == 'failed':
            state: c.JobState = 'failed'
            fields |= {'failure_reason': outcome.reason, 'failure_detail': outcome.detail}
        elif isinstance(checked, str):
            log.error("job %s: its result fails R46's check, the job fails: %s", job.id, checked)
            state = 'failed'
            fields |= {'failure_reason': 'result_mismatch', 'failure_detail': checked}
        else:
            state = 'finished'
            result = checked
            fields |= {
                'result': checked,
                'num_turns': outcome.num_turns,
                'duration_s': outcome.duration_s,
                'warnings': list(outcome.warnings),
            }
        await self._end(tx, fx, task, job, state, fields, outcome.own_cost_usd, result)
        return state

    # --- M9: the run call (R47 to R56; D45 to D50) ---

    async def run_sync(self, name: str, run: c.RunObserved) -> tuple[c.RunAnswer, bool]:
        """R47 (D45): the call of the `PlaybookRun` `name`, as one unit (R2) under the lock: in one transaction the run
        (R48, R49, or R52's for a name that names no task), its `FactoryJob`s (R51), its messages in order (R50), its
        deletion (R52) and the answer read after them (R53); then its events. Returns the answer and whether the unit
        took a reply or an approval, so that the caller takes the decisions due after its answer (R38). A database
        failure in the unit changes nothing, and is logged and raised (D9)."""
        async with self.lock:
            effects = Effects()
            try:
                async with self.store.transaction() as tx:
                    answer, marked = await self._run(tx, effects, name, run)
            except Exception as e:
                if self.is_db_failure(e):
                    log.error('the run call of %s hit a database failure: %r', name, e)
                raise
            await self._after(effects)
        return answer, marked

    async def _run(self, tx: Tx, fx: Effects, name: str, run: c.RunObserved) -> tuple[c.RunAnswer, bool]:
        """R47's transaction. A run that R48 or R49 refuses ends it with nothing written."""
        uid = UUID(run.uid)  # Kubernetes' `metadata.uid`, always a UUID
        task_id = name_id(name)
        task = await tx.get_task(task_id) if task_id is not None else None
        if task is None:
            if run.deleted:  # R52: a run never recorded
                log.info('the run %s is deleted and names no task: nothing to record', name)
                return c.RunAnswer(recorded=True), False
            refusal = await self._new_run(tx, fx, name, uid, run.spec)
            if refusal is not None:
                log.warning('the run %s is refused: %s', name, refusal)
                return c.RunAnswer(recorded=False, refused=refusal), False
        elif task.run_uid != uid:  # R49 (D50): a name used again, or a task without a run
            refusal = f'the task {name} belongs to another run'
            log.warning('the run %s is refused: %s', name, refusal)
            return c.RunAnswer(recorded=False, refused=refusal), False
        assert task_id is not None  # the run's task, recorded now or before
        listed = frozenset(job.name for job in run.factory_jobs)
        await self._listed_jobs(tx, fx, task_id, run.factory_jobs)
        verdicts, marked = [], False
        for message in run.messages:
            verdict, took = await self._run_message(tx, fx, task_id, message, listed)
            verdicts.append(verdict)
            marked = marked or took
        if run.deleted:  # R52: after its messages, an unended task is cancelled as R10 cancels one, with R55
            task = await tx.get_task(task_id)
            assert task is not None
            if task.state in ('running', 'waiting'):
                log.info('the run %s is deleted: its task is cancelled', name)
                await self._cancel(tx, fx, task, listed)
        return await self._answer(tx, fx, task_id, listed, verdicts), marked

    async def _new_run(self, tx: Tx, fx: Effects, name: str, uid: UUID, spec: c.RunSpec) -> str | None:
        """R48 (D46, D50): a run whose name names no task: its name a UUID and no recorded message's ID, its spec read
        as `POST /tasks`'s body and checked as the API checks one, its files' references as inputs R23 checks them, the
        first failure's reason returned and nothing written; otherwise its task, recorded as api R6 records one, with
        its uid, its prompt message under the task's ID and its files' rows (inputs D18), then R7's first job, which
        gets no `FactoryJob` from the orchestrator (R56). Every row takes the orchestrator's clock."""
        task_id = name_id(name)
        if task_id is None:
            return f'the name {name} is not a UUID in lower case'
        if await tx.get_message(task_id) is not None:
            return f'the name {name} is the ID of a recorded message'
        try:
            new = checks.run_task(spec)
            playbook, template = checks.check_task(
                new, self.playbooks, default=None, loader='the orchestrator', run_template=spec.template
            )
            files = checks.check_files(spec.files or (), task_id=task_id, message_id=task_id, held=())
        except checks.CheckError as e:
            return str(e)
        now = self.now()
        task = TaskRow(
            id=task_id,
            repo=new.repo,
            ref=template.ref if template is not None else new.ref,
            playbook=playbook.name,
            template=template.model_dump(mode='json') if template is not None else None,
            state='running',
            source=new.source,
            linear_issue=new.linear_issue,
            run_uid=uid,
            created_at=now,
            updated_at=now,
        )
        await tx.insert_task(task)
        prompt = MessageRow(
            id=task_id, task_id=task_id, kind='prompt', text=new.prompt, source=new.source, created_at=now
        )
        await tx.insert_message(prompt)
        await self._insert_inputs(tx, prompt, files)
        await self._task_created(tx, fx, task)
        log.info('the run %s is recorded as its task, of playbook %s', name, playbook.name)
        return None

    async def _insert_inputs(self, tx: Tx, message: MessageRow, files: Sequence[c.InputFile]) -> None:
        """inputs R8, R23: one `inputs` row per file, with its message."""
        for file in files:
            row = InputRow(
                task_id=message.task_id,
                message_id=message.id,
                name=file.name,
                key=file.key,
                sha256=file.sha256,
                bytes=file.bytes,
                created_at=message.created_at,
            )
            await tx.insert_input(row)

    async def _listed_jobs(
        self, tx: Tx, fx: Effects, task_id: UUID, factory_jobs: Sequence[c.ObservedFactoryJob]
    ) -> None:
        """R51: a listed `FactoryJob` of a `queued` job's current attempt of the task is the job's publication, once;
        one the cluster refused fails its job as R20 does. A listed `phase` changes nothing, and so does a name that
        doesn't parse or names no such job."""
        for listed in factory_jobs:
            parsed = parse_job_name(listed.name)
            job = await tx.get_job(parsed[0]) if parsed is not None else None
            if parsed is None or job is None or job.task_id != task_id:
                continue
            if job.state != 'queued' or job.attempt != parsed[1]:
                continue
            if listed.refused is not None:
                log.error('job %s: the cluster refused its FactoryJob, the job fails: %s', job.id, listed.refused)
                await self._fail_unstarted_in(tx, fx, job, listed.refused, refused_question)
            elif job.published_at is None:
                await tx.update_job(job.id, published_at=self.now())

    async def _run_message(
        self, tx: Tx, fx: Effects, task_id: UUID, message: c.ObservedMessage, listed: frozenset[str]
    ) -> tuple[c.MessageVerdict, bool]:
        """R50 (D45, D46): one of the call's messages, on the task as the unit has it now (R10a). Returns its verdict,
        and whether it took a reply or an approval, which marks a decision due."""
        task = await tx.get_task(task_id)
        assert task is not None
        name = message.name

        def refused(reason: str) -> tuple[c.MessageVerdict, bool]:
            log.warning('the %s %s of task %s is refused: %s', message.type, name, task_id, reason)
            return c.MessageVerdict(name=name, verdict='refused', reason=reason), False

        if message.type not in checks.MESSAGE_BODIES:  # the definition's enum refuses it too (operator R24)
            return refused(f'the type {message.type!r} is not reply, approval or cancel')
        message_id = name_id(name)
        found = await tx.get_message(message_id) if message_id is not None else None
        if found is not None:
            if found.task_id != task_id or found.kind != message.type:
                return refused(f'the name {name} names a {found.kind} of task {found.task_id}, not a {message.type}')
            log.info('the %s %s of task %s is a repeat: no change', message.type, name, task_id)
            if found.refused:
                return c.MessageVerdict(name=name, verdict='refused', reason='refused when it was recorded'), False
            return c.MessageVerdict(name=name, verdict='accepted'), False
        if message_id is None:
            return refused(f'the name {name} is not a UUID in lower case')
        kind = cast(MessageKind, message.type)  # one of `MESSAGE_BODIES`' types, checked above
        try:
            files = checks.check_message(message, task, await tx.inputs_of_task(task_id))
        except checks.CheckError as e:  # R6a: recorded refused, so the timeline shows it
            source = message.source if message.source is not None and message.source in SOURCES else 'kubectl'
            row = MessageRow(
                id=message_id,
                task_id=task_id,
                kind=kind,
                text=cut_text(message.text or ''),
                approved=message.approved if message.type == 'approval' else None,  # an approval's (operator R24)
                source=source,
                refused=True,
                created_at=self.now(),
            )
            await tx.insert_message(row)
            return refused(str(e))
        row = MessageRow(
            id=message_id,
            task_id=task_id,
            kind=kind,
            text=message.text or '',
            approved=message.approved,
            source=message.source or 'kubectl',
            created_at=self.now(),
        )
        await tx.insert_message(row)
        await self._insert_inputs(tx, row, files)
        if message.type == 'reply':
            reason = await self._take_reply(tx, fx, task, row, None)
        elif message.type == 'approval':
            reason = await self._take_approval(tx, fx, task, row, None)
        else:
            reason = await self._cancel(tx, fx, task, listed)
            if reason is not None:
                await tx.update_message(row.id, refused=True)  # R6a: a run's cancel is a message
        if reason is not None:
            return refused(reason)
        log.info('the %s %s of task %s is accepted', message.type, name, task_id)
        return c.MessageVerdict(name=name, verdict='accepted'), message.type != 'cancel'

    async def _answer(
        self, tx: Tx, fx: Effects, task_id: UUID, listed: frozenset[str], verdicts: Sequence[c.MessageVerdict]
    ) -> c.RunAnswer:
        """R53, read in the unit's transaction after its changes: the task's state, phase, question and cost; each
        message's verdict; each `queued` job whose `FactoryJob` the call doesn't list, with its stored spec (one that
        no longer validates fails as R21a, and isn't listed); and whether a decision is due."""
        create = []
        for job in await tx.jobs_of_task(task_id):
            name = job_name(job.id, job.attempt)
            if job.state != 'queued' or name in listed:
                continue
            try:
                spec = c.ClaudeJob.model_validate(job.spec)
            except ValidationError as e:
                error = validation_errors(e)
                log.error('job %s: its stored spec no longer validates, it fails: %s', job.id, error)
                await self._fail_unstarted_in(tx, fx, job, error, invalid_spec_question)
                continue
            create.append(c.FactoryJobToCreate(name=name, job=spec.model_dump(mode='json')))
        task = await tx.get_task(task_id)
        assert task is not None
        return c.RunAnswer(
            recorded=True,
            state=task.state,
            phase=task.phase,
            question=task.question,
            cost_usd=task.cost_usd,
            deciding=task.decision_due_at is not None,
            messages=tuple(verdicts),
            factory_jobs=tuple(create),
        )

    # --- every message (R4, R6) ---

    async def _apply(self, queue: str, command: Any, body: bytes, tx: Tx, fx: Effects) -> None:
        row = ReceivedRow(
            id=command.command_id,
            queue=queue,
            type=command.type,
            task_id=command.task_id,
            body=json.loads(body),
            received_at=self.now(),
        )
        if not await tx.insert_received(row):  # R4, contracts R10: a repeat by its ID changes nothing
            log.info('%s %s is a repeat: no change', command.type, command.command_id)
            return
        effect = await self._command(tx, fx, command)
        if effect != 'applied':
            await tx.set_received_effect(command.command_id, effect)
        level = logging.INFO if effect == 'applied' else logging.WARNING
        log.log(level, '%s %s of task %s: %s', command.type, command.command_id, command.task_id, effect)

    # --- events (R22, R54) ---

    async def _status(self, tx: Tx, fx: Effects, event: c.JobStatus | c.TaskStatus) -> None:
        """R54 (D47): the event into `status_events` in the unit's transaction, with its `seq`; R22: published after
        the commit, the same JSON, until M9's cleanup."""
        row = StatusEventRow(
            task_id=event.task_id, seq=event.seq, event=event.model_dump(mode='json'), created_at=event.sent_at
        )
        await tx.insert_status_event(row)
        fx.events.append((event, c.task_status_key(event.task_id)))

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
        await self._status(tx, fx, event)

    async def _task_status(self, tx: Tx, fx: Effects, task: TaskRow) -> None:
        event = c.TaskStatus(
            task_id=task.id,
            seq=await tx.next_status_seq(task.id),
            sent_at=self.now(),
            state=task.state,
            phase=task.phase,
            question=task.question,
        )
        await self._status(tx, fx, event)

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
    ) -> tuple[TaskRow, MessageRow]:
        """The task waits for the user: the question as a message (R9: every question a task waits on) and on the
        task; a decision due is cleared."""
        message = MessageRow(
            id=uuid4(),
            task_id=task.id,
            kind='question',
            text=question,
            source='factory',
            created_at=self.now(),
            approves_job_id=approves,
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
        the job's `FactoryJob` created after the commit (R20), for a task without a run (R56)."""
        job = await self._insert_rendered(tx, task, rendered)
        task = await self._set_task(
            tx, fx, task, state='running', phase=rendered.phase, question=None, ended_at=None, **task_fields
        )
        await self._job_status(tx, fx, job, 'queued')
        self._send(fx, task, rendered.spec)
        return task, job

    @staticmethod
    def _send(fx: Effects, task: TaskRow, spec: c.ClaudeJob) -> None:
        """R20, R56: a queued job's `FactoryJob`, created after the commit, for a task without a run; a task with a
        run gets its `FactoryJob`s from the operator, which R53's answer names them to."""
        if task.run_uid is None:
            fx.jobs.append(spec)

    # --- commands (R7 to R10a) ---

    async def _command(self, tx: Tx, fx: Effects, command: Any) -> Effect:
        task = await tx.get_task(command.task_id)  # R10a: the task as it is now
        if task is None:
            return 'unknown'  # R6
        if isinstance(command, c.TaskCreated):
            return await self._task_created(tx, fx, task)
        if task.run_uid is not None:  # R56: a task with a run takes its inputs as `RunMessage`s (R50)
            message_id = getattr(command, 'user_message_id', None)
            message = await tx.get_message(message_id) if message_id is not None else None
            if message is not None and message.task_id == task.id:
                await tx.update_message(message.id, refused=True)  # R6a
            return 'refused'
        if isinstance(command, c.UserMessage):
            return await self._reply(tx, fx, task, command)
        if isinstance(command, c.Approval):
            return await self._approval(tx, fx, task, command)
        assert isinstance(command, c.Cancel)
        # R6a: a refused cancel is only in `received`; R10: its jobs stay as they are until their ends (R44)
        return 'refused' if await self._cancel(tx, fx, task) is not None else 'applied'

    async def _task_created(self, tx: Tx, fx: Effects, task: TaskRow) -> Effect:
        """R7: the playbook's first template, rendered with no decision."""
        messages = await tx.messages_of_task(task.id)
        prompt_message = next((m for m in messages if m.kind == 'prompt'), None)
        if await tx.jobs_of_task(task.id) or task.state != 'running':
            if prompt_message is not None:
                await tx.update_message(prompt_message.id, refused=True)  # R6a
            return 'refused'
        job = await self._first_job(tx, fx, task, messages, await tx.inputs_of_task(task.id))
        if job is not None and prompt_message is not None:
            await tx.update_message(prompt_message.id, job_id=job.id)
        return 'applied'

    async def _first_job(
        self, tx: Tx, fx: Effects, task: TaskRow, messages: list[MessageRow], inputs: list[InputRow]
    ) -> JobRow | None:
        """R7: the first template of the task's playbook (playbooks R7 to R9; R4 for a `task_template` playbook); a
        job that doesn't render or validate puts the task into waiting with R7's question.

        It renders from the task's prompt alone (D29): the cancels the API stored before `task_created` was taken are
        the task's only other messages then, and they aren't the task's text; so its inputs are its prompt's (inputs
        R10)."""
        playbook = self.playbooks.get(task.playbook)
        prompt_only = [m for m in messages if m.kind == 'prompt']
        try:
            if playbook is None:
                raise RenderError(f'playbook {task.playbook} is not loaded')
            rendered = render_job(
                playbook,
                playbook.front.first,
                task=task,
                messages=prompt_only,
                jobs=[],
                created_at=self.now(),
                inputs=inputs,
            )
        except RenderError as e:
            await self._ask(tx, fx, task, first_job_question(task.playbook, str(e)))
            return None
        _, job = await self._start_rendered(tx, fx, task, rendered)
        return job

    async def _reply(self, tx: Tx, fx: Effects, task: TaskRow, command: c.UserMessage) -> Effect:
        """R8's command: its stored message, taken by `_take_reply`."""
        message = await tx.get_message(command.user_message_id)
        if message is None or message.task_id != task.id:
            return 'unknown'
        return 'refused' if await self._take_reply(tx, fx, task, message, command.command_id) else 'applied'

    async def _approval(self, tx: Tx, fx: Effects, task: TaskRow, command: c.Approval) -> Effect:
        """R9's command: its stored message, taken by `_take_approval`."""
        message = await tx.get_message(command.user_message_id)
        if message is None or message.task_id != task.id:
            return 'unknown'
        return 'refused' if await self._take_approval(tx, fx, task, message, command.command_id) else 'applied'

    async def _take_reply(
        self, tx: Tx, fx: Effects, task: TaskRow, message: MessageRow, received_id: UUID | None
    ) -> str | None:
        """R8: a reply to a task in `done`, `failed` or `waiting`, with no job queued or running and no decision due,
        is the trigger of a decision, and starts a new stint (R41, D32); the trigger names the received command, or
        none for a run's message (R50, store R18). Any other is refused, its message marked (R6a), and the reason
        returned, in the API's words (api R9)."""
        jobs = await tx.jobs_of_task(task.id)
        if task.state not in ('done', 'failed', 'waiting'):
            reason: str | None = f'task {task.id} is {task.state}: a reply waits for its end'
        elif busy(jobs):
            reason = f'a job of task {task.id} is queued or running'
        elif task.decision_due_at is not None:
            reason = f'task {task.id} has a decision due'
        else:
            reason = None
        if reason is not None:
            await tx.update_message(message.id, refused=True)  # R6a
            return reason
        now = self.now()
        await tx.update_message(message.id, taken_at=now)  # store R19
        trigger = Trigger(kind='reply', received_id=received_id, message_id=message.id)
        # R41, store R24: the new stint's start and base
        await self._mark_due(tx, fx, task, trigger, stint_started_at=now, stint_base_cost_usd=task.cost_usd)
        return None

    async def _take_approval(
        self, tx: Tx, fx: Effects, task: TaskRow, message: MessageRow, received_id: UUID | None
    ) -> str | None:
        """R9 (D15): an approval or a rejection of a waiting task whose newest question names a job is the trigger of
        a decision, and approves (or rejects) that job; the trigger names the received command, or none for a run's
        message (R50, store R18). Any other is refused, its message marked (R6a), and the reason returned, in the
        API's words (api R10)."""
        busy_now = busy(await tx.jobs_of_task(task.id))
        question = newest_question(await tx.messages_of_task(task.id))
        names = question.approves_job_id if question is not None else None
        if task.state != 'waiting':
            reason: str | None = f'task {task.id} is {task.state}: an approval answers a question it waits on'
        elif busy_now:
            reason = f'a job of task {task.id} is queued or running'
        elif task.decision_due_at is not None:
            reason = f'task {task.id} has a decision due'
        elif names is None:
            reason = f'the question task {task.id} waits on names no job to approve: reply to it instead'
        else:
            reason = None
        if reason is not None:
            await tx.update_message(message.id, refused=True)  # R6a
            return reason
        await tx.update_message(message.id, approves_job_id=names, taken_at=self.now())  # store R19
        trigger = Trigger(
            kind='rejection' if message.approved is False else 'approval',
            received_id=received_id,
            message_id=message.id,
        )
        await self._mark_due(tx, fx, task, trigger)
        return None

    async def _cancel(self, tx: Tx, fx: Effects, task: TaskRow, listed: frozenset[str] = frozenset()) -> str | None:
        """R10: a task not yet cancelled becomes `cancelled` and ends; R55: for a task with a run, its `queued` jobs
        whose `FactoryJob` the run call doesn't list (`listed`, their names) fail in the same unit. A cancelled task
        refuses it, and the reason is returned, in the API's words (api R11)."""
        if task.state == 'cancelled':
            return f'task {task.id} is cancelled already'
        await self._end_task(tx, fx, task, 'cancelled')
        if task.run_uid is not None:
            for job in await tx.jobs_of_task(task.id):
                if job.state == 'queued' and job_name(job.id, job.attempt) not in listed:
                    log.info('job %s: its task is cancelled before its FactoryJob was created, it fails', job.id)
                    await tx.update_job(
                        job.id,
                        state='failed',
                        ended_at=self.now(),
                        failure_reason='cancelled',
                        failure_detail=CANCELLED_BEFORE_CREATE,
                    )
                    await self._job_status(tx, fx, job, 'failed')
        return None

    # --- a job's end (R15 to R18, R44) ---

    @staticmethod
    def _end_fields(end: c.JobOutcome) -> dict[str, Any]:
        """R15, R16, R18: what every end records from its outcome (R44): the session ID, the artifact keys, and the
        costs it carries."""
        fields: dict[str, Any] = {'reported_session_id': end.session_id, 'artifact_keys': list(end.artifact_keys)}
        if end.cost_usd is not None:
            fields['session_cost_usd'] = end.cost_usd  # R18: the session's running total
        if end.own_cost_usd is not None:  # R18: an outcome without it records no cost
            fields['cost_usd'] = end.own_cost_usd
        return fields

    async def _end(
        self,
        tx: Tx,
        fx: Effects,
        task: TaskRow,
        job: JobRow,
        state: c.JobState,
        fields: dict[str, Any],
        own_cost: float | None,
        result: dict[str, Any] | None,
    ) -> None:
        """R15, R16, and R44's outcome and failed `FactoryJob`: the job's end with `fields`, and its own cost (R18);
        from a finished job's `result`, the task's spec by a `spec_field`, unless a newer job of the task gave one
        already (playbooks D5, R10: the newest value, so a lost job's late result never puts back an older spec); a
        decision due when the job is the task's newest and the task is running, or waiting for another reason than a
        second worker of this job (one started twice before M8's cleanup, store R33)."""
        now = self.now()
        jobs = await tx.jobs_of_task(task.id)  # read for their order and the newer jobs, which the update doesn't write
        await tx.update_job(job.id, state=state, ended_at=now, **fields)
        await self._job_status(tx, fx, job, state)
        newest = jobs[-1].id == job.id
        task = await self._add_cost(tx, task, own_cost)  # R18; a cost alone is a change too (store R6)
        template = self._template(task, job)
        newer = jobs[[j.id for j in jobs].index(job.id) + 1 :]
        if result is not None and template is not None and not self._gave_spec(task, newer):
            spec = template.spec_of(result)
            if spec is not None:
                task = await self._set_task(tx, fx, task, spec=spec)  # R15, playbooks R10
        if newest and (task.state == 'running' or (task.state == 'waiting' and job.second_worker is None)):
            trigger = Trigger(kind='result', job_id=job.id, attempt=job.attempt)
            await self._mark_due(tx, fx, task, trigger)

    def _gave_spec(self, task: TaskRow, jobs: Sequence[JobRow]) -> bool:
        """playbooks D5: whether one of these jobs finished with a value of its template's `spec_field`."""
        for job in jobs:
            template = self._template(task, job)
            if job.state == 'finished' and template is not None and template.spec_of(job.result) is not None:
                return True
        return False

    # --- a lost job's retry (R29) ---

    async def _retry(self, tx: Tx, fx: Effects, task: TaskRow, job: JobRow, mode: str) -> None:
        """R29: attempt 2 of the same job, a new session (`fresh`) or a resume of the session attempt 1 wrote to;
        attempt 1's publication, start, end, worker, second worker and failure detail cleared; its `FactoryJob`
        created after the commit for a task without a run (R56)."""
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
            'worker': None,
            'second_worker': None,
            'failure_detail': None,
        }
        await tx.update_job(job.id, **retried)
        log.warning('job %s retried as attempt 2 (%s)', job.id, mode)
        await self._job_status(tx, fx, job.model_copy(update=retried), 'queued')
        self._send(fx, task, spec)

    # --- a decision, step by step (R30 to R35, R38) ---

    async def _decide_safely(self, task_id: UUID) -> None:
        """R30: a database failure leaves the decision due set, and R38 takes it up again; any other error puts the
        task into waiting with R30's question, its decision due cleared."""
        try:
            await self._decide(task_id)
        except Exception as e:
            if self.is_db_failure(e):
                log.error('task %s: the decision hit a database failure, it stays due: %r', short(task_id), e)
                return
            log.exception('task %s: the decision failed', short(task_id))
            try:
                await self._decision_failed(task_id, f'{type(e).__name__}: {e}')
            except Exception as e2:
                log.error('task %s: recording the failed decision failed: %r', short(task_id), e2)

    async def _decision_failed(self, task_id: UUID, error: str) -> None:
        fx = Effects()
        async with self.store.transaction() as tx:
            task = await tx.get_task(task_id)
            if task is None or task.decision_due_at is None:
                return
            await self._ask(tx, fx, task, decision_failed_question(error))
        await self._after(fx)

    @staticmethod
    def _still_due(task: TaskRow | None, jobs: Sequence[JobRow]) -> bool:
        """R38: still `running` with its decision due, and no job queued or running."""
        if task is None or task.state != 'running' or task.decision_due_at is None:
            return False
        return not busy(jobs)

    async def _decide(self, task_id: UUID) -> None:
        async with self.store.transaction() as tx:
            task = await tx.get_task(task_id)
            jobs = await tx.jobs_of_task(task_id)
            messages = await tx.messages_of_task(task_id)
            decisions = await tx.decisions_of_task(task_id)
            inputs = await tx.inputs_of_task(task_id)  # inputs R10, R11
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
            playbook,
            task=task,
            jobs=jobs,
            messages=messages,
            decisions=decisions,
            trigger=trigger,
            mr_guard=mr,
            inputs=inputs,
        )
        guards = self._guards(playbook, task, jobs, messages, inputs, mr, task.cost_usd)
        first = await make_attempt(full, self.call, MODEL, guards)
        if first.verdict.ok:
            await self._carry_out(task_id, playbook, trigger, first, 1)
            return
        await self._record_broken(task_id, playbook, trigger, first)  # R26: in a transaction of its own
        spent = task.cost_usd + (first.result.cost_usd or 0.0)
        second_full = with_broken(full, first.result.output, first.result.failure, first.verdict.text)
        guards = self._guards(playbook, task, jobs, messages, inputs, mr, spent)
        second = await make_attempt(second_full, self.call, MODEL, guards)
        if second.verdict.ok:
            await self._carry_out(task_id, playbook, trigger, second, 2)
            return
        await self._broke_twice(task_id, playbook, trigger, first, second)

    def _guards(
        self,
        playbook: Playbook,
        task: TaskRow,
        jobs: list[JobRow],
        messages: list[MessageRow],
        inputs: list[InputRow],
        mr: Mapping[str, Any] | None,
        spent: float,
    ) -> list[Check]:
        """R33's guards 2 to 6, in order, for `make_attempt`. `spent` is the task's cost before the call, which the
        call's own adds to: guard 3 counts the stint's jobs and cost (R41), and a job renders with every job of the
        task, the task's inputs (inputs R10) and its budget from that cost (R33's `render`, R37)."""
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
                    inputs=inputs,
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
        """R18: a cost added to the task's: a job's own cost with its outcome, a router call's when the call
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
        self, task_id: UUID, playbook: Playbook, trigger: Trigger, attempt: Attempt, call: int
    ) -> None:
        """R34: an `ok` decision, applied in one transaction with its record; the decision due cleared."""
        decision = attempt.decision
        assert decision is not None
        fx = Effects()
        async with self.store.transaction() as tx:
            task = await tx.get_task(task_id)
            assert task is not None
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
                task, question = await self._ask(tx, fx, task, text, approves)  # R34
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
    ) -> None:
        """R35: the second broken call recorded, and the task waits with both verdicts; a second `approval:` verdict
        names the newest job of its rule's `after` to approve, when it has finished."""
        fx = Effects()
        async with self.store.transaction() as tx:
            task = await tx.get_task(task_id)
            assert task is not None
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


async def _reject(delivery: Delivery, *, requeue: bool) -> None:
    try:
        await delivery.reject(requeue=requeue)
    except Exception as e:  # the broker requeues an unacknowledged message by itself
        log.warning('the reject failed: %r', e)


def default_db_failure(error: BaseException) -> bool:
    from shibui_runtime.factory.store import is_db_failure

    return is_db_failure(error)
