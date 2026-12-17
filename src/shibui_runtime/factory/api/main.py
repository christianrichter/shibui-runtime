"""The API's start (api R1, R2): the store's migrations, then (M3) the playbooks, then the broker's declarations, then
(M9, R31) the workers' broker account, then its own queue, then it serves. M5: before all of them, the token's check
(api R24): FACTORY_API_TOKEN set and at least 32 characters. inputs R2: the bucket is required too (a task's inputs,
and the sessions, api R26, D21); the workers' AWS credentials come from boto3's default chain, or the role
FACTORY_AWS_ROLE_ARN names (worker D41), and the S3 client is made without any call to S3 or STS. M9:
FACTORY_WORKER_AMQP_URL (R31) is read with the rest; the Kubernetes client (R32) is made without a call, and a missing
token file fails its calls, not the start. M10 (R2, D31, D32): the playbooks are the image's and, until M10's cleanup,
the mounted folders; the start reads none of the record's, which `POST /tasks` reads (R33)."""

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
from shibui_runtime.factory.api.k8s import K8sCluster
from shibui_runtime.factory.management import ManagementClient
from shibui_runtime.factory.management import ManagementUnavailableError
from shibui_runtime.factory.management import split_credentials
from shibui_runtime.factory.management import worker_login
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
WORKER_URL_VARIABLE = 'FACTORY_WORKER_AMQP_URL'  # R31
MIN_TOKEN_LENGTH = 32  # R24
DEFAULT_REGION = 'eu-central-1'
REQUIRED = (
    'DATABASE_URL',
    'AMQP_URL',
    'RABBITMQ_MANAGEMENT_URL',
    TOKEN_VARIABLE,
    'FACTORY_S3_BUCKET',
    WORKER_URL_VARIABLE,
)


def now() -> datetime:
    return datetime.now(UTC)


@dataclass(frozen=True)
class Config:
    """R1: the API's settings, from its environment. The token and the URLs, which hold the passwords, stay out of
    its repr. A variable it doesn't read, such as the switch an older chart set (D30), is ignored."""

    database_url: str = field(repr=False)
    amqp_url: str = field(repr=False)
    management_url: str = field(repr=False)
    token: str = field(repr=False)  # R24 (M5)
    worker_amqp_url: str = field(repr=False)  # R31 (M9)
    bucket: str  # inputs R2
    port: int = 8000
    playbooks_dir: Path = PLAYBOOKS_DIR  # R2 (M3)
    default_playbook: str = DEFAULT_PLAYBOOK  # R4 (M3)
    region: str = DEFAULT_REGION  # inputs R2: AWS_REGION

    @classmethod
    def from_env(cls, env: Mapping[str, str]) -> Config:
        """R1; R24: a missing, empty or short FACTORY_API_TOKEN stops the start, named and never shown; inputs R2: so
        does a missing bucket, named, and (M9) a missing FACTORY_WORKER_AMQP_URL. The AWS credentials aren't read
        here: s3_client's chain reads them (worker D41)."""
        missing = [name for name in REQUIRED if not env.get(name)]
        if missing:
            raise SystemExit(f'missing configuration: {", ".join(missing)}')
        if len(env[TOKEN_VARIABLE]) < MIN_TOKEN_LENGTH:
            raise SystemExit(f'{TOKEN_VARIABLE} must be at least {MIN_TOKEN_LENGTH} characters')
        return cls(
            database_url=env['DATABASE_URL'],
            amqp_url=env['AMQP_URL'],
            management_url=env['RABBITMQ_MANAGEMENT_URL'],
            token=env[TOKEN_VARIABLE],
            worker_amqp_url=env[WORKER_URL_VARIABLE],
            bucket=env['FACTORY_S3_BUCKET'],
            port=int(env.get('FACTORY_API_PORT') or 8000),
            playbooks_dir=Path(env.get('FACTORY_PLAYBOOKS_DIR') or PLAYBOOKS_DIR),
            default_playbook=env.get('FACTORY_DEFAULT_PLAYBOOK') or DEFAULT_PLAYBOOK,
            region=env.get('AWS_REGION') or DEFAULT_REGION,
        )


def playbooks_of(config: Config) -> tuple[dict[str, Playbook], dict[str, Playbook]]:
    """R2 (M3): the built-in playbooks and the workspace's (playbooks R1), each checked (playbooks R5); one that fails,
    a name in both directories, or a default that names none of them, stops the start. (M10, D31, D32) Returns the
    built-in directory's and, until M10's cleanup, the mounted folders apart; it reads nothing of the record, so a
    default that names a playbook only the record holds stops the start too."""
    try:
        playbooks = load_playbooks(config.playbooks_dir, workspace=WORKSPACE_PLAYBOOKS_DIR)
    except PlaybookError as e:
        raise SystemExit(f'a playbook fails its checks: {e}') from None
    if config.default_playbook not in playbooks:
        raise SystemExit(
            f'FACTORY_DEFAULT_PLAYBOOK names {config.default_playbook!r}, not one of {", ".join(sorted(playbooks))}'
        )
    builtins = {name: p for name, p in playbooks.items() if p.path.parent == config.playbooks_dir}
    mounted = {name: p for name, p in playbooks.items() if name not in builtins}
    return builtins, mounted


async def workers_account(config: Config, management: ManagementClient) -> None:
    """R31 (D28): the workers' broker account (contracts R5a), after the declarations: FACTORY_WORKER_AMQP_URL names a
    user and a password, and a user other than AMQP_URL's and the management API's, whose rights the `PUT`s would
    overwrite; then the three idempotent `PUT`s. Each failure stops the start, with a message that names no
    password."""
    logins = (split_credentials(config.amqp_url)[1], split_credentials(config.management_url)[1])
    user, password = worker_login(config.worker_amqp_url, {login[0] for login in logins if login is not None})
    try:
        await management.ensure_worker_user(user, password)
    except ManagementUnavailableError as e:
        raise SystemExit(f"the workers' broker account (R31) could not be made: {e}") from None
    log.info("the workers' broker account %s is made", user)


async def run(env: Mapping[str, str] | None = None) -> None:
    from shibui_runtime.factory.store.postgres import PgStore

    config = Config.from_env(os.environ if env is None else env)  # R24: before the store is reached
    storage = Storage(s3_client(config.region), config.bucket)  # inputs R2: a client, no call to S3
    store = await PgStore.connect(config.database_url)  # store R4
    management = ManagementClient(config.management_url)
    try:
        builtins, mounted = playbooks_of(config)  # R2: before the broker
        broker = await AmqpApiBroker.connect(config.amqp_url)  # R2: the declarations
        await workers_account(config, management)  # R31: after the declarations
        hub = EventHub(broker.bind, broker.unbind)
        broker.on_event = hub.dispatch
        broker.on_restored = hub.restored
        await broker.listen()  # R2: the API's own queue, no bindings yet
        deps = Deps(
            store,
            broker,
            hub,
            management,
            now,
            builtins,
            config.default_playbook,
            storage=storage,
            cluster=K8sCluster(),  # R32: no call before the first request's
            mounted=mounted,
        )
        await server(create_app(deps, token=config.token), config.port).serve()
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
