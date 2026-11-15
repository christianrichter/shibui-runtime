"""Worker A3: each case of R19 gives its outcome and reason (the end-to-end cases are in test_factory_worker_job)."""

from uuid import uuid4

import pytest

from shibui_runtime.factory.redact import Redactor
from shibui_runtime.factory.worker.outcome import decide
from shibui_runtime.factory.worker.outcome import schema_errors_of
from tests.factory_fakes import LONG_TOKEN
from tests.factory_fakes import NO_SECRETS
from tests.factory_fakes import RESULT_SCHEMA
from tests.factory_fakes import result_event

SID = uuid4()


def outcome(result: dict | None, *, stopped: bool = False, exit_code: int | None = 0, stderr: str = '') -> tuple:
    o = decide(
        result,
        result_schema=RESULT_SCHEMA,
        stopped_at_limit=stopped,
        exit_code=exit_code,
        stderr=stderr,
        redactor=NO_SECRETS,
    )
    return o.reason, o.result


def test_success_with_a_valid_result_finishes() -> None:
    assert outcome(result_event(SID)) == (None, {'code_word': 'heron'})


def test_success_after_the_stop_still_finishes() -> None:
    assert outcome(result_event(SID), stopped=True, exit_code=130) == (None, {'code_word': 'heron'})


def test_non_zero_exit_after_a_success_finishes() -> None:
    assert outcome(result_event(SID), exit_code=1) == (None, {'code_word': 'heron'})


@pytest.mark.parametrize(
    ('result', 'reason'),
    [
        (result_event(SID, structured_output={'code_word': 7}), 'invalid_result'),
        (result_event(SID, structured_output={'other': 'x'}), 'invalid_result'),
        (result_event(SID, structured_output=None), 'no_structured_output'),
        ({k: v for k, v in result_event(SID).items() if k != 'structured_output'}, 'no_structured_output'),
        (result_event(SID, 'error_max_structured_output_retries'), 'no_structured_output'),
        (result_event(SID, 'error_max_turns'), 'max_turns'),
        (result_event(SID, 'error_max_budget_usd'), 'max_budget'),
        (result_event(SID, 'error_during_execution'), 'claude_error'),
        (result_event(SID, 'error_something_new'), 'claude_error'),
        (None, 'claude_error'),
    ],
)
def test_failure_reasons(result: dict | None, reason: str) -> None:
    assert outcome(result) == (reason, None)


@pytest.mark.parametrize(
    'result',
    [
        None,
        result_event(SID, 'error_max_turns'),
        result_event(SID, 'error_during_execution'),
        result_event(SID, structured_output={'code_word': 7}),
        result_event(SID, structured_output=None),
    ],
)
def test_stopped_at_the_limit_is_a_timeout(result: dict | None) -> None:
    assert outcome(result, stopped=True, exit_code=-9) == ('timeout', None)


def test_session_mismatch_fails_even_a_success() -> None:
    o = decide(
        result_event(SID),
        result_schema=RESULT_SCHEMA,
        stopped_at_limit=False,
        exit_code=0,
        stderr='',
        session_mismatch='the init event carries session x, the job expects y',
        redactor=NO_SECRETS,
    )
    assert o.reason == 'claude_error'
    assert o.detail.startswith('the init event carries session x')


def test_detail_carries_subtype_exit_code_and_the_end_of_stderr() -> None:
    stderr = 'a' * 3000 + 'THE END'
    o = decide(
        result_event(SID, 'error_during_execution', result='API Error: 500'),
        result_schema=RESULT_SCHEMA,
        stopped_at_limit=False,
        exit_code=1,
        stderr=stderr,
        redactor=NO_SECRETS,
    )
    assert 'subtype error_during_execution' in o.detail
    assert 'exit code 1' in o.detail
    assert 'API Error: 500' in o.detail
    tail = o.detail.split('stderr: ', 1)[1]
    assert tail.endswith('THE END')
    assert len(tail) == 2000


@pytest.mark.parametrize(
    ('result', 'reason'),
    [
        (result_event(SID, structured_output=None, result='The bounds contradict each other.'), 'no_structured_output'),
        (
            result_event(SID, structured_output={'code_word': 7}, result='The bounds contradict each other.'),
            'invalid_result',
        ),
    ],
    ids=['no-structured-output', 'invalid-result'],
)
def test_a_failed_success_carries_the_result_text(result: dict, reason: str) -> None:
    """R19, O1: a schema the model can't satisfy ends with `success` and no structured_output (I5); the text says why."""
    o = decide(result, result_schema=RESULT_SCHEMA, stopped_at_limit=False, exit_code=0, stderr='', redactor=NO_SECRETS)
    assert o.reason == reason
    assert 'result: The bounds contradict each other.' in o.detail


def test_a_finished_job_carries_no_result_text() -> None:
    o = decide(
        result_event(SID, result='Done.'),
        result_schema=RESULT_SCHEMA,
        stopped_at_limit=False,
        exit_code=0,
        stderr='',
        redactor=NO_SECRETS,
    )
    assert o.finished
    assert 'Done.' not in o.detail


def test_invalid_result_names_the_problem() -> None:
    o = decide(
        result_event(SID, structured_output={'code_word': 7}),
        result_schema=RESULT_SCHEMA,
        stopped_at_limit=False,
        exit_code=0,
        stderr='',
        redactor=NO_SECRETS,
    )
    assert 'code_word: 7 is not of type' in o.detail


def test_schema_errors() -> None:
    assert schema_errors_of({'code_word': 'x'}, RESULT_SCHEMA) == []
    assert schema_errors_of({}, RESULT_SCHEMA) == ["(root): 'code_word' is a required property"]
    assert schema_errors_of({}, {'type': 'object', 'required': 'not-a-list'})[0].startswith(
        'the result_schema is not a valid JSON Schema'
    )


def test_secrets_are_redacted_before_the_texts_are_cut() -> None:
    """R19: the result's text is cut after 500 characters and stderr to its last 2,000; both cuts fall in the token."""
    token = LONG_TOKEN
    result = result_event(SID, 'error_during_execution', result='r' * 490 + token)
    o = decide(
        result,
        result_schema=RESULT_SCHEMA,
        stopped_at_limit=False,
        exit_code=1,
        stderr=token + 'y' * 1990,
        redactor=Redactor((token,)),
    )
    assert 'glpat' not in o.detail
    assert 'KLMNOP' not in o.detail
    assert 'r' * 490 + '***' in o.detail
