"""A playbook's files, as a `Playbook` resource holds them, checked and loaded with the playbooks' loader on their names
and texts (D61, orchestrator R58), for the orchestrator's playbook call and its start (orchestrator R58, R62); and the
API's read of a recorded version's `task_template` (api R33), from its `playbook.md`'s front matter alone."""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path

from shibui_runtime.factory import contracts as c
from shibui_runtime.factory.playbooks.load import NAME_CHECK
from shibui_runtime.factory.playbooks.load import Playbook
from shibui_runtime.factory.playbooks.load import PlaybookError
from shibui_runtime.factory.playbooks.load import kept
from shibui_runtime.factory.playbooks.load import load_files
from shibui_runtime.factory.playbooks.load import split_front_matter


def kept_files(files: Mapping[str, str]) -> dict[str, str]:
    """R58, playbooks D60: the files `kept` keeps, which are checked and recorded."""
    return {key: text for key, text in files.items() if kept(key)}


def recorded_task_template(files: Mapping[str, str]) -> bool | str:
    """api R33 (D31): whether a recorded version's `playbook.md` says `task_template`, read from its front matter alone;
    an absent one is false, and no other field is looked at. What makes the front matter unreadable is returned as
    text: no `playbook.md`; one `split_front_matter` refuses; a `task_template` that isn't a YAML boolean (`null`
    included)."""
    text = files.get('playbook.md')
    if text is None:
        return 'its files hold no playbook.md'
    try:
        front, _ = split_front_matter(Path('playbook.md'), text)
    except PlaybookError as e:
        return f'playbook.md: {e.check}'
    value = front.get('task_template', False)
    if not isinstance(value, bool):
        return f'playbook.md: task_template is not true or false: {value!r}'
    return value


def check_playbook_files(name: str, files: Mapping[str, str]) -> Playbook | str:
    """R58 (D51, D55, playbooks D61), shared by the playbook call and R62's start: the playbook `name`'s files checked,
    whatever the name, in this order, the first failure's text returned: a name that isn't R1's pattern; a key that
    can't be a file's name; the dot keys left out; a text with a NUL; then the playbooks' loader on the names and texts
    (`load_files`), its failure named by its key, a failure of the playbook itself by the playbook's name. Returns the
    loaded playbook otherwise."""
    if not c.NAME_PATTERN.fullmatch(name):
        return f'{name}: {NAME_CHECK}'
    for key in sorted(files):
        if key in ('', '.', '..') or '/' in key or '\0' in key:
            return f'the key {key!r} is no file name'
    checked = kept_files(files)
    for key in sorted(checked):
        if '\0' in checked[key]:
            return f'{key}: its text holds a NUL character, which the record cannot hold (store R12a)'
    try:
        return load_files(name, checked)
    except PlaybookError as e:
        return f'{name if e.path == Path() else e.path}: {e.check}'
