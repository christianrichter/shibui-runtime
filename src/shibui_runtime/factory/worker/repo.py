"""The job's repo: git's credential helpers and identity (R4, D32, D40), the clone at the job's ref without the repo's
Claude Code configuration (R9, R35, D37, D38) and its `local_state/` (R9, D24), the context repos' clones (R33) and the
workspace file with the workspace's rules (R10, R31, D35). The repo map, the conf directory, the clone paths and the
forge are the factory's `repos.py`; for a job whose spec has `workspace`, the URLs and the rules are the field's, and
no conf file is read (R43, D54)."""

from __future__ import annotations

import logging
import shutil
from collections.abc import Mapping
from collections.abc import Sequence
from pathlib import Path
from uuid import UUID

from shibui_runtime.factory import repos
from shibui_runtime.factory.proc import CmdResult
from shibui_runtime.factory.proc import Runner
from shibui_runtime.factory.redact import Redactor
from shibui_runtime.factory.repos import CONF_DIR
from shibui_runtime.factory.repos import WORK_ROOT
from shibui_runtime.factory.repos import credential_helper
from shibui_runtime.factory.repos import repo_dir
from shibui_runtime.factory.worker.config import Config

log = logging.getLogger(__name__)

# The image's factory workspace file (R23, R31): what holds for every job, written above the repo
WORKSPACE_FILE = Path('/opt/factory/workspace.md')
# The workspace's rules, conf's file (R31, D35), which follow the factory's text, for a job without the spec's
# `workspace` (R43)
WORKSPACE_RULES = CONF_DIR / 'workspace.md'
OUTPUT_TAIL = 2000

# What Claude Code loads from every directory above its working directory (Claude Code 2.1.316, checked Nov 2 2026);
# none of them may exist above the repo (R10).
MEMORY_FILES = ('CLAUDE.md', 'CLAUDE.local.md', '.claude/CLAUDE.md')
RULES_DIR = '.claude/rules'
# The clone's scratch directory, which every target repo's .gitignore ignores (R9, D24; playbooks D47)
LOCAL_STATE = 'local_state'
# A context repo's push URL (R33, D30): a path under /dev/null can never exist, so a push fails at once and locally.
NO_PUSH_URL = '/dev/null/context-repo-read-only'
# The job's clone's non-cone sparse-checkout patterns (R35, D37, D38), their one home, in this order: every file; then
# the root .mcp.json and every .claude, a folder or a symlink, at any depth, left out; then each .claude/ folder's
# rules/ and CLAUDE.md added back; then every .claude/ folder's rules/ and CLAUDE.md nested below a .claude/<folder>/
# left out again
SPARSE_PATTERNS = (
    '/*',
    '!/.mcp.json',
    '!**/.claude',
    '**/.claude/rules',
    '**/.claude/CLAUDE.md',
    '!**/.claude/*/**/.claude/rules',
    '!**/.claude/*/**/.claude/CLAUDE.md',
)


class SetupError(Exception):
    """The repo or the environment couldn't be prepared: `failed` with reason `setup`."""


def describe_failure(args: Sequence[str], result: CmdResult, redactor: Redactor) -> str:
    """The command and the end of its output, the secrets redacted before the cut (R19)."""
    output = redactor.text((result.stderr or result.stdout).strip())
    return f'`{" ".join(args)}` exited {result.returncode}: {output[-OUTPUT_TAIL:]}'


# R4, D32: the global config's first entries, in this order, before the configuration's identity (D40). The empty
# helper first: it clears every helper read before it, and would clear the per-forge helpers too if it came after them.
# No key or value holds a token.
GIT_SETTINGS = (
    ('credential.helper', ''),
    ('credential.https://github.com.helper', credential_helper('x-access-token', 'GITHUB_TOKEN')),
    ('credential.https://gitlab.com.helper', credential_helper('oauth2', 'GITLAB_TOKEN')),
    ('url.https://github.com/.insteadOf', 'git@github.com:'),
)


async def configure_git(run: Runner, config: Config) -> None:
    """R4, D32, D40: the credential helpers, the `git@github.com:` rewrite and the configuration's identity in the
    container's global git config, never in a repo's .git/config; `--replace-all`, so a second run leaves one value of
    each. A failure's output is redacted (R19)."""
    identity = (('user.name', config.git_name), ('user.email', config.git_email))
    for key, value in (*GIT_SETTINGS, *identity):
        args = ['git', 'config', '--global', '--replace-all', key, value]
        result = await run(args)
        if result.returncode != 0:
            raise SetupError(describe_failure(args, result, config.redactor))


