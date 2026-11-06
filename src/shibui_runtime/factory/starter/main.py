"""The starter (docs/specs/starter.md): it only counts. At each poll it reads the jobs queue's ready messages from the
management API and starts `min(ready - starting, max - running)` workers (R2, R3); each worker takes its message
itself. It never touches AMQP or the database (R9), and it makes sure the workers' broker account exists (R9a)."""

from __future__ import annotations

import asyncio
import contextlib
import logging
import os
import secrets
import time
from collections.abc import Callable
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC
from datetime import datetime

from shibui_runtime.factory import contracts as c
from shibui_runtime.factory.management import ManagementClient
from shibui_runtime.factory.management import ManagementUnavailableError
from shibui_runtime.factory.management import split_credentials
from shibui_runtime.factory.starter.docker import Docker
from shibui_runtime.factory.starter.docker import DockerCli

log = logging.getLogger(__name__)

STARTING_S = 60.0  # D3: a container it started counts against the queue for its first 60 seconds
CONFIG_PAUSE_S = 60.0  # R6
EXIT_CONFIG = 3

# worker R22
EXIT_MEANINGS = {
    0: '`finished` sent, or the queue was empty',
    1: '`failed` sent, or `docker compose` itself failed: its output above says which',
    2: 'the job spec did not validate and was dead-lettered',
    3: 'the configuration check failed; no message was taken',
    4: (
        'the broker did not confirm `started` or the final message, '
        'or failed while the job message was taken or rejected'
    ),
    137: 'killed (SIGKILL)',
    143: 'stopped (SIGTERM)',
}


@dataclass(frozen=True)
class Config:
    management_url: str
    worker_credentials: tuple[str, str]  # R9a: the user and password of the workers' `AMQP_URL`
    pool: str = c.DEFAULT_POOL
    max_containers: int = 3
    deadline_s: float = 16_200.0
    poll_s: float = 2.0
    compose_file: str = '/home/richter/work/shibui/runtime/docker/docker-compose.yml'

    @classmethod
    def from_env(cls, env: Mapping[str, str]) -> Config:
        """R1."""
        missing = [name for name in ('RABBITMQ_MANAGEMENT_URL', 'FACTORY_WORKER_AMQP_URL') if not env.get(name)]
        if missing:
            raise SystemExit(f'missing configuration: {", ".join(missing)}')
        _, credentials = split_credentials(env['FACTORY_WORKER_AMQP_URL'])
        if credentials is None or not credentials[1]:
            raise SystemExit('FACTORY_WORKER_AMQP_URL names no user and password')
        _, management = split_credentials(env['RABBITMQ_MANAGEMENT_URL'])
        privileged = {c.ORCHESTRATOR_USER, *(management[:1] if management else ())}
        if credentials[0] in privileged:  # R9a would strip that user's own rights
            raise SystemExit(f'FACTORY_WORKER_AMQP_URL names the privileged user {credentials[0]}')
        return cls(
            management_url=env['RABBITMQ_MANAGEMENT_URL'],
            worker_credentials=credentials,
            pool=env.get('FACTORY_POOL') or c.DEFAULT_POOL,
            max_containers=int(env.get('FACTORY_STARTER_MAX_CONTAINERS') or 3),
            deadline_s=float(env.get('FACTORY_STARTER_DEADLINE_S') or 16_200),
            poll_s=float(env.get('FACTORY_STARTER_POLL_S') or 2),
            compose_file=env.get('FACTORY_COMPOSE_FILE') or cls.compose_file,
        )


@dataclass
class Launch:
    started: float  # time.monotonic()
    task: asyncio.Task[None] | None = None


