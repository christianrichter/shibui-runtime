"""The bases of the store's backends and of the Linear adapter's record's (store D11, linear R38): one over Postgres
(store D1, R4, R5, D19) and one in memory, which behaves like Postgres wherever a caller can tell the difference (store
R26). In all four, an update of a row that isn't there raises `LookupError` (store R25), and a read-only transaction
reads one snapshot (store R27)."""

from __future__ import annotations

import asyncio
import contextlib
import copy
import json
from collections.abc import AsyncIterator
from collections.abc import Mapping
from typing import Any
from typing import Self

import asyncpg
from pydantic import BaseModel

from shibui_runtime.factory.store.base import StoreUnavailableError
from shibui_runtime.factory.store.base import scrub
from shibui_runtime.factory.store.migrate import migrate
from shibui_runtime.factory.store.migrate import wait_for

# --- Postgres ---

STATEMENT_TIMEOUT_S = 60.0  # store R5, D19: every statement on a pool's connection; a constant, no setting sets it


async def init_connection(conn: asyncpg.Connection) -> None:
    """The JSON codec every connection of the store and of the record takes (the suites' own connection too)."""
    await conn.set_type_codec('jsonb', encoder=json.dumps, decoder=json.loads, schema='pg_catalog')


def insert_sql(table: str, row: dict[str, Any]) -> tuple[str, list[Any]]:
    """An insert of the row's columns, its values' NULs and lone surrogates replaced (store R12a); the caller checked
    the table."""
    names = list(row)
    placeholders = ', '.join(f'${i + 1}' for i in range(len(names)))
    sql = f'INSERT INTO {table} ({", ".join(names)}) VALUES ({placeholders})'  # noqa: S608 (the names are the rows')
    return sql, [scrub(row[name]) for name in names]


async def update_by_key(
    conn: asyncpg.Connection, table: str, key_column: str, key: Any, fields: dict[str, Any]
) -> None:
    """Sets `fields` on the row whose `key_column` is `key`; the caller checked the table and the columns. Without
    fields it does nothing; a row that isn't there raises `LookupError` (store R25)."""
    if not fields:
        return
    names = sorted(fields)
    setters = ', '.join(f'{name} = ${i + 2}' for i, name in enumerate(names))
    status = await conn.execute(
        f'UPDATE {table} SET {setters} WHERE {key_column} = $1',  # noqa: S608 (checked names)
        key,
        *[scrub(fields[name]) for name in names],
    )
    if status == 'UPDATE 0':
        raise LookupError(f'{table}: no row {key}')


class PgDatabase[TxT]:
    """Over a pool; or over one connection (the suites': each test in a transaction it rolls back). A subclass gives
    its transaction's operations (`_tx`)."""

    def __init__(self, pool: asyncpg.Pool | None = None, *, connection: asyncpg.Connection | None = None) -> None:
        if (pool is None) == (connection is None):
            raise ValueError('a pool or a connection')
        self.pool = pool
        self.connection = connection

    def _tx(self, conn: asyncpg.Connection) -> TxT:
        raise NotImplementedError

    @classmethod
    async def connect(cls, url: str, *, timeout_s: float = 60.0) -> Self:
        """store R4, R5, D19 (linear R2): once the database answers (within `timeout_s`), a pool whose connections
        limit every statement to `STATEMENT_TIMEOUT_S`, and a connection of its own without that limit, on which the
        migrations run, the wait for their lock included, and which is closed then; a failure closes the pool."""

        async def create() -> tuple[asyncpg.Pool, asyncpg.Connection]:
            pool = await asyncpg.create_pool(
                url, min_size=1, max_size=5, init=init_connection, timeout=10, command_timeout=STATEMENT_TIMEOUT_S
            )
            try:
                return pool, await asyncpg.connect(url, timeout=10)
            except BaseException:
                await pool.close()
                raise

        pool, conn = await wait_for(create, timeout_s)
        try:
            await migrate(conn)
        except BaseException:
            await pool.close()
            raise
        finally:
            await conn.close()
        return cls(pool)

    @contextlib.asynccontextmanager
    async def transaction(self, *, read_only: bool = False) -> AsyncIterator[TxT]:
        """store R27: a read-only transaction on a pool is `REPEATABLE READ` and read-only, one snapshot; on the
        suites' one connection every transaction is a savepoint, which can't set its own isolation."""
        if self.connection is not None:
            async with self.connection.transaction():  # a savepoint inside the test's transaction
                yield self._tx(self.connection)
            return
        assert self.pool is not None
        options: dict[str, Any] = {'isolation': 'repeatable_read', 'readonly': True} if read_only else {}
        async with self.pool.acquire() as conn, conn.transaction(**options):
            yield self._tx(conn)

    async def ping(self) -> None:
        if self.connection is not None:
            await self.connection.fetchval('SELECT 1')
            return
        assert self.pool is not None
        async with self.pool.acquire(timeout=5) as conn:
            await conn.fetchval('SELECT 1')

    async def close(self) -> None:
        if self.pool is not None:
            await self.pool.close()


