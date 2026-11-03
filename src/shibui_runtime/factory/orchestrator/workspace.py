"""The workspace pin (docs/specs/orchestrator.md D20, R39): shibuihq's `master`, resolved with `git ls-remote` against
the worker's repo map's URL, with `GITHUB_TOKEN` as the credential. The token reaches git through a credential helper
that reads it from git's environment, so it is in no command line, and it is redacted from every error (R40: the
command gets `HOME`, `PATH` and the token, nothing else)."""

from __future__ import annotations

import re
from collections.abc import Awaitable
from collections.abc import Mapping
from collections.abc import Sequence
from pathlib import Path
from typing import Protocol

from shibui_runtime.factory.worker.config import redact
from shibui_runtime.factory.worker.repo import REPO_URLS
from shibui_runtime.factory.worker.repo import WORKSPACE_REPO
from shibui_runtime.factory.worker.repo import CmdResult

PIN_TIMEOUT_S = 30.0  # R39
BRANCH = 'refs/heads/master'
TOKEN_VARIABLE = 'GITHUB_TOKEN'  # noqa: S105 (a variable's name)
# `!` runs the helper in a shell; it answers git's `get` with the token from the environment. The empty helper first
# drops any helper a git config of HOME would add.
CREDENTIAL_HELPER = f'!f() {{ echo username=x-access-token; echo "password=${TOKEN_VARIABLE}"; }}; f'
_LINE = re.compile(rf'^([0-9a-f]{{40}})\t{re.escape(BRANCH)}$', re.MULTILINE)
TAIL = 500


class Runner(Protocol):
    def __call__(
        self,
        args: Sequence[str],
        *,
        cwd: Path | None = None,
        env: Mapping[str, str] | None = None,
        timeout_s: float = ...,
    ) -> Awaitable[CmdResult]: ...


class PinError(Exception):
    """The pin failed; the message holds no token (R39)."""


def ls_remote_command(url: str = REPO_URLS[WORKSPACE_REPO]) -> list[str]:
    return ['git', '-c', 'credential.helper=', '-c', f'credential.helper={CREDENTIAL_HELPER}', 'ls-remote', url, BRANCH]


async def pin_master(run: Runner, token: str, home: str, path: str, timeout_s: float = PIN_TIMEOUT_S) -> str:
    """R39: the commit shibuihq's `master` points to, within `timeout_s`."""
    args = ls_remote_command()
    env = {'HOME': home, 'PATH': path, TOKEN_VARIABLE: token}
    try:
        result = await run(args, env=env, timeout_s=timeout_s)
    except Exception as e:  # the pin's failure is a question, whatever it was
        raise PinError(redact(f'git ls-remote failed: {e!r}', (token,))) from None
    if result.returncode != 0:
        output = redact((result.stderr or result.stdout).strip(), (token,))
        raise PinError(f'git ls-remote {args[-2]} {BRANCH} exited {result.returncode}: {output[-TAIL:]}')
    match = _LINE.search(result.stdout)
    if match is None:
        raise PinError(f'git ls-remote {args[-2]} gave no commit for {BRANCH}')
    return match.group(1)
