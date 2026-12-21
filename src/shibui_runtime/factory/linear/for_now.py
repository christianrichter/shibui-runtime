"""What fails for now (docs/specs/linear.md R8): a call to Linear or the API that doesn't answer, answers 5xx or 429, or
whose answer was lost, and a read of a task, or (M12, R49) of the repos' names, that failed (`FailsForNowError`), but
for the API's own 404, which says the task has ended (`timeline.TaskGoneError`, D31). The prompt that met it stays
unhandled and is tried again at the next tick, and the pass that met it ends. `FOR_NOW` holds these errors, for the
worker, the prompts and the pass alike.

M5 (R48): the API's 401, `ApiTokenError`, fails for now like any other call, and `log_for_now` logs it at ERROR,
naming FACTORY_API_TOKEN and never its value, wherever it is met, directly or as the cause of a read's
`FailsForNowError`; the other failures stay warnings. D31 (R10): a prompt that waits for the reply or approval before
it to reach its task's timeline, `WaitingError`, fails for now too, and its line is at INFO, since a prompt right
after a reply meets it until the orchestrator has recorded that reply. `api_away` tells the failures that get R21's
notice (R8, D31): the API doesn't answer, answers 5xx, or refuses the token."""

from __future__ import annotations

import logging

from shibui_runtime.factory.api_client import ApiTokenError
from shibui_runtime.factory.api_client import ApiUnavailableError
from shibui_runtime.factory.linear.client import LinearUnavailableError


class FailsForNowError(Exception):
    """R8: the prompt stays unhandled, holds back its session's later prompts, and is tried again at the next tick; the
    pass ends, and the next one reads again."""


class WaitingError(FailsForNowError):
    """R10, D31: the prompt waits until the reply or approval its session sent before it is on its task's timeline, or
    until 10 minutes after that one was sent; R8's path, with nothing posted."""


# R8: what fails for now (M5, R48: the API's 401 among them, an ApiUnavailableError; D31: a prompt that waits)
FOR_NOW = (FailsForNowError, LinearUnavailableError, ApiUnavailableError)


def token_refused(error: BaseException) -> bool:
    """R48: whether the error is the API's 401, met directly or as the cause of a read's FailsForNowError."""
    return isinstance(error, ApiTokenError) or isinstance(error.__cause__, ApiTokenError)


def api_away(error: BaseException) -> bool:
    """R8, R21, D31: whether the error is the API not answering, answering 5xx, or refusing the token (401), met
    directly or as the cause of a read's FailsForNowError."""
    return isinstance(error, ApiUnavailableError) or isinstance(error.__cause__, ApiUnavailableError)


def log_for_now(logger: logging.Logger, error: BaseException, message: str, *args: object) -> None:
    """R8's line for an error that fails for now; R48: at ERROR for the API's 401, whose text names FACTORY_API_TOKEN
    and never its value, a mistake in the configuration that the next pass doesn't mend; D31: at INFO for a prompt that
    waits for the message before it; at WARNING otherwise."""
    if token_refused(error):
        level = logging.ERROR
    elif isinstance(error, WaitingError):
        level = logging.INFO
    else:
        level = logging.WARNING
    logger.log(level, message, *args)
