"""The API's endpoints (docs/specs/api.md R3 to R20; M3: R4 to R10 with playbooks, R23). The API names no playbook
(DESIGN.md principle 7): the default is a setting, and a playbook's front matter says whether its tasks carry a job
template (`task_template`, playbooks D7). M5: every route but `GET /health` asks for the token, in a middleware ahead
of the routing (api R24, `auth.py`). R25 (D19): the four writes take a client-chosen `request_id`, the new row's own
ID; a request whose `request_id` names a row that exists is a repeat, answered as the first was, with nothing
written. inputs R1 to R7: a new task and a reply take files, which the API puts into S3 before the transaction that
writes their message and their rows; a request's body is at most 28 MiB (`limits.py`). R26 (D21): a session's files,
listed and read from S3 one by one, for `srt session pull`.

M9 (D24 to D29, R25, R27 to R30): a new task is a `PlaybookRun`, and a reply, an approval or a cancel a `RunMessage`,
which the API creates through its Kubernetes client (`k8s.py`); it writes no row. A task made before runs takes no
input (R28's 409). R25's lookup reads Postgres, then the cluster. A task Postgres doesn't hold is answered from its run
(R29). A stream reads its task's status events from Postgres itself (R30); its job events come from the broker.

M10 (D31, R33): a task's playbook is a built-in one, loaded at start, or else the record's current version of its name,
read from Postgres and loaded with the playbooks' loader once per version (`playbooks/files.py`, orchestrator R58);
until M10's cleanup a mounted folder, loaded at start, is a name's playbook without one."""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import logging
from collections.abc import AsyncIterator
from collections.abc import Awaitable
from collections.abc import Callable
from collections.abc import Collection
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
from shibui_runtime.factory.playbooks.files import check_playbook_files
from shibui_runtime.factory.storage import MissingObjectError
from shibui_runtime.factory.storage import Storage
from shibui_runtime.factory.storage import StorageError
from shibui_runtime.factory.store import DecisionRow
from shibui_runtime.factory.store import InputRow
from shibui_runtime.factory.store import JobRow
from shibui_runtime.factory.store import MessageRow
from shibui_runtime.factory.store import Store
from shibui_runtime.factory.store import TaskRow
from shibui_runtime.factory.store import Tx
from shibui_runtime.factory.store import busy
from shibui_runtime.factory.store import newest_question

log = logging.getLogger(__name__)

QUEUES = (c.DEAD_LETTER_QUEUE,)  # R14: from the management API


class ApiBroker(Protocol):
    @property
    def connected(self) -> bool: ...

    async def bind(self, task_id: UUID) -> None: ...

    async def unbind(self, task_id: UUID) -> None: ...


@dataclass
class Deps:
    store: Store
    broker: ApiBroker
    hub: EventHub
    management: ManagementClient
    now: Callable[[], datetime]
    builtins: Mapping[str, Playbook] = field(default_factory=dict)  # R2 (M3): the image's, loaded at start
    default_playbook: str = DEFAULT_PLAYBOOK  # R4: FACTORY_DEFAULT_PLAYBOOK
    storage: Storage = field(kw_only=True)  # inputs R2, R6; R26: the bucket, with the workers' identity
    cluster: Cluster = field(kw_only=True)  # R32 (M9): the runs and their messages
    # R2, R33 (M10, D31): until M10's cleanup the workspace's mounted folders, loaded at start
    mounted: Mapping[str, Playbook] = field(default_factory=dict, kw_only=True)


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


def unknown_playbook(name: str, builtins: Collection[str], mounted: Collection[str], recorded: Collection[str]) -> str:
    """R5, R33 (M10): the reason for a playbook the API doesn't have, naming the built-ins, until M10's cleanup the
    mounted folders, and the names the record holds with a current version."""
    groups = {'built-in': builtins, 'mounted folders': mounted, 'recorded': recorded}
    listed = '; '.join(f'{group}: {", ".join(sorted(names)) or "none"}' for group, names in groups.items())
    return f'no playbook {name!r}: {listed}'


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


@dataclass
class Cursor:
    """R30: where a stream stands in its task's status events, and whether Postgres holds the task yet."""

    next_seq: int = 0
    recorded: bool = False


