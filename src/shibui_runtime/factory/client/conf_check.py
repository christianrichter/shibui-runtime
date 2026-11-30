"""`srt conf check <dir>` and `srt conf check --values <file> <dir>` (docs/specs/clients.md R2, R4): a workspace's
files, or the workspace a Helm values file gives the chart (k8s D35), checked as the factory reads them (worker D29 to
D31, D35, R31; playbooks R1, R5). Both run the same checks on the parsed data: the values' `workspace` is checked as
the files the chart renders from it, and `<dir>/playbooks/` holds the playbooks in both. Every check runs and each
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

from shibui_runtime.factory import contracts as c
from shibui_runtime.factory import repos
from shibui_runtime.factory.playbooks import PlaybookError
from shibui_runtime.factory.playbooks import load_playbooks

REPOS = 'repos.toml'
CATALOG = 'mcp-servers.json'
RULES = 'workspace.md'
PLAYBOOKS = 'playbooks'
# the values the chart renders the three files from, and the playbooks' ConfigMaps' names (k8s D35)
VALUES_REPOS = 'workspace.repos'
VALUES_CATALOG = 'workspace.mcpServers'
VALUES_RULES = 'workspace.rules'
VALUES_PLAYBOOKS = 'workspace.playbooks'

Servers = dict[Any, tuple[Any, ...]]  # each repo's `mcp_servers`


class Failure(NamedTuple):
    file: str  # its path under the checked directory, or the value's path
    check: str


def check_conf(conf: Path, builtin: Path) -> list[Failure]:
    """Every failure of the workspace's directory `conf`, its playbooks loaded beside the built-in ones in `builtin`."""
    failures: list[Failure] = []
    servers = _repos(conf, failures)
    _catalog(conf, servers, failures)
    _rules(conf, failures)
    _playbooks(conf, builtin, _folders(conf), failures)
    return failures


def check_values(values: Path, conf: Path, builtin: Path) -> list[Failure]:
    """Every failure of the values file `values`'s `workspace` (k8s D35), and of the playbooks in `conf`'s `playbooks/`,
    loaded beside the built-in ones in `builtin`: `workspace.repos` checked as `repos.toml`'s `repos` table,
    `workspace.mcpServers` as the catalog's `mcpServers` (`{}` when absent), `workspace.rules`, when given, as
    `workspace.md`'s text, and `workspace.playbooks` naming exactly the folders of `playbooks/` (clients R2)."""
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
    folders = _folders(conf)
    named = workspace.get('playbooks')
    if named is None:
        named = []
    if not isinstance(named, list) or not all(isinstance(name, str) for name in named):
        failures.append(Failure(VALUES_PLAYBOOKS, 'not a list of names'))
    else:
        failures += [
            Failure(VALUES_PLAYBOOKS, f'{name!r} has no folder in {PLAYBOOKS}/')
            for name in named
            if name not in folders
        ]
        failures += [
            Failure(f'{PLAYBOOKS}/{folder}', f'a playbook that {VALUES_PLAYBOOKS} does not name')
            for folder in folders
            if folder not in named
        ]
    _playbooks(conf, builtin, folders, failures)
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
        if not c.NAME_PATTERN.fullmatch(str(name)):
            fail(f'repo {name!r} is not a repo name the contracts take ({c.NAME_PATTERN.pattern})')
        host = urlsplit(table['url']).hostname
        if host not in repos.FORGES:
            fail(f'repo {name!r} is on {host!r}, which is no forge the factory knows ({", ".join(repos.FORGES)})')
    return servers


def _context_and_servers(tables: dict[Any, Any]) -> Servers:
    """`repos.load_repos`'s checks on a parsed `repos` table (worker R33, D30), its messages without their file's
    prefix: a context entry that names its own repo, or that is no repo of the table, raises ValueError (and an entry
    or a list of the wrong type TypeError, as there). Returns each repo's `mcp_servers`, `()` for a table without."""
    for name, table in tables.items():
        for entry in table.get('context', ()):
            if entry == name:
                raise ValueError(f'repo {name!r} names itself as a context repo')
            if entry not in tables:
                raise ValueError(f'repo {name!r} names the context repo {entry!r}, which is no repo of the file')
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
        unknown = [str(n) for n in names if not isinstance(n, str) or n not in catalog]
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
    """The workspace's rules (worker R31, D35), reported under `file`: a bullet list without a heading, which the worker
    writes after the factory's text: not empty, its first non-blank line a bullet (`- `), every other non-blank line a
    bullet or a continuation (white space first), and no line a heading (`#`). One failure per line at most."""

    def fail(check: str) -> None:
        failures.append(Failure(file, check))

    filled = [(n, line) for n, line in enumerate(text.splitlines(), 1) if line.strip()]
    if not filled:
        fail("empty: the workspace's rules are a bullet list")
    for i, (n, line) in enumerate(filled):
        if line.startswith('#'):
            fail(f'line {n} is a heading: the rules are a bullet list without one')
        elif i == 0 and not line.startswith('- '):
            fail(f'line {n}, the first, is not a bullet (`- `)')
        elif not line.startswith('- ') and not line[0].isspace():
            fail(f'line {n} is neither a bullet (`- `) nor a continuation (white space first)')


def _folders(conf: Path) -> list[str]:
    """The folders of `conf`'s `playbooks/`, when it is there, but those whose name starts with a dot or an underscore
    (playbooks R1)."""
    root = conf / PLAYBOOKS
    if not root.is_dir():
        return []
    return sorted(p.name for p in root.iterdir() if p.is_dir() and not p.name.startswith(('.', '_')))


def _playbooks(conf: Path, builtin: Path, folders: list[str], failures: list[Failure]) -> None:
    """The workspace's own playbooks (playbooks R1, R5), the `folders` of `conf`'s `playbooks/`: each loaded beside
    the built-in ones, as the start loads them, so it passes R5's checks and has no built-in playbook's name. One
    failure per folder, the loader's first."""
    root = conf / PLAYBOOKS
    for folder in folders:
        try:
            load_playbooks(builtin, [folder], workspace=root)
        except PlaybookError as e:
            where = e.path.relative_to(conf).as_posix() if e.path.is_relative_to(conf) else str(e.path)
            failures.append(Failure(where, e.check))
