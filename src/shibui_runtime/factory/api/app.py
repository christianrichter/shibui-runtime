"""The API's endpoints (docs/specs/api.md R3 to R20; M3: R4 to R10 with playbooks, R23). The API names no playbook
(DESIGN.md principle 7): the default is a setting, and a playbook's front matter says whether its tasks carry a job
template (`task_template`, playbooks D7). M5: every route but `GET /health` asks for the token, in a middleware ahead
of the routing (api R24, `auth.py`). R25 (D19): the four writes take a client-chosen `request_id`, the new row's own
ID; a request whose `request_id` names a row that exists is a repeat, answered as the first was, with nothing
written. inputs R1 to R7: a new task and a reply take files, which the API puts into S3 before the transaction that
writes their message and their rows; a request's body is at most 28 MiB (`limits.py`). R26 (D21): a session's files,
listed and read from S3 one by one, for `srt session pull`.

M9 (D24 to D30, R25, R27 to R30): with `FACTORY_API_RUNS` on, a new task is a `PlaybookRun`; a reply, an approval or
a cancel to a task with a run is a `RunMessage`, whatever the value says. The API creates them through its Kubernetes
client (`k8s.py`) and writes no row for them; a task without a run keeps its rows and the outbox. R25's lookup reads
Postgres, then the cluster. A task Postgres doesn't hold is answered from its run (R29). A stream reads its task's
status events from Postgres itself (R30); its job events come from the broker."""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import logging
from collections.abc import AsyncIterator
from collections.abc import Awaitable
from collections.abc import Callable
from collections.abc import Iterator
from collections.abc import Mapping
from collections.abc import Sequence
from dataclasses import dataclass
from dataclasses import field
from datetime import datetime
from typing import Annotated
from typing import Any
from typing import Protocol
from uuid import UUID
from uuid import uuid4

from fastapi import Depends
from fastapi import FastAPI
from fastapi import HTTPException
from fastapi import Query
from fastapi import Response
from fastapi.responses import JSONResponse
from fastapi.sse import EventSourceResponse
from fastapi.sse import ServerSentEvent
from pydantic import BaseModel
from pydantic import ValidationError
from starlette.datastructures import Secret

from shibui_runtime.factory import contracts as c
from shibui_runtime.factory.api import events as ev
from shibui_runtime.factory.api.auth import TokenMiddleware
from shibui_runtime.factory.api.events import OVERFLOW
from shibui_runtime.factory.api.events import STATE
from shibui_runtime.factory.api.events import EventHub
from shibui_runtime.factory.api.events import Item
from shibui_runtime.factory.api.events import status_item
from shibui_runtime.factory.api.k8s import MESSAGES
from shibui_runtime.factory.api.k8s import RUNS
from shibui_runtime.factory.api.k8s import Cluster
from shibui_runtime.factory.api.k8s import ClusterError
from shibui_runtime.factory.api.k8s import ClusterRefusedError
from shibui_runtime.factory.api.k8s import file_refs
from shibui_runtime.factory.api.k8s import playbook_run
from shibui_runtime.factory.api.k8s import run_message
from shibui_runtime.factory.api.limits import BodyLimitMiddleware
from shibui_runtime.factory.api.outbox import Outbox
from shibui_runtime.factory.api_models import Created
from shibui_runtime.factory.api_models import DecisionDetail
from shibui_runtime.factory.api_models import DecisionView
from shibui_runtime.factory.api_models import InputView
from shibui_runtime.factory.api_models import JobView
from shibui_runtime.factory.api_models import LatestJob
from shibui_runtime.factory.api_models import MessageView
from shibui_runtime.factory.api_models import NewApproval
from shibui_runtime.factory.api_models import NewCancel
from shibui_runtime.factory.api_models import NewFile
from shibui_runtime.factory.api_models import NewMessage
from shibui_runtime.factory.api_models import NewTask
from shibui_runtime.factory.api_models import Queues
from shibui_runtime.factory.api_models import QueueView
from shibui_runtime.factory.api_models import SessionFile
from shibui_runtime.factory.api_models import TaskDetail
from shibui_runtime.factory.api_models import TaskSummary
from shibui_runtime.factory.checks import CheckError
from shibui_runtime.factory.checks import check_inputs
from shibui_runtime.factory.checks import check_reply
from shibui_runtime.factory.checks import check_task
from shibui_runtime.factory.checks import check_text
from shibui_runtime.factory.checks import run_task
from shibui_runtime.factory.management import ManagementClient
from shibui_runtime.factory.management import ManagementUnavailableError
from shibui_runtime.factory.playbooks import DEFAULT_PLAYBOOK
from shibui_runtime.factory.playbooks import Playbook
from shibui_runtime.factory.playbooks import validation_errors
from shibui_runtime.factory.storage import MissingObjectError
from shibui_runtime.factory.storage import Storage
from shibui_runtime.factory.storage import StorageError
from shibui_runtime.factory.store import DecisionRow
from shibui_runtime.factory.store import InputNameTakenError
from shibui_runtime.factory.store import InputRow
from shibui_runtime.factory.store import JobRow
from shibui_runtime.factory.store import MessageRow
from shibui_runtime.factory.store import OutboxRow
from shibui_runtime.factory.store import Store
from shibui_runtime.factory.store import TaskRow
from shibui_runtime.factory.store import Tx
from shibui_runtime.factory.store import busy
from shibui_runtime.factory.store import newest_question
from shibui_runtime.factory.template import JobTemplate

