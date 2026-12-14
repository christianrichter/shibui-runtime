"""Running `claude -p`: the prompt on stdin, stdout line by line, the wall-clock limit (worker R18) and the exit after
the result (R19); its stop on R30's cancel and, from M9, on the worker's SIGTERM (R41)."""

from __future__ import annotations

import asyncio
import contextlib
import logging
import signal
import time
from collections.abc import Awaitable
from collections.abc import Callable
from collections.abc import Mapping
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from shibui_runtime.factory.proc import send_signal
from shibui_runtime.factory.proc import wait_exit
from shibui_runtime.factory.redact import Redactor
from shibui_runtime.factory.worker.stream import OversizedLine
from shibui_runtime.factory.worker.stream import read_lines

log = logging.getLogger(__name__)

STDERR_KEEP = 5 * 1024 * 1024  # the tail of stderr kept for stderr.log
# Trimmed back to STDERR_KEEP only past STDERR_KEEP + STDERR_SLACK: each trim scans the buffer for the secrets, which on
# every small read past the limit took a core
STDERR_SLACK = 1024 * 1024


@dataclass
class RunResult:
    exit_code: int | None
    stopped_at_limit: bool  # R18: the worker stopped the run at limits.timeout_s
    stderr: bytes
    duration_s: float
    stopped_on_cancel: bool = False  # R30: the task was cancelled during the run


@dataclass
class Control:
    """What the line handler tells the supervisor: a result event arrived, or the run must stop."""

    result_seen: asyncio.Event
    stop_requested: asyncio.Event


LineHandler = Callable[[bytes | OversizedLine, Control], Awaitable[None]]


async def _exited_within(exited: asyncio.Future[int], seconds: float) -> bool:
    try:
        await asyncio.wait_for(asyncio.shield(exited), seconds)
    except TimeoutError:
        return False
    return True


