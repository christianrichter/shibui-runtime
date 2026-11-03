"""The router's call (docs/specs/orchestrator.md D24, R32): `claude -p` with no tools but `StructuredOutput`, no
session, no hooks, no MCP servers, effort `low`, in an empty directory, with a `HOME` that holds only the image's
onboarding state, and an environment of five variables. The orchestrator and `srt replay` make the same call."""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import os
import shutil
import signal
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from shibui_runtime.factory.router.decision import DECISION_SCHEMA_JSON
from shibui_runtime.factory.worker.config import redact
from shibui_runtime.factory.worker.process import send_signal
from shibui_runtime.factory.worker.process import wait_exit

log = logging.getLogger(__name__)

TIMEOUT_S = 60.0  # R32: FACTORY_ROUTER_TIMEOUT_S's default
STOP_GRACE_S = 5.0  # R32: SIGINT, then SIGKILL 5 seconds later
PIPE_WAIT_S = 5.0
TAIL = 2000
# R32: thinking off, hooks off, the effort in the settings too (the image's settings set CLAUDE_CODE_EFFORT_LEVEL, which
# outranks --effort; worker D16)
SETTINGS = '{"disableAllHooks": true, "env": {"CLAUDE_CODE_EFFORT_LEVEL": "low"}}'


@dataclass(frozen=True)
class CallResult:
    """What a call gave: `output` the result's `structured_output` (not yet validated, guard 1), or `failure`, the
    detail of guard 1's `call: <detail>` verdict; the cost Claude Code reported, when it did."""

    output: Any | None
    failure: str | None
    cost_usd: float | None
    duration_s: float


def command(model: str, claude: str = 'claude') -> list[str]:
    """R32's command line. The prompt goes on stdin: `--tools` takes a list and would swallow a prompt after it."""
    return [
        claude,
        '-p',
        '--model',
        model,
        '--tools',
        '',
        '--json-schema',
        DECISION_SCHEMA_JSON,
        '--no-session-persistence',
        '--strict-mcp-config',
        '--output-format',
        'json',
        '--settings',
        SETTINGS,
        '--effort',
        'low',
    ]


def environment(home: Path, oauth_token: str, path: str) -> dict[str, str]:
    """R32: these five, nothing else of the orchestrator's environment."""
    return {
        'HOME': str(home),
        'PATH': path,
        'CLAUDE_CODE_OAUTH_TOKEN': oauth_token,
        'CLAUDE_CODE_DISABLE_AUTO_MEMORY': '1',
        'DISABLE_AUTOUPDATER': '1',
    }


def result_of(stdout: str) -> dict[str, Any] | None:
    """R32: the output is one JSON object, the `result` message, or, when Claude Code writes an array, its last
    element."""
    try:
        data = json.loads(stdout)
    except ValueError:
        return None
    if isinstance(data, list):
        data = data[-1] if data else None
    return data if isinstance(data, dict) and data.get('type') == 'result' else None