log = logging.getLogger(__name__)

QUEUES = (c.COMMANDS_QUEUE, c.DEAD_LETTER_QUEUE)  # R14: from the management API


class ApiBroker(Protocol):
    @property
    def connected(self) -> bool: ...

    async def publish_command(self, row: OutboxRow) -> None: ...

    async def bind(self, task_id: UUID) -> None: ...

    async def unbind(self, task_id: UUID) -> None: ...


@dataclass
class Deps:
    store: Store
    broker: ApiBroker
    hub: EventHub
    management: ManagementClient
    outbox: Outbox
    now: Callable[[], datetime]
    playbooks: Mapping[str, Playbook] = field(default_factory=dict)  # R2 (M3): loaded at start
    default_playbook: str = DEFAULT_PLAYBOOK  # R4: FACTORY_DEFAULT_PLAYBOOK
    storage: Storage = field(kw_only=True)  # inputs R2, R6; R26: the bucket, with the workers' identity
    cluster: Cluster = field(kw_only=True)  # R32 (M9): the runs and their messages
    runs: bool = field(default=False, kw_only=True)  # D30 (M9): FACTORY_API_RUNS


@contextlib.contextmanager
def session_answers() -> Iterator[None]:
    """R26: a missing session or file is a 404, a failing S3 a 503 naming the call; anything else, a bug, is not
    caught (500)."""
    try:
        yield
    except MissingObjectError as e:
        raise HTTPException(404, str(e)) from e
    except StorageError as e:
        raise HTTPException(503, str(e)) from e


@contextlib.contextmanager
def as_422() -> Iterator[None]:
    """A refusal of the checks the API shares with the orchestrator (orchestrator D46, `checks.py`) is a 422 with its
    reason (R5, R9 to R11; inputs R5)."""
    try:
        yield
    except CheckError as e:
        raise HTTPException(422, str(e)) from e


def task_summary(task: TaskRow, latest: JobRow | None) -> TaskSummary:
    """R7: a task as `GET /tasks` lists it, with its latest job."""
    return TaskSummary(
        **task.model_dump(exclude={'template'}),
        latest_job=LatestJob(id=latest.id, state=latest.state, attempt=latest.attempt) if latest else None,
    )


def job_view(job: JobRow) -> JobView:
    """R8: a job of the timeline, without its spec."""
    return JobView.model_validate(job.model_dump(exclude={'spec'}))


def message_view(message: MessageRow, inputs: Sequence[InputRow] = ()) -> MessageView:
    """R8: a message of the timeline; inputs R7: with its inputs, by name."""
    views = [InputView(name=i.name, bytes=i.bytes, sha256=i.sha256) for i in sorted(inputs, key=lambda i: i.name)]
    return MessageView.model_validate(message.model_dump(exclude={'task_id'}) | {'inputs': views})


def decision_view(row: DecisionRow) -> DecisionView:
    """R8 (M3): a decision of the timeline; `template` is the one a `start_job` named."""
    template = (row.output or {}).get('template') if row.action == 'start_job' else None
    return DecisionView.model_validate(row.model_dump() | {'template': template if isinstance(template, str) else None})


def decision_detail(row: DecisionRow) -> DecisionDetail:
    """R23: a decision with its input and its output or failure, its template as `decision_view` gives it."""
    view = decision_view(row)
    return DecisionDetail.model_validate(row.model_dump() | {'template': view.template})


