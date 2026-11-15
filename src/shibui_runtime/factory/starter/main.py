"""The starter (docs/specs/starter.md): it only counts. At each poll it reads the jobs queue's ready messages from the
management API and starts `min(ready - starting, max - running)` workers (R2, R3); each worker takes its message
itself. It never touches AMQP or the database (R9), and it makes sure the workers' broker account exists (R9a). The
rules are one set, here, on both backends, Compose's and k8s's (R12; D8, D9): the starting workers by their listed start
(R3), the deadline from their creation (R7), the stop of a worker not started after 5 minutes (R17), a launch's end with
or without an exit code (R5, R6), the takeover and the removal of finished workers (R8, D5). Once its first poll has
returned, it writes `READY_FILE`, which k8s's readiness probe looks for (R19, k8s D29)."""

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
from pathlib import Path

from shibui_runtime.factory import contracts as c
from shibui_runtime.factory.management import ManagementClient
from shibui_runtime.factory.management import ManagementUnavailableError
from shibui_runtime.factory.management import split_credentials
from shibui_runtime.factory.starter.backend import Backend
from shibui_runtime.factory.starter.backend import Worker
from shibui_runtime.factory.starter.docker import DockerCli
from shibui_runtime.factory.starter.k8s import K8sCli

log = logging.getLogger(__name__)

STARTING_S = 60.0  # D3, R3: a worker counts against the queue for its container's first 60 seconds
NOT_STARTED_S = 300.0  # R17, D9: a worker whose container hasn't started 5 minutes after its creation is stopped
CONFIG_PAUSE_S = 60.0  # R6, R17
EXIT_CONFIG = 3
BACKENDS = ('compose', 'k8s')  # R12
READY_FILE = Path('/tmp/ready')  # noqa: S108 (R19, k8s D29: the readiness probe's file, written once)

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
    backend: str = 'compose'  # R12
    k8s_job_template: str = ''
    k8s_namespace: str = ''  # empty: the pod's own, from its ServiceAccount (R12)

    @classmethod
    def from_env(cls, env: Mapping[str, str]) -> Config:
        """R1, R12."""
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
        backend = env.get('FACTORY_STARTER_BACKEND') or 'compose'
        if backend not in BACKENDS:
            raise SystemExit(f'FACTORY_STARTER_BACKEND names an unknown backend, {backend!r}: compose or k8s')
        template = env.get('FACTORY_K8S_JOB_TEMPLATE') or ''
        if backend == 'k8s' and not template:
            raise SystemExit('FACTORY_STARTER_BACKEND=k8s needs FACTORY_K8S_JOB_TEMPLATE, the worker Job template')
        return cls(
            management_url=env['RABBITMQ_MANAGEMENT_URL'],
            worker_credentials=credentials,
            pool=env.get('FACTORY_POOL') or c.DEFAULT_POOL,
            max_containers=int(env.get('FACTORY_STARTER_MAX_CONTAINERS') or 3),
            deadline_s=float(env.get('FACTORY_STARTER_DEADLINE_S') or 16_200),
            poll_s=float(env.get('FACTORY_STARTER_POLL_S') or 2),
            # R12: with k8s, FACTORY_COMPOSE_FILE isn't read
            compose_file=(env.get('FACTORY_COMPOSE_FILE') if backend == 'compose' else None) or cls.compose_file,
            backend=backend,
            k8s_job_template=template if backend == 'k8s' else '',
            k8s_namespace=(env.get('FACTORY_K8S_NAMESPACE') or '') if backend == 'k8s' else '',
        )


@dataclass
class Launch:
    task: asyncio.Task[None] | None = None


