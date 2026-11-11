"""The starter's Compose backend (starter D8): the worker containers by Compose's labels (R3, R8), listed as R18 says,
`docker compose run` per worker (R4, R5), `docker stop` at the deadline (R7), `docker rm -f` for a container that never
started (R17, R18) and `docker rm` for a finished one left behind (R8, D5). Its line reader and its CLI call with a
time limit serve the k8s backend too (R12, R14)."""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import re
from collections.abc import Callable
from datetime import UTC
from datetime import datetime
from typing import Any

from shibui_runtime.factory.starter.backend import LaunchEnd
from shibui_runtime.factory.starter.backend import Worker

log = logging.getLogger(__name__)

SERVICE = 'factory-worker'
DOCKER_TIMEOUT_S = 60.0  # `docker stop` waits up to the worker's 10 s stop grace period, then kills it
LINE_LIMIT = 1024 * 1024  # a worker's output line, as the reader takes it (R14: on k8s too)
FINISHED = ('exited', 'dead', 'removing')  # R18: created, running, paused and restarting count as running
_MISSING = re.compile(r'no such (object|container)', re.IGNORECASE)  # "error: no such object: <id>", Docker 29


def run_command(compose_file: str, name: str) -> list[str]:
    """R4: `--no-deps` keeps the starter from starting or recreating another service, such as rabbitmq (D4)."""
    return ['docker', 'compose', '-f', compose_file, 'run', '--rm', '--no-deps', '--name', name, SERVICE]


def config_command(compose_file: str) -> list[str]:
    """R3: Compose's own view of the file, for the project's name. `--no-env-resolution` leaves out the services' env
    files (`.env.docker`, the worker's secrets); the project's `.env` is read, as `run` reads it: the broker's and
    Postgres's passwords and the API's token (contracts R5a, store R23, api R24), which the file requires, so neither
    runs, and no worker starts, until all three are there."""
    return ['docker', 'compose', '-f', compose_file, 'config', '--no-env-resolution', '--format', 'json']


def parse_time(value: str) -> datetime | None:
    """Docker's RFC 3339 times carry nanoseconds; Python takes microseconds. The zero time means never."""
    if not value or value.startswith('0001-'):
        return None
    value = re.sub(r'(\.\d{6})\d+', r'\1', value).replace('Z', '+00:00')
    return datetime.fromisoformat(value).astimezone(UTC)


async def read_lines(stream: asyncio.StreamReader, on_line: Callable[[str], None]) -> None:
    """A worker's output, line by line, from a stream whose limit is `LINE_LIMIT`, until it ends. A line above the
    limit is dropped whole when its end has come; otherwise its first MiB is, and its rest comes as a line of its own
    (R5; R14: on k8s too)."""
    while True:
        try:
            line = await stream.readline()
        except ValueError:
            continue
        if not line:
            break
        on_line(line.decode(errors='replace').rstrip())


async def kill(proc: asyncio.subprocess.Process) -> None:
    """Kills the process and waits for it, so that its pipes close with it."""
    with contextlib.suppress(ProcessLookupError):
        proc.kill()
    await proc.wait()


