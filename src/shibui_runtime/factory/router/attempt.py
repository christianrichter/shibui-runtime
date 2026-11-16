"""One router call and the guards' verdict on it (docs/specs/orchestrator.md R31 to R33, R35; clients.md R12): the input
shrunk by R31's cap, R32's call, guard 1, then the checks the caller gives, in R33's order; the first that fails is the
verdict. The orchestrator gives guards 2 to 6, `srt replay` guard 2 (orchestrator R27)."""

from __future__ import annotations

from collections.abc import Awaitable
from collections.abc import Callable
from collections.abc import Mapping
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

from shibui_runtime.factory.playbooks.render import RenderedJob
from shibui_runtime.factory.router.call import CallResult
from shibui_runtime.factory.router.decision import Decision
from shibui_runtime.factory.router.decision import parse_decision
from shibui_runtime.factory.router.guards import OK
from shibui_runtime.factory.router.guards import Verdict
from shibui_runtime.factory.router.input import prompt
from shibui_runtime.factory.router.input import shrink

Call = Callable[[str, str], Awaitable[CallResult]]  # R32: (prompt, model) -> the call's result
# a guard after the first: the decision and the call's cost (guard 3 counts it) to its verdict; render's passes with the
# job it rendered (R33.5)
Check = Callable[[Decision, float], Verdict | RenderedJob]


@dataclass
class Attempt:
    """One router call and the guards' verdict on it (R32, R33); the job, when the render check passed."""

    sent: dict[str, Any]
    result: CallResult
    decision: Decision | None
    verdict: Verdict
    rendered: RenderedJob | None = None


async def make_attempt(full: Mapping[str, Any], call: Call, model: str, checks: Sequence[Check]) -> Attempt:
    """R31's cap (an input still too long is a failed call, not made), R32's call, guard 1 (R24's decision), then the
    checks in order."""
    sent, too_long = shrink(full)
    result = CallResult(None, too_long, None, 0.0) if too_long is not None else await call(prompt(sent), model)
    if result.failure is not None:
        return Attempt(sent, result, None, Verdict('call', result.failure))
    decision, problem = parse_decision(result.output)
    if decision is None:
        return Attempt(sent, result, None, Verdict('call', problem or 'the decision does not validate'))
    rendered = None
    for check in checks:
        outcome = check(decision, result.cost_usd or 0.0)
        if isinstance(outcome, RenderedJob):
            rendered = outcome
        elif not outcome.ok:
            return Attempt(sent, result, decision, outcome)
    return Attempt(sent, result, decision, OK, rendered)
