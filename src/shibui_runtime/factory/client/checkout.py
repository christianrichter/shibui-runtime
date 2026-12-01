"""`srt`'s checkout, the API's token and `srt session pull`'s settings (docs/specs/clients.md R1, R2, R12, R13, D2,
D14).

`srt` is installed editable from a checkout of runtime (clients R1), so the package's own path is the checkout's:
`srt replay` reads its playbooks, `docker/claude.json` and `.env.docker` there (R12), and every command that calls the
API reads the API's token from its `docker/.env` (D14), the file the token is made in (RUNTIME.md), when
`FACTORY_API_TOKEN` isn't set. Nothing has to export it. The token is never printed or logged, and no message here
holds it; the client doesn't check its length, which is the API's check (api R24). `srt session pull` finds its two
settings, `FACTORY_WORK_ROOT` and `FACTORY_AWS_PROFILE`, the same way (R2, D2, D14).
"""

from __future__ import annotations

import os
from collections.abc import Mapping
from pathlib import Path

from shibui_runtime.factory.envfile import parse_env

CHECKOUT = Path(__file__).resolve().parents[4]  # src/shibui_runtime/factory/client/checkout.py: `srt`'s checkout (R1)
TOKEN_VARIABLE = 'FACTORY_API_TOKEN'  # noqa: S105 (its name; api R24)
NO_TOKEN = 'FACTORY_API_TOKEN is neither set nor in docker/.env'  # noqa: S105 (a message; clients R13)
WORK_ROOT_VARIABLE = 'FACTORY_WORK_ROOT'  # R2: the directory that holds the host's checkouts
AWS_PROFILE_VARIABLE = 'FACTORY_AWS_PROFILE'  # R2, D2: `session pull`'s AWS profile


class NoTokenError(Exception):
    """clients R13: neither the variable nor the checkout's `docker/.env` gives the token (a usage error, exit 2)."""

    def __init__(self) -> None:
        super().__init__(NO_TOKEN)


def setting(name: str, env: Mapping[str, str] | None = None, checkout: Path | None = None) -> str | None:
    """clients D14: the variable `name` from the environment (`env`, default the process's) when it is set and not
    empty; otherwise its line in the checkout's `docker/.env`, read as an env file (`envfile.parse_env`). A missing or
    unreadable file, no line or an empty value give None."""
    environ = os.environ if env is None else env
    if environ.get(name):
        return environ[name]
    path = (CHECKOUT if checkout is None else checkout) / 'docker' / '.env'
    try:
        values = parse_env(path.read_text())
    except (OSError, UnicodeDecodeError):
        return None
    return values.get(name) or None


def api_token(env: Mapping[str, str] | None = None, checkout: Path | None = None) -> str:
    """clients D14: FACTORY_API_TOKEN as `setting` finds it; without it, NoTokenError. Looked up once per run, by the
    caller."""
    token = setting(TOKEN_VARIABLE, env, checkout)
    if token is None:
        raise NoTokenError()
    return token
