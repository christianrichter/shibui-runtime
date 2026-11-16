"""The fixtures the suites share. `world` is the Linear adapter's World (tests/factory_linear.py): the in-memory record,
a fake Linear and a fake API, its clients closed at the end. The orchestrator's suites and the Linear service's define
a `world` of their own, which overrides it. `fake_api` is the clients' fake API (tests/factory_client_api.py), which
fails the test at teardown when a write's body failed the API's request model."""

from __future__ import annotations

from collections.abc import AsyncIterator
from collections.abc import Iterator

import pytest

from tests.factory_client_api import FakeApi
from tests.factory_linear import World


@pytest.fixture
async def world() -> AsyncIterator[World]:
    w = World()
    yield w
    await w.close()


@pytest.fixture
def fake_api() -> Iterator[FakeApi]:
    """clients' Acceptance: a test that means to send a body the API refuses clears `refused_bodies` itself."""
    fake = FakeApi()
    yield fake
    fake.check()
