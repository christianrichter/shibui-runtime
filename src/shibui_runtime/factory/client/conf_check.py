"""`srt conf check <dir>` and `srt conf check --values <file> <dir>` (docs/specs/clients.md R2, R4): a workspace's
files, or the workspace a Helm values file gives the chart (k8s D35), checked as the factory reads them (worker D29 to
D31, D35, R31; playbooks R1, R5), and from M12 a deployment's `Workspace` files in `<dir>/workspaces/` with the
orchestrator's own check (orchestrator R65, clients D23), with which `<dir>`'s three files aren't read without
`--values`. Both run the same checks on the parsed data: the values' `workspace` is checked as the files the chart
renders from it, and `<dir>/playbooks/` holds the playbooks and `<dir>/workspaces/` the `Workspace` files in both. The
three files' checks run R65's code where they check the same thing, with their own texts. Every check runs and each
failure is reported with its file (its path under `<dir>`, or the value's path) and the check; a check whose input
failed to load is skipped. Other files of `<dir>`, and other keys of the values file, are ignored."""

from __future__ import annotations

import json
import tomllib
from pathlib import Path
from typing import Any
from typing import NamedTuple
from urllib.parse import urlsplit

import yaml
from pydantic import ValidationError

from shibui_runtime.factory import contracts as c
from shibui_runtime.factory import workspaces
from shibui_runtime.factory.playbooks import PlaybookError
from shibui_runtime.factory.playbooks import load_playbook

REPOS = 'repos.toml'
CATALOG = 'mcp-servers.json'
RULES = 'workspace.md'
PLAYBOOKS = 'playbooks'
WORKSPACES = 'workspaces'  # clients D23: the deployment's `Workspace` files, `<name>.yaml`
API_VERSION = 'shibui-runtime.crichter.io/v1alpha1'  # a `Workspace` manifest's (operator R37)
# the values the chart renders the three files from (k8s D35)
VALUES_REPOS = 'workspace.repos'
VALUES_CATALOG = 'workspace.mcpServers'
VALUES_RULES = 'workspace.rules'

Servers = dict[Any, tuple[Any, ...]]  # each repo's `mcp_servers`


class Failure(NamedTuple):
    file: str  # its path under the checked directory, or the value's path
    check: str


def check_conf(conf: Path) -> list[Failure]:
    """Every failure of the workspace's directory `conf`: with `workspaces/` its `Workspace` files, and none of the three
    files asked for or read (clients D23); without it the three files; then each of its playbooks, loaded alone."""
    failures: list[Failure] = []
    if (conf / WORKSPACES).is_dir():
        _workspaces(conf, failures)
    else:
        servers = _repos(conf, failures)
        _catalog(conf, servers, failures)
        _rules(conf, failures)
    _playbooks(conf, failures)
    return failures


def check_values(values: Path, conf: Path) -> list[Failure]:
    """Every failure of the values file `values`'s `workspace` (k8s D35), of the `Workspace` files in `conf`'s
    `workspaces/` (clients D23), and of the playbooks in `conf`'s `playbooks/`, each loaded alone: `workspace.repos`
    checked as `repos.toml`'s `repos` table, `workspace.mcpServers` as the catalog's `mcpServers` (`{}` when absent),
    `workspace.rules`, when given, as `workspace.md`'s text, the `Workspace` files as without `--values`, not compared
    with the values' `workspace`, and each folder of `playbooks/` but those playbooks R1 skips with the loader's
    checks; `workspace.playbooks`, which the chart doesn't read (k8s D49), isn't read (clients R2)."""
    shown = str(values)
    try:
        data = yaml.safe_load(values.read_text())
    except (OSError, UnicodeDecodeError) as e:
        return [Failure(shown, f'unreadable: {e}')]
    except yaml.YAMLError as e:  # its message, with the marks, on one line (R2)
        return [Failure(shown, f'not valid YAML: {" ".join(str(e).split())}')]
    workspace = data.get('workspace') if isinstance(data, dict) else None
    if not isinstance(workspace, dict):
        return [Failure('workspace', 'not a mapping')]
    failures: list[Failure] = []
    tables = workspace.get('repos')
    servers = None
    if not isinstance(tables, dict) or not tables:
        failures.append(Failure(VALUES_REPOS, 'not a mapping of at least one repo'))
    else:
        servers = _repos_table(tables, VALUES_REPOS, failures)
    catalog = workspace.get('mcpServers')
    if catalog is None:
        catalog = {}  # the chart renders `{"mcpServers": {}}`
    if not isinstance(catalog, dict):
        failures.append(Failure(VALUES_CATALOG, 'not a mapping'))
    elif servers is not None:
        _servers_named(servers, catalog, VALUES_REPOS, VALUES_CATALOG, failures)
    rules = workspace.get('rules')
    if rules is not None and not isinstance(rules, str):
        failures.append(Failure(VALUES_RULES, 'not a text'))
    elif rules is not None:
        _rules_text(rules, VALUES_RULES, failures)
    if (conf / WORKSPACES).is_dir():
        _workspaces(conf, failures)
    _playbooks(conf, failures)
    return failures


