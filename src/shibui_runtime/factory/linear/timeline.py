"""A task as the Linear adapter reads it (docs/specs/linear.md R16 to R23, R28 to R34, D15): `GET /tasks/{id}`, over HTTP
like `srt show`, one task at a time; the adapter reads the session's linked tasks and the issue's, which are few. The pass
(R30) also lists the newest tasks (`GET /tasks?limit=500`) and reads a `done` task's decisions (`GET
/tasks/{id}/decisions`, api R23) for the summary of its end (R29). A read that fails is R8's (`FailsForNowError`,
`for_now.py`): the prompt that needed it stays unhandled and is tried again at the next tick, and the pass that needed
it ends. D31: a task's read answered with the API's own 404 (`own_404`: its JSON `detail` `no task <id>` or `task <id>:
…`, api R29) is `TaskGoneError` instead, a task that has ended: its run was refused or is gone. Any other 404 is R8's.
M5 (R48), D31: a read's `FailsForNowError` keeps an `ApiUnavailableError` as its cause (the API's 401 among them), so
that `log_for_now` logs a 401 at ERROR and a prompt posts R21's notice (`for_now.api_away`).

The API's answers are read through the API's own models (`api_models`, api R7, R8, R23): an answer they refuse is R8's
too. M12 (R49, D33): the repos' names are `GET /repos`'s (api R35), read the same way, with each failure R8's."""

from __future__ import annotations

from uuid import UUID

from pydantic import TypeAdapter
from pydantic import ValidationError

from shibui_runtime.factory.api_client import ApiClient
from shibui_runtime.factory.api_client import ApiError
from shibui_runtime.factory.api_client import ApiUnavailableError
from shibui_runtime.factory.api_models import DecisionDetail
from shibui_runtime.factory.api_models import MessageView
from shibui_runtime.factory.api_models import RepoList
from shibui_runtime.factory.api_models import TaskDetail
from shibui_runtime.factory.api_models import TaskSummary
from shibui_runtime.factory.linear.for_now import FailsForNowError

UNFINISHED = ('running', 'waiting')  # D19: an unfinished task
ENDED = ('done', 'failed', 'cancelled')
LIST_LIMIT = 500  # R30, D15: only the 500 newest tasks are looked at


def _cause(error: ApiError | ApiUnavailableError) -> ApiUnavailableError | None:
    """R48, D31: a read's FailsForNowError keeps the API not answering, answering 5xx or 401 as its cause (log_for_now,
    R21's notice), and no refusal."""
    return error if isinstance(error, ApiUnavailableError) else None


class TaskGoneError(Exception):
    """D31: the API answered a task's read with its own 404: the task's run was refused or is gone, so the task has
    ended. Not R8's: a prompt leaves the task out, and the pass posts the API's `detail` once."""

    def __init__(self, task_id: UUID, detail: str) -> None:
        super().__init__(f'task {task_id}: the API answers 404: {detail}')
        self.task_id = task_id
        self.detail = detail


def own_404(error: ApiError, task_id: UUID) -> bool:
    """D31: the API's own 404 for the task: a JSON body whose string `detail` is `no task <id>`, or starts with `task
    <id>: `, the task's full ID (api R29's two texts). Any other 404, of another text or without JSON, isn't."""
    if error.status != 404 or not error.from_json:
        return False
    return error.detail == f'no task {task_id}' or error.detail.startswith(f'task {task_id}: ')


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
    """A linked task's timeline; the API's own 404 is `TaskGoneError` (D31), any other failure R8's
    (`FailsForNowError`), with no text of a timeline's answer in it."""
    try:
        data = await api.task(task_id)
    except ApiError as e:
        if own_404(e, task_id):
            raise TaskGoneError(task_id, e.detail) from None
        raise FailsForNowError(f'reading task {task_id} failed: {e}') from None
    except ApiUnavailableError as e:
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


async def read_repos(api: ApiClient) -> list[str]:
    """R49 (M12, D33): the repos' names, `GET /repos`'s (api R35), the `name` of each entry in the answer's order; its
    `workspace` isn't looked at. Any answer but a 200 that reads as R35's is R8's, as `read_task`'s: no answer, a 5xx
    or a 401 as its cause (R21's notice), any other 4xx not."""
    try:
        data = await api.repos()
    except (ApiError, ApiUnavailableError) as e:
        raise FailsForNowError(f'listing the repos failed: {e}') from _cause(e)
    except ValueError:  # a 200 whose body isn't JSON
        data = None
    try:
        return [repo.name for repo in RepoList.model_validate(data).repos]
    except ValidationError:
        raise FailsForNowError(
            'listing the repos: the API answered with something that is not a list of repos'
        ) from None
