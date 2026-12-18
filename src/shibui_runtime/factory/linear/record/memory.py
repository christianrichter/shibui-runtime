"""The in-memory Linear record (linear A9, R38): the record's suite runs against it and against Postgres, and the
adapter's tests use it. On the store's memory base (store D11), it behaves like Postgres wherever a caller can tell: a
missing row raises `LookupError` (store R25), and a link's session must be recorded (store R26). No column of the
record refers to `tasks` (store R41, linear D31), so it holds no tasks."""

from __future__ import annotations

from dataclasses import dataclass
from dataclasses import field
from datetime import datetime
from typing import Any
from uuid import UUID

from shibui_runtime.factory.linear.record.base import LinearLinkRow
from shibui_runtime.factory.linear.record.base import LinearPostRow
from shibui_runtime.factory.linear.record.base import LinearPromptRow
from shibui_runtime.factory.linear.record.base import LinearSessionRow
from shibui_runtime.factory.linear.record.base import LinearStateRow
from shibui_runtime.factory.linear.record.base import Outcome
from shibui_runtime.factory.linear.record.base import check_update
from shibui_runtime.factory.store.database import MemoryDatabase
from shibui_runtime.factory.store.database import stored_row
from shibui_runtime.factory.store.database import updated


@dataclass
class _Tables:
    state: LinearStateRow | None = None
    sessions: dict[str, LinearSessionRow] = field(default_factory=dict)
    links: dict[UUID, LinearLinkRow] = field(default_factory=dict)
    prompts: dict[str, LinearPromptRow] = field(default_factory=dict)
    posts: dict[str, LinearPostRow] = field(default_factory=dict)


def _link_order(row: LinearLinkRow) -> tuple[datetime, UUID]:
    return (row.linked_at, row.task_id)  # a UUID compares by its bytes, as Postgres orders it


class MemoryLinearTx:
    def __init__(self, tables: _Tables) -> None:
        self.t = tables

    def _rows(self, table: str) -> dict[Any, Any]:
        tables: dict[str, dict[Any, Any]] = {
            'linear_sessions': self.t.sessions,
            'linear_tasks': self.t.links,
            'linear_prompts': self.t.prompts,
        }
        return tables[table]

    async def _update(self, table: str, key: Any, fields: dict[str, Any]) -> None:
        check_update(table, fields)
        if not fields:
            return
        rows = self._rows(table)
        rows[key] = updated(table, rows, key, fields)

    # --- the state ---

    async def get_state(self) -> LinearStateRow | None:
        return self.t.state.model_copy() if self.t.state else None

    async def start(self, now: datetime) -> LinearStateRow:
        if self.t.state is None:
            self.t.state = LinearStateRow(first_start=now, sweep_from=now)
        return self.t.state.model_copy()

    async def set_sweep_from(self, at: datetime) -> None:
        if self.t.state is None:
            raise LookupError('linear_state: no row')
        self.t.state = self.t.state.model_copy(update={'sweep_from': at})

    # --- prompts ---

    async def insert_prompt(self, row: LinearPromptRow) -> bool:
        clean = stored_row(row)
        if clean.id in self.t.prompts:
            return False
        self.t.prompts[clean.id] = clean
        return True

    async def get_prompt(self, prompt_id: str) -> LinearPromptRow | None:
        row = self.t.prompts.get(prompt_id)
        return row.model_copy(deep=True) if row else None

    async def unhandled_prompts(self, session_id: str | None = None) -> list[LinearPromptRow]:
        rows = [
            r
            for r in self.t.prompts.values()
            if r.handled_at is None and (session_id is None or r.session_id == session_id)
        ]
        rows.sort(key=lambda r: (r.created_at, r.id))  # code points, as Postgres's COLLATE "C"
        return [r.model_copy(deep=True) for r in rows]

    async def finish_prompt(
        self, prompt_id: str, outcome: Outcome, handled_at: datetime, task_id: UUID | None = None
    ) -> None:
        await self._update(
            'linear_prompts', prompt_id, {'outcome': outcome, 'handled_at': handled_at, 'task_id': task_id}
        )

    async def forwarded_prompts(self, session_id: str) -> list[LinearPromptRow]:
        rows = [r for r in self.t.prompts.values() if r.session_id == session_id and r.outcome == 'forwarded']
        # a forwarded prompt is handled, so `handled_at` is set; IDs by code point, as Postgres's COLLATE "C"
        rows.sort(key=lambda r: (r.handled_at or r.created_at, r.created_at, r.id), reverse=True)
        return [r.model_copy(deep=True) for r in rows]

    # --- sessions ---

    async def insert_session(self, row: LinearSessionRow) -> bool:
        clean = stored_row(row)
        if clean.id in self.t.sessions:
            return False
        self.t.sessions[clean.id] = clean
        return True

    async def get_session(self, session_id: str) -> LinearSessionRow | None:
        row = self.t.sessions.get(session_id)
        return row.model_copy() if row else None

    async def set_waiting(self, session_id: str, waits_for_repo: bool, request: str | None) -> None:
        await self._update('linear_sessions', session_id, {'waits_for_repo': waits_for_repo, 'request': request})

    # --- links ---

    async def link_task(self, row: LinearLinkRow) -> None:
        if row.task_id in self.t.links:
            raise ValueError(f'task {row.task_id} is linked already')  # the primary key
        clean = stored_row(row)
        if clean.session_id not in self.t.sessions:
            raise ValueError(f'session {clean.session_id} does not exist')  # the foreign key (store R26)
        self.t.links[row.task_id] = clean

    async def get_link(self, task_id: UUID) -> LinearLinkRow | None:
        row = self.t.links.get(task_id)
        return row.model_copy() if row else None

    def _links(self, keep: Any) -> list[LinearLinkRow]:
        return [r.model_copy() for r in sorted(self.t.links.values(), key=_link_order) if keep(r)]

    async def links(self) -> list[LinearLinkRow]:
        return self._links(lambda r: True)

    async def links_of_session(self, session_id: str) -> list[LinearLinkRow]:
        return self._links(lambda r: r.session_id == session_id)

    async def links_of_issue(self, issue_id: str) -> list[LinearLinkRow]:
        return self._links(lambda r: r.issue_id == issue_id)

    async def set_seen_seq(self, task_id: UUID, seq: int) -> None:
        await self._update('linear_tasks', task_id, {'seen_seq': seq})

    # --- posts ---

    async def get_post(self, key: str) -> LinearPostRow | None:
        row = self.t.posts.get(key)
        return row.model_copy() if row else None

    async def record_post(self, row: LinearPostRow) -> bool:
        clean = stored_row(row)
        if clean.key in self.t.posts:
            return False
        self.t.posts[clean.key] = clean
        return True

    async def task_posted(self, task_id: UUID) -> bool:
        return any(row.task_id == task_id for row in self.t.posts.values())


class MemoryLinearRecord(MemoryDatabase[_Tables, MemoryLinearTx]):
    """The store's memory base over the record's tables, `tables`, which tests read and write directly; `ping` raises
    the store's `StoreUnavailableError` when `unavailable` is set."""

    def __init__(self) -> None:
        super().__init__(_Tables())

    def _tx(self, tables: _Tables) -> MemoryLinearTx:
        return MemoryLinearTx(tables)
