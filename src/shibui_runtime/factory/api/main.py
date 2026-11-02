"""The API's start (api R1, R2): the store's migrations, then the broker, then it serves."""

from __future__ import annotations

import asyncio
import contextlib
import logging
import os
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

import uvicorn

from shibui_runtime.factory.api.app import Deps
from shibui_runtime.factory.api.app import create_app
from shibui_runtime.factory.api.broker import AmqpApiBroker
from shibui_runtime.factory.api.events import EventHub
from shibui_runtime.factory.api.outbox import Outbox
from shibui_runtime.factory.management import ManagementClient
from shibui_runtime.factory.orchestrator.core import utcnow

log = logging.getLogger(__name__)

SHUTDOWN_S = 3


@dataclass(frozen=True)
class Config:
    database_url: str
    amqp_url: str
    management_url: str
    port: int = 8000

    @classmethod
    def from_env(cls, env: Mapping[str, str]) -> Config:
        names = ('DATABASE_URL', 'AMQP_URL', 'RABBITMQ_MANAGEMENT_URL')
        missing = [name for name in names if not env.get(name)]
        if missing:
            raise SystemExit(f'missing configuration: {", ".join(missing)}')
        return cls(
            env['DATABASE_URL'],
            env['AMQP_URL'],
            env['RABBITMQ_MANAGEMENT_URL'],
            int(env.get('FACTORY_API_PORT') or 8000),
        )


async def run(env: Mapping[str, str] | None = None) -> None:
    from shibui_runtime.factory.store.postgres import PgStore

    config = Config.from_env(os.environ if env is None else env)
    store = await PgStore.connect(config.database_url)  # store R4
    management = ManagementClient(config.management_url)
    try:
        broker = await AmqpApiBroker.connect(config.amqp_url)
        hub = EventHub(broker.bind, broker.unbind)
        broker.on_event = hub.dispatch
        broker.on_restored = hub.restored
        outbox = Outbox(store, broker, utcnow)
        app = create_app(Deps(store, broker, hub, management, outbox, utcnow))
        await server(app, config.port).serve()
    finally:
        await management.close()
        await store.close()


def server(app: Any, port: int, host: str = '0.0.0.0') -> uvicorn.Server:  # noqa: S104
    """All interfaces of the container; Compose publishes the port on 127.0.0.1 only (D2, R21). An event stream never
    ends on its own (R20), so a stop cuts the open ones after SHUTDOWN_S, and the lifespan's shutdown runs, within
    Docker's 10 seconds before it kills the container; without a limit uvicorn waits for every stream."""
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
