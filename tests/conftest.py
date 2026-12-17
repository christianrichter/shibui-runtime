"""The fixtures the suites share. `world` is the Linear adapter's World (tests/factory_linear.py): the in-memory record,
a fake Linear and a fake API, its clients closed at the end. The orchestrator's suites and the Linear service's define
a `world` of their own, which overrides it. `fake_api` is the clients' fake API (tests/factory_client_api.py), which
fails the test at teardown when a write's body failed the API's request model. `live_lines` gives the worker's live
lines written so far (worker R42)."""

from __future__ import annotations

import logging
from collections.abc import AsyncIterator
from collections.abc import Callable
from collections.abc import Iterator

import pytest

from shibui_runtime.factory.worker import live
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


@pytest.fixture
def live_lines(caplog: pytest.LogCaptureFixture) -> Callable[[], list[str]]:
    """Worker R42: the messages of the live logger's records so far, captured from INFO on."""
    caplog.set_level(logging.INFO, logger=live.log.name)
    return lambda: [r.getMessage() for r in caplog.records if r.name == live.log.name]
