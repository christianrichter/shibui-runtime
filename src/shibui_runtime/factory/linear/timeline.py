"""A task as the Linear adapter reads it (docs/specs/linear.md R16 to R23, R28 to R34, D15): `GET /tasks/{id}`, over HTTP
like the TUI, one task at a time; the adapter reads the session's linked tasks and the issue's, which are few. The pass
(R30) also lists the newest tasks (`GET /tasks?limit=500`) and reads a `done` task's decisions (`GET
/tasks/{id}/decisions`, api R23) for the summary of its end (R29). Any read that fails, however it fails, is R8's: the
prompt that needed it stays unhandled and is tried again at the next tick, and the pass that needed it ends. `FOR_NOW`
holds the errors that fail for now, R8's, for the worker and the pass alike.

M5 (R48): the API's 401, `ApiTokenError`, fails for now like any other read, and is kept as the `FailsForNowError`'s
cause, so that `log_for_now` logs it at ERROR, naming FACTORY_API_TOKEN and never its value, wherever it is met; the
other failures stay warnings.

Only the fields the prompts and the pass need are taken from the API's answers (api R7, R8, R23); the rest is
ignored."""

from __future__ import annotations

import logging
from datetime import datetime
from typing import Any
from uuid import UUID

from pydantic import BaseModel
from pydantic import ConfigDict
from pydantic import TypeAdapter
from pydantic import ValidationError

from shibui_runtime.factory.client.api import ApiClient
from shibui_runtime.factory.client.api import ApiError
from shibui_runtime.factory.client.api import ApiTokenError
from shibui_runtime.factory.client.api import ApiUnavailableError
from shibui_runtime.factory.linear.client import LinearUnavailableError

UNFINISHED = ('running', 'waiting')  # D19: an unfinished task
ENDED = ('done', 'failed', 'cancelled')
LIST_LIMIT = 500  # R30, D15: only the 500 newest tasks are looked at


class FailsForNowError(Exception):
    """R8: the prompt stays unhandled, holds back its session's later prompts, and is tried again at the next tick; the
    pass ends, and the next one reads again."""


# R8: what fails for now (M5, R48: the API's 401 among them, an ApiUnavailableError)
FOR_NOW = (FailsForNowError, LinearUnavailableError, ApiUnavailableError)


def token_refused(error: BaseException) -> bool:
    """R48: whether the error is the API's 401, met directly or as the cause of a read's FailsForNowError."""
    return isinstance(error, ApiTokenError) or isinstance(error.__cause__, ApiTokenError)


def log_for_now(logger: logging.Logger, error: BaseException, message: str, *args: object) -> None:
    """R8's line for an error that fails for now; R48: at ERROR for the API's 401, whose text names FACTORY_API_TOKEN
    and never its value, a mistake in the configuration that the next pass doesn't mend; at WARNING otherwise."""
    logger.log(logging.ERROR if token_refused(error) else logging.WARNING, message, *args)


def _cause(error: ApiError | ApiUnavailableError) -> ApiTokenError | None:
    """R48: a read's FailsForNowError keeps the API's 401 as its cause (log_for_now), and no other error, whose text
    may come from the API's answer."""
    return error if isinstance(error, ApiTokenError) else None


class _View(BaseModel):
    model_config = ConfigDict(extra='ignore')


class JobView(_View):
    id: UUID
    template: str | None = None
    state: str
    attempt: int = 1
    started_at: datetime | None = None
    ended_at: datetime | None = None
    result: dict[str, Any] | None = None
    failure_reason: str | None = None
    cost_usd: float | None = None

    @property
    def short(self) -> str:
        """store D2: the first 8 hex digits."""
        return str(self.id)[:8]


class MessageView(_View):
    id: UUID
    kind: str
    text: str = ''
    approved: bool | None = None
    refused: bool = False
    source: str = ''
    created_at: datetime
    approves_job_id: UUID | None = None


class DecisionView(_View):
    """A router call as the timeline gives it (api R8): its action, its reason and its verdict."""

    action: str | None = None
    reason: str | None = None
    verdict: str = ''
    created_at: datetime


class TaskView(_View):
    """A task's state, its end, its spec, its jobs, its messages and its decisions, as `GET /tasks/{id}` gives them,
    and its `status_seq` (R30)."""

    id: UUID
    repo: str
    state: str
    status_seq: int
    ended_at: datetime | None = None
    spec: str | None = None
    linear_issue: str | None = None
    jobs: list[JobView] = []
    messages: list[MessageView] = []
    decisions: list[DecisionView] = []

    @property
    def short(self) -> str:
        """store D2: the first 8 hex digits."""
        return str(self.id)[:8]

    def newest_question(self) -> MessageView | None:
        """R18a, R28 item 4: the question the task waits on, its newest."""
        questions = [m for m in self.messages if m.kind == 'question']
        return questions[-1] if questions else None

    def mr_urls(self) -> list[str]:
        """R23, R28 item 3: the MRs of the task's finished `implement` jobs, oldest first."""
        urls = []
        for job in self.jobs:
            url = (job.result or {}).get('mr_url') if job.template == 'implement' and job.state == 'finished' else None
            if isinstance(url, str) and url and url not in urls:
                urls.append(url)
        return urls


class TaskListed(_View):
    """A task as `GET /tasks` lists it (api R7): what R30 compares with a link's `seen_seq`."""

    id: UUID
    state: str
    status_seq: int


class DecisionDetail(_View):
    """A decision as `GET /tasks/{id}/decisions` gives it (api R23): R29 reads a `complete`'s summary from its
    output."""

    action: str | None = None
    verdict: str = ''
    output: dict[str, Any] | None = None


_TASKS = TypeAdapter(list[TaskListed])
_DECISIONS = TypeAdapter(list[DecisionDetail])


async def read_task(api: ApiClient, task_id: UUID) -> TaskView:
    """A linked task's timeline; any failure is R8's (`FailsForNowError`), with no text of the answer in it."""
    try:
        data = await api.task(task_id)
    except (ApiError, ApiUnavailableError) as e:
        raise FailsForNowError(f'reading task {task_id} failed: {e}') from _cause(e)
    try:
        return TaskView.model_validate(data)
    except ValidationError:
        raise FailsForNowError(
            f'reading task {task_id}: the API answered with something that is not a timeline'
        ) from None


async def read_tasks(api: ApiClient, limit: int = LIST_LIMIT) -> list[TaskListed]:
    """R30: the newest tasks, newest first; any failure is R8's, as `read_task`'s."""
    try:
        data = await api.tasks(limit=limit)
    except (ApiError, ApiUnavailableError) as e:
        raise FailsForNowError(f'listing the tasks failed: {e}') from _cause(e)
    try:
        return _TASKS.validate_python(data)
    except ValidationError:
        raise FailsForNowError('listing the tasks: the API answered with something that is not a list') from None


async def read_decisions(api: ApiClient, task_id: UUID) -> list[DecisionDetail]:
    """R29 (api R23): a task's decisions in order, with their output; any failure is R8's, as `read_task`'s."""
    try:
        data = await api.decisions(task_id)
    except (ApiError, ApiUnavailableError) as e:
        raise FailsForNowError(f"reading task {task_id}'s decisions failed: {e}") from _cause(e)
    try:
        return _DECISIONS.validate_python(data)
    except ValidationError:
        raise FailsForNowError(
            f"reading task {task_id}'s decisions: the API answered with something that is not a list"
        ) from None