def check_no_workspace_rules(path: Path, allowed: Path | None = None) -> None:
    """R10, D12: no ancestor of the repo directory holds a file Claude Code would load from there, but the factory's
    workspace file (`allowed`, R31), so a job loads its repo's CLAUDE.md and that file, nothing else."""
    for parent in path.parents:
        found = [parent / name for name in MEMORY_FILES if (parent / name).exists()]
        rules = parent / RULES_DIR
        if rules.is_dir():
            found += sorted(f for f in rules.rglob('*') if f.is_file())
        found = [f for f in found if allowed is None or f != allowed]
        if found:
            raise SetupError(f"{found[0]} exists: a job loads no workspace rules but the factory's (worker R10)")


def ref_candidates(ref: str) -> list[str]:
    """R9: a branch first, then a tag or a commit."""
    return [f'origin/{ref}', ref]


async def resolve_ref(run: Runner, path: Path, ref: str, *, env: Mapping[str, str] | None = None) -> str:
    """The commit the job's ref resolves to: the first candidate git verifies as a commit (R9)."""
    for candidate in ref_candidates(ref):
        args = ['git', 'rev-parse', '--verify', '--end-of-options', f'{candidate}^{{commit}}']
        result = await run(args, cwd=path, env=env)
        if result.returncode == 0:
            return result.stdout.strip()
    raise SetupError(f'ref {ref!r} resolves to no commit (tried {", ".join(ref_candidates(ref))})')


async def clone_repo(
    run: Runner,
    repo: str,
    ref: str,
    *,
    work_root: Path = WORK_ROOT,
    env: Mapping[str, str] | None = None,
    redactor: Redactor,
    sparse: bool = True,
    url: str | None = None,
) -> tuple[Path, str]:
    """R9, R33: the full clone (D9) of a repo, the job's or a context repo, from `url`, the spec's `workspace`'s (R43),
    or else from the repo map's, at its path under the work root, then with `sparse` R35's sparse checkout with D37's
    and D38's patterns, and the checkout of the resolved commit. Returns the path and the commit."""
    if url is None:
        urls = repos.REPO_URLS  # read when a job runs, not at import (D29)
        url = urls.get(repo)
        if url is None:
            raise SetupError(f'unknown repo {repo!r}: the worker knows {", ".join(sorted(urls))}')
    path = repo_dir(repo, work_root)
    if path.exists():
        # the image holds none; a guard, so a clone never lands on an older checkout
        log.info('removing %s before the clone', path)
        shutil.rmtree(path)
    path.parent.mkdir(parents=True, exist_ok=True)

    result = await run(['git', 'clone', '--no-checkout', url, str(path)], env=env)
    if result.returncode != 0:
        raise SetupError(describe_failure(['git', 'clone', '--no-checkout', url], result, redactor))
    if sparse:
        args = ['git', 'sparse-checkout', 'set', '--no-cone', *SPARSE_PATTERNS]
        result = await run(args, cwd=path, env=env)
        if result.returncode != 0:
            raise SetupError(describe_failure(args, result, redactor))
    commit = await resolve_ref(run, path, ref, env=env)
    checkout = ['git', 'checkout', '--detach', commit]
    result = await run(checkout, cwd=path, env=env)
    if result.returncode != 0:
        raise SetupError(describe_failure(checkout, result, redactor))
    return path, commit


async def clone_context_repos(
    run: Runner,
    names: Sequence[str],
    *,
    work_root: Path = WORK_ROOT,
    env: Mapping[str, str] | None = None,
    redactor: Redactor,
    urls: Mapping[str, str] | None = None,
) -> dict[str, str]:
    """R33, D30: each context repo, in order, cloned from its URL in `urls`, the spec's `workspace`'s (R43), or else
    the repo map's, at its path under the work root and checked out at the commit `origin/master` resolves to (R9's
    full clone), then given a push URL that can't exist. No `make init`, no `local_state/` and no sparse checkout (R35).
    A failure names the context repo. Returns each repo's commit."""
    commits = {}
    for name in names:
        url = None if urls is None else urls[name]
        try:
            path, commits[name] = await clone_repo(
                run, name, 'master', work_root=work_root, env=env, redactor=redactor, sparse=False, url=url
            )
            args = ['git', 'remote', 'set-url', '--push', 'origin', NO_PUSH_URL]
            result = await run(args, cwd=path, env=env)
            if result.returncode != 0:
                raise SetupError(describe_failure(args, result, redactor))
        except SetupError as e:
            raise SetupError(f'context repo {name}: {e}') from e
    return commits


