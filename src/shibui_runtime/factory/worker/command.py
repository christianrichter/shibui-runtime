"""The `claude -p` command line of a job (worker R14) and its MCP selection (D15), from the catalog or from the spec's
`workspace` (R43)."""

from __future__ import annotations

import json
from collections.abc import Mapping
from collections.abc import Sequence
from pathlib import Path
from typing import Any
from uuid import UUID

from shibui_runtime.factory.contracts import ClaudeJob
from shibui_runtime.factory.repos import CONF_DIR
from shibui_runtime.factory.repos import missing_workspace_file
from shibui_runtime.factory.worker.repo import SetupError

# The catalog of MCP servers a job may name, the conf directory's file (D15, D29, D31), for a job without the spec's
# `workspace`, whose entries it carries (R43).
MCP_CATALOG = CONF_DIR / 'mcp-servers.json'


def flag_settings(job: ClaudeJob, context_dirs: Sequence[Path] = ()) -> str:
    """The `--settings` value (R14): no hooks, and the job's effort as CLAUDE_CODE_EFFORT_LEVEL (D16).
    `disableAllHooks` keeps the repo's hooks from running, SessionEnd included, while its CLAUDE.md still loads: the
    flag settings win over the project's (D14; O7, checked by I8 and I9 on 2.1.316). The image's settings set
    CLAUDE_CODE_EFFORT_LEVEL to max, and it outranks `--effort` and the process's environment; the flag settings'
    `env` outranks theirs (2.1.316, checked in the MR's review, Nov 2 2026). With context repos (R33, D30), their
    directories as `additionalDirectories`, which grants reading them and loads none of their configuration, and a
    deny rule against edits under each (`//` makes the path absolute)."""
    settings: dict[str, Any] = {'disableAllHooks': True}
    if job.effort:
        settings['env'] = {'CLAUDE_CODE_EFFORT_LEVEL': job.effort}
    if context_dirs:
        settings['permissions'] = {
            'additionalDirectories': [str(d) for d in context_dirs],
            'deny': [f'Edit(/{d}/**)' for d in context_dirs],
        }
    return json.dumps(settings)


def expected_session_id(job: ClaudeJob) -> UUID | None:
    """The session ID the init event must carry (R17); None for a fork without a given ID."""
    if job.session.mode == 'resume':
        return job.session.source_session_id
    return job.session.session_id


def select_mcp_servers(names: tuple[str, ...], catalog_path: Path = MCP_CATALOG) -> dict[str, Any]:
    """The `--mcp-config` content with exactly the named servers; a missing catalog (D29's line), an unreadable one or a
    name the catalog lacks is a setup failure."""
    if (missing := missing_workspace_file(catalog_path)) is not None:
        raise SetupError(missing)
    try:
        catalog = json.loads(catalog_path.read_text())['mcpServers']
    except (OSError, ValueError, KeyError) as e:
        raise SetupError(f'the MCP catalog {catalog_path} is unreadable: {e}') from e
    return pick_servers(names, catalog, 'the catalog')


def pick_servers(names: Sequence[str], catalog: Mapping[str, Any], source: str) -> dict[str, Any]:
    """R14: the `--mcp-config` content, each named server's entry in `catalog` as it is, in the names' order (D31: a
    `${NAME}` in it is Claude Code's to fill in); a name `catalog`, the file's or the spec's `workspace`'s `mcp_servers`
    (R43), lacks is a setup failure naming it and `source`."""
    unknown = [name for name in names if name not in catalog]
    if unknown:
        raise SetupError(f'MCP servers not in {source}: {", ".join(unknown)}')
    return {'mcpServers': {name: catalog[name] for name in names}}


def build_command(
    job: ClaudeJob, *, mcp_config: Path | None, claude_bin: str = 'claude', context_dirs: Sequence[Path] = ()
) -> list[str]:
    """R14. The prompt is never an argument: it goes on stdin, since an option that takes a list swallows it. The
    context repos (R33) reach Claude Code only through the flag settings, never `--add-dir` (D30)."""
    cmd = [
        claude_bin,
        '-p',
        '--output-format',
        'stream-json',
        '--verbose',
        '--include-partial-messages',
        '--json-schema',
        json.dumps(job.result_schema, separators=(',', ':')),
        '--permission-mode',
        job.tools.permission_mode,
        '--strict-mcp-config',
        '--settings',
        flag_settings(job, context_dirs),
    ]
    session = job.session
    if session.mode == 'new':
        cmd += ['--session-id', str(session.session_id)]
    elif session.mode == 'resume':
        cmd += ['--resume', str(session.source_session_id)]
    else:
        cmd += ['--resume', str(session.source_session_id), '--fork-session']
        if session.session_id is not None:
            cmd += ['--session-id', str(session.session_id)]
    if job.tools.allowed_tools:
        cmd += ['--allowedTools', *job.tools.allowed_tools]
    if job.tools.disallowed_tools:
        cmd += ['--disallowedTools', *job.tools.disallowed_tools]
    if job.limits.max_turns is not None:
        cmd += ['--max-turns', str(job.limits.max_turns)]
    if job.limits.max_budget_usd is not None:
        cmd += ['--max-budget-usd', str(job.limits.max_budget_usd)]
    if job.model:
        cmd += ['--model', job.model]
    if job.effort:
        cmd += ['--effort', job.effort]
    if mcp_config is not None:
        cmd += ['--mcp-config', str(mcp_config)]
    return cmd
