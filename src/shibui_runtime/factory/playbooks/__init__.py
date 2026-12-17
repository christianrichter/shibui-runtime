"""The playbooks (docs/specs/playbooks.md): loading and checking the built-in `playbooks/<name>/` and a workspace's own,
its conf directory's `playbooks/<name>/` (R1 to R6), and rendering a template into a job spec (R7 to R10); from M10
`files.py`, a `Playbook`'s files checked and loaded with the loader (D61, orchestrator R58, api R33). Used by the
orchestrator, the API and `srt replay`; none of them names a playbook, a template or a result field (DESIGN.md
principle 7). The one name here is R1's setting's default, `DEFAULT_PLAYBOOK`, which the API reads from this package so
that it names none."""

from shibui_runtime.factory.playbooks.load import DEFAULT_PLAYBOOK
from shibui_runtime.factory.playbooks.load import PLAYBOOKS_DIR
from shibui_runtime.factory.playbooks.load import WORKSPACE_PLAYBOOKS_DIR
from shibui_runtime.factory.playbooks.load import Playbook
from shibui_runtime.factory.playbooks.load import PlaybookError
from shibui_runtime.factory.playbooks.load import Resume
from shibui_runtime.factory.playbooks.load import Template
from shibui_runtime.factory.playbooks.load import load_playbook
from shibui_runtime.factory.playbooks.load import load_playbooks
from shibui_runtime.factory.playbooks.render import NOTES_HEADING
from shibui_runtime.factory.playbooks.render import RenderedJob
from shibui_runtime.factory.playbooks.render import RenderError
from shibui_runtime.factory.playbooks.render import render_job
from shibui_runtime.factory.playbooks.render import validation_errors
