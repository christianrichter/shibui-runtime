"""The repos a job can target, their context repos and their MCP servers, from repos.toml (worker R9, R33, R34, D29 to
D31), where a job clones them (D7), git's credential helper (D32), and a repo's forge (playbooks D32). Every component
reads them here: the worker, the API, the orchestrator, the playbooks' render and the Linear adapter."""

from __future__ import annotations

import tomllib
from importlib import resources
from pathlib import Path
from typing import Literal
from urllib.parse import urlsplit

# The host's layout (D7): a session started here can be pulled to the host and opened with `claude -r`.
WORK_ROOT = Path('/home/richter/work/shibui')
WORKSPACE_REPO = 'shibuihq'  # where the shared rules file lives (orchestrator R39)


def load_repos(text: str) -> tuple[dict[str, str], dict[str, tuple[str, ...]], dict[str, tuple[str, ...]]]:
    """R9, R33, R34, D29 to D31: each repo's URL, its context repos and its MCP servers from repos.toml's text, in the
    file's order, `()` for a table without `context` or `mcp_servers`. A context entry that is no repo of the file, or
    that names its own repo, raises ValueError; the rest isn't checked here (an MCP server's name neither: the catalog
    is the image's file, D31): the tests check the file that ships, and a missing or broken one fails at import."""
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


# The repos a job can target, each one's context repos and its MCP servers, loaded from repos.toml (R9, R33, R34, D29 to
# D31); the render reads REPO_MCP_SERVERS (playbooks D43), the worker only the spec's servers (R14)
REPO_URLS, REPO_CONTEXT, REPO_MCP_SERVERS = load_repos(
    resources.files('shibui_runtime.factory').joinpath('repos.toml').read_text()
)

Forge = Literal['github', 'gitlab']
# The forge of a repo, by its URL's host (playbooks D32): a new repo needs only its table in repos.toml.
FORGES: dict[str, Forge] = {'github.com': 'github', 'gitlab.com': 'gitlab'}


class ForgeError(ValueError):
    """A repo outside REPO_URLS, or one whose URL's host is no forge the factory knows (playbooks D32)."""


def forge(repo: str) -> Forge:
    """playbooks D32, R7: `github` or `gitlab`, from the host of the repo's URL in REPO_URLS. An unknown repo or host
    raises ForgeError: there is no default."""
    url = REPO_URLS.get(repo)
    if url is None:
        raise ForgeError(f'unknown repo {repo!r}: the worker knows {", ".join(sorted(REPO_URLS))}')
    host = urlsplit(url).hostname
    found = FORGES.get(host or '')
    if found is None:
        raise ForgeError(f'repo {repo!r} is on {host!r}, which is no forge the factory knows ({", ".join(FORGES)})')
    return found


def credential_helper(username: str, variable: str) -> str:
    """D32, orchestrator D28: a git credential helper that answers git's `get` with `username` and the value of the
    environment variable `variable`. `!` runs it in a shell, so the token is in no config and no command line."""
    return f'!f() {{ echo username={username}; echo "password=${variable}"; }}; f'


def repo_dir(repo: str, work_root: Path = WORK_ROOT) -> Path:
    return work_root / repo
