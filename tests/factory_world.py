"""The orchestrator's tests' world (orchestrator A1 to A22): the in-memory store, a fake publisher and fake
deliveries, a fake Kubernetes client, the operator's reports (R43, R44) with a job's result in them (R46) and from M9
its run call (R47), the stub `claude` behind the real router call (R32), the checkout's playbooks, and a clock the tests
move."""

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

from pydantic import BaseModel

from shibui_runtime.factory import contracts as c
from shibui_runtime.factory.orchestrator.core import Orchestrator
from shibui_runtime.factory.orchestrator.core import job_name
from shibui_runtime.factory.playbooks import load_playbooks
from shibui_runtime.factory.router.call import CallResult
from shibui_runtime.factory.router.call import RouterCall
from shibui_runtime.factory.store import JobRow
from shibui_runtime.factory.store import MemoryStore
from shibui_runtime.factory.store import MessageRow
from shibui_runtime.factory.store import ReceivedRow
from shibui_runtime.factory.store import StoreUnavailableError
from shibui_runtime.factory.store import TaskRow
from shibui_runtime.factory.testing import TEMPLATE
from shibui_runtime.factory.testing import Clock
from shibui_runtime.factory.testing import message_row
from shibui_runtime.factory.testing import task_row
from tests.factory_fakes import FakeFactoryJobs
from tests.factory_router import RouterStub
from tests.factory_samples import sample

ROUTER = 0.0009  # the stub's cost of a router call, which counts toward the task's (R18)
PLAYBOOKS = Path(__file__).resolve().parents[1] / 'playbooks'
BOOKS = load_playbooks(PLAYBOOKS)


class FakePublisher:
    def __init__(self, log: list[str]) -> None:
        self.log = log
        self.events: list[tuple[BaseModel, str]] = []

    async def publish_event(self, event: BaseModel, routing_key: str) -> None:
        self.log.append(f'event {event.kind} {event.seq}')  # type: ignore[attr-defined]
        self.events.append((event, routing_key))


class FakeDelivery:
    def __init__(self, body: bytes, log: list[str]) -> None:
        self.body = body
        self.log = log

    async def ack(self) -> None:
        self.log.append('ack')

    async def reject(self, requeue: bool) -> None:
        self.log.append(f'reject requeue={requeue}')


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
    """The in-memory store, a fake publisher, the stub `claude` behind the real call (orchestrator R32), the
    checkout's playbooks. `call_takes` moves the test's clock during each call (the lock's hold, D13). The jobs go out
    as `FactoryJob`s to the fake cluster (`cluster`, D39)."""

    def __init__(self, tmp_path: Path, **orchestrator: Any) -> None:
        self.log: list[str] = []
        self.store = MemoryStore()
        self.store.log = self.log
        self.clock = Clock()
        self.cluster = FakeFactoryJobs(self.log)
        self.publisher = FakePublisher(self.log)
        self.router = RouterStub(tmp_path)
        self.call_takes = 0.0
        self.timeout_s = 10.0
        self.during_call: Callable[[], Awaitable[None]] | None = None  # runs inside each call, the lock held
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

    def orchestrator(self, **fields: Any) -> Orchestrator:
        values: dict[str, Any] = {
            'playbooks': BOOKS,
            'call': self.call,
            'claude_version': '2.1.316',
            'now': self.clock,
            'db_retry_s': 0,
            'is_db_failure': db_failure,
            'linear_keys': ('ENG',),  # the suite's Linear key (factory_linear.py), not the code's default (R36)
            'factory_jobs': self.cluster,
        }
        values.update(fields)
        return Orchestrator(self.store, self.publisher, **values)

    async def start(self) -> None:
        await self.orch.start()
        self.log.clear()
        self.publisher.events.clear()

    async def new_task(self, playbook: str = 'job', text: str = TEMPLATE['prompt'], **fields: Any) -> UUID:
        """What the API writes for POST /tasks (store R13, api R6): the task of `playbook` (a task of another playbook
        than `job` carries no job template) and its prompt."""
        if playbook != 'job':
            fields.setdefault('template', None)
        task = task_row(self.clock(), playbook=playbook, **fields)
        async with self.store.transaction() as tx:
            await tx.insert_task(task)
            await tx.insert_message(message_row(task.id, self.clock(), text=text))
        return task.id

    async def created(self, task_id: UUID) -> list[str]:
        return await self.command(c.TaskCreated(**self.cmd(task_id)))

    async def submit(self, playbook: str = 'job', text: str = TEMPLATE['prompt'], **fields: Any) -> tuple[UUID, JobRow]:
        """A new task, its TaskCreated, and its first job (orchestrator R7); none when it has none (R7's question)."""
        task_id = await self.new_task(playbook, text, **fields)
        await self.created(task_id)
        jobs = await self.jobs(task_id)
        return task_id, jobs[-1] if jobs else None  # type: ignore[return-value]

    def cmd(self, task_id: UUID) -> dict[str, Any]:
        return {'command_id': uuid4(), 'task_id': task_id, 'sent_at': self.clock(), 'source': 'tui'}

    async def reply(self, task_id: UUID, text: str = 'And now?') -> tuple[UUID, list[str]]:
        message = message_row(task_id, self.clock(), kind='reply', text=text)
        async with self.store.transaction() as tx:
            await tx.insert_message(message)
        return message.id, await self.command(c.UserMessage(**self.cmd(task_id), user_message_id=message.id))

    async def deliver(self, queue: str, body: bytes) -> list[str]:
        self.log.clear()
        await self.orch.handle(queue, FakeDelivery(body, self.log))
        return list(self.log)

    async def command(self, command: BaseModel) -> list[str]:
        return await self.deliver(c.COMMANDS_QUEUE, command.model_dump_json().encode())

    def outcome(self, job: JobRow, state: str = 'finished', **fields: Any) -> c.JobOutcome:
        """The worker's outcome (contracts D19) with its state's fields, its costs (0.02 its own, 0.03 the session's)
        and the Claude Code version 2.1.400; a `failed` one's reason `claude_error`."""
        values: dict[str, Any] = {
            'version': 1,
            'state': state,
            'session_id': job.session_id,
            'cost_usd': 0.03,
            'own_cost_usd': 0.02,
            'artifact_keys': ('artifacts/x/y/result.json',),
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

    async def received(self, message_id: UUID) -> ReceivedRow:
        async with self.store.transaction() as tx:
            row = await tx.get_received(message_id)
        assert row is not None
        return row

    async def effect(self, command: Any) -> str:
        return (await self.received(command.command_id)).effect

    def task_statuses(self, task_id: UUID) -> list[tuple[str, str | None]]:
        """(state, question) of each of the task's `TaskStatus` events, in the order they were published (R22)."""
        return [
            (e.state, e.question)
            for e, key in self.publisher.events
            if isinstance(e, c.TaskStatus) and key == c.task_status_key(task_id)
        ]

    def status_events(self, task_id: UUID) -> list[tuple[str, int, str | None]]:
        """(kind, seq, state) of the task's status events, in the order they were published."""
        return [
            (e.kind, e.seq, e.state)  # type: ignore[attr-defined]
            for e, key in self.publisher.events
            if key == c.task_status_key(task_id)
        ]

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
        a reply or an approval (R38); `log` holds what its unit did."""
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
