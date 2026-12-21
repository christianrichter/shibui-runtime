"""The orchestrator's tests' world (orchestrator A1 to A23): the in-memory store, or a `PgStore` on the suites' Postgres
for the scenarios that run on both (store I2), the operator's run call (R47) that brings each task as a run and each
reply, approval and cancel as a `RunMessage`, its reports (R43, R44) with a job's result in them (R46), from M10 its
playbook call (R57), from M12 its workspace call (R64), the stub `claude` behind the real router call (R32), the
checkout's playbooks and the fixture workspace held in memory, as
an orchestrator holds the record's current versions (R62, R64), and a clock the tests move. The status events are read from
`status_events` (R54)."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Awaitable
from collections.abc import Callable
from collections.abc import Mapping
from pathlib import Path
from typing import Any
from uuid import UUID
from uuid import uuid4

from shibui_runtime.factory import contracts as c
from shibui_runtime.factory.orchestrator.core import Orchestrator
from shibui_runtime.factory.orchestrator.core import job_name
from shibui_runtime.factory.playbooks import Playbook
from shibui_runtime.factory.playbooks import Workspace
from shibui_runtime.factory.playbooks import load_playbooks
from shibui_runtime.factory.playbooks.load import read_folder
from shibui_runtime.factory.router.call import CallResult
from shibui_runtime.factory.router.call import RouterCall
from shibui_runtime.factory.store import JobRow
from shibui_runtime.factory.store import MemoryStore
from shibui_runtime.factory.store import MessageRow
from shibui_runtime.factory.store import Store
from shibui_runtime.factory.store import StoreUnavailableError
from shibui_runtime.factory.store import TaskRow
from shibui_runtime.factory.testing import TEMPLATE
from shibui_runtime.factory.testing import Clock
from shibui_runtime.factory.testing import message_row
from shibui_runtime.factory.testing import task_row
from tests.factory_router import RouterStub
from tests.factory_samples import sample
from tests.factory_workspaces import FIXTURE_CONF
from tests.factory_workspaces import SPEC
from tests.factory_workspaces import fixture_held

ROUTER = 0.0009  # the stub's cost of a router call, which counts toward the task's (R18)
PLAYBOOKS = Path(__file__).resolve().parents[1] / 'playbooks'
BOOKS = load_playbooks(PLAYBOOKS)
# the fixture workspace's own playbook (playbooks R1), as a `Playbook`'s files (orchestrator D51)
SAMPLE = FIXTURE_CONF / 'playbooks' / 'sample'


def db_failure(error: BaseException) -> bool:
    return isinstance(error, StoreUnavailableError | ConnectionError)


def report(reason: str = 'Error', message: str = '', **fields: Any) -> c.JobObserved:
    """What the operator reports of a `FactoryJob` (contracts R19): an end, `Failed` with exit 1, unless `fields` say
    otherwise."""
    values: dict[str, Any] = {'phase': 'Failed', 'exit_code': 1, 'reason': reason, 'message': message, 'restarts': 0}
    return c.JobObserved.model_validate(values | fields)


def ended(outcome: c.JobOutcome, **fields: Any) -> c.JobObserved:
    """An end report with the worker's outcome (contracts D22): `Succeeded` for a `finished` one, else `Failed`; a
    `result` in `fields` is the text of the job's `JobResult` (contracts D23)."""
    if outcome.state == 'finished':
        return report('Completed', phase='Succeeded', exit_code=0, outcome=outcome, **fields)
    return report('Error', outcome=outcome, **fields)


def result_text(result: Mapping[str, Any] | None = None) -> str:
    """R46: a job's `result.json` as the report's `result` carries it (contracts D23), the `result` event with `result`
    (`{'answer': 'heron'}` by default) as its `structured_output` (worker R20)."""
    output = dict(result) if result is not None else {'answer': 'heron'}
    return json.dumps({'type': 'result', 'structured_output': output})


def sha256_of(text: str) -> str:
    """R46: the SHA-256 of `text`'s bytes in UTF-8, the outcome's `result_sha256` for that result."""
    return hashlib.sha256(text.encode()).hexdigest()


