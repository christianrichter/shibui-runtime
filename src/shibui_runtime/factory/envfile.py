"""Reading an env file (`.env.docker`, `docker/.env`): `NAME=value` lines, comments and blank lines, a value quoted or
not. For Claude Code's credential, `CLAUDE_CODE_OAUTH_TOKEN` or `ANTHROPIC_API_KEY`, exactly one of the two, which the
orchestrator and `srt replay` take from `.env.docker` (docs/specs/orchestrator.md R40, clients.md R12) and the worker
from its environment (worker.md R1, R2), and `srt`'s token from `docker/.env` (clients.md D14). Nothing read here is
logged."""

from __future__ import annotations

import re
from collections.abc import Iterable
from collections.abc import Mapping
from pathlib import Path

_LINE = re.compile(r'^\s*(?:export\s+)?([A-Za-z_][A-Za-z0-9_]*)\s*=\s*(.*)$')
_ESCAPES = {'n': '\n', 't': '\t', 'r': '\r', '"': '"', '\\': '\\', '$': '$'}

# Claude Code's credential: a subscription token or an Anthropic API key, exactly one of the two (worker R1, R2;
# orchestrator R40; clients R12)
CLAUDE_CREDENTIALS = ('CLAUDE_CODE_OAUTH_TOKEN', 'ANTHROPIC_API_KEY')


class EnvFileError(Exception):
    """The file can't be read, or a variable it must hold is missing or empty; or the values given to
    `claude_credential` set both of Claude Code's credentials or neither. Names the variables, never a value."""


def _closing(raw: str, quote: str) -> int | None:
    """Where a quoted value ends: its next quote that no backslash escapes (for both kinds)."""
    for i in range(1, len(raw)):
        if raw[i] == quote and raw[i - 1] != '\\':
            return i
    return None


def _value(raw: str) -> str:
    """A value: a quoted value ends at its closing quote, and the rest of its line (a comment) is passed over; single
    quotes literal, double quotes with escapes; an unquoted value up to ` #`."""
    raw = raw.strip()
    end = _closing(raw, raw[0]) if raw[:1] in ('"', "'") else None
    if end is not None and raw[0] == "'":
        return raw[1:end]
    if end is not None:
        return re.sub(r'\\(.)', lambda m: _ESCAPES.get(m.group(1), '\\' + m.group(1)), raw[1:end])
    comment = re.search(r'\s#', raw)
    return (raw[: comment.start()] if comment else raw).strip()


def parse_env(text: str) -> dict[str, str]:
    """Every `NAME=value` line; blank lines and comments are passed over."""
    values = {}
    for line in text.splitlines():
        if not line.strip() or line.lstrip().startswith('#'):
            continue
        match = _LINE.match(line)
        if match:
            values[match.group(1)] = _value(match.group(2))
    return values


def read_env_file(path: Path, required: Iterable[str], optional: Iterable[str] = ()) -> dict[str, str]:
    """The `required` variables, each present and not empty, and those of `optional` that are set; nothing else of the
    file is kept (R40: it is read for these and for nothing else)."""
    try:
        values = parse_env(path.read_text())
    except OSError as e:
        raise EnvFileError(f'the env file {path} cannot be read: {e.strerror or e}') from None
    missing = [name for name in required if not values.get(name)]
    if missing:
        raise EnvFileError(f'the env file {path} has no {", ".join(missing)}')
    wanted = [*required, *optional]
    return {name: values[name] for name in wanted if values.get(name)}


def claude_credential(values: Mapping[str, str], source: str) -> tuple[str, str]:
    """The name and value of the one credential of `CLAUDE_CREDENTIALS` that `values` sets, an empty value counting as
    unset; both or neither raise EnvFileError, naming `source` and both variables, never a value (worker R2,
    orchestrator R40, clients R12)."""
    given = [name for name in CLAUDE_CREDENTIALS if values.get(name)]
    if len(given) != 1:
        which = 'both' if given else 'neither'
        raise EnvFileError(
            f'{source} sets {which} of {" and ".join(CLAUDE_CREDENTIALS)}; it must set exactly one (an empty value '
            'counts as unset)'
        )
    return given[0], values[given[0]]
