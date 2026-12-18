"""Posting to Linear without doubling (docs/specs/linear.md R25 to R27, D16).

Every activity and comment but the ephemeral lines has a stable key, and from it an ID Linear stores the post under
(`post_id`). A post whose key the record holds is skipped; a post Linear refuses because its ID exists counts as posted,
so a crash between Linear's answer and the record sends the same ID again and doubles nothing (R25). A key whose post
Linear answered with R26's error is held for 5 minutes, in memory only, so a restart tries it at once (R26). No text
goes out longer than 50,000 characters (R27). The issue's two moves (R28 items 1 and 6) are keyed posts too, with no
ID; and the poster keeps each session's last activity time for R34's running line.
"""

from __future__ import annotations

import logging
from collections.abc import Awaitable
from collections.abc import Callable
from datetime import UTC
from datetime import datetime
from datetime import timedelta
from typing import Any
from typing import Literal
from uuid import UUID
from uuid import uuid5

from shibui_runtime.factory.linear.client import ActivityType
from shibui_runtime.factory.linear.client import LinearClient
from shibui_runtime.factory.linear.client import LinearGraphQLError
from shibui_runtime.factory.linear.client import LinearIdConflictError
from shibui_runtime.factory.linear.client import LinearUnavailableError
from shibui_runtime.factory.linear.record import LinearPostRow
from shibui_runtime.factory.linear.record import LinearRecord

log = logging.getLogger(__name__)

# R25: the namespace of every post's ID. Fixed for good: changing it gives every key a new ID, so every post the record
# lost (or any post at all after a record was lost) would go out a second time after a deploy.
NAMESPACE = UUID('409f5ba5-beef-408f-9fc6-044137d33b34')

LIMIT = 50_000  # R27, in characters (code points)
HOLD_S = 300.0  # R26: a key Linear answered with an error is tried again after 5 minutes

PostOutcome = Literal['posted', 'already', 'held']


def post_id(key: str) -> UUID:
    """R25: the UUID v5 of the key in `NAMESPACE`, its version bits set to 4, since Linear asks for the v4 format."""
    return UUID(bytes=uuid5(NAMESPACE, key).bytes, version=4)


# --- the keys (R25, R28), one function each, so that the posts that record them and R18a, which reads them, agree ---


def prompt_key(name: str, activity_id: str) -> str:
    """R25: a prompt's own post, `<name>:<activity id>`, one name per post of R10 to R22 and R26."""
    return f'{name}:{activity_id}'


def started_key(task_id: UUID) -> str:
    """R28 item 1: the issue's move when the task starts, `started:<the task's UUID>`, recorded whether it moved."""
    return f'started:{task_id}'


def in_review_key(job_id: UUID) -> str:
    """R28 item 6 (D29): the issue's move to In Review after a report that marked the MR ready, `in-review:<the report
    job's UUID>`, recorded whether it moved."""
    return f'in-review:{job_id}'


def comment_key(job_id: UUID) -> str:
    """R28 item 2: a job's result as an issue comment (D9), `comment:<the job's UUID>`."""
    return f'comment:{job_id}'


def line_key(job_id: UUID, attempt: int) -> str:
    """R28 item 2: an ended job's line (D17), `line:<the job's UUID>:<its attempt>`."""
    return f'line:{job_id}:{attempt}'


def mr_key(url: str) -> str:
    """R28 item 3: an MR's link in the session's header, `mr:<its URL>`."""
    return f'mr:{url}'


def question_key(message_id: UUID) -> str:
    """R28 item 4, read by R18a: the elicitation of a task's question, `question:<the message's UUID>`."""
    return f'question:{message_id}'


def options_key(message_id: UUID) -> str:
    """R28 item 4: the Approve, Reject and Stop options of a question that names a job, `options:<the message's
    UUID>`."""
    return f'options:{message_id}'


def gone_key(task_id: UUID) -> str:
    """R30 (D31): the `error` activity of a linked task the API answers with its own 404, its run refused or gone,
    `gone:<the task's UUID>`."""
    return f'gone:{task_id}'


def end_key(task_id: UUID, ended_at: datetime) -> str:
    """R28 item 5, read by R18a: a task's end, `end:<the task's UUID>:<ended_at>`, the timeline's `ended_at` in UTC as
    `isoformat()`, so that a task that ends again after a reply says so again."""
    if ended_at.tzinfo is None:
        raise ValueError('ended_at: a time with its offset')
    return f'end:{task_id}:{ended_at.astimezone(UTC).isoformat()}'


def _cut_line(task_id: UUID | None) -> str:
    if task_id is None:
        return '\n\n(Cut to 50,000 characters.)'
    return f'\n\n(Cut to 50,000 characters. The task: `srt show {task_id.hex[:8]}`.)'


