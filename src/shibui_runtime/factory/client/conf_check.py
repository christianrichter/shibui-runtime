"""`srt conf check <dir>` (docs/specs/clients.md R2, R4): a deployment's workspace directory, its `Workspace` files in
`<dir>/workspaces/` checked with the orchestrator's own check (orchestrator R65, clients D23) and its playbooks in
`<dir>/playbooks/` as the factory loads them (playbooks R1, R5). Every check runs and each failure is reported with its
file, its path under `<dir>`, and the check. Other files of `<dir>` are ignored, a `<dir>` without `workspaces/` among
them: its playbooks alone are checked."""

from __future__ import annotations

from pathlib import Path
from typing import NamedTuple

import yaml
from pydantic import ValidationError

from shibui_runtime.factory import contracts as c
from shibui_runtime.factory import workspaces
from shibui_runtime.factory.playbooks import PlaybookError
from shibui_runtime.factory.playbooks import load_playbook

PLAYBOOKS = 'playbooks'
WORKSPACES = 'workspaces'  # clients D23: the deployment's `Workspace` files, `<name>.yaml`
API_VERSION = 'shibui-runtime.crichter.io/v1alpha1'  # a `Workspace` manifest's (operator R37)


class Failure(NamedTuple):
    file: str  # its path under the checked directory
    check: str


def check_conf(conf: Path) -> list[Failure]:
    """Every failure of the workspace's directory `conf`: its `Workspace` files when it has `workspaces/` (clients D23),
    then each of its playbooks, loaded alone."""
    failures: list[Failure] = []
    if (conf / WORKSPACES).is_dir():
        _workspaces(conf, failures)
    _playbooks(conf, failures)
    return failures


def _workspaces(conf: Path, failures: list[Failure]) -> None:
    """clients D23, R2: each entry of `conf`'s `workspaces/` whose name ends in `.yaml`, in the order of the names, a
    `Workspace` manifest (`_manifest`), and R65's check of its name and spec (orchestrator R65) with every failure, its
    item 9 against the targets of the manifests before it, whether or not they passed, each with its manifest's name.
    Each failure is reported as `workspaces/<file>`; other files are ignored."""
    others: list[workspaces.Target] = []
    for path in sorted((p for p in (conf / WORKSPACES).iterdir() if p.name.endswith('.yaml')), key=lambda p: p.name):
        file = f'{WORKSPACES}/{path.name}'
        found = _manifest(path)
        if isinstance(found, str):
            failures.append(Failure(file, found))
            continue
        name, spec = found
        failures += [Failure(file, check) for check in workspaces.check(name, spec, others)]
        others += [workspaces.Target(name, repo) for repo in spec.repos]


def _manifest(path: Path) -> tuple[str, c.WorkspaceSpec] | str:
    """clients R2: the file's one YAML document, a `Workspace` manifest: a mapping with R2's `apiVersion` and `kind`, a
    `metadata.name` that is a text and a `spec` that validates as the contracts' `WorkspaceSpec`; its name and spec, or
    the one failure's text, on one line."""
    try:
        documents = list(yaml.safe_load_all(path.read_text()))
    except (OSError, UnicodeDecodeError) as e:
        return f'unreadable: {e}'
    except yaml.MarkedYAMLError as e:  # R2: the problem and its place, never the source line PyYAML's text quotes
        problem = ' '.join((e.problem or '').split())
        mark = e.problem_mark
        return f'not valid YAML: {problem}' + (f', line {mark.line + 1}, column {mark.column + 1}' if mark else '')
    except yaml.YAMLError as e:  # a reader's error, whose text quotes no line: on one line (R2)
        return f'not valid YAML: {" ".join(str(e).split())}'
    if len(documents) != 1:
        return f'not one YAML document: it holds {len(documents)}'
    [data] = documents
    if not isinstance(data, dict):
        return 'not a mapping'
    if data.get('apiVersion') != API_VERSION:
        return f'`apiVersion` is not {API_VERSION}'
    if data.get('kind') != 'Workspace':
        return '`kind` is not Workspace'
    metadata = data.get('metadata')
    name = metadata.get('name') if isinstance(metadata, dict) else None
    if not isinstance(name, str):
        return '`metadata.name` is not a text'
    try:
        spec = c.WorkspaceSpec.model_validate(data.get('spec'))
    except ValidationError as e:  # each error's dotted place and its message, without pydantic's URLs
        errors = '; '.join(f'{".".join(map(str, err["loc"])) or "(spec)"}: {err["msg"]}' for err in e.errors())
        return f'`spec` is not a WorkspaceSpec: {" ".join(errors.split())}'
    return name, spec


def _playbooks(conf: Path, failures: list[Failure]) -> None:
    """The workspace's own playbooks (playbooks R1, R5), the folders of `conf`'s `playbooks/` when it is there, but
    those playbooks R1 skips: each loaded alone, so it passes R5's checks. One failure per folder, the loader's
    first."""
    root = conf / PLAYBOOKS
    if not root.is_dir():
        return
    folders = sorted(p for p in root.iterdir() if p.is_dir() and not p.name.startswith(('.', '_')))
    for folder in folders:
        try:
            load_playbook(folder)
        except PlaybookError as e:
            where = e.path.relative_to(conf).as_posix() if e.path.is_relative_to(conf) else str(e.path)
            failures.append(Failure(where, e.check))
