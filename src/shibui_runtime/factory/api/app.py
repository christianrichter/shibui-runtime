"""The API's endpoints (docs/specs/api.md R3 to R20; M3: R4 to R10 with playbooks, R23). The API names no playbook
(DESIGN.md principle 7): the default is a setting, and a playbook's front matter says whether its tasks carry a job
template (`task_template`, playbooks D7). M5: every route but `GET /health` asks for the token, in a middleware ahead
of the routing (api R24, `auth.py`). R25 (D19): the four writes take a client-chosen `request_id`, the new row's own
ID; a request whose `request_id` names a row that exists is a repeat, answered as the first was, with nothing
written. inputs R1 to R7: a new task and a reply take files, which the API puts into S3 before the transaction that
writes their message and their rows; a request's body is at most 28 MiB (`limits.py`). R26 (D21): a session's files,
listed and read from S3 one by one, for `srt session pull`."""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import logging
from collections.abc import AsyncIterator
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
from shibui_runtime.factory.api.auth import TokenMiddleware
from shibui_runtime.factory.api.events import OVERFLOW
from shibui_runtime.factory.api.events import STATE
from shibui_runtime.factory.api.events import EventHub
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
from shibui_runtime.factory.management import ManagementClient
from shibui_runtime.factory.management import ManagementUnavailableError
from shibui_runtime.factory.playbooks import DEFAULT_PLAYBOOK
from shibui_runtime.factory.playbooks import Playbook
from shibui_runtime.factory.repos import REPO_URLS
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
from shibui_runtime.factory.template import job_spec

log = logging.getLogger(__name__)

MAX_TEXT_BYTES = 64 * 1024  # R5 (M3), R9, R10, R11
QUEUES = (c.COMMANDS_QUEUE, c.RESULTS_QUEUE, c.DEAD_LETTER_QUEUE)  # R14: from the management API
MAX_TASK_FILES = 50  # inputs D7: a task's files, refused messages' included, at most 50 ...
MAX_TASK_FILE_BYTES = 100 * 1024 * 1024  # ... and at most 100 MiB in all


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


def check_template(template: JobTemplate, prompt: str | None = None) -> None:
    """R5 (and R9 for a reply, whose text is the prompt): each a 422 with its reason. The time limit of 3 hours is
    `Limits`'s, so the template's validation refuses it (D7)."""
    if template.repo not in REPO_URLS:
        raise HTTPException(422, f'repo {template.repo!r} is not one the worker knows: {", ".join(sorted(REPO_URLS))}')
    if template.pool != c.DEFAULT_POOL:
        raise HTTPException(422, f'pool {template.pool!r}: only {c.DEFAULT_POOL!r} exists before M6')
    try:
        job = job_spec(
            template,
            job_id=uuid4(),
            task_id=uuid4(),
            session=c.SessionSpec(mode='resume', source_session_id=uuid4()),
            created_at=datetime.now().astimezone(),
            prompt=prompt,
        )
    except ValidationError as e:
        raise HTTPException(422, f'the job spec does not validate: {e.errors()[0]["msg"]}') from e
    size = len(job.model_dump_json().encode())
    if size > c.MAX_SPEC_BYTES:  # D7, D22, R5
        raise HTTPException(422, f'the job spec is {size} bytes, above 256 KiB')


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


def check_text(text: str | None, what: str) -> None:
    if text is not None and len(text.encode()) > MAX_TEXT_BYTES:
        raise HTTPException(422, f'{what} is above 64 KiB of UTF-8')


def check_inputs(held: Sequence[InputRow], files: Sequence[NewFile]) -> None:
    """inputs R5: against the task's inputs (`held`, refused messages' included), each a 422 naming the first of the
    request's files the check refuses: first a name the task holds (inputs D5), then the task's limits (inputs D7),
    the 50 files before the 100 MiB."""
    names = {row.name for row in held}
    taken = next((file for file in files if file.name in names), None)
    if taken is not None:
        raise HTTPException(422, f'file {taken.name}: the task holds a file of that name already')
    count, total = len(held), sum(row.bytes for row in held)
    for file in files:
        count, total = count + 1, total + len(file.content)
        if count > MAX_TASK_FILES:
            raise HTTPException(422, f'file {file.name}: a task holds at most {MAX_TASK_FILES} files')
        if total > MAX_TASK_FILE_BYTES:
            raise HTTPException(422, f'file {file.name}: a task holds at most 100 MiB of files')


