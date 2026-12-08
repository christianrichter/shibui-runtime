"""A run's outcome, from its last `result` event (worker R19), and from M8 the `JobOutcome` the worker writes as its
termination message, cut to fit (R36, contracts D19)."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from jsonschema import exceptions as schema_errors
from jsonschema import validators

from shibui_runtime.factory.contracts import FailureReason
from shibui_runtime.factory.contracts import JobFailed
from shibui_runtime.factory.contracts import JobFinished
from shibui_runtime.factory.contracts import JobOutcome
from shibui_runtime.factory.redact import Redactor

DETAIL_STDERR = 2000
DETAIL_TEXT = 500

OUTCOME_MAX_BYTES = 3072  # R36, contracts D19: the termination message's JSON in UTF-8
CUT = ' […] '  # R36: where `detail` was cut
# contracts D19: the final message's fields an outcome doesn't carry (the pod names the IDs; `result` is result.json's)
NOT_IN_OUTCOME = {'type', 'message_id', 'sent_at', 'job_id', 'task_id', 'attempt', 'result'}

FAILED_SUBTYPES: dict[str, FailureReason] = {
    'error_max_structured_output_retries': 'no_structured_output',
    'error_max_turns': 'max_turns',
    'error_max_budget_usd': 'max_budget',
}


@dataclass(frozen=True)
class Outcome:
    reason: FailureReason | None  # None: finished
    result: dict[str, Any] | None  # the structured_output, when finished
    detail: str

    @property
    def finished(self) -> bool:
        return self.reason is None


def schema_errors_of(structured_output: object, schema: dict[str, Any]) -> list[str]:
    """What's wrong with `structured_output` against the job's result_schema; empty when it's valid."""
    cls = validators.validator_for(schema)
    try:
        cls.check_schema(schema)
    except schema_errors.SchemaError as e:
        return [f'the result_schema is not a valid JSON Schema: {e.message}']
    validator = cls(schema)
    return [
        f'{"/".join(map(str, error.absolute_path)) or "(root)"}: {error.message}'
        for error in validator.iter_errors(structured_output)
    ]


def decide(
    result: dict[str, Any] | None,
    *,
    result_schema: dict[str, Any],
    stopped_at_limit: bool,
    exit_code: int | None,
    stderr: str,
    session_mismatch: str | None = None,
    redactor: Redactor,
    stopped_on_cancel: bool = False,
) -> Outcome:
    """R19, in its order; R17's session mismatch fails the job whatever the result says. A run stopped on its task's
    cancel (R30) fails with `cancelled`, unless a `success` with a valid result came first.

    `detail` carries the subtype, the exit code, the result's text when the job fails, and the end of stderr, the
    `redactor`'s secrets redacted before the texts are cut.
    """
    subtype = result.get('subtype') if result else None
    structured = result.get('structured_output') if result else None
    context = [f'subtype {subtype}' if result else 'no result event', f'exit code {exit_code}']
    if stopped_at_limit:
        context.append('stopped at the time limit')
    if stopped_on_cancel:
        context.append("stopped on the task's cancel")
    text = result.get('result') if result else None
    # every failure, a `success` without a valid structured_output too: a schema the model can't satisfy ends that
    # way, and the text says why (O1, I5)
    failure_text = [f'result: {redactor.text(text)[:DETAIL_TEXT]}'] if isinstance(text, str) and text else []

    def failed(reason: FailureReason, first: str | None = None) -> Outcome:
        detail = '; '.join(([first] if first else []) + context + failure_text)
        tail = redactor.text(stderr.strip())[-DETAIL_STDERR:]
        return Outcome(reason, None, f'{detail}\nstderr: {tail}' if tail else detail)

    if session_mismatch:
        return failed('claude_error', session_mismatch)
    problems = schema_errors_of(structured, result_schema) if subtype == 'success' and structured is not None else None
    if problems == []:
        assert isinstance(structured, dict)
        return Outcome(None, structured, '; '.join(context))
    if stopped_on_cancel:
        return failed('cancelled')
    if stopped_at_limit:
        return failed('timeout')
    if problems:
        return failed(
            'invalid_result', 'structured_output does not match the result_schema: ' + '; '.join(problems[:10])
        )
    if subtype == 'success':
        return failed('no_structured_output')
    if subtype in FAILED_SUBTYPES:
        return failed(FAILED_SUBTYPES[str(subtype)])
    return failed('claude_error')


def job_outcome(final: JobFinished | JobFailed, *, claude_version: str, result_sha256: str | None) -> JobOutcome:
    """R36, contracts D19: the final message's fields but its own and `result`, with its state, the worker's Claude
    Code version and, for a `finished`, the SHA-256 of `result.json` as uploaded."""
    fields = final.model_dump(exclude=NOT_IN_OUTCOME) | {'state': final.type, 'claude_version': claude_version}
    if isinstance(final, JobFinished):
        fields['result_sha256'] = result_sha256
    return JobOutcome.model_validate(fields)


def outcome_json(outcome: JobOutcome) -> bytes:
    """R36: the outcome's JSON in UTF-8, at most OUTCOME_MAX_BYTES: when it is longer, `detail` cut in its middle,
    keeping as much of its start and its end as fits around CUT, then warnings dropped from the last until it fits. The
    cut counts characters and measures the JSON's bytes, so multi-byte characters and escapes are counted as written."""

    def size(each: JobOutcome) -> int:
        return len(each.model_dump_json().encode())

    if size(outcome) > OUTCOME_MAX_BYTES and outcome.detail:
        detail = outcome.detail

        def cut(kept: int) -> JobOutcome:
            start, end = detail[: kept - kept // 2], detail[len(detail) - kept // 2 :]
            return outcome.model_copy(update={'detail': start + CUT + end})

        low, high = 0, len(detail) - 1  # the most characters kept that fit; each more one adds bytes
        while low < high:
            middle = (low + high + 1) // 2
            if size(cut(middle)) <= OUTCOME_MAX_BYTES:
                low = middle
            else:
                high = middle - 1
        outcome = cut(low)
    while size(outcome) > OUTCOME_MAX_BYTES and outcome.warnings:
        outcome = outcome.model_copy(update={'warnings': outcome.warnings[:-1]})
    return outcome.model_dump_json().encode()
