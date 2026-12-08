"""The worker's start: from M8 the alive file, touched from the very start until the worker exits (worker R37, D46),
the configuration check (R1 to R4), then one job, from its job file (R5 to R22, D42)."""

from __future__ import annotations

import asyncio
import contextlib
import logging
import os
from collections.abc import Awaitable
from collections.abc import Callable
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from shibui_runtime.factory.proc import Runner
from shibui_runtime.factory.storage import Storage
from shibui_runtime.factory.storage import StorageError
from shibui_runtime.factory.storage import s3_client
from shibui_runtime.factory.worker.broker import AmqpBroker
from shibui_runtime.factory.worker.broker import Broker
from shibui_runtime.factory.worker.config import Config
from shibui_runtime.factory.worker.config import ConfigError
from shibui_runtime.factory.worker.job import EXIT_CONFIG
from shibui_runtime.factory.worker.job import Paths
from shibui_runtime.factory.worker.job import Worker
from shibui_runtime.factory.worker.repo import SetupError
from shibui_runtime.factory.worker.repo import configure_git

log = logging.getLogger(__name__)

StorageFactory = Callable[[Config], Storage]
BrokerFactory = Callable[[Config], Awaitable[Broker]]


def default_storage(config: Config) -> Storage:
    try:
        client = s3_client(config.region)
    except Exception as e:  # botocore's, e.g. ProfileNotFound for an AWS_PROFILE that doesn't exist: R2, exit 3
        raise StorageError(f'the S3 client: {e}') from e
    return Storage(client, config.bucket)


async def default_broker(config: Config) -> Broker:
    """R2: the broker answers and has `factory.results-in` and `factory.events`."""
    return await AmqpBroker.connect(config.amqp_url)


async def claude_version(run: Runner, claude_bin: str = 'claude') -> str:
    """`claude --version` prints e.g. `2.1.316 (Claude Code)`; `started` carries the first word."""
    result = await run([claude_bin, '--version'], timeout_s=60)
    words = result.stdout.split()
    if result.returncode != 0 or not words:
        raise SetupError(f'{claude_bin} --version exited {result.returncode}: {result.stderr.strip()[-500:]}')
    return words[0]


class AliveFile:
    """R37, D46: the alive file, touched from a task of the event loop, so that a worker whose loop is blocked stops
    touching it and the liveness probe ends it (k8s R4). A touch that fails is logged, and the next one is tried at
    the next interval."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self._task: asyncio.Task[None] | None = None

    def touch(self) -> None:
        """Creates the file if it is missing and sets its modification time to now."""
        try:
            self.path.touch()
        except OSError as e:
            log.warning('touching the alive file %s failed: %s', self.path, e)

    def start(self, interval_s: float) -> None:
        self._task = asyncio.create_task(self._loop(interval_s), name='alive-file')

    async def _loop(self, interval_s: float) -> None:
        while True:
            await asyncio.sleep(interval_s)
            self.touch()

    async def stop(self) -> None:
        if self._task is not None:
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._task
            self._task = None


async def run_worker(
    env: Mapping[str, str] | None = None,
    *,
    storage_factory: StorageFactory = default_storage,
    broker_factory: BrokerFactory = default_broker,
    runner: Runner | None = None,
    paths: Paths | None = None,
    claude_bin: str = 'claude',
) -> int:
    """R2: every check passes before the job is read (R5, D42); a failure exits with 3. R37: the alive file is touched
    from the start, before R2's check, and every `heartbeat_s` from right after the configuration is read (which does
    no I/O) until the worker exits, whatever its exit code."""
    paths = paths or Paths()
    alive = AliveFile(paths.alive_file)
    alive.touch()
    try:
        env = os.environ if env is None else env
        runner = runner or Runner()
        try:
            config = Config.from_env(env)
            alive.start(config.heartbeat_s)
            storage = storage_factory(config)
            await storage.check()
            version = await claude_version(runner, claude_bin)
            await configure_git(runner, config)  # R4, D40
        except (ConfigError, StorageError, SetupError) as e:
            log.error('configuration check failed: %s', e)
            return EXIT_CONFIG
        try:
            broker = await broker_factory(config)
        except Exception as e:
            log.error('configuration check failed: the broker does not answer, or lacks what the worker uses: %r', e)
            return EXIT_CONFIG
        try:
            worker = Worker(
                config,
                broker,
                storage,
                claude_version=version,
                runner=runner,
                paths=paths,
                claude_bin=claude_bin,
                env=env,
            )
            return await worker.run()
        finally:
            await broker.close()
    finally:
        await alive.stop()


def main(**kwargs: Any) -> int:
    logging.basicConfig(level=logging.INFO, format='%(asctime)s %(levelname)s %(name)s: %(message)s')
    logging.getLogger('aiormq').setLevel(logging.WARNING)
    logging.getLogger('aio_pika').setLevel(logging.WARNING)
    logging.getLogger('botocore').setLevel(logging.WARNING)
    return asyncio.run(run_worker(**kwargs))
