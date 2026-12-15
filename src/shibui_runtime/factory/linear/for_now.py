"""What fails for now (docs/specs/linear.md R8): a call to Linear or the API that doesn't answer, answers 5xx or 429, or
whose answer was lost, and a read of a task that failed however it failed (`FailsForNowError`). The prompt that met it
stays unhandled and is tried again at the next tick, and the pass that met it ends. `FOR_NOW` holds these errors, for
the worker, the prompts and the pass alike.

M5 (R48): the API's 401, `ApiTokenError`, fails for now like any other call, and `log_for_now` logs it at ERROR,
naming FACTORY_API_TOKEN and never its value, wherever it is met, directly or as the cause of a read's
`FailsForNowError`; the other failures stay warnings. M9 (D30): a link the record refuses because its task isn't
recorded yet, `TaskNotRecordedError`, fails for now too, and the next try sends the same write with the same ID; its
line is at INFO, since nearly every start meets it once."""

from __future__ import annotations

import logging

from shibui_runtime.factory.api_client import ApiTokenError
from shibui_runtime.factory.api_client import ApiUnavailableError
from shibui_runtime.factory.linear.client import LinearUnavailableError
from shibui_runtime.factory.linear.record.base import TaskNotRecordedError


class FailsForNowError(Exception):
    """R8: the prompt stays unhandled, holds back its session's later prompts, and is tried again at the next tick; the
    pass ends, and the next one reads again."""


# R8: what fails for now (M5, R48: the API's 401 among them, an ApiUnavailableError; M9, D30: a link to a task not yet
# recorded)
FOR_NOW = (FailsForNowError, LinearUnavailableError, ApiUnavailableError, TaskNotRecordedError)


def token_refused(error: BaseException) -> bool:
    """R48: whether the error is the API's 401, met directly or as the cause of a read's FailsForNowError."""
    return isinstance(error, ApiTokenError) or isinstance(error.__cause__, ApiTokenError)


def log_for_now(logger: logging.Logger, error: BaseException, message: str, *args: object) -> None:
    """R8's line for an error that fails for now; R48: at ERROR for the API's 401, whose text names FACTORY_API_TOKEN
    and never its value, a mistake in the configuration that the next pass doesn't mend; D30: at INFO for a link to a
    task not yet recorded, the wait for the operator's call that nearly every start meets once; at WARNING otherwise."""
    if token_refused(error):
        level = logging.ERROR
    elif isinstance(error, TaskNotRecordedError):
        level = logging.INFO
    else:
        level = logging.WARNING
    logger.log(level, message, *args)
