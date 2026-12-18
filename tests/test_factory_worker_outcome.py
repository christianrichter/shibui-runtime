"""Worker A3: each case of R19 gives its outcome and reason (the end-to-end cases are in test_factory_worker_job).
A24: the `JobOutcome`'s cut (R36, contracts D19); the outcome a run writes is in test_factory_worker_job. A25: R1's
`FACTORY_RESULT_DIR` and the result's handover to the sidecar (R39, R36, D48), end to end with a stand-in sidecar.
A26: a SIGTERM during the run, after a valid `success` and after the run, with and without the handover (R41, D50; its
other cases are in test_factory_worker_job)."""

import asyncio
import hashlib
import json
import os
import signal
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any
from uuid import UUID
from uuid import uuid4

import pytest

from shibui_runtime.factory import contracts as c
from shibui_runtime.factory.redact import Redactor
from shibui_runtime.factory.worker import handover as handover_module
from shibui_runtime.factory.worker import job as job_module
from shibui_runtime.factory.worker.config import Config
from shibui_runtime.factory.worker.job import ARTIFACTS
from shibui_runtime.factory.worker.job import EXIT_FAILED
from shibui_runtime.factory.worker.job import EXIT_FINISHED
from shibui_runtime.factory.worker.job import EXIT_SIGTERM
from shibui_runtime.factory.worker.outcome import CUT
from shibui_runtime.factory.worker.outcome import OUTCOME_MAX_BYTES
from shibui_runtime.factory.worker.outcome import decide
from shibui_runtime.factory.worker.outcome import outcome_json
from shibui_runtime.factory.worker.outcome import schema_errors_of
from tests.factory_fakes import ENV
from tests.factory_fakes import LONG_TOKEN
from tests.factory_fakes import NO_SECRETS
from tests.factory_fakes import RESULT_SCHEMA
from tests.factory_fakes import FakeS3
from tests.factory_fakes import after_the_line
from tests.factory_fakes import config
from tests.factory_fakes import init_event
from tests.factory_fakes import job_spec
from tests.factory_fakes import outcome_of
from tests.factory_fakes import paths
from tests.factory_fakes import project_dir
from tests.factory_fakes import result_event
from tests.factory_fakes import run
from tests.factory_fakes import sigterm
from tests.factory_fakes import sigterm_at_the_uploads
from tests.factory_fakes import until

SID = uuid4()


def outcome(result: dict | None, *, stopped: bool = False, exit_code: int | None = 0, stderr: str = '') -> str | None:
    """R19's reason, None for a `finished`."""
    o = decide(
        result,
        result_schema=RESULT_SCHEMA,
        stopped_at_limit=stopped,
        exit_code=exit_code,
        stderr=stderr,
        redactor=NO_SECRETS,
    )
    return o.reason


def test_success_with_a_valid_result_finishes() -> None:
    assert outcome(result_event(SID)) is None


def test_success_after_the_stop_still_finishes() -> None:
    assert outcome(result_event(SID), stopped=True, exit_code=130) is None


def test_non_zero_exit_after_a_success_finishes() -> None:
    assert outcome(result_event(SID), exit_code=1) is None


@pytest.mark.parametrize(
    ('result', 'reason'),
    [
        (result_event(SID, structured_output={'code_word': 7}), 'invalid_result'),
        (result_event(SID, structured_output={'other': 'x'}), 'invalid_result'),
        (result_event(SID, structured_output=None), 'no_structured_output'),
        ({k: v for k, v in result_event(SID).items() if k != 'structured_output'}, 'no_structured_output'),
        (result_event(SID, 'error_max_structured_output_retries'), 'no_structured_output'),
        (result_event(SID, 'error_max_turns'), 'max_turns'),
        (result_event(SID, 'error_max_turns', structured_output={'code_word': 'heron'}), 'max_turns'),
        (result_event(SID, 'error_max_budget_usd'), 'max_budget'),
        (result_event(SID, 'error_during_execution'), 'claude_error'),
        (result_event(SID, 'error_something_new'), 'claude_error'),
        (None, 'claude_error'),
    ],
)
def test_failure_reasons(result: dict | None, reason: str) -> None:
    assert outcome(result) == reason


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
    assert outcome(result, stopped=True, exit_code=-9) == 'timeout'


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


# --- A24: the outcome's cut (R36, contracts D19) ---

SHA256 = 'ab' * 32


