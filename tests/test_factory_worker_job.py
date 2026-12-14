"""The worker end to end, with a stubbed broker, S3, git and `claude` (worker A2 to A7, A17), the cancel (A10, R30),
a job without credentials (A12, R32), the job file (A23, D42), the outcome and the ready file (A24, R20, R36, R38,
D45, D46 and D48), and the stop on SIGTERM before the job is read, around the preparation and beside R30's cancel (A26,
R41, D50; the run's other cases are in test_factory_worker_outcome)."""

from __future__ import annotations

import asyncio
import dataclasses
import hashlib
import json
import logging
import signal
import time
from collections.abc import Callable
from collections.abc import Mapping
from collections.abc import Sequence
from pathlib import Path
from typing import Any
from uuid import UUID
from uuid import uuid4

import pytest

from shibui_runtime.factory import contracts as c
from shibui_runtime.factory.proc import CmdResult
from shibui_runtime.factory.proc import Runner
from shibui_runtime.factory.storage import Storage
from shibui_runtime.factory.worker import job as job_module
from shibui_runtime.factory.worker import main as main_module
from shibui_runtime.factory.worker import process as process_module
from shibui_runtime.factory.worker import stream as stream_module
from shibui_runtime.factory.worker.job import ARTIFACTS
from shibui_runtime.factory.worker.job import EXIT_FAILED
from shibui_runtime.factory.worker.job import EXIT_FINISHED
from shibui_runtime.factory.worker.job import EXIT_INVALID
from shibui_runtime.factory.worker.job import EXIT_SIGTERM
from shibui_runtime.factory.worker.job import Worker
from shibui_runtime.factory.worker.outcome import CUT
from shibui_runtime.factory.worker.outcome import OUTCOME_MAX_BYTES
from shibui_runtime.factory.worker.process import Control
from shibui_runtime.factory.worker.repo import SetupError
from tests.factory_fakes import ENV
from tests.factory_fakes import FIXTURES
from tests.factory_fakes import LONG_TOKEN
from tests.factory_fakes import NO_SECRETS
from tests.factory_fakes import NOW
from tests.factory_fakes import WORKSPACE_RULES_TEXT
from tests.factory_fakes import WORKSPACE_TEXT
from tests.factory_fakes import FakeBroker
from tests.factory_fakes import FakeRunner
from tests.factory_fakes import FakeS3
from tests.factory_fakes import after_the_line
from tests.factory_fakes import config
from tests.factory_fakes import ended
from tests.factory_fakes import init_event
from tests.factory_fakes import job_spec
from tests.factory_fakes import kill_if_alive
from tests.factory_fakes import outcome_of
from tests.factory_fakes import paths
from tests.factory_fakes import project_dir
from tests.factory_fakes import recorded
from tests.factory_fakes import result_event
from tests.factory_fakes import result_of
from tests.factory_fakes import run
from tests.factory_fakes import scenario_env
from tests.factory_fakes import sigterm
from tests.factory_fakes import sigterm_at_the_uploads
from tests.factory_fakes import stub_claude
from tests.factory_fakes import success
from tests.factory_fakes import until

# I1's session and result schema (worker I1, Nov 2 2026): the stream fixture is that run's stream.jsonl
FIXTURE_SESSION = UUID('b79457d3-be3d-4000-aa98-0d919afe3669')
I1_RESULT_SCHEMA = {
    'type': 'object',
    'properties': {
        'heading': {'type': 'string', 'description': 'The first heading of docs/specs/README.md, without the #'},
        'code_word': {'type': 'string', 'description': 'The code word given in this prompt'},
    },
    'required': ['heading', 'code_word'],
    'additionalProperties': False,
}


# --- A2: a recorded stream gives the expected events and outcome ---


async def test_recorded_stream_gives_events_and_result(tmp_path: Path) -> None:
    """A2, R16: I1's stream (Claude Code 2.1.316, Haiku, in the factory-worker container), trimmed: no usage blobs or
    signatures, short init lists and tool results. Its thinking deltas carry no text (I1: `-p` streams none, whatever
    showThinkingSummaries says), so they publish nothing (R16's empty deltas); Haiku wrote no text."""
    spec = job_spec(session={'mode': 'new', 'session_id': str(FIXTURE_SESSION)}, result_schema=I1_RESULT_SCHEMA)
    lines = (FIXTURES / 'stream_i1.jsonl').read_text().splitlines()
    code, broker, s3, _ = await run(tmp_path, spec, lines=lines)
    assert code == EXIT_FINISHED
    task, job = UUID(spec['task_id']), UUID(spec['job_id'])
    kinds = [(e.kind, getattr(e, 'text', None) or getattr(e, 'partial_json', None) or e.name) for _, e in broker.events]
    assert kinds == [
        ('tool_use', 'Read'),
        ('tool_result', 'Read'),
        ('result_delta', '{"heading": "Specs'),
        ('result_delta', '", "code_word": "osprey-27'),
        ('result_delta', '"}'),
    ]
    assert [e.seq for _, e in broker.events] == list(range(5))
    assert {(e.attempt, e.task_id, e.job_id) for _, e in broker.events} == {(1, task, job)}
    assert [key for key, _ in broker.events] == [c.job_event_key(task, job, e.kind) for _, e in broker.events]
    tool_use = broker.events[0][1]
    assert json.loads(tool_use.input_preview) == {'file_path': '/home/factory/work/runtime/docs/specs/README.md'}
    tool_result = broker.events[1][1]
    read = next(json.loads(line) for line in lines if '"type":"tool_result"' in line)
    assert (tool_result.is_error, tool_result.preview) == (False, read['message']['content'][0]['content'])
    assert tool_result.preview.startswith('1\t# Specs\n')

    finished = outcome_of(tmp_path)
    assert finished.state == 'finished'
    assert result_of(s3, spec) == {'heading': 'Specs', 'code_word': 'osprey-27'}
    assert finished.session_id == FIXTURE_SESSION
    assert finished.num_turns == 3
    assert finished.cost_usd == pytest.approx(0.0062941)
    assert finished.duration_s == pytest.approx(4.795)
    assert finished.warnings == ()
    assert finished.artifact_keys == tuple(c.artifact_key(task, job, name) for name in job_module.ARTIFACTS)
    assert s3.objects[c.artifact_key(task, job, 'stream.jsonl')] == ''.join(f'{line}\n' for line in lines).encode()
    assert c.session_key(FIXTURE_SESSION) in s3.objects


# --- A23: the job file (R5, R6, R22, D42) ---


@pytest.mark.parametrize('ends', ['finished', 'failed'])
async def test_a_job_file_runs(tmp_path: Path, ends: str, caplog: pytest.LogCaptureFixture) -> None:
    """Worker A23: R5, R22 (0 for a `finished` outcome, 1 for a `failed` one), R36, D42."""
    spec = job_spec()
    sid = spec['session']['session_id']
    lines = success(sid) if ends == 'finished' else [init_event(sid)]
    code, broker, _, _ = await run(tmp_path, spec, lines=lines)
    assert code == (EXIT_FINISHED if ends == 'finished' else EXIT_FAILED)
    assert broker.log == ['watch']  # R30
    assert outcome_of(tmp_path).state == ends
    assert [r.getMessage() for r in caplog.records if r.levelno >= logging.ERROR] == []


async def test_nothing_but_the_watch_and_the_events_reach_the_broker(tmp_path: Path) -> None:
    """Worker A24: R30, R36 (contracts R20): the worker subscribes to its task's status events and publishes its job's
    events; its end is its outcome, and no `started`, heartbeat or final message goes through the broker."""
    spec = job_spec()
    code, broker, _, _ = await run(tmp_path, spec, lines=success(spec['session']['session_id']))
    assert code == EXIT_FINISHED
    assert broker.log == ['watch']
    assert all(key.startswith(f'task.{spec["task_id"]}.job.{spec["job_id"]}.') for key, _ in broker.events)
    assert outcome_of(tmp_path).state == 'finished'


@pytest.mark.parametrize(
    'body',
    [
        b'not json',
        json.dumps(job_spec(version=2)).encode(),
        json.dumps(job_spec(kind='command')).encode(),
        json.dumps({**job_spec(), 'result_schema': {'type': 'array'}}).encode(),
    ],
)
async def test_an_invalid_job_file_exits_2(tmp_path: Path, body: bytes, caplog: pytest.LogCaptureFixture) -> None:
    """Worker A23: R6, D42."""
    code, broker, _, runner = await run(tmp_path, body)
    assert code == EXIT_INVALID
    assert broker.log == []
    assert runner.calls == []
    assert 'the job file does not validate' in caplog.text


async def test_no_scratch_dir_still_writes_one_failed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """R36 (contracts R20): the job's scratch dir can't be made (a full /tmp) after the ready file: still exactly one
    outcome, `failed` with `setup`."""

    def full(**kwargs: Any) -> str:
        raise OSError(28, 'No space left on device')

    monkeypatch.setattr(job_module.tempfile, 'mkdtemp', full)
    broker = FakeBroker()
    job_file = tmp_path / 'job.json'
    job_file.write_text(json.dumps(job_spec()))
    worker = Worker(
        config(job_file=str(job_file)),
        broker,
        Storage(FakeS3(), 'b'),
        claude_version='2.1.316',
        runner=FakeRunner(),  # type: ignore[arg-type]
        paths=dataclasses.replace(paths(tmp_path), scratch=None),
    )
    assert await worker.run() == EXIT_FAILED
    assert (outcome_of(tmp_path).reason, 'No space left' in outcome_of(tmp_path).detail) == ('setup', True)


# --- R19 end to end (A3) ---


async def test_non_zero_exit_after_a_success_finishes(tmp_path: Path) -> None:
    spec = job_spec()
    code, _, _, _ = await run(tmp_path, spec, lines=success(spec['session']['session_id']), exit_code=3)
    assert code == EXIT_FINISHED
    assert outcome_of(tmp_path).state == 'finished'


async def test_a_success_without_a_total_finishes_without_a_cost(tmp_path: Path) -> None:
    """R19, contracts D10: a `success` result event without `total_cost_usd` gives a `finished` without a cost, not
    0.0, which the orchestrator would record as the session's total."""
    spec = job_spec()
    sid = spec['session']['session_id']
    event = result_event(sid)
    del event['total_cost_usd']
    code, _, _, _ = await run(tmp_path, spec, lines=[init_event(sid), event])
    assert code == EXIT_FINISHED
    finished = outcome_of(tmp_path)
    assert finished.state == 'finished'
    assert finished.cost_usd is None
    assert finished.own_cost_usd is None  # R19: no result event carried `model_usage_since_last_result`


async def test_finished_carries_the_runs_own_cost(tmp_path: Path) -> None:
    """R19, A3 (contracts D14): a real result event (a deployment, Haiku, Claude Code 2.1.316): `finished` carries its
    `total_cost_usd` as `cost_usd` and the cost since the last result event as `own_cost_usd`."""
    event = json.loads((FIXTURES / 'result_own_cost.json').read_text())
    sid = event['session_id']
    schema = {'type': 'object', 'properties': {'slept': {'type': 'boolean'}}, 'required': ['slept']}
    spec = job_spec(session={'mode': 'new', 'session_id': sid}, result_schema=schema)
    code, _, _, _ = await run(tmp_path, spec, lines=[init_event(sid), event])
    assert code == EXIT_FINISHED
    finished = outcome_of(tmp_path)
    assert finished.state == 'finished'
    assert (finished.cost_usd, finished.own_cost_usd) == (pytest.approx(0.00369487), pytest.approx(0.00369487))


