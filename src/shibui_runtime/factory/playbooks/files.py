"""A playbook's files, as a `Playbook` resource holds them, checked and loaded with the playbooks' loader (D61,
orchestrator R58), for the orchestrator's playbook call and its start (orchestrator R58, R62); and the API's read of a
recorded version's `task_template` (api R33), from its `playbook.md`'s front matter alone."""

from __future__ import annotations

import errno
import tempfile
from collections.abc import Mapping
from pathlib import Path

from shibui_runtime.factory import contracts as c
from shibui_runtime.factory.playbooks.load import Playbook
from shibui_runtime.factory.playbooks.load import PlaybookError
from shibui_runtime.factory.playbooks.load import load_playbook
from shibui_runtime.factory.playbooks.load import split_front_matter

# R58: R1's check of a name, the loader's own text (playbooks R1)
NAME_CHECK = 'a playbook name is lower case letters, digits and `-` (R1)'
# R58: the errors by which the file system refuses a key as a file's name; they fail the check, any other the call
REFUSED_NAME = frozenset({errno.ENAMETOOLONG, errno.EINVAL, errno.EILSEQ})


def kept_files(files: Mapping[str, str]) -> dict[str, str]:
    """R58, playbooks D60: the files but those whose key starts with a dot, which are neither written nor
    recorded."""
    return {key: text for key, text in files.items() if not key.startswith('.')}


def _named(path: Path, folder: Path, name: str) -> str:
    """R58: the loader's failure named by its key in `files`, a failure of the folder itself by the playbook's name;
    never by the temporary folder's path."""
    if path == folder:
        return name
    return path.relative_to(folder).as_posix()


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
    a built-in's name like any other (D55), in this order, the first failure's text returned: a name that isn't R1's
    pattern, with nothing written; a key that can't be a name in a folder; the dot keys left out; a text with a NUL;
    then each key written, its text in UTF-8, into a temporary folder named after the playbook, where a name the file
    system refuses fails; then the playbooks' loader, unchanged. The folder is removed afterwards. Any other `OSError`
    while the folder is made, written, read or removed raises a `RuntimeError`, never a check's text: the playbook call
    answers it 500 (R58), where `is_db_failure` would take an `OSError` for a database failure's 503 (D9); R62's start
    stops on it. Returns the loaded playbook otherwise."""
    if not c.NAME_PATTERN.fullmatch(name):
        return f'{name}: {NAME_CHECK}'
    for key in sorted(files):
        if key in ('', '.', '..') or '/' in key or '\0' in key:
            return f'the key {key!r} is no file name'
    kept = kept_files(files)
    for key in sorted(kept):
        if '\0' in kept[key]:
            return f'{key}: its text holds a NUL character, which the record cannot hold (store R12a)'
    try:
        with tempfile.TemporaryDirectory() as temporary:
            folder = Path(temporary) / name
            folder.mkdir()
            for key in sorted(kept):
                try:
                    (folder / key).write_bytes(kept[key].encode())  # no newline translation (R58)
                except OSError as e:
                    if e.errno in REFUSED_NAME:
                        return f'{key}: the file system refuses this file name ({e.strerror})'
                    raise
            try:
                return load_playbook(folder)
            except PlaybookError as e:
                return f'{_named(e.path, folder, name)}: {e.check}'
    except OSError as e:
        raise RuntimeError(f'the files of the playbook {name} could not be written and read: {e.strerror}') from e
