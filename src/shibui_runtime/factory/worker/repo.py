"""The job's repo: the target repos, their context repos and their MCP servers from repos.toml (worker R9, R33, R34,
D29 to D31), git's credentials (R4), the clone at the job's ref and its `local_state/` (R9, D24), the context repos'
clones (R33), the workspace rules (R10, R31), a job without credentials (R32), and the repo's forge (playbooks D32)."""

from __future__ import annotations

import asyncio
import contextlib
import logging
import shutil
import signal
import tempfile
import tomllib
from collections.abc import Mapping
from collections.abc import Sequence
from dataclasses import dataclass
from importlib import resources
from pathlib import Path
from typing import Literal
from urllib.parse import urlsplit
from uuid import UUID

from shibui_runtime.factory import contracts as c
from shibui_runtime.factory.worker.config import redact
from shibui_runtime.factory.worker.process import send_signal
from shibui_runtime.factory.worker.process import wait_exit

log = logging.getLogger(__name__)

# The host's layout (D7): a session started here can be pulled to the host and opened with `claude -r`.
WORK_ROOT = Path('/home/richter/work/shibui')
# The image's factory workspace file (R23, R31): what holds for every job, written above the repo with the shared rules
WORKSPACE_FILE = Path('/home/richter/factory/workspace.md')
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

# A setup command that hangs would keep its job alive on heartbeats forever (D19).
SETUP_TIMEOUT_S = 900.0
KILL_WAIT_S = 10.0  # for the exit, or the pipes' end, after a SIGKILL to the group
PIPE_WAIT_S = 10.0  # for the pipes' end after the exit, before the group is killed
OUTPUT_TAIL = 2000

# What Claude Code loads from every directory above its working directory (Claude Code 2.1.316, checked Nov 2 2026);
# none of them may exist above the repo (R10).
MEMORY_FILES = ('CLAUDE.md', 'CLAUDE.local.md', '.claude/CLAUDE.md')
RULES_DIR = '.claude/rules'
# The clone's scratch directory, which every target repo's .gitignore ignores (R9, D24; playbooks D25)
LOCAL_STATE = 'local_state'
# A context repo's push URL (R33, D30): a path under /dev/null can never exist, so a push fails at once and locally.
NO_PUSH_URL = '/dev/null/context-repo-read-only'


class SetupError(Exception):
    """The repo, the prompt or the environment couldn't be prepared: `failed` with reason `setup`."""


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


@dataclass(frozen=True)
class CmdResult:
    returncode: int
    stdout: str
    stderr: str


class Runner:
    """Runs a setup command (git, make) in its own process group, so D19's limit ends what it started too (git's
    remote helper, `make init`'s uv), and so does the end of a command that left a process holding its output. Tests
    replace it."""

    async def __call__(
        self,
        args: Sequence[str],
        *,
        cwd: Path | None = None,
        env: Mapping[str, str] | None = None,
        timeout_s: float = SETUP_TIMEOUT_S,
    ) -> CmdResult:
        try:
            proc = await asyncio.create_subprocess_exec(
                *args,
                cwd=cwd,
                env=dict(env) if env is not None else None,
                stdin=asyncio.subprocess.DEVNULL,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                start_new_session=True,
            )
        except OSError as e:
            return CmdResult(127, '', f'{args[0]}: {e}')
        assert proc.stdout is not None
        assert proc.stderr is not None
        out, err = bytearray(), bytearray()

        async def read(stream: asyncio.StreamReader, into: bytearray) -> None:
            while chunk := await stream.read(64 * 1024):
                into.extend(chunk)

        readers = {asyncio.create_task(read(proc.stdout, out)), asyncio.create_task(read(proc.stderr, err))}
        try:
            return await self._wait(proc, args, readers, out, err, timeout_s)
        except asyncio.CancelledError:
            # R30: a cancel during the setup ends the command with what it started (D19's process group)
            send_signal(proc, signal.SIGKILL, group=True)
            raise
        finally:
            for task in readers:
                task.cancel()
            for task in readers:
                with contextlib.suppress(asyncio.CancelledError):
                    await task

    @staticmethod
    async def _wait(
        proc: asyncio.subprocess.Process,
        args: Sequence[str],
        readers: set[asyncio.Task[None]],
        out: bytearray,
        err: bytearray,
        timeout_s: float,
    ) -> CmdResult:
        # the exit, not the pipes' end (`communicate()`): a process the command left behind can hold them
        try:
            returncode = await asyncio.wait_for(wait_exit(proc), timeout_s)
        except TimeoutError:
            send_signal(proc, signal.SIGKILL, group=True)
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(wait_exit(proc), KILL_WAIT_S)
            return CmdResult(-9, '', f'{args[0]} killed after {timeout_s:.0f} s')
        _, open_pipes = await asyncio.wait(readers, timeout=PIPE_WAIT_S)
        if open_pipes:
            log.warning('%s exited and its output is still open: killing its process group', args[0])
            send_signal(proc, signal.SIGKILL, group=True)
            await asyncio.wait(open_pipes, timeout=KILL_WAIT_S)
        return CmdResult(returncode, out.decode(errors='replace'), err.decode(errors='replace'))