class Starter:
    def __init__(
        self,
        config: Config,
        backend: Backend,
        management: ManagementClient,
        *,
        clock: Callable[[], float] = time.monotonic,
        utcnow: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self.config = config
        self.backend = backend
        self.management = management
        self.clock = clock  # the pauses (R6, R17)
        self.utcnow = utcnow  # against the listed times (R3, R7, R17)
        self.queue = c.jobs_queue(config.pool)
        self.launches: dict[str, Launch] = {}  # its own workers, whose launch hasn't returned; the others: taken over
        self.stopping: set[str] = set()  # the names of the workers stopped, until they have finished or are gone
        self.paused_for: set[str] = set()  # its own workers whose R17 stop paused the launches, once each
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
            workers = await self.backend.workers()
        except Exception as e:
            log.error('listing the worker containers failed: %r', e)
            return 0
        now = self.utcnow()
        for worker in workers:
            if worker.finished:
                if worker.name not in self.launches:  # R8, D5: whoever started it
                    log.info('removing the finished worker %s', worker.name)
                    with contextlib.suppress(Exception):
                        await self.backend.remove(worker)
            elif worker.name not in self.stopping:
                await self._stop_if_due(worker, now)
        unfinished = {worker.name for worker in workers if not worker.finished}
        self.stopping &= unfinished
        self.paused_for &= unfinished
        running = len(unfinished | set(self.launches))  # R3, R8: whoever started them
        listed = {worker.name for worker in workers}
        starting = sum(  # R3 (M5, D8): by the start the backend lists, whoever launched them
            1
            for worker in workers
            if not worker.finished and (worker.started is None or (now - worker.started).total_seconds() < STARTING_S)
        ) + sum(1 for name in self.launches if name not in listed)  # and its own launches not listed yet
        if ready is None:
            return 0
        if self.clock() < self.paused_until:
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

    async def _stop_if_due(self, worker: Worker, now: datetime) -> None:
        """R7 from the worker's creation, a worker without a start included (M5, D8); else R17: one whose container
        hasn't started 5 minutes after its creation, which pauses the launches for 60 s when it is one of its own (D6,
        D9), before this poll counts. A worker is stopped once; a stop that fails is logged and tried at the next poll,
        and the retry doesn't pause the launches again (R17's 60 s)."""
        age = (now - worker.created).total_seconds()
        if age >= self.config.deadline_s:  # R7
            log.error(
                '%s was created %.0f s ago, past the deadline of %.0f s: stopping it; its job is lost by its lease',
                worker.name,
                age,
                self.config.deadline_s,
            )
        elif worker.started is None and age >= NOT_STARTED_S:  # R17
            reason = worker.reason or 'no reason known'
            if worker.name in self.launches and worker.name not in self.paused_for:
                self.paused_until = self.clock() + CONFIG_PAUSE_S
                self.paused_for.add(worker.name)
                log.error(
                    '%s has not started %.0f s after its creation (%s): stopping it; no launch for %.0f s',
                    worker.name,
                    age,
                    reason,
                    CONFIG_PAUSE_S,
                )
            elif worker.name in self.launches:  # its stop failed at an earlier poll, which paused the launches
                log.error(
                    '%s has not started %.0f s after its creation (%s): stopping it again',
                    worker.name,
                    age,
                    reason,
                )
            else:  # taken over (R8): it pauses nothing (D6)
                log.error(
                    '%s, taken over, has not started %.0f s after its creation (%s): stopping it',
                    worker.name,
                    age,
                    reason,
                )
        else:
            return
        self.stopping.add(worker.name)
        try:
            await self.backend.stop(worker)
        except Exception as e:
            log.error('stopping %s failed: %r', worker.name, e)
            self.stopping.discard(worker.name)

    def launch(self) -> str:
        """R4: the worker's name is the starter's own choice, so it knows each one."""
        name = f'factory-worker-{secrets.token_hex(4)}'
        launch = Launch()
        self.launches[name] = launch
        launch.task = asyncio.create_task(self._run(name))
        return name

    async def _run(self, name: str) -> None:
        try:
            end = await self.backend.launch(name, lambda line: log.info('%s | %s', name, line))  # R5
        except Exception as e:  # R6: the next launch would fail the same way
            self.paused_until = self.clock() + CONFIG_PAUSE_S
            log.error('%s: the launch failed: %r: no launch for %.0f s', name, e, CONFIG_PAUSE_S)
            return
        finally:
            self.launches.pop(name, None)
        if end.code is None:  # R5 (M5, D8): logged with the backend's reason; it pauses nothing
            log.warning('%s ended without an exit code: %s', name, end.reason or 'no reason known')
            return
        code = end.code
        meaning = EXIT_MEANINGS.get(code, 'unknown')
        if code == EXIT_CONFIG:  # R6
            self.paused_until = self.clock() + CONFIG_PAUSE_S
            log.error('%s exited %d (%s): no launch for %.0f s', name, code, meaning, CONFIG_PAUSE_S)
        else:
            log.log(logging.INFO if code in (0, 1) else logging.WARNING, '%s exited %d (%s)', name, code, meaning)


async def make_backend(config: Config) -> Backend:
    """R12: the backend FACTORY_STARTER_BACKEND names; the k8s backend's start (R12, R13) fails the starter's."""
    if config.backend == 'k8s':
        k8s = K8sCli(config.k8s_job_template, namespace=config.k8s_namespace or None, deadline_s=config.deadline_s)
        await k8s.start()
        return k8s
    return DockerCli(config.compose_file)


async def run(env: Mapping[str, str] | None = None) -> None:
    config = Config.from_env(os.environ if env is None else env)
    backend = await make_backend(config)
    management = ManagementClient(config.management_url)
    starter = Starter(config, backend, management)
    log.info(
        'starting up to %d workers for %s on %s, a deadline of %.0f s, a poll every %.0f s',
        config.max_containers,
        starter.queue,
        config.backend,
        config.deadline_s,
        config.poll_s,
    )
    try:
        await starter.poll()
        READY_FILE.touch()  # R19: the start has succeeded, whatever the first poll found
        while True:
            await asyncio.sleep(config.poll_s)
            await starter.poll()
    finally:
        await management.close()


def main() -> int:
    logging.basicConfig(level=logging.INFO, format='%(asctime)s %(levelname)s %(name)s: %(message)s')
    logging.getLogger('httpx').setLevel(logging.WARNING)
    with contextlib.suppress(KeyboardInterrupt):
        asyncio.run(run())
    return 1