async def timeline(tx: Tx, task: TaskRow) -> TaskDetail:
    """R8; M3: the playbook, the spec, each job's template and params, each message's `taken_at` and
    `approves_job_id`, and the decisions without their input and output; inputs R7: each message's inputs."""
    jobs = await tx.jobs_of_task(task.id)
    messages = await tx.messages_of_task(task.id)
    decisions = await tx.decisions_of_task(task.id)
    inputs = await tx.inputs_of_task(task.id)
    summary = task_summary(task, jobs[-1] if jobs else None)
    return TaskDetail(
        **summary.model_dump(),
        template=task.template,
        spec=task.spec,
        jobs=[job_view(j) for j in jobs],
        messages=[message_view(m, [i for i in inputs if i.message_id == m.id]) for m in messages],
        decisions=[decision_view(d) for d in decisions],
    )


@dataclass(frozen=True)
class Unrecorded:
    """R29: a task Postgres doesn't hold yet, read from its run: the row R9 to R11 check (R12), and its answer."""

    task: TaskRow
    detail: TaskDetail


def run_refusal(run: Mapping[str, Any]) -> str | None:
    """operator R29: a `Refused` run's `message`; None for any other run."""
    status = run.get('status') or {}
    if status.get('phase') != 'Refused':
        return None
    message = status.get('message')
    return message if isinstance(message, str) and message else 'Refused'


def read_run(task_id: UUID, run: Mapping[str, Any]) -> Unrecorded:
    """R29 (D26): the task as its run gives it, the spec read as the orchestrator reads it (`checks.run_task`): state
    `running`, no phase, question or job, cost 0, `status_seq` 0, created and changed at the run's
    `creationTimestamp`; one message, its prompt, with the task's ID and the spec's `files` as its inputs. A `Refused`
    run, or one whose spec or files that reading refuses (only a `kubectl` user's, which the orchestrator refuses
    too), raises `CheckError` with the reason."""
    refusal = run_refusal(run)
    if refusal is not None:
        raise CheckError(refusal)
    metadata = run.get('metadata') or {}
    try:
        spec = c.RunSpec.model_validate(run.get('spec') or {})
        inputs = [InputView.model_validate(file.model_dump()) for file in spec.files or ()]
        new = run_task(spec)
        task = TaskRow.model_validate(
            {
                'id': task_id,
                'repo': new.repo,
                'ref': new.ref,
                'playbook': new.playbook or '',
                'template': spec.template,
                'state': 'running',
                'source': new.source,
                'linear_issue': new.linear_issue,
                'run_uid': metadata.get('uid'),
                'created_at': metadata.get('creationTimestamp'),
                'updated_at': metadata.get('creationTimestamp'),
            }
        )
    except ValidationError as e:
        raise CheckError(validation_errors(e)) from None
    prompt = MessageView(
        id=task_id,
        kind='prompt',
        text=new.prompt,
        approved=None,
        source=new.source,
        job_id=None,
        refused=False,
        created_at=task.created_at,
        taken_at=None,
        approves_job_id=None,
        inputs=sorted(inputs, key=lambda i: i.name),
    )
    summary = task_summary(task, None)
    detail = TaskDetail(
        **summary.model_dump(), template=task.template, spec=None, jobs=[], messages=[prompt], decisions=[]
    )
    return Unrecorded(task, detail)


class TakesRun(Exception):  # noqa: N818 (a path, not an error)
    """R28: the task of a reply, an approval or a cancel has a run, or Postgres doesn't hold it (R29): `task` is its
    row, or None."""

    def __init__(self, task: TaskRow | None) -> None:
        super().__init__(str(task.id) if task is not None else 'not recorded')
        self.task = task


@dataclass
class Cursor:
    """R30: where a stream stands in its task's status events, and whether Postgres holds the task yet."""

    next_seq: int = 0
    recorded: bool = False


