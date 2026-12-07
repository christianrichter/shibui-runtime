"""The worker's start: the configuration check (worker R1 to R4), then one job, from its job file or the jobs queue
(R5 to R22, D42)."""

from __future__ import annotations

import asyncio
import logging
import os
from collections.abc import Awaitable
from collections.abc import Callable
from collections.abc import Mapping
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
    """R2: with a job file, no jobs queue is looked up (D42)."""
    return await AmqpBroker.connect(config.amqp_url, None if config.job_file else config.pool)


async def claude_version(run: Runner, claude_bin: str = 'claude') -> str:
    """`claude --version` prints e.g. `2.1.316 (Claude Code)`; `started` carries the first word."""
    result = await run([claude_bin, '--version'], timeout_s=60)
    words = result.stdout.split()
    if result.returncode != 0 or not words:
        raise SetupError(f'{claude_bin} --version exited {result.returncode}: {result.stderr.strip()[-500:]}')
    return words[0]


async def run_worker(
    env: Mapping[str, str] | None = None,
    *,
    storage_factory: StorageFactory = default_storage,
    broker_factory: BrokerFactory = default_broker,
    runner: Runner | None = None,
    paths: Paths | None = None,
    claude_bin: str = 'claude',
) -> int:
    """R2: every check passes before the job is read (R5, D42) or a message taken; a failure exits with 3."""
    env = os.environ if env is None else env
    runner = runner or Runner()
    try:
        config = Config.from_env(env)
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
            config, broker, storage, claude_version=version, runner=runner, paths=paths, claude_bin=claude_bin, env=env
        )
        return await worker.run()
    finally:
        await broker.close()


def main(**kwargs: Any) -> int:
    logging.basicConfig(level=logging.INFO, format='%(asctime)s %(levelname)s %(name)s: %(message)s')
    logging.getLogger('aiormq').setLevel(logging.WARNING)
    logging.getLogger('aio_pika').setLevel(logging.WARNING)
    logging.getLogger('botocore').setLevel(logging.WARNING)
    return asyncio.run(run_worker(**kwargs))
