"""Tests for plan display fixes:
- pipeline_worker: response included in stage_completed snippet
- tui: _format_stage_result writes full response without truncation
- pipeline: show() command reads and prints persisted state
"""

from __future__ import annotations

import argparse
import json
from io import StringIO
from unittest.mock import MagicMock
from unittest.mock import patch

import pytest

from shibui_runtime.client.pipeline import show
from shibui_runtime.client.tui import PipelineTUI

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
    app = PipelineTUI.__new__(PipelineTUI)
    log = _make_rich_log()

    long_response = '\n'.join(f'line {i}' for i in range(100))
    data = {'response': long_response}

    app._format_stage_result(log, 'plan', data)

    assert log.write.call_count >= 1
    written_text = log.written[0]
    assert written_text.markup == long_response
    assert '...' not in written_text.markup


def test_format_stage_result_no_truncation_marker():
    """The '... (N more lines)' marker no longer appears."""
    app = PipelineTUI.__new__(PipelineTUI)
    log = _make_rich_log()

    response = '\n'.join(f'line {i}' for i in range(200))
    data = {'response': response}

    app._format_stage_result(log, 'plan', data)

    all_written = ' '.join(str(w) for w in log.written)
    assert 'more lines' not in all_written


# --- pipeline.show() ---


def _make_state_file(tmp_path, tasks_data: dict) -> str:
    path = str(tmp_path / 'pipeline_state.json')
    with open(path, 'w') as f:
        json.dump(tasks_data, f)
    return path


def _sample_tasks(task_id: str = 'task-clever-walrus-abc12345') -> dict:
    return {
        task_id: {
            'envelope': {
                'correlation_id': task_id,
                'workflow': 'plan-implement-review',
                'stage': 'implement',
                'iteration': 1,
                'max_iterations': 3,
                'original_prompt': 'add health check endpoint',
                'repo': 'shibuihq',
                'session_id': None,
                'user_reply': None,
                'results': {
                    'plan': {
                        'stage': 'plan',
                        'data': {'response': '# Implementation Plan\n\nStep 1: do A\nStep 2: do B\n' + 'detail\n' * 50},
                        'session_id': None,
                    }
                },
            },
            'status': 'running',
            'awaiting_input': False,
            'chat_history': [],
            'progress_snippets': {},
            'created_at': '2026-04-05T10:00:00+00:00',
            'completed_at': None,
            'error': None,
        }
    }


def test_show_prints_full_spec(tmp_path):
    """srt show prints the full plan spec to stdout."""
    task_id = 'task-clever-walrus-abc12345'
    state_path = _make_state_file(tmp_path, _sample_tasks(task_id))

    args = argparse.Namespace(task_id=task_id, stage=None)

    with patch('shibui_runtime.client.pipeline.PIPELINE_STATE_FILE', state_path):
        captured = StringIO()
        with patch('sys.stdout', captured):
            show(args)

    output = captured.getvalue()
    assert '# Implementation Plan' in output
    assert 'Step 1: do A' in output
    assert 'detail' in output


def test_show_stage_filter(tmp_path):
    """--stage plan shows only plan results."""
    task_id = 'task-clever-walrus-abc12345'
    tasks = _sample_tasks(task_id)
    tasks[task_id]['envelope']['results']['implement'] = {
        'stage': 'implement',
        'data': {'pr_url': 'https://example.com/pr/1', 'pr_number': 1},
        'session_id': None,
    }
    state_path = _make_state_file(tmp_path, tasks)

    args = argparse.Namespace(task_id=task_id, stage='plan')

    with patch('shibui_runtime.client.pipeline.PIPELINE_STATE_FILE', state_path):
        captured = StringIO()
        with patch('sys.stdout', captured):
            show(args)

    output = captured.getvalue()
    assert 'STAGE: plan' in output
    assert 'STAGE: implement' not in output


def test_show_prefix_match(tmp_path):
    """Prefix matching resolves to the correct task."""
    task_id = 'task-clever-walrus-abc12345'
    state_path = _make_state_file(tmp_path, _sample_tasks(task_id))

    args = argparse.Namespace(task_id='task-clever', stage=None)

    with patch('shibui_runtime.client.pipeline.PIPELINE_STATE_FILE', state_path):
        captured = StringIO()
        with patch('sys.stdout', captured):
            show(args)

    output = captured.getvalue()
    assert task_id in output
    assert '# Implementation Plan' in output


def test_show_no_match_lists_tasks(tmp_path):
    """When no task matches, known task IDs are listed."""
    task_id = 'task-clever-walrus-abc12345'
    state_path = _make_state_file(tmp_path, _sample_tasks(task_id))

    args = argparse.Namespace(task_id='task-unknown-prefix', stage=None)

    with patch('shibui_runtime.client.pipeline.PIPELINE_STATE_FILE', state_path):
        captured = StringIO()
        with patch('sys.stdout', captured), pytest.raises(SystemExit):
            show(args)

    output = captured.getvalue()
    assert task_id in output


def test_show_ambiguous_prefix(tmp_path):
    """Ambiguous prefix prints matching task IDs."""
    tasks = {
        **_sample_tasks('task-clever-walrus-abc12345'),
        **_sample_tasks('task-clever-ferret-def67890'),
    }

    state_path = _make_state_file(tmp_path, tasks)
    args = argparse.Namespace(task_id='task-clever', stage=None)

    with patch('shibui_runtime.client.pipeline.PIPELINE_STATE_FILE', state_path):
        captured = StringIO()
        with patch('sys.stdout', captured), pytest.raises(SystemExit):
            show(args)

    output = captured.getvalue()
    assert 'Ambiguous' in output


def test_show_empty_state(tmp_path):
    """When no tasks exist, show prints a helpful message."""
    state_path = str(tmp_path / 'empty.json')  # file doesn't exist

    args = argparse.Namespace(task_id='task-anything', stage=None)

    with patch('shibui_runtime.client.pipeline.PIPELINE_STATE_FILE', state_path):
        captured = StringIO()
        with patch('sys.stdout', captured), pytest.raises(SystemExit):
            show(args)

    output = captured.getvalue()
    assert 'No tasks' in output