def create_app(deps: Deps, *, token: str) -> FastAPI:
    """The app, asking every client for `token` (R24), which it holds as Starlette's `Secret`, out of any repr."""
    app = FastAPI(title='The software factory')
    app.add_middleware(BodyLimitMiddleware)  # inputs R3: right after the token's check
    app.add_middleware(TokenMiddleware, token=Secret(token))  # R24: ahead of the routing, and of the body's limit
    recorded: dict[tuple[str, str], Playbook] = {}  # R33: each recorded version loaded, by name and version

    async def task_playbook(name: str) -> Playbook:
        """R5, R33 (M10, D31): the playbook a task names, or the default one. A built-in's name reads nothing. Any other
        reads, in one read-only transaction, its row of `playbooks`, unless the name isn't R1's pattern, which has none
        (orchestrator R58 records no such name), and the current version's files when memory doesn't hold that
        version. A current version is the one memory holds, or else loaded from its files as orchestrator R58 loads a
        `Playbook`'s and kept; one that fails isn't kept. A name without a current version, or one whose version fails,
        is until M10's cleanup the mounted folder of that name. Else a `CheckError`: a version that fails names the
        loader's first failure; a name with neither, the built-ins, the mounted folders and the recorded names
        (`current_playbooks`, read only then). Nothing is written; a database failure, or the loader's `RuntimeError`,
        is not caught (500, as R25's read)."""
        builtin = deps.builtins.get(name)
        if builtin is not None:
            return builtin
        held: Playbook | None = None
        files: Mapping[str, str] | None = None
        names: list[str] = []
        async with deps.store.transaction(read_only=True) as tx:
            row = await tx.get_playbook(name) if c.NAME_PATTERN.fullmatch(name) else None
            version = row.version if row is not None else None
            if version is not None:
                held = recorded.get((name, version))
                if held is None:
                    stored = await tx.get_playbook_version(name, version)
                    assert stored is not None  # 0014's foreign key (store R38)
                    files = stored.files
            elif name not in deps.mounted:
                names = [current.name for current in await tx.current_playbooks()]
        if held is not None:
            return held
        if version is not None and files is not None:
            loaded = check_playbook_files(name, files, deps.builtins)
            if isinstance(loaded, Playbook):
                recorded[name, version] = loaded
                return loaded
            if name not in deps.mounted:
                raise CheckError(f'playbook {name!r}: its recorded version {version} fails its checks: {loaded}')
        mounted = deps.mounted.get(name)
        if mounted is None:
            raise CheckError(unknown_playbook(name, deps.builtins, deps.mounted, names))
        return mounted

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
        objects put before it stay for the bucket's lifecycle rule. Returns the rows whose references the run or the
        message names (M9, inputs D18)."""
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

    async def post_input(
        task_id: UUID,
        request_id: UUID | None,
        kind: str,
        check: Callable[[TaskRow, Tx], Any],
        spec: Mapping[str, Any],
        files: Sequence[NewFile] = (),
    ) -> UUID:
        """R9 to R12, R25, R28: R12's 404, or R29's answer from the run, for a task Postgres doesn't hold; then R25's
        repeat from Postgres, a message of this task and of the route's `kind` answered with its ID and nothing
        written or created, one of another task or kind a 422; then, for a task Postgres holds without a run, one made
        before runs, a 409, before R9 to R11's checks, any upload and any cluster call, with nothing written; then
        R25's lookup of the cluster's `RunMessage` of that name; then R28's `RunMessage` (`run_command`)."""
        async with deps.store.transaction(read_only=True) as tx:
            task = await tx.get_task(task_id)
            held = await tx.get_message(request_id) if request_id is not None else None
        recorded = task is not None
        if task is None:
            task = (await unrecorded(task_id)).task  # R12, R29: 404, or the run's answer
        if held is not None:  # R25: a write the API took, a run's or one from before runs
            if held.task_id != task_id or held.kind != kind:
                raise HTTPException(
                    422, f'request_id {request_id} names a {held.kind} of task {held.task_id}, not a {kind}'
                )
            return held.id
        if recorded and task.run_uid is None:  # R28
            raise HTTPException(409, f'task {task_id} was made before runs: it takes no reply, approval or cancel')
        if request_id is not None and await message_repeat(request_id, task_id, kind):  # R25 (M9): the cluster
            return request_id
        return await run_command(task, recorded, request_id or uuid4(), kind, check, spec, files)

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
        """R4, R5, R27 (M3, M9): a `PlaybookRun` of the named playbook, or of the default one, its files under the
        task's own ID (inputs D18), and no row. R25: a `request_id` that names a task is a repeat, answered with its ID
        before R5's checks, with nothing created; Postgres first, then the cluster's run of that name. inputs R6: R5's
        checks, then the uploads, then the run. M10 (R33): R5's playbook is `task_playbook`'s, then `check_task`'s other
        checks."""
        task_id = new.request_id or uuid4()
        if new.request_id is not None:
            async with deps.store.transaction(read_only=True) as tx:
                task_held = await tx.get_task(new.request_id) is not None
                message_held = await tx.get_message(new.request_id) is not None
            if task_held or await run_repeat(new.request_id, message_held):
                return Created(id=new.request_id)
        with as_422():
            name = new.playbook or deps.default_playbook  # R4: the default for none, or an empty name
            chosen = await task_playbook(name)
            playbook, template = check_task(new, {name: chosen}, default=deps.default_playbook, loader='the API')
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

        message_id = await post_input(
            task_id, new.request_id, 'reply', check, {'text': new.text, 'source': new.source}, new.files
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

        spec = {'text': new.text, 'approved': new.approved, 'source': new.source}
        message_id = await post_input(task_id, new.request_id, 'approval', check, spec)
        return Created(id=message_id)

    @app.post('/tasks/{task_id}/cancel', status_code=202)
    async def cancel(task_id: UUID, new: NewCancel) -> Created:
        """R11."""

        async def check(task: TaskRow, tx: Tx) -> None:
            with as_422():
                check_text(new.reason, 'the reason')
            if task.state == 'cancelled':
                raise HTTPException(409, f'task {task_id} is cancelled already')

        message_id = await post_input(
            task_id, new.request_id, 'cancel', check, {'text': new.reason, 'source': new.source}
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
        """R14: first the jobs waiting to start, the jobs recorded `queued` in Postgres (D23); then the dead letters,
        from the management API."""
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
        gone, which ends the stream. A read that fails is logged, and the next one tries again; a read of the rows that
        fails gets no run (R30)."""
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