async def run_claude(
    cmd: Sequence[str],
    *,
    prompt: str,
    cwd: Path,
    env: Mapping[str, str],
    timeout_s: float,
    grace_s: float,
    on_line: LineHandler,
    redactor: Redactor,
    cancel: asyncio.Event | None = None,
    sigterm: asyncio.Event | None = None,
) -> RunResult:
    """Run the command until it exits.

    - At `timeout_s` from the start, when the handler requests a stop, when `cancel` is set (R30), or when `sigterm`
      is (R41): SIGINT, then SIGTERM after `grace_s`, then SIGKILL to the process group after `grace_s` again (R18).
      SIGINT is enough on 2.1.316: Claude Code ends the turn, writes its result event and exits 0 within a second
      (O5); the rest is for a `claude` that hangs. A stop on `sigterm` is neither `stopped_on_cancel` nor
      `stopped_at_limit`; its outcome is the caller's (R41).
    - After a result event: up to `grace_s` for the exit, then SIGKILL (R19).
    - After the exit: up to `grace_s` for stdout and stderr to close, then SIGKILL to the process group, and up to
      `grace_s` again; a process that left the group and holds a pipe is left behind.

    Claude Code runs in its own process group, so the SIGKILL also ends the tools it started. stderr keeps at least its
    last STDERR_KEEP bytes (at most STDERR_SLACK more), the `redactor`'s secrets redacted before each cut (R19).
    """
    started = time.monotonic()
    proc = await asyncio.create_subprocess_exec(
        *cmd,
        cwd=cwd,
        env=dict(env),
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
        start_new_session=True,
    )
    assert proc.stdin is not None
    assert proc.stdout is not None
    assert proc.stderr is not None
    control = Control(asyncio.Event(), asyncio.Event())
    stderr = bytearray()

    async def feed_stdin() -> None:
        assert proc.stdin is not None
        with contextlib.suppress(BrokenPipeError, ConnectionResetError):
            proc.stdin.write(prompt.encode())
            await proc.stdin.drain()
            proc.stdin.close()

    async def drain_stderr() -> None:
        assert proc.stderr is not None
        while chunk := await proc.stderr.read(64 * 1024):
            stderr.extend(chunk)
            if len(stderr) > STDERR_KEEP + STDERR_SLACK:
                # R19: redacted before the cut, since a token cut in two no longer matches; a token still arriving
                # sits at the end, far from the cut
                stderr[:] = redactor.bytes(bytes(stderr))
                del stderr[: max(0, len(stderr) - STDERR_KEEP)]

    async def read_stdout() -> None:
        assert proc.stdout is not None
        async for line in read_lines(proc.stdout):
            try:
                await on_line(line, control)
            except Exception:
                # a handler bug must not stop the reading: a full pipe would block claude until the limit
                log.exception('handling a stdout line failed')

    stdin_task = asyncio.create_task(feed_stdin())
    stderr_task = asyncio.create_task(drain_stderr())
    reader = asyncio.create_task(read_stdout())
    exited: asyncio.Future[int] = asyncio.ensure_future(wait_exit(proc))
    result_seen: asyncio.Future[bool] = asyncio.ensure_future(control.result_seen.wait())
    stop_requested: asyncio.Future[bool] = asyncio.ensure_future(control.stop_requested.wait())
    cancel = cancel or asyncio.Event()
    cancelled: asyncio.Future[bool] = asyncio.ensure_future(cancel.wait())
    sigterm = sigterm or asyncio.Event()
    terminated: asyncio.Future[bool] = asyncio.ensure_future(sigterm.wait())

    stopped_at_limit = stopped_on_cancel = False
    try:
        remaining = max(0.0, timeout_s - (time.monotonic() - started))
        waiters: set[asyncio.Future[Any]] = {exited, result_seen, stop_requested, cancelled, terminated}
        await asyncio.wait(waiters, timeout=remaining, return_when=asyncio.FIRST_COMPLETED)
        if not exited.done():
            if control.result_seen.is_set() and not control.stop_requested.is_set():
                if not await _exited_within(exited, grace_s):
                    log.warning('claude did not exit %s s after its result: killing it', grace_s)
                    send_signal(proc, signal.SIGKILL, group=True)
            else:
                on_sigterm = sigterm.is_set() and not control.stop_requested.is_set()  # R41
                stopped_on_cancel = cancel.is_set() and not control.stop_requested.is_set() and not on_sigterm
                stopped_at_limit = not control.stop_requested.is_set() and not stopped_on_cancel and not on_sigterm
                reason = 'the time limit' if stopped_at_limit else ('the cancel' if stopped_on_cancel else 'requested')
                log.warning('stopping claude: %s', 'the SIGTERM' if on_sigterm else reason)
                for sig in (signal.SIGINT, signal.SIGTERM):
                    send_signal(proc, sig)
                    if await _exited_within(exited, grace_s):
                        break
                else:
                    log.warning('claude ignored SIGINT and SIGTERM: killing it')
                    send_signal(proc, signal.SIGKILL, group=True)
        exit_code = await exited
        # the result may still be in the pipes; a tool that outlived claude can hold them open
        _, open_pipes = await asyncio.wait({reader, stderr_task}, timeout=grace_s)
        if open_pipes:
            log.warning('output still open %s s after claude exited: killing its process group', grace_s)
            send_signal(proc, signal.SIGKILL, group=True)
            await asyncio.wait(open_pipes, timeout=grace_s)
    finally:
        for task in (reader, stdin_task, stderr_task, result_seen, stop_requested, cancelled, terminated, exited):
            if not task.done():
                task.cancel()
        for task in (reader, stdin_task, stderr_task, result_seen, stop_requested, cancelled, terminated):
            with contextlib.suppress(asyncio.CancelledError):
                await task
        if proc.returncode is None:
            send_signal(proc, signal.SIGKILL, group=True)
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(wait_exit(proc), grace_s)

    return RunResult(
        exit_code=exit_code,
        stopped_at_limit=stopped_at_limit,
        stopped_on_cancel=stopped_on_cancel,
        stderr=bytes(stderr),
        duration_s=time.monotonic() - started,
    )
