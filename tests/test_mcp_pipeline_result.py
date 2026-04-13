"""Tests for mcp_pipeline_result env-var configuration."""

from __future__ import annotations

import importlib
import json
from pathlib import Path

import pytest


def test_result_path_from_env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """PIPELINE_RESULT_PATH env var controls where report_result writes."""
    result_file = tmp_path / 'pipeline_result_task-abc123.json'
    monkeypatch.setenv('PIPELINE_RESULT_PATH', str(result_file))

    import shibui_runtime.server.mcp_pipeline_result as mod

    importlib.reload(mod)

    mod.report_result(response='the plan')

    assert result_file.exists()
    data = json.loads(result_file.read_text())
    assert data == {'response': 'the plan'}

    # Clean up: restore module with default path
    monkeypatch.delenv('PIPELINE_RESULT_PATH')
    importlib.reload(mod)
