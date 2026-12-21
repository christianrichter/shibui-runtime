"""The repos a job can target, their context repos and their MCP servers, from the conf directory's repos.toml, loaded
on first use (worker R9, R33, R34, D29 to D31), where a job clones them (D7), git's credential helper (D32), and a
repo's forge (playbooks D32). Every component that reads them reads them here: the worker, for a job whose spec has no
`workspace` (R43, D54), and the API, the orchestrator and the playbooks' render, for a repo no `Workspace` has
(orchestrator D60); the Linear adapter asks the API's `GET /repos` (linear D33)."""

from __future__ import annotations

import functools
import os
import tomllib
from pathlib import Path
from typing import TYPE_CHECKING
from typing import Literal
from urllib.parse import urlsplit

# The factory's own root for a job's repos, not the host's (D7).
WORK_ROOT = Path('/home/factory/work')

# The workspace's files (D29, R14, R31): repos.toml, the MCP catalog and the workspace's rules, which a deployment
# mounts here (k8s D34; the image holds none, worker R23), and on the host its own playbooks (playbooks R1), which only
# `srt replay` reads from here. The tests set FACTORY_CONF_DIR for their fixture (tests/__init__.py), and `srt replay`
# reads it on the host (clients R12): the image, k8s and the env files don't set it.
DEFAULT_CONF_DIR = Path('/opt/factory/conf')
CONF_DIR = Path(os.environ.get('FACTORY_CONF_DIR', str(DEFAULT_CONF_DIR)))


def missing_workspace_file(path: Path | None = None) -> str | None:
    """D29: None when the workspace's file `path` is there (default CONF_DIR's repos.toml, read when called), else the
    one line that names it and FACTORY_CONF_DIR: the API and the orchestrator stop at start with it (their
    `__main__.py`), and a worker's job without the spec's `workspace` fails its setup with it (repos.toml,
    workspace.md, the MCP catalog; R43)."""
    path = CONF_DIR / 'repos.toml' if path is None else path
    if path.is_file():
        return None
    return f"{path} is missing: FACTORY_CONF_DIR names the workspace's directory (default {DEFAULT_CONF_DIR})"


def load_repos(text: str) -> tuple[dict[str, str], dict[str, tuple[str, ...]], dict[str, tuple[str, ...]]]:
    """R9, R33, R34, D29 to D31: each repo's URL, its context repos and its MCP servers from repos.toml's text, in the
    file's order, `()` for a table without `context` or `mcp_servers`. A context entry that is no repo of the file, or
    that names its own repo, raises ValueError; the rest isn't checked here (an MCP server's name neither: the catalog
    is the conf directory's other file, D31): `srt conf check` checks a workspace's files (clients R2), and a missing or
    broken one fails at first use."""
    tables = tomllib.loads(text)['repos']
    for name, table in tables.items():
        for entry in table.get('context', ()):
            if entry == name:
                raise ValueError(f'repos.toml: repo {name!r} names itself as a context repo')
            if entry not in tables:
                raise ValueError(
                    f'repos.toml: repo {name!r} names the context repo {entry!r}, which is no repo of the file'
                )
    urls = {name: table['url'] for name, table in tables.items()}
    context = {name: tuple(table.get('context', ())) for name, table in tables.items()}
    mcp_servers = {name: tuple(table.get('mcp_servers', ())) for name, table in tables.items()}
    return urls, context, mcp_servers


@functools.cache
def repo_maps() -> tuple[dict[str, str], dict[str, tuple[str, ...]], dict[str, tuple[str, ...]]]:
    """D29: CONF_DIR's repos.toml through `load_repos`, read once, on first use: a module that imports a name below
    loads it at its own import (the API), the orchestrator at its first use (a task's repo check, a render), the worker
    in the setup of a job without the spec's `workspace` (R43), and `srt` and the Linear adapter never."""
    return load_repos((CONF_DIR / 'repos.toml').read_text())


# The repos a job can target, each one's context repos and its MCP servers, from repo_maps (R9, R33, R34, D29 to D31);
# the render reads REPO_MCP_SERVERS (playbooks D43), the worker only the spec's servers (R14). Each name is the cached
# dict itself, so a change to it (a test's `monkeypatch.setitem`) is what every reader sees.
if TYPE_CHECKING:
    REPO_URLS: dict[str, str]
    REPO_CONTEXT: dict[str, tuple[str, ...]]
    REPO_MCP_SERVERS: dict[str, tuple[str, ...]]

_MAPS = ('REPO_URLS', 'REPO_CONTEXT', 'REPO_MCP_SERVERS')


def __getattr__(name: str) -> object:
    """D29: REPO_URLS, REPO_CONTEXT and REPO_MCP_SERVERS, served from repo_maps when first asked for (PEP 562)."""
    if name in _MAPS:
        return repo_maps()[_MAPS.index(name)]
    raise AttributeError(f'module {__name__!r} has no attribute {name!r}')


Forge = Literal['github', 'gitlab']
# The forge of a repo, by its URL's host (playbooks D32): a new repo needs only its table in repos.toml.
FORGES: dict[str, Forge] = {'github.com': 'github', 'gitlab.com': 'gitlab'}


class ForgeError(ValueError):
    """A repo outside REPO_URLS, or one whose URL's host is no forge the factory knows (playbooks D32)."""


def forge(repo: str, url: str | None = None) -> Forge:
    """playbooks D32, R7: `github` or `gitlab`, from the host of the repo's URL: `url`, its URL in its workspace
    (playbooks D65), or else its URL in REPO_URLS. An unknown repo or host raises ForgeError: there is no default."""
    if url is None:
        urls = repo_maps()[0]
        url = urls.get(repo)
        if url is None:
            raise ForgeError(f'unknown repo {repo!r}: the worker knows {", ".join(sorted(urls))}')
    host = urlsplit(url).hostname
    found = FORGES.get(host or '')
    if found is None:
        raise ForgeError(f'repo {repo!r} is on {host!r}, which is no forge the factory knows ({", ".join(FORGES)})')
    return found


def credential_helper(username: str, variable: str) -> str:
    """D32: a git credential helper that answers git's `get` with `username` and the value of the environment
    variable `variable`. `!` runs it in a shell, so the token is in no config and no command line."""
    return f'!f() {{ echo username={username}; echo "password=${variable}"; }}; f'


def repo_dir(repo: str, work_root: Path = WORK_ROOT) -> Path:
    return work_root / repo
