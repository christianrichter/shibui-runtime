"""The Linear adapter's start (docs/specs/linear.md R1, R2, D1, D18): `python -m shibui_runtime.factory.linear`.

R2's order: the record, which waits for Postgres and runs the store's migrations (store R4); the first start (R37);
then the endpoint, and the worker once the endpoint serves. Neither Linear nor the API is called before a delivery can
be taken, and neither has to answer: a delivery is stored without them. One process, one asyncio loop (D18): uvicorn's
server and the worker are tasks of it, and the webhook wakes the worker and hands it the released prompts (R18b). A
SIGTERM stops the server; then the worker is cancelled, the clients and the record are closed, and the exit is 0. A
worker that ends by itself, by an exception or a return, is logged with its error and stops the server, and the exit
is 1.

This is the one module of the adapter that reads the environment (R1); no secret, token, request body or header is
logged.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import math
import os
import signal
from collections.abc import Iterator
from collections.abc import Mapping
from dataclasses import dataclass
from dataclasses import field
from types import FrameType
from typing import Any

import uvicorn

from shibui_runtime.factory.api_client import ApiClient
from shibui_runtime.factory.linear.client import TIMEOUT_S
from shibui_runtime.factory.linear.client import LinearClient
from shibui_runtime.factory.linear.webhook import create_app
from shibui_runtime.factory.linear.worker import POLL_S
from shibui_runtime.factory.linear.worker import SWEEP_S
from shibui_runtime.factory.linear.worker import Worker
from shibui_runtime.factory.linear.worker import utcnow

log = logging.getLogger(__name__)

PORT = 8010  # R1, R45
SHUTDOWN_S = 3
REQUIRED = (
    'DATABASE_URL',
    'FACTORY_API_URL',
    'LINEAR_CLIENT_ID',
    'LINEAR_CLIENT_SECRET',
    'LINEAR_WEBHOOK_SECRET',
    'LINEAR_OWNER_ID',
    'FACTORY_API_TOKEN',  # M5: the API's token (R1, R48)
)


@dataclass(frozen=True)
class Config:
    """R1: the adapter's settings, from its environment. The secrets, the API's token (R48) and the database URL with
    its password stay out of its repr."""

    database_url: str = field(repr=False)
    api_url: str
    api_token: str = field(repr=False)
    client_id: str = field(repr=False)
    client_secret: str = field(repr=False)
    webhook_secret: str = field(repr=False)
    owner_id: str = field(repr=False)
    port: int = PORT
    poll_s: float = POLL_S
    sweep_s: float = SWEEP_S

    @classmethod
    def from_env(cls, env: Mapping[str, str]) -> Config:
        """R1: a missing required variable, or a bad value, exits non-zero and names it, never its value."""
        missing = [name for name in REQUIRED if not env.get(name)]
        if missing:
            raise SystemExit(f'missing configuration: {", ".join(missing)}')
        return cls(
            database_url=env['DATABASE_URL'],
            api_url=env['FACTORY_API_URL'],
            api_token=env['FACTORY_API_TOKEN'],
            client_id=env['LINEAR_CLIENT_ID'],
            client_secret=env['LINEAR_CLIENT_SECRET'],
            webhook_secret=env['LINEAR_WEBHOOK_SECRET'],
            owner_id=env['LINEAR_OWNER_ID'],
            port=_positive_int(env, 'FACTORY_LINEAR_PORT', PORT),
            poll_s=_positive_number(env, 'FACTORY_LINEAR_POLL_S', POLL_S),
            sweep_s=_positive_number(env, 'FACTORY_LINEAR_SWEEP_S', SWEEP_S),
        )


def _positive_int(env: Mapping[str, str], name: str, default: int) -> int:
    value = env.get(name)
    if not value:
        return default
    try:
        number = int(value)
    except ValueError:
        raise SystemExit(f'{name} must be a positive integer') from None
    if number <= 0:
        raise SystemExit(f'{name} must be a positive integer')
    return number


def _positive_number(env: Mapping[str, str], name: str, default: float) -> float:
    value = env.get(name)
    if not value:
        return default
    try:
        number = float(value)
    except ValueError:
        raise SystemExit(f'{name} must be a positive number of seconds') from None
    if not math.isfinite(number) or number <= 0:
        raise SystemExit(f'{name} must be a positive number of seconds')
    return number


def server(app: Any, port: int, host: str = '0.0.0.0') -> uvicorn.Server:  # noqa: S104
    """All interfaces of the container; the operator's Funnel Ingress publishes only the webhook's path (R45, R47). No
    access log, and uvicorn's own logging left to the root logger (`main`)."""
    return uvicorn.Server(
        uvicorn.Config(
            app,
            host=host,
            port=port,
            log_level='info',
            log_config=None,
            access_log=False,
            timeout_graceful_shutdown=SHUTDOWN_S,
        )
    )