def task_template_of(new: NewTask, playbook: Playbook) -> JobTemplate | None:
    """R4, R5: the job template of a playbook with `task_template`, validated by the template's model; for any other
    playbook, none, and a template's field is refused (its templates declare them)."""
    if not playbook.front.task_template:
        given = new.template_fields()
        if given:
            raise HTTPException(
                422, f"playbook {playbook.name} declares its templates: {', '.join(given)} is a job template's field"
            )
        check_text(new.prompt, 'the prompt')
        return None
    # the playbook, the source, the Linear issue (linear R40), the request's ID (R25) and the files (inputs R1) are the
    # task's, not its job template's
    data = new.model_dump(exclude={'playbook', 'source', 'linear_issue', 'request_id', 'files'}, exclude_none=True)
    try:
        template = JobTemplate.model_validate(data)
    except ValidationError as e:
        problems = '; '.join(f'{".".join(map(str, err["loc"]))}: {err["msg"]}' for err in e.errors())
        raise HTTPException(422, f'the job template does not validate: {problems}') from None
    check_template(template)
    return template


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

    async def existing_task(task_id: UUID) -> TaskRow:
        async with deps.store.transaction() as tx:
            task = await tx.get_task(task_id)
        if task is None:
            raise HTTPException(404, f'no task {task_id}')
        return task

    async def upload(task_id: UUID, message_id: UUID, files: Sequence[NewFile]) -> list[InputRow]:
        """inputs R6: each file put at its key, in the request's order, from a thread and tried three times (worker
        R20); its size and SHA-256 the API's own (inputs D2). A put that still fails: 503, nothing written; the
        objects put before it stay for the bucket's lifecycle rule. Returns the rows to write with the message."""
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
        files: Sequence[NewFile] = (),
    ) -> UUID:
        """R9 to R12: the check on the committed state, then the message and its command in one transaction. R25: after
        R12's 404 and before the check, a `request_id` that names a message of this task and of the route's `kind` is
        a repeat, answered with that message's ID and nothing written or woken; one that names a message of another
        task or kind is a 422. inputs R6: with files, the lookup and the check run once before the uploads, which run
        outside any transaction, and again in the transaction that writes the message, its inputs and the command; a
        name another request took meanwhile is a 422 with nothing written."""

        async def checked(tx: Tx) -> UUID | None:
            """The 404, the repeat's ID or None, then the check."""
            task = await tx.get_task(task_id)
            if task is None:
                raise HTTPException(404, f'no task {task_id}')
            if request_id is not None and (found := await tx.get_message(request_id)) is not None:
                if found.task_id != task_id or found.kind != kind:
                    raise HTTPException(
                        422, f'request_id {request_id} names a {found.kind} of task {found.task_id}, not a {kind}'
                    )
                return found.id
            await check(task, tx)
            return None

        message_id, command_id = request_id or uuid4(), uuid4()  # inputs R6: the message's ID before the uploads
        rows: list[InputRow] = []
        if files:
            async with deps.store.transaction() as tx:
                repeated = await checked(tx)
            if repeated is not None:
                return repeated
            rows = await upload(task_id, message_id, files)
        try:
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
        deps.outbox.wake()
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
        is a repeat, answered with its ID before R5's checks, and nothing written or woken. inputs R6: with files, the
        lookup and R5's checks, then the uploads, outside any transaction, then the transaction, with the lookup
        again; inputs R5's checks can't refuse a new task, which holds no inputs yet."""
        now = deps.now()
        task_id, message_id, command_id = new.request_id or uuid4(), uuid4(), uuid4()

        async def repeated() -> bool:
            if new.request_id is None:
                return False
            async with deps.store.transaction() as tx:
                return await tx.get_task(new.request_id) is not None

        def checked() -> tuple[Playbook, JobTemplate | None]:
            name = new.playbook or deps.default_playbook
            playbook = deps.playbooks.get(name)
            if playbook is None:
                raise HTTPException(422, f'no playbook {name!r}: the API loaded {", ".join(sorted(deps.playbooks))}')
            if new.repo not in REPO_URLS:
                raise HTTPException(
                    422, f'repo {new.repo!r} is not one the worker knows: {", ".join(sorted(REPO_URLS))}'
                )
            return playbook, task_template_of(new, playbook)

        rows: list[InputRow] = []
        if new.files:
            if await repeated():
                return Created(id=task_id)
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
        """R7."""
        async with deps.store.transaction() as tx:
            tasks = await tx.list_tasks(states=state or (), id_prefix=id_prefix, limit=limit)
            latest = await tx.latest_jobs([t.id for t in tasks])
        return [task_summary(t, latest.get(t.id)) for t in tasks]

    @app.get('/tasks/{task_id}')
    async def get_task(task_id: UUID) -> TaskDetail:
        """R8: the task and its timeline in one read-only transaction, one snapshot (store R27)."""
        async with deps.store.transaction(read_only=True) as tx:
            task = await tx.get_task(task_id)
            if task is None:
                raise HTTPException(404, f'no task {task_id}')
            return await timeline(tx, task)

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
            if task.template is not None:
                check_template(JobTemplate.model_validate(task.template), prompt=new.text)
            else:
                check_text(new.text, 'the reply')
            if new.files:
                check_inputs(await tx.inputs_of_task(task_id), new.files)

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
            new.files,
        )
        return Created(id=message_id)

    @app.post('/tasks/{task_id}/approvals', status_code=202)
    async def approve(task_id: UUID, new: NewApproval) -> Created:
        """R10 (D15): 409 unless the task waits, with no job queued or running, and its newest question names a job
        to approve; the orchestrator hands it to the router (orchestrator R9)."""

        async def check(task: TaskRow, tx: Tx) -> None:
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
        )
        return Created(id=message_id)

    @app.post('/tasks/{task_id}/cancel', status_code=202)
    async def cancel(task_id: UUID, new: NewCancel) -> Created:
        """R11."""

        async def check(task: TaskRow, tx: Tx) -> None:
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
        )
        return Created(id=message_id)

    @app.get('/tasks/{task_id}/decisions')
    async def decisions(task_id: UUID) -> list[DecisionDetail]:
        """R23 (M3): the task's decisions in order, with their input and their output or failure (`srt replay`)."""
        async with deps.store.transaction() as tx:
            task = await tx.get_task(task_id)
            if task is None:
                raise HTTPException(404, f'no task {task_id}')
            rows = await tx.decisions_of_task(task_id)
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

    @app.get('/tasks/{task_id}/events', response_class=EventSourceResponse)
    async def events(
        task: TaskRow = Depends(existing_task),  # noqa: B008 (a closure: an Annotated string wouldn't resolve)
    ) -> AsyncIterator[ServerSentEvent]:
        """R15 to R20: bound first, then `state`, then the task's events as they arrive; no replay, no `id:`.
        FastAPI sends a comment every 15 seconds on an idle stream (R18)."""
        stream = await deps.hub.open(task.id)
        try:
            item = STATE
            while True:
                if item is OVERFLOW:
                    yield ServerSentEvent(event='overflow', raw_data='{"reason": "10000 events behind"}')
                    return
                if item is STATE:
                    async with deps.store.transaction(read_only=True) as tx:  # R8, store R27: one snapshot
                        current = await tx.get_task(task.id)
                        assert current is not None
                        state = await timeline(tx, current)
                    yield ServerSentEvent(event='state', raw_data=state.model_dump_json())
                else:
                    yield ServerSentEvent(event=item.kind, raw_data=item.data)
                item = await stream.queue.get()
        finally:
            deps.hub.close(stream)

    return app
