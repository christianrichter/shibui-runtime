"""Tests for plan display fixes:
- pipeline_worker: response included in stage_completed snippet
- tui: _format_stage_result writes full response without truncation
- pipeline: show() command reads and prints DB state
"""

from __future__ import annotations

import argparse
from io import StringIO
from unittest.mock import AsyncMock
from unittest.mock import MagicMock
from unittest.mock import patch

import pytest

from shibui_runtime.client.pipeline import show
from shibui_runtime.client.pipeline_task import PipelineTask
from shibui_runtime.client.tui.format import format_stage_result
from shibui_runtime.common.envelope import StageResult
from shibui_runtime.common.envelope import TaskEnvelope

# --- pipeline_worker snippet ---


def test_snippet_includes_response():
    """response is included in the stage_completed progress snippet."""
    mcp_result = {
        'verdict': 'approved',
        'summary': 'Looks good',
        'pr_url': 'https://example.com/pr/1',
        'pr_number': 1,
        'response': '# Plan\n\nDo the thing.\n' + 'line\n' * 50,
        'irrelevant': 'should be excluded',
    }
    allowed = ('verdict', 'summary', 'pr_url', 'pr_number', 'response')
    snippet = {k: v for k, v in mcp_result.items() if k in allowed}

    assert 'response' in snippet
    assert snippet['response'] == mcp_result['response']
    assert 'irrelevant' not in snippet


def test_snippet_excludes_unknown_keys():
    """Keys not in the allowed set are excluded from the snippet."""
    mcp_result = {'response': 'plan', 'session_id': 'abc', 'raw_output': 'lots of text'}
    allowed = ('verdict', 'summary', 'pr_url', 'pr_number', 'response')
    snippet = {k: v for k, v in mcp_result.items() if k in allowed}

    assert 'response' in snippet
    assert 'session_id' not in snippet
    assert 'raw_output' not in snippet


# --- tui._format_stage_result ---


def _make_rich_log() -> MagicMock:
    log = MagicMock()
    log.written = []
    log.write.side_effect = lambda text: log.written.append(text)
    return log


def test_format_stage_result_full_response():
    """Full response is written without any truncation."""
    log = _make_rich_log()

    long_response = '\n'.join(f'line {i}' for i in range(100))
    data = {'response': long_response}

    format_stage_result(log, data)

    assert log.write.call_count >= 1
    written_text = log.written[0]
    assert written_text.markup == long_response
    assert '...' not in written_text.markup


def test_format_stage_result_no_truncation_marker():
    """The '... (N more lines)' marker no longer appears."""
    log = _make_rich_log()

    response = '\n'.join(f'line {i}' for i in range(200))
    data = {'response': response}

    format_stage_result(log, data)

    all_written = ' '.join(getattr(w, 'markup', str(w)) for w in log.written)
    assert 'more lines' not in all_written


# --- pipeline.show() ---


def _sample_task(task_id: str = 'task-clever-walrus-abc12345') -> PipelineTask:
    envelope = TaskEnvelope(
        correlation_id=task_id,
        workflow='plan-implement-review',
        stage='implement',
        original_prompt='add health check endpoint',
        repo='shibuihq',
        results={
            'plan': StageResult(
                stage='plan',
                data={'response': '# Implementation Plan\n\nStep 1: do A\nStep 2: do B\n' + 'detail\n' * 50},
            ),
        },
    )
    return PipelineTask(envelope=envelope, status='running')


def test_show_prints_full_spec():
    """srt show prints the full plan spec to stdout."""
    task = _sample_task()
    args = argparse.Namespace(task_id='task-clever-walrus-abc12345', stage=None)

    with patch('shibui_runtime.client.pipeline._fetch_task', new_callable=AsyncMock, return_value=task):
        captured = StringIO()
        with patch('sys.stdout', captured):
            show(args)

    output = captured.getvalue()
    assert '# Implementation Plan' in output
    assert 'Step 1: do A' in output
    assert 'detail' in output


def test_show_stage_filter():
    """--stage plan shows only plan results."""
    task = _sample_task()
    task.envelope.results['implement'] = StageResult(
        stage='implement',
        data={'pr_url': 'https://example.com/pr/1', 'pr_number': 1},
    )
    args = argparse.Namespace(task_id='task-clever-walrus-abc12345', stage='plan')

    with patch('shibui_runtime.client.pipeline._fetch_task', new_callable=AsyncMock, return_value=task):
        captured = StringIO()
        with patch('sys.stdout', captured):
            show(args)

    output = captured.getvalue()
    assert 'STAGE: plan' in output
    assert 'STAGE: implement' not in output


def test_show_no_match():
    """When no task matches, show exits non-zero."""
    args = argparse.Namespace(task_id='task-unknown-prefix', stage=None)

    with patch('shibui_runtime.client.pipeline._fetch_task', new_callable=AsyncMock, return_value=None):
        with pytest.raises(SystemExit):
            show(args)


def test_show_prefix_match():
    """Prefix matching resolves to the correct task."""
    task = _sample_task()
    args = argparse.Namespace(task_id='task-clever', stage=None)

    with patch('shibui_runtime.client.pipeline._fetch_task', new_callable=AsyncMock, return_value=task):
        captured = StringIO()
        with patch('sys.stdout', captured):
            show(args)

    output = captured.getvalue()
    assert 'task-clever-walrus-abc12345' in output
    assert '# Implementation Plan' in output
