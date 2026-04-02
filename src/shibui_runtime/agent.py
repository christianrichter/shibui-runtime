"""Agent model and state persistence for multi-agent REPL sessions."""

from __future__ import annotations

import json
import os
from datetime import UTC
from datetime import datetime

from shibui_runtime.constants import STATE_FILE


class Agent:
    """Represents a named Claude agent with session tracking."""

    def __init__(self, name: str, repo: str | None = None, created_at: str | None = None) -> None:
        self.name = name
        self.repo = repo
        self.session_id: str | None = None
        self.messages = 0
        self.pending = 0
        self.sent_at: float | None = None
        self.created_at = created_at or datetime.now(UTC).isoformat()

    def to_dict(self) -> dict[str, object]:
        return {
            'name': self.name,
            'repo': self.repo,
            'session_id': self.session_id,
            'messages': self.messages,
            'pending': self.pending,
            'created_at': self.created_at,
        }

    @classmethod
    def from_dict(cls, d: dict[str, object]) -> Agent:
        a = cls(str(d['name']), repo=d.get('repo'), created_at=d.get('created_at'))  # type: ignore[arg-type]
        a.session_id = d.get('session_id')  # type: ignore[assignment]
        a.messages = d.get('messages', 0)  # type: ignore[assignment]
        a.pending = 0
        return a


def save_state(path: str, agents_by_name: dict[str, Agent]) -> None:
    """Persist agent state to a JSON file."""
    data = {'agents': {name: a.to_dict() for name, a in agents_by_name.items()}}
    tmp = path + '.tmp'
    with open(tmp, 'w') as f:
        json.dump(data, f, indent=2)
    os.replace(tmp, path)


def load_state(path: str = STATE_FILE) -> tuple[dict[str, Agent], dict[str, Agent]]:
    """Load agent state from a JSON file. Returns (agents, agents_by_name)."""
    try:
        with open(path) as f:
            data = json.load(f)
    except (FileNotFoundError, json.JSONDecodeError):
        return {}, {}
    agents_by_name: dict[str, Agent] = {}
    for name, d in data.get('agents', {}).items():
        agents_by_name[name] = Agent.from_dict(d)
    agents = dict(agents_by_name.items())
    return agents, agents_by_name
