"""A task as the Linear adapter reads it (docs/specs/linear.md R16 to R23, D15): `GET /tasks/{id}`, over HTTP like the
TUI, one task at a time; the adapter reads the session's linked tasks and the issue's, which are few. Any read that
fails, however it fails, is R8's: the prompt that needed it stays unhandled and is tried again at the next tick.

Only the fields the prompts need are taken from the API's timeline (api R8); the rest is ignored."""

from __future__ import annotations

from datetime import datetime
from typing import Any
from uuid import UUID

from pydantic import BaseModel
from pydantic import ConfigDict
from pydantic import ValidationError

from shibui_runtime.factory.client.api import ApiClient
from shibui_runtime.factory.client.api import ApiError
from shibui_runtime.factory.client.api import ApiUnavailableError

UNFINISHED = ('running', 'waiting')  # D19: an unfinished task
ENDED = ('done', 'failed', 'cancelled')


class FailsForNowError(Exception):
    """R8: the prompt stays unhandled, holds back its session's later prompts, and is tried again at the next tick."""


class _View(BaseModel):
    model_config = ConfigDict(extra='ignore')


class JobView(_View):
    id: UUID
    template: str | None = None
    state: str
    result: dict[str, Any] | None = None


class MessageView(_View):
    id: UUID
    kind: str
    created_at: datetime
    approves_job_id: UUID | None = None


class TaskView(_View):
    """A task's state, its end, its spec, its jobs and its messages, as `GET /tasks/{id}` gives them."""

    id: UUID
    repo: str
    state: str
    ended_at: datetime | None = None
    spec: str | None = None
    linear_issue: str | None = None
    jobs: list[JobView] = []
    messages: list[MessageView] = []

    @property
    def short(self) -> str:
        """store D2: the first 8 hex digits."""
        return str(self.id)[:8]

    def newest_question(self) -> MessageView | None:
        """R18a: the question the task waits on, its newest."""
        questions = [m for m in self.messages if m.kind == 'question']
        return questions[-1] if questions else None

    def mr_urls(self) -> list[str]:
        """R23: the MRs of the task's finished `implement` jobs, oldest first."""
        urls = []
        for job in self.jobs:
            url = (job.result or {}).get('mr_url') if job.template == 'implement' and job.state == 'finished' else None
            if isinstance(url, str) and url and url not in urls:
                urls.append(url)
        return urls


async def read_task(api: ApiClient, task_id: UUID) -> TaskView:
    """A linked task's timeline; any failure is R8's (`FailsForNowError`), with no text of the answer in it."""
    try:
        data = await api.task(task_id)
    except (ApiError, ApiUnavailableError) as e:
        raise FailsForNowError(f'reading task {task_id} failed: {e}') from None
    try:
        return TaskView.model_validate(data)
    except ValidationError:
        raise FailsForNowError(
            f'reading task {task_id}: the API answered with something that is not a timeline'
        ) from None
