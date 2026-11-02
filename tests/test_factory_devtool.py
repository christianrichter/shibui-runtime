"""The dev tool (worker R26): job specs with their IDs filled in, the printing, the session pull's paths."""

from __future__ import annotations

import argparse
import io
from pathlib import Path
from uuid import UUID
from uuid import uuid4

import pytest

from shibui_runtime.factory import contracts as c
from shibui_runtime.factory import devtool
from shibui_runtime.factory.worker.broker import job_ids
from tests.factory_fakes import NOW
from tests.factory_fakes import RESULT_SCHEMA
from tests.factory_fakes import FakeS3
from tests.factory_fakes import make_job


def test_fill_job_adds_the_missing_ids() -> None:
    job = devtool.fill_job(
        {
            'repo': 'runtime',
            'ref': 'master',
            'prompt': 'hi',
            'result_schema': RESULT_SCHEMA,
            'limits': {'timeout_s': 60},
        }
    )
    assert job.attempt == 1
    assert job.session.mode == 'new'
    assert isinstance(job.session.session_id, UUID)
    assert job.created_at.tzinfo is not None


def test_fill_job_keeps_what_is_given() -> None:
    job_id, source = uuid4(), uuid4()
    job = devtool.fill_job(
        {
            'job_id': str(job_id),
            'repo': 'runtime',
            'ref': 'master',
            'prompt': 'hi',
            'session': {'mode': 'resume', 'source_session_id': str(source)},
            'result_schema': RESULT_SCHEMA,
            'limits': {'timeout_s': 60},
            'model': 'haiku',
        }
    )
    assert job.job_id == job_id
    assert job.session.session_id is None
    assert job.model == 'haiku'


def test_printer() -> None:
    job = make_job()
    out = io.StringIO()
    printer = devtool.Printer(job.task_id, job.job_id, out)
    base = {'task_id': job.task_id, 'job_id': job.job_id, 'attempt': 1, 'sent_at': NOW}
    printer.event(c.ThinkingDelta(**base, seq=0, text='hm').model_dump_json().encode())
    printer.event(c.ThinkingDelta(**base, seq=1, text=' ok').model_dump_json().encode())
    printer.event(c.TextDelta(**base, seq=2, text='Hello').model_dump_json().encode())
    printer.event(c.ToolUse(**base, seq=3, name='Read', input_preview='{"file_path": "x"}').model_dump_json().encode())
    other = c.TextDelta(**{**base, 'task_id': uuid4()}, seq=0, text='x')
    printer.event(other.model_dump_json().encode())
    assert not printer.result(c.JobHeartbeat(**job_ids(job)).model_dump_json().encode())
    finished = c.JobFinished(
        **job_ids(job), result={'code_word': 'heron'}, session_id=uuid4(), cost_usd=0.01, num_turns=2, duration_s=4
    )
    assert printer.result(finished.model_dump_json().encode())
    text = out.getvalue()
    assert '[thinking] hm ok\n[text] Hello\n[tool_use #3] Read {"file_path": "x"}\n' in text
    assert f'[other task {other.task_id}] event text' in text
    assert '"code_word": "heron"' in text


def test_another_tasks_result_is_marked_and_not_final() -> None:
    job, other = make_job(), make_job()
    out = io.StringIO()
    printer = devtool.Printer(job.task_id, job.job_id, out)
    failed = c.JobFailed(**job_ids(other), reason='timeout', detail='x')
    assert not printer.result(failed.model_dump_json().encode())
    assert f'[other task {other.task_id}] failed' in out.getvalue()
    assert not printer.result(b'garbage')


async def test_session_pull_downloads_where_claude_r_finds_it(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    session = uuid4()
    s3 = FakeS3({c.session_key(session): b'{}\n', f'{c.session_dir_prefix(session)}subagents/a.jsonl': b'{}\n'})
    monkeypatch.setattr(Path, 'home', lambda: tmp_path)
    monkeypatch.setattr('shibui_runtime.factory.worker.storage.s3_client', lambda region, profile=None: s3)
    args = argparse.Namespace(
        session_id=str(session), repo='gamble2sql', bucket='b', profile='richter', region='eu-central-1'
    )
    assert await devtool.session_pull(args) == 0
    project = tmp_path / '.claude' / 'projects' / '-home-richter-work-shibui-gamble2sql'
    assert (project / f'{session}.jsonl').is_file()
    assert (project / str(session) / 'subagents' / 'a.jsonl').is_file()


async def test_session_pull_needs_a_bucket() -> None:
    args = argparse.Namespace(session_id=str(uuid4()), repo='runtime', bucket=None, profile='richter', region='x')
    assert await devtool.session_pull(args) == 2


def test_the_parser() -> None:
    args = devtool.parser().parse_args(['submit', 'job.json', '--follow', '--run'])
    assert (args.command, args.follow, args.run, args.compose_file) == (
        'submit',
        True,
        True,
        'docker/docker-compose.yml',
    )
    args = devtool.parser().parse_args(['session', 'pull', str(uuid4()), 'runtime'])
    assert args.profile == 'richter'
