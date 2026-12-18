"""The Postgres side of the record's suites: the store's (store A3, I2) and the Linear adapter's (linear A9, I1), and
of the orchestrator's main scenarios (orchestrator's acceptance, `ON_BOTH_STORES`).

A database of their own, `factory_test`, which the first test to need it drops and creates once per run and migrates
with the runner, named by `FACTORY_TEST_DATABASE_URL`: on CI's `postgres:16` service, or by hand on a deployment's
Postgres. Without it that side fails in CI (`CI` set) and is skipped elsewhere; a URL that names any other database
fails, so the factory's own is never touched. Each test works on one connection, in a transaction rolled back at its
end, so no test sees another's rows. Nothing here is named `test_*`, so pytest collects none of it where it is
imported."""

from __future__ import annotations

import contextlib
import os
from collections.abc import AsyncIterator
from typing import TYPE_CHECKING
from typing import Any
from urllib.parse import urlsplit
from urllib.parse import urlunsplit

import pytest

from shibui_runtime.factory.store.migrate import migrate

if TYPE_CHECKING:
    from shibui_runtime.factory.linear.record import LinearRecord
    from shibui_runtime.factory.store import Store

TEST_DATABASE = 'factory_test'
_prepared = False


async def _prepare_test_database(url: str) -> None:
    """I2: drop and create `factory_test` once, then migrate it with the runner."""
    global _prepared
    if _prepared:
        return
    import asyncpg

    parts = urlsplit(url)
    admin = await asyncpg.connect(urlunsplit(parts._replace(path='/postgres')))
    try:
        await admin.execute(f'DROP DATABASE IF EXISTS {TEST_DATABASE} WITH (FORCE)')
        await admin.execute(f'CREATE DATABASE {TEST_DATABASE}')
    finally:
        await admin.close()
    conn = await asyncpg.connect(url)
    try:
        await migrate(conn)
    finally:
        await conn.close()
    _prepared = True


def database_url() -> str:
    """`FACTORY_TEST_DATABASE_URL`; without it the test fails in CI and is skipped elsewhere, and it fails when the URL
    names another database (store I2)."""
    url = os.environ.get('FACTORY_TEST_DATABASE_URL')
    if not url:
        if os.environ.get('CI'):
            pytest.fail('FACTORY_TEST_DATABASE_URL is not set: CI runs the Postgres side of the suite (store I2)')
        pytest.skip('FACTORY_TEST_DATABASE_URL is not set: the Postgres side runs in CI, or by hand with it (store I2)')
    if urlsplit(url).path.strip('/') != TEST_DATABASE:
        pytest.fail(f'FACTORY_TEST_DATABASE_URL must name the database {TEST_DATABASE}, never the factory own')
    return url


async def prepared_database_url() -> str:
    """`database_url()`, with `factory_test` dropped, created and migrated once per run (I2)."""
    url = database_url()
    await _prepare_test_database(url)
    return url


@contextlib.asynccontextmanager
async def postgres_connection() -> AsyncIterator[Any]:
    """One connection to the test database, with the store's JSON codec, inside a transaction rolled back at the end."""
    import asyncpg

    from shibui_runtime.factory.store.database import init_connection

    url = await prepared_database_url()
    conn = await asyncpg.connect(url)
    await init_connection(conn)
    outer = conn.transaction()
    await outer.start()
    try:
        yield conn
    finally:
        await outer.rollback()  # no test sees another's rows
        await conn.close()


@contextlib.asynccontextmanager
async def postgres_store() -> AsyncIterator[Store]:
    from shibui_runtime.factory.store.postgres import PgStore

    async with postgres_connection() as conn:
        yield PgStore(connection=conn)


@contextlib.asynccontextmanager
async def postgres_store_and_record() -> AsyncIterator[tuple[Store, LinearRecord]]:
    """The store and the Linear adapter's record over one connection: a test inserts the tasks its links name through
    the store (linear R38), and both see each other's rows inside the test's transaction."""
    from shibui_runtime.factory.linear.record.postgres import PgLinearRecord
    from shibui_runtime.factory.store.postgres import PgStore

    async with postgres_connection() as conn:
        yield PgStore(connection=conn), PgLinearRecord(connection=conn)
