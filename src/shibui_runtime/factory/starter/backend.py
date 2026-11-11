"""The protocol both of the starter's backends implement, Compose's (`docker.py`) and k8s's (`k8s.py`): what each can
tell of a worker, so that the rules stay one set, in the shared loop (`main.py`; starter D8, D9)."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from typing import Protocol


@dataclass(frozen=True)
class Worker:
    """A worker as one poll lists it (starter R3, R15, R18)."""

    name: str
    created: datetime  # Compose: the container's `Created`; k8s: the Job's creation (D8)
    started: datetime | None  # its container's start; None until it has started (R3, R17)
    finished: bool  # Compose: exited, dead or removing (R18); k8s: a condition Complete or Failed (R15)
    exit_code: int | None = None  # once its container has terminated, where the backend knows it
    reason: str = ''  # why it hasn't started, for R17's log; may be empty
    id: str = ''  # the Compose backend's container ID, for its own calls; empty on k8s, whose calls take the name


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
        """R7's and R17's stop (R16, R18)."""
        ...

    async def remove(self, worker: Worker) -> None:
        """A finished worker's removal (R8, D5)."""
        ...
