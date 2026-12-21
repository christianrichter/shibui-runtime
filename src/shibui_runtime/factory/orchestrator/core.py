"""The orchestrator's state machine (docs/specs/orchestrator.md): one unit at a time (D1, R2), each a transaction, then
the call's answer; and from M3, after a unit that marked a decision due, the decisions due, each under the lock on its
own (D12, D13, R30 to R35, R38).

The operator's run call (R47 to R53) records a `PlaybookRun` as a task and each of its `RunMessage`s as a message,
checked again with the API's checks (`checks.py`, D46), and answers which `FactoryJob`s the operator should create: the
orchestrator creates none itself (R56), and a cancel fails the task's jobs not yet created (R55). The operator reports
each `FactoryJob`'s start and end (R43, R44, D42): the start report makes a `queued` job `running`; an end with the
worker's outcome ends the job as the outcome says, a `finished` one's result taken from the report and checked against
the outcome's hash in the unit (R46, D44); an end without one fails the job (its job file, its restarts, its delete) or
makes it lost at once, retried or decided as its template says (R29, R30). Each status event is written into
`status_events` in its unit's transaction (R54, D47), and the orchestrator reaches no Kubernetes API (D49).

From M10 the operator's playbook call (R57 to R61, D51 to D53) brings each `Playbook`'s files, which R58's check
(`check_playbook_files`, in `playbooks/files.py`) loads with the playbooks' loader, on their names and texts; a valid
version is recorded with its files and made current, and the playbooks it decides with follow the record from the next
unit on: the record's current versions alone, whatever their names (D55). At the start it loads the record's current
versions and records none (R62, `load_record`). Each task and each job records the version of its playbook (R63).
For `PLAYBOOK_WAIT` after its start, a playbook whose recorded current version it doesn't hold is missing for now
(D55): a new run of it, and the end report of its lost job that a retry could follow, raise `PlaybookMissingError`,
which rolls their unit back and is answered 503, and its decision due stays due. Each decision takes the task's spec
before the router's call (R30, D55; playbooks D5).

From M12 the operator's workspace call (R64 to R68, D56, D57) brings each `Workspace`'s spec, which R65's check
(`workspaces.py`) checks against the other names' targets in the record; a valid version is recorded with its spec and
made current, and the workspaces it holds follow the record from the next unit on. At the start it loads the record's
current versions (R69, in `load_record`). Every use of a repo takes the workspace that has it as a target (R70,
`_repo_workspace`): a new run's and a reply's checks, through `checks.py`'s `repo_check`, a first job and a decision,
whose render writes the job spec's `workspace` (D59, playbooks D65); until M12's cleanup a repo no current version
names comes from the mounted `repos.toml`, whole (D60). For `PLAYBOOK_WAIT` after the start, a repo of a recorded
workspace it doesn't hold is missing for now (D58): a new run of it raises `WorkspaceMissingError`, answered 503, and
its decision due stays due. Each task and each job records its workspace's name and version (R71).

The router's call is behind `Call`, so the tests run every unit with the in-memory store and a stub `claude`
(orchestrator A1 to A23). The code names no playbook, template or result field (DESIGN.md principle 7): what a workflow
needs comes from the playbooks' front matter.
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
from datetime import UTC
from datetime import datetime
from datetime import timedelta
from typing import Any
from typing import cast
from typing import get_args
from uuid import UUID
from uuid import uuid4

from pydantic import TypeAdapter
from pydantic import ValidationError

from shibui_runtime.factory import checks
from shibui_runtime.factory import contracts as c
from shibui_runtime.factory import repos
from shibui_runtime.factory import workspaces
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
from shibui_runtime.factory.playbooks import Workspace
from shibui_runtime.factory.playbooks import render_job
from shibui_runtime.factory.playbooks import validation_errors
from shibui_runtime.factory.playbooks.files import check_playbook_files
from shibui_runtime.factory.playbooks.files import kept_files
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
from shibui_runtime.factory.store import InputRow
from shibui_runtime.factory.store import JobRow
from shibui_runtime.factory.store import MessageRow
from shibui_runtime.factory.store import PlaybookRow
from shibui_runtime.factory.store import PlaybookVersionRow
from shibui_runtime.factory.store import StatusEventRow
from shibui_runtime.factory.store import Store
from shibui_runtime.factory.store import TaskRow
from shibui_runtime.factory.store import Trigger
from shibui_runtime.factory.store import Tx
from shibui_runtime.factory.store import WorkspaceRow
from shibui_runtime.factory.store import WorkspaceVersionRow
from shibui_runtime.factory.store import busy
from shibui_runtime.factory.store import newest_question
from shibui_runtime.factory.store.base import MessageKind
from shibui_runtime.factory.store.base import scrub

log = logging.getLogger(__name__)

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
# D55, D58: how long after the start a playbook, or a repo of a workspace, whose recorded current version isn't held is
# missing for now, a constant
PLAYBOOK_WAIT = timedelta(minutes=15)
_DATETIME = TypeAdapter(datetime)  # R29: a retry's `created_at` as `ClaudeJob`'s JSON holds it


def utcnow() -> datetime:
    return datetime.now(UTC)


class PlaybookMissingError(Exception):
    """D55: the record holds a current version of the playbook that the orchestrator doesn't hold, within
    `PLAYBOOK_WAIT` of its start; the call's unit rolls back, and the call is answered 503 (R43, R47), so the operator
    calls again (operator R17, R27)."""

    def __init__(self, name: str) -> None:
        super().__init__(f"the orchestrator doesn't hold the recorded version of the playbook {name} yet")


class WorkspaceMissingError(Exception):
    """D58, R70: the repo is a target of a current version of the workspace in the record that the orchestrator doesn't
    hold, within `PLAYBOOK_WAIT` of its start; a new run's unit rolls back, and the call is answered 503 (R47, R48), so
    the operator calls again (operator R27)."""

    def __init__(self, workspace: str, repo: str) -> None:
        super().__init__(
            f"the orchestrator doesn't hold the recorded version of the workspace {workspace!r} of the repo {repo!r} yet"
        )


# R70: what a repo's workspace is in a unit: the workspace held, none for a repo of the mounted file (D60), or why it
# has none, a refusal or a repo missing for now (D58)
RepoWorkspace = Workspace | None | checks.CheckError | WorkspaceMissingError


def recorded_targets(spec: Mapping[str, Any]) -> list[str]:
    """R70, R65's item 9 (D58): the targets of a recorded spec, the keys of its `repos`, whatever a check now says of
    the rest of it."""
    found = spec.get('repos')
    return list(found) if isinstance(found, Mapping) else []


def workspace_answer(ready: bool, workspace: Workspace | None, message: str | None = None) -> c.WorkspaceAnswer:
    """R66 to R68: the answer, with the version of `workspace` and the numbers of its targets, context repos and
    catalog entries, an absent field counting 0; no version and no counts without a workspace."""
    if workspace is None:
        return c.WorkspaceAnswer(ready=ready, message=message)
    spec = workspace.spec
    return c.WorkspaceAnswer(
        ready=ready,
        message=message,
        workspace_version=workspace.version,
        repos=len(spec.repos),
        context_repos=len(spec.contextRepos or {}),
        mcp_servers=len(spec.mcpServers or {}),
    )


def repo_check(found: RepoWorkspace, *, missing_passes: bool = False) -> checks.RepoCheck:
    """R48, R50: R70's outcome in the place of `checks.py`'s repo check: a refusal raises its `CheckError`, a repo
    missing for now its `WorkspaceMissingError`, but for a reply's check, which takes it as known (`missing_passes`)."""

    def check(repo: str) -> None:
        if isinstance(found, checks.CheckError) or (isinstance(found, WorkspaceMissingError) and not missing_passes):
            raise found

    return check


