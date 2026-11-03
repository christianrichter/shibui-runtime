"""The API's endpoints (docs/specs/api.md R3 to R20)."""

from __future__ import annotations

import asyncio
import contextlib
import logging
from collections.abc import AsyncIterator
from collections.abc import Callable
from dataclasses import dataclass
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
from fastapi.responses import JSONResponse
from fastapi.sse import EventSourceResponse
from fastapi.sse import ServerSentEvent
from pydantic import BaseModel
from pydantic import ValidationError

from shibui_runtime.factory import contracts as c
from shibui_runtime.factory.api.events import OVERFLOW
from shibui_runtime.factory.api.events import STATE
from shibui_runtime.factory.api.events import EventHub
from shibui_runtime.factory.api.models import Created
from shibui_runtime.factory.api.models import JobView
from shibui_runtime.factory.api.models import MessageView
from shibui_runtime.factory.api.models import NewApproval
from shibui_runtime.factory.api.models import NewCancel
from shibui_runtime.factory.api.models import NewMessage
from shibui_runtime.factory.api.models import NewTask
from shibui_runtime.factory.api.models import Queues
from shibui_runtime.factory.api.models import QueueView
from shibui_runtime.factory.api.models import TaskDetail
from shibui_runtime.factory.api.models import TaskSummary
from shibui_runtime.factory.api.outbox import Outbox
from shibui_runtime.factory.management import ManagementClient
from shibui_runtime.factory.management import ManagementUnavailableError
from shibui_runtime.factory.store import ACTIVE_JOB_STATES
from shibui_runtime.factory.store import MessageRow
from shibui_runtime.factory.store import OutboxRow
from shibui_runtime.factory.store import Store
from shibui_runtime.factory.store import TaskRow
from shibui_runtime.factory.store import Tx
from shibui_runtime.factory.template import JobTemplate
from shibui_runtime.factory.template import render_job
from shibui_runtime.factory.worker.repo import REPO_URLS

log = logging.getLogger(__name__)

MAX_TIMEOUT_S = 10_800  # D7, R5: 3 hours; the starter's deadline is 4.5 (starter D2)
MAX_SPEC_BYTES = 1024 * 1024  # D5, D7, R5
MAX_TEXT_BYTES = 64 * 1024  # R10, R11
QUEUES = (c.jobs_queue(), c.COMMANDS_QUEUE, c.RESULTS_QUEUE, c.DEAD_LETTER_QUEUE)  # R14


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


