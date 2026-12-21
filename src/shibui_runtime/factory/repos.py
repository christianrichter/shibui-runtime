"""A repo's forge, from its URL in its workspace (playbooks D32, D65), where a job clones it (worker D7), and git's
credential helper (worker D32). The repos a job can target are its workspace's targets (operator R37; orchestrator
D56), which the orchestrator, the API and the playbooks' render read from the workspaces, and the worker from the job's
spec (worker R43, D54)."""

from __future__ import annotations

from pathlib import Path
from typing import Literal
from urllib.parse import urlsplit

# The factory's own root for a job's repos, not the host's (D7).
WORK_ROOT = Path('/home/factory/work')


Forge = Literal['github', 'gitlab']
# The forge of a repo, by its URL's host (playbooks D32): a new repo needs only its entry in its workspace.
FORGES: dict[str, Forge] = {'github.com': 'github', 'gitlab.com': 'gitlab'}


class ForgeError(ValueError):
    """A repo whose URL's host is no forge the factory knows (playbooks D32)."""


def forge(repo: str, url: str) -> Forge:
    """playbooks D32, R7: `github` or `gitlab`, from the host of `url`, the repo's URL in its workspace (playbooks
    D65). An unknown host raises ForgeError: there is no default."""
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