def run_spec(playbook: str = 'question', **fields: Any) -> dict[str, Any]:
    """A `PlaybookRun`'s spec as the operator sends it (operator R23, contracts R22): `question`'s by default, with a
    repo and a prompt; a `template` for the `job` playbook."""
    spec: dict[str, Any] = {'playbook': playbook, 'repo': 'alpha', 'prompt': 'What does note.txt say?'}
    if playbook == 'job':
        spec = {'playbook': 'job', 'template': dict(TEMPLATE)}
    return spec | fields


def run_file(task_id: UUID, message_id: UUID, name: str = 'note.txt', size: int = 3) -> dict[str, Any]:
    """A file's reference as a run or a message holds it (operator R23, R24; inputs D18)."""
    return {'name': name, 'key': f'inputs/{task_id}/{message_id}/{name}', 'sha256': 'a' * 64, 'bytes': size}


def run_message(kind: str = 'reply', name: UUID | str | None = None, **fields: Any) -> dict[str, Any]:
    """A `RunMessage` as the call brings it (operator R24, R27): a reply's text by default."""
    message: dict[str, Any] = {'name': str(name or uuid4()), 'type': kind, 'created_at': '2026-12-14T09:00:00Z'}
    if kind in ('reply', 'approval'):
        message['text'] = 'And now?' if kind == 'reply' else ''
    if kind == 'approval':
        message['approved'] = True
    return message | fields


