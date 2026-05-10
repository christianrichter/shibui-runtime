"""Pure display helpers and constants for the TUI."""

from __future__ import annotations

from datetime import UTC
from datetime import datetime
from typing import Any

from rich.markdown import Markdown
from rich.text import Text

from shibui_runtime.common.envelope import WORKFLOWS

STATUS_ICONS = {
    'pending': '...',
    'running': '>>>',
    'complete': ' OK',
    'failed': ' XX',
    'awaiting': '<--',
}


def age_str(created_at: str | None) -> str:
    """Format age as a human-readable string."""
    if not created_at:
        return 'unknown'
    try:
        created = datetime.fromisoformat(created_at)
        delta = datetime.now(UTC) - created
        days = delta.days
        if days == 0:
            hours = int(delta.total_seconds() // 3600)
            return f'{hours}h ago' if hours else 'just now'
        return f'{days}d ago'
    except (ValueError, TypeError):
        return 'unknown'


def stage_display(workflow: str, current_stage: str) -> str:
    """Format stage progress: plan > [implement] > review."""
    wf = WORKFLOWS.get(workflow)
    if wf is None:
        return current_stage
    parts = [f'\\[{s}]' if s == current_stage else s for s in wf.stages]
    return ' > '.join(parts)


def format_stage_result(log: Any, data: dict[str, Any]) -> None:
    """Write a stage's result data to a RichLog.

    Error is mutually exclusive with success fields — if the worker wrote
    an error sentinel (e.g. `report_result tool not called`), surface it
    alone with a truncated `raw_output` preview and skip the success
    rendering so the detail pane can't show contradictory state.

    ``log`` is duck-typed (only `.write()` is called), which keeps this
    function unit-testable without Textual's widget tree.
    """
    if 'error' in data:
        log.write(Text(f'Error: {data["error"]}', style='red'))
        if 'raw_output' in data:
            log.write(Text(f'Claude output: {data["raw_output"][:500]}', style='dim'))
        return

    if 'response' in data:
        log.write(Markdown(data['response']))
    if 'pr_url' in data:
        log.write(f'PR: {data["pr_url"]}')
    if 'branch' in data:
        log.write(f'Branch: {data["branch"]}')
    if 'pr_number' in data:
        log.write(f'PR #{data["pr_number"]}')
    if 'verdict' in data:
        verdict = data['verdict']
        style = {
            'complete': 'bold green',
            'prev': 'bold yellow',
            'fail': 'bold red',
            'respond': 'bold cyan',
        }.get(verdict, '')
        log.write(Text(f'Verdict: {verdict}', style=style))
    if 'summary' in data:
        log.write(Markdown(data['summary']))
    if 'issues' in data:
        for issue in data['issues']:
            log.write(f'  - {issue}')
