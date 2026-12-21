"""The playbooks (docs/specs/playbooks.md): loading and checking a playbook from its files' names and texts, a
`Playbook`'s or a folder's read into that form (R1 to R6, D61), and rendering a template into a job spec (R7 to R10),
from M12 with the `Workspace` its caller holds for the task's repo (D65);
from M10 `files.py`, a `Playbook`'s files checked and loaded with the loader (orchestrator R58), and a recorded
version's `task_template` read for the API (api R33). Used by the orchestrator, the API, `srt replay`, `srt conf check`
and `srt playbook render`; none of them names a playbook, a template or a result field (DESIGN.md principle 7). The one
name here is the default playbook, `DEFAULT_PLAYBOOK` (api D36), which the API reads from this package so that it names
none."""

from shibui_runtime.factory.playbooks.load import DEFAULT_PLAYBOOK
from shibui_runtime.factory.playbooks.load import Playbook
from shibui_runtime.factory.playbooks.load import PlaybookError
from shibui_runtime.factory.playbooks.load import Resume
from shibui_runtime.factory.playbooks.load import Template
from shibui_runtime.factory.playbooks.load import load_playbook
from shibui_runtime.factory.playbooks.load import load_playbooks
from shibui_runtime.factory.playbooks.render import NOTES_HEADING
from shibui_runtime.factory.playbooks.render import RenderedJob
from shibui_runtime.factory.playbooks.render import RenderError
from shibui_runtime.factory.playbooks.render import Workspace
from shibui_runtime.factory.playbooks.render import render_job
from shibui_runtime.factory.playbooks.render import validation_errors