@contextlib.contextmanager
def _stop_on_signals(server: uvicorn.Server) -> Iterator[None]:
    """uvicorn handles SIGINT and SIGTERM while it serves, and raises the signal it caught again once it has stopped,
    to the handler that was there before; Python's default for SIGTERM would end the process there, before the
    worker is cancelled and the clients closed. So that handler is this one, which only stops the server."""

    def stop(signum: int, frame: FrameType | None) -> None:
        server.should_exit = True

    signals = (signal.SIGINT, signal.SIGTERM)
    previous = {signum: signal.signal(signum, stop) for signum in signals}
    try:
        yield
    finally:
        for signum, handler in previous.items():
            signal.signal(signum, handler)


async def serve(worker: Worker, server: uvicorn.Server) -> bool:
    """R2, D18: the server, and the worker once the server serves, as tasks of one loop, until the server stops (a
    SIGTERM); then the worker is cancelled, and the answer is False. A worker that ends by itself, by an exception or a
    return, which it never should, is logged with its error and stops the server, and the answer is True: the service
    then exits non-zero (`main`)."""
    with _stop_on_signals(server):
        serving = asyncio.create_task(server.serve())
        working: asyncio.Task[None] | None = None
        try:
            while not server.started:
                if serving.done():
                    await serving
                    return False
                await asyncio.sleep(0.05)
            working = asyncio.create_task(worker.run())

            def ended(task: asyncio.Task[None]) -> None:
                if not task.cancelled():
                    log.error('the worker ended by itself: the service stops', exc_info=task.exception())
                    server.should_exit = True

            working.add_done_callback(ended)
            await serving
        finally:
            if working is not None and not working.done():
                working.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await working
            if not serving.done():
                server.should_exit = True
                await serving
    return working is not None and not working.cancelled()


async def run(env: Mapping[str, str] | None = None) -> bool:
    """R1, R2: the service, until it stops; whether its worker ended by itself (`serve`)."""
    from shibui_runtime.factory.linear.record.postgres import PgLinearRecord

    config = Config.from_env(os.environ if env is None else env)
    record = await PgLinearRecord.connect(config.database_url)  # R2, store R4: Postgres not answering fails the start
    linear = LinearClient(config.client_id, config.client_secret)
    api = ApiClient(config.api_url, token=config.api_token, source='linear', timeout=TIMEOUT_S)  # R7, R10, R48
    try:
        worker = Worker(
            linear=linear, api=api, record=record, owner=config.owner_id, poll_s=config.poll_s, sweep_s=config.sweep_s
        )
        await worker.start()  # R37
        app = create_app(record, worker.wake, utcnow, config.webhook_secret, released=worker.released)  # R18b
        log.info(
            'the webhook on port %d, a tick every %g s, a sweep every %g s',
            config.port,
            config.poll_s,
            config.sweep_s,
        )
        return await serve(worker, server(app, config.port))
    finally:
        await linear.close()
        await api.close()
        await record.close()
        log.info('stopped')


def main() -> int:
    logging.basicConfig(level=logging.INFO, format='%(asctime)s %(levelname)s %(name)s: %(message)s')
    for name in ('httpx', 'uvicorn.access'):  # R1: no line per request
        logging.getLogger(name).setLevel(logging.WARNING)
    with contextlib.suppress(KeyboardInterrupt):  # an interrupt before the server serves, at the start
        if asyncio.run(run()):
            log.error('the service stopped because its worker ended: exit 1')
            return 1
    return 0
