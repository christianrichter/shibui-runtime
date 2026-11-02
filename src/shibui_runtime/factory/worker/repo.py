"""The job's repo: git's credentials (worker R4), the partial clone at the job's ref (R9), no workspace rules (R10)."""

from __future__ import annotations

import asyncio
import contextlib
import logging
import shutil
import signal
from collections.abc import Mapping
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

from shibui_runtime.factory.worker.config import redact
from shibui_runtime.factory.worker.process import send_signal
from shibui_runtime.factory.worker.process import wait_exit

log = logging.getLogger(__name__)

# The host's layout (D7): a session started here can be pulled to the host and opened with `claude -r`.
WORK_ROOT = Path('/home/richter/work/shibui')

# The repos a job can target (R9); the Dockerfile's uv cache step clones the same ones (R23, a test checks it).
REPO_URLS: dict[str, str] = {
    'shibuihq': 'https://github.com/Shibui-Finance/shibuihq.git',
    'gamble': 'https://gitlab.com/stock2market/gamble.git',
    'gamble2sql': 'https://gitlab.com/stock2market/gamble2sql.git',
    'runtime': 'https://gitlab.com/stock2market/runtime.git',
}

# A setup command that hangs would keep its job alive on heartbeats forever (D19).
SETUP_TIMEOUT_S = 900.0
KILL_WAIT_S = 10.0  # for the exit, or the pipes' end, after a SIGKILL to the group
PIPE_WAIT_S = 10.0  # for the pipes' end after the exit, before the group is killed
OUTPUT_TAIL = 2000

# What Claude Code loads from every directory above its working directory (Claude Code 2.1.316, checked Nov 2 2026);
# none of them may exist above the repo (R10).
MEMORY_FILES = ('CLAUDE.md', 'CLAUDE.local.md', '.claude/CLAUDE.md')
RULES_DIR = '.claude/rules'


class SetupError(Exception):
    """The repo, the prompt or the environment couldn't be prepared: `failed` with reason `setup`."""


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
        finally:
            for task in readers:
                task.cancel()
            for task in readers:
                with contextlib.suppress(asyncio.CancelledError):
                    await task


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


def check_no_workspace_rules(path: Path) -> None:
    """R10, D12: no ancestor of the repo directory holds a file Claude Code would load from there, so a job loads its
    repo's CLAUDE.md only."""
    for parent in path.parents:
        found = [parent / name for name in MEMORY_FILES if (parent / name).exists()]
        rules = parent / RULES_DIR
        if rules.is_dir():
            found += sorted(f for f in rules.rglob('*') if f.is_file())
        if found:
            raise SetupError(f'{found[0]} exists: a job loads no workspace rules (worker R10)')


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


async def prepare_repo(
    run: Runner,
    repo: str,
    ref: str,
    *,
    work_root: Path = WORK_ROOT,
    env: Mapping[str, str] | None = None,
    secrets: tuple[str, ...] = (),
) -> str:
    """R9: partial clone of the job's repo only, checkout of the resolved commit, `make init`. Returns the commit.

    Every command runs in `env`, the job's environment without the worker's credentials (D18): `make init` runs the
    repo's code at the job's ref, which an earlier job may have written.
    """
    url = REPO_URLS.get(repo)
    if url is None:
        raise SetupError(f'unknown repo {repo!r}: the worker knows {", ".join(sorted(REPO_URLS))}')
    path = repo_dir(repo, work_root)
    check_no_workspace_rules(path)
    if path.exists():
        # the image holds none; a guard, so a clone never lands on an older checkout
        log.info('removing %s before the clone', path)
        shutil.rmtree(path)
    path.parent.mkdir(parents=True, exist_ok=True)

    clone = ['git', 'clone', '--filter=blob:none', '--no-checkout', url, str(path)]
    result = await run(clone, env=env)
    if result.returncode != 0:
        args = ['git', 'clone', '--filter=blob:none', '--no-checkout', url]
        raise SetupError(describe_failure(args, result, secrets))
    commit = await resolve_ref(run, path, ref, env=env)
    checkout = ['git', 'checkout', '--detach', commit]
    result = await run(checkout, cwd=path, env=env)
    if result.returncode != 0:
        raise SetupError(describe_failure(checkout, result, secrets))
    result = await run(['make', 'init'], cwd=path, env=env)
    if result.returncode != 0:
        raise SetupError(describe_failure(['make', 'init'], result, secrets))
    return commit