def describe_failure(args: Sequence[str], result: CmdResult, secrets: tuple[str, ...] = ()) -> str:
    """The command and the end of its output, the secrets redacted before the cut (R19)."""
    output = redact((result.stderr or result.stdout).strip(), secrets)
    return f'`{" ".join(args)}` exited {result.returncode}: {output[-OUTPUT_TAIL:]}'


async def configure_git(run: Runner, github_token: str, gitlab_token: str) -> None:
    """R4: the tokens and the identity in the container's global git config, never in a repo's .git/config."""
    github = f'https://x-access-token:{github_token}@github.com/'
    # (key, value, the key as an error names it: the URL keys hold the tokens)
    settings = [
        (f'url.{github}.insteadOf', 'https://github.com/', 'url.<github>.insteadOf'),
        (f'url.{github}.insteadOf', 'git@github.com:', 'url.<github>.insteadOf'),
        (f'url.https://oauth2:{gitlab_token}@gitlab.com/.insteadOf', 'https://gitlab.com/', 'url.<gitlab>.insteadOf'),
        ('user.name', 'Claude', 'user.name'),
        ('user.email', 'claude@shibui.finance', 'user.email'),
    ]
    seen: set[str] = set()
    for key, value, label in settings:
        # the first value of a key replaces what's there, a second one is added (two insteadOf for github)
        args = ['git', 'config', '--global', '--add' if key in seen else '--replace-all', key, value]
        seen.add(key)
        result = await run(args)
        if result.returncode != 0:
            failure = describe_failure(['git', 'config', '--global', label, '…'], result, (github_token, gitlab_token))
            raise SetupError(failure)


def repo_dir(repo: str, work_root: Path = WORK_ROOT) -> Path:
    return work_root / repo


def check_no_workspace_rules(path: Path, allowed: Path | None = None) -> None:
    """R10, D12: no ancestor of the repo directory holds a file Claude Code would load from there, but the factory's
    workspace file (`allowed`, R31), so a job loads its repo's CLAUDE.md and nothing else."""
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
    secrets: tuple[str, ...] = (),
    full: bool = False,
) -> tuple[Path, str]:
    """R9, R33: the clone of a repo of the map, the job's or a context repo, at the host's path, and the checkout of the
    resolved commit. A partial clone (`--filter=blob:none`), or with `full` a full one: a job without credentials (R32)
    can't fetch the blobs a diff needs later. Returns the path and the commit."""
    url = REPO_URLS.get(repo)
    if url is None:
        raise SetupError(f'unknown repo {repo!r}: the worker knows {", ".join(sorted(REPO_URLS))}')
    path = repo_dir(repo, work_root)
    if path.exists():
        # the image holds none; a guard, so a clone never lands on an older checkout
        log.info('removing %s before the clone', path)
        shutil.rmtree(path)
    path.parent.mkdir(parents=True, exist_ok=True)

    options = ['--no-checkout'] if full else ['--filter=blob:none', '--no-checkout']
    result = await run(['git', 'clone', *options, url, str(path)], env=env)
    if result.returncode != 0:
        raise SetupError(describe_failure(['git', 'clone', *options, url], result, secrets))
    commit = await resolve_ref(run, path, ref, env=env)
    checkout = ['git', 'checkout', '--detach', commit]
    result = await run(checkout, cwd=path, env=env)
    if result.returncode != 0:
        raise SetupError(describe_failure(checkout, result, secrets))
    return path, commit


async def clone_context_repos(
    run: Runner,
    names: Sequence[str],
    *,
    work_root: Path = WORK_ROOT,
    env: Mapping[str, str] | None = None,
    secrets: tuple[str, ...] = (),
    full: bool = False,
) -> dict[str, str]:
    """R33, D30: each context repo, in order, cloned at the host's path and checked out at the commit `origin/master`
    resolves to (R9's clone, partial or with `full` a full one), then given a push URL that can't exist. No `make init`
    and no `local_state/`. A failure names the context repo. Returns each repo's commit."""
    commits = {}
    for name in names:
        try:
            path, commits[name] = await clone_repo(
                run, name, 'master', work_root=work_root, env=env, secrets=secrets, full=full
            )
            args = ['git', 'remote', 'set-url', '--push', 'origin', NO_PUSH_URL]
            result = await run(args, cwd=path, env=env)
            if result.returncode != 0:
                raise SetupError(describe_failure(args, result, secrets))
        except SetupError as e:
            raise SetupError(f'context repo {name}: {e}') from e
    return commits


