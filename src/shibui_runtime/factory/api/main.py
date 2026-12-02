"""The API's start (api R1, R2): the store's migrations, then (M3) the playbooks, then the broker, then it serves. M5:
before all of them, the token's check (api R24): FACTORY_API_TOKEN set and at least 32 characters. inputs R2: the
bucket and the workers' AWS credentials are required too (a task's inputs, and the sessions, api R26, D21), and the S3
client is made without any call to S3."""

from __future__ import annotations

import asyncio
import contextlib
import logging
import os
from collections.abc import Mapping
from dataclasses import dataclass
from dataclasses import field
from datetime import UTC
from datetime import datetime
from pathlib import Path
from typing import Any

import uvicorn

from shibui_runtime.factory.api.app import Deps
from shibui_runtime.factory.api.app import create_app
from shibui_runtime.factory.api.broker import AmqpApiBroker
from shibui_runtime.factory.api.events import EventHub
from shibui_runtime.factory.api.outbox import Outbox
from shibui_runtime.factory.management import ManagementClient
from shibui_runtime.factory.playbooks import DEFAULT_PLAYBOOK
from shibui_runtime.factory.playbooks import PLAYBOOKS_DIR
from shibui_runtime.factory.playbooks import WORKSPACE_PLAYBOOKS_DIR
from shibui_runtime.factory.playbooks import Playbook
from shibui_runtime.factory.playbooks import PlaybookError
from shibui_runtime.factory.playbooks import load_playbooks
from shibui_runtime.factory.storage import Storage
from shibui_runtime.factory.storage import s3_client

log = logging.getLogger(__name__)

SHUTDOWN_S = 3
TOKEN_VARIABLE = 'FACTORY_API_TOKEN'  # noqa: S105 (its name, R1, R24)
MIN_TOKEN_LENGTH = 32  # R24
# inputs R2: the bucket and the workers' credentials, which boto3 reads from the environment itself
S3_VARIABLES = ('FACTORY_S3_BUCKET', 'AWS_ACCESS_KEY_ID', 'AWS_SECRET_ACCESS_KEY')
DEFAULT_REGION = 'eu-central-1'


def now() -> datetime:
    return datetime.now(UTC)


@dataclass(frozen=True)
class Config:
    """R1: the API's settings, from its environment. The token and the URLs, which hold the passwords, stay out of
    its repr."""

    database_url: str = field(repr=False)
    amqp_url: str = field(repr=False)
    management_url: str = field(repr=False)
    token: str = field(repr=False)  # R24 (M5)
    bucket: str  # inputs R2
    port: int = 8000
    playbooks_dir: Path = PLAYBOOKS_DIR  # R2 (M3)
    default_playbook: str = DEFAULT_PLAYBOOK  # R4 (M3)
    region: str = DEFAULT_REGION  # inputs R2: AWS_REGION

    @classmethod
    def from_env(cls, env: Mapping[str, str]) -> Config:
        """R1; R24: a missing, empty or short FACTORY_API_TOKEN stops the start, named and never shown; inputs R2: so
        does a missing bucket or AWS credential, each named."""
        names = ('DATABASE_URL', 'AMQP_URL', 'RABBITMQ_MANAGEMENT_URL', TOKEN_VARIABLE, *S3_VARIABLES)
        missing = [name for name in names if not env.get(name)]
        if missing:
            raise SystemExit(f'missing configuration: {", ".join(missing)}')
        if len(env[TOKEN_VARIABLE]) < MIN_TOKEN_LENGTH:
            raise SystemExit(f'{TOKEN_VARIABLE} must be at least {MIN_TOKEN_LENGTH} characters')
        return cls(
            database_url=env['DATABASE_URL'],
            amqp_url=env['AMQP_URL'],
            management_url=env['RABBITMQ_MANAGEMENT_URL'],
            token=env[TOKEN_VARIABLE],
            bucket=env['FACTORY_S3_BUCKET'],
            port=int(env.get('FACTORY_API_PORT') or 8000),
            playbooks_dir=Path(env.get('FACTORY_PLAYBOOKS_DIR') or PLAYBOOKS_DIR),
            default_playbook=env.get('FACTORY_DEFAULT_PLAYBOOK') or DEFAULT_PLAYBOOK,
            region=env.get('AWS_REGION') or DEFAULT_REGION,
        )


def playbooks_of(config: Config) -> dict[str, Playbook]:
    """R2 (M3): the built-in playbooks and the workspace's (playbooks R1), each checked (playbooks R5); one that fails,
    a name in both directories, or a default that names none of them, stops the start."""
    try:
        playbooks = load_playbooks(config.playbooks_dir, workspace=WORKSPACE_PLAYBOOKS_DIR)
    except PlaybookError as e:
        raise SystemExit(f'a playbook fails its checks: {e}') from None
    if config.default_playbook not in playbooks:
        raise SystemExit(
            f'FACTORY_DEFAULT_PLAYBOOK names {config.default_playbook!r}, not one of {", ".join(sorted(playbooks))}'
        )
    return playbooks


async def run(env: Mapping[str, str] | None = None) -> None:
    from shibui_runtime.factory.store.postgres import PgStore

    config = Config.from_env(os.environ if env is None else env)  # R24: before the store is reached
    storage = Storage(s3_client(config.region), config.bucket)  # inputs R2: a client, no call to S3
    store = await PgStore.connect(config.database_url)  # store R4
    management = ManagementClient(config.management_url)
    try:
        playbooks = playbooks_of(config)  # R2: before the broker
        broker = await AmqpApiBroker.connect(config.amqp_url)
        hub = EventHub(broker.bind, broker.unbind)
        broker.on_event = hub.dispatch
        broker.on_restored = hub.restored
        outbox = Outbox(store, broker, now)
        app = create_app(
            Deps(store, broker, hub, management, outbox, now, playbooks, config.default_playbook, storage=storage),
            token=config.token,
        )
        await server(app, config.port).serve()
    finally:
        await management.close()
        await store.close()


def server(app: Any, port: int, host: str = '0.0.0.0') -> uvicorn.Server:  # noqa: S104
    """All interfaces of the container; from outside the cluster only the tailnet's Ingress reaches it (R1, k8s R7). An
    event stream never ends on its own (R20), so a stop cuts the open ones after SHUTDOWN_S, and the lifespan's shutdown
    runs, within the pod's 10-second grace period (k8s R2) before it is killed; without a limit uvicorn waits for every
    stream."""
    return uvicorn.Server(
        uvicorn.Config(
            app,
            host=host,
            port=port,
            log_level='info',
            access_log=False,
            timeout_graceful_shutdown=SHUTDOWN_S,
        )
    )


def main() -> int:
    logging.basicConfig(level=logging.INFO, format='%(asctime)s %(levelname)s %(name)s: %(message)s')
    for name in ('aiormq', 'aio_pika'):
        logging.getLogger(name).setLevel(logging.WARNING)
    with contextlib.suppress(KeyboardInterrupt):
        asyncio.run(run())
    return 1