async def test_failed_carries_the_own_cost_of_every_result_event(tmp_path: Path) -> None:
    """R19, A3: a real run with two result events and no `structured_output`: `failed` carries the costs since the
    last event, both added, and the last event's total."""
    events = [json.loads(line) for line in (FIXTURES / 'result_own_cost_two_events.jsonl').read_text().splitlines()]
    sid = events[0]['session_id']
    spec = job_spec(session={'mode': 'new', 'session_id': sid})
    code, _, _, _ = await run(tmp_path, spec, lines=[init_event(sid), *events])
    assert code == EXIT_FAILED
    failed = outcome_of(tmp_path)
    assert (failed.reason, failed.cost_usd) == ('no_structured_output', pytest.approx(0.00113194))
    assert failed.own_cost_usd == pytest.approx(0.00054662 + 0.00058532)


async def test_a_failure_writes_failed_and_exits_1(tmp_path: Path) -> None:
    spec = job_spec()
    sid = spec['session']['session_id']
    lines = [init_event(sid), result_event(sid, 'error_max_turns')]
    code, _, s3, _ = await run(tmp_path, spec, lines=lines, exit_code=1, stderr='boom')
    assert code == EXIT_FAILED
    failed = outcome_of(tmp_path)
    assert (failed.reason, failed.session_id, failed.cost_usd) == ('max_turns', UUID(sid), 0.0062)
    for part in ('subtype error_max_turns', 'exit code 1', 'boom'):
        assert part in failed.detail
    assert c.session_key(UUID(sid)) in s3.objects  # R20: uploaded after a failure too


async def test_no_result_event_is_a_claude_error(tmp_path: Path) -> None:
    spec = job_spec()
    code, _, _, _ = await run(tmp_path, spec, lines=[init_event(spec['session']['session_id'])], exit_code=1)
    assert code == EXIT_FAILED
    assert outcome_of(tmp_path).reason == 'claude_error'
    assert 'no result event' in outcome_of(tmp_path).detail


async def test_a_token_cut_by_the_stderr_tail_is_redacted(tmp_path: Path) -> None:
    """R19: the last 2,000 characters of stderr start inside the token."""
    token = LONG_TOKEN
    spec = job_spec()
    lines = [init_event(spec['session']['session_id'])]
    code, _, _, _ = await run(
        tmp_path, spec, lines=lines, exit_code=1, stderr=token + 'y' * 1990, cfg=config(gitlab_token=token)
    )
    assert code == EXIT_FAILED
    assert 'KLMNOP' not in outcome_of(tmp_path).detail


@pytest.mark.parametrize('subtype', ['success', 'error_max_turns'])
async def test_a_fork_without_an_init_event_fails(tmp_path: Path, subtype: str) -> None:
    """R17: without the init event a fork without a given ID has no session of its own, however the run ends; the
    result event's ID isn't taken, since it was neither checked against the source nor uploaded. R19's detail stays."""
    source, copy = uuid4(), uuid4()
    s3 = FakeS3({c.session_key(source): b'{"type":"user"}\n'})
    spec = job_spec(session={'mode': 'fork', 'source_session_id': str(source)})
    lines = [result_event(copy, subtype)]
    code, _, s3, _ = await run(
        tmp_path, spec, s3=s3, lines=lines, write_transcript=False, exit_code=3, stderr='warning: X'
    )
    assert code == EXIT_FAILED
    failed = outcome_of(tmp_path)
    assert failed.reason == 'claude_error'
    for part in ('no init event', f'subtype {subtype}', 'exit code 3', 'warning: X'):
        assert part in failed.detail
    assert failed.session_id is None
    assert not [key for key in s3.uploaded() if key.startswith('sessions/')]


@pytest.mark.parametrize(
    ('slack', 'lead', 'kept'),
    [
        (0, 50, b'a' * 7 + b'***' + b'b' * 90),  # cut back to 100 bytes, inside the token: redacted first
        (100, 50, b'a' * 50 + b'***' + b'b' * 90),  # 162 bytes, within the slack: not cut yet
        (100, 150, b'a' * 7 + b'***' + b'b' * 90),  # 262 bytes, past the slack: cut back to 100, not to 200
    ],
    ids=['cut', 'within-the-slack', 'past-the-slack'],
)
async def test_stderr_log_is_redacted_before_its_tail_is_cut(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, slack: int, lead: int, kept: bytes
) -> None:
    """R19: stderr.log keeps the last STDERR_KEEP bytes of stderr, cut back to them once it passes STDERR_KEEP +
    STDERR_SLACK; the cut falls inside the token."""
    monkeypatch.setattr(process_module, 'STDERR_KEEP', 100)
    monkeypatch.setattr(process_module, 'STDERR_SLACK', slack)
    token = LONG_TOKEN
    spec = job_spec()
    sid = spec['session']['session_id']
    code, _, s3, _ = await run(
        tmp_path, spec, lines=success(sid), stderr='a' * lead + token + 'b' * 90, cfg=config(gitlab_token=token)
    )
    assert code == EXIT_FINISHED
    log = s3.objects[c.artifact_key(UUID(spec['task_id']), UUID(spec['job_id']), 'stderr.log')]
    assert log == kept


