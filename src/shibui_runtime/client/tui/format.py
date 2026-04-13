"""Pure display helpers and constants for the TUI."""

from __future__ import annotations

from datetime import UTC
from datetime import datetime

from shibui_runtime.common.envelope import WORKFLOWS

STATUS_ICONS = {
    'pending': '...',
    'running': '>>>',
    'complete': ' OK',
    'failed': ' XX',
    'awaiting': '<--',
}


def build_commands() -> list[str]:
    """Build the slash-command autocomplete list from the workflow registry."""
    cmds = {'/tasks', '/task ', '/prune ', '/advance', '/submit'}
    for wf in WORKFLOWS.values():
        if wf.slash_command:
            cmds.add(wf.slash_command + ' ')
    return sorted(cmds)


COMMANDS = build_commands()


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
    parts = [f'[{s}]' if s == current_stage else s for s in wf.stages]
    return ' > '.join(parts)
