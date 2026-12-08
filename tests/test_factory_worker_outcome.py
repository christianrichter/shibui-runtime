"""Worker A3: each case of R19 gives its outcome and reason (the end-to-end cases are in test_factory_worker_job).
A24: the `JobOutcome` built from the final message, and its cut (R36, contracts D19)."""

from uuid import uuid4

import pytest

from shibui_runtime.factory import contracts as c
from shibui_runtime.factory.redact import Redactor
from shibui_runtime.factory.worker.outcome import CUT
from shibui_runtime.factory.worker.outcome import OUTCOME_MAX_BYTES
from shibui_runtime.factory.worker.outcome import decide
from shibui_runtime.factory.worker.outcome import job_outcome
from shibui_runtime.factory.worker.outcome import outcome_json
from shibui_runtime.factory.worker.outcome import schema_errors_of
from tests.factory_fakes import LONG_TOKEN
from tests.factory_fakes import NO_SECRETS
from tests.factory_fakes import NOW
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


# --- A24: the outcome (R36, contracts D19) ---

SHA256 = 'ab' * 32


def ids() -> dict:
    return {'message_id': uuid4(), 'job_id': uuid4(), 'task_id': uuid4(), 'attempt': 1, 'sent_at': NOW}


def finished(**overrides: object) -> c.JobFinished:
    fields = {
        'result': {'code_word': 'heron'},
        'session_id': SID,
        'cost_usd': 0.02,
        'own_cost_usd': 0.01,
        'num_turns': 3,
        'duration_s': 4.2,
        'artifact_keys': ('artifacts/t/j/result.json',),
        'warnings': ('a warning',),
    }
    return c.JobFinished(**ids(), **(fields | overrides))  # type: ignore[arg-type]


def failed(**overrides: object) -> c.JobFailed:
    fields = {'reason': 'max_turns', 'detail': 'subtype error_max_turns', 'session_id': SID, 'cost_usd': 0.02}
    return c.JobFailed(**ids(), **(fields | overrides))  # type: ignore[arg-type]


def written(outcome: c.JobOutcome) -> tuple[bytes, c.JobOutcome]:
    """What the worker writes, and that it validates as an outcome."""
    body = outcome_json(outcome)
    return body, c.JobOutcome.model_validate_json(body)


def test_the_outcome_of_a_finished() -> None:
    """A24, R36, contracts D19: the fields but the message's own and `result`, its state, the Claude Code version and
    the hash."""
    message = finished()
    outcome = job_outcome(message, claude_version='2.1.316', result_sha256=SHA256)
    assert outcome.model_dump() == {
        'version': 1,
        'state': 'finished',
        'reason': None,
        'detail': None,
        'session_id': SID,
        'cost_usd': 0.02,
        'own_cost_usd': 0.01,
        'num_turns': 3,
        'duration_s': 4.2,
        'artifact_keys': ('artifacts/t/j/result.json',),
        'warnings': ('a warning',),
        'claude_version': '2.1.316',
        'result_sha256': SHA256,
    }


def test_the_outcome_of_a_failed() -> None:
    """A24, R36: a `failed` carries no hash, even when one is given."""
    outcome = job_outcome(failed(), claude_version='2.1.316', result_sha256=SHA256)
    assert (outcome.state, outcome.reason, outcome.detail) == ('failed', 'max_turns', 'subtype error_max_turns')
    assert (outcome.session_id, outcome.claude_version, outcome.result_sha256) == (SID, '2.1.316', None)
    assert (outcome.num_turns, outcome.duration_s, outcome.warnings) == (None, None, ())


def test_an_outcome_that_fits_is_written_whole() -> None:
    """A24, R36."""
    outcome = job_outcome(finished(), claude_version='2.1.316', result_sha256=SHA256)
    body, read = written(outcome)
    assert body == outcome.model_dump_json().encode()
    assert read == outcome


def test_a_long_detail_is_cut_in_its_middle() -> None:
    """A24, R36: the bytes written count multi-byte characters and JSON's escapes; the start and the end kept around
    the mark, as much of them as fits."""
    detail = 'start: ' + 'é…🦆"\\\n\x01' * 600 + ' :end'
    outcome = job_outcome(failed(detail=detail), claude_version='2.1.316', result_sha256=None)
    body, read = written(outcome)
    assert OUTCOME_MAX_BYTES - 10 < len(body) <= OUTCOME_MAX_BYTES
    assert read.detail is not None
    head, tail = read.detail.split(CUT)
    assert head.startswith('start: ')
    assert tail.endswith(' :end')
    assert detail.startswith(head)
    assert detail.endswith(tail)
    assert abs(len(head) - len(tail)) <= 1
    assert read.model_dump(exclude={'detail'}) == outcome.model_dump(exclude={'detail'})


def test_warnings_go_from_the_last() -> None:
    """A24, R36: a `finished` has no `detail`, so its warnings go, from the last, until it fits."""
    warnings = tuple(f'warning {i}: ' + 'ü' * 200 for i in range(20))
    outcome = job_outcome(finished(warnings=warnings), claude_version='2.1.316', result_sha256=SHA256)
    body, read = written(outcome)
    assert len(body) <= OUTCOME_MAX_BYTES
    assert 0 < len(read.warnings) < len(warnings)
    assert read.warnings == warnings[: len(read.warnings)]
    one_more = read.model_copy(update={'warnings': warnings[: len(read.warnings) + 1]})
    assert len(one_more.model_dump_json().encode()) > OUTCOME_MAX_BYTES
    assert read.model_dump(exclude={'warnings'}) == outcome.model_dump(exclude={'warnings'})
