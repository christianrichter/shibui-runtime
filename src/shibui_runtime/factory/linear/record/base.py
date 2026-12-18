"""The Linear adapter's record (docs/specs/linear.md R38, D14): its rows and its interface, shared by the Postgres record
and the in-memory one.

The tables' one home is the store's migration `0005_linear.sql`, less the column `0007_linear_no_sending.sql` drops
and the foreign keys to `tasks` `0015_linear_no_task_keys.sql` drops (D31); the rows here hold the same columns. Only
the adapter
reads or writes them, over a connection of its own, and the record has no operation that reads or writes any other
table: everything about a task itself goes through the API (D14). No row is deleted (store R12), and every text and
JSON value has its NULs and lone surrogates replaced before it is written (store R12a).

The record has no error of its own for a database that doesn't answer: a caller tells a database failure (orchestrator
D9) from any other error with the store's `is_db_failure` (`store/postgres.py`). The Postgres record raises asyncpg's
and the OS's errors as they come, as `store/postgres.py`'s `PgStore` does: `is_db_failure` counts those of a database
that doesn't answer (a refused connection, a closed one, a timeout) and not those about the data (a unique violation).
The in-memory record's `ping` raises the store's `StoreUnavailableError`, which `is_db_failure` counts; its transactions
raise whatever a test puts in `unavailable`, so a test that stands for an outage puts there an error that
`is_db_failure` counts.
"""

from __future__ import annotations

from contextlib import AbstractAsyncContextManager
from datetime import datetime
from typing import Any
from typing import Literal
from typing import Protocol
from uuid import UUID

from pydantic import BaseModel
from pydantic import ConfigDict

CameBy = Literal['webhook', 'sweep']  # R38: how a prompt came (R6, R35)
Outcome = Literal['started', 'forwarded', 'noted', 'refused', 'ignored']  # R9


class _Row(BaseModel):
    model_config = ConfigDict(extra='ignore', validate_assignment=False)


class LinearSessionRow(_Row):
    """`linear_sessions`: a Linear agent session, recorded with its first prompt (R11 to R15). The issue's ID and
    identifier and the session's URL are empty for a session without an issue (R12); `request` is the one R22 stored
    while the session waits for a repo."""

    id: str
    issue_id: str | None = None
    issue_identifier: str | None = None
    url: str | None = None
    creator_id: str
    waits_for_repo: bool = False
    request: str | None = None
    recorded_at: datetime


class LinearLinkRow(_Row):
    """`linear_tasks`, the link: one row per task, a session has any number, an issue's are found by its ID.
    `seen_seq` is the `status_seq` last worked through, -1 when linked (R30)."""

    task_id: UUID
    session_id: str
    issue_id: str
    seen_seq: int = -1
    linked_at: datetime


class LinearPromptRow(_Row):
    """`linear_prompts`: a prompt, keyed by its activity's ID, with R6's fields (`created_at` is the activity's
    `createdAt`; `body` empty when the payload has none), how and when it came, when it was handled, its outcome (R9)
    and the task it started."""

    id: str
    created_at: datetime
    user_id: str
    signal: str | None = None
    body: str = ''
    session_id: str
    session_url: str | None = None
    session_creator_id: str
    issue_id: str | None = None
    issue_identifier: str | None = None
    came_by: CameBy
    arrived_at: datetime
    handled_at: datetime | None = None
    outcome: Outcome | None = None
    task_id: UUID | None = None


class LinearPostRow(_Row):
    """`linear_posts`: a post with a key (R25, D16), the session, the task when it has one, the ID Linear holds it
    under (none for a post without one, such as `agentSessionUpdate`), when it was posted (R18a reads it)."""

    key: str
    session_id: str
    task_id: UUID | None = None
    linear_id: str | None = None
    posted_at: datetime


class LinearStateRow(_Row):
    """`linear_state`, one row: the adapter's first start and the time the next sweep reads from (R36, R37)."""

    first_start: datetime
    sweep_from: datetime


TABLES: dict[str, frozenset[str]] = {
    'linear_sessions': frozenset(LinearSessionRow.model_fields),
    'linear_tasks': frozenset(LinearLinkRow.model_fields),
    'linear_prompts': frozenset(LinearPromptRow.model_fields),
    'linear_posts': frozenset(LinearPostRow.model_fields),
    'linear_state': frozenset(LinearStateRow.model_fields),
}