def create_local_state(path: Path) -> None:
    """R9, D24: `local_state/` in the job's clone, an empty directory for a job's scratch files, made here rather than
    as a setup command, right after the clone, before R33, R31, R10, R32 and `make init`; a context repo gets none
    (R33). A directory the checkout brought is kept; a symlink (its target lies outside the clone, where `acceptEdits`
    doesn't reach), even a broken one, or anything else fails."""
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
    repos = ', '.join(f'`{name}` (`{repo_dir(name, work_root)}`)' for name in context)
    return (
        f"- **Context repos, read-only.** Beside the repo, at master's commit when the job started: {repos}. Read their"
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


async def write_workspace_rules(
    run: Runner,
    workspace: c.Workspace,
    *,
    task_id: UUID,
    work_root: Path = WORK_ROOT,
    workspace_file: Path = WORKSPACE_FILE,
    env: Mapping[str, str] | None = None,
    secrets: tuple[str, ...] = (),
    context: Sequence[str] = (),
    mcp_servers: Sequence[str] = (),
) -> Path:
    """R31: `<work root>/CLAUDE.md` from the image's workspace file, with one line naming the job's `context` repos
    when it has any (R33), then one naming its `mcp_servers` when it has any (R34, D31), a blank line, and the shared
    rules file of shibuihq at the task's pinned commit, read from a partial clone in a new temporary directory outside
    the work root, which is removed. Returns the file written."""
    try:
        own = workspace_file.read_text()
    except OSError as e:
        raise SetupError(f"the factory's workspace file: {e}") from e
    scratch = Path(tempfile.mkdtemp(prefix='factory-workspace-'))
    try:
        clone = scratch / WORKSPACE_REPO
        options = ['--filter=blob:none', '--no-checkout']
        result = await run(['git', 'clone', *options, REPO_URLS[WORKSPACE_REPO], str(clone)], env=env)
        if result.returncode != 0:
            args = ['git', 'clone', *options, REPO_URLS[WORKSPACE_REPO]]
            raise SetupError(f'the workspace rules: {describe_failure(args, result, secrets)}')
        show = ['git', 'show', f'{workspace.commit}:{workspace.path}']
        result = await run(show, cwd=clone, env=env)
        if result.returncode != 0:
            raise SetupError(f'the workspace rules: {describe_failure(show, result, secrets)}')
        target = work_root / 'CLAUDE.md'
        target.parent.mkdir(parents=True, exist_ok=True)
        lines = context_line(context, work_root) + mcp_line(mcp_servers, task_id)
        target.write_text(f'{own.rstrip()}\n{lines}\n{result.stdout}')
        return target
    finally:
        shutil.rmtree(scratch, ignore_errors=True)


async def remove_git_credentials(run: Runner, github_token: str, gitlab_token: str) -> None:
    """R32: the credentials R4 wrote leave the container's global git config, and none is left there afterwards."""
    sections = [
        (f'url.https://x-access-token:{github_token}@github.com/', 'url.<github>'),
        (f'url.https://oauth2:{gitlab_token}@gitlab.com/', 'url.<gitlab>'),
    ]
    secrets = (github_token, gitlab_token)
    for section, label in sections:
        result = await run(['git', 'config', '--global', '--remove-section', section])
        if result.returncode != 0:
            raise SetupError(
                describe_failure(['git', 'config', '--global', '--remove-section', label], result, secrets)
            )
    result = await run(['git', 'config', '--global', '--get-regexp', r'^url\.'])
    left = [token for token in secrets if token and token in result.stdout]
    if left or result.returncode not in (0, 1):
        what = (
            'a token is still in the global git config'
            if left
            else describe_failure(['git', 'config'], result, secrets)
        )
        raise SetupError(f'removing the credentials: {what}')


async def init_repo(
    run: Runner, path: Path, *, env: Mapping[str, str] | None = None, secrets: tuple[str, ...] = ()
) -> None:
    """R9: `make init`, which downloads its dependencies (D28)."""
    result = await run(['make', 'init'], cwd=path, env=env)
    if result.returncode != 0:
        raise SetupError(describe_failure(['make', 'init'], result, secrets))


async def prepare_repo(
    run: Runner,
    repo: str,
    ref: str,
    *,
    work_root: Path = WORK_ROOT,
    env: Mapping[str, str] | None = None,
    secrets: tuple[str, ...] = (),
) -> str:
    """R9 and R10 for a job with credentials and no workspace rules: the partial clone of the job's repo only, no
    context repo (R33), the checkout of the resolved commit, its `local_state/` (D24), the check above the repo, `make
    init`. Returns the commit.

    Every command runs in `env`, the job's environment without the worker's credentials (D18): `make init` runs the
    repo's code at the job's ref, which an earlier job may have written.
    """
    path, commit = await clone_repo(run, repo, ref, work_root=work_root, env=env, secrets=secrets)
    create_local_state(path)
    check_no_workspace_rules(path)
    await init_repo(run, path, env=env, secrets=secrets)
    return commit
