"""Tests for pipeline_worker helpers."""

from __future__ import annotations

import json
from pathlib import Path

from shibui_runtime.pipeline_worker import read_mcp_result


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