# --- in memory ---


def _jsonb_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    """store R26: an object's keys in `jsonb`'s order, the shorter first by its length in UTF-8 bytes, then by its
    bytes; of a key given twice, the last value."""
    return dict(sorted(pairs, key=lambda pair: (len(pair[0].encode()), pair[0].encode())))


def stored(values: Mapping[str, Any]) -> dict[str, Any]:
    """store R26: the columns as Postgres holds them: every NUL and lone surrogate replaced (R12a), and each JSON value
    (a dict or a list, the rows' `jsonb` columns) through `json` as asyncpg's codec and `jsonb` take it: an integer key
    comes back as text, a tuple as a list, and each object's keys in `jsonb`'s order, at every depth; a value json
    can't encode, NaN or ±Infinity raise a `ValueError` naming the column."""
    out = {}
    for name, value in scrub(dict(values)).items():
        if isinstance(value, dict | list):
            try:
                value = json.loads(json.dumps(value, allow_nan=False), object_pairs_hook=_jsonb_object)
            except (TypeError, ValueError) as e:
                raise ValueError(f'{name}: a JSON value Postgres refuses: {e}') from None
        out[name] = value
    return out


def stored_row[R: BaseModel](row: R) -> R:
    """The row as Postgres would hold it (`stored`), and a copy the caller can't change."""
    return type(row).model_validate(stored(row.model_dump()))


def updated[R: BaseModel](table: str, rows: Mapping[Any, R], key: Any, fields: dict[str, Any]) -> R:
    """The row of `key` with `fields` set as Postgres would hold them; a row that isn't there raises `LookupError`
    (store R25). The caller checked the columns, and assigns the row."""
    row = rows.get(key)
    if row is None:
        raise LookupError(f'{table}: no row {key}')
    return type(row).model_validate(row.model_dump() | stored(fields))


class MemoryDatabase[TablesT, TxT]:
    """One transaction at a time, on a copy of the tables that replaces them when it commits. `unavailable` makes
    every transaction fail as a database outage would (orchestrator D9) and `ping` raise `StoreUnavailableError`;
    `log` records each commit, so a test can order it against its other steps. A subclass gives its transaction's
    operations (`_tx`)."""

    def __init__(self, tables: TablesT) -> None:
        self.tables = tables
        self.unavailable: Exception | None = None
        self.log: list[str] | None = None
        self._lock = asyncio.Lock()

    def _tx(self, tables: TablesT) -> TxT:
        raise NotImplementedError

    @contextlib.asynccontextmanager
    async def transaction(self, *, read_only: bool = False) -> AsyncIterator[TxT]:
        """store R27: a read-only transaction that changed the tables raises `ValueError` at its end and commits
        nothing, as Postgres refuses a write in one."""
        async with self._lock:
            if self.unavailable is not None:
                raise self.unavailable
            work = copy.deepcopy(self.tables)
            yield self._tx(work)
            if self.unavailable is not None:  # it went away during the transaction: nothing is committed
                raise self.unavailable
            if read_only and work != self.tables:
                raise ValueError('a write in a read-only transaction')
            self.tables = work
            if self.log is not None:
                self.log.append('commit')

    async def ping(self) -> None:
        if self.unavailable is not None:
            raise StoreUnavailableError(f'the database does not answer: {self.unavailable}')

    async def close(self) -> None:
        pass