def create_app(deps: Deps, *, token: str, start_outbox: bool = True) -> FastAPI:
    """The app, asking every client for `token` (R24), which it holds as Starlette's `Secret`, out of any repr."""

    @contextlib.asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        task = asyncio.create_task(deps.outbox.run()) if start_outbox else None
        try:
            yield
        finally:
            if task is not None:
                task.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await task

    app = FastAPI(title='The software factory', lifespan=lifespan)
    app.add_middleware(BodyLimitMiddleware)  # inputs R3: right after the token's check
    app.add_middleware(TokenMiddleware, token=Secret(token))  # R24: ahead of the routing, and of the body's limit

    async def get_object(plural: str, name: UUID) -> dict[str, Any] | None:
        """R25, R28, R29: a run or a message by its name; a call that fails is a 503 naming it."""
        try:
            return await deps.cluster.get(plural, str(name))
        except ClusterError as e:
            raise HTTPException(503, str(e)) from None

    def run_answer(task_id: UUID, run: Mapping[str, Any] | None) -> Unrecorded:
        """R29: no run, a refused one, or one whose spec doesn't read, is no task: 404."""
        if run is None:
            raise HTTPException(404, f'no task {task_id}')
        try:
            return read_run(task_id, run)
        except CheckError as e:
            raise HTTPException(404, f'task {task_id}: its run is refused: {e}') from None

    async def unrecorded(task_id: UUID) -> Unrecorded:
        """R29: a task Postgres doesn't hold, looked for as a run of its ID."""
        return run_answer(task_id, await get_object(RUNS, task_id))

    async def current(task_id: UUID) -> TaskDetail:
        """R8, R29: the task and its timeline in one read-only transaction, one snapshot (store R27); a task Postgres
        doesn't hold, from its run."""
        async with deps.store.transaction(read_only=True) as tx:
            task = await tx.get_task(task_id)
            if task is not None:
                return await timeline(tx, task)
        return (await unrecorded(task_id)).detail

    async def create(plural: str, body: dict[str, Any], repeat: Callable[[], Awaitable[bool]]) -> None:
        """R27, R28: the create, with `fieldValidation=Strict`; a refusal of the object is a 422 with the API server's
        message, a call that fails a 503; one the cluster answers "already exists" is R25's repeat (`repeat`, which
        raises its own 422), and a 503 when that lookup finds nothing."""
        name = body['metadata']['name']
        try:
            created = await deps.cluster.create(plural, body)
        except ClusterRefusedError as e:
            raise HTTPException(422, f'the cluster refused the {body["kind"]}: {e}') from None
        except ClusterError as e:
            raise HTTPException(503, str(e)) from None
        if not created and not await repeat():
            raise HTTPException(503, f'the Kubernetes API: create {plural}/{name}: answered 409, and finds none')

    async def run_repeat(task_id: UUID, message_held: bool = False) -> bool:
        """R25 (D25): a `PlaybookRun` of the ID makes `POST /tasks` a repeat, and one whose run is `Refused` a 422 with
        the run's `message`; without one, a recorded message of the ID is a 422, since a run's prompt message takes
        its task's ID (orchestrator R48)."""
        run = await get_object(RUNS, task_id)
        if run is not None:
            refusal = run_refusal(run)
            if refusal is not None:
                raise HTTPException(422, f'task {task_id}: its run is refused: {refusal}')
            return True
        if message_held:
            raise HTTPException(422, f'request_id {task_id} names a message, not a task')
        return False

    async def message_repeat(request_id: UUID, task_id: UUID, kind: str) -> bool:
        """R25 (D25): a `RunMessage` of the ID whose `run` is the task and whose `type` is the route's kind is a
        repeat; one of another run or type is a 422; False when there is none."""
        found = await get_object(MESSAGES, request_id)
        if found is None:
            return False
        spec = found.get('spec') or {}
        run, type_ = spec.get('run'), spec.get('type')
        if run != str(task_id) or type_ != kind:
            raise HTTPException(422, f'request_id {request_id} names a {type_} of task {run}, not a {kind}')
        return True

    async def upload(task_id: UUID, message_id: UUID, files: Sequence[NewFile]) -> list[InputRow]:
        """inputs R6: each file put at its key, in the request's order, from a thread and tried three times (worker
        R20); its size and SHA-256 the API's own (inputs D2). A put that still fails: 503, nothing written; the
        objects put before it stay for the bucket's lifecycle rule. Returns the rows to write with the message, or (M9,
        inputs D18) those a run or a message names."""
        rows = []
        for file in files:
            key = c.input_key(task_id, message_id, file.name)
            problem = await deps.storage.put_bytes(file.content, key)
            if problem is not None:
                raise HTTPException(503, f'{file.name}: {problem}')
            rows.append(
                InputRow(
                    task_id=task_id,
                    message_id=message_id,
                    name=file.name,
                    key=key,
                    sha256=hashlib.sha256(file.content).hexdigest(),
                    bytes=len(file.content),
                    created_at=deps.now(),
                )
            )
        return rows

    async def store_command(
        task_id: UUID,
        request_id: UUID | None,
        kind: str,
        check: Callable[[TaskRow, Tx], Any],
        message: Callable[[UUID], MessageRow],
        command: Callable[[UUID, UUID], BaseModel],
        spec: Mapping[str, Any],
        files: Sequence[NewFile] = (),
    ) -> UUID:
        """R9 to R12: the check on the committed state, then the message and its command in one transaction. R25: after
        R12's 404 and before the check, a `request_id` that names a message of this task and of the route's `kind` is
        a repeat, answered with that message's ID and nothing written or woken; one that names a message of another
        task or kind is a 422; (M9) Postgres first, then the cluster's `RunMessage` of that name. inputs R6: with files,
        the lookup and the check run once before the uploads, which run outside any transaction, and again in the
        transaction that writes the message, its inputs and the command; a name another request took meanwhile is a
        422 with nothing written. M9 (R28): a task with a run takes a `RunMessage` of `spec` instead
        (`run_command`)."""

        def repeat_of(found: MessageRow) -> UUID:
            if found.task_id != task_id or found.kind != kind:
                raise HTTPException(
                    422, f'request_id {request_id} names a {found.kind} of task {found.task_id}, not a {kind}'
                )
            return found.id

        async def checked(tx: Tx) -> UUID | None:
            """The repeat's ID or None, then the check; a task Postgres doesn't hold, or one with a run, takes R28's
            path (`TakesRun`), with nothing written."""
            task = await tx.get_task(task_id)
            if task is None or task.run_uid is not None:
                raise TakesRun(task)
            if request_id is not None and (found := await tx.get_message(request_id)) is not None:
                return repeat_of(found)
            await check(task, tx)
            return None

        message_id, command_id = request_id or uuid4(), uuid4()  # inputs R6: the message's ID before the uploads
        if request_id is not None:  # R25 (M9): R12's 404, then Postgres, then the cluster
            async with deps.store.transaction() as tx:
                task = await tx.get_task(task_id)
                held = await tx.get_message(request_id)
            recorded = task is not None
            if task is None:
                task = (await unrecorded(task_id)).task  # R12, R29: 404, or the run's answer
            if held is not None:
                return repeat_of(held)
            if await message_repeat(request_id, task_id, kind):
                return request_id
            if not recorded:  # a task with a run that Postgres holds: `checked` raises `TakesRun`
                return await run_command(task, False, message_id, kind, check, spec, files)
        rows: list[InputRow] = []
        try:
            if files:
                async with deps.store.transaction() as tx:
                    repeated = await checked(tx)
                if repeated is not None:
                    return repeated
                rows = await upload(task_id, message_id, files)
            async with deps.store.transaction() as tx:
                repeated = await checked(tx)
                if repeated is not None:
                    return repeated
                await tx.insert_message(message(message_id))
                for row in rows:
                    await tx.insert_input(row)
                body = command(message_id, command_id)
                await tx.insert_outbox(
                    OutboxRow(
                        command_id=command_id,
                        task_id=task_id,
                        type=body.type,  # type: ignore[attr-defined]
                        body=body.model_dump(mode='json'),
                        created_at=deps.now(),
                    )
                )
        except InputNameTakenError as e:  # inputs R6: two replies at once
            raise HTTPException(422, str(e)) from None
        except TakesRun as e:
            if e.task is not None:
                return await run_command(e.task, True, message_id, kind, check, spec, files)
            task = (await unrecorded(task_id)).task  # R12, R29: 404, or the run's answer
            return await run_command(task, False, message_id, kind, check, spec, files)
        deps.outbox.wake()
        return message_id

    async def run_command(
        task: TaskRow,
        recorded: bool,
        message_id: UUID,
        kind: str,
        check: Callable[[TaskRow, Tx], Any],
        spec: Mapping[str, Any],
        files: Sequence[NewFile],
    ) -> UUID:
        """R28 (D24, D25): a task with a run, one whose `run_uid` Postgres holds or one Postgres doesn't hold (R29),
        after R25's lookup and R12's 404: the route's checks on the record, or on R29's state, then a reply's files
        under the message's ID (inputs D18), then the run's `get`, then the `RunMessage` named by the message's ID,
        with the run's label and an owner reference to it. Nothing is written in Postgres. A recorded task whose run
        the `get` doesn't find, or finds with another uid, gets 409; an unrecorded one whose run is refused or gone,
        R29's 404."""
        async with deps.store.transaction() as tx:
            await check(task, tx)
        rows = await upload(task.id, message_id, files) if files else []
        run = await get_object(RUNS, task.id)
        if not recorded:
            run_answer(task.id, run)  # R29's 404, for a run refused or gone
        elif run is None or (run.get('metadata') or {}).get('uid') != str(task.run_uid):
            raise HTTPException(409, f'the run of task {task.id} is gone')
        assert run is not None
        body = run_message(message_id, run, dict(spec) | {'type': kind, 'files': file_refs(rows) or None})
        await create(MESSAGES, body, lambda: message_repeat(message_id, task.id, kind))
        return message_id

    @app.get('/health')
    async def health() -> JSONResponse:
        """R3."""
        down = []
        try:
            await asyncio.wait_for(deps.store.ping(), 5)
        except Exception as e:
            log.warning('health: the database does not answer: %r', e)
            down.append('postgres')
        if not deps.broker.connected:
            down.append('rabbitmq')
        if down:
            return JSONResponse({'status': 'unavailable', 'down': down}, status_code=503)
        return JSONResponse({'status': 'ok', 'down': []})

    @app.post('/tasks', status_code=201)
    async def create_task(new: NewTask) -> Created:
        """R4 to R6 (M3): a task of the named playbook, or of the default one. R25: a `request_id` that names a task
        is a repeat, answered with its ID before R5's checks, and nothing written or woken; (M9) Postgres first, then
        the cluster's run of that name. inputs R6: with files, the lookup and R5's checks, then the uploads, outside
        any transaction, then the transaction, with the lookup again; inputs R5's checks can't refuse a new task, which
        holds no inputs yet. M9 (R27): with `FACTORY_API_RUNS` on, a `PlaybookRun` instead, its files under the task's
        own ID (inputs D18), and no row."""
        now = deps.now()
        task_id, message_id, command_id = new.request_id or uuid4(), uuid4(), uuid4()

        def checked() -> tuple[Playbook, JobTemplate | None]:
            with as_422():
                return check_task(new, deps.playbooks, default=deps.default_playbook, loader='the API')

        if new.request_id is not None:
            async with deps.store.transaction() as tx:
                task_held = await tx.get_task(new.request_id) is not None
                message_held = await tx.get_message(new.request_id) is not None
            if task_held or await run_repeat(new.request_id, message_held):
                return Created(id=new.request_id)
        if deps.runs:
            playbook, template = checked()
            rows = await upload(task_id, task_id, new.files) if new.files else []
            spec = {
                'playbook': playbook.name,
                'repo': new.repo,
                'ref': new.ref,
                'prompt': new.prompt,
                'template': template.model_dump(mode='json') if template is not None else None,
                'linearIssue': new.linear_issue,
                'source': new.source,
                'files': file_refs(rows) or None,
            }
            await create(RUNS, playbook_run(task_id, spec), lambda: run_repeat(task_id))
            return Created(id=task_id)
        rows = []
        if new.files:
            checked()
            rows = await upload(task_id, message_id, new.files)
        async with deps.store.transaction() as tx:
            if new.request_id is not None and await tx.get_task(new.request_id) is not None:
                return Created(id=new.request_id)
            playbook, template = checked()
            command = c.TaskCreated(command_id=command_id, task_id=task_id, sent_at=now, source=new.source)
            await tx.insert_task(
                TaskRow(
                    id=task_id,
                    repo=new.repo,
                    ref=template.ref if template is not None else new.ref,
                    playbook=playbook.name,
                    template=template.model_dump(mode='json') if template is not None else None,
                    state='running',
                    source=new.source,
                    linear_issue=new.linear_issue,  # linear R40: written once, here (store R21)
                    created_at=now,
                    updated_at=now,
                )
            )
            await tx.insert_message(
                MessageRow(
                    id=message_id, task_id=task_id, kind='prompt', text=new.prompt, source=new.source, created_at=now
                )
            )
            for row in rows:
                await tx.insert_input(row)
            await tx.insert_outbox(
                OutboxRow(
                    command_id=command_id,
                    task_id=task_id,
                    type=command.type,
                    body=command.model_dump(mode='json'),
                    created_at=now,
                )
            )
        deps.outbox.wake()
        return Created(id=task_id)

    @app.get('/tasks')
    async def list_tasks(
        state: Annotated[list[c.TaskState] | None, Query()] = None,
        id_prefix: Annotated[str | None, Query(pattern=r'^[0-9a-fA-F-]{1,36}$')] = None,
        limit: Annotated[int, Query(ge=1, le=500)] = 50,
    ) -> list[TaskSummary]:
        """R7; (M9, R29) only the tasks Postgres holds."""
        async with deps.store.transaction() as tx:
            tasks = await tx.list_tasks(states=state or (), id_prefix=id_prefix, limit=limit)
            latest = await tx.latest_jobs([t.id for t in tasks])
        return [task_summary(t, latest.get(t.id)) for t in tasks]

    @app.get('/tasks/{task_id}')
    async def get_task(task_id: UUID) -> TaskDetail:
        """R8: the task and its timeline in one read-only transaction, one snapshot (store R27); (M9) R29's answer for
        a task Postgres doesn't hold."""
        return await current(task_id)

    async def check_idle(task: TaskRow, tx: Tx) -> None:
        """R9, R10: no job queued or running."""
        if busy(await tx.jobs_of_task(task.id)):
            raise HTTPException(409, f'a job of task {task.id} is queued or running')

    @app.post('/tasks/{task_id}/messages', status_code=202)
    async def reply(task_id: UUID, new: NewMessage) -> Created:
        """R9: 409 unless the task can take a reply (a task is `running` while a decision is due, orchestrator R30);
        422 when the job it would start fails R5 (a task that carries a job template: the reply is its next job's
        prompt), or for a reply above 64 KiB of UTF-8; then inputs R5's checks of its files."""

        async def check(task: TaskRow, tx: Tx) -> None:
            if task.state not in ('done', 'failed', 'waiting'):
                raise HTTPException(409, f'task {task_id} is {task.state}: a reply waits for its end')
            await check_idle(task, tx)
            with as_422():
                check_reply(task, new.text)
                if new.files:
                    files = [(file.name, len(file.content)) for file in new.files]
                    check_inputs(await tx.inputs_of_task(task_id), files)

        message_id = await store_command(
            task_id,
            new.request_id,
            'reply',
            check,
            lambda mid: MessageRow(
                id=mid, task_id=task_id, kind='reply', text=new.text, source=new.source, created_at=deps.now()
            ),
            lambda mid, cid: c.UserMessage(
                command_id=cid, task_id=task_id, sent_at=deps.now(), source=new.source, user_message_id=mid
            ),
            {'text': new.text, 'source': new.source},
            new.files,
        )
        return Created(id=message_id)

    @app.post('/tasks/{task_id}/approvals', status_code=202)
    async def approve(task_id: UUID, new: NewApproval) -> Created:
        """R10 (D15): 409 unless the task waits, with no job queued or running, and its newest question names a job
        to approve; the orchestrator hands it to the router (orchestrator R9)."""

        async def check(task: TaskRow, tx: Tx) -> None:
            with as_422():
                check_text(new.text, 'the text')
            if task.state != 'waiting':
                raise HTTPException(409, f'task {task_id} is {task.state}: an approval answers a question it waits on')
            await check_idle(task, tx)
            question = newest_question(await tx.messages_of_task(task.id))
            if question is None or question.approves_job_id is None:
                raise HTTPException(
                    409, f'the question task {task_id} waits on names no job to approve: reply to it instead'
                )

        message_id = await store_command(
            task_id,
            new.request_id,
            'approval',
            check,
            lambda mid: MessageRow(
                id=mid,
                task_id=task_id,
                kind='approval',
                text=new.text,
                approved=new.approved,
                source=new.source,
                created_at=deps.now(),
            ),
            lambda mid, cid: c.Approval(
                command_id=cid,
                task_id=task_id,
                sent_at=deps.now(),
                source=new.source,
                user_message_id=mid,
                approved=new.approved,
            ),
            {'text': new.text, 'approved': new.approved, 'source': new.source},
        )
        return Created(id=message_id)

    @app.post('/tasks/{task_id}/cancel', status_code=202)
    async def cancel(task_id: UUID, new: NewCancel) -> Created:
        """R11."""

        async def check(task: TaskRow, tx: Tx) -> None:
            with as_422():
                check_text(new.reason, 'the reason')
            if task.state == 'cancelled':
                raise HTTPException(409, f'task {task_id} is cancelled already')

        message_id = await store_command(
            task_id,
            new.request_id,
            'cancel',
            check,
            lambda mid: MessageRow(
                id=mid, task_id=task_id, kind='cancel', text=new.reason or '', source=new.source, created_at=deps.now()
            ),
            lambda mid, cid: c.Cancel(
                command_id=cid, task_id=task_id, sent_at=deps.now(), source=new.source, reason=new.reason
            ),
            {'text': new.reason, 'source': new.source},
        )
        return Created(id=message_id)

    @app.get('/tasks/{task_id}/decisions')
    async def decisions(task_id: UUID) -> list[DecisionDetail]:
        """R23 (M3): the task's decisions in order, with their input and their output or failure (`srt replay`); (M9)
        none for a task Postgres doesn't hold whose run R29 answers."""
        async with deps.store.transaction() as tx:
            task = await tx.get_task(task_id)
            rows = await tx.decisions_of_task(task_id) if task is not None else None
        if rows is None:
            await unrecorded(task_id)
            return []
        return [decision_detail(row) for row in rows]

    @app.get('/queues')
    async def queues() -> Queues:
        """R14: first the jobs waiting to start, the jobs recorded `queued` in Postgres (D23); then the broker's
        queues, from the management API."""
        async with deps.store.transaction(read_only=True) as tx:
            queued = await tx.count_queued_jobs()
        views = [  # R14: the name `jobs.default`
            QueueView(name='jobs.default', exists=True, messages_ready=queued, messages_unacknowledged=0, consumers=0)
        ]
        try:
            for name in QUEUES:
                info = await deps.management.queue(name)
                views.append(
                    QueueView(
                        name=name,
                        exists=info is not None,
                        messages_ready=info.messages_ready if info else 0,
                        messages_unacknowledged=info.messages_unacknowledged if info else 0,
                        consumers=info.consumers if info else 0,
                    )
                )
        except ManagementUnavailableError as e:
            raise HTTPException(503, str(e)) from e
        return Queues(queues=views)

    @app.get('/sessions/{session_id}')
    async def session_files(session_id: UUID) -> list[SessionFile]:
        """R26 (D21): the session's files, the transcript first, each with its path and its size."""
        with session_answers():
            files = await deps.storage.session_files(session_id)
        return [SessionFile(path=file.path, bytes=file.size) for file in files]

    @app.get('/sessions/{session_id}/files/{path:path}')
    async def session_file(session_id: UUID, path: str) -> Response:
        """R26 (D21): one file of the listing, whole."""
        with session_answers():
            data = await deps.storage.read_session_file(session_id, path)
        return Response(data, media_type='application/octet-stream')

    async def followed(task_id: UUID) -> UUID:
        """R15's 404, before the stream starts; (M9) R29's for a task Postgres doesn't hold."""
        async with deps.store.transaction() as tx:
            task = await tx.get_task(task_id)
        if task is None:
            await unrecorded(task_id)
        return task_id

    async def status_items(task_id: UUID, cursor: Cursor) -> list[Item] | None:
        """R30: one read of a followed task's rows of `status_events` from the cursor's `seq` on, each a valid event
        once (R20), and while Postgres doesn't hold the task one `get` of its run; None once the run is refused or
        gone, which ends the stream. A read that fails is logged, and the next one tries again; one of the rows that
        fails gets no run either, since it can't tell whether Postgres holds the task."""
        items: list[Item] = []
        try:
            async with deps.store.transaction(read_only=True) as tx:
                cursor.recorded = cursor.recorded or await tx.get_task(task_id) is not None
                rows = await tx.status_events_of_task(task_id, cursor.next_seq) if cursor.recorded else []
        except Exception as e:
            log.warning('the status events of task %s could not be read, again in 1 s: %r', task_id, e)
            return items
        for row in rows:
            item = status_item(row)
            if item is not None:
                items.append(item)
            cursor.next_seq = row.seq + 1
        if cursor.recorded:
            return items
        try:
            run = await deps.cluster.get(RUNS, str(task_id))
        except ClusterError as e:
            log.warning('the run of task %s could not be read, again in 1 s: %s', task_id, e)
            return items
        if run is None or run_refusal(run) is not None:
            log.info('the run of task %s is refused or gone: its stream ends', task_id)
            return None
        return items

    @app.get('/tasks/{task_id}/events', response_class=EventSourceResponse)
    async def events(
        task_id: UUID = Depends(followed),  # noqa: B008 (a closure: an Annotated string wouldn't resolve)
    ) -> AsyncIterator[ServerSentEvent]:
        """R15 to R20: bound first, then `state`, then the task's job events as they arrive; no replay, no `id:`.
        FastAPI sends a comment every 15 seconds on an idle stream (R18). M9 (R30): beside them, the task's status
        events from Postgres, from the `state`'s `status_seq` on, in `seq` order and each once, read at least once a
        second; a new `state` (R19) moves the stream on to its `status_seq`. A task not yet recorded is answered from
        its run, and its stream ends once the run is refused or gone."""
        loop = asyncio.get_running_loop()
        stream = await deps.hub.open(task_id)
        try:
            cursor, due = Cursor(), loop.time()
            item: Item | None = STATE
            while True:
                if item is OVERFLOW:
                    yield ServerSentEvent(event='overflow', raw_data='{"reason": "10000 events behind"}')
                    return
                if item is STATE:
                    try:
                        state = await current(task_id)
                    except HTTPException as e:
                        if e.status_code != 404:
                            raise
                        log.info('the run of task %s is refused or gone: its stream ends', task_id)
                        return
                    cursor.next_seq = state.status_seq
                    yield ServerSentEvent(event='state', raw_data=state.model_dump_json())
                elif item is not None:
                    yield ServerSentEvent(event=item.kind, raw_data=item.data)
                if loop.time() >= due:
                    due = loop.time() + ev.STATUS_POLL_S
                    items = await status_items(task_id, cursor)
                    for status in items or ():
                        yield ServerSentEvent(event=status.kind, raw_data=status.data)
                    if items is None:
                        return
                item = await stream.next(due - loop.time())
        finally:
            deps.hub.close(stream)

    return app
