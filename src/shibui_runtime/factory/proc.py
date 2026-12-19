"""A command in its own process group (worker D19, R41): `Runner`, for the worker's setup commands, and `spawn` and
`supervise`, which `Runner` shares with the router's call (orchestrator R32). `send_signal` and `wait_exit` are
`run_claude`'s too (worker R18, R19)."""

from __future__ import annotations

import asyncio
import contextlib
import logging
import os
import signal
from collections.abc import Awaitable
from collections.abc import Callable
from collections.abc import Mapping
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

log = logging.getLogger(__name__)

# A setup command that hangs would keep its job alive on its alive file until its Job's deadline (D19, R37;
# operator D9).
SETUP_TIMEOUT_S = 900.0
KILL_WAIT_S = 10.0  # for the exit, or the pipes' end, after a SIGKILL to the group
PIPE_WAIT_S = 10.0  # for the pipes' end after the exit, before the group is killed
EXIT_POLL_S = 0.1


def send_signal(proc: asyncio.subprocess.Process, sig: int, *, group: bool = False) -> None:
    """`sig` to the process, or with `group` to its process group (it was started with `start_new_session`)."""
    with contextlib.suppress(ProcessLookupError, PermissionError):
        if group:
            os.killpg(proc.pid, sig)
        else:
            proc.send_signal(sig)


async def wait_exit(proc: asyncio.subprocess.Process) -> int:
    """The exit code, as soon as the process exits.

    Not `proc.wait()`: in Python 3.12 it returns only once every pipe of the process is closed, and a process it
    started that outlives it (a tool, a server, `git`'s remote helper) can hold them open for as long as it runs.
    `returncode` is set at the exit.
    """
    while proc.returncode is None:
        await asyncio.sleep(EXIT_POLL_S)
    return proc.returncode


@dataclass(frozen=True)
class CmdResult:
    returncode: int
    stdout: str
    stderr: str


@dataclass(frozen=True)
class Exited:
    """What `supervise` saw: the exit code, or None when the caller's `on_timeout` didn't wait for it; the output read,
    decoded; and whether the timeout came first."""

    returncode: int | None
    stdout: str
    stderr: str
    timed_out: bool


async def spawn(
    args: Sequence[str], *, cwd: Path | None = None, env: Mapping[str, str] | None = None, stdin: bool = False
) -> asyncio.subprocess.Process:
    """The command in its own session, so a signal to its process group reaches what it started too; stdout and stderr
    piped, stdin a pipe with `stdin`, or else /dev/null. A command that can't start raises OSError."""
    return await asyncio.create_subprocess_exec(
        *args,
        cwd=cwd,
        env=dict(env) if env is not None else None,
        stdin=asyncio.subprocess.PIPE if stdin else asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
        start_new_session=True,
    )


async def supervise(
    proc: asyncio.subprocess.Process,
    *,
    timeout_s: float,
    on_timeout: Callable[[asyncio.subprocess.Process], Awaitable[int | None]],
    pipe_wait_s: float,
    rewait_s: float | None = None,
    stdin: bytes | None = None,
    name: str | None = None,
) -> Exited:
    """Reads stdout and stderr while it waits for the exit, and writes `stdin` to a process `spawn` started with one.

    - It waits for the exit, not the pipes' end (`communicate()`): a process the command left behind can hold them.
    - At `timeout_s`, `on_timeout(proc)` stops the process its own way and gives the exit code, or None to return at
      once, without the output.
    - After the exit: up to `pipe_wait_s` for the pipes' end, then SIGKILL to the process group (logged with the
      command's `name` when given), and with `rewait_s` up to that long again.
    - A cancel kills the process group (R41's SIGTERM) and is raised again. The readers and the writer are always
      cleaned up.
    """
    assert proc.stdout is not None
    assert proc.stderr is not None
    out, err = bytearray(), bytearray()

    async def read(stream: asyncio.StreamReader, into: bytearray) -> None:
        while chunk := await stream.read(64 * 1024):
            into.extend(chunk)

    async def write(data: bytes) -> None:
        assert proc.stdin is not None
        with contextlib.suppress(BrokenPipeError, ConnectionResetError):
            proc.stdin.write(data)
            await proc.stdin.drain()
            proc.stdin.close()

    tasks = {asyncio.create_task(read(proc.stdout, out)), asyncio.create_task(read(proc.stderr, err))}
    if stdin is not None:
        tasks.add(asyncio.create_task(write(stdin)))
    timed_out = False
    try:
        try:
            returncode = await asyncio.wait_for(wait_exit(proc), timeout_s)
        except TimeoutError:
            timed_out = True
            code = await on_timeout(proc)
            if code is None:
                return Exited(None, '', '', timed_out)
            returncode = code
        _, pending = await asyncio.wait(tasks, timeout=pipe_wait_s)
        if pending:
            if name is not None:
                log.warning('%s exited and its output is still open: killing its process group', name)
            send_signal(proc, signal.SIGKILL, group=True)
            if rewait_s is not None:
                await asyncio.wait(pending, timeout=rewait_s)
    except asyncio.CancelledError:
        # R41: a cancel ends the command with what it started (D19's process group)
        send_signal(proc, signal.SIGKILL, group=True)
        raise
    finally:
        for task in tasks:
            task.cancel()
        for task in tasks:
            with contextlib.suppress(asyncio.CancelledError, BrokenPipeError, ConnectionResetError):
                await task
    return Exited(returncode, out.decode(errors='replace'), err.decode(errors='replace'), timed_out)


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
            proc = await spawn(args, cwd=cwd, env=env)
        except OSError as e:
            return CmdResult(127, '', f'{args[0]}: {e}')

        async def kill(process: asyncio.subprocess.Process) -> None:
            """D19's limit: SIGKILL to the group at once, up to KILL_WAIT_S for the exit, and no wait for the pipes."""
            send_signal(process, signal.SIGKILL, group=True)
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(wait_exit(process), KILL_WAIT_S)

        try:
            exited = await supervise(
                proc, timeout_s=timeout_s, on_timeout=kill, pipe_wait_s=PIPE_WAIT_S, rewait_s=KILL_WAIT_S, name=args[0]
            )
        except asyncio.CancelledError:  # R41's SIGTERM: the log names what was stopped
            log.warning('%s stopped: its process group killed', ' '.join(args[:2]))
            raise
        if exited.returncode is None:
            return CmdResult(-9, '', f'{args[0]} killed after {timeout_s:.0f} s')
        return CmdResult(exited.returncode, exited.stdout, exited.stderr)
