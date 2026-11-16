"""R6's row of a prompt (docs/specs/linear.md R6, R35), from a delivery's payload (`webhook.py`) or a node of the sweep
(`sweep.py`) alike, each source with its paths: one mapping and one set of rules for both."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Any

from shibui_runtime.factory.linear.record import CameBy
from shibui_runtime.factory.linear.record import LinearPromptRow


def get_path(node: Any, path: str) -> Any:
    """The value at a dotted path, None when any step of it isn't there."""
    for name in path.split('.'):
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


@dataclass(frozen=True)
class PromptPaths:
    """Where a source holds R6's fields: a dotted path for each. The issue's path leads to the object that holds its
    `id` and `identifier`, or to null for a session without an issue."""

    id: str
    created_at: str
    user_id: str
    signal: str
    body: str
    session_id: str
    session_url: str
    session_creator_id: str
    issue: str


# R6: a delivery's payload
WEBHOOK_PATHS = PromptPaths(
    id='agentActivity.id',
    created_at='agentActivity.createdAt',
    user_id='agentActivity.userId',
    signal='agentActivity.signal',
    body='agentActivity.content.body',
    session_id='agentSession.id',
    session_url='agentSession.url',
    session_creator_id='agentSession.creatorId',
    issue='agentSession.issue',
)

# R35: a node of `agentActivities`, R6's fields where the sweep's query has them
SWEEP_PATHS = PromptPaths(
    id='id',
    created_at='createdAt',
    user_id='user.id',
    signal='signal',
    body='content.body',
    session_id='agentSession.id',
    session_url='agentSession.url',
    session_creator_id='agentSession.creator.id',
    issue='agentSession.issue',
)


def prompt_row(
    source: Any, paths: PromptPaths, *, came_by: CameBy, arrived_at: datetime
) -> tuple[LinearPromptRow | None, list[str]]:
    """R6's row from a delivery's payload or a node of the sweep (R35), its fields read at `paths`; or None and the
    paths of the fields that are missing or of the wrong type, in this order: the four IDs, which must be non-empty
    strings; `createdAt`, an ISO time with its offset; the signal, the body and the session's URL, strings when they
    are there; the issue, whose `id` and `identifier` are strings when it isn't null. The body is empty when there is
    none, and the issue's fields are None when the issue is null."""
    activity_id, user_id = get_path(source, paths.id), get_path(source, paths.user_id)
    session_id, creator_id = get_path(source, paths.session_id), get_path(source, paths.session_creator_id)
    ids = (
        (paths.id, activity_id),
        (paths.user_id, user_id),
        (paths.session_id, session_id),
        (paths.session_creator_id, creator_id),
    )
    missing = [path for path, value in ids if not isinstance(value, str) or not value]
    created_at = _parse_time(get_path(source, paths.created_at))
    if created_at is None:
        missing.append(paths.created_at)
    signal, body, url = (get_path(source, path) for path in (paths.signal, paths.body, paths.session_url))
    texts = ((paths.signal, signal), (paths.body, body), (paths.session_url, url))
    missing += [path for path, value in texts if value is not None and not isinstance(value, str)]
    issue = get_path(source, paths.issue)
    issue_id, identifier = get_path(issue, 'id'), get_path(issue, 'identifier')
    if issue is not None and (not isinstance(issue_id, str) or not isinstance(identifier, str)):
        missing.append(paths.issue)
    if missing or created_at is None:
        return None, missing
    row = LinearPromptRow(
        id=activity_id,
        created_at=created_at,
        user_id=user_id,
        signal=signal,
        body=body or '',
        session_id=session_id,
        session_url=url,
        session_creator_id=creator_id,
        issue_id=issue_id if issue is not None else None,
        issue_identifier=identifier if issue is not None else None,
        came_by=came_by,
        arrived_at=arrived_at,
    )
    return row, []
