"""The protocol the starter's backend implements, k8s's (`k8s.py`): what it can tell of a worker, so that the rules stay
in the shared loop (`main.py`; starter D8, D9)."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from typing import Protocol


@dataclass(frozen=True)
class Worker:
    """A worker as one poll lists it (starter R3, R15)."""

    name: str
    created: datetime  # the Job's creation (D8)
    started: datetime | None  # its container's start; None until it has started (R3, R17)
    finished: bool  # a condition Complete or Failed (R15)
    exit_code: int | None = None  # once its container has terminated
    reason: str = ''  # why it hasn't started, for R17's log; may be empty


@dataclass(frozen=True)
class LaunchEnd:
    """How a launch ended: with its worker's exit code, or without one, and then why (starter R5, D8)."""

    code: int | None
    reason: str = ''


class Backend(Protocol):
    async def workers(self) -> list[Worker]:
        """Every worker, running or finished, whoever started it (R3, R8). Raises when the listing fails."""
        ...

    async def launch(self, name: str, on_line: Callable[[str], None]) -> LaunchEnd:
        """Runs one worker as `name` to its end, its output line by line to `on_line` (R4, R5, R14)."""
        ...

    async def stop(self, worker: Worker) -> None:
        """R7's and R17's stop (R16)."""
        ...

    async def remove(self, worker: Worker) -> None:
        """A finished worker's removal (R8, D5)."""
        ...