class Starter:
    def __init__(
        self,
        config: Config,
        docker: Docker,
        management: ManagementClient,
        *,
        clock: Callable[[], float] = time.monotonic,
        utcnow: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self.config = config
        self.docker = docker
        self.management = management
        self.clock = clock
        self.utcnow = utcnow
        self.queue = c.jobs_queue(config.pool)
        self.launches: dict[str, Launch] = {}  # its own workers whose `docker compose run` hasn't returned
        self.stopping: set[str] = set()
        self.paused_until = 0.0

    async def ready(self) -> int | None:
        """R2: a queue that doesn't exist counts 0; a management API that doesn't answer gives None."""
        try:
            info = await self.management.queue(self.queue)
        except ManagementUnavailableError as e:
            log.warning('%s: nothing starts this poll', e)
            return None
        return info.messages_ready if info is not None else 0

    async def ensure_worker_user(self) -> bool:
        """R9a: before every launch, so a broker replaced under the starter gets it at the next one."""
        try:
            await self.management.ensure_worker_user(*self.config.worker_credentials)
        except ManagementUnavailableError as e:
            log.warning('the worker account: %s: nothing starts this poll', e)
            return False
        return True

    async def poll(self) -> int:
        """One poll; returns the workers it started."""
        ready = await self.ready()
        try:
            containers = await self.docker.workers()
        except Exception as e:
            log.error('listing the worker containers failed: %r', e)
            return 0
        now = self.utcnow()
        for container in containers:
            if container.exited and container.name not in self.launches:  # R8
                log.info('removing the exited worker container %s', container.name)
                with contextlib.suppress(Exception):
                    await self.docker.remove(container.id)
            elif container.running and container.started_at is not None and container.id not in self.stopping:
                age = (now - container.started_at).total_seconds()
                if age >= self.config.deadline_s:  # R7
                    log.error(
                        '%s has run %.0f s, past the deadline of %.0f s: stopping it; its job is lost by its lease',
                        container.name,
                        age,
                        self.config.deadline_s,
                    )
                    self.stopping.add(container.id)
                    try:
                        await self.docker.stop(container.id)
                    except Exception as e:
                        log.error('stopping %s failed: %r', container.name, e)
                        self.stopping.discard(container.id)
        self.stopping &= {ct.id for ct in containers if ct.running}
        running = len({ct.name for ct in containers if ct.running} | set(self.launches))  # R3, R8: whoever started them
        clock = self.clock()
        starting = sum(1 for launch in self.launches.values() if clock - launch.started < STARTING_S)
        if ready is None:
            return 0
        if clock < self.paused_until:
            return 0
        count = min(ready - starting, self.config.max_containers - running)
        if count > 0 and not await self.ensure_worker_user():
            return 0
        if self.clock() < self.paused_until:  # R6: a worker exited with 3 during the account's calls
            return 0
        for _ in range(max(0, count)):
            self.launch()
        if count > 0:
            log.info('%d ready, %d starting, %d running: starting %d', ready, starting, running, count)
        return max(0, count)

    def launch(self) -> str:
        """R4: the container's name is the starter's own choice, so it knows each one."""
        name = f'factory-worker-{secrets.token_hex(4)}'
        launch = Launch(self.clock())
        self.launches[name] = launch
        launch.task = asyncio.create_task(self._run(name))
        return name

    async def _run(self, name: str) -> None:
        try:
            code = await self.docker.launch(name, lambda line: log.info('%s | %s', name, line))  # R5
        except Exception as e:
            log.error('%s: `docker compose run` failed: %r', name, e)
            return
        finally:
            self.launches.pop(name, None)
        meaning = EXIT_MEANINGS.get(code, 'unknown')
        if code == EXIT_CONFIG:  # R6
            self.paused_until = self.clock() + CONFIG_PAUSE_S
            log.error('%s exited %d (%s): no launch for %.0f s', name, code, meaning, CONFIG_PAUSE_S)
        else:
            log.log(logging.INFO if code in (0, 1) else logging.WARNING, '%s exited %d (%s)', name, code, meaning)


async def run(env: Mapping[str, str] | None = None) -> None:
    config = Config.from_env(os.environ if env is None else env)
    management = ManagementClient(config.management_url)
    starter = Starter(config, DockerCli(config.compose_file), management)
    log.info(
        'starting up to %d workers for %s, a deadline of %.0f s, a poll every %.0f s',
        config.max_containers,
        starter.queue,
        config.deadline_s,
        config.poll_s,
    )
    try:
        while True:
            await starter.poll()
            await asyncio.sleep(config.poll_s)
    finally:
        await management.close()


def main() -> int:
    logging.basicConfig(level=logging.INFO, format='%(asctime)s %(levelname)s %(name)s: %(message)s')
    logging.getLogger('httpx').setLevel(logging.WARNING)
    with contextlib.suppress(KeyboardInterrupt):
        asyncio.run(run())
    return 1