class World:
    """The store, in memory unless `store` gives one (a `PgStore` on the suites' Postgres, store I2), the stub `claude`
    behind the real call (orchestrator R32), the checkout's playbooks and the fixture workspace held in memory unless
    `books` and `held` say otherwise (`orchestrator`), though the record holds neither.
    `call_takes` moves the test's clock during each call (the lock's hold, D13). A task comes as a run, and each input
    as a `RunMessage`, through the operator's run call (R47 to R53); a test that wants the status events since a point
    calls `clear_events` there, as a follower would start following then. `log` and the status events since that point
    (`clear_events`, `events`, `rows`, `task_statuses`, `status_events`) read the memory store; on Postgres a test reads
    through the store (`recorded_events`)."""

    def __init__(self, tmp_path: Path, *, store: Store | None = None, **orchestrator: Any) -> None:
        self.log: list[str] = []
        self.store: Any = MemoryStore() if store is None else store
        if isinstance(self.store, MemoryStore):
            self.store.log = self.log
        self.clock = Clock()
        self.router = RouterStub(tmp_path)
        self.call_takes = 0.0
        self.timeout_s = 10.0
        self.during_call: Callable[[], Awaitable[None]] | None = None  # runs inside each call, the lock held
        self.cleared = 0  # the rows of `status_events` before the latest `clear_events`
        self.orch = self.orchestrator(**orchestrator)

    async def call(self, prompt: str, model: str) -> CallResult:
        if self.during_call is not None:
            await self.during_call()
        call = RouterCall(
            credential=('CLAUDE_CODE_OAUTH_TOKEN', 'oauth-secret'),  # a fake
            onboarding=self.router.onboarding,
            claude=self.router.claude,
            timeout_s=self.timeout_s,
            stop_grace_s=1.0,
        )
        result = await call(prompt, model)
        self.clock.advance(self.call_takes)
        return result

    def orchestrator(
        self, books: Mapping[str, Playbook] = BOOKS, held: Mapping[str, Workspace] | None = None, **fields: Any
    ) -> Orchestrator:
        """An orchestrator over the world's store and clock, holding `books` (R57, R62), the checkout's playbooks by
        default, and the workspaces `held` (R64, R70), the fixture workspace by default."""
        values: dict[str, Any] = {
            'call': self.call,
            'claude_version': '2.1.316',
            'now': self.clock,
            'is_db_failure': db_failure,
            'linear_keys': ('ENG',),  # the suite's Linear key (factory_linear.py), not the code's default (R36)
        }
        values.update(fields)
        orchestrator = Orchestrator(self.store, **values)
        orchestrator.playbooks.update(books)
        orchestrator.workspaces.update(fixture_held() if held is None else held)
        return orchestrator

    async def new_task(self, playbook: str = 'job', text: str = TEMPLATE['prompt'], **fields: Any) -> UUID:
        """A task from before M9, without a run, as the old API wrote it (store R13): the task of `playbook` (a task of
        another playbook than `job` carries no job template) and its prompt."""
        if playbook != 'job':
            fields.setdefault('template', None)
        task = task_row(self.clock(), playbook=playbook, **fields)
        async with self.store.transaction() as tx:
            await tx.insert_task(task)
            await tx.insert_message(message_row(task.id, self.clock(), text=text))
        return task.id

    async def submit(
        self, playbook: str = 'job', text: str = TEMPLATE['prompt'], *, files: tuple[str, ...] = (), **spec: Any
    ) -> tuple[UUID, JobRow]:
        """A run of `playbook` with `text` as its prompt and `source` `api` (`spec` adds to the run's spec), recorded as
        its task with its first job (R48, R7), then the operator's next call, which lists the `FactoryJob`s the answer
        named, as the operator does once it has created them (R51). Each name in `files` is a file of the run, its
        size its name's length. Returns the task's ID and its first job, none when it has none (R7's question)."""
        task_id, uid = uuid4(), uuid4()
        body = run_spec(playbook, prompt=text, source='api') | spec
        if files:
            body['files'] = [run_file(task_id, task_id, name, len(name)) for name in files]
        answer = await self.run_call(task_id, body, uid=uid)
        assert answer.recorded, answer.refused
        if answer.factory_jobs:
            created = [{'name': job.name, 'phase': 'Pending'} for job in answer.factory_jobs]
            await self.run_call(task_id, body, uid=uid, factory_jobs=created)
        jobs = await self.jobs(task_id)
        return task_id, jobs[-1] if jobs else None  # type: ignore[return-value]

    async def listed(self, task_id: UUID) -> list[dict[str, Any]]:
        """The `FactoryJob`s the operator has of the task: its queued and running jobs' current attempts (R51)."""
        return [
            {'name': job_name(job.id, job.attempt), 'phase': 'Running' if job.state == 'running' else 'Pending'}
            for job in await self.jobs(task_id)
            if job.state in ('queued', 'running')
        ]

    async def message(
        self,
        task_id: UUID,
        kind: str,
        *,
        message_id: UUID | None = None,
        factory_jobs: list[dict[str, Any]] | None = None,
        **fields: Any,
    ) -> tuple[UUID, c.MessageVerdict]:
        """A `RunMessage` of `kind` (`reply`, `approval` or `cancel`) in the operator's next call of the task's run
        (operator R24, R27), `source` `api` unless `fields` say otherwise, with the task's `FactoryJob`s as `listed`
        gives them unless `factory_jobs` says otherwise; the decisions due follow its answer (R38). Returns the
        message's ID, `message_id` when given, and its verdict (R50)."""
        message_id = message_id or uuid4()
        body = run_message(kind, message_id, **({'source': 'api'} | fields))
        jobs = await self.listed(task_id) if factory_jobs is None else factory_jobs
        answer = await self.run_call(task_id, uid=await self.uid(task_id), messages=[body], factory_jobs=jobs)
        [verdict] = answer.messages
        return message_id, verdict

    async def reply(self, task_id: UUID, text: str = 'And now?', **fields: Any) -> tuple[UUID, c.MessageVerdict]:
        """A reply (orchestrator R8, R50)."""
        return await self.message(task_id, 'reply', text=text, **fields)

    async def approve(
        self, task_id: UUID, approved: bool = True, text: str = '', **fields: Any
    ) -> tuple[UUID, c.MessageVerdict]:
        """An approval, or with `approved` false a rejection (orchestrator R9, R50)."""
        return await self.message(task_id, 'approval', approved=approved, text=text, **fields)

    async def cancel(self, task_id: UUID, **fields: Any) -> tuple[UUID, c.MessageVerdict]:
        """A cancel (orchestrator R10, R55)."""
        return await self.message(task_id, 'cancel', **fields)

    async def uid(self, task_id: UUID) -> UUID:
        """The uid of the task's run, as the task holds it (store R35)."""
        uid = (await self.task(task_id)).run_uid
        assert uid is not None
        return uid

    def outcome(self, job: JobRow, state: str = 'finished', **fields: Any) -> c.JobOutcome:
        """The worker's outcome (contracts D19) with its state's fields, its costs (0.02 its own, 0.03 the session's)
        and the Claude Code version 2.1.400; a `failed` one's reason `claude_error`."""
        values: dict[str, Any] = {
            'version': 1,
            'state': state,
            'session_id': job.session_id,
            'cost_usd': 0.03,
            'own_cost_usd': 0.02,
            'claude_version': '2.1.400',
        }
        if state == 'finished':
            values |= {'num_turns': 3, 'duration_s': 4.2, 'warnings': ('w',)}
        else:
            values |= {'reason': 'claude_error', 'detail': 'it broke'}
        return c.JobOutcome.model_validate(values | fields)

    async def task(self, task_id: UUID) -> TaskRow:
        async with self.store.transaction() as tx:
            row = await tx.get_task(task_id)
        assert row is not None
        return row

    async def job(self, job_id: UUID) -> JobRow:
        async with self.store.transaction() as tx:
            row = await tx.get_job(job_id)
        assert row is not None
        return row

    async def jobs(self, task_id: UUID) -> list[JobRow]:
        async with self.store.transaction() as tx:
            return await tx.jobs_of_task(task_id)

    async def messages(self, task_id: UUID) -> list[MessageRow]:
        async with self.store.transaction() as tx:
            return await tx.messages_of_task(task_id)

    def clear_events(self) -> None:
        """`status_events` and `task_statuses` give the rows written after this point."""
        self.cleared = len(self.store.tables.status_events)

    def events(self) -> list[dict[str, Any]]:
        """Every task's status events written since `clear_events`, in the order they were written (R54)."""
        return [row.event for row in list(self.store.tables.status_events.values())[self.cleared :]]

    def rows(self, task_id: UUID) -> list[dict[str, Any]]:
        """The task's status events written since `clear_events`, in the order they were written (R54)."""
        return [event for event in self.events() if event['task_id'] == str(task_id)]

    def task_statuses(self, task_id: UUID) -> list[tuple[str, str | None]]:
        """(state, question) of each of the task's `TaskStatus` events (R22)."""
        return [(e['state'], e['question']) for e in self.rows(task_id) if e['kind'] == 'task_status']

    def status_events(self, task_id: UUID) -> list[tuple[str, int, str | None]]:
        """(kind, seq, state) of the task's status events."""
        return [(e['kind'], e['seq'], e['state']) for e in self.rows(task_id)]

    async def recorded_events(self, task_id: UUID) -> list[dict[str, Any]]:
        """R54: the task's rows of `status_events`, each its event's JSON, by `seq`."""
        async with self.store.transaction() as tx:
            rows = await tx.status_events_of_task(task_id)
        assert all(row.seq == row.event['seq'] for row in rows)
        return [row.event for row in rows]

    # --- the operator's run call (R47 to R53) ---

    async def run_call(
        self,
        name: UUID | str,
        spec: Mapping[str, Any] | None = None,
        *,
        uid: UUID,
        deleted: bool = False,
        messages: list[dict[str, Any]] | None = None,
        factory_jobs: list[dict[str, Any]] | None = None,
    ) -> c.RunAnswer:
        """The operator's call of the run `name` (contracts R22), and the decisions due after its answer when it took
        a reply or an approval (R38); `log` holds the commits of its unit and of the decisions."""
        run = c.RunObserved.model_validate(
            {
                'uid': str(uid),
                'spec': dict(spec or run_spec()),
                'deleted': deleted,
                'messages': messages or [],
                'factory_jobs': factory_jobs or [],
            }
        )
        self.log.clear()
        answer, marked = await self.orch.run_sync(str(name), run)
        if marked:
            await self.orch.take_due()
        return answer

    async def new_run(self, playbook: str = 'question', **fields: Any) -> tuple[UUID, UUID, c.RunAnswer]:
        """A new run of `playbook`, recorded as its task (R48): its task's ID, its uid and the answer."""
        task_id, uid = uuid4(), uuid4()
        answer = await self.run_call(task_id, run_spec(playbook, **fields), uid=uid)
        assert answer.recorded, answer.refused
        return task_id, uid, answer

    # --- the operator's playbook call (R57) ---

    async def playbook(
        self, name: str = 'sample', files: Mapping[str, str] | None = None, *, deleted: bool = False
    ) -> c.PlaybookAnswer:
        """The operator's call of the `Playbook` `name` (contracts R23), its files the fixture's `sample` by default;
        `log` holds the commit of its unit."""
        observed = c.PlaybookObserved(files=dict(read_folder(SAMPLE) if files is None else files), deleted=deleted)
        self.log.clear()
        return await self.orch.playbook_sync(name, observed)

    # --- the operator's workspace call (R64) ---

    async def workspace(
        self, name: str = 'example', spec: Mapping[str, Any] | None = None, *, deleted: bool = False
    ) -> c.WorkspaceAnswer:
        """The operator's call of the `Workspace` `name` (contracts R24), its spec `factory_workspaces.SPEC` by default;
        `log` holds the commit of its unit."""
        observed = c.WorkspaceObserved(
            spec=c.WorkspaceSpec.model_validate(SPEC if spec is None else spec), deleted=deleted
        )
        self.log.clear()
        return await self.orch.workspace_sync(name, observed)

    # --- the operator's reports (R43, R44) ---

    async def observe(self, job: JobRow, observed: c.JobObserved, attempt: int | None = None) -> list[str]:
        """The operator's report of `job`'s `FactoryJob`, of its current attempt unless `attempt` names another, and
        the decisions due after its answer, as the sync call takes them (R30, R38); returns what the unit logged."""
        self.log.clear()
        if await self.orch.observe(job_name(job.id, attempt or job.attempt), observed):
            await self.orch.take_due()
        return list(self.log)

    async def started(self, job: JobRow, pod: str = 'w1', attempt: int | None = None) -> list[str]:
        """The start report (R44, operator R17a): its pod, and its container's start now."""
        start = report('Started', phase='Running', exit_code=None, pod=pod, started_at=self.clock())
        return await self.observe(job, start, attempt)

    async def finished(
        self,
        job: JobRow,
        cost: float | None = 0.01,
        result: Mapping[str, Any] | None = None,
        own_cost_usd: float | None = None,
        attempt: int | None = None,
        **fields: Any,
    ) -> list[str]:
        """The end report with a `finished` outcome and its result (`{'answer': 'heron'}` by default) as the report's
        `result` (R46); `cost` is the run's own cost and its total too (worker R19), unless `own_cost_usd` says
        otherwise."""
        text = result_text(result)
        own = cost if own_cost_usd is None else own_cost_usd
        outcome = self.outcome(job, cost_usd=cost, own_cost_usd=own, result_sha256=sha256_of(text), **fields)
        return await self.observe(job, ended(outcome, result=text), attempt)

    async def failed(
        self,
        job: JobRow,
        reason: str = 'claude_error',
        session: bool = True,
        cost_usd: float | None = None,
        own_cost_usd: float | None = None,
        attempt: int | None = None,
    ) -> list[str]:
        """The end report with a `failed` outcome, its detail `it broke`; a `cost_usd` given is the run's own cost
        too (worker R19), unless `own_cost_usd` says otherwise."""
        own = cost_usd if own_cost_usd is None else own_cost_usd
        outcome = self.outcome(
            job,
            'failed',
            reason=reason,
            session_id=job.session_id if session else None,
            cost_usd=cost_usd,
            own_cost_usd=own,
        )
        return await self.observe(job, ended(outcome), attempt)

    async def lost(self, job: JobRow, reason: str = 'Error', message: str = '', **fields: Any) -> list[str]:
        """An end report without an outcome (R44's last case): the job is lost at once."""
        return await self.observe(job, report(reason, message, **fields))

    async def run_job(
        self, job: JobRow, result: Mapping[str, Any] | None = None, cost: float = 0.01, *, end: str = 'finished'
    ) -> None:
        """The job's start report, then its end with a `finished` outcome of `result` (a sample of its template's by
        default) and `cost`, or with a `failed` one."""
        await self.started(job)
        if end == 'finished':
            await self.finished(job, cost=cost, result=dict(result or sample(job.template or '')))
        else:
            await self.failed(job, cost_usd=cost)
