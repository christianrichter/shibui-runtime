"""Tests for pipeline_worker helpers."""

from __future__ import annotations

import json
from pathlib import Path

from shibui_runtime.common.envelope import StageResult
from shibui_runtime.common.envelope import TaskEnvelope
from shibui_runtime.server.pipeline_worker import build_prompt
from shibui_runtime.server.pipeline_worker import read_mcp_result


def test_read_mcp_result_valid(tmp_path: Path) -> None:
    """Valid JSON is parsed and the file is removed."""
    path = tmp_path / 'result.json'
    data = {'verdict': 'approved', 'summary': 'lgtm'}
    path.write_text(json.dumps(data))

    result = read_mcp_result(path)

    assert result == data
    assert not path.exists()


def test_read_mcp_result_missing(tmp_path: Path) -> None:
    """Returns None when the file does not exist."""
    path = tmp_path / 'nonexistent.json'

    assert read_mcp_result(path) is None


def test_read_mcp_result_corrupt(tmp_path: Path) -> None:
    """Returns None on invalid JSON and does not crash."""
    path = tmp_path / 'bad.json'
    path.write_text('not json{{{')

    assert read_mcp_result(path) is None


def test_build_prompt_jinja_renders_envelope() -> None:
    """build_prompt() interpolates envelope fields into the stage template."""
    envelope = TaskEnvelope(
        correlation_id='task-123',
        workflow='plan-implement-review',
        stage='plan',
        original_prompt='build a thing',
        repo='shibuihq',
    )

    rendered = build_prompt(envelope)

    assert 'build a thing' in rendered
    assert 'shibuihq' in rendered


def test_build_prompt_implement_with_review_feedback() -> None:
    """Rework iteration renders the prior review's summary and issues."""
    envelope = TaskEnvelope(
        correlation_id='task-456',
        workflow='plan-implement-review',
        stage='implement',
        original_prompt='build a thing',
        iteration=2,
        results={
            'plan': StageResult(stage='plan', data={'response': 'THE PLAN'}),
            'review': StageResult(
                stage='review',
                data={'summary': 'almost there', 'issues': ['missing test for X', 'handle Y']},
            ),
        },
    )

    rendered = build_prompt(envelope)

    assert 'THE PLAN' in rendered
    assert 'Review Feedback (from iteration 1)' in rendered
    assert 'almost there' in rendered
    assert 'missing test for X' in rendered
    assert 'handle Y' in rendered


def test_build_prompt_chat_with_user_reply() -> None:
    """A user_reply on an interactive stage renders the shared reply snippet."""
    envelope = TaskEnvelope(
        correlation_id='task-789',
        workflow='brainstorm-pipeline',
        stage='chat',
        original_prompt='ignored on reply',
        user_reply='please elaborate',
    )

    rendered = build_prompt(envelope)

    assert 'please elaborate' in rendered
    assert 'Continuation' in rendered
    assert 'Brainstorm Assistant' not in rendered