def check_template(template: JobTemplate, prompt: str | None = None) -> None:
    """R5 (and R9 for a reply, whose text is the prompt): each a 422 with its reason."""
    if template.repo not in REPO_URLS:
        raise HTTPException(422, f'repo {template.repo!r} is not one the worker knows: {", ".join(sorted(REPO_URLS))}')
    if template.pool != c.DEFAULT_POOL:
        raise HTTPException(422, f'pool {template.pool!r}: only {c.DEFAULT_POOL!r} exists before M6')
    if template.limits.timeout_s > MAX_TIMEOUT_S:
        raise HTTPException(422, f'limits.timeout_s {template.limits.timeout_s} is above {MAX_TIMEOUT_S} (3 hours)')
    try:
        job = render_job(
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
    if size > MAX_SPEC_BYTES:
        raise HTTPException(422, f'the job spec is {size} bytes, above 1 MiB (prompts in S3 come later, api D5)')


def check_text(text: str | None, what: str) -> None:
    if text is not None and len(text.encode()) > MAX_TEXT_BYTES:
        raise HTTPException(422, f'{what} is above 64 KiB of UTF-8')


async def timeline(tx: Tx, task: TaskRow) -> TaskDetail:
    """R8."""
    jobs = await tx.jobs_of_task(task.id)
    messages = await tx.messages_of_task(task.id)
    summary = TaskSummary.of(task, jobs[-1] if jobs else None)
    return TaskDetail(
        **summary.model_dump(),
        template=task.template,
        jobs=[JobView.of(j) for j in jobs],
        messages=[MessageView.of(m) for m in messages],
    )


def create_app(deps: Deps, *, start_outbox: bool = True) -> FastAPI:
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

    async def existing_task(task_id: UUID) -> TaskRow:
        async with deps.store.transaction() as tx:
            task = await tx.get_task(task_id)
        if task is None:
            raise HTTPException(404, f'no task {task_id}')
        return task

    async def store_command(
        task_id: UUID,
        check: Callable[[TaskRow, Tx], Any],
        message: Callable[[UUID], MessageRow],
        command: Callable[[UUID, UUID], BaseModel],
    ) -> UUID:
        """R9 to R12: the check on the committed state, then the message and its command in one transaction."""
        async with deps.store.transaction() as tx:
            task = await tx.get_task(task_id)
            if task is None:
                raise HTTPException(404, f'no task {task_id}')
            await check(task, tx)
            message_id, command_id = uuid4(), uuid4()
            await tx.insert_message(message(message_id))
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
        """R4 to R6."""
        template = JobTemplate.model_validate(new.model_dump(exclude={'source'}))
        check_template(template)
        now = deps.now()
        task_id, command_id = uuid4(), uuid4()
        command = c.TaskCreated(command_id=command_id, task_id=task_id, sent_at=now, source=new.source)
        async with deps.store.transaction() as tx:
            await tx.insert_task(
                TaskRow(
                    id=task_id,
                    repo=template.repo,
                    ref=template.ref,
                    # until the API takes a playbook (api R4, M3's next MR): M2's job template, which the playbook
                    # `job` runs, as migration 0002 made of M2's tasks (store R18)
                    playbook='job',
                    template=template.model_dump(mode='json'),
                    state='running',
                    source=new.source,
                    created_at=now,
                    updated_at=now,
                )
            )
            await tx.insert_message(
                MessageRow(
                    id=uuid4(), task_id=task_id, kind='prompt', text=template.prompt, source=new.source, created_at=now
                )
            )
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
        return [TaskSummary.of(t, latest.get(t.id)) for t in tasks]

    @app.get('/tasks/{task_id}')
    async def get_task(task_id: UUID) -> TaskDetail:
        """R8."""
        async with deps.store.transaction() as tx:
            task = await tx.get_task(task_id)
            if task is None:
                raise HTTPException(404, f'no task {task_id}')
            return await timeline(tx, task)

    @app.post('/tasks/{task_id}/messages', status_code=202)
    async def reply(task_id: UUID, new: NewMessage) -> Created:
        """R9: 409 unless the task can take a reply; 422 when the job it would start fails R5."""

        async def check(task: TaskRow, tx: Tx) -> None:
            jobs = await tx.jobs_of_task(task.id)
            if task.state not in ('done', 'failed', 'waiting'):
                raise HTTPException(409, f'task {task_id} is {task.state}: a reply waits for its end')
            if any(j.state in ACTIVE_JOB_STATES for j in jobs):
                raise HTTPException(409, f'a job of task {task_id} is queued or running')
            if any(j.second_run_going for j in jobs):
                raise HTTPException(409, f'the second run of a job of task {task_id} is still going')
            check_template(JobTemplate.model_validate(task.template), prompt=new.text)

        message_id = await store_command(
            task_id,
            check,
            lambda mid: MessageRow(
                id=mid, task_id=task_id, kind='reply', text=new.text, source=new.source, created_at=deps.now()
            ),
            lambda mid, cid: c.UserMessage(
                command_id=cid, task_id=task_id, sent_at=deps.now(), source=new.source, user_message_id=mid
            ),
        )
        return Created(id=message_id)

    @app.post('/tasks/{task_id}/approvals', status_code=202)
    async def approve(task_id: UUID, new: NewApproval) -> Created:
        """R10: stored; in M2 it changes nothing."""
        check_text(new.text, 'the text')

        async def check(task: TaskRow, tx: Tx) -> None:
            if task.state == 'cancelled':
                raise HTTPException(409, f'task {task_id} is cancelled')

        message_id = await store_command(
            task_id,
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
        check_text(new.reason, 'the reason')

        async def check(task: TaskRow, tx: Tx) -> None:
            if task.state == 'cancelled':
                raise HTTPException(409, f'task {task_id} is cancelled already')

        message_id = await store_command(
            task_id,
            check,
            lambda mid: MessageRow(
                id=mid, task_id=task_id, kind='cancel', text=new.reason or '', source=new.source, created_at=deps.now()
            ),
            lambda mid, cid: c.Cancel(
                command_id=cid, task_id=task_id, sent_at=deps.now(), source=new.source, reason=new.reason
            ),
        )
        return Created(id=message_id)

    @app.get('/queues')
    async def queues() -> Queues:
        """R14."""
        views = []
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
                    async with deps.store.transaction() as tx:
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