async def test_stream_jsonl_is_redacted_and_keeps_its_newest_lines(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """R20: stdout's lines as read, each redacted (R19), the newest whole lines within STREAM_KEEP bytes; a line
    dropped unread isn't in it."""
    spec = job_spec()
    sid = spec['session']['session_id']
    init, result = json.dumps(init_event(sid)), json.dumps(result_event(sid))
    kept = [init, 'not json, with *** in it', result]
    # exactly the kept lines' redacted size: counting a line before its redaction would drop the init line too
    monkeypatch.setattr(stream_module, 'STREAM_KEEP', sum(len(line) + 1 for line in kept))
    old = 'not json, read first: ' + 'x' * 200
    overlong = '{"type": "x", "pad": "' + 'y' * (10 * 1024 * 1024) + '"}'
    code, _, s3, _ = await run(
        tmp_path,
        spec,
        lines=[old, init, f'not json, with {LONG_TOKEN} in it', overlong, result],
        cfg=config(gitlab_token=LONG_TOKEN),
    )
    assert code == EXIT_FINISHED
    log = s3.objects[c.artifact_key(UUID(spec['task_id']), UUID(spec['job_id']), 'stream.jsonl')].decode()
    assert log.splitlines() == kept
    assert len(outcome_of(tmp_path).warnings) == 3  # the two non-JSON lines and the overlong one (R16)


async def test_every_job_event_is_redacted(tmp_path: Path) -> None:
    """D34, R19: the job's three tokens in a tool's input, its result and a text delta reach no event."""
    spec = job_spec()
    sid = spec['session']['session_id']
    use = {'type': 'tool_use', 'id': 'toolu_1', 'name': 'Bash', 'input': {'command': 'echo gh-secret; env'}}
    result = {'type': 'tool_result', 'tool_use_id': 'toolu_1', 'content': 'gh-secret\nGITLAB_TOKEN=gl-secret'}
    text = {'type': 'content_block_delta', 'index': 0, 'delta': {'type': 'text_delta', 'text': 'oauth-secret.'}}
    lines = [
        init_event(sid),
        {'type': 'assistant', 'message': {'content': [use]}, 'parent_tool_use_id': None},
        {'type': 'user', 'message': {'role': 'user', 'content': [result]}, 'parent_tool_use_id': None},
        {'type': 'stream_event', 'event': text, 'parent_tool_use_id': None},
        result_event(sid),
    ]
    code, broker, _, _ = await run(tmp_path, spec, lines=lines)
    assert code == EXIT_FINISHED
    published = [event.model_dump_json() for _, event in broker.events]
    assert [event.kind for _, event in broker.events] == ['tool_use', 'tool_result', 'text']
    assert not any(token in body for body in published for token in ('gh-secret', 'gl-secret', 'oauth-secret'))
    assert broker.events[1][1].preview == '***\nGITLAB_TOKEN=***'  # type: ignore[attr-defined]


async def test_stream_jsonl_keeps_the_lines_read_before_a_crash(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """R20, after a failure too: the run raises after two lines were read, so there's no stderr, but stream.jsonl
    holds the two lines."""
    spec = job_spec()
    lines = [json.dumps(init_event(spec['session']['session_id'])), '{"type": "system", "subtype": "status"}']

    async def crash_after_two_lines(cmd: list[str], *, on_line: Any, **kwargs: Any) -> Any:
        control = Control(asyncio.Event(), asyncio.Event())
        for line in lines:
            await on_line(line.encode(), control)
        raise RuntimeError('a bug after two lines')

    monkeypatch.setattr(job_module, 'run_claude', crash_after_two_lines)
    code, _, s3, _ = await run(tmp_path, spec)
    assert code == EXIT_FAILED
    failed = outcome_of(tmp_path)
    assert failed.reason == 'claude_error'
    assert 'a bug after two lines' in failed.detail
    key = {name: c.artifact_key(UUID(spec['task_id']), UUID(spec['job_id']), name) for name in ARTIFACTS}
    assert s3.objects[key['stream.jsonl']].decode().splitlines() == lines
    assert key['stderr.log'] not in s3.objects
    assert key['stream.jsonl'] in failed.artifact_keys


async def test_unexpected_session_id_fails_and_stops_the_run(tmp_path: Path) -> None:
    """R17: nobody could find that session."""
    spec = job_spec()
    other = uuid4()
    started = time.monotonic()
    code, _, _, _ = await run(tmp_path, spec, lines=[init_event(other)], sleep_s=20, on_stop=[result_event(other)])
    assert time.monotonic() - started < 10
    assert code == EXIT_FAILED
    assert outcome_of(tmp_path).reason == 'claude_error'
    assert str(other) in outcome_of(tmp_path).detail


async def test_non_json_and_overlong_lines_are_skipped_and_named(tmp_path: Path) -> None:
    """R16: skipped, logged and named in the final message's warnings."""
    spec = job_spec()
    sid = spec['session']['session_id']
    lines = [init_event(sid), 'this is not json', '{"type": "x", "pad": "' + 'y' * (10 * 1024 * 1024) + '"}']
    code, _, _, _ = await run(tmp_path, spec, lines=[*lines, result_event(sid)])
    assert code == EXIT_FINISHED
    warnings = outcome_of(tmp_path).warnings
    assert any('line 2 skipped, not JSON: this is not json' in w for w in warnings)
    assert any('line 3 skipped' in w and 'over the 10 MB limit' in w for w in warnings)


# --- A5: the wall-clock limit ---


async def test_a_claude_that_ignores_signals_is_killed_at_the_limit(tmp_path: Path) -> None:
    """R18: SIGINT, SIGTERM after the grace, SIGKILL after it again: within the limit + 2 graces + 30 s. The SIGKILL
    goes to the process group, so it ends the tool claude started too."""
    spec = job_spec(limits={'timeout_s': 1})
    pid_file = tmp_path / 'tool.pid'
    started = time.monotonic()
    try:
        code, _, _, _ = await run(
            tmp_path,
            spec,
            lines=[init_event(spec['session']['session_id'])],
            ignore_signals=True,
            sleep_s=120,
            spawn={'cmd': ['sleep', '60'], 'pid_file': str(pid_file)},
        )
        elapsed = time.monotonic() - started
        assert code == EXIT_FAILED
        assert outcome_of(tmp_path).reason == 'timeout'
        assert 1 <= elapsed < 1 + 2 * 1 + 30
        signals = (tmp_path / 'record.json.signals').read_text().split()
        assert signals == [str(int(signal.SIGINT)), str(int(signal.SIGTERM))]
        assert ended(int(pid_file.read_text()))
    finally:
        kill_if_alive(pid_file)


async def test_a_tool_that_holds_stdout_after_claude_exits(tmp_path: Path) -> None:
    """R18, R19: claude exits without a result while a tool it started holds stdout open. The exit is seen at once
    (not at the limit), the tool is killed with the group, and the job fails with claude_error, not timeout."""
    spec = job_spec(limits={'timeout_s': 20})
    pid_file = tmp_path / 'tool.pid'
    started = time.monotonic()
    try:
        code, _, _, _ = await run(
            tmp_path,
            spec,
            lines=[init_event(spec['session']['session_id'])],
            exit_code=1,
            spawn={'cmd': ['sleep', '30'], 'pid_file': str(pid_file), 'hold_stdout': True},
        )
        assert time.monotonic() - started < 10
        assert code == EXIT_FAILED
        assert outcome_of(tmp_path).reason == 'claude_error'
        assert 'exit code 1' in outcome_of(tmp_path).detail
        assert ended(int(pid_file.read_text()))
    finally:
        kill_if_alive(pid_file)


async def test_a_process_that_left_the_group_cannot_hold_the_worker(tmp_path: Path) -> None:
    """R19: a tool in a session of its own holds stdout and outlives the SIGKILL to the group; the worker waits a
    bounded time for the pipe and reports the result."""
    spec = job_spec(limits={'timeout_s': 20})
    pid_file = tmp_path / 'tool.pid'
    started = time.monotonic()
    try:
        code, _, s3, _ = await run(
            tmp_path,
            spec,
            lines=success(spec['session']['session_id']),
            spawn={'cmd': ['sleep', '30'], 'pid_file': str(pid_file), 'hold_stdout': True, 'own_session': True},
        )
        assert time.monotonic() - started < 10
        assert code == EXIT_FINISHED
        assert result_of(s3, spec) == {'code_word': 'heron'}
    finally:
        kill_if_alive(pid_file)


async def test_a_success_after_the_stop_finishes(tmp_path: Path) -> None:
    """R19: the result decides, even after the limit."""
    spec = job_spec(limits={'timeout_s': 1})
    sid = spec['session']['session_id']
    code, _, s3, _ = await run(tmp_path, spec, lines=[init_event(sid)], sleep_s=120, on_stop=[result_event(sid)])
    assert code == EXIT_FINISHED
    assert result_of(s3, spec) == {'code_word': 'heron'}


async def test_claude_is_killed_when_it_lingers_after_its_result(tmp_path: Path) -> None:
    """R19: up to FACTORY_STOP_GRACE_S after the result, then killed; the outcome stands."""
    spec = job_spec()
    started = time.monotonic()
    code, _, _, _ = await run(
        tmp_path, spec, lines=success(spec['session']['session_id']), ignore_signals=True, sleep_s=120
    )
    assert time.monotonic() - started < 10
    assert code == EXIT_FINISHED


# --- A6: the session in S3 ---


async def test_resume_restores_keys_into_the_project_dir(tmp_path: Path) -> None:
    """R12: the transcript and the session's directory, at project_dir_name(repo path)."""
    source = uuid4()
    s3 = FakeS3(
        {
            c.session_key(source): b'{"type":"user"}\n',
            f'{c.session_dir_prefix(source)}subagents/agent-1.jsonl': b'{}\n',
            f'{c.session_dir_prefix(source)}tool-results/r1.txt': b'out',
            f'{c.session_dir_prefix(source)}../../escape': b'x',
        }
    )
    spec = job_spec(session={'mode': 'resume', 'source_session_id': str(source)})
    code, _, s3, _ = await run(tmp_path, spec, s3=s3, lines=success(source), write_transcript=False)
    assert code == EXIT_FINISHED
    proj = project_dir(paths(tmp_path))
    downloads = [(call[1], call[2]) for call in s3.calls if call[0] == 'download_file']
    assert downloads == [
        (c.session_key(source), str(proj / f'{source}.jsonl')),
        (f'{c.session_dir_prefix(source)}subagents/agent-1.jsonl', str(proj / str(source) / 'subagents/agent-1.jsonl')),
        (f'{c.session_dir_prefix(source)}tool-results/r1.txt', str(proj / str(source) / 'tool-results/r1.txt')),
    ]
    assert recorded(tmp_path)['cwd'] == str(paths(tmp_path).work_root / 'alpha')
    # a resume writes to its source session, so that is the one uploaded
    assert c.session_key(source) in s3.uploaded()
    assert outcome_of(tmp_path).session_id == source


async def test_a_missing_transcript_fails_with_session_restore(tmp_path: Path) -> None:
    spec = job_spec(session={'mode': 'resume', 'source_session_id': str(uuid4())})
    code, _, _, _ = await run(tmp_path, spec, write_transcript=False)
    assert code == EXIT_FAILED
    assert outcome_of(tmp_path).reason == 'session_restore'
    assert outcome_of(tmp_path).session_id is None


async def test_another_storage_error_of_the_restore_fails_with_setup(tmp_path: Path) -> None:
    """orchestrator R8a and A6: only a missing transcript is `session_restore`; any other storage error is `setup`."""
    source = uuid4()
    s3 = FakeS3({c.session_key(source): b'{"type":"user"}\n'})
    s3.failing_downloads.add(c.session_key(source))
    spec = job_spec(session={'mode': 'resume', 'source_session_id': str(source)})
    code, _, _, _ = await run(tmp_path, spec, s3=s3, write_transcript=False)
    assert code == EXIT_FAILED
    assert outcome_of(tmp_path).reason == 'setup'
    assert 'restoring the session' in outcome_of(tmp_path).detail
    assert outcome_of(tmp_path).session_id is None


async def test_a_failing_listing_of_the_restore_fails_with_setup(tmp_path: Path) -> None:
    """R12, clients D11: the listing's failure is a storage error of the restore, so `setup`, not a crash."""
    source = uuid4()
    s3 = FakeS3({c.session_key(source): b'{"type":"user"}\n'})
    s3.list_fails = True
    spec = job_spec(session={'mode': 'resume', 'source_session_id': str(source)})
    code, _, _, _ = await run(tmp_path, spec, s3=s3, write_transcript=False)
    assert code == EXIT_FAILED
    assert outcome_of(tmp_path).reason == 'setup'
    prefix = c.session_dir_prefix(source)
    assert outcome_of(tmp_path).detail.startswith(f'restoring the session: listing s3://factory-test/{prefix}: ')


async def test_a_failing_session_file_of_the_restore_fails_with_setup(tmp_path: Path) -> None:
    """R12, clients D11: a file under the session's directory that fails to download is `setup` too."""
    source = uuid4()
    key = f'{c.session_dir_prefix(source)}subagents/a.jsonl'
    s3 = FakeS3({c.session_key(source): b'{"type":"user"}\n', key: b'{}\n'})
    s3.failing_downloads.add(key)
    spec = job_spec(session={'mode': 'resume', 'source_session_id': str(source)})
    code, _, _, _ = await run(tmp_path, spec, s3=s3, write_transcript=False)
    assert code == EXIT_FAILED
    assert outcome_of(tmp_path).reason == 'setup'
    assert outcome_of(tmp_path).detail.startswith(f'restoring the session: downloading s3://factory-test/{key}: ')


class RaisingS3(FakeS3):
    """FakeS3 whose download of `key` raises `error`."""

    def __init__(self, objects: dict[str, bytes], key: str, error: Exception) -> None:
        super().__init__(objects)
        self.raising = (key, error)

    def download_file(self, bucket: str, key: str, filename: str) -> None:
        if key == self.raising[0]:
            raise self.raising[1]
        super().download_file(bucket, key, filename)


def named_errors() -> list[Exception]:
    """clients D11: the five classes the restore wraps, one of each."""
    from boto3.exceptions import RetriesExceededError
    from botocore.exceptions import BotoCoreError
    from botocore.exceptions import ClientError
    from s3transfer.exceptions import S3DownloadFailedError

    return [
        BotoCoreError(),
        ClientError({'Error': {'Code': '500'}}, 'GetObject'),
        RetriesExceededError(None),
        S3DownloadFailedError('the object changed'),
        OSError('disk full'),
    ]


@pytest.mark.parametrize('error', named_errors(), ids=lambda e: type(e).__name__)
@pytest.mark.parametrize('where', ['transcript', 'session file'])
async def test_the_restore_wraps_the_named_errors(tmp_path: Path, error: Exception, where: str) -> None:
    """clients D11: S3's, AWS's, the network's and the disk's failures become RestoreError, a StorageError, with
    the files written before."""
    from shibui_runtime.factory.storage import RestoreError

    source = uuid4()
    file_key = f'{c.session_dir_prefix(source)}tool-results/r1.txt'
    key = c.session_key(source) if where == 'transcript' else file_key
    s3 = RaisingS3({c.session_key(source): b'{"type":"user"}\n', file_key: b'out'}, key, error)
    proj = tmp_path / 'projects' / 'p'
    with pytest.raises(RestoreError, match=f'downloading s3://bucket/{key}: ') as raised:
        await Storage(s3, 'bucket').restore_session(source, proj)
    assert raised.value.__cause__ is error
    assert raised.value.written == ([] if where == 'transcript' else [proj / f'{source}.jsonl'])


@pytest.mark.parametrize('where', ['transcript', 'session file'])
async def test_the_restore_does_not_wrap_a_bug(tmp_path: Path, where: str) -> None:
    """clients D11: any other exception escapes as it is: no catch-all hides a bug."""
    source = uuid4()
    file_key = f'{c.session_dir_prefix(source)}tool-results/r1.txt'
    key = c.session_key(source) if where == 'transcript' else file_key
    s3 = RaisingS3({c.session_key(source): b'{"type":"user"}\n', file_key: b'out'}, key, ValueError('a bug'))
    with pytest.raises(ValueError, match='a bug'):
        await Storage(s3, 'bucket').restore_session(source, tmp_path / 'projects' / 'p')


async def test_after_a_fork_only_the_jobs_own_session_is_uploaded(tmp_path: Path) -> None:
    """R20: never the source session."""
    source, copy = uuid4(), uuid4()
    s3 = FakeS3({c.session_key(source): b'{"type":"user"}\n'})
    proj = project_dir(paths(tmp_path))
    spec = job_spec(session={'mode': 'fork', 'source_session_id': str(source)})  # no given ID: the init event's
    code, _, s3, _ = await run(
        tmp_path,
        spec,
        s3=s3,
        lines=success(copy),
        write_files={str(proj / f'{copy}.jsonl'): 'copy\n', str(proj / str(copy) / 'tool-results' / 'a.txt'): 'a'},
    )
    assert code == EXIT_FINISHED
    sessions = [key for key in s3.uploaded() if key.startswith('sessions/')]
    assert sessions == [c.session_key(copy), f'{c.session_dir_prefix(copy)}tool-results/a.txt']
    assert s3.objects[c.session_key(source)] == b'{"type":"user"}\n'
    assert outcome_of(tmp_path).session_id == copy


async def test_a_fork_that_writes_to_its_source_fails(tmp_path: Path) -> None:
    source = uuid4()
    s3 = FakeS3({c.session_key(source): b'{"type":"user"}\n'})
    spec = job_spec(session={'mode': 'fork', 'source_session_id': str(source)})
    code, _, s3, _ = await run(tmp_path, spec, s3=s3, lines=success(source), write_transcript=False)
    assert code == EXIT_FAILED
    assert outcome_of(tmp_path).reason == 'claude_error'
    assert not [key for key in s3.uploaded() if key.startswith('sessions/')]


async def test_a_failing_upload_becomes_a_warning(tmp_path: Path) -> None:
    spec = job_spec()
    s3 = FakeS3()
    key = c.artifact_key(UUID(spec['task_id']), UUID(spec['job_id']), 'stderr.log')
    s3.failing_uploads.add(key)
    code, _, s3, _ = await run(tmp_path, spec, s3=s3, lines=success(spec['session']['session_id']))
    assert code == EXIT_FINISHED
    finished = outcome_of(tmp_path)
    assert finished.warnings == (f'upload of {key} failed 3 times: An error occurred (500)',)
    assert key not in finished.artifact_keys
    assert s3.uploaded().count(key) == 3


# --- A17: the uploaded session holds no token (R20, D33) ---

SECRETS = (b'gh-secret', b'gl-secret', b'oauth-secret')  # config()'s tokens, R19's list
# bytes that aren't UTF-8: every byte value, an encoded surrogate, a stray lead byte, with a token among them
NOT_UTF8 = bytes(range(256)) + b'gh-secret' + b'\xed\xa0\x80\xc3'


def session_files(proj: Path, session: str) -> dict[str, Path]:
    return {
        'transcript': proj / f'{session}.jsonl',
        'subagent': proj / session / 'subagents' / 'agent-1.jsonl',
        'plain': proj / session / 'tool-results' / 'plain.txt',
        'binary': proj / session / 'tool-results' / 'binary.bin',
    }


def write_session(proj: Path, session: str) -> dict[str, str]:
    """The binary file, written now; the text files, for the stub to write (its `write_files`)."""
    files = session_files(proj, session)
    files['binary'].parent.mkdir(parents=True)
    files['binary'].write_bytes(NOT_UTF8)
    return {
        str(files['transcript']): '{"type":"user","text":"gh-secret gl-secret oauth-secret"}\n',
        str(files['subagent']): '{"text":"gl-secret and oauth-secret"}\n',
        str(files['plain']): 'nothing secret\n',
    }


async def test_the_uploaded_session_holds_no_token(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A17, R20, D33, R19."""
    spec = job_spec()
    session = spec['session']['session_id']
    proj = project_dir(paths(tmp_path))
    text_files = write_session(proj, session)
    written: list[Path] = []
    write_bytes = Path.write_bytes

    def spy(self: Path, data: Any) -> int:
        written.append(self)
        return write_bytes(self, data)

    monkeypatch.setattr(Path, 'write_bytes', spy)
    code, _, s3, _ = await run(tmp_path, spec, lines=success(session), write_files=text_files)
    assert code == EXIT_FINISHED
    assert outcome_of(tmp_path).warnings == ()
    prefix = c.session_dir_prefix(UUID(session))
    assert [key for key in s3.uploaded() if key.startswith('sessions/')] == [
        c.session_key(UUID(session)),
        f'{prefix}subagents/agent-1.jsonl',
        f'{prefix}tool-results/binary.bin',
        f'{prefix}tool-results/plain.txt',
    ]
    assert s3.objects[c.session_key(UUID(session))] == b'{"type":"user","text":"*** *** ***"}\n'
    assert s3.objects[f'{prefix}subagents/agent-1.jsonl'] == b'{"text":"*** and ***"}\n'
    assert s3.objects[f'{prefix}tool-results/binary.bin'] == bytes(range(256)) + b'***' + b'\xed\xa0\x80\xc3'
    assert s3.objects[f'{prefix}tool-results/plain.txt'] == b'nothing secret\n'  # byte-identical
    for key, body in s3.objects.items():
        if key.startswith('sessions/'):
            assert not [secret for secret in SECRETS if secret in body], key
    files = session_files(proj, session)
    rewritten = sorted(path for path in written if proj in path.parents)
    assert rewritten == sorted([files['transcript'], files['subagent'], files['binary']])  # not plain.txt


async def test_a_session_file_whose_redaction_fails_is_not_uploaded(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A17, R20, D33."""
    spec = job_spec()
    session = spec['session']['session_id']
    proj = project_dir(paths(tmp_path))
    text_files = write_session(proj, session)
    refused = session_files(proj, session)['subagent']
    read_bytes = Path.read_bytes

    def refuse(self: Path) -> bytes:
        if self == refused:
            raise PermissionError(13, 'Permission denied', str(self))
        return read_bytes(self)

    monkeypatch.setattr(Path, 'read_bytes', refuse)
    code, _, s3, _ = await run(tmp_path, spec, lines=success(session), write_files=text_files)
    assert code == EXIT_FINISHED
    prefix = c.session_dir_prefix(UUID(session))
    assert [key for key in s3.uploaded() if key.startswith('sessions/')] == [
        c.session_key(UUID(session)),
        f'{prefix}tool-results/binary.bin',
        f'{prefix}tool-results/plain.txt',
    ]
    assert outcome_of(tmp_path).warnings == (f"redacting {refused}: [Errno 13] Permission denied: '{refused}'",)


async def test_a_resume_restores_the_redacted_session(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A17, D33, R12."""
    spec = job_spec()
    session = spec['session']['session_id']
    first, second = tmp_path / 'first', tmp_path / 'second'
    first.mkdir()
    second.mkdir()
    transcript = str(project_dir(paths(first)) / f'{session}.jsonl')
    code, _, s3, _ = await run(first, spec, lines=success(session), write_files={transcript: 'token gh-secret\n'})
    assert code == EXIT_FINISHED
    restored: list[str] = []
    restore = Storage.restore_session

    async def recording(self: Storage, session_id: UUID, proj: Path) -> list[Path]:
        written = await restore(self, session_id, proj)
        restored.append((proj / f'{session_id}.jsonl').read_text())
        return written

    monkeypatch.setattr(Storage, 'restore_session', recording)
    resume = job_spec(session={'mode': 'resume', 'source_session_id': session})
    code, _, _, _ = await run(second, resume, s3=s3, lines=success(session), write_transcript=False)
    assert code == EXIT_FINISHED
    assert restored == ['token ***\n']


ALL_TOKENS = 'gh-secret gl-secret oauth-secret'  # config()'s tokens


@pytest.mark.parametrize('name', ARTIFACTS)
async def test_each_artifact_is_uploaded_without_a_token(tmp_path: Path, name: str) -> None:
    """R19, R20, D33: each artifact's source holds the three tokens (the prompt, the worker's name in context.json, the
    result event, stderr, a stdout line)."""
    spec = job_spec(prompt=f'The prompt, with {ALL_TOKENS}.')
    sid = spec['session']['session_id']
    result = result_event(sid, structured_output={'code_word': ALL_TOKENS}, result=f'Done, {ALL_TOKENS}.')
    code, _, s3, _ = await run(
        tmp_path,
        spec,
        lines=[init_event(sid), f'not json, with {ALL_TOKENS}', result],
        stderr=f'a warning with {ALL_TOKENS}\n',
        cfg=config(worker_name=f'worker {ALL_TOKENS}'),
    )
    assert code == EXIT_FINISHED
    body = s3.objects[c.artifact_key(UUID(spec['task_id']), UUID(spec['job_id']), name)]
    assert b'***' in body
    assert not [secret for secret in SECRETS if secret in body]


async def test_the_prompt_from_prompt_key(tmp_path: Path) -> None:
    """R11."""
    s3 = FakeS3({'artifacts/t/j/prompt.md': b'the prompt from S3'})
    spec = job_spec(prompt=None, prompt_key='artifacts/t/j/prompt.md')
    code, _, _, _ = await run(tmp_path, spec, s3=s3, lines=success(spec['session']['session_id']))
    assert code == EXIT_FINISHED
    assert recorded(tmp_path)['stdin'] == 'the prompt from S3'
    spec = job_spec(prompt=None, prompt_key='artifacts/t/j/missing.md')
    code, _, _, _ = await run(tmp_path, spec, s3=FakeS3())
    assert (code, outcome_of(tmp_path).reason) == (EXIT_FAILED, 'setup')


# --- A7 (the environment), R13, R14, R15 ---


async def test_claude_gets_the_prompt_on_stdin_and_a_clean_environment(tmp_path: Path) -> None:
    """R14 (stdin), R15, D18 (no worker credentials)."""
    spec = job_spec()
    code, _, _, _ = await run(tmp_path, spec, lines=success(spec['session']['session_id']))
    assert code == EXIT_FINISHED
    rec = recorded(tmp_path)
    assert rec['stdin'] == spec['prompt']
    assert spec['prompt'] not in rec['argv']
    assert rec['cwd'] == str(paths(tmp_path).work_root / 'alpha')
    assert rec['env']['CLAUDE_CODE_DISABLE_AUTO_MEMORY'] == '1'
    assert rec['env']['DISABLE_AUTOUPDATER'] == '1'
    assert rec['env']['CLAUDE_CODE_OAUTH_TOKEN'] == ENV['CLAUDE_CODE_OAUTH_TOKEN']
    assert 'AMQP_URL' not in rec['env']
    assert 'FACTORY_S3_BUCKET' not in rec['env']
    assert rec['env']['GITLAB_TOKEN'] == ENV['GITLAB_TOKEN']  # glab and gh need them


async def test_the_log_line_holds_the_whole_command_and_no_prompt(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """R14, A1: the worker logs the command it runs, `--output-format stream-json` included; the prompt is on stdin."""
    caplog.set_level(logging.INFO, logger=job_module.__name__)
    spec = job_spec()
    code, _, _, _ = await run(tmp_path, spec, lines=success(spec['session']['session_id']))
    assert code == EXIT_FINISHED
    [line] = [r.getMessage() for r in caplog.records if r.getMessage().startswith('running claude in ')]
    argv = recorded(tmp_path)['argv']
    assert line.endswith(': ' + ' '.join([str(tmp_path / 'bin' / 'claude'), *argv]))  # the stub's path, its argv
    assert '-p --output-format stream-json' in line
    assert spec['prompt'] not in line


async def test_anthropic_api_key_does_not_reach_claude(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A7, R3."""
    spec = job_spec()
    sid = spec['session']['session_id']
    original = scenario_env

    def with_key(path: Path, **scenario: Any) -> dict[str, str]:
        return {**original(path, **scenario), 'ANTHROPIC_API_KEY': 'sk-x', 'AWS_SECRET_ACCESS_KEY': 'aws-x'}

    monkeypatch.setattr('tests.factory_fakes.scenario_env', with_key)
    code, _, _, _ = await run(tmp_path, spec, lines=success(sid))
    assert code == EXIT_FINISHED
    env = recorded(tmp_path)['env']
    assert 'ANTHROPIC_API_KEY' not in env
    assert 'AWS_SECRET_ACCESS_KEY' not in env


async def test_setup_commands_run_without_the_workers_credentials(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """D18, R9, D32; R35's sparse checkout after the clone."""
    spec = job_spec()
    original = scenario_env

    def with_credentials(path: Path, **scenario: Any) -> dict[str, str]:
        return {**original(path, **scenario), 'AWS_SECRET_ACCESS_KEY': 'aws-x', 'ANTHROPIC_API_KEY': 'sk-x'}

    monkeypatch.setattr('tests.factory_fakes.scenario_env', with_credentials)
    runner = FakeRunner()
    code, _, _, _ = await run(tmp_path, spec, runner=runner, lines=success(spec['session']['session_id']))
    assert code == EXIT_FINISHED
    assert [args[:2] for args in runner.commands()] == [
        ['git', 'clone'],
        ['git', 'sparse-checkout'],
        ['git', 'rev-parse'],
        ['git', 'checkout'],
        ['make', 'init'],
    ]
    for env in runner.envs:
        assert env is not None
        assert (env['GITHUB_TOKEN'], env['GITLAB_TOKEN']) == (ENV['GITHUB_TOKEN'], ENV['GITLAB_TOKEN'])
        for name in ('AMQP_URL', 'FACTORY_S3_BUCKET', 'AWS_SECRET_ACCESS_KEY', 'ANTHROPIC_API_KEY'):
            assert name not in env


@pytest.mark.parametrize('credentials', [True, False])
async def test_setup_commands_run_without_the_oauth_token(tmp_path: Path, credentials: bool) -> None:
    """D18, R32, R15: with and without credentials, no setup command (the clone, its checkout, `make init`) gets the
    OAuth token; Claude Code does."""
    spec = job_spec(tools={'credentials': credentials})
    runner = FakeRunner()
    code, _, _, _ = await run(tmp_path, spec, runner=runner, lines=success(spec['session']['session_id']))
    assert code == EXIT_FINISHED
    commands = list(zip(runner.commands(), runner.envs, strict=True))
    assert ['make', 'init'] in [args for args, _ in commands]
    for args, env in commands:
        assert env is not None, args
        assert 'CLAUDE_CODE_OAUTH_TOKEN' not in env, args
    assert recorded(tmp_path)['env']['CLAUDE_CODE_OAUTH_TOKEN'] == ENV['CLAUDE_CODE_OAUTH_TOKEN']


API_KEY = 'sk-ant-secret'  # a fake API key


def with_api_key(monkeypatch: pytest.MonkeyPatch) -> Any:
    """The worker's environment with the API key, and the token set empty (R1); a config whose credential is the API
    key."""
    original = scenario_env

    def env(path: Path, **scenario: Any) -> dict[str, str]:
        return {**original(path, **scenario), 'CLAUDE_CODE_OAUTH_TOKEN': '', 'ANTHROPIC_API_KEY': API_KEY}

    monkeypatch.setattr('tests.factory_fakes.scenario_env', env)
    return config(credential=('ANTHROPIC_API_KEY', API_KEY))


@pytest.mark.parametrize('credentials', [True, False])
async def test_claude_gets_the_api_key_and_no_setup_command_gets_either(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, credentials: bool
) -> None:
    """R3, R15, D18, R32: the API key given, the token set empty in the worker's environment; with and without
    credentials."""
    cfg = with_api_key(monkeypatch)
    spec = job_spec(tools={'credentials': credentials})
    runner = FakeRunner()
    code, _, _, _ = await run(tmp_path, spec, runner=runner, cfg=cfg, lines=success(spec['session']['session_id']))
    assert code == EXIT_FINISHED
    commands = list(zip(runner.commands(), runner.envs, strict=True))
    assert ['make', 'init'] in [args for args, _ in commands]
    for args, env in commands:
        assert env is not None, args
        assert 'CLAUDE_CODE_OAUTH_TOKEN' not in env, args
        assert 'ANTHROPIC_API_KEY' not in env, args
    claude = recorded(tmp_path)['env']
    assert claude['ANTHROPIC_API_KEY'] == API_KEY
    assert 'CLAUDE_CODE_OAUTH_TOKEN' not in claude


async def test_the_api_key_is_redacted_as_the_tokens_are(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """R19, R20, D33, D34: the API key given, in the prompt, a stdout line, a text delta, stderr and the transcript."""
    cfg = with_api_key(monkeypatch)
    spec = job_spec(prompt=f'The prompt, with {API_KEY}.')
    sid = spec['session']['session_id']
    text = {'type': 'content_block_delta', 'index': 0, 'delta': {'type': 'text_delta', 'text': f'{API_KEY}.'}}
    lines = [
        init_event(sid),
        f'not json, with {API_KEY}',
        {'type': 'stream_event', 'event': text, 'parent_tool_use_id': None},
        result_event(sid, result=f'Done, {API_KEY}.'),
    ]
    transcript = str(project_dir(paths(tmp_path)) / f'{sid}.jsonl')
    code, broker, s3, _ = await run(
        tmp_path,
        spec,
        cfg=cfg,
        lines=lines,
        stderr=f'a warning with {API_KEY}\n',
        write_files={transcript: f'{{"type":"user","text":"{API_KEY}"}}\n'},
    )
    assert code == EXIT_FINISHED
    finished = outcome_of(tmp_path)
    assert [w for w in finished.warnings if 'not JSON' in w] == ['stdout line 2 skipped, not JSON: not json, with ***']
    assert API_KEY not in finished.model_dump_json()
    published = [event.model_dump_json() for _, event in broker.events]
    assert [event.kind for _, event in broker.events] == ['text']
    assert not [body for body in published if API_KEY in body]
    keys = [c.artifact_key(UUID(spec['task_id']), UUID(spec['job_id']), name) for name in ARTIFACTS]
    keys.append(c.session_key(UUID(sid)))
    for key in keys:
        assert API_KEY.encode() not in s3.objects[key], key
    assert s3.objects[c.session_key(UUID(sid))] == b'{"type":"user","text":"***"}\n'


async def test_context_json_records_the_run(tmp_path: Path) -> None:
    """R13; R33: an empty `context` for a repo without context repos."""
    spec = job_spec(ref='feature-x')
    runner = FakeRunner({'origin/feature-x': 'c0ffee' * 6 + 'abcd'})
    code, _, s3, _ = await run(tmp_path, spec, runner=runner, lines=success(spec['session']['session_id']))
    assert code == EXIT_FINISHED
    key = c.artifact_key(UUID(spec['task_id']), UUID(spec['job_id']), 'context.json')
    assert json.loads(s3.objects[key]) == {
        'repo': 'alpha',
        'ref': 'feature-x',
        'commit': 'c0ffee' * 6 + 'abcd',
        'claude_version': '2.1.316',
        'worker': 'factory-worker-test',
        'credentials': True,
        'context': {},
        'inputs': [],  # inputs R14
    }


async def test_mcp_config_holds_only_the_named_servers(tmp_path: Path) -> None:
    servers = {'example-mcp': {'type': 'http', 'url': 'https://mcp.example.com/mcp'}, 'other': {'type': 'http'}}
    spec = job_spec(tools={'mcp_servers': ['example-mcp']})
    code, _, _, _ = await run(tmp_path, spec, catalog=servers, lines=success(spec['session']['session_id']))
    assert code == EXIT_FINISHED
    argv = recorded(tmp_path)['argv']
    config_path = Path(argv[argv.index('--mcp-config') + 1])
    assert json.loads(config_path.read_text()) == {'mcpServers': {'example-mcp': servers['example-mcp']}}


async def test_an_unknown_mcp_server_fails_with_setup(tmp_path: Path) -> None:
    code, _, _, _ = await run(tmp_path, job_spec(tools={'mcp_servers': ['nope']}))
    assert (code, outcome_of(tmp_path).reason) == (EXIT_FAILED, 'setup')


async def test_setup_failures_and_redaction(tmp_path: Path) -> None:
    """R9: a failing clone is `setup`; the tokens never reach the result message."""
    runner = FakeRunner()
    runner.failing.add('clone')
    code, _, _, _ = await run(tmp_path, job_spec(), runner=runner)
    assert (code, outcome_of(tmp_path).reason) == (EXIT_FAILED, 'setup')
    assert 'gl-secret' not in outcome_of(tmp_path).detail
    assert '***' in outcome_of(tmp_path).detail


async def test_a_crash_in_the_job_still_sends_one_failed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    async def crash(self: Any) -> Any:
        raise RuntimeError('a bug')

    monkeypatch.setattr(job_module.JobRun, 'execute', crash)
    code, _, _, _ = await run(tmp_path, job_spec())
    assert code == EXIT_FAILED
    assert outcome_of(tmp_path).reason == 'claude_error'
    assert 'a bug' in outcome_of(tmp_path).detail


# --- A10: the cancel (R30) ---


def status(task_id: str | UUID, state: c.TaskState, seq: int = 3) -> c.TaskStatus:
    return c.TaskStatus(task_id=UUID(str(task_id)), seq=seq, sent_at=NOW, state=state)


async def test_the_status_queue_is_bound_to_the_jobs_task(tmp_path: Path) -> None:
    """R30 (the ready file after it: R38's test below)."""
    spec = job_spec()
    broker = FakeBroker()
    code, broker, _, _ = await run(tmp_path, spec, broker=broker, lines=success(spec['session']['session_id']))
    assert code == EXIT_FINISHED
    assert broker.log == ['watch']
    assert [task for task, _ in broker.watchers] == [UUID(spec['task_id'])]


async def test_a_watch_that_fails_leaves_the_job_running(tmp_path: Path) -> None:
    """R30: a failure to declare or bind is logged, and the job runs to its end, as one whose cancel was missed."""
    spec = job_spec()
    broker = FakeBroker()
    broker.watch_fails = True
    code, broker, _, _ = await run(tmp_path, spec, broker=broker, lines=success(spec['session']['session_id']))
    assert code == EXIT_FINISHED
    assert broker.log == ['watch failed']


async def test_a_cancel_during_the_setup_kills_it_and_claude_never_starts(tmp_path: Path) -> None:
    spec = job_spec()
    broker = FakeBroker()
    runner = FakeRunner()
    runner.make_delay_s = 30
    started = time.monotonic()
    worker = asyncio.create_task(run(tmp_path, spec, broker=broker, runner=runner, lines=success('x')))
    await until(lambda: ['make', 'init'] in runner.commands())
    broker.deliver_status(status(spec['task_id'], 'cancelled'))
    code, broker, s3, _ = await worker
    assert time.monotonic() - started < 10
    assert code == EXIT_FAILED
    failed = outcome_of(tmp_path)
    assert (failed.reason, failed.session_id) == ('cancelled', None)
    assert 'during the preparation' in failed.detail
    assert not (tmp_path / 'record.json').exists()  # claude never started
    assert c.artifact_key(UUID(spec['task_id']), UUID(spec['job_id']), 'context.json') in s3.objects


async def test_a_cancel_during_the_run_stops_it_as_at_the_limit(tmp_path: Path) -> None:
    spec = job_spec(limits={'timeout_s': 60})
    session = spec['session']['session_id']
    broker = FakeBroker()
    started = time.monotonic()
    worker = asyncio.create_task(
        run(
            tmp_path,
            spec,
            broker=broker,
            lines=[init_event(session)],
            sleep_s=30,
            on_stop=[result_event(session, 'error_during_execution')],
            stop_exit_code=0,
        )
    )
    await until(lambda: (tmp_path / 'record.json').exists())
    await asyncio.sleep(0.2)
    broker.deliver_status(status(spec['task_id'], 'cancelled'))
    code, broker, s3, _ = await worker
    assert time.monotonic() - started < 15
    assert code == EXIT_FAILED
    failed = outcome_of(tmp_path)
    assert failed.reason == 'cancelled'
    assert "stopped on the task's cancel" in failed.detail
    assert failed.session_id == UUID(session)  # its transcript was written and uploaded
    assert c.session_key(UUID(session)) in s3.objects
    signals = (tmp_path / 'record.json.signals').read_text().split()
    assert signals[0] == '2'  # SIGINT first (R18)


async def test_a_success_before_the_stop_stays_finished(tmp_path: Path) -> None:
    spec = job_spec()
    session = spec['session']['session_id']
    broker = FakeBroker()
    worker = asyncio.create_task(run(tmp_path, spec, broker=broker, lines=success(session), sleep_s=30))
    await until(lambda: (tmp_path / 'record.json').exists())
    await asyncio.sleep(0.3)
    broker.deliver_status(status(spec['task_id'], 'cancelled'))
    code, broker, _, _ = await worker
    assert code == EXIT_FINISHED
    assert outcome_of(tmp_path).state == 'finished'


async def test_other_states_and_invalid_events_change_nothing(tmp_path: Path) -> None:
    spec = job_spec()
    session = spec['session']['session_id']
    broker = FakeBroker()
    worker = asyncio.create_task(run(tmp_path, spec, broker=broker, lines=[init_event(session)], sleep_s=1.5))
    await until(lambda: (tmp_path / 'record.json').exists())
    broker.deliver_status(status(spec['task_id'], 'running'))
    broker.deliver_status(status(spec['task_id'], 'waiting'))
    broker.deliver_status(status(uuid4(), 'cancelled'))  # another task's
    broker.deliver_status(b'{"kind": "task_status", "state": "cancelled"}')  # doesn't validate
    broker.deliver_status(b'not json')
    code, broker, _, _ = await worker
    failed = outcome_of(tmp_path)
    assert (code, failed.reason) == (EXIT_FAILED, 'claude_error')  # no result event: not a cancel
    assert not (tmp_path / 'record.json.signals').exists()


# --- A12: a job without credentials (R32) ---


async def test_a_job_without_credentials(tmp_path: Path) -> None:
    """A12, R32, R9, D32."""
    spec = job_spec(tools={'credentials': False})
    code, _, s3, runner = await run(tmp_path, spec, lines=success(spec['session']['session_id']))
    assert code == EXIT_FINISHED
    # A12, R31: the workspace file as with the credentials
    written = WORKSPACE_TEXT.rstrip() + '\n' + WORKSPACE_RULES_TEXT.rstrip() + '\n'
    assert (tmp_path / 'work' / 'shibui' / 'CLAUDE.md').read_text() == written
    for args, env in zip(runner.commands(), runner.envs, strict=True):
        assert env is not None
        if args == ['make', 'init']:
            assert 'GITHUB_TOKEN' not in env
            assert 'GITLAB_TOKEN' not in env
        else:  # R9: every git command of the setup gets both tokens
            assert (env['GITHUB_TOKEN'], env['GITLAB_TOKEN']) == (ENV['GITHUB_TOKEN'], ENV['GITLAB_TOKEN'])
        assert 'CLAUDE_CODE_OAUTH_TOKEN' not in env  # D18: no setup command
    claude_env = json.loads((tmp_path / 'record.json').read_text())['env']
    assert 'GITHUB_TOKEN' not in claude_env
    assert 'GITLAB_TOKEN' not in claude_env
    assert claude_env['CLAUDE_CODE_OAUTH_TOKEN'] == ENV['CLAUDE_CODE_OAUTH_TOKEN']  # R15
    context = json.loads(s3.objects[c.artifact_key(UUID(spec['task_id']), UUID(spec['job_id']), 'context.json')])
    assert context['credentials'] is False


async def test_by_default_the_tokens_stay(tmp_path: Path) -> None:
    """A12, R32."""
    spec = job_spec()
    code, _, _, _ = await run(tmp_path, spec, lines=success(spec['session']['session_id']))
    assert code == EXIT_FINISHED
    claude_env = json.loads((tmp_path / 'record.json').read_text())['env']
    assert (claude_env['GITHUB_TOKEN'], claude_env['GITLAB_TOKEN']) == (ENV['GITHUB_TOKEN'], ENV['GITLAB_TOKEN'])


# --- A24: the outcome and the ready file (R20, R36, R38, D45, D46 and D48) ---


def written(tmp_path: Path) -> tuple[bytes, c.JobOutcome]:
    """The termination file's bytes, and what they validate as (R36, contracts D19)."""
    body = paths(tmp_path).termination_log.read_bytes()
    return body, c.JobOutcome.model_validate_json(body)


def result_key(spec: dict[str, Any]) -> str:
    return c.artifact_key(UUID(spec['task_id']), UUID(spec['job_id']), 'result.json')


async def test_a_finished_writes_its_outcome(tmp_path: Path) -> None:
    """A24, R36, D45, contracts D19: the run's fields, the Claude Code version, and the hash of the bytes S3 received
    for result.json; no reason or detail."""
    spec = job_spec()
    sid = spec['session']['session_id']
    code, _, s3, _ = await run(tmp_path, spec, lines=success(sid))
    assert code == EXIT_FINISHED
    task, job = UUID(spec['task_id']), UUID(spec['job_id'])
    assert outcome_of(tmp_path).model_dump() == {
        'version': 1,
        'state': 'finished',
        'reason': None,
        'detail': None,
        'session_id': UUID(sid),
        'cost_usd': 0.0062,
        'own_cost_usd': None,
        'num_turns': 3,
        'duration_s': 4.2,
        'artifact_keys': tuple(c.artifact_key(task, job, name) for name in ARTIFACTS),
        'warnings': (),
        'claude_version': '2.1.316',
        'result_sha256': hashlib.sha256(s3.objects[result_key(spec)]).hexdigest(),
    }


async def test_a_failed_writes_its_outcome(tmp_path: Path) -> None:
    """A24, R36, contracts D19: the reason and the detail, the session (its transcript exists), the costs and the
    Claude Code version; no hash, turns or duration."""
    spec = job_spec()
    sid = spec['session']['session_id']
    lines = [init_event(sid), result_event(sid, 'error_max_turns')]
    code, _, _, _ = await run(tmp_path, spec, lines=lines, exit_code=1, stderr='boom')
    assert code == EXIT_FAILED
    outcome = outcome_of(tmp_path)
    assert (outcome.state, outcome.reason) == ('failed', 'max_turns')
    assert outcome.detail == 'subtype error_max_turns; exit code 1\nstderr: boom'
    assert (outcome.session_id, outcome.cost_usd, outcome.claude_version, outcome.result_sha256) == (
        UUID(sid),
        0.0062,
        '2.1.316',
        None,
    )
    assert (outcome.num_turns, outcome.duration_s, outcome.warnings) == (None, None, ())


async def test_a_failed_without_its_transcript_names_no_session(tmp_path: Path) -> None:
    """A24, R36, R19: a `failed` carries the job's session only when its transcript exists."""
    spec = job_spec()
    sid = spec['session']['session_id']
    code, _, _, _ = await run(tmp_path, spec, lines=[init_event(sid)], exit_code=1, write_transcript=False)
    assert code == EXIT_FAILED
    outcome = outcome_of(tmp_path)
    assert (outcome.state, outcome.reason, outcome.session_id) == ('failed', 'claude_error', None)


async def test_the_outcome_replaces_what_the_file_holds(tmp_path: Path) -> None:
    """A24, R36, D45: a job's own text in the file is replaced, not appended to."""
    paths(tmp_path).termination_log.write_text('{"version":1,"state":"failed"}' + 'x' * 5000)
    spec = job_spec()
    code, _, _, _ = await run(tmp_path, spec, lines=success(spec['session']['session_id']))
    assert code == EXIT_FINISHED
    body, outcome = written(tmp_path)
    assert len(body) <= OUTCOME_MAX_BYTES
    assert outcome.state == 'finished'


NOT_JSON = 'é' * 300  # a stdout line that isn't JSON: its warning holds 200 of its characters, 400 bytes (R16)
# R16's warnings of the 12 lines that follow the init event, stdout's lines 2 to 13
SKIPPED = tuple(f'stdout line {n} skipped, not JSON: {NOT_JSON[:200]}' for n in range(2, 14))


async def test_a_long_detail_is_cut_in_its_middle(tmp_path: Path) -> None:
    """A24, R36: a `failed` whose detail (R19's, then the warnings) passes the cap keeps its start and its end."""
    spec = job_spec()
    sid = spec['session']['session_id']
    code, _, _, _ = await run(tmp_path, spec, lines=[init_event(sid), *[NOT_JSON] * 12], exit_code=1)
    assert code == EXIT_FAILED
    detail = '\n'.join(['no result event; exit code 1', *SKIPPED])
    assert len(detail.encode()) > OUTCOME_MAX_BYTES
    body, outcome = written(tmp_path)
    assert len(body) <= OUTCOME_MAX_BYTES
    assert outcome.detail is not None
    head, tail = outcome.detail.split(CUT)
    assert head.startswith('no result event; exit code 1')
    assert detail.startswith(head)
    assert detail.endswith(tail)
    assert tail


async def test_many_warnings_are_dropped_from_the_last(tmp_path: Path) -> None:
    """A24, R36: a `finished` whose warnings pass the cap keeps the first of them."""
    spec = job_spec()
    sid = spec['session']['session_id']
    code, _, s3, _ = await run(tmp_path, spec, lines=[init_event(sid), *[NOT_JSON] * 12, result_event(sid)])
    assert code == EXIT_FINISHED
    body, outcome = written(tmp_path)
    assert len(body) <= OUTCOME_MAX_BYTES
    assert 0 < len(outcome.warnings) < 12
    assert outcome.warnings == SKIPPED[: len(outcome.warnings)]
    assert outcome.result_sha256 == hashlib.sha256(s3.objects[result_key(spec)]).hexdigest()


@pytest.mark.parametrize('where', ['the first', 'after result.json'])
async def test_artifacts_that_are_not_written_fail_with_upload(
    tmp_path: Path, where: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A24, R20, D48: a write of the artifacts that fails, at the first or after result.json's: `failed` with `upload`,
    its detail the error, the costs and the session as any `failed`, and no hash, also when result.json was written;
    exit 1."""
    spec = job_spec()
    sid = spec['session']['session_id']
    artifacts = paths(tmp_path).scratch / 'artifacts'
    if where == 'the first':

        def full(self: Any) -> list[Path]:
            raise OSError(28, 'No space left on device')

        monkeypatch.setattr(job_module.JobRun, 'write_artifacts', full)
        error = 'writing the artifacts: [Errno 28] No space left on device'
    else:
        (artifacts / 'stderr.log').mkdir(parents=True)  # written after result.json, it fails
        error = f"writing the artifacts: [Errno 21] Is a directory: '{artifacts / 'stderr.log'}'"
    code, _, s3, _ = await run(tmp_path, spec, lines=success(sid))
    assert code == EXIT_FAILED
    failed = outcome_of(tmp_path)
    assert (failed.state, failed.reason, failed.detail, failed.result_sha256) == ('failed', 'upload', error, None)
    assert (artifacts / 'result.json').is_file() == (where == 'after result.json')
    assert (failed.session_id, failed.cost_usd) == (UUID(sid), 0.0062)
    assert failed.artifact_keys == ()
    assert c.session_key(UUID(sid)) in s3.objects


async def test_a_result_json_whose_upload_fails_is_a_warning(tmp_path: Path) -> None:
    """A24, R20, R36, D48: result.json's upload failing three times leaves the `finished`, with the failure among its
    warnings, its key not among the artifact keys, and the hash of the bytes the worker wrote; exit 0."""
    spec = job_spec()
    sid = spec['session']['session_id']
    s3 = FakeS3()
    key = result_key(spec)
    s3.failing_uploads.add(key)
    code, _, s3, _ = await run(tmp_path, spec, s3=s3, lines=success(sid))
    assert code == EXIT_FINISHED
    finished = outcome_of(tmp_path)
    assert finished.state == 'finished'
    assert finished.warnings == (f'upload of {key} failed 3 times: An error occurred (500)',)
    body = (paths(tmp_path).scratch / 'artifacts' / 'result.json').read_bytes()
    assert finished.result_sha256 == hashlib.sha256(body).hexdigest()
    assert s3.uploaded().count(key) == 3
    assert key not in s3.objects
    assert key not in finished.artifact_keys
    assert len(finished.artifact_keys) == len(ARTIFACTS) - 1


async def test_the_outcome_is_written_after_the_uploads(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A24, R36, R20: when the outcome is written, result.json and the session are in S3, and the file holds no
    outcome yet."""
    spec = job_spec()
    sid = spec['session']['session_id']
    s3 = FakeS3()
    termination = paths(tmp_path).termination_log
    seen: list[tuple[bool, bool]] = []
    write = job_module.Worker.write_outcome

    def writing(self: Any, outcome: c.JobOutcome) -> None:
        uploaded = result_key(spec) in s3.objects and c.session_key(UUID(sid)) in s3.objects
        seen.append((termination.exists(), uploaded))
        write(self, outcome)

    monkeypatch.setattr(job_module.Worker, 'write_outcome', writing)
    code, _, _, _ = await run(tmp_path, spec, s3=s3, lines=success(sid))
    assert code == EXIT_FINISHED
    assert seen == [(False, True)]
    assert outcome_of(tmp_path).state == 'finished'


async def test_a_failed_outcome_write_is_logged(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    """A24, R36, R22: the exit code stays 0 for the `finished` run."""
    termination = paths(tmp_path).termination_log
    termination.mkdir()
    spec = job_spec()
    code, _, _, _ = await run(tmp_path, spec, lines=success(spec['session']['session_id']))
    assert code == EXIT_FINISHED
    [line] = [r.getMessage() for r in caplog.records if r.levelno >= logging.ERROR]
    assert line.startswith(f'writing the outcome to {termination} failed; the operator finds none: ')


async def test_the_ready_file_comes_after_the_subscription_and_before_the_preparation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A24, R38, R30: after the watch, there when the preparation starts; empty, and kept."""
    ready = paths(tmp_path).ready_file
    seen: list[tuple[str, bool]] = []
    prepare = job_module.JobRun.prepare

    async def preparing(self: Any) -> Any:
        seen.append(('prepare', ready.exists()))
        return await prepare(self)

    class Watching(FakeBroker):
        async def watch_task(self, task_id: UUID, job_id: UUID, on_event: Any) -> None:
            seen.append(('watch', ready.exists()))
            await super().watch_task(task_id, job_id, on_event)

    monkeypatch.setattr(job_module.JobRun, 'prepare', preparing)
    spec = job_spec()
    code, broker, _, _ = await run(tmp_path, spec, broker=Watching(), lines=success(spec['session']['session_id']))
    assert code == EXIT_FINISHED
    assert broker.log == ['watch']
    assert seen == [('watch', False), ('prepare', True)]
    assert ready.read_bytes() == b''


async def test_a_failed_ready_write_is_logged_and_the_job_runs(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """A24, R38."""
    ready = paths(tmp_path).ready_file
    ready.mkdir()
    spec = job_spec()
    code, _, _, _ = await run(tmp_path, spec, lines=success(spec['session']['session_id']))
    assert code == EXIT_FINISHED
    assert f'writing the ready file {ready} failed; the job runs on: ' in caplog.text


async def test_a_failing_watch_still_writes_the_ready_file(tmp_path: Path) -> None:
    """A24, R38, R30."""
    spec = job_spec()
    broker = FakeBroker()
    broker.watch_fails = True
    code, broker, _, _ = await run(tmp_path, spec, broker=broker, lines=success(spec['session']['session_id']))
    assert code == EXIT_FINISHED
    assert broker.log == ['watch failed']
    assert paths(tmp_path).ready_file.exists()


async def test_exit_2_writes_neither_file(tmp_path: Path) -> None:
    """A24, R36, R38, R22: a job file that doesn't validate."""
    code, _, _, _ = await run(tmp_path, b'not json')
    assert code == EXIT_INVALID
    p = paths(tmp_path)
    assert not p.termination_log.exists()
    assert not p.ready_file.exists()


# --- A26: the stop on SIGTERM (R41, D50, R22, R36) ---

# a shell that runs until it is killed, with a child: the shell's pid and its child's, once both run, in `{pids}`
HOLD = 'sleep 60 & echo "$$ $!" > {pids}.tmp && mv {pids}.tmp {pids}; wait'


class Holding(FakeRunner):
    """A FakeRunner whose command that `at` matches runs for real, through `Runner` (D19), as HOLD's shell; the others
    as FakeRunner answers them."""

    def __init__(self, at: Callable[[list[str]], bool], pids: Path) -> None:
        super().__init__()
        self.at = at
        self.pids = pids

    async def __call__(
        self,
        args: Sequence[str],
        *,
        cwd: Path | None = None,
        env: Mapping[str, str] | None = None,
        timeout_s: float = 0,
    ) -> CmdResult:
        if not self.at(list(args)):
            return await super().__call__(args, cwd=cwd, env=env, timeout_s=timeout_s)
        self.calls.append((list(args), cwd))
        self.envs.append(env)
        return await Runner()(['sh', '-c', HOLD.format(pids=self.pids)], cwd=cwd, env=env)

    def held(self) -> list[int]:
        """The shell's pid and its child's."""
        return [int(pid) for pid in self.pids.read_text().split()]


def sigterm_at_the_watch(caplog: pytest.LogCaptureFixture) -> FakeBroker:
    """A broker whose subscription to the task's status events (R30) brings a SIGTERM, handled before the subscription
    returns: once the job is validated, before the preparation (R41)."""

    class Watching(FakeBroker):
        async def watch_task(self, task_id: UUID, job_id: UUID, on_event: Any) -> None:
            await super().watch_task(task_id, job_id, on_event)
            sigterm()
            await until(lambda: 'SIGTERM received' in caplog.text)

    return Watching()


def again(caplog: pytest.LogCaptureFixture) -> int:
    """How many SIGTERMs after the first the worker's handler took (R41)."""
    return caplog.text.count('SIGTERM again: it changes nothing')


def uploaded(s3: FakeS3, spec: dict[str, Any], *names: str) -> bool:
    task, job = UUID(spec['task_id']), UUID(spec['job_id'])
    return all(c.artifact_key(task, job, name) in s3.objects for name in names)


@pytest.mark.parametrize('signals', [1, 2])
async def test_a_sigterm_during_the_check_exits_143_without_an_outcome(
    tmp_path: Path, signals: int, caplog: pytest.LogCaptureFixture
) -> None:
    """Worker A26: R41's first case, R22, R36, D19, D50: a SIGTERM during R2's check, here a `claude --version` that
    holds, with a child; with 2 `signals`, a second at once."""
    runner = Holding(lambda args: args[1:] == ['--version'], tmp_path / 'pids')
    started = time.monotonic()
    worker = asyncio.create_task(run(tmp_path, job_spec(), runner=runner, start=True))
    await until(runner.pids.exists)
    sigterm(signals)
    code, broker, s3, _ = await worker
    assert time.monotonic() - started < 10
    assert code == EXIT_SIGTERM
    assert all(ended(pid) for pid in runner.held())
    assert not broker.closed  # run_worker never had it
    assert [call for call in s3.calls if call[0] in ('upload_file', 'put_object')] == []
    p = paths(tmp_path)
    assert not p.termination_log.exists()
    assert not p.ready_file.exists()
    assert 'SIGTERM during the configuration check: abandoned; exiting with 143, without an outcome' in caplog.text
    assert again(caplog) == signals - 1


@pytest.mark.parametrize('signals', [1, 2])
async def test_a_sigterm_as_the_check_ends_exits_143_before_the_job_is_read(
    tmp_path: Path, signals: int, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """Worker A26: R41's first case, R22, R36, D50: a SIGTERM sent as R2's check returns, which the handler takes
    before the job is read; with 2 `signals`, a second at once."""
    check = main_module.check_configuration

    async def checking(*args: Any) -> Any:
        checked = await check(*args)
        sigterm(signals)
        return checked

    monkeypatch.setattr(main_module, 'check_configuration', checking)
    code, broker, s3, _ = await run(tmp_path, job_spec(), start=True, lines=success('x'))
    assert code == EXIT_SIGTERM
    assert broker.log == []
    assert broker.closed
    assert [call for call in s3.calls if call[0] in ('upload_file', 'put_object')] == []
    p = paths(tmp_path)
    assert not p.termination_log.exists()
    assert not p.ready_file.exists()
    assert 'SIGTERM before the job was read: exiting with 143, without an outcome' in caplog.text
    assert again(caplog) == signals - 1


@pytest.mark.parametrize('signals', [1, 2])
async def test_a_sigterm_before_the_preparation_ends_with_143(
    tmp_path: Path, signals: int, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """Worker A26: R41's preparation case, before the preparation starts, R20, R22, R36, D50: a SIGTERM during R30's
    subscription; with 2 `signals`, a second at the uploads."""
    if signals == 2:
        sigterm_at_the_uploads(monkeypatch)
    spec = job_spec()
    code, _, s3, runner = await run(
        tmp_path, spec, broker=sigterm_at_the_watch(caplog), start=True, lines=success(spec['session']['session_id'])
    )
    assert code == EXIT_SIGTERM
    assert [args for args in runner.commands() if args[:2] == ['git', 'clone']] == []
    assert not (tmp_path / 'record.json').exists()  # claude never started
    assert uploaded(s3, spec, 'prompt.md', 'context.json')
    assert paths(tmp_path).termination_log.read_bytes() == b''
    assert 'SIGTERM before the preparation: it does not start, and neither does claude' in caplog.text
    assert again(caplog) == signals - 1


@pytest.mark.parametrize('signals', [1, 2])
async def test_a_sigterm_during_a_setup_command_kills_it(
    tmp_path: Path, signals: int, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """Worker A26: R41's preparation case, D19, R20, R22, R36, D50: a SIGTERM during `make init`, here a shell that
    holds, with a child; with 2 `signals`, a second at the uploads."""
    if signals == 2:
        sigterm_at_the_uploads(monkeypatch)
    runner = Holding(lambda args: args[:2] == ['make', 'init'], tmp_path / 'pids')
    spec = job_spec()
    started = time.monotonic()
    worker = asyncio.create_task(run(tmp_path, spec, runner=runner, start=True, lines=success('x')))
    await until(runner.pids.exists)
    sigterm()
    code, _, s3, _ = await worker
    assert time.monotonic() - started < 10
    assert code == EXIT_SIGTERM
    assert all(ended(pid) for pid in runner.held())
    assert not (tmp_path / 'record.json').exists()  # claude never started
    assert uploaded(s3, spec, 'prompt.md', 'context.json')
    assert paths(tmp_path).termination_log.read_bytes() == b''
    assert 'SIGTERM during the preparation: stopped' in caplog.text
    assert 'sh -c stopped: its process group killed' in caplog.text  # the runner names what it stopped
    assert again(caplog) == signals - 1


@pytest.mark.parametrize('signals', [1, 2])
@pytest.mark.parametrize('failure', ['setup', 'cancelled'])
async def test_a_sigterm_after_a_failed_preparation_finishes_as_usual(
    tmp_path: Path, failure: str, signals: int, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """Worker A26: R41's case of a preparation that has ended in a failure, R36, R22: its `make init` failed, or
    R30's cancel ended it, then the SIGTERM at the uploads; with 2 `signals`, a second at once."""
    sigterm_at_the_uploads(monkeypatch, signals)
    spec = job_spec()
    broker = FakeBroker()
    runner = FakeRunner()
    if failure == 'setup':
        runner.failing = {'make'}
    else:
        runner.make_delay_s = 30
    worker = asyncio.create_task(run(tmp_path, spec, broker=broker, runner=runner, start=True, lines=success('x')))
    if failure == 'cancelled':
        await until(lambda: ['make', 'init'] in runner.commands())
        broker.deliver_status(status(spec['task_id'], 'cancelled'))
    code, _, _, _ = await worker
    assert code == EXIT_FAILED
    assert outcome_of(tmp_path).reason == failure
    assert 'SIGTERM received' in caplog.text
    assert again(caplog) == signals - 1


@pytest.mark.parametrize('signals', [1, 2])
async def test_a_sigterm_as_the_preparation_fails_finishes_as_usual(
    tmp_path: Path, signals: int, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """Worker A26: R41's case of a preparation that has ended in a failure, R36, R22: a SIGTERM sent as the
    preparation fails, which the handler takes while the worker ends the preparation's wait; with 2 `signals`, a
    second at once."""

    async def failing(self: job_module.JobRun) -> None:
        sigterm(signals)
        raise SetupError('make init exited 2')

    monkeypatch.setattr(job_module.JobRun, 'prepare', failing)
    code, _, _, _ = await run(tmp_path, job_spec(), start=True, lines=success('x'))
    assert code == EXIT_FAILED
    assert outcome_of(tmp_path).reason == 'setup'
    assert 'SIGTERM received' in caplog.text
    assert again(caplog) == signals - 1


@pytest.mark.parametrize('signals', [1, 2])
async def test_a_sigterm_as_the_preparation_succeeds_ends_with_143(
    tmp_path: Path, signals: int, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """Worker A26: R41's preparation case, after the preparation succeeded, R20, R22, R36, D50: a SIGTERM sent as the
    preparation returns, which the handler takes while the worker ends the preparation's wait, before claude starts;
    with 2 `signals`, a second at once."""
    prepare = job_module.JobRun.prepare

    async def succeeding(self: job_module.JobRun) -> Path | None:
        mcp_config = await prepare(self)
        sigterm(signals)
        return mcp_config

    monkeypatch.setattr(job_module.JobRun, 'prepare', succeeding)
    spec = job_spec()
    code, _, s3, _ = await run(tmp_path, spec, start=True, lines=success(spec['session']['session_id']), sleep_s=30)
    assert code == EXIT_SIGTERM
    assert not (tmp_path / 'record.json').exists()  # claude never started
    assert 'stopping claude' not in caplog.text
    assert 'SIGTERM as the preparation ended: claude does not start' in caplog.text
    assert uploaded(s3, spec, 'prompt.md', 'context.json')
    assert paths(tmp_path).termination_log.read_bytes() == b''
    assert again(caplog) == signals - 1


@pytest.mark.parametrize('signals', [1, 2])
async def test_a_sigterm_during_a_preparation_that_swallows_its_cancel(
    tmp_path: Path, signals: int, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """Worker A26: R41's preparation case and its log, R22, D50: a SIGTERM while the preparation runs, which swallows
    the cancel that lands in it, as proc.py's cleanup of a command's readers can, and then fails, so that its task
    doesn't end cancelled; with 2 `signals`, a second at once."""
    started = asyncio.Event()

    async def swallowing(self: job_module.JobRun) -> None:
        started.set()
        try:
            await asyncio.sleep(30)
        except asyncio.CancelledError:
            pass
        raise SetupError('make init exited 2')

    monkeypatch.setattr(job_module.JobRun, 'prepare', swallowing)
    worker = asyncio.create_task(run(tmp_path, job_spec(), start=True, lines=success('x')))
    await until(started.is_set)
    sigterm(signals)
    code, _, _, _ = await worker
    assert code == EXIT_SIGTERM
    assert not (tmp_path / 'record.json').exists()  # claude never started
    assert 'SIGTERM during the preparation: stopped' in caplog.text
    assert again(caplog) == signals - 1


@pytest.mark.parametrize('signals', [1, 2])
async def test_a_sigterm_while_r30s_cancel_stops_the_preparation_ends_with_143(
    tmp_path: Path, signals: int, caplog: pytest.LogCaptureFixture
) -> None:
    """Worker A26: R41's sentence on R30's cancel, R30, R20, R22, R36, D50: R30's cancel during `make init`, and a
    SIGTERM sent right after it, which the handler takes before R30's cancel has ended the preparation; with 2
    `signals`, a second at once."""
    spec = job_spec()
    broker = FakeBroker()
    runner = FakeRunner()
    runner.make_delay_s = 30
    worker = asyncio.create_task(run(tmp_path, spec, broker=broker, runner=runner, start=True, lines=success('x')))
    await until(lambda: ['make', 'init'] in runner.commands())
    broker.deliver_status(status(spec['task_id'], 'cancelled'))
    sigterm(signals)
    code, _, s3, _ = await worker
    assert code == EXIT_SIGTERM
    assert not (tmp_path / 'record.json').exists()  # claude never started
    assert uploaded(s3, spec, 'context.json')
    assert paths(tmp_path).termination_log.read_bytes() == b''
    assert again(caplog) == signals - 1


@pytest.mark.parametrize('signals', [1, 2])
async def test_a_sigterm_once_r30s_cancel_has_ended_the_preparation_finishes_as_usual(
    tmp_path: Path, signals: int, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """Worker A26: R41's sentence on R30's cancel, R30, R36, R22: R30's cancel during `make init` ends the
    preparation, and the SIGTERM's handler, as `run_worker` installs it, runs as the preparation's task ends, before the
    worker decides; with 2 `signals`, a second at once. A real signal's handler runs a loop iteration later, past that
    point, so the handler is called from the task's done callback."""
    prepare = job_module.JobRun.prepare

    async def preparing(self: job_module.JobRun) -> Path | None:
        task = asyncio.current_task()
        assert task is not None
        task.add_done_callback(lambda _: [main_module.on_sigterm(self.sigterm) for _ in range(signals)])
        return await prepare(self)

    monkeypatch.setattr(job_module.JobRun, 'prepare', preparing)
    spec = job_spec()
    broker = FakeBroker()
    runner = FakeRunner()
    runner.make_delay_s = 30
    worker = asyncio.create_task(run(tmp_path, spec, broker=broker, runner=runner, start=True, lines=success('x')))
    await until(lambda: ['make', 'init'] in runner.commands())
    broker.deliver_status(status(spec['task_id'], 'cancelled'))
    code, _, _, _ = await worker
    assert code == EXIT_FAILED
    assert outcome_of(tmp_path).reason == 'cancelled'
    assert 'SIGTERM received' in caplog.text
    assert again(caplog) == signals - 1


async def test_a_failed_emptying_is_logged_and_the_exit_stays_143(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """Worker A26: R41, R36: a termination file that can't be written."""
    termination = paths(tmp_path).termination_log
    termination.mkdir()
    spec = job_spec()
    code, _, _, _ = await run(tmp_path, spec, broker=sigterm_at_the_watch(caplog), start=True, lines=success('x'))
    assert code == EXIT_SIGTERM
    [line] = [r.getMessage() for r in caplog.records if r.levelno >= logging.ERROR]
    assert line.startswith(f'emptying {termination} failed; the exit stays 143: ')


@pytest.mark.parametrize('signals', [1, 2])
async def test_a_sigterm_during_r30s_stop_ends_with_143(
    tmp_path: Path, signals: int, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """Worker A26: R41's sentence on R30's cancel, R30, R18, D50: a SIGTERM while R30's cancel stops the run; with 2
    `signals`, a second at the uploads."""
    spec = job_spec()
    session = spec['session']['session_id']
    broker = FakeBroker()
    after_the_line(monkeypatch, b'"init"', lambda: broker.deliver_status(status(spec['task_id'], 'cancelled')))
    if signals == 2:
        sigterm_at_the_uploads(monkeypatch)
    worker = asyncio.create_task(
        run(tmp_path, spec, broker=broker, start=True, lines=[init_event(session)], ignore_signals=True, sleep_s=30)
    )
    received = tmp_path / 'record.json.signals'
    await until(received.exists)  # claude got R30's SIGINT
    sigterm()
    code, _, s3, _ = await worker
    assert code == EXIT_SIGTERM
    assert received.read_text().split() == [str(int(signal.SIGINT)), str(int(signal.SIGTERM))]
    assert 'stopping claude: the cancel' in caplog.text
    assert c.session_key(UUID(session)) in s3.objects
    assert paths(tmp_path).termination_log.read_bytes() == b''
    assert again(caplog) == signals - 1


@pytest.mark.parametrize('signals', [1, 2])
async def test_a_cancel_after_the_sigterm_changes_nothing(
    tmp_path: Path, signals: int, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """Worker A26: R41's sentence on R30's cancel, R30: R30's cancel during the SIGTERM's stop; with 2 `signals`, a
    second SIGTERM at the uploads."""
    spec = job_spec()
    session = spec['session']['session_id']
    broker = FakeBroker()
    after_the_line(monkeypatch, b'"init"', sigterm)
    if signals == 2:
        sigterm_at_the_uploads(monkeypatch)
    worker = asyncio.create_task(
        run(tmp_path, spec, broker=broker, start=True, lines=[init_event(session)], ignore_signals=True, sleep_s=30)
    )
    received = tmp_path / 'record.json.signals'
    await until(received.exists)  # claude got the SIGTERM's SIGINT
    broker.deliver_status(status(spec['task_id'], 'cancelled'))
    code, _, _, _ = await worker
    assert code == EXIT_SIGTERM
    assert received.read_text().split() == [str(int(signal.SIGINT)), str(int(signal.SIGTERM))]
    assert 'stopping claude: the SIGTERM' in caplog.text
    assert 'stopping claude: the cancel' not in caplog.text
    assert paths(tmp_path).termination_log.read_bytes() == b''
    assert again(caplog) == signals - 1


@pytest.mark.parametrize('signals', [1, 2])
async def test_a_sigterm_after_r30s_stopped_run_finishes_as_usual(
    tmp_path: Path, signals: int, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """Worker A26: R41's sentence on R30's cancel, R30, R19, R36, R22: the SIGTERM at the uploads, once the run R30's
    cancel stopped has ended; with 2 `signals`, a second at once."""
    spec = job_spec()
    session = spec['session']['session_id']
    broker = FakeBroker()
    after_the_line(monkeypatch, b'"init"', lambda: broker.deliver_status(status(spec['task_id'], 'cancelled')))
    sigterm_at_the_uploads(monkeypatch, signals)
    code, _, _, _ = await run(
        tmp_path,
        spec,
        broker=broker,
        start=True,
        lines=[init_event(session)],
        sleep_s=30,
        on_stop=[result_event(session, 'error_during_execution')],
        stop_exit_code=0,
    )
    assert code == EXIT_FAILED
    failed = outcome_of(tmp_path)
    assert (failed.state, failed.reason) == ('failed', 'cancelled')
    assert 'SIGTERM received' in caplog.text
    assert again(caplog) == signals - 1


async def test_a_stop_both_ask_for_is_the_sigterms(tmp_path: Path) -> None:
    """Worker A26: R41, R30, R18: `run_claude`'s RunResult for a stop that R30's cancel and the SIGTERM both ask for
    when it starts. Only the RunResult shows whose stop it is, so the events are set here as the handlers set them."""
    cancel, terminated = asyncio.Event(), asyncio.Event()
    cancel.set()
    terminated.set()

    async def ignore(line: bytes | Any, control: Control) -> None:
        return None

    result = await process_module.run_claude(
        [str(stub_claude(tmp_path))],
        prompt='',
        cwd=tmp_path,
        env=scenario_env(tmp_path, sleep_s=30, stop_exit_code=0),
        timeout_s=60,
        grace_s=1,
        on_line=ignore,
        redactor=NO_SECRETS,
        cancel=cancel,
        sigterm=terminated,
    )
    assert (result.stopped_on_cancel, result.stopped_at_limit) == (False, False)