def name_id(name: str) -> UUID | None:
    """R48, R50, D50 (operator D27): the ID a run's or a message's name gives, a UUID in its lower-case form; None for
    any other name."""
    return UUID(name) if _NAME.fullmatch(name) else None


def cut_text(text: str) -> str:
    """R50: a refused message's text, at most 64 KiB of UTF-8, no character cut in two."""
    data = text.encode()
    return data[: checks.MAX_TEXT_BYTES].decode(errors='ignore') if len(data) > checks.MAX_TEXT_BYTES else text


def job_name(job_id: UUID, attempt: int) -> str:
    """R44, R51, R53, operator R4: a job's `FactoryJob` is named `<job id>-a<attempt>`."""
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


class Orchestrator:
    def __init__(
        self,
        store: Store,
        *,
        call: Call,
        claude_version: str = 'unknown',
        linear_keys: Sequence[str] = (),
        now: Callable[[], datetime] = utcnow,
        is_db_failure: Callable[[BaseException], bool] | None = None,
    ) -> None:
        self.store = store
        # what it decides with: each name's current version in the record that loads (R57, R62; D55)
        self.playbooks: dict[str, Playbook] = {}
        # the workspaces it holds: each name's current version in the record that passes R65's check (R64, R69)
        self.workspaces: dict[str, Workspace] = {}
        self.call = call
        self.claude_version = claude_version
        self.frame_version = frame_version()
        self.linear_keys = tuple(linear_keys)
        self.now = now
        self.started_at = now()  # D55: the wait for a playbook missing for now counts from here
        self.is_db_failure = is_db_failure or default_db_failure
        self.lock = asyncio.Lock()

    async def _fail_unstarted(self, tx: Tx, job: JobRow, detail: str, question: Callable[[JobRow, str], str]) -> None:
        """R51's `FactoryJob` the cluster refused (R20) and R53's stored spec that no longer validates (R21a), in the run
        call's transaction: the queued job becomes `failed` (`invalid_spec`), with `detail`; a `running` task waits with
        the question about it, which names no job."""
        await tx.update_job(
            job.id, state='failed', ended_at=self.now(), failure_reason='invalid_spec', failure_detail=detail
        )
        await self._job_status(tx, job, 'failed')
        task = await tx.get_task(job.task_id)
        if task is not None and task.state == 'running':
            await self._ask(tx, task, question(job, detail))

    async def take_due(self) -> None:
        """R38: every task with a decision due, oldest first, each under the lock on its own, so that a call waiting
        meanwhile goes in between; each only if it is still due when its turn comes. At start, in each sweep (R19), and
        after each unit that marked one due."""
        try:
            async with self.store.transaction() as tx:
                due = await tx.due_tasks()
        except Exception as e:
            log.error('reading the decisions due failed: %r', e)
            return
        for task in due:
            async with self.lock:
                await self._decide_safely(task.id)

    async def observe(self, name: str, report: c.JobObserved) -> bool:
        """R43, R44 (D36, D42): the start or the end of the `FactoryJob` `name`, as one unit (R2) under the lock: its
        transaction, with R46's check of a `finished` outcome's result (D44); the caller answers. Returns whether it
        ended the job, so that the caller takes the decisions due after its answer (R30, R38). A database failure in the
        unit changes nothing, and is logged and raised (D9)."""
        async with self.lock:
            try:
                async with self.store.transaction() as tx:
                    ended = await self._observed(tx, name, report)
            except Exception as e:
                if self.is_db_failure(e):
                    log.error('the report of %s hit a database failure: %r', name, e)
                raise
        return ended

    async def _observed(self, tx: Tx, name: str, report: c.JobObserved) -> bool:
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
        if job.state in ENDED:  # D42: a normal end logs no WARNING; a lost job stays lost
            log.info('the report of %s (%s): no change: the job is %s', name, report.reason, job.state)
            return False
        outcome = report.outcome
        task = await tx.get_task(job.task_id)
        assert task is not None
        if report.phase == 'Running':  # the start report (operator R17a)
            if job.state != 'queued':
                log.info('the report of %s (%s): no change: the job is %s', name, report.reason, job.state)
                return False
            job = await self._record_start(tx, job, report)
            await tx.update_job(job.id, state='running')
            await self._job_status(tx, job, 'running')
            log.info('the report of %s (%s): the job is running, its worker %s', name, report.reason, job.worker)
            return False
        job = await self._record_start(tx, job, report)
        if outcome is not None:
            state = await self._outcome_end(tx, task, job, outcome, report.result)
            log.info('the report of %s (%s): the job is %s by its outcome', name, report.reason, state)
            return True
        reason = FAILING_REASONS.get(report.reason)
        if reason is not None and report.reason == 'Deleted' and task.state == 'cancelled':
            # R55: the delete of a cancelled task's `FactoryJob`, its run's cancel (D48) or one by hand; no retry
            log.info(
                'job %s: its FactoryJob was deleted, its task cancelled, the job fails: %s', job.id, report.message
            )
            fields = {'failure_reason': 'cancelled', 'failure_detail': report.message}
            await self._end(tx, task, job, 'failed', fields, None)
            return True
        if reason is not None:  # D42: its job file, its restarts or its delete; no retry
            # D42: a delete is someone's deliberate act, a warning; a bad job file or too many restarts, an error
            level = logging.WARNING if report.reason == 'Deleted' else logging.ERROR
            log.log(
                level, 'job %s: its FactoryJob failed (%s), the job fails: %s', job.id, report.reason, report.message
            )
            fields = {'failure_reason': reason, 'failure_detail': report.message}
            await self._end(tx, task, job, 'failed', fields, None)
            return True
        await self._lose(tx, task, job, name, report)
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

    async def _lose(self, tx: Tx, task: TaskRow, job: JobRow, name: str, report: c.JobObserved) -> None:
        """R44's end without an outcome of a job that may have run (D42): the job, `queued` or `running`, is `lost` at
        once, with `<reason>, exit <code>: <message>` as its detail; then, when its task is `running`, attempt 1 of a
        `fresh` or `resume` template is retried (R29), and any other lost job is the trigger of a decision (R30), marked
        due in this unit and taken after it (R38). Attempt 1 of a `running` task whose playbook is missing for now
        raises `PlaybookMissingError` first (D55), which rolls the whole unit back, the report's start fields too, so
        that the operator reports it again and the retry follows once the playbook is held."""
        if job.attempt == 1 and task.state == 'running' and await self._missing_for_now(tx, task.playbook):
            raise PlaybookMissingError(task.playbook)
        code = '' if report.exit_code is None else f', exit {report.exit_code}'
        detail = f'{report.reason}{code}: {report.message}'
        log.warning('the report of %s (%s): the job is lost: %s', name, report.reason, detail)
        await tx.update_job(job.id, state='lost', ended_at=self.now(), failure_detail=detail)
        await self._job_status(tx, job, 'lost')
        if task.state != 'running':
            return
        template = self._template(task, job)
        retry = template.front.retry if template is not None else 'none'
        if job.attempt == 1 and retry in RETRIED:
            await self._retry(tx, task, job, retry)
        else:
            await self._mark_due(tx, task, Trigger(kind='lost', job_id=job.id, attempt=job.attempt))

    async def _outcome_end(
        self, tx: Tx, task: TaskRow, job: JobRow, outcome: c.JobOutcome, text: str | None
    ) -> c.JobState:
        """R44's end with an outcome (D42): R15 for a `finished` one whose result passes R46's check (D44), the report's
        `result` its text; R16 for a `failed` one, which ignores `text`, and for a `finished` one whose result fails
        the check, as `result_mismatch`; each with the outcome's session ID, costs (R18) and Claude Code version. A
        `queued` job ends as a `running` one does. Returns the job's state."""
        fields = self._end_fields(outcome)
        if outcome.claude_version is not None:
            fields['claude_version'] = outcome.claude_version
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
            fields |= {
                'result': checked,
                'num_turns': outcome.num_turns,
                'duration_s': outcome.duration_s,
                'warnings': list(outcome.warnings),
            }
        await self._end(tx, task, job, state, fields, outcome.own_cost_usd)
        return state

    # --- M9: the run call (R47 to R56; D45 to D50) ---

    async def run_sync(self, name: str, run: c.RunObserved) -> tuple[c.RunAnswer, bool]:
        """R47 (D45): the call of the `PlaybookRun` `name`, as one unit (R2) under the lock: in one transaction the run
        (R48, R49, or R52's for a name that names no task), its `FactoryJob`s (R51), its messages in order (R50), its
        deletion (R52) and the answer read after them (R53). Returns the answer and whether the unit took a reply or an
        approval, so that the caller takes the decisions due after its answer (R38). A database failure in the unit
        changes nothing, and is logged and raised (D9)."""
        async with self.lock:
            try:
                async with self.store.transaction() as tx:
                    answer, marked = await self._run(tx, name, run)
            except Exception as e:
                if self.is_db_failure(e):
                    log.error('the run call of %s hit a database failure: %r', name, e)
                raise
        return answer, marked

    async def _run(self, tx: Tx, name: str, run: c.RunObserved) -> tuple[c.RunAnswer, bool]:
        """R47's transaction. A run that R48 or R49 refuses ends it with nothing written."""
        uid = UUID(run.uid)  # Kubernetes' `metadata.uid`, always a UUID
        task_id = name_id(name)
        task = await tx.get_task(task_id) if task_id is not None else None
        if task is None:
            if run.deleted:  # R52: a run never recorded
                log.info('the run %s is deleted and names no task: nothing to record', name)
                return c.RunAnswer(recorded=True), False
            refusal = await self._new_run(tx, name, uid, run.spec)
            if refusal is not None:
                log.warning('the run %s is refused: %s', name, refusal)
                return c.RunAnswer(recorded=False, refused=refusal), False
        elif task.run_uid != uid:  # R49 (D50): a name used again, or a task without a run
            refusal = f'the task {name} belongs to another run'
            log.warning('the run %s is refused: %s', name, refusal)
            return c.RunAnswer(recorded=False, refused=refusal), False
        assert task_id is not None  # the run's task, recorded now or before
        listed = frozenset(job.name for job in run.factory_jobs)
        await self._listed_jobs(tx, task_id, run.factory_jobs)
        verdicts, marked = [], False
        for message in run.messages:
            verdict, took = await self._run_message(tx, task_id, message, listed)
            verdicts.append(verdict)
            marked = marked or took
        if run.deleted:  # R52: after its messages, an unended task is cancelled as R10 cancels one, with R55
            task = await tx.get_task(task_id)
            assert task is not None
            if task.state in ('running', 'waiting'):
                log.info('the run %s is deleted: its task is cancelled', name)
                await self._cancel(tx, task, listed)
        return await self._answer(tx, task_id, listed, verdicts), marked

    async def _new_run(self, tx: Tx, name: str, uid: UUID, spec: c.RunSpec) -> str | None:
        """R48 (D46, D50): a run whose name names no task: its name a UUID and no recorded message's ID, its spec read
        as `POST /tasks`'s body and checked as the API checks one, its files' references as inputs R23 checks them, the
        first failure's reason returned and nothing written; otherwise its task, `running`, with its uid, its prompt
        message under the task's ID and its files' rows (inputs D18), then R7's first job, recorded as the prompt's,
        which gets no `FactoryJob` from the orchestrator (R56). Every row takes the orchestrator's clock. A playbook
        missing for now raises `PlaybookMissingError` where the check of the playbook is (D55), and a repo missing for
        now `WorkspaceMissingError` where the check of the repo is (D58): R70's, which gives the task its workspace
        (R71) and its first job's render (R7)."""
        task_id = name_id(name)
        if task_id is None:
            return f'the name {name} is not a UUID in lower case'
        if await tx.get_message(task_id) is not None:
            return f'the name {name} is the ID of a recorded message'
        try:
            new = checks.run_task(spec)
            if await self._missing_for_now(tx, new.playbook or ''):
                raise PlaybookMissingError(new.playbook or '')
            found = await self._repo_workspace(tx, new.repo)
            flags = {name: loaded.front.task_template for name, loaded in self.playbooks.items()}
            chosen, template = checks.check_task(
                new,
                flags,
                default=None,
                loader='the orchestrator',
                run_template=spec.template,
                repo_check=repo_check(found),
            )
            files = checks.check_files(spec.files or (), task_id=task_id, message_id=task_id, held=())
        except checks.CheckError as e:
            return str(e)
        assert found is None or isinstance(found, Workspace)  # R70: `repo_check` raised for any other
        playbook = self.playbooks[chosen]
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
            playbook_version=playbook.version,  # R63: the version it decides with now
            workspace=found.name if found is not None else None,  # R71: none for a repo of the mounted file
            workspace_version=found.version if found is not None else None,
            created_at=now,
            updated_at=now,
        )
        await tx.insert_task(task)
        prompt = MessageRow(
            id=task_id, task_id=task_id, kind='prompt', text=new.prompt, source=new.source, created_at=now
        )
        await tx.insert_message(prompt)
        await self._insert_inputs(tx, prompt, files)
        job = await self._first_job(tx, task, playbook, prompt, await tx.inputs_of_task(task_id), found)
        if job is not None:
            await tx.update_message(prompt.id, job_id=job.id)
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

    async def _listed_jobs(self, tx: Tx, task_id: UUID, factory_jobs: Sequence[c.ObservedFactoryJob]) -> None:
        """R51: a listed `FactoryJob` of a `queued` job's current attempt of the task that the cluster refused fails its
        job as R20 has it. Any other listed one changes nothing, and so does a name that doesn't parse or names no such
        job."""
        for listed in factory_jobs:
            if listed.refused is None:
                continue
            parsed = parse_job_name(listed.name)
            job = await tx.get_job(parsed[0]) if parsed is not None else None
            if parsed is None or job is None or job.task_id != task_id:
                continue
            if job.state != 'queued' or job.attempt != parsed[1]:
                continue
            log.error('job %s: the cluster refused its FactoryJob, the job fails: %s', job.id, listed.refused)
            await self._fail_unstarted(tx, job, listed.refused, refused_question)

    async def _run_message(
        self, tx: Tx, task_id: UUID, message: c.ObservedMessage, listed: frozenset[str]
    ) -> tuple[c.MessageVerdict, bool]:
        """R50 (D45, D46): one of the call's messages, on the task as the unit has it now; a reply's `inputs` rows
        written once R8 takes it, a refused reply holding none (inputs R23). Returns its verdict, and whether it took a
        reply or an approval, which marks a decision due."""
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
        # R50, R70: a reply's job template's repo as R70 checks it, a repo missing for now taken as known (D58)
        replied = message.type == 'reply' and task.template is not None
        served = await self._repo_workspace(tx, task.repo) if replied else None
        try:
            files = checks.check_message(
                message, task, await tx.inputs_of_task(task_id), repo_check=repo_check(served, missing_passes=True)
            )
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
        if message.type == 'reply':
            reason = await self._take_reply(tx, task, row)
            if reason is None:  # R50, inputs R23: a reply's files only once it is taken, so a refused one holds none
                await self._insert_inputs(tx, row, files)
        elif message.type == 'approval':
            reason = await self._take_approval(tx, task, row)
        else:
            reason = await self._cancel(tx, task, listed)
            if reason is not None:
                await tx.update_message(row.id, refused=True)  # R6a: a run's cancel is a message
        if reason is not None:
            return refused(reason)
        log.info('the %s %s of task %s is accepted', message.type, name, task_id)
        return c.MessageVerdict(name=name, verdict='accepted'), message.type != 'cancel'

    async def _answer(
        self, tx: Tx, task_id: UUID, listed: frozenset[str], verdicts: Sequence[c.MessageVerdict]
    ) -> c.RunAnswer:
        """R53, read in the unit's transaction after its changes: the task's state, phase, question and cost; each
        message's verdict; each `queued` job whose `FactoryJob` the call doesn't list, with its stored spec (one that
        no longer validates fails as R21a has it, and isn't listed); whether a decision is due; and the task's
        workspace (R71)."""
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
                await self._fail_unstarted(tx, job, error, invalid_spec_question)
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
            workspace=task.workspace,  # R71: none for a task without one
        )

    # --- M10: the playbook call (R57 to R61; D51 to D53) and the record's playbooks at the start (R62) ---

    async def playbook_sync(self, name: str, observed: c.PlaybookObserved) -> c.PlaybookAnswer:
        """R57 (D51): the call of the `Playbook` `name`, as one unit (R2) under the lock: for a call that doesn't say
        `deleted`, R58's check, then R59 or R60; for one that does, R61; its reads and writes in one transaction. Once
        that has committed, the playbook it decides with under the name follows the record (`_follow_record`), then the
        answer, whose `playbook_version` is that playbook's, none when it holds none (D55). A database failure changes
        nothing in memory, and is logged and raised (D9)."""
        async with self.lock:
            checked = None if observed.deleted else check_playbook_files(name, observed.files)
            try:
                async with self.store.transaction() as tx:
                    current, files = await self._playbook_unit(tx, name, observed, checked)
            except Exception as e:
                if self.is_db_failure(e):
                    log.error('the playbook call of %s hit a database failure: %r', name, e)
                raise
            self._follow_record(name, current, files, checked)
            held = self.playbooks.get(name)
            version = held.version if held is not None else None
        if isinstance(checked, Playbook):  # R59
            return c.PlaybookAnswer(ready=True, playbook_version=checked.version)
        return c.PlaybookAnswer(ready=False, message=checked, playbook_version=version)  # R60, R61

    async def _playbook_unit(
        self, tx: Tx, name: str, observed: c.PlaybookObserved, checked: Playbook | str | None
    ) -> tuple[str | None, dict[str, str] | None]:
        """R59 to R61's transaction, which reads the name's row first. Returns the name's current version after it,
        and for R60's that version's recorded files, which `_follow_record` loads when memory doesn't hold it (R57)."""
        row = await tx.get_playbook(name)
        current = row.version if row is not None else None
        now = self.now()
        if observed.deleted:  # R61: the row and the name's versions stay
            if current is None:
                log.info('the playbook %s is deleted and has no current version: nothing written', name)
            else:
                await tx.set_playbook(PlaybookRow(name=name, version=None, changed_at=now))
                log.info('the playbook %s is deleted: its current version %s cleared', name, current)
            return None, None
        if isinstance(checked, Playbook):  # R59
            if current == checked.version:
                log.info('the playbook %s: version %s is current already, nothing written', name, current)
            else:
                version = PlaybookVersionRow(
                    name=name, version=checked.version, files=kept_files(observed.files), recorded_at=now
                )
                await tx.insert_playbook_version(version)  # store R37: one already there is left as it is
                await tx.set_playbook(PlaybookRow(name=name, version=checked.version, changed_at=now))
                log.info('the playbook %s: version %s recorded and made current', name, checked.version)
            return checked.version, None
        log.warning('the playbook %s fails its checks, nothing written: %s', name, checked)  # R60
        if current is None:
            return None, None
        recorded = await tx.get_playbook_version(name, current)
        return current, recorded.files if recorded is not None else None

    def _follow_record(
        self, name: str, current: str | None, files: Mapping[str, str] | None, checked: Playbook | str | None
    ) -> None:
        """R57 (D55): once the unit has committed, the playbook it decides with under `name` is the record's current
        version: the one the call checked (R59), the one memory holds already, or one loaded from its recorded files as
        R62 loads one; without one, or when that load fails, none, whatever the name."""
        held = self.playbooks.get(name)
        playbook: Playbook | None = None
        if isinstance(checked, Playbook) and checked.version == current:
            playbook = checked
        elif current is not None and held is not None and held.version == current:
            playbook = held
        elif current is not None and files is not None:
            playbook = self._recorded(name, current, files)
        if playbook is None:
            self.playbooks.pop(name, None)
        else:
            self.playbooks[name] = playbook

    def _recorded(self, name: str, version: str, files: Mapping[str, str]) -> Playbook | None:
        """R62, R57: a recorded version checked and loaded as R58 checks a call's files; one that fails is skipped,
        logged as a WARNING naming the playbook, its version and the check."""
        loaded = check_playbook_files(name, files)
        if isinstance(loaded, str):
            log.warning(
                "the playbook %s: the record's current version %s fails its checks and is skipped: %s",
                name,
                version,
                loaded,
            )
            return None
        return loaded

    async def load_record(self) -> None:
        """R62 (D52, D55): in one read-only transaction, each row of `playbooks` with a current version and its files;
        nothing is recorded. Each, whatever its name, is checked and loaded as R58 checks a call's (`_recorded`),
        skipped when it fails (it is then missing for now, D55), and else held under its name. Then a log line names
        the playbooks it decides with, or says there is none. R69 (D57): in the same transaction, each row of
        `workspaces` with a current version and its spec, each checked and held as `_recorded_workspace` has it, and a
        log line after the playbooks' naming the workspaces it holds, or saying there is none."""
        async with self.store.transaction(read_only=True) as tx:
            recorded = []
            for current in await tx.current_playbooks():
                assert current.version is not None
                version = await tx.get_playbook_version(current.name, current.version)
                assert version is not None  # 0014's foreign key
                recorded.append(version)
            recorded_workspaces = await tx.current_workspace_versions()
        for version in recorded:
            playbook = self._recorded(version.name, version.version, version.files)
            if playbook is not None:
                self.playbooks[version.name] = playbook
        if self.playbooks:
            log.info('deciding with the playbooks %s', ', '.join(sorted(self.playbooks)))
        else:
            log.info('deciding with no playbook')
        for row in recorded_workspaces:
            workspace = self._recorded_workspace(row)
            if workspace is not None:
                self.workspaces[row.name] = workspace
        if self.workspaces:
            log.info('deciding with the workspaces %s', ', '.join(sorted(self.workspaces)))
        else:
            log.info('deciding with no workspace')

    async def _missing_for_now(self, tx: Tx, name: str) -> bool:
        """D55: whether the playbook `name` is missing for now: memory doesn't hold it (R57, R62), `PLAYBOOK_WAIT`
        hasn't passed since the start, and the name's row of `playbooks`, read in the unit's transaction, has a current
        version. A row without one (a deleted `Playbook`, R61) and no row (an unknown
        name, or one that isn't playbooks R1's pattern, which has none, R58) aren't."""
        if name in self.playbooks or not c.NAME_PATTERN.fullmatch(name):
            return False
        if self.now() >= self.started_at + PLAYBOOK_WAIT:
            return False
        row = await tx.get_playbook(name)
        return row is not None and row.version is not None

    # --- M12: the workspace call (R64 to R68; D56, D57), the record's workspaces at the start (R69), a repo's (R70) ---

    async def workspace_sync(self, name: str, observed: c.WorkspaceObserved) -> c.WorkspaceAnswer:
        """R64 (D56): the call of the `Workspace` `name`, as one unit (R2) under the lock: for a call that doesn't say
        `deleted`, R65's check, then R66 or R67; for one that does, R68; its reads and writes in one transaction. Once
        that has committed, the workspace it holds under the name follows the record (`_follow_workspace`), then the
        answer, whose version and counts are that workspace's, none when it holds none. A database failure changes
        nothing in memory, and is logged and raised (D9)."""
        async with self.lock:
            try:
                async with self.store.transaction() as tx:
                    failures, current, checked = await self._workspace_unit(tx, name, observed)
            except Exception as e:
                if self.is_db_failure(e):
                    log.error('the workspace call of %s hit a database failure: %r', name, e)
                raise
            self._follow_workspace(name, current, checked)
            held = self.workspaces.get(name)
        if observed.deleted:  # R68
            return workspace_answer(False, None)
        if checked is not None:  # R66
            return workspace_answer(True, checked)
        return workspace_answer(False, held, workspaces.message(failures))  # R67

    async def _workspace_unit(
        self, tx: Tx, name: str, observed: c.WorkspaceObserved
    ) -> tuple[list[str], WorkspaceVersionRow | None, Workspace | None]:
        """R65 to R68's transaction, which reads the record's current versions first: the name's own, and the other
        names' targets for R65's item 9 (`recorded_targets`). Returns R65's failures, the name's current version after
        it with its spec, which `_follow_workspace` loads when memory doesn't hold it (R64), and the workspace a valid
        spec gives."""
        rows = await tx.current_workspace_versions()
        current = next((row for row in rows if row.name == name), None)
        now = self.now()
        if observed.deleted:  # R68: the row and the name's versions stay
            if current is None:
                log.info('the workspace %s is deleted and has no current version: nothing written', name)
            else:
                await tx.set_workspace(WorkspaceRow(name=name, version=None, changed_at=now))
                log.info('the workspace %s is deleted: its current version %s cleared', name, current.version)
            return [], None, None
        others = [workspaces.Target(row.name, repo) for row in rows for repo in recorded_targets(row.spec)]
        failures = workspaces.check(name, observed.spec, others)
        if failures:  # R67
            log.warning('the workspace %s fails its check, nothing written: %s', name, workspaces.message(failures))
            return failures, current, None
        checked = Workspace(name, workspaces.version(observed.spec), observed.spec)
        if current is not None and current.version == checked.version:  # R66
            log.info('the workspace %s: version %s is current already, nothing written', name, checked.version)
            return [], current, checked
        version = WorkspaceVersionRow(
            name=name, version=checked.version, spec=workspaces.spec_object(observed.spec), recorded_at=now
        )
        await tx.insert_workspace_version(version)  # store R42: one already there is left as it is
        await tx.set_workspace(WorkspaceRow(name=name, version=checked.version, changed_at=now))
        log.info('the workspace %s: version %s recorded and made current', name, checked.version)
        return [], version, checked

    def _follow_workspace(self, name: str, current: WorkspaceVersionRow | None, checked: Workspace | None) -> None:
        """R64: once the unit has committed, the workspace held under `name` is the record's current version: the one
        the call checked (R66), the one memory holds already, or one loaded from its recorded spec as R69 loads one;
        without one, or when that load fails, none."""
        held = self.workspaces.get(name)
        workspace: Workspace | None = None
        if current is not None and checked is not None and checked.version == current.version:
            workspace = checked
        elif current is not None and held is not None and held.version == current.version:
            workspace = held
        elif current is not None:
            workspace = self._recorded_workspace(current)
        if workspace is None:
            self.workspaces.pop(name, None)
        else:
            self.workspaces[name] = workspace

    def _recorded_workspace(self, row: WorkspaceVersionRow) -> Workspace | None:
        """R69, R64 (D57): a recorded version checked as R65 checks a call's spec but for its item 9, one whose spec no
        longer validates as a `WorkspaceSpec` failing too; one that fails is skipped, logged as a WARNING naming the
        workspace, its version and the check. One that passes is held with its recorded version, not computed
        again."""
        try:
            spec = c.WorkspaceSpec.model_validate(row.spec)
        except ValidationError as e:
            failure: str | None = validation_errors(e)
        else:
            failure = workspaces.message(workspaces.check(row.name, spec))
        if failure is not None:
            log.warning(
                "the workspace %s: the record's current version %s fails its check and is skipped: %s",
                row.name,
                row.version,
                failure,
            )
            return None
        return Workspace(row.name, row.version, spec)

    async def _repo_workspace(self, tx: Tx, repo: str) -> RepoWorkspace:
        """R70 (D58, D60): the workspace held that has `repo` as a target; without one, the targets of the record's
        current versions, read in the unit's transaction: a repo one of them names is missing for now within
        `PLAYBOOK_WAIT` of the start, and refused after it; until M12's cleanup a repo none names comes from the mounted
        `repos.toml` when it has it, none returned; else it is refused, the list naming every recorded target and the
        file's repos."""
        held = next((w for w in self.workspaces.values() if repo in w.spec.repos), None)
        if held is not None:
            return held
        rows = await tx.current_workspace_versions()
        recorded = {target: row.name for row in rows for target in recorded_targets(row.spec)}
        owner = recorded.get(repo)
        if owner is not None:
            if self.now() < self.started_at + PLAYBOOK_WAIT:
                return WorkspaceMissingError(owner, repo)
            return checks.CheckError(
                f"the workspace {owner!r} of the repo {repo!r}: the orchestrator doesn't hold its recorded version"
            )
        if repo in repos.REPO_URLS:
            return None
        names = sorted({*recorded, *repos.REPO_URLS})
        return checks.CheckError(f'no workspace has the repo {repo!r}: recorded: {", ".join(names) or "none"}')

    # --- events (R22, R54) ---

    async def _status(self, tx: Tx, event: c.JobStatus | c.TaskStatus) -> None:
        """R22, R54 (D47): the event into `status_events` in the unit's transaction, with its `seq`; nothing is
        published (D49)."""
        row = StatusEventRow(
            task_id=event.task_id, seq=event.seq, event=event.model_dump(mode='json'), created_at=event.sent_at
        )
        await tx.insert_status_event(row)

    async def _job_status(self, tx: Tx, job: JobRow, state: c.JobState) -> None:
        event = c.JobStatus(
            task_id=job.task_id,
            seq=await tx.next_status_seq(job.task_id),
            sent_at=self.now(),
            job_id=job.id,
            attempt=job.attempt,
            state=state,
            template=job.template,
        )
        await self._status(tx, event)

    async def _task_status(self, tx: Tx, task: TaskRow) -> None:
        event = c.TaskStatus(
            task_id=task.id,
            seq=await tx.next_status_seq(task.id),
            sent_at=self.now(),
            state=task.state,
            phase=task.phase,
            question=task.question,
        )
        await self._status(tx, event)

    async def _set_task(self, tx: Tx, task: TaskRow, **fields: Any) -> TaskRow:
        """Changes the task; a change of its state, phase or question is a TaskStatus (R22)."""
        now = self.now()
        await tx.update_task(task.id, updated_at=now, **fields)
        new = task.model_copy(update=scrub({**fields, 'updated_at': now}))  # store R12a: the text as written
        if (new.state, new.phase, new.question) != (task.state, task.phase, task.question):
            await self._task_status(tx, new)
        return new

    async def _end_task(self, tx: Tx, task: TaskRow, state: c.TaskState) -> TaskRow:
        return await self._set_task(
            tx, task, state=state, question=None, ended_at=self.now(), decision_due_at=None, decision_trigger=None
        )

    async def _ask(
        self,
        tx: Tx,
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
            tx, task, state='waiting', question=question, ended_at=None, decision_due_at=None, decision_trigger=None
        )
        return new, message

    async def _mark_due(self, tx: Tx, task: TaskRow, trigger: Trigger, **task_fields: Any) -> TaskRow:
        """R30: the decision due, marked in the change's own transaction; the task `running`, its question cleared;
        with `task_fields`, a new stint's start too (R8, R41)."""
        new = await self._set_task(
            tx,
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

    async def _insert_rendered(self, tx: Tx, task: TaskRow, rendered: RenderedJob, version: str) -> JobRow:
        """R7, R34: the rendered job's row, with the version of the playbook it was rendered from (R63), and the name and
        version of its spec's `workspace`, none for a spec without one (R71)."""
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
            playbook_version=version,
            workspace=spec.workspace.name if spec.workspace is not None else None,
            workspace_version=spec.workspace.version if spec.workspace is not None else None,
            created_at=self.now(),
        )
        await tx.insert_job(row)
        return row

    async def _start_rendered(
        self, tx: Tx, task: TaskRow, rendered: RenderedJob, version: str, **task_fields: Any
    ) -> tuple[TaskRow, JobRow]:
        """R7, R34: the job `queued`, with `version`, its playbook's that it was rendered from (R63), the task
        `running` with the template's phase (playbooks R10) and no question; the job's `FactoryJob` is the operator's,
        which R53's answer names to it (R56)."""
        job = await self._insert_rendered(tx, task, rendered, version)
        task = await self._set_task(
            tx, task, state='running', phase=rendered.phase, question=None, ended_at=None, **task_fields
        )
        await self._job_status(tx, job, 'queued')
        return task, job

    # --- a run's task and messages (R7 to R10, R48, R50) ---

    async def _first_job(
        self,
        tx: Tx,
        task: TaskRow,
        playbook: Playbook,
        prompt: MessageRow,
        inputs: list[InputRow],
        workspace: Workspace | None,
    ) -> JobRow | None:
        """R7: the first template of the task's playbook, `playbook`, the one R48 checked (playbooks R7 to R9; R4 for a
        `task_template` playbook), rendered from the task's prompt alone (D29), with its inputs (inputs R10) and the
        workspace R70 gave its repo (D59); a job that doesn't render or validate puts the task into waiting with R7's
        question."""
        try:
            rendered = render_job(
                playbook,
                playbook.front.first,
                task=task,
                messages=[prompt],
                jobs=[],
                created_at=self.now(),
                inputs=inputs,
                workspace=workspace,
            )
        except RenderError as e:
            await self._ask(tx, task, first_job_question(task.playbook, str(e)))
            return None
        _, job = await self._start_rendered(tx, task, rendered, playbook.version)
        return job

    async def _take_reply(self, tx: Tx, task: TaskRow, message: MessageRow) -> str | None:
        """R8: a reply to a task in `done`, `failed` or `waiting`, with no job queued or running, is the trigger of a
        decision, and starts a new stint (R41, D32); the trigger names its message (R50, store R18). A task with a
        decision due is `running` (R30). Any other is refused, its message marked (R6a), and the reason returned, in the
        API's words (api R9)."""
        jobs = await tx.jobs_of_task(task.id)
        if task.state not in ('done', 'failed', 'waiting'):
            reason: str | None = f'task {task.id} is {task.state}: a reply waits for its end'
        elif busy(jobs):
            reason = f'a job of task {task.id} is queued or running'
        else:
            reason = None
        if reason is not None:
            await tx.update_message(message.id, refused=True)  # R6a
            return reason
        now = self.now()
        await tx.update_message(message.id, taken_at=now)  # store R19
        trigger = Trigger(kind='reply', message_id=message.id)
        # R41, store R24: the new stint's start and base
        await self._mark_due(tx, task, trigger, stint_started_at=now, stint_base_cost_usd=task.cost_usd)
        return None

    async def _take_approval(self, tx: Tx, task: TaskRow, message: MessageRow) -> str | None:
        """R9 (D15): an approval or a rejection of a waiting task whose newest question names a job is the trigger of
        a decision, and approves (or rejects) that job; the trigger names its message (R50, store R18). Any other is
        refused, its message marked (R6a), and the reason returned, in the API's words (api R10)."""
        busy_now = busy(await tx.jobs_of_task(task.id))
        question = newest_question(await tx.messages_of_task(task.id))
        names = question.approves_job_id if question is not None else None
        if task.state != 'waiting':
            reason: str | None = f'task {task.id} is {task.state}: an approval answers a question it waits on'
        elif busy_now:
            reason = f'a job of task {task.id} is queued or running'
        elif names is None:
            reason = f'the question task {task.id} waits on names no job to approve: reply to it instead'
        else:
            reason = None
        if reason is not None:
            await tx.update_message(message.id, refused=True)  # R6a
            return reason
        await tx.update_message(message.id, approves_job_id=names, taken_at=self.now())  # store R19
        trigger = Trigger(kind='rejection' if message.approved is False else 'approval', message_id=message.id)
        await self._mark_due(tx, task, trigger)
        return None

    async def _cancel(self, tx: Tx, task: TaskRow, listed: frozenset[str]) -> str | None:
        """R10: a task not yet cancelled becomes `cancelled` and ends; R55: its `queued` jobs whose `FactoryJob` the run
        call doesn't list (`listed`, their names) fail in the same unit. A cancelled task refuses it, and the reason is
        returned, in the API's words (api R11)."""
        if task.state == 'cancelled':
            return f'task {task.id} is cancelled already'
        await self._end_task(tx, task, 'cancelled')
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
                await self._job_status(tx, job, 'failed')
        return None

    # --- a job's end (R15 to R18, R44) ---

    @staticmethod
    def _end_fields(end: c.JobOutcome) -> dict[str, Any]:
        """R15, R16, R18: what every end records from its outcome (R44): the session ID and the costs it carries."""
        fields: dict[str, Any] = {'reported_session_id': end.session_id}
        if end.cost_usd is not None:
            fields['session_cost_usd'] = end.cost_usd  # R18: the session's running total
        if end.own_cost_usd is not None:  # R18: an outcome without it records no cost
            fields['cost_usd'] = end.own_cost_usd
        return fields

    async def _end(
        self,
        tx: Tx,
        task: TaskRow,
        job: JobRow,
        state: c.JobState,
        fields: dict[str, Any],
        own_cost: float | None,
    ) -> None:
        """R15, R16, and R44's outcome and failed `FactoryJob`: the job's end with `fields`, and its own cost (R18); a
        decision due when the task is `running`. A job that hasn't ended is its task's newest: a decision starts one
        only when none is queued or running (R38), and R8 and R9 refuse a message while one is. The task's spec is left
        to the next decision (R30, D55)."""
        await tx.update_job(job.id, state=state, ended_at=self.now(), **fields)
        await self._job_status(tx, job, state)
        task = await self._add_cost(tx, task, own_cost)  # R18; a cost alone is a change too (store R6)
        if task.state == 'running':
            trigger = Trigger(kind='result', job_id=job.id, attempt=job.attempt)
            await self._mark_due(tx, task, trigger)

    # --- a lost job's retry (R29) ---

    async def _retry(self, tx: Tx, task: TaskRow, job: JobRow, mode: str) -> None:
        """R29: attempt 2 of the same job, a new session (`fresh`) or a resume of the session attempt 1 wrote to, its
        spec attempt 1's stored spec as it is, with `attempt`, `created_at` and `session` replaced and nothing
        validated: one that no longer validates fails at the next run call (R53, R21a); attempt 1's start, end, worker
        and failure detail cleared, its playbook's version kept (R63); its `FactoryJob` is the operator's, from R53's
        answer (R56)."""
        now = self.now()
        if mode == 'fresh':
            session = c.SessionSpec(mode='new', session_id=uuid4())
        else:
            assert job.session_id is not None
            session = c.SessionSpec(mode='resume', source_session_id=job.session_id)
        spec = {
            **job.spec,
            'attempt': 2,
            'created_at': _DATETIME.dump_python(now, mode='json'),  # the JSON text `ClaudeJob` dumps it as
            'session': session.model_dump(mode='json'),
        }
        retried = {
            'attempt': 2,
            'state': 'queued',
            'spec': spec,
            'session_id': session.session_id or session.source_session_id,
            'started_at': None,
            'ended_at': None,
            'worker': None,
            'failure_detail': None,
        }
        await tx.update_job(job.id, **retried)
        log.warning('job %s retried as attempt 2 (%s)', job.id, mode)
        await self._job_status(tx, job.model_copy(update=retried), 'queued')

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
        async with self.store.transaction() as tx:
            task = await tx.get_task(task_id)
            if task is None or task.decision_due_at is None:
                return
            await self._ask(tx, task, decision_failed_question(error))

    @staticmethod
    def _still_due(task: TaskRow | None, jobs: Sequence[JobRow]) -> bool:
        """R38: still `running` with its decision due, and no job queued or running."""
        if task is None or task.state != 'running' or task.decision_due_at is None:
            return False
        return not busy(jobs)

    async def _take_spec(self, tx: Tx, task: TaskRow, playbook: Playbook, jobs: Sequence[JobRow]) -> TaskRow:
        """R30, D55 (playbooks D5, R10): the task's spec, taken by each decision before the router's call: the value of
        the newest finished job, in the task's job order, whose template in `playbook` has a `spec_field` and whose
        result has a value there; a job whose template the playbook doesn't have is skipped. Written only when it
        differs from the task's spec, and never cleared; no `TaskStatus` (R22). Returns the task as it is now."""
        for job in reversed(jobs):
            template = playbook.templates.get(job.template or '')
            spec = template.spec_of(job.result) if job.state == 'finished' and template is not None else None
            if spec is not None:
                return task if spec == task.spec else await self._set_task(tx, task, spec=spec)
        return task

    async def _decide(self, task_id: UUID) -> None:
        """R30, R38 (D55): its first transaction reads the task, checks that its decision is still due and that its
        playbook is held, then its repo's workspace (R70, D58), and takes the task's spec (`_take_spec`), so the
        router's input and every job the decision renders use it. A playbook or a repo missing for now leaves the
        decision due, logged as a WARNING; any other playbook that isn't held, and a repo R70 refuses, fail the decision
        (R30's question). The decision's render takes that workspace (R33, R34)."""
        async with self.store.transaction() as tx:
            task = await tx.get_task(task_id)
            jobs = await tx.jobs_of_task(task_id)
            if not self._still_due(task, jobs):
                log.info('task %s: no decision is due any more', short(task_id))
                return
            assert task is not None
            playbook = self.playbooks.get(task.playbook)
            if playbook is None:
                if await self._missing_for_now(tx, task.playbook):
                    log.warning(
                        'task %s: its decision stays due: %s', short(task_id), PlaybookMissingError(task.playbook)
                    )
                    return
                raise LookupError(f'playbook {task.playbook} is not loaded')
            workspace = await self._repo_workspace(tx, task.repo)
            if isinstance(workspace, WorkspaceMissingError):
                log.warning('task %s: its decision stays due: %s', short(task_id), workspace)
                return
            if isinstance(workspace, checks.CheckError):
                raise LookupError(str(workspace))
            task = await self._take_spec(tx, task, playbook, jobs)
            messages = await tx.messages_of_task(task_id)
            decisions = await tx.decisions_of_task(task_id)
            inputs = await tx.inputs_of_task(task_id)  # inputs R10, R11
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
        guards = self._guards(playbook, task, jobs, messages, inputs, mr, task.cost_usd, workspace)
        first = await make_attempt(full, self.call, MODEL, guards)
        if first.verdict.ok:
            await self._carry_out(task_id, playbook, trigger, first, 1)
            return
        await self._record_broken(task_id, playbook, trigger, first)  # R26: in a transaction of its own
        spent = task.cost_usd + (first.result.cost_usd or 0.0)
        second_full = with_broken(full, first.result.output, first.result.failure, first.verdict.text)
        guards = self._guards(playbook, task, jobs, messages, inputs, mr, spent, workspace)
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
        workspace: Workspace | None,
    ) -> list[Check]:
        """R33's guards 2 to 6, in order, for `make_attempt`. `spent` is the task's cost before the call, which the
        call's own adds to: guard 3 counts the stint's jobs and cost (R41), and a job renders with every job of the
        task, the task's inputs (inputs R10), its budget from that cost (R33's `render`, R37) and the workspace R70
        gave its repo (D59), none for a repo of the mounted file (D60)."""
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
                    workspace=workspace,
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
        async with self.store.transaction() as tx:
            task = await tx.get_task(task_id)
            assert task is not None
            task = await self._add_cost(tx, task, attempt.result.cost_usd)
            job_id = message_id = None
            cleared = {'decision_due_at': None, 'decision_trigger': None}
            if decision.action == 'start_job':
                assert attempt.rendered is not None
                task, job = await self._start_rendered(tx, task, attempt.rendered, playbook.version, **cleared)
                job_id = job.id
                if trigger.message_id is not None:  # R34: a reply, an approval or a rejection records the job
                    await tx.update_message(trigger.message_id, job_id=job.id)  # store R8
            elif decision.action == 'ask_user':
                jobs = await tx.jobs_of_task(task_id)
                text, approves = self._question(decision, jobs, task)
                task, question = await self._ask(tx, task, text, approves)  # R34
                message_id = question.id
            elif decision.action == 'complete':
                task = await self._end_task(tx, task, 'done')
            else:
                task = await self._end_task(tx, task, 'failed')
            row = self._decision_row(task_id, playbook, trigger, attempt, call, job_id=job_id, message_id=message_id)
            await tx.insert_decision(row)
        log.info('task %s: %s (%s)', short(task_id), decision.action, decision.reason)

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
            _, question = await self._ask(tx, task, text, approves)
            await tx.insert_decision(self._decision_row(task_id, playbook, trigger, second, 2, message_id=question.id))
        log.warning('task %s: the decisions broke the guards twice, it waits', short(task_id))


def default_db_failure(error: BaseException) -> bool:
    from shibui_runtime.factory.store import is_db_failure

    return is_db_failure(error)
