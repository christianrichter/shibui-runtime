"""The router (docs/specs/orchestrator.md D12 to D25, R24 to R36): the `Decision` model, the frame `prompt.md`, the
input of R31, the call of R32 and the guards of R33. Shared by the orchestrator and `srt replay` (clients R12); none of
it names a playbook, a template or a result field (DESIGN.md principle 7)."""

from shibui_runtime.factory.router.call import CallResult
from shibui_runtime.factory.router.call import RouterCall
from shibui_runtime.factory.router.call import claude_version
from shibui_runtime.factory.router.decision import Decision
from shibui_runtime.factory.router.decision import parse_decision
from shibui_runtime.factory.router.guards import JobFact
from shibui_runtime.factory.router.guards import Verdict
from shibui_runtime.factory.router.input import build_input
from shibui_runtime.factory.router.input import frame_version
from shibui_runtime.factory.router.input import prompt
from shibui_runtime.factory.router.input import shrink
from shibui_runtime.factory.router.input import with_broken
