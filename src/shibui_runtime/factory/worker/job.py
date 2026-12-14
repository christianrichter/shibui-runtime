"""One job, from its job file to the exit code (worker R5 to R22, D42), and from M3 its task's
cancel (R30), the workspace file (R31), a job without credentials (R32), its context repos (R33) and its MCP servers'
line (R34); the task's inputs and their manifest, the preparation's last step (inputs R13, R14); from M8 the ready file
(R38, D46), the outcome as the termination message (R36, D45), and `upload` for a `finished` whose artifacts weren't
written (R20, D48); from M8b the result's handover to the pod's sidecar before the outcome (R39, D48); from M9 the stop
on SIGTERM, which ends a job stopped before a valid result with its uploads, no handover, an emptied termination file
and exit 143 (R41, D50, R22, R36)."""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import json
import logging
import os
import shutil
import stat
import tempfile
from collections.abc import Callable
from collections.abc import Mapping
from dataclasses import dataclass
from dataclasses import field
from pathlib import Path
from typing import Any
from uuid import UUID

from pydantic import TypeAdapter
from pydantic import ValidationError

from shibui_runtime.factory import contracts as c
from shibui_runtime.factory import repos
from shibui_runtime.factory.proc import Runner
from shibui_runtime.factory.repos import WORK_ROOT
from shibui_runtime.factory.repos import repo_dir
from shibui_runtime.factory.storage import MissingObjectError
from shibui_runtime.factory.storage import Storage
from shibui_runtime.factory.storage import StorageError
from shibui_runtime.factory.worker.broker import Broker
from shibui_runtime.factory.worker.broker import EventSink
from shibui_runtime.factory.worker.command import MCP_CATALOG
from shibui_runtime.factory.worker.command import build_command
from shibui_runtime.factory.worker.command import expected_session_id
from shibui_runtime.factory.worker.command import select_mcp_servers
from shibui_runtime.factory.worker.config import Config
from shibui_runtime.factory.worker.config import claude_env
from shibui_runtime.factory.worker.config import job_env
from shibui_runtime.factory.worker.handover import hand_over
from shibui_runtime.factory.worker.outcome import Outcome
from shibui_runtime.factory.worker.outcome import decide
from shibui_runtime.factory.worker.outcome import outcome_json
from shibui_runtime.factory.worker.outcome import success_problems
from shibui_runtime.factory.worker.process import Control
from shibui_runtime.factory.worker.process import run_claude
from shibui_runtime.factory.worker.repo import LOCAL_STATE
from shibui_runtime.factory.worker.repo import WORKSPACE_FILE
from shibui_runtime.factory.worker.repo import WORKSPACE_RULES
from shibui_runtime.factory.worker.repo import SetupError
from shibui_runtime.factory.worker.repo import check_no_workspace_rules
from shibui_runtime.factory.worker.repo import clone_context_repos
from shibui_runtime.factory.worker.repo import clone_repo
from shibui_runtime.factory.worker.repo import create_local_state
from shibui_runtime.factory.worker.repo import init_repo
from shibui_runtime.factory.worker.repo import write_workspace_rules
from shibui_runtime.factory.worker.stream import OversizedLine
from shibui_runtime.factory.worker.stream import StreamLog
from shibui_runtime.factory.worker.stream import StreamParser

log = logging.getLogger(__name__)

# R22
EXIT_FINISHED = 0  # the outcome is `finished` (R36)
EXIT_FAILED = 1  # the outcome is `failed` (R36)
EXIT_INVALID = 2  # the job file didn't validate (R6); the job didn't run
EXIT_CONFIG = 3  # the configuration check failed, or the job file is missing (R2, R5); no job was read
EXIT_SIGTERM = 143  # a SIGTERM stopped the job before its outcome (R41); it wrote none

ARTIFACTS = ('prompt.md', 'context.json', 'result.json', 'stderr.log', 'stream.jsonl')  # R20
INPUTS_DIR = 'inputs'  # inputs R13: `local_state/inputs/<name>`
MANIFEST = 'manifest.json'  # inputs R14: `local_state/manifest.json`