async def exec_cli(*args: str, timeout_s: float, stdin: bytes | None = None) -> tuple[int, str, str]:
    """A CLI call within `timeout_s` (R12 for kubectl): one that hangs (a wedged dockerd or API server, a container
    that can't be killed) is killed and raises, so the poll goes on (R7, R8 work only while it does). A cancelled call
    is killed too."""
    proc = await asyncio.create_subprocess_exec(
        *args,
        stdin=asyncio.subprocess.DEVNULL if stdin is None else asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    try:
        out, err = await asyncio.wait_for(proc.communicate(stdin), timeout_s)
    except TimeoutError:
        await kill(proc)
        raise RuntimeError(f'`{" ".join(args)}` did not return within {timeout_s:.0f} s') from None
    except asyncio.CancelledError:
        await kill(proc)
        raise
    assert proc.returncode is not None
    return proc.returncode, out.decode(errors='replace'), err.decode(errors='replace')


class DockerCli:
    def __init__(self, compose_file: str, project: str | None = None, *, timeout_s: float = DOCKER_TIMEOUT_S) -> None:
        self.compose_file = compose_file
        self._project = project or None
        self.timeout_s = timeout_s

    async def project(self) -> str:
        """R3: the project whose workers it counts, as Compose names it for the compose file, the same way it names
        the project of each `docker compose run` (`COMPOSE_PROJECT_NAME`, else the file's top-level `name`, `factory`,
        api D13, else the directory), kept once Compose has named it. A failing `config`, or an answer that names no
        project, raises and keeps nothing, so the poll that asked logs it and starts nothing, and the next poll asks
        again."""
        if self._project is None:
            out = await self._run(*config_command(self.compose_file))
            try:
                answer = json.loads(out)
            except ValueError:
                raise RuntimeError(f'`docker compose config` printed no JSON: {out[:200]!r}') from None
            name = answer.get('name') if isinstance(answer, dict) else None
            if not isinstance(name, str) or not name:
                raise RuntimeError(f'`docker compose config` of {self.compose_file} names no project')
            self._project = name
        return self._project

    async def _exec(self, *args: str) -> tuple[int, str, str]:
        return await exec_cli(*args, timeout_s=self.timeout_s)

    async def _run(self, *args: str) -> str:
        code, out, err = await self._exec(*args)
        if code != 0:
            raise RuntimeError(f'`{" ".join(args)}` exited {code}: {err.strip()}')
        return out

    async def workers(self) -> list[Worker]:
        ids = (
            await self._run(
                'docker',
                'ps',
                '--all',
                '--quiet',
                '--no-trunc',
                '--filter',
                f'label=com.docker.compose.project={await self.project()}',
                '--filter',
                f'label=com.docker.compose.service={SERVICE}',
            )
        ).split()
        if not ids:
            return []
        # a container that went between the two calls (`--rm` at a job's end): `inspect` exits 1, names it on stderr
        # and prints the others. It prints what it found for any other error too (`[]` when dockerd doesn't answer):
        # only an exit whose every error names a missing object is taken, or running workers would go uncounted (R3)
        code, out, err = await self._exec('docker', 'inspect', *ids)
        errors = [line for line in err.splitlines() if line.strip()]
        if code != 0 and not (errors and all(_MISSING.search(line) for line in errors)):
            raise RuntimeError(f'`docker inspect` exited {code}: {err.strip()}')
        try:
            found = json.loads(out)
        except ValueError:
            raise RuntimeError(f'`docker inspect` printed no JSON: {out[:200]!r}') from None
        if code != 0:
            log.debug('`docker inspect`: %s', err.strip())
        return [self._worker(data) for data in found]

    @staticmethod
    def _worker(data: dict[str, Any]) -> Worker:
        """R18: a container's creation, its start (empty for one that never started) and its state."""
        name = str(data.get('Name', '')).lstrip('/')
        created = parse_time(str(data.get('Created', '')))
        if created is None:
            raise RuntimeError(f'`docker inspect` gives {name or data.get("Id")} no creation time')
        state = data.get('State') or {}
        status = str(state.get('Status', ''))
        started = parse_time(str(state.get('StartedAt', '')))
        finished = status in FINISHED
        code = state.get('ExitCode')
        return Worker(
            name=name,
            created=created,
            started=started,
            finished=finished,
            exit_code=code if finished and isinstance(code, int) else None,
            reason='' if started is not None else f'its container never started (`{status}`)',
            id=str(data['Id']),
        )

    async def launch(self, name: str, on_line: Callable[[str], None]) -> LaunchEnd:
        # its own session: a signal to the starter's process group never reaches the compose client (starter R8)
        proc = await asyncio.create_subprocess_exec(
            *run_command(self.compose_file, name),
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.STDOUT,
            start_new_session=True,
            limit=LINE_LIMIT,
        )
        assert proc.stdout is not None
        await read_lines(proc.stdout, on_line)
        return LaunchEnd(await proc.wait())

    async def stop(self, worker: Worker) -> None:
        """R7, R17, R18: `docker stop` leaves a container that never started (`created`) where it is, still counted as
        running, and the loop stops a worker once; so such a one is removed (Christian, Nov 10 2026, while shaping)."""
        if worker.started is None:
            await self._run('docker', 'rm', '-f', worker.id)
        else:
            await self._run('docker', 'stop', worker.id)

    async def remove(self, worker: Worker) -> None:
        await self._run('docker', 'rm', worker.id)