class RouterCall:
    """One call per decision attempt: `await call(prompt, model)`. `claude` is the executable (the tests' stub);
    `onboarding` the image's `docker/claude.json` (the orchestrator's `~/.claude.json`, `srt replay`'s checkout's
    file), copied as the temporary `HOME`'s `.claude.json`."""

    def __init__(
        self,
        *,
        oauth_token: str,
        onboarding: Path,
        claude: str = 'claude',
        path: str | None = None,
        timeout_s: float = TIMEOUT_S,
        stop_grace_s: float = STOP_GRACE_S,
    ) -> None:
        self.oauth_token = oauth_token
        self.onboarding = onboarding
        self.claude = claude
        self.path = path if path is not None else os.environ.get('PATH', '/usr/bin:/bin')
        self.timeout_s = timeout_s
        self.stop_grace_s = stop_grace_s

    async def __call__(self, prompt: str, model: str) -> CallResult:
        started = time.monotonic()
        workdir = Path(tempfile.mkdtemp(prefix='factory-router-cwd-'))
        home = Path(tempfile.mkdtemp(prefix='factory-router-home-'))
        try:
            shutil.copyfile(self.onboarding, home / '.claude.json')
            return await self._run(prompt, model, workdir, home, started)
        except OSError as e:
            return CallResult(None, f'the call could not run: {self._redact(str(e))}', None, time.monotonic() - started)
        finally:
            shutil.rmtree(workdir, ignore_errors=True)
            shutil.rmtree(home, ignore_errors=True)

    def _redact(self, text: str) -> str:
        return redact(text, (self.oauth_token,))

    async def _run(self, prompt: str, model: str, workdir: Path, home: Path, started: float) -> CallResult:
        proc = await asyncio.create_subprocess_exec(
            *command(model, self.claude),
            cwd=workdir,
            env=environment(home, self.oauth_token, self.path),
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            start_new_session=True,
        )
        assert proc.stdin is not None
        assert proc.stdout is not None
        assert proc.stderr is not None
        out, err = bytearray(), bytearray()

        async def read(stream: asyncio.StreamReader, into: bytearray) -> None:
            while chunk := await stream.read(64 * 1024):
                into.extend(chunk)

        async def write() -> None:
            with contextlib.suppress(BrokenPipeError, ConnectionResetError):
                proc.stdin.write(prompt.encode())  # type: ignore[union-attr]
                await proc.stdin.drain()  # type: ignore[union-attr]
                proc.stdin.close()  # type: ignore[union-attr]

        tasks = {
            asyncio.create_task(read(proc.stdout, out)),
            asyncio.create_task(read(proc.stderr, err)),
            asyncio.create_task(write()),
        }
        stopped = False
        try:
            try:
                code = await asyncio.wait_for(wait_exit(proc), self.timeout_s)
            except TimeoutError:
                stopped = True
                send_signal(proc, signal.SIGINT)
                try:
                    code = await asyncio.wait_for(wait_exit(proc), self.stop_grace_s)
                except TimeoutError:
                    send_signal(proc, signal.SIGKILL, group=True)
                    code = await wait_exit(proc)
            _, pending = await asyncio.wait(tasks, timeout=PIPE_WAIT_S)
            if pending:
                send_signal(proc, signal.SIGKILL, group=True)
        except asyncio.CancelledError:
            send_signal(proc, signal.SIGKILL, group=True)
            raise
        finally:
            for task in tasks:
                task.cancel()
            for task in tasks:
                with contextlib.suppress(asyncio.CancelledError, BrokenPipeError, ConnectionResetError):
                    await task
        duration = time.monotonic() - started
        return self._outcome(code, stopped, out.decode(errors='replace'), err.decode(errors='replace'), duration)

    def _outcome(self, code: int, stopped: bool, stdout: str, stderr: str, duration: float) -> CallResult:
        result = result_of(stdout)
        cost = result.get('total_cost_usd') if result else None
        cost = float(cost) if isinstance(cost, int | float) else None
        if stopped:
            return CallResult(None, f'stopped after {self.timeout_s:.0f} s', cost, duration)
        if code != 0:
            tail = self._redact((stderr or stdout).strip())[-TAIL:]
            return CallResult(None, f'claude exited {code}: {tail}', cost, duration)
        if result is None:
            tail = self._redact((stdout or stderr).strip())[-TAIL:]
            return CallResult(None, f'no result message in the output: {tail}', cost, duration)
        if result.get('subtype') != 'success':
            text = self._redact(str(result.get('result') or ''))[-TAIL:]
            return CallResult(None, f'the call ended {result.get("subtype")}: {text}', cost, duration)
        if result.get('structured_output') is None:
            text = self._redact(str(result.get('result') or ''))[-TAIL:]
            return CallResult(None, f'no structured_output: {text}', cost, duration)
        return CallResult(result['structured_output'], None, cost, duration)


async def claude_version(claude: str = 'claude', path: str | None = None) -> str:
    """R26: `claude --version`, read once at start; `unknown` when it can't be read."""
    home = Path(tempfile.mkdtemp(prefix='factory-router-version-'))
    proc = None
    try:
        proc = await asyncio.create_subprocess_exec(
            claude,
            '--version',
            env={'HOME': str(home), 'PATH': path if path is not None else os.environ.get('PATH', '/usr/bin:/bin')},
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
        )
        out, _ = await asyncio.wait_for(proc.communicate(), 30)
    except (OSError, TimeoutError) as e:
        if proc is not None:
            send_signal(proc, signal.SIGKILL)
        log.warning('claude --version: %r', e)
        return 'unknown'
    finally:
        shutil.rmtree(home, ignore_errors=True)
    text = out.decode(errors='replace').strip()
    return text.split()[0] if proc.returncode == 0 and text else 'unknown'
