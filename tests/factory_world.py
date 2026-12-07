"""The orchestrator's tests' world (orchestrator A1 to A17): the in-memory store, a fake publisher and fake
deliveries, with D40's `operator` a fake Kubernetes client, the stub `claude` behind the real router call (R32), the
checkout's playbooks, and a clock the tests move."""

from __future__ import annotations

from collections.abc import Awaitable
from collections.abc import Callable
from collections.abc import Mapping
from datetime import timedelta
from pathlib import Path
from typing import Any
from uuid import UUID
from uuid import uuid4

from pydantic import BaseModel

from shibui_runtime.factory import contracts as c
from shibui_runtime.factory.orchestrator.core import Orchestrator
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

HB = 60
LEASE = timedelta(seconds=5 * HB)
ROUTER = 0.0009  # the stub's cost of a router call, which counts toward the task's (R18)
PLAYBOOKS = Path(__file__).resolve().parents[1] / 'playbooks'
BOOKS = load_playbooks(PLAYBOOKS)


class FakePublisher:
    def __init__(self, log: list[str]) -> None:
        self.log = log
        self.connected = True
        self.fail_jobs = False
        self.jobs: list[c.ClaudeJob] = []
        self.events: list[tuple[BaseModel, str]] = []

    async def publish_job(self, job: c.ClaudeJob) -> None:
        if self.fail_jobs:
            self.log.append('unconfirmed job')
            raise RuntimeError('no confirm')
        self.log.append(f'job {str(job.job_id)[:8]}')
        self.jobs.append(job)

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


class World:
    """The in-memory store, a fake publisher, the stub `claude` behind the real call (orchestrator R32), the
    checkout's playbooks. `call_takes` moves the test's clock during each call (the lock's hold, D13). With `operator`,
    D40's `operator`: the jobs go out as `FactoryJob`s to the fake cluster (`cluster`, D39); without, as before M7."""

    def __init__(self, tmp_path: Path, *, operator: bool = False, **orchestrator: Any) -> None:
        self.log: list[str] = []
        self.store = MemoryStore()
        self.store.log = self.log
        self.clock = Clock()
        self.cluster = FakeFactoryJobs(self.log)
        self.operator = operator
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
            'factory_jobs': self.cluster if self.operator else None,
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

    async def result(self, message: BaseModel) -> list[str]:
        return await self.deliver(c.RESULTS_QUEUE, message.model_dump_json().encode())

    def ids(self, job: JobRow, attempt: int | None = None) -> dict[str, Any]:
        return {
            'message_id': uuid4(),
            'job_id': job.id,
            'task_id': job.task_id,
            'attempt': attempt or job.attempt,
            'sent_at': self.clock(),
        }

    def started(self, job: JobRow, worker: str = 'w1', **kw: Any) -> c.JobStarted:
        return c.JobStarted(**self.ids(job, **kw), worker=worker, claude_version='2.1.316', heartbeat_s=HB)

    def heartbeat(self, job: JobRow) -> c.JobHeartbeat:
        return c.JobHeartbeat(**self.ids(job))

    def finished(
        self,
        job: JobRow,
        cost: float | None = 0.01,
        result: dict[str, Any] | None = None,
        own_cost_usd: float | None = None,
        **kw: Any,
    ) -> c.JobFinished:
        """`cost` is the run's own cost and its total too (worker R19), unless `own_cost_usd` says otherwise."""
        return c.JobFinished(
            **self.ids(job, **kw),
            result={'answer': 'heron'} if result is None else result,
            session_id=job.session_id,
            cost_usd=cost,
            own_cost_usd=cost if own_cost_usd is None else own_cost_usd,
            num_turns=3,
            duration_s=4.2,
            artifact_keys=('artifacts/x/y/result.json',),
            warnings=('w',),
        )

    def failed(self, job: JobRow, reason: str = 'claude_error', session: bool = True, **kw: Any) -> c.JobFailed:
        """A `cost_usd` given is the run's own cost too (worker R19), unless `own_cost_usd` says otherwise."""
        kw.setdefault('own_cost_usd', kw.get('cost_usd'))
        return c.JobFailed(
            **self.ids(job),
            reason=reason,  # type: ignore[arg-type]
            detail='it broke',
            session_id=job.session_id if session else None,
            **kw,
        )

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

    async def effect(self, message: Any) -> str:
        return (
            await self.received(message.command_id if hasattr(message, 'command_id') else message.message_id)
        ).effect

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

    async def run_job(
        self, job: JobRow, result: Mapping[str, Any] | None = None, cost: float = 0.01, *, end: str = 'finished'
    ) -> None:
        """The job's `started`, then its `finished` with `result` (a sample of its template's by default) and `cost`,
        or its `failed`."""
        await self.result(self.started(job))
        if end == 'finished':
            await self.result(self.finished(job, cost=cost, result=dict(result or sample(job.template or ''))))
        else:
            await self.result(self.failed(job, cost_usd=cost))
