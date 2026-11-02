"""The migration runner (store R1 to R4): numbered SQL files, applied in order, each in its own transaction with its
row in `schema_migrations`, under an advisory lock so that the API and the orchestrator can both run it at start."""

from __future__ import annotations

import asyncio
import hashlib
import logging
import re
import time
from dataclasses import dataclass
from importlib import resources
from typing import Any
from typing import Protocol

log = logging.getLogger(__name__)

# R2: one fixed key; any 64-bit number no other user of the database takes ('factory1' in ASCII)
LOCK_KEY = 0x666163746F727931
CONNECT_TIMEOUT_S = 60.0  # R4

_FILE = re.compile(r'^(\d{4})_([a-z0-9_]+)\.sql$')


class MigrationError(Exception):
    """An applied file changed or went missing (R3), or the files aren't numbered without gaps (R1)."""


@dataclass(frozen=True)
class Migration:
    number: int
    name: str
    sql: str

    @property
    def filename(self) -> str:
        return f'{self.number:04d}_{self.name}.sql'

    @property
    def sha256(self) -> str:
        return hashlib.sha256(self.sql.encode()).hexdigest()


class Connection(Protocol):
    """The part of an asyncpg connection the runner uses (the tests mock it, store A1)."""

    async def execute(self, query: str, *args: Any) -> str: ...
    async def fetch(self, query: str, *args: Any) -> list[Any]: ...
    async def fetchval(self, query: str, *args: Any) -> Any: ...
    def transaction(self) -> Any: ...


def package_migrations() -> list[Migration]:
    """The package's files, in order; R1: four digits from 0001, without gaps."""
    folder = resources.files('shibui_runtime.factory.store.migrations')
    found = []
    for entry in folder.iterdir():
        match = _FILE.match(entry.name)
        if match:
            found.append(Migration(int(match.group(1)), match.group(2), entry.read_text()))
        elif entry.name.endswith('.sql'):
            raise MigrationError(f'{entry.name}: not a migration name (NNNN_<name>.sql)')
    found.sort(key=lambda m: m.number)
    check_numbering(found)
    return found


def check_numbering(migrations: list[Migration]) -> None:
    for expected, migration in enumerate(migrations, start=1):
        if migration.number != expected:
            raise MigrationError(f'{migration.filename}: expected number {expected:04d} (no gaps, from 0001)')


async def migrate(conn: Connection, migrations: list[Migration] | None = None) -> list[str]:
    """R1 to R3 on one connection: the lock first, then the checks, then the missing files. Returns those applied."""
    migrations = package_migrations() if migrations is None else migrations
    check_numbering(migrations)
    await conn.execute('SELECT pg_advisory_lock($1)', LOCK_KEY)
    try:
        applied: dict[int, Any] = {}
        if await conn.fetchval("SELECT to_regclass('schema_migrations') IS NOT NULL"):
            rows = await conn.fetch('SELECT number, name, sha256 FROM schema_migrations ORDER BY number')
            applied = {row['number']: row for row in rows}
        by_number = {m.number: m for m in migrations}
        for number, row in applied.items():  # R3
            migration = by_number.get(number)
            if migration is None:
                raise MigrationError(f'{number:04d}_{row["name"]}.sql was applied, and its file is missing')
            if migration.sha256 != row['sha256']:
                raise MigrationError(f'{migration.filename} changed after it was applied: a change is a new file')
        done = []
        for migration in migrations:
            if migration.number in applied:
                continue
            async with conn.transaction():
                await conn.execute(migration.sql)
                await conn.execute(
                    'INSERT INTO schema_migrations (number, name, sha256) VALUES ($1, $2, $3)',
                    migration.number,
                    migration.name,
                    migration.sha256,
                )
            log.info('applied migration %s', migration.filename)
            done.append(migration.filename)
        return done
    finally:
        await conn.execute('SELECT pg_advisory_unlock($1)', LOCK_KEY)


async def wait_for(connect: Any, timeout_s: float = CONNECT_TIMEOUT_S, pause_s: float = 1.0) -> Any:
    """R4: `connect()` until it answers, for up to `timeout_s`; then the last error is raised."""
    deadline = time.monotonic() + timeout_s
    while True:
        try:
            return await connect()
        except Exception as e:
            if time.monotonic() + pause_s > deadline:
                raise
            log.warning('the database does not answer yet: %r', e)
            await asyncio.sleep(pause_s)