TERMINATION_LOG = Path('/dev/termination-log')  # R36: Kubernetes' default terminationMessagePath
ALIVE_FILE = Path('/tmp/factory-alive')  # noqa: S108 (R37, k8s R4: the liveness probe's file)
READY_FILE = Path('/tmp/factory-ready')  # noqa: S108 (R38, k8s R4: the readiness probe's file)

EVENTS: TypeAdapter[Any] = TypeAdapter(c.Event)


@dataclass(frozen=True)
class Paths:
    """Where the worker puts things; the tests point them into a temporary directory."""

    work_root: Path = WORK_ROOT
    claude_home: Path = field(default_factory=lambda: Path.home() / '.claude')
    mcp_catalog: Path = MCP_CATALOG
    scratch: Path | None = None  # the job's own files (artifacts, the MCP config); a new temp dir when None
    workspace_file: Path = WORKSPACE_FILE  # R31: the image's factory workspace file
    workspace_rules: Path = WORKSPACE_RULES  # R31, D35: the workspace's rules, conf's file
    termination_log: Path = TERMINATION_LOG  # R36
    alive_file: Path = ALIVE_FILE  # R37
    ready_file: Path = READY_FILE  # R38


def cancel_watcher(job: c.ClaudeJob, cancelled: asyncio.Event) -> Callable[[bytes], None]:
    """R30: a `TaskStatus` of the job's task in the state `cancelled` sets `cancelled`; an event that doesn't validate
    is dropped, and any other changes nothing."""

    def on_event(body: bytes) -> None:
        try:
            event = EVENTS.validate_json(body)
        except ValidationError as e:
            log.warning('a status event that does not validate is dropped: %s', e)
            return
        if isinstance(event, c.TaskStatus) and event.task_id == job.task_id and event.state == 'cancelled':
            if not cancelled.is_set():
                log.warning('task %s was cancelled: stopping job %s', job.task_id, job.job_id)
            cancelled.set()

    return on_event


class JobError(Exception):
    def __init__(self, reason: c.FailureReason, detail: str) -> None:
        super().__init__(detail)
        self.reason: c.FailureReason = reason
        self.detail = detail


class TerminatedError(Exception):
    """R41, D50: a SIGTERM stopped the preparation, or the run before a valid result; the uploads follow, and no
    outcome."""


