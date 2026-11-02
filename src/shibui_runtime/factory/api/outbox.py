"""api R13: the commands the API accepted go to `factory.commands` from the outbox, oldest first, each recorded after
the broker's confirm (D4). A publish that fails holds back its task's later commands for the round, not another's."""

from __future__ import annotations

import asyncio
import contextlib
import logging
from collections.abc import Callable
from datetime import datetime
from typing import Protocol
from uuid import UUID

from shibui_runtime.factory.store import OutboxRow
from shibui_runtime.factory.store import Store

log = logging.getLogger(__name__)

INTERVAL_S = 5.0


class CommandPublisher(Protocol):
    async def publish_command(self, row: OutboxRow) -> None:
        """Persistent, to `factory.commands`, waiting for the confirm; raises without it."""
        ...


class Outbox:
    def __init__(
        self,
        store: Store,
        publisher: CommandPublisher,
        now: Callable[[], datetime],
        interval_s: float = INTERVAL_S,
    ) -> None:
        self.store = store
        self.publisher = publisher
        self.now = now
        self.interval_s = interval_s
        self._wake = asyncio.Event()

    def wake(self) -> None:
        """After each new command."""
        self._wake.set()

    async def publish_round(self) -> int:
        """One round; returns the commands it published."""
        async with self.store.transaction() as tx:
            rows = await tx.unpublished_commands()
        held: set[UUID] = set()
        sent = 0
        for row in rows:
            if row.task_id in held:
                continue
            try:
                await self.publisher.publish_command(row)
            except Exception as e:
                held.add(row.task_id)
                log.warning(
                    'command %s (%s) not confirmed, tried again first next round: %r', row.command_id, row.type, e
                )
                continue
            try:
                async with self.store.transaction() as tx:
                    await tx.mark_published(row.command_id, self.now())
            except Exception as e:
                # confirmed and not recorded: it goes out again, and the orchestrator takes it once (D4)
                log.error('recording command %s failed: %r', row.command_id, e)
                return sent
            sent += 1
        return sent

    async def run(self) -> None:
        """At start, after each new command, and every `interval_s`."""
        while True:
            self._wake.clear()
            try:
                await self.publish_round()
            except Exception as e:
                log.error('the outbox round failed: %r', e)
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(self._wake.wait(), self.interval_s)
