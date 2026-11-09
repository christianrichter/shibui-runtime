"""The sweep (docs/specs/linear.md R35 to R37, D2, D20): the prompts no delivery brought, read from Linear at start and
every FACTORY_LINEAR_SWEEP_S seconds.

It reads every page of `agentActivities` from `sweep_from` (the client's `prompt_activities`), running the worker's
checkpoint between any two calls, so that a prompt that arrives meanwhile doesn't wait for it (R7). Linear returns the
newest first; the sweep keeps the prompts of the app's own sessions, sorts them oldest first by `(createdAt, id)`, and
stores them as R6 does, nothing done on a conflict, in one transaction with the new `sweep_from`, so that R7's order
holds across pages. A prompt Linear holds (O5: `queued`, no `sentAt`) is among them, and nothing here leaves it out:
D5's note depends on it. A failed sweep stores nothing and leaves `sweep_from`; each prompt it stores is logged, the
sign of a webhook that fails (R37)."""

from __future__ import annotations

import logging
from collections.abc import Awaitable
from collections.abc import Callable
from datetime import datetime
from datetime import timedelta
from typing import Any

from shibui_runtime.factory.linear.client import LinearClient
from shibui_runtime.factory.linear.record import LinearPromptRow
from shibui_runtime.factory.linear.record import LinearRecord

log = logging.getLogger(__name__)

OVERLAP = timedelta(minutes=10)  # R36


def _get(node: Any, *path: str) -> Any:
    for name in path:
        node = node.get(name) if isinstance(node, dict) else None
    return node


def _parse_time(value: Any) -> datetime | None:
    if not isinstance(value, str):
        return None
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return None
    return parsed if parsed.tzinfo is not None else None


def node_row(node: dict[str, Any], arrived_at: datetime) -> LinearPromptRow | None:
    """R35: a node mapped to R6's row, `came_by` sweep; None when it lacks a field R6 needs (logged by its ID)."""
    created_at = _parse_time(node.get('createdAt'))
    required = {
        'id': node.get('id'),
        'user.id': _get(node, 'user', 'id'),
        'agentSession.id': _get(node, 'agentSession', 'id'),
        'agentSession.creator.id': _get(node, 'agentSession', 'creator', 'id'),
    }
    missing = [name for name, value in required.items() if not isinstance(value, str) or not value]
    if created_at is None:
        missing.append('createdAt')
    signal, body, url = node.get('signal'), _get(node, 'content', 'body'), _get(node, 'agentSession', 'url')
    issue = _get(node, 'agentSession', 'issue')
    issue_id, identifier = _get(issue, 'id'), _get(issue, 'identifier')
    for name, value in (('signal', signal), ('content.body', body), ('agentSession.url', url)):
        if value is not None and not isinstance(value, str):
            missing.append(name)
    if issue is not None and (not isinstance(issue_id, str) or not isinstance(identifier, str)):
        missing.append('agentSession.issue')
    if missing or created_at is None:
        log.warning('the sweep skips prompt %s: it lacks %s', node.get('id'), ', '.join(missing))
        return None
    return LinearPromptRow(
        id=required['id'],
        created_at=created_at,
        user_id=required['user.id'],
        signal=signal,
        body=body or '',
        session_id=required['agentSession.id'],
        session_url=url,
        session_creator_id=required['agentSession.creator.id'],
        issue_id=issue_id if issue is not None else None,
        issue_identifier=identifier if issue is not None else None,
        came_by='sweep',
        arrived_at=arrived_at,
    )


class Sweep:
    def __init__(
        self, linear: LinearClient, record: LinearRecord, now: Callable[[], datetime], wake: Callable[[], None]
    ) -> None:
        self.linear = linear
        self.record = record
        self.now = now
        self.wake = wake

    async def run(self, checkpoint: Callable[[], Awaitable[None]]) -> int:
        """R35, R36: one complete sweep; how many prompts it stored. Raises when a call fails (R8, R26): then nothing
        is stored and `sweep_from` stays."""
        start = self.now()
        async with self.record.transaction() as tx:
            state = await tx.get_state()
        if state is None:
            raise LookupError('linear_state: no row, the start comes first (R37)')
        viewer = await self.linear.viewer_id()
        nodes: list[dict[str, Any]] = []
        cursor: str | None = None
        pages = 0
        while True:
            await checkpoint()  # R7: between any two calls
            page = await self.linear.prompt_activities(state.sweep_from, cursor)
            pages += 1
            nodes.extend(page.nodes)
            if not page.has_next:
                break
            cursor = page.end_cursor
        ours = [node for node in nodes if _get(node, 'agentSession', 'appUser', 'id') == viewer]  # R35, O2
        rows = [row for row in (node_row(node, start) for node in ours) if row is not None]
        rows.sort(key=lambda row: (row.created_at, row.id))  # Linear's newest first, stored oldest first (R7)
        stored = []
        async with self.record.transaction() as tx:
            for row in rows:
                if await tx.insert_prompt(row):
                    stored.append(row.id)
            await tx.set_sweep_from(max(start - OVERLAP, state.first_start))  # R36
        for prompt_id in stored:
            log.warning('the sweep stored prompt %s, which no delivery brought (R37)', prompt_id)
        log.info('a sweep read %d page(s), %d prompt(s) of the app, and stored %d', pages, len(rows), len(stored))
        if stored:
            self.wake()
        return len(stored)
