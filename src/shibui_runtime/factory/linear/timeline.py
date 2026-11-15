"""A task as the Linear adapter reads it (docs/specs/linear.md R16 to R23, R28 to R34, D15): `GET /tasks/{id}`, over HTTP
like the TUI, one task at a time; the adapter reads the session's linked tasks and the issue's, which are few. The pass
(R30) also lists the newest tasks (`GET /tasks?limit=500`) and reads a `done` task's decisions (`GET
/tasks/{id}/decisions`, api R23) for the summary of its end (R29). Any read that fails, however it fails, is R8's: the
prompt that needed it stays unhandled and is tried again at the next tick, and the pass that needed it ends. `FOR_NOW`
holds the errors that fail for now, R8's, for the worker and the pass alike.

M5 (R48): the API's 401, `ApiTokenError`, fails for now like any other read, and is kept as the `FailsForNowError`'s
cause, so that `log_for_now` logs it at ERROR, naming FACTORY_API_TOKEN and never its value, wherever it is met; the
other failures stay warnings.

The API's answers are read through the API's own models (`api_models`, api R7, R8, R23): an answer they refuse is R8's
too."""

from __future__ import annotations

import logging
from uuid import UUID

from pydantic import TypeAdapter
from pydantic import ValidationError

from shibui_runtime.factory.api_client import ApiClient
from shibui_runtime.factory.api_client import ApiError
from shibui_runtime.factory.api_client import ApiTokenError
from shibui_runtime.factory.api_client import ApiUnavailableError
from shibui_runtime.factory.api_models import DecisionDetail
from shibui_runtime.factory.api_models import MessageView
from shibui_runtime.factory.api_models import TaskDetail
from shibui_runtime.factory.api_models import TaskSummary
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


def short(id: UUID) -> str:
    """store D2: the first 8 hex digits."""
    return str(id)[:8]


class TaskView(TaskDetail):
    """A task's timeline, as `GET /tasks/{id}` gives it (api R8), with what the prompts and the pass ask of it."""

    @property
    def short(self) -> str:
        """store D2: the first 8 hex digits."""
        return short(self.id)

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


_TASKS = TypeAdapter(list[TaskSummary])  # R30 compares each one's `status_seq` with a link's `seen_seq`
_DECISIONS = TypeAdapter(list[DecisionDetail])  # R29 reads a `complete`'s summary from its output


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


async def read_tasks(api: ApiClient, limit: int = LIST_LIMIT) -> list[TaskSummary]:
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
