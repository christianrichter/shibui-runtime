"""The fixtures the suites share. `world` is the Linear adapter's World (tests/factory_linear.py): the in-memory record,
a fake Linear and a fake API, its clients closed at the end. The orchestrator's suites and the Linear service's define
a `world` of their own, which overrides it."""

from __future__ import annotations

from collections.abc import AsyncIterator

import pytest

from tests.factory_linear import World


@pytest.fixture
async def world() -> AsyncIterator[World]:
    w = World()
    yield w
    await w.close()