def fit(body: str, *, task_id: UUID | None = None, tail: str = '') -> str:
    """R27: `body` and `tail`, at most 50,000 characters. A longer body is cut, followed by a line that says so and
    names `srt show <8 hex>` when there is a task; the tail (R29's chat link) stays last."""
    if len(body) + len(tail) <= LIMIT:
        return body + tail
    line = _cut_line(task_id)
    room = LIMIT - len(line) - len(tail)
    if room < 1:
        raise ValueError('the tail leaves no room for the text')
    return body[:room] + line + tail


def _utcnow() -> datetime:
    return datetime.now(UTC)


class Poster:
    """R25's keyed posts and R26's hold, over the client, the record and a clock. Each keyed post returns `posted` (made
    now, or found made before by its ID), `already` (the record holds its key: no call) or `held` (R26's 5 minutes
    aren't over: no call). R26's error starts the hold and is raised; R8's error is raised with no hold, so the next
    pass tries again. Whether a raised R26 error means a retry or a drop is the caller's choice (R26).

    It also keeps, in memory only, when each session last got an activity it sent, keyed or ephemeral, a prompt's own
    or the pass's: R34's running line repeats when that is 10 minutes old, or unknown after a restart."""

    def __init__(self, client: LinearClient, record: LinearRecord, now: Callable[[], datetime] = _utcnow) -> None:
        self.client = client
        self.record = record
        self.now = now
        self._held: dict[str, datetime] = {}  # key: until when (R26, in memory only)
        self._activity_at: dict[str, datetime] = {}  # session: its last activity sent (R34, in memory only)

    def last_activity(self, session_id: str) -> datetime | None:
        """R34: when the session last got an activity this poster sent; None when none since the start."""
        return self._activity_at.get(session_id)

    async def activity(
        self,
        key: str,
        session_id: str,
        type: ActivityType,
        body: str,
        *,
        task_id: UUID | None = None,
        signal: str | None = None,
        signal_metadata: dict[str, Any] | None = None,
    ) -> PostOutcome:
        linear_id = str(post_id(key))

        async def send() -> None:
            text = fit(body, task_id=task_id)
            await self.client.create_activity(
                linear_id, session_id, type, text, signal=signal, signal_metadata=signal_metadata
            )
            self._activity_at[session_id] = self.now()

        return await self._post(key, session_id, task_id, linear_id, send)

    async def comment(
        self, key: str, session_id: str, issue_id: str, body: str, *, task_id: UUID | None = None, tail: str = ''
    ) -> PostOutcome:
        linear_id = str(post_id(key))

        async def send() -> None:
            await self.client.create_comment(linear_id, issue_id, fit(body, task_id=task_id, tail=tail))

        return await self._post(key, session_id, task_id, linear_id, send)

    async def external_url(
        self, key: str, session_id: str, label: str, url: str, *, task_id: UUID | None = None
    ) -> PostOutcome:
        async def send() -> None:
            await self.client.add_external_url(session_id, label, url)

        return await self._post(key, session_id, task_id, None, send)

    async def move(
        self, key: str, session_id: str, issue_id: str, *, task_id: UUID | None = None, in_review: bool = False
    ) -> PostOutcome:
        """R28 item 1 (D7), or with `in_review` item 6 (D29): the issue's move, with no ID of its own; its key is
        recorded whether the issue moved or its state stayed, and R26's hold covers its reading of the issue's state
        too."""

        async def send() -> None:
            if in_review:
                moved = await self.client.move_to_in_review(issue_id)
            else:
                moved = await self.client.move_to_first_started(issue_id)
            log.info('post %s: the issue %s', key, 'moved' if moved else 'stays where it is')

        return await self._post(key, session_id, task_id, None, send)

    async def _post(
        self,
        key: str,
        session_id: str,
        task_id: UUID | None,
        linear_id: str | None,
        send: Callable[[], Awaitable[None]],
    ) -> PostOutcome:
        async with self.record.transaction() as tx:
            if await tx.get_post(key) is not None:
                return 'already'
        until = self._held.get(key)
        if until is not None and self.now() < until:
            return 'held'
        try:
            await send()
        except LinearIdConflictError:
            log.info('post %s: Linear holds its ID already, so it counts as posted', key)
        except LinearGraphQLError as e:
            self._held[key] = self.now() + timedelta(seconds=HOLD_S)
            log.warning('post %s held for %d seconds: %s', key, HOLD_S, e)
            raise
        self._held.pop(key, None)
        row = LinearPostRow(key=key, session_id=session_id, task_id=task_id, linear_id=linear_id, posted_at=self.now())
        async with self.record.transaction() as tx:
            await tx.record_post(row)
        return 'posted'

    async def ephemeral(self, session_id: str, type: ActivityType, body: str) -> bool:
        """R25: an ephemeral line, with no key, no chosen ID and no record; one that fails is logged and dropped.
        Whether it went out."""
        try:
            await self.client.create_activity(None, session_id, type, fit(body), ephemeral=True)
        except (LinearUnavailableError, LinearGraphQLError) as e:
            log.warning('an ephemeral %s in session %s was dropped: %s', type, session_id, e)
            return False
        self._activity_at[session_id] = self.now()
        return True