def create_local_state(path: Path) -> None:
    """R9, D24: `local_state/` in the job's clone, an empty directory for a job's scratch files, made here rather than
    as a setup command, right after the clone, before R33, R31, R10 and `make init`; a context repo gets none (R33).
    A directory the checkout brought is kept; a symlink (its target lies outside the clone, where `acceptEdits` doesn't
    reach), even a broken one, or anything else fails."""
    local_state = path / LOCAL_STATE
    # a symlink first: `is_dir()` follows one to a directory, and `exists()` is false for a broken one
    found = 'a symlink' if local_state.is_symlink() else 'not a directory'
    if local_state.is_symlink() or (local_state.exists() and not local_state.is_dir()):
        what = 'the worker creates it as a directory (worker R9, D24)'
        raise SetupError(f'`{LOCAL_STATE}` in the clone is {found}: {what}')
    try:
        local_state.mkdir(parents=True, exist_ok=True)
    except OSError as e:
        raise SetupError(str(e)) from e


def context_line(context: Sequence[str], work_root: Path = WORK_ROOT) -> str:
    """R31, R33: the workspace file's line naming the context repos, with its newline; empty without any."""
    if not context:
        return ''
    listed = ', '.join(f'`{name}` (`{repo_dir(name, work_root)}`)' for name in context)
    return (
        f"- **Context repos, read-only.** Beside the repo, at master's commit when the job started: {listed}. Read their"
        " code, docs and history; don't change them: edits there are denied and they have no push URL.\n"
    )


def mcp_line(servers: Sequence[str], task_id: UUID) -> str:
    """R31, R34, D31: the workspace file's line naming the job's MCP servers and the `user_prompt` prefix, for a tool
    that takes one, with the task's 8 hex digits, with its newline; empty without servers."""
    if not servers:
        return ''
    names = ', '.join(f'`{name}`' for name in servers)
    return (
        f'- **MCP servers.** This job has {names}. Start every `user_prompt` you pass to a tool of theirs with `factory'
        f" {str(task_id)[:8]}: `, so the server's logs tell the factory's queries apart.\n"
    )


def write_workspace_rules(
    *,
    task_id: UUID,
    work_root: Path = WORK_ROOT,
    workspace_file: Path = WORKSPACE_FILE,
    workspace_rules: Path = WORKSPACE_RULES,
    context: Sequence[str] = (),
    mcp_servers: Sequence[str] = (),
    rules: str | None = None,
) -> Path:
    """R31: `<work root>/CLAUDE.md` from the image's workspace file, then the workspace's rules (D35), `rules`, the
    spec's `workspace`'s (R43), or else the file `workspace_rules`, then one line naming the job's `context` repos when
    it has any (R33), then one naming its `mcp_servers` when it has any (R34, D31). The files are read before anything
    is written; a missing workspace's rules file fails with D29's line. Returns the file written."""
    try:
        own = workspace_file.read_text()
    except OSError as e:
        raise SetupError(f"the factory's workspace file: {e}") from e
    if rules is None:
        if (missing := repos.missing_workspace_file(workspace_rules)) is not None:
            raise SetupError(missing)  # D29
        try:
            rules = workspace_rules.read_text()
        except OSError as e:  # its text names the file
            raise SetupError(f"the workspace's rules: {e}") from e
    target = work_root / 'CLAUDE.md'
    lines = f'{context_line(context, work_root)}{mcp_line(mcp_servers, task_id)}'
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(f'{own.rstrip()}\n{rules.rstrip()}\n{lines}')
    except OSError as e:
        raise SetupError(f"the factory's workspace file: {e}") from e
    return target


async def init_repo(run: Runner, path: Path, *, env: Mapping[str, str] | None = None, redactor: Redactor) -> None:
    """R9: `make init`, which downloads its dependencies (D28)."""
    result = await run(['make', 'init'], cwd=path, env=env)
    if result.returncode != 0:
        raise SetupError(describe_failure(['make', 'init'], result, redactor))
