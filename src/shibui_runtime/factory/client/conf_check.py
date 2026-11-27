"""`srt conf check <dir>` (docs/specs/clients.md R2, R4): a workspace's files checked as the factory reads them
(worker D29 to D31, D35, R31; playbooks R1, R5). Every check runs and each failure is reported with its file, its path
under `<dir>`, and the check; a check whose input failed to load is skipped. Other files of `<dir>` are ignored."""

from __future__ import annotations

import json
import tomllib
from pathlib import Path
from typing import NamedTuple
from urllib.parse import urlsplit

from shibui_runtime.factory import contracts as c
from shibui_runtime.factory import repos
from shibui_runtime.factory.playbooks import PlaybookError
from shibui_runtime.factory.playbooks import load_playbooks

REPOS = 'repos.toml'
CATALOG = 'mcp-servers.json'
RULES = 'workspace.md'
PLAYBOOKS = 'playbooks'


class Failure(NamedTuple):
    file: str  # its path under the checked directory
    check: str


def check_conf(conf: Path, builtin: Path) -> list[Failure]:
    """Every failure of the workspace's directory `conf`, its playbooks loaded beside the built-in ones in `builtin`."""
    failures: list[Failure] = []
    servers = _repos(conf, failures)
    _catalog(conf, servers, failures)
    _rules(conf, failures)
    _playbooks(conf, builtin, failures)
    return failures


def _repos(conf: Path, failures: list[Failure]) -> dict[str, tuple[str, ...]] | None:
    """repos.toml (worker R9, R33, D29, D30): there, TOML, a `repos` table with at least one repo, a `url` for each,
    and `load_repos`'s checks; then each name one the contracts take and each URL's host a forge (playbooks D32).
    Returns each repo's MCP servers, or None when the file didn't load."""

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
    without = [
        name for name, table in tables.items() if not isinstance(table, dict) or not isinstance(table.get('url'), str)
    ]
    for name in without:
        fail(f'repo {name!r} has no `url`')
    if without:
        return None
    try:
        urls, _, servers = repos.load_repos(text)
    except (ValueError, TypeError) as e:
        fail(str(e).removeprefix(f'{REPOS}: '))
        return None
    for name, url in urls.items():
        if not c.NAME_PATTERN.fullmatch(name):
            fail(f'repo {name!r} is not a repo name the contracts take ({c.NAME_PATTERN.pattern})')
        host = urlsplit(url).hostname
        if host not in repos.FORGES:
            fail(f'repo {name!r} is on {host!r}, which is no forge the factory knows ({", ".join(repos.FORGES)})')
    return servers


def _catalog(conf: Path, servers: dict[str, tuple[str, ...]] | None, failures: list[Failure]) -> None:
    """The MCP catalog (worker D15, D31, R34): when it is there, JSON with an object `mcpServers`; absent only when no
    repo names a server; every server a repo names is one of its `mcpServers`, reported under repos.toml."""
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
    for repo, names in named.items():
        unknown = [str(n) for n in names if not isinstance(n, str) or n not in catalog['mcpServers']]
        if unknown:
            failures.append(
                Failure(REPOS, f'repo {repo!r} names MCP servers that {CATALOG} does not have: {", ".join(unknown)}')
            )


def _rules(conf: Path, failures: list[Failure]) -> None:
    """workspace.md (worker R31, D35): a bullet list without a heading, which the worker writes after the factory's
    text: not empty, its first non-blank line a bullet (`- `), every other non-blank line a bullet or a continuation
    (white space first), and no line a heading (`#`). One failure per line at most."""

    def fail(check: str) -> None:
        failures.append(Failure(RULES, check))

    try:
        lines = (conf / RULES).read_text().splitlines()
    except FileNotFoundError:
        fail('missing')
        return
    except (OSError, UnicodeDecodeError) as e:
        fail(f'unreadable: {e}')
        return
    filled = [(n, line) for n, line in enumerate(lines, 1) if line.strip()]
    if not filled:
        fail("empty: the workspace's rules are a bullet list")
    for i, (n, line) in enumerate(filled):
        if line.startswith('#'):
            fail(f'line {n} is a heading: the rules are a bullet list without one')
        elif i == 0 and not line.startswith('- '):
            fail(f'line {n}, the first, is not a bullet (`- `)')
        elif not line.startswith('- ') and not line[0].isspace():
            fail(f'line {n} is neither a bullet (`- `) nor a continuation (white space first)')


def _playbooks(conf: Path, builtin: Path, failures: list[Failure]) -> None:
    """The workspace's own playbooks (playbooks R1, R5), when `playbooks/` is there: each folder loaded beside the
    built-in ones, as the start loads them, so it passes R5's checks and has no built-in playbook's name. One failure
    per folder, the loader's first."""
    root = conf / PLAYBOOKS
    if not root.is_dir():
        return
    for folder in sorted(p for p in root.iterdir() if p.is_dir() and not p.name.startswith(('.', '_'))):
        try:
            load_playbooks(builtin, [folder.name], workspace=root)
        except PlaybookError as e:
            where = e.path.relative_to(conf).as_posix() if e.path.is_relative_to(conf) else str(e.path)
            failures.append(Failure(where, e.check))