def _repos(conf: Path, failures: list[Failure]) -> Servers | None:
    """repos.toml (worker R9, R33, D29, D30): there, TOML, a `repos` table with at least one repo, then
    `_repos_table`'s checks. Returns each repo's MCP servers, or None when the file didn't pass them."""

    def fail(check: str) -> None:
        failures.append(Failure(REPOS, check))

    try:
        text = (conf / REPOS).read_text()
    except FileNotFoundError:
        fail('missing')
        return None
    except (OSError, UnicodeDecodeError) as e:
        fail(f'unreadable: {e}')
        return None
    try:
        tables = tomllib.loads(text).get('repos')
    except tomllib.TOMLDecodeError as e:
        fail(f'not valid TOML: {e}')
        return None
    if not isinstance(tables, dict) or not tables:
        fail('no `repos` table with at least one repo')
        return None
    return _repos_table(tables, REPOS, failures)


def _repos_table(tables: dict[Any, Any], file: str, failures: list[Failure]) -> Servers | None:
    """A `repos` table of at least one repo, reported under `file`: a `url` for each, and `load_repos`'s checks
    (`_context_and_servers`); then each name one the contracts take and each URL's host a forge (playbooks D32).
    Returns each repo's MCP servers, or None when the table failed before the names."""

    def fail(check: str) -> None:
        failures.append(Failure(file, check))

    without = [
        name for name, table in tables.items() if not isinstance(table, dict) or not isinstance(table.get('url'), str)
    ]
    for name in without:
        fail(f'repo {name!r} has no `url`')
    if without:
        return None
    try:
        servers = _context_and_servers(tables)
    except (ValueError, TypeError) as e:
        fail(str(e))
        return None
    for name, table in tables.items():
        if not workspaces.is_name(str(name)):
            fail(f'repo {name!r} is not a repo name the contracts take ({c.NAME_PATTERN.pattern})')
        if (problem := workspaces.forge_problem(urlsplit(table['url']).hostname)) is not None:
            fail(f'repo {name!r} {problem}')
    return servers


def _context_and_servers(tables: dict[Any, Any]) -> Servers:
    """`repos.load_repos`'s checks on a parsed `repos` table (worker R33, D30), its messages without their file's
    prefix, through R65's code (orchestrator R65): a context entry that names its own repo, or that is no repo of the
    table, raises ValueError (and an entry or a list of the wrong type TypeError, as there). Returns each repo's
    `mcp_servers`, `()` for a table without."""
    contexts = {name: table.get('context', ()) for name, table in tables.items()}
    if (problem := next(workspaces.context_problems(contexts, tables, 'the file'), None)) is not None:
        raise ValueError(problem)
    return {name: tuple(table.get('mcp_servers', ())) for name, table in tables.items()}


def _catalog(conf: Path, servers: Servers | None, failures: list[Failure]) -> None:
    """The MCP catalog (worker D15, D31, R34): when it is there, JSON with an object `mcpServers`; absent only when no
    repo names a server; then `_servers_named`."""
    named = {repo: names for repo, names in (servers or {}).items() if names}
    path = conf / CATALOG
    if not path.exists():
        if named:
            listed = '; '.join(f'{repo}: {", ".join(map(str, names))}' for repo, names in named.items())
            failures.append(Failure(CATALOG, f'missing, while repos.toml names MCP servers ({listed})'))
        return
    try:
        catalog = json.loads(path.read_text())
    except (OSError, ValueError) as e:
        failures.append(Failure(CATALOG, f'not valid JSON: {e}'))
        return
    if not isinstance(catalog, dict) or not isinstance(catalog.get('mcpServers'), dict):
        failures.append(Failure(CATALOG, 'no object `mcpServers`'))
        return
    _servers_named(named, catalog['mcpServers'], REPOS, CATALOG, failures)


def _servers_named(
    servers: Servers, catalog: dict[Any, Any], repos_file: str, catalog_file: str, failures: list[Failure]
) -> None:
    """Every server a repo names is one of the catalog's `mcpServers` (worker D31), reported under `repos_file`."""
    for repo, names in servers.items():
        unknown = [str(n) for n in workspaces.unknown_servers(names, catalog)]
        if unknown:
            check = f'repo {repo!r} names MCP servers that {catalog_file} does not have: {", ".join(unknown)}'
            failures.append(Failure(repos_file, check))


def _rules(conf: Path, failures: list[Failure]) -> None:
    """workspace.md (worker R31, D35): there, then `_rules_text`."""
    try:
        text = (conf / RULES).read_text()
    except FileNotFoundError:
        failures.append(Failure(RULES, 'missing'))
        return
    except (OSError, UnicodeDecodeError) as e:
        failures.append(Failure(RULES, f'unreadable: {e}'))
        return
    _rules_text(text, RULES, failures)


def _rules_text(text: str, file: str, failures: list[Failure]) -> None:
    """The workspace's rules (worker R31, D35), reported under `file`: not empty, then R65's item 8 (orchestrator R65), a
    bullet list without a heading, which the worker writes after the factory's text. One failure per line at most."""
    if not any(line.strip() for line in text.splitlines()):
        failures.append(Failure(file, "empty: the workspace's rules are a bullet list"))
    failures += [Failure(file, problem) for problem in workspaces.rules_problems(text)]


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
    except yaml.YAMLError as e:  # its message, with the marks, on one line (R2)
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
