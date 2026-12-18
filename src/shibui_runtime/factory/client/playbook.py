"""`srt playbook render <dir>...` (docs/specs/clients.md R14, D20): each playbook folder printed as a `Playbook` manifest
(operator R32), for `kubectl apply --server-side -f -` or a deployment's GitOps repo. It calls no API (R13) and checks
nothing but what R14 makes a usage error: a folder that fails the playbook checks is printed as it is."""

from __future__ import annotations

import os
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import yaml

from shibui_runtime.factory.playbooks.load import folder_entries

API_VERSION = 'shibui-runtime.crichter.io/v1alpha1'  # operator R32
KIND = 'Playbook'
# the line breaks of YAML 1.1 that a literal block can't hold as they are: a block reads NEL back as `\n`, and PyYAML
# indents the line after LS and PS, which a parser of YAML 1.2, where they are no line breaks, would keep
_FOLDED_BREAKS = ('\x85', '\u2028', '\u2029')


class FolderError(Exception):
    """R14's usage error: a `<dir>` that isn't a directory, a subdirectory in one, or a file that isn't UTF-8."""


class _Dumper(yaml.SafeDumper):
    """R14: each text written so that a YAML parser reads it back exactly. A text of several lines asks for a literal
    block, which PyYAML writes only where the block reads back as written (no white space at a line's end, no
    character it would escape), double quotes otherwise; a text holding one of `_FOLDED_BREAKS` asks for double quotes,
    which escape them."""


def _text(dumper: yaml.SafeDumper, text: str) -> yaml.ScalarNode:
    if any(br in text for br in _FOLDED_BREAKS):
        style: str | None = '"'
    elif '\n' in text:
        style = '|'
    else:
        style = None
    return dumper.represent_scalar('tag:yaml.org,2002:str', text, style=style)


_Dumper.add_representer(str, _text)


def manifest(given: str) -> dict[str, Any]:
    """R14: the folder `given` as a `Playbook`: named by its folder's name, the given path made absolute and normalised
    lexically (so `.` names the current folder), without a namespace; `spec.files` each file at its top level, by name
    in the order of the names, its bytes decoded as strict UTF-8, through the playbooks' reading of a folder
    (`folder_entries`): an entry whose name starts with a dot is left out (playbooks D60), and a link is followed. An
    entry that is neither a file nor a directory (a broken link, a socket) is left out too. A `FolderError` for a
    `<dir>` that isn't a directory, a subdirectory, or a file that isn't UTF-8, the first in the order of the names."""
    folder = Path(given)
    if not folder.is_dir():
        raise FolderError(f'{given} is not a directory')
    files: dict[str, str] = {}
    for entry in folder_entries(folder):
        if entry.is_file():
            try:
                files[entry.name] = entry.read_bytes().decode('utf-8')
            except UnicodeDecodeError as e:
                raise FolderError(f'{entry} is not UTF-8: {e}') from None
        elif entry.is_dir():
            raise FolderError(f"{entry} is a subdirectory: a Playbook holds only the files at its folder's top level")
    name = Path(os.path.abspath(given)).name
    return {'apiVersion': API_VERSION, 'kind': KIND, 'metadata': {'name': name}, 'spec': {'files': files}}


def render_playbooks(dirs: Sequence[str]) -> str:
    """R14: one YAML document per folder, in the order given, a `---` line between two; every folder read and
    checked before anything is returned, so a usage error prints nothing. After a last text that keeps its trailing
    line breaks (a `|+` block), PyYAML ends the stream with YAML's document end marker, `...`."""
    if not dirs:
        raise FolderError('playbook render needs at least one <dir>')
    documents = [manifest(given) for given in dirs]
    text: str = yaml.dump_all(documents, Dumper=_Dumper, sort_keys=False, allow_unicode=True, width=float('inf'))
    return text