class JobRun:
    """Prepare, run, end (R9 to R20's uploads) for one valid job spec. `execute()` never raises."""

    def __init__(
        self,
        job: c.ClaudeJob,
        *,
        config: Config,
        broker: Broker,
        storage: Storage,
        claude_version: str,
        runner: Runner,
        paths: Paths,
        claude_bin: str = 'claude',
        env: Mapping[str, str] | None = None,
        cancelled: asyncio.Event | None = None,
        sigterm: asyncio.Event | None = None,
    ) -> None:
        self.job = job
        self.cancelled = cancelled or asyncio.Event()  # R30, set by the task's status events
        self.sigterm = sigterm or asyncio.Event()  # R41, set by the worker's SIGTERM handler
        self.valid_before_sigterm = False  # R41: a `success` with a valid result came before the SIGTERM
        self.credentials = job.tools.credentials  # R32
        self.config = config
        self.broker = broker
        self.storage = storage
        self.claude_version = claude_version
        self.runner = runner
        self.paths = paths
        self.claude_bin = claude_bin
        self.env = env
        self.redactor = config.redactor  # R19
        self.repo_path = repo_dir(job.repo, paths.work_root)
        self.context_repos: tuple[str, ...] = ()  # R33: read in `prepare`, with the repo maps (D29)
        self.project_dir = paths.claude_home / 'projects' / c.project_dir_name(str(self.repo_path))
        self.prompt: str | None = job.prompt
        self.context: dict[str, Any] = {
            'repo': job.repo,
            'ref': job.ref,
            'commit': None,
            'claude_version': claude_version,
            'worker': config.worker_name,
            'credentials': job.tools.credentials,  # R32
            'context': {},  # R13, R33: each context repo's commit
            'inputs': [i.name for i in job.inputs],  # inputs R14
        }
        self.events = EventSink(broker, job, self.redactor)  # D34
        self.parser = StreamParser(
            self.events.emit,
            expected_session_id(job),
            job.session.source_session_id if job.session.mode == 'fork' else None,
            redactor=self.redactor,
        )
        self.stream_log = StreamLog(self.redactor)
        self.stderr: bytes | None = None  # None: claude never ran
        # R36: of `result.json` as the worker wrote it (R20, D48); None until the artifacts are written
        self.result_sha256: str | None = None
        self.result_bytes: bytes | None = None  # R39: those bytes, which the handover writes
        self.scratch = paths.scratch or Path(tempfile.mkdtemp(prefix=f'factory-{job.job_id}-'))

    # --- the job's own session: R17, R20 ---

    def own_session_id(self) -> UUID | None:
        if self.parser.state.session_mismatch:
            return expected_session_id(self.job)
        return expected_session_id(self.job) or self.parser.state.init_session_id

    # --- prepare: R9 to R13 ---

    async def prepare(self) -> Path | None:
        """R9 to R13, R31 to R33; inputs R13, R14 last. Returns the `--mcp-config` file, if the job names MCP
        servers. The repo maps are read here, not at import: without repos.toml the job fails its setup (D29)."""
        if (missing := repos.missing_workspace_file()) is not None:
            raise SetupError(missing)
        self.context_repos = repos.REPO_CONTEXT.get(self.job.repo, ())  # R33
        setup_env = job_env(self.env)  # D18; with both tokens, which git's helpers read (R9, D32)
        path, self.context['commit'] = await clone_repo(
            self.runner,
            self.job.repo,
            self.job.ref,
            work_root=self.paths.work_root,
            env=setup_env,
            redactor=self.redactor,
        )
        create_local_state(path)  # D24
        # R33: in the setup environment, whose tokens the private context repos need (R9, D32)
        self.context['context'] = await clone_context_repos(
            self.runner,
            self.context_repos,
            work_root=self.paths.work_root,
            env=setup_env,
            redactor=self.redactor,
        )
        rules = write_workspace_rules(  # R31
            task_id=self.job.task_id,
            work_root=self.paths.work_root,
            workspace_file=self.paths.workspace_file,
            workspace_rules=self.paths.workspace_rules,
            context=self.context_repos,
            mcp_servers=self.job.tools.mcp_servers,  # R34: the spec's, which the render merged (playbooks D43)
        )
        check_no_workspace_rules(path, allowed=rules)  # R10
        await init_repo(self.runner, path, env=job_env(self.env, credentials=self.credentials), redactor=self.redactor)
        if self.prompt is None:
            assert self.job.prompt_key is not None
            try:
                self.prompt = await self.storage.read_text(self.job.prompt_key)
            except StorageError as e:
                raise SetupError(f'the prompt: {e}') from e
        mcp_config = None
        if self.job.tools.mcp_servers:
            mcp_config = self.scratch / 'mcp-config.json'
            mcp_config.write_text(json.dumps(select_mcp_servers(self.job.tools.mcp_servers, self.paths.mcp_catalog)))
        if self.job.session.mode != 'new':
            source = self.job.session.source_session_id
            assert source is not None
            try:
                await self.storage.restore_session(source, self.project_dir)
            except MissingObjectError as e:
                raise JobError('session_restore', str(e)) from e
            except StorageError as e:
                # orchestrator R8a: `session_restore` means the transcript isn't there, which makes the next reply
                # pass over the session; a passing S3 failure is the setup's
                raise SetupError(f'restoring the session: {e}') from e
        if self.job.inputs:
            await self.fetch_inputs(path / LOCAL_STATE)
        return mcp_config

    async def fetch_inputs(self, local_state: Path) -> None:
        """inputs R13: `local_state` checked by `lstat`, since `make init` ran the repo's code after R9 made it; then
        each input downloaded to `local_state/inputs/<name>`, its size and SHA-256 checked. inputs R14: then the
        manifest, which replaces a file or a symlink at its path (a symlink removed, not followed). Each failure is the
        setup's, naming the input; a cancel stops the downloads as it stops the preparation (R30)."""
        try:
            found = local_state.lstat()
        except FileNotFoundError:
            raise SetupError(f'`{LOCAL_STATE}` in the clone is gone after `make init` (inputs R13)') from None
        if not stat.S_ISDIR(found.st_mode):
            raise SetupError(f'`{LOCAL_STATE}` in the clone is not a directory after `make init` (inputs R13)')
        inputs = local_state / INPUTS_DIR
        if os.path.lexists(inputs):
            raise SetupError(f'`{LOCAL_STATE}/{INPUTS_DIR}` is there already: the worker makes it (inputs R13)')
        try:
            inputs.mkdir()
        except OSError as e:
            raise SetupError(f'making `{LOCAL_STATE}/{INPUTS_DIR}`: {e}') from e
        for item in self.job.inputs:
            try:
                await self.storage.download_input(item.key, inputs / item.name, item.bytes, item.sha256)
            except StorageError as e:
                raise SetupError(f'the input {item.name}: {e}') from e
        manifest = local_state / MANIFEST
        try:
            there = manifest.lstat()
        except FileNotFoundError:
            there = None
        if there is not None and stat.S_ISDIR(there.st_mode):
            raise SetupError(f'`{LOCAL_STATE}/{MANIFEST}` is a directory: the worker writes the manifest (inputs R14)')
        entries = [
            {'name': i.name, 'path': f'{LOCAL_STATE}/{INPUTS_DIR}/{i.name}', 'bytes': i.bytes, 'sha256': i.sha256}
            for i in self.job.inputs
        ]
        try:
            if there is not None:
                manifest.unlink()
            manifest.write_text(json.dumps({'version': 1, 'inputs': entries}, indent=2) + '\n')
        except OSError as e:
            raise SetupError(f'writing `{LOCAL_STATE}/{MANIFEST}`: {e}') from e

    # --- run: R14 to R19 ---

    async def on_line(self, line: bytes | OversizedLine, control: Control) -> None:
        if isinstance(line, bytes):
            self.stream_log.add(line)
        last = self.parser.state.result
        before_sigterm = not self.sigterm.is_set()  # R41: by the order of arrival, the line's before the handler's
        await self.parser.feed(line)
        if self.parser.state.session_mismatch and not control.stop_requested.is_set():
            log.error('%s: stopping the run', self.parser.state.session_mismatch)
            control.stop_requested.set()
        result = self.parser.state.result
        if result is not None and last is None:
            control.result_seen.set()
        if result is not last and before_sigterm and success_problems(result, self.job.result_schema) == []:  # R19
            self.valid_before_sigterm = True

    async def run(self, mcp_config: Path | None) -> Outcome:
        assert self.prompt is not None
        context_dirs = [repo_dir(name, self.paths.work_root) for name in self.context_repos]  # R33
        cmd = build_command(self.job, mcp_config=mcp_config, claude_bin=self.claude_bin, context_dirs=context_dirs)
        log.info('running claude in %s: %s', self.repo_path, ' '.join(cmd))  # R14: no secret, no prompt
        result = await run_claude(
            cmd,
            prompt=self.prompt,
            cwd=self.repo_path,
            env=claude_env(self.config, self.env, credentials=self.credentials),
            timeout_s=self.job.limits.timeout_s,
            grace_s=self.config.stop_grace_s,
            on_line=self.on_line,
            redactor=self.redactor,
            cancel=self.cancelled,
            sigterm=self.sigterm,
        )
        self.stderr = result.stderr
        log.info('claude exited %s after %.0f s', result.exit_code, result.duration_s)
        if self.sigterm.is_set() and not self.valid_before_sigterm:  # R41: before the run had ended
            log.warning('SIGTERM during the run, before a valid result: no handover and no outcome')
            raise TerminatedError
        return decide(
            self.parser.state.result,
            result_schema=self.job.result_schema,
            stopped_at_limit=result.stopped_at_limit,
            exit_code=result.exit_code,
            stderr=result.stderr.decode(errors='replace'),
            session_mismatch=self.session_problem(),
            redactor=self.redactor,
            stopped_on_cancel=result.stopped_on_cancel,
        )

    def session_problem(self) -> str | None:
        """R17: the init event's ID isn't the expected one, or a fork without a given ID had no init event, so the job
        has no session of its own (the result event's ID is neither checked against the source nor uploaded)."""
        if self.parser.state.session_mismatch:
            return self.parser.state.session_mismatch
        if self.own_session_id() is None:
            return "the stream has no init event, so the fork's own session is unknown"
        return None

    # --- end: R20 ---

    def write_artifacts(self) -> list[Path]:
        """R20: every artifact redacted (R19, D33), in one step; `stream.jsonl` line by line as it was read. Once every
        one is written, `result.json`'s bytes as the worker wrote them and their SHA-256 (R36, R39, D48)."""
        out = self.scratch / 'artifacts'
        out.mkdir(parents=True, exist_ok=True)
        files = []
        result = None
        if self.prompt is not None:
            files.append(out / 'prompt.md')
            files[-1].write_text(self.redactor.text(self.prompt))
        files.append(out / 'context.json')
        files[-1].write_text(self.redactor.text(json.dumps(self.context, indent=2) + '\n'))
        if self.parser.state.result is not None:
            files.append(out / 'result.json')
            result = self.redactor.text(json.dumps(self.parser.state.result, indent=2) + '\n').encode()
            files[-1].write_bytes(result)
        if self.stderr is not None:
            files.append(out / 'stderr.log')
            files[-1].write_text(self.redactor.text(self.stderr.decode(errors='replace')))
        if self.stderr is not None or self.stream_log.lines:  # the lines read before a crash, too
            files.append(out / 'stream.jsonl')
            self.stream_log.write(files[-1])
        if result is not None:
            self.result_bytes = result
            self.result_sha256 = hashlib.sha256(result).hexdigest()
        return files

    async def upload(self) -> tuple[list[str], list[str]]:
        """R20: the artifacts and the job's own session, its files redacted (D33), never the source of a fork. Returns
        (keys, problems), a failed write of the artifacts the first problem; `result.json`'s hash is the write's, whether
        or not its upload succeeds (R36, D48)."""
        keys, problems = [], []
        try:
            files = self.write_artifacts()
        except OSError as e:
            files = []
            problems.append(f'writing the artifacts: {e}')
        for path in files:
            key = c.artifact_key(self.job.task_id, self.job.job_id, path.name)
            problem = await self.storage.upload(path, key)
            if problem:
                problems.append(problem)
            else:
                keys.append(key)
        session_id = self.own_session_id()
        if session_id is not None:
            problems += await self.storage.upload_session(session_id, self.project_dir, self.redactor)
        return keys, problems

    async def prepare_unless_cancelled(self) -> Path | None:
        """R30: a cancel during the preparation kills the setup command that runs (the runner kills its process
        group), and Claude Code doesn't start. R41: so does a SIGTERM, which raises TerminatedError, also one that came
        before the preparation or after it succeeded, unless the preparation had already ended in a failure, its own or
        R30's cancel's, when the SIGTERM came."""
        if self.sigterm.is_set():
            log.warning('SIGTERM before the preparation: it does not start, and neither does claude')
            raise TerminatedError
        failed_first = False

        async def preparation() -> Path | None:
            nonlocal failed_first
            try:
                return await self.prepare()
            except BaseException:
                failed_first = not self.sigterm.is_set()  # R41: by the order of arrival, at the preparation's end
                raise

        preparing = asyncio.create_task(preparation())
        cancelled = asyncio.create_task(self.cancelled.wait())
        terminated = asyncio.create_task(self.sigterm.wait())
        try:
            await asyncio.wait({preparing, cancelled, terminated}, return_when=asyncio.FIRST_COMPLETED)
        finally:
            for waiter in (cancelled, terminated):
                waiter.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await waiter
        ended = preparing.done()  # R41's log: whether the SIGTERM found the preparation running
        if self.sigterm.is_set() or self.cancelled.is_set():
            preparing.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await preparing
        if self.sigterm.is_set() and not failed_first:
            if not ended:
                log.warning(
                    'SIGTERM during the preparation: stopped (a setup command that runs is killed with its process '
                    'group); claude does not start'
                )
            else:
                log.warning('SIGTERM as the preparation ended: claude does not start')
            raise TerminatedError
        if self.cancelled.is_set():
            raise JobError('cancelled', 'the task was cancelled during the preparation; claude did not start')
        return preparing.result()

    async def execute(self) -> c.JobOutcome | None:
        """R19's outcome after R20's uploads and, with `FACTORY_RESULT_DIR`, R39's handover, as the `JobOutcome` R36
        writes (contracts D19): a `finished` with the SHA-256 of `result.json` as the worker wrote it, a `failed` with
        the session only when its transcript exists. None after R41's SIGTERM came before the preparation had ended in a
        failure (also after it succeeded, before claude starts), or in the run before a valid result: R20's uploads as
        after a failure, and no handover (D50)."""
        stage = 'setup'
        outcome: Outcome | None
        try:
            mcp_config = await self.prepare_unless_cancelled()
            stage = 'run'
            outcome = await self.run(mcp_config)
        except TerminatedError:
            outcome = None
        except JobError as e:
            outcome = Outcome(e.reason, e.detail)
        except SetupError as e:
            outcome = Outcome('setup', str(e))
        except Exception as e:
            log.exception('the job crashed in %s', stage)
            outcome = Outcome('setup' if stage == 'setup' else 'claude_error', f'{stage} crashed: {e!r}')
        await self.events.close()

        keys, problems = await self.upload()
        if outcome is None:  # R41, D50: no handover (R39) and no outcome
            return None
        if outcome.finished and self.result_bytes is None:  # R20, D48: artifacts not written fail a `finished`
            outcome = Outcome('upload', problems.pop(0))  # the write's problem, the first (`upload`)
        if outcome.finished and self.config.result_dir is not None:  # R39, D48: after the uploads
            assert self.result_bytes is not None  # R20: a `finished` whose artifacts weren't written failed above
            problem = await hand_over(self.config.result_dir, self.result_bytes)
            if problem is not None:
                outcome = Outcome('upload', problem)
        warnings = [self.redactor.text(w) for w in self.parser.state.warnings + problems]
        result_event = self.parser.state.result or {}
        cost = result_event.get('total_cost_usd')
        cost = float(cost) if isinstance(cost, int | float) and cost >= 0 else None
        own_cost = self.parser.state.own_cost_usd  # R19: none when no result event carried it
        session_id = self.own_session_id()
        if outcome.finished:
            assert session_id is not None  # R17: session_problem() fails a run without its own session
            assert self.result_sha256 is not None  # R20: a `finished` whose artifacts weren't written failed above
            duration_ms = result_event.get('duration_ms')
            return c.JobOutcome(
                version=1,
                state='finished',
                session_id=session_id,
                cost_usd=cost,  # R19, contracts D10: none when the result event has no total
                own_cost_usd=own_cost,
                num_turns=max(0, int(result_event.get('num_turns') or 0)),
                duration_s=max(0.0, float(duration_ms) / 1000) if isinstance(duration_ms, int | float) else 0.0,
                artifact_keys=tuple(keys),
                warnings=tuple(warnings),
                claude_version=self.claude_version,
                result_sha256=self.result_sha256,  # R36, D48: of `result.json` as the worker wrote it
            )
        transcript_exists = session_id is not None and (self.project_dir / f'{session_id}.jsonl').is_file()
        detail = self.redactor.text('\n'.join([outcome.detail, *warnings]))
        assert outcome.reason is not None
        return c.JobOutcome(
            version=1,
            state='failed',
            reason=outcome.reason,
            detail=detail,
            session_id=session_id if transcript_exists else None,
            cost_usd=cost,
            own_cost_usd=own_cost,
            artifact_keys=tuple(keys),
            claude_version=self.claude_version,
        )

    def cleanup(self) -> None:
        if self.paths.scratch is None:
            shutil.rmtree(self.scratch, ignore_errors=True)