def finished(**overrides: object) -> c.JobOutcome:
    fields: dict = {
        'version': 1,
        'state': 'finished',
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
    return c.JobOutcome.model_validate(fields | overrides)


def failed(**overrides: object) -> c.JobOutcome:
    fields: dict = {
        'version': 1,
        'state': 'failed',
        'reason': 'max_turns',
        'detail': 'subtype error_max_turns',
        'session_id': SID,
        'cost_usd': 0.02,
        'claude_version': '2.1.316',
    }
    return c.JobOutcome.model_validate(fields | overrides)


def written(outcome: c.JobOutcome) -> tuple[bytes, c.JobOutcome]:
    """What the worker writes, and that it validates as an outcome."""
    body = outcome_json(outcome)
    return body, c.JobOutcome.model_validate_json(body)


def test_an_outcome_that_fits_is_written_whole() -> None:
    """A24, R36."""
    outcome = finished()
    body, read = written(outcome)
    assert body == outcome.model_dump_json().encode()
    assert read == outcome


def test_a_long_detail_is_cut_in_its_middle() -> None:
    """A24, R36: the bytes written count multi-byte characters and JSON's escapes; the start and the end kept around
    the mark, as much of them as fits."""
    detail = 'start: ' + 'é…🦆"\\\n\x01' * 600 + ' :end'
    outcome = failed(detail=detail)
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
    outcome = finished(warnings=warnings)
    body, read = written(outcome)
    assert len(body) <= OUTCOME_MAX_BYTES
    assert 0 < len(read.warnings) < len(warnings)
    assert read.warnings == warnings[: len(read.warnings)]
    one_more = read.model_copy(update={'warnings': warnings[: len(read.warnings) + 1]})
    assert len(one_more.model_dump_json().encode()) > OUTCOME_MAX_BYTES
    assert read.model_dump(exclude={'warnings'}) == outcome.model_dump(exclude={'warnings'})


# --- A25: FACTORY_RESULT_DIR and the handover (R1, R39, R36, D48) ---

USAGE = {'claude-haiku-4-5': {'costUSD': 0.004}}  # the run's own cost (R19), which a `failed` of R39 carries
Answer = Callable[[bytes], tuple[str, bytes]]


@pytest.mark.parametrize(
    ('given', 'expected'),
    [
        ({}, None),
        ({'FACTORY_RESULT_DIR': ''}, None),
        ({'FACTORY_RESULT_DIR': '/opt/factory/result'}, Path('/opt/factory/result')),
    ],
    ids=['unset', 'empty', 'set'],
)
def test_the_result_dir_is_optional(given: dict[str, str], expected: Path | None) -> None:
    """A25, R1."""
    assert Config.from_env({**ENV, **given}).result_dir == expected


def sha256(body: bytes) -> str:
    return hashlib.sha256(body).hexdigest()


def result_key(spec: dict[str, Any]) -> str:
    return c.artifact_key(UUID(spec['task_id']), UUID(spec['job_id']), 'result.json')


def finished_lines(spec: dict[str, Any], **fields: Any) -> list[Any]:
    sid = spec['session']['session_id']
    return [init_event(sid), result_event(sid, model_usage_since_last_result=USAGE, **fields)]


def ack(body: bytes) -> tuple[str, bytes]:
    """The sidecar's acknowledgment of the bytes it read (R40)."""
    return 'ack', json.dumps({'sha256': sha256(body)}).encode()


async def sidecar(directory: Path, answer: Answer) -> bytes:
    """A stand-in for the result sidecar (R40): waits for result.json, reads it, and writes `answer`'s file."""
    result = directory / 'result.json'
    await until(result.exists)
    body = result.read_bytes()
    name, text = answer(body)
    (directory / name).write_bytes(text)
    return body


async def handed_over(
    tmp_path: Path,
    spec: dict[str, Any],
    answer: Answer,
    s3: FakeS3 | None = None,
    lines: list[Any] | None = None,
    **scenario: Any,
) -> tuple[int, FakeS3, bytes]:
    """A run that finishes, with FACTORY_RESULT_DIR `tmp_path/result`, beside the stand-in sidecar: its exit code, S3,
    and the bytes the sidecar read. `lines` default to `finished_lines`; `scenario` goes to `run`."""
    directory = tmp_path / 'result'
    directory.mkdir()
    s3 = s3 or FakeS3()
    lines = finished_lines(spec) if lines is None else lines
    (code, _, _), body = await asyncio.gather(
        run(tmp_path, spec, s3=s3, lines=lines, cfg=config(result_dir=directory), **scenario),
        sidecar(directory, answer),
    )
    return code, s3, body


def assert_failed_with_upload(tmp_path: Path, spec: dict[str, Any], detail: str) -> None:
    """R39: `failed` with `upload` and the cause in `detail`, with the run's session ID and costs (R19), no hash."""
    failed = outcome_of(tmp_path)
    assert (failed.state, failed.reason, failed.detail, failed.result_sha256) == ('failed', 'upload', detail, None)
    session = UUID(spec['session']['session_id'])
    assert (failed.session_id, failed.cost_usd, failed.own_cost_usd) == (session, 0.0062, 0.004)


@pytest.mark.parametrize('given', [{}, {'FACTORY_RESULT_DIR': ''}], ids=['unset', 'empty'])
async def test_no_handover_without_the_result_dir(
    tmp_path: Path, given: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """A25, R39, D48: the `finished` as before, its hash that of result.json as written, which S3 holds."""
    calls: list[Path] = []

    async def spy(directory: Path, body: bytes) -> str | None:
        calls.append(directory)
        return None

    monkeypatch.setattr(job_module, 'hand_over', spy)
    spec = job_spec()
    cfg = config(result_dir=Config.from_env({**ENV, **given}).result_dir)
    code, s3, _ = await run(tmp_path, spec, lines=finished_lines(spec), cfg=cfg)
    assert code == EXIT_FINISHED
    assert calls == []
    finished = outcome_of(tmp_path)
    assert (finished.state, finished.result_sha256) == ('finished', sha256(s3.objects[result_key(spec)]))


async def test_no_handover_for_a_failed(tmp_path: Path) -> None:
    """A25, R39."""
    directory = tmp_path / 'result'
    directory.mkdir()
    spec = job_spec()
    sid = spec['session']['session_id']
    lines = [init_event(sid), result_event(sid, 'error_max_turns')]
    code, _, _ = await run(tmp_path, spec, lines=lines, cfg=config(result_dir=directory))
    assert code == EXIT_FAILED
    assert outcome_of(tmp_path).reason == 'max_turns'
    assert list(directory.iterdir()) == []


async def test_a_result_json_whose_upload_failed_is_still_handed_over(tmp_path: Path) -> None:
    """A25, R39, R20, R36, D48: result.json not in S3 is handed over all the same, and the `finished` keeps the
    failure as a warning and the hash of the bytes the worker wrote, which the sidecar read."""
    spec = job_spec()
    s3 = FakeS3()
    key = result_key(spec)
    s3.failing_uploads.add(key)
    code, s3, body = await handed_over(tmp_path, spec, ack, s3=s3)
    assert code == EXIT_FINISHED
    assert key not in s3.objects
    finished = outcome_of(tmp_path)
    assert (finished.state, finished.result_sha256) == ('finished', sha256(body))
    assert finished.warnings == (f'upload of {key} failed 3 times: An error occurred (500)',)
    assert key not in finished.artifact_keys
    assert body == (paths(tmp_path).scratch / 'artifacts' / 'result.json').read_bytes()


async def test_a_result_above_524288_bytes_fails_with_upload(tmp_path: Path) -> None:
    """A25, R39, D48: nothing is written into the directory."""
    directory = tmp_path / 'result'
    directory.mkdir()
    spec = job_spec()
    lines = finished_lines(spec, result='x' * 524_288)
    code, s3, _ = await run(tmp_path, spec, lines=lines, cfg=config(result_dir=directory))
    assert code == EXIT_FAILED
    size = len(s3.objects[result_key(spec)])
    assert size > 524_288
    assert_failed_with_upload(tmp_path, spec, f'result.json is {size} bytes, above 524288')
    assert list(directory.iterdir()) == []


async def test_a_result_of_524288_bytes_is_handed_over(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A25, R39: the limit itself is written."""
    monkeypatch.setattr(handover_module, 'WAIT_S', 0)
    body = b'x' * 524_288
    assert await handover_module.hand_over(tmp_path, body) == 'the result sidecar did not answer within 0 seconds'
    assert (tmp_path / 'result.json').read_bytes() == body


async def test_an_ack_with_the_hash_keeps_the_finished(tmp_path: Path) -> None:
    """A25, R39, R36, D48: the `finished` carries that hash, of the bytes as written, which S3 holds; result.json is
    readable by the sidecar's user, also under a umask that would keep it from it (k8s R4)."""
    spec = job_spec()
    umask = os.umask(0o077)
    try:
        code, s3, body = await handed_over(tmp_path, spec, ack)
    finally:
        os.umask(umask)
    assert code == EXIT_FINISHED
    assert body == s3.objects[result_key(spec)]
    finished = outcome_of(tmp_path)
    assert (finished.state, finished.reason, finished.result_sha256) == ('finished', None, sha256(body))
    directory = tmp_path / 'result'
    assert sorted(path.name for path in directory.iterdir()) == ['ack', 'result.json']
    assert (directory / 'result.json').stat().st_mode & 0o777 == 0o644


@pytest.mark.parametrize(
    'text',
    [json.dumps({'sha256': 'ab' * 32}), '{}', json.dumps({'sha256': None}), '["sha256"]', 'not json'],
    ids=['another', 'none', 'null', 'a-list', 'not-json'],
)
async def test_an_ack_without_the_hash_fails_with_upload(tmp_path: Path, text: str) -> None:
    """A25, R39, R19."""
    spec = job_spec()
    code, _, _ = await handed_over(tmp_path, spec, lambda body: ('ack', text.encode()))
    assert code == EXIT_FAILED
    assert_failed_with_upload(tmp_path, spec, f"the result sidecar's ack does not hold result.json's SHA-256: {text}")


async def test_an_ack_that_is_not_utf8_fails_with_upload(tmp_path: Path) -> None:
    """A25, R39, R19: an `ack` whose bytes aren't UTF-8, with another `sha256`."""
    spec = job_spec()
    code, _, _ = await handed_over(tmp_path, spec, lambda body: ('ack', b'{"sha256": "\xff\xfe"}'))
    assert code == EXIT_FAILED
    detail = 'the result sidecar\'s ack does not hold result.json\'s SHA-256: {"sha256": "��"}'
    assert_failed_with_upload(tmp_path, spec, detail)


async def test_an_error_fails_with_upload_and_its_text(tmp_path: Path) -> None:
    """A25, R39, R19."""
    spec = job_spec()
    text = '{"status": 403, "body": "jobresults.shibui-runtime.crichter.io is forbidden"}'
    code, _, _ = await handed_over(tmp_path, spec, lambda body: ('error', text.encode()))
    assert code == EXIT_FAILED
    assert_failed_with_upload(tmp_path, spec, f'the result sidecar answered with an error: {text}')


async def test_no_answer_fails_with_upload(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A25, R39, R19: the 630 seconds shortened."""
    monkeypatch.setattr(handover_module, 'WAIT_S', 0.3)
    directory = tmp_path / 'result'
    directory.mkdir()
    spec = job_spec()
    code, _, _ = await run(tmp_path, spec, lines=finished_lines(spec), cfg=config(result_dir=directory))
    assert code == EXIT_FAILED
    assert_failed_with_upload(tmp_path, spec, 'the result sidecar did not answer within 0.3 seconds')
    assert [path.name for path in directory.iterdir()] == ['result.json']


async def test_a_write_that_fails_fails_with_upload(tmp_path: Path) -> None:
    """A25, R39, R19: a directory that isn't there."""
    directory = tmp_path / 'missing'
    spec = job_spec()
    code, _, _ = await run(tmp_path, spec, lines=finished_lines(spec), cfg=config(result_dir=directory))
    assert code == EXIT_FAILED
    error = f"[Errno 2] No such file or directory: '{directory / 'result.json.tmp'}'"
    assert_failed_with_upload(tmp_path, spec, f'handing result.json to the sidecar: {error}')


async def test_result_json_appears_only_through_a_rename(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A25, R39: written whole to a file of another name in the same directory, then renamed; none is left."""
    directory = tmp_path / 'result'
    seen: list[tuple[Path, str, bool, bytes]] = []
    replace = os.replace

    def replacing(src: Any, dst: Any) -> None:
        if Path(dst).parent == directory:
            seen.append((Path(src), Path(dst).name, Path(dst).exists(), Path(src).read_bytes()))
        replace(src, dst)

    monkeypatch.setattr(handover_module.os, 'replace', replacing)
    spec = job_spec()
    code, s3, body = await handed_over(tmp_path, spec, ack)
    assert code == EXIT_FINISHED
    assert body == s3.objects[result_key(spec)]
    assert seen == [(directory / 'result.json.tmp', 'result.json', False, body)]
    assert sorted(path.name for path in directory.iterdir()) == ['ack', 'result.json']


async def test_the_outcome_is_written_after_the_handover(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A25, R36, R39: the handover after the uploads (result.json and the session in S3), the outcome after the
    sidecar's answer."""
    spec = job_spec()
    sid = spec['session']['session_id']
    directory = tmp_path / 'result'
    termination = paths(tmp_path).termination_log
    s3 = FakeS3()
    uploaded: list[bool] = []
    written: list[tuple[bool, bool]] = []
    write = job_module.Worker.write_outcome

    def writing(self: Any, outcome: c.JobOutcome) -> None:
        written.append(((directory / 'ack').exists(), termination.exists()))
        write(self, outcome)

    def answer(body: bytes) -> tuple[str, bytes]:
        uploaded.append(result_key(spec) in s3.objects and c.session_key(UUID(sid)) in s3.objects)
        return ack(body)

    monkeypatch.setattr(job_module.Worker, 'write_outcome', writing)
    code, _, _ = await handed_over(tmp_path, spec, answer, s3=s3)
    assert code == EXIT_FINISHED
    assert uploaded == [True]
    assert written == [(True, False)]
    assert outcome_of(tmp_path).state == 'finished'


# --- A26: a SIGTERM during the run, and after it (R41, D50) ---


def again(caplog: pytest.LogCaptureFixture) -> int:
    """How many SIGTERMs after the first the worker's handler took (R41)."""
    return caplog.text.count('SIGTERM again: it changes nothing')


def ack_with_sigterms(count: int) -> Answer:
    """The sidecar's ack (R40), with `count` SIGTERMs to the worker as it answers, during the handover's wait (R39)."""

    def answer(body: bytes) -> tuple[str, bytes]:
        sigterm(count)
        return ack(body)

    return answer


@pytest.mark.parametrize('signals', [1, 2])
@pytest.mark.parametrize('subtype', ['error_during_execution', 'success'], ids=['an-error', 'a-valid-success'])
async def test_a_sigterm_during_the_run_ends_with_143(
    tmp_path: Path, subtype: str, signals: int, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """Worker A26: R41's run case, R18, R20, R39, R36, D45, R22, D50: a SIGTERM during the run, the `result` event
    claude writes on SIGINT an error or a valid `success`; with 2 `signals`, a second at the uploads."""
    monkeypatch.setattr(handover_module, 'WAIT_S', 0.3)
    directory = tmp_path / 'result'
    directory.mkdir()
    spec = job_spec()
    sid = spec['session']['session_id']
    termination = paths(tmp_path).termination_log
    transcript = project_dir(paths(tmp_path)) / f'{sid}.jsonl'
    after_the_line(monkeypatch, b'"init"', sigterm)
    if signals == 2:
        sigterm_at_the_uploads(monkeypatch)
    started = time.monotonic()
    code, s3, _ = await run(
        tmp_path,
        spec,
        start=True,
        cfg=config(result_dir=directory),
        lines=[init_event(sid)],
        sleep_s=30,
        on_stop=[result_event(sid, subtype)],
        stop_exit_code=0,
        write_files={str(transcript): '{"type":"user"}\n', str(termination): '{"version":1,"state":"finished"}'},
    )
    assert time.monotonic() - started < 15
    assert code == EXIT_SIGTERM
    assert (tmp_path / 'record.json.signals').read_text().split()[0] == str(int(signal.SIGINT))
    assert c.session_key(UUID(sid)) in s3.objects
    task, job = UUID(spec['task_id']), UUID(spec['job_id'])
    assert [name for name in ARTIFACTS if c.artifact_key(task, job, name) not in s3.objects] == []
    assert list(directory.iterdir()) == []
    assert termination.read_bytes() == b''
    assert 'stopping claude: the SIGTERM' in caplog.text
    assert 'SIGTERM during the run, before a valid result: no handover and no outcome' in caplog.text
    assert again(caplog) == signals - 1


@pytest.mark.parametrize('signals', [1, 2])
async def test_a_sigterm_after_a_valid_success_finishes_as_usual(
    tmp_path: Path, signals: int, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """Worker A26: R41's case of a valid `success` before the SIGTERM, R19, R39, R36, R22: the SIGTERM once the valid
    `success` came, while claude lingers (R19's wait); with 2 `signals`, a second during the handover's wait."""
    spec = job_spec()
    after_the_line(monkeypatch, b'"type": "result"', sigterm)
    code, _, body = await handed_over(tmp_path, spec, ack_with_sigterms(signals - 1), start=True, sleep_s=30)
    assert code == EXIT_FINISHED
    finished = outcome_of(tmp_path)
    assert (finished.state, finished.result_sha256) == ('finished', sha256(body))
    assert sorted(path.name for path in (tmp_path / 'result').iterdir()) == ['ack', 'result.json']
    assert 'stopping claude' not in caplog.text
    await until(lambda: again(caplog) == signals - 1)


async def test_a_sigterm_between_a_valid_success_and_a_later_invalid_one_finishes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """Worker A26: R41's case of a valid `success` before the SIGTERM, R19, R39, R36, R22: the SIGTERM handled after
    the valid `success`, before a later `success` without `structured_output`: `finished`, with the handover of the
    valid event and its turns."""
    spec = job_spec()
    sid = spec['session']['session_id']
    valid = result_event(sid, num_turns=2)
    later = result_event(sid, structured_output=None, num_turns=1)
    on_line = job_module.JobRun.on_line

    async def reading(self: job_module.JobRun, line: Any, control: Any) -> None:
        await on_line(self, line, control)
        if isinstance(line, bytes) and b'"heron"' in line and not self.sigterm.is_set():
            sigterm()
            await until(self.sigterm.is_set)  # the handler's, before the next line is read

    monkeypatch.setattr(job_module.JobRun, 'on_line', reading)
    code, _, body = await handed_over(tmp_path, spec, ack, lines=[init_event(sid), valid, later], start=True)
    assert code == EXIT_FINISHED
    finished = outcome_of(tmp_path)
    assert (finished.state, finished.result_sha256, finished.num_turns) == ('finished', sha256(body), 2)
    assert json.loads(body) == valid
    assert 'SIGTERM received' in caplog.text
    assert 'stopping claude' not in caplog.text


@pytest.mark.parametrize('signals', [1, 2])
async def test_a_sigterm_after_an_invalid_success_ends_with_143(
    tmp_path: Path, signals: int, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """Worker A26: R41's run case, R19, R39, R36, R22, D50: a `success` whose structured_output doesn't validate,
    then the SIGTERM, while claude lingers (R19's wait); with 2 `signals`, a second at once."""
    directory = tmp_path / 'result'
    directory.mkdir()
    spec = job_spec()
    sid = spec['session']['session_id']
    after_the_line(monkeypatch, b'"type": "result"', lambda: sigterm(signals))
    lines = [init_event(sid), result_event(sid, structured_output={'code_word': 7})]
    code, _, _ = await run(tmp_path, spec, start=True, cfg=config(result_dir=directory), lines=lines, sleep_s=30)
    assert code == EXIT_SIGTERM
    assert list(directory.iterdir()) == []
    assert paths(tmp_path).termination_log.read_bytes() == b''
    assert again(caplog) == signals - 1


@pytest.mark.parametrize('signals', [1, 2])
async def test_a_sigterm_after_the_run_finishes_as_usual(
    tmp_path: Path, signals: int, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """Worker A26: R41's case of a run that has ended, R20, R39, R36, R22: the SIGTERM as the uploads start; with 2
    `signals`, a second during the handover's wait."""
    sigterm_at_the_uploads(monkeypatch)
    spec = job_spec()
    code, _, body = await handed_over(tmp_path, spec, ack_with_sigterms(signals - 1), start=True)
    assert code == EXIT_FINISHED
    finished = outcome_of(tmp_path)
    assert (finished.state, finished.result_sha256) == ('finished', sha256(body))
    assert sorted(path.name for path in (tmp_path / 'result').iterdir()) == ['ack', 'result.json']
    await until(lambda: again(caplog) == signals - 1)


@pytest.mark.parametrize('signals', [1, 2])
async def test_a_sigterm_after_a_failed_run_finishes_as_usual(
    tmp_path: Path, signals: int, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """Worker A26: R41's case of a run that has ended, R19, R39, R36, R22: a failed run, then the SIGTERM at the
    uploads; with 2 `signals`, a second at once."""
    sigterm_at_the_uploads(monkeypatch, signals)
    directory = tmp_path / 'result'
    directory.mkdir()
    spec = job_spec()
    sid = spec['session']['session_id']
    lines = [init_event(sid), result_event(sid, 'error_max_turns')]
    code, _, _ = await run(tmp_path, spec, start=True, lines=lines, cfg=config(result_dir=directory))
    assert code == EXIT_FAILED
    assert outcome_of(tmp_path).reason == 'max_turns'
    assert list(directory.iterdir()) == []
    assert again(caplog) == signals - 1