# the columns an update may set, by table and its key; a prompt's own fields, its way in included, never change
UPDATABLE: dict[str, frozenset[str]] = {
    'linear_sessions': frozenset({'waits_for_repo', 'request'}),
    'linear_tasks': frozenset({'seen_seq'}),
    'linear_prompts': frozenset({'handled_at', 'outcome', 'task_id'}),
}
KEYS: dict[str, str] = {'linear_sessions': 'id', 'linear_tasks': 'task_id', 'linear_prompts': 'id'}


def check_update(table: str, fields: dict[str, Any]) -> None:
    """Refuses a table the record doesn't update by key, and any field that isn't a column an update of it sets."""
    columns = UPDATABLE.get(table)
    if columns is None:
        raise ValueError(f'{table}: not a table of the Linear record that an update sets')
    unknown = set(fields) - columns
    if unknown:
        raise ValueError(f'unknown columns, or columns no update sets: {sorted(unknown)}')


class LinearTx(Protocol):
    """One transaction; what it writes, it commits together (R21's link and outcome); what it reads: store R27's
    read-write transaction, since the `LinearRecord` protocol declares no `read_only` (the bases its implementations
    build on take one). An update of a row that isn't there raises `LookupError` (store R25)."""

    # the state (R36, R37)
    async def get_state(self) -> LinearStateRow | None: ...
    async def start(self, now: datetime) -> LinearStateRow:
        """R37: the first start and `sweep_from` set to `now` when no row exists; the row, either way."""
        ...

    async def set_sweep_from(self, at: datetime) -> None: ...

    # prompts (R6, R9, R35)
    async def insert_prompt(self, row: LinearPromptRow) -> bool:
        """Does nothing on a conflict; False when the ID was there already (R6, R35, R37's log)."""
        ...

    async def get_prompt(self, prompt_id: str) -> LinearPromptRow | None: ...
    async def unhandled_prompts(self, session_id: str | None = None) -> list[LinearPromptRow]:
        """The prompts without a handling time, of one session or of all, oldest first by `(created_at, id)` (R7)."""
        ...

    async def finish_prompt(
        self, prompt_id: str, outcome: Outcome, handled_at: datetime, task_id: UUID | None = None
    ) -> None: ...

    async def forwarded_prompts(self, session_id: str) -> list[LinearPromptRow]:
        """R10, D31: the session's prompts that ended `forwarded`, newest first by `(handled_at, created_at, id)`."""
        ...

    # sessions (R15, R17, R22)
    async def insert_session(self, row: LinearSessionRow) -> bool:
        """Does nothing on a conflict; False when the session was there already."""
        ...

    async def get_session(self, session_id: str) -> LinearSessionRow | None: ...
    async def set_waiting(self, session_id: str, waits_for_repo: bool, request: str | None) -> None: ...

    # links (R21, R30)
    async def link_task(self, row: LinearLinkRow) -> None:
        """A link's session must be recorded (store R26); its task needn't be (D31)."""
        ...

    async def get_link(self, task_id: UUID) -> LinearLinkRow | None: ...
    async def links(self) -> list[LinearLinkRow]:
        """Every link, oldest first by `(linked_at, task_id)` (R30)."""
        ...

    async def links_of_session(self, session_id: str) -> list[LinearLinkRow]:
        """Oldest first by `(linked_at, task_id)`."""
        ...

    async def links_of_issue(self, issue_id: str) -> list[LinearLinkRow]:
        """Oldest first by `(linked_at, task_id)`."""
        ...

    async def set_seen_seq(self, task_id: UUID, seq: int) -> None: ...

    # posts (R25, R18a)
    async def get_post(self, key: str) -> LinearPostRow | None: ...
    async def record_post(self, row: LinearPostRow) -> bool:
        """Does nothing on a conflict; False when the key was there already."""
        ...

    async def task_posted(self, task_id: UUID) -> bool:
        """R30, D31: whether any post with the task's ID is recorded."""
        ...


class LinearRecord(Protocol):
    def transaction(self) -> AbstractAsyncContextManager[LinearTx]: ...

    async def ping(self) -> None:
        """Raises when the database doesn't answer (R3)."""
        ...

    async def close(self) -> None: ...