class Worker:
    """Reads its job file and runs the job (R5, R6, R22, D42), with its ready file (R38) and its outcome (R36). From
    M9 `sigterm`, which the worker's SIGTERM handler sets (R41, D50): set before the job is read, it ends the worker
    with 143; set before a valid result, it ends the job with its uploads, no outcome, the termination file emptied and
    143."""

    def __init__(
        self,
        config: Config,
        broker: Broker,
        storage: Storage,
        *,
        claude_version: str,
        runner: Runner | None = None,
        paths: Paths | None = None,
        claude_bin: str = 'claude',
        env: Mapping[str, str] | None = None,
        sigterm: asyncio.Event | None = None,
    ) -> None:
        self.config = config
        self.broker = broker
        self.storage = storage
        self.claude_version = claude_version
        self.runner = runner or Runner()
        self.paths = paths or Paths()
        self.claude_bin = claude_bin
        self.env = env
        self.sigterm = sigterm or asyncio.Event()

    def read_job(self, path: str) -> c.ClaudeJob | int:
        """R5, R6, D42: the job from its file, or the exit code."""
        try:
            body = Path(path).read_bytes()
        except OSError as e:
            log.error('configuration check failed: the job file: %s', e)  # R5: R2's exit
            return EXIT_CONFIG
        try:
            return c.ClaudeJob.model_validate_json(body)
        except ValidationError as e:
            log.error('the job file does not validate: %s', e)
            return EXIT_INVALID

    def write_ready(self) -> None:
        """R38: an empty file, never removed; a write that fails is logged, and the job runs on."""
        try:
            self.paths.ready_file.write_bytes(b'')
        except OSError as e:
            log.warning('writing the ready file %s failed; the job runs on: %s', self.paths.ready_file, e)

    def write_outcome(self, outcome: c.JobOutcome) -> None:
        """R36: the outcome, cut to fit, replaces what the termination file holds; a write that fails is logged, and
        the exit code stays R22's. Not after R41's SIGTERM, which empties the file instead (`empty_termination_log`)."""
        body = outcome_json(outcome)
        try:
            self.paths.termination_log.write_bytes(body)
        except OSError as e:
            log.error('writing the outcome to %s failed; the operator finds none: %s', self.paths.termination_log, e)

    def empty_termination_log(self) -> None:
        """R41, R36, D45: no outcome, and none of a job's text: the termination file is left empty; a write that fails
        is logged, and the exit stays 143."""
        try:
            self.paths.termination_log.write_bytes(b'')
        except OSError as e:
            log.error('emptying %s failed; the exit stays 143: %s', self.paths.termination_log, e)

    async def run(self) -> int:
        if self.sigterm.is_set():  # R41: a SIGTERM handled as R2's check ended
            log.warning('SIGTERM before the job was read: exiting with 143, without an outcome')
            return EXIT_SIGTERM
        job = self.read_job(self.config.job_file)  # R5, D42
        if isinstance(job, int):
            return job
        log.info('job %s (task %s, attempt %d) in %s at %s', job.job_id, job.task_id, job.attempt, job.repo, job.ref)
        cancelled = asyncio.Event()
        try:  # R30: before the ready file, so the orchestrator's repeat of a cancel (orchestrator R44) reaches it
            await self.broker.watch_task(job.task_id, job.job_id, cancel_watcher(job, cancelled))
        except Exception as e:
            log.warning("watching the task's status failed; the job runs without its cancel: %r", e)
        self.write_ready()  # R38: after the watch (R30), before the preparation
        run: JobRun | None = None
        try:
            try:
                run = JobRun(
                    job,
                    config=self.config,
                    broker=self.broker,
                    storage=self.storage,
                    claude_version=self.claude_version,
                    runner=self.runner,
                    paths=self.paths,
                    claude_bin=self.claude_bin,
                    env=self.env,
                    cancelled=cancelled,
                    sigterm=self.sigterm,
                )
                outcome = await run.execute()
            except Exception as e:
                # a bug in the worker, or no scratch dir: still exactly one outcome (R36, contracts R20)
                log.exception('the job crashed')
                reason: c.FailureReason = 'claude_error' if run is not None else 'setup'
                outcome = c.JobOutcome(
                    version=1,
                    state='failed',
                    reason=reason,
                    detail=f'the worker crashed: {e!r}',
                    claude_version=self.claude_version,
                )
            if outcome is None:  # R41, D50
                log.warning('job %s: stopped by SIGTERM; the termination file emptied, exit 143', job.job_id)
                self.empty_termination_log()
                return EXIT_SIGTERM
            log.info('job %s: %s', job.job_id, outcome.reason or outcome.state)
            self.write_outcome(outcome)  # R36: after the uploads (R20)
        finally:
            if run is not None:
                run.cleanup()
        return EXIT_FINISHED if outcome.state == 'finished' else EXIT_FAILED
