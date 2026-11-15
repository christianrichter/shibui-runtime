"""The orchestrator's start (R1) and its broker: the jobs with confirms (R20), the events without (R22), the commands
and the results consumed with a prefetch of 1 each, and the connection's loss and return (R19a). From M3: the
playbooks first, the two credentials of `FACTORY_ENV_FILE` (R40), the router's call (R32) and the workspace pin
(R39). Once the consumers run, it writes `READY_FILE`, which k8s's readiness probe looks for (R42, k8s D29)."""

from __future__ import annotations

import asyncio
import contextlib
import functools
import logging
import os
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import aio_pika
import aiormq
from pydantic import BaseModel
from pydantic import ValidationError

from shibui_runtime.factory import contracts as c
from shibui_runtime.factory.envfile import EnvFileError
from shibui_runtime.factory.envfile import read_env_file
from shibui_runtime.factory.management import split_credentials
from shibui_runtime.factory.orchestrator.core import Orchestrator
from shibui_runtime.factory.orchestrator.workspace import TOKEN_VARIABLE
from shibui_runtime.factory.orchestrator.workspace import pin_master
from shibui_runtime.factory.playbooks import PLAYBOOKS_DIR
from shibui_runtime.factory.playbooks import PlaybookError
from shibui_runtime.factory.playbooks import load_playbooks
from shibui_runtime.factory.router.call import TIMEOUT_S
from shibui_runtime.factory.router.call import RouterCall
from shibui_runtime.factory.router.call import claude_version
from shibui_runtime.factory.topology import declare_durable_queue
from shibui_runtime.factory.topology import declare_orchestrator_topology
from shibui_runtime.factory.worker.broker import amqp_message
from shibui_runtime.factory.worker.repo import Runner

log = logging.getLogger(__name__)

EVENT_PUBLISH_TIMEOUT_S = 2.0
JOB_CONFIRM_TIMEOUT_S = 30.0


OAUTH_VARIABLE = 'CLAUDE_CODE_OAUTH_TOKEN'
READY_FILE = Path('/tmp/ready')  # noqa: S108 (R42, k8s D29: the readiness probe's file, written once)


@dataclass(frozen=True)
class Config:
    """R1: the orchestrator's settings, from its environment."""

    database_url: str
    amqp_url: str
    env_file: Path
    sweep_s: float = 30.0
    playbooks_dir: Path = PLAYBOOKS_DIR
    workspace_rules: str | None = None  # R39: unset pins nothing (R1); Compose sets WORKSPACE_SHARED.md (R23, D20)
    linear_keys: tuple[str, ...] = ('GAM',)  # R36
    router_timeout_s: float = TIMEOUT_S  # R32

    @classmethod
    def from_env(cls, env: Mapping[str, str]) -> Config:
        missing = [name for name in ('DATABASE_URL', 'AMQP_URL', 'FACTORY_ENV_FILE') if not env.get(name)]
        if missing:
            raise SystemExit(f'missing configuration: {", ".join(missing)}')
        _, broker_login = split_credentials(env['AMQP_URL'])
        if broker_login is None or broker_login[0] != c.ORCHESTRATOR_USER:
            # the broker would refuse every status event's `user_id` (contracts R4a)
            raise SystemExit(f'AMQP_URL must name the user {c.ORCHESTRATOR_USER}')
        rules = env.get('FACTORY_WORKSPACE_RULES') or None
        if rules is not None:
            try:  # the path a job spec carries (contracts D8): checked at start, not in every task
                c.Workspace(commit='0' * 40, path=rules)
            except ValidationError:
                raise SystemExit(f'FACTORY_WORKSPACE_RULES is not a relative path in shibuihq: {rules!r}') from None
        keys = tuple(k.strip() for k in (env.get('FACTORY_LINEAR_KEYS') or 'GAM').split(',') if k.strip())
        return cls(
            database_url=env['DATABASE_URL'],
            amqp_url=env['AMQP_URL'],
            env_file=Path(env['FACTORY_ENV_FILE']),
            sweep_s=float(env.get('FACTORY_SWEEP_S') or 30),
            playbooks_dir=Path(env.get('FACTORY_PLAYBOOKS_DIR') or PLAYBOOKS_DIR),
            workspace_rules=rules,
            linear_keys=keys or ('GAM',),
            router_timeout_s=float(env.get('FACTORY_ROUTER_TIMEOUT_S') or TIMEOUT_S),
        )


def credentials(config: Config) -> dict[str, str]:
    """R40: `CLAUDE_CODE_OAUTH_TOKEN`, required, and `GITHUB_TOKEN`, required when FACTORY_WORKSPACE_RULES is set;
    nothing else of the file. Neither is logged."""
    required = [OAUTH_VARIABLE, *([TOKEN_VARIABLE] if config.workspace_rules else [])]
    try:
        return read_env_file(config.env_file, required)
    except EnvFileError as e:
        raise SystemExit(str(e)) from None


class AmqpPublisher:
    """The orchestrator's side of the broker, and the owner of every channel it opens. aio-pika's robust connection
    holds its channels weakly and restores after a reconnect only those still alive; a channel nothing else refers to
    is freed by the garbage collector once the connection drops, so each one is kept here, for the orchestrator's life
    (R19a; orchestrator I10 found the consumers' channels gone after a broker outage of 6 minutes)."""

    def __init__(self, connection: aio_pika.abc.AbstractRobustConnection) -> None:
        self.connection = connection
        self.up = True
        self._jobs: aio_pika.abc.AbstractChannel | None = None
        self._events_channel: aio_pika.abc.AbstractChannel | None = None
        self._events: aio_pika.abc.AbstractExchange | None = None
        self._consumers: list[aio_pika.abc.AbstractChannel] = []

    @property
    def connected(self) -> bool:
        return self.up and not self.connection.is_closed

    async def setup(self) -> tuple[aio_pika.abc.AbstractQueue, aio_pika.abc.AbstractQueue]:
        """R1: the declarations (contracts R3). Returns the commands and the results queue."""
        self._jobs = await self.connection.channel(publisher_confirms=True, on_return_raises=True)
        queues = await declare_orchestrator_topology(self._jobs)
        self._events_channel = await self.connection.channel(publisher_confirms=False)
        self._events = await self._events_channel.get_exchange(c.EVENTS_EXCHANGE, ensure=False)
        return queues

    async def consume(self, orchestrator: Orchestrator) -> None:
        """R1: `factory.commands` and `factory.results`, each on a channel of its own, kept (above)."""
        for queue_name in (c.COMMANDS_QUEUE, c.RESULTS_QUEUE):
            self._consumers.append(await consume(self.connection, queue_name, orchestrator))

    async def publish_job(self, job: c.ClaudeJob) -> None:
        assert self._jobs is not None
        confirmation = await self._jobs.default_exchange.publish(
            amqp_message(job, persistent=True), routing_key=c.jobs_queue(job.pool), timeout=JOB_CONFIRM_TIMEOUT_S
        )
        if not isinstance(confirmation, aiormq.spec.Basic.Ack):
            raise RuntimeError(f'the broker answered {confirmation!r}')

    async def publish_event(self, event: BaseModel, routing_key: str) -> None:
        assert self._events is not None
        try:
            # not mandatory: an event nobody follows is dropped, not returned
            await self._events.publish(
                amqp_message(event, persistent=False, user_id=c.ORCHESTRATOR_USER),
                routing_key=routing_key,
                mandatory=False,
                timeout=EVENT_PUBLISH_TIMEOUT_S,
            )
        except Exception as e:
            log.warning('event %s lost: %r', routing_key, e)


class AmqpDelivery:
    def __init__(self, message: aio_pika.abc.AbstractIncomingMessage) -> None:
        self.message = message
        self.body = message.body

    async def ack(self) -> None:
        await self.message.ack()

    async def reject(self, requeue: bool) -> None:
        await self.message.reject(requeue=requeue)


async def consume(
    connection: aio_pika.abc.AbstractRobustConnection, queue_name: str, orchestrator: Orchestrator
) -> aio_pika.abc.AbstractChannel:
    """R1: each queue on its own channel with a prefetch of 1; the units take turns (D1). The queue is declared on
    that channel, so the robust channel restores it, and its consumer, after a reconnect (R19a); a queue it only looks
    up (`get_queue(ensure=False)`) isn't restored, and the orchestrator would consume nothing after a broker outage.
    Returns the channel, which the caller keeps (AmqpPublisher): the connection doesn't."""
    channel = await connection.channel()
    await channel.set_qos(prefetch_count=1)
    queue = await declare_durable_queue(channel, queue_name)

    async def on_message(message: aio_pika.abc.AbstractIncomingMessage) -> None:
        await orchestrator.handle(queue_name, AmqpDelivery(message))

    await queue.consume(on_message)
    return channel


def watch_connection(
    connection: aio_pika.abc.AbstractRobustConnection, publisher: AmqpPublisher, orchestrator: Orchestrator
) -> None:
    """R19a: a lost connection stops the sweep until a fresh lease; once it is back, the next tick gives one."""

    def lost(*_: Any) -> None:
        publisher.up = False
        orchestrator.outage('the broker connection was lost')

    def back(*_: Any) -> None:
        publisher.up = True
        log.info('the broker connection is back')

    connection.close_callbacks.add(lost)
    connection.reconnect_callbacks.add(back)


async def run(env: Mapping[str, str] | None = None) -> None:
    from shibui_runtime.factory.store.postgres import PgStore

    environ = os.environ if env is None else env
    config = Config.from_env(environ)
    try:
        playbooks = load_playbooks(config.playbooks_dir)  # R1: loaded and checked before anything else
    except PlaybookError as e:
        raise SystemExit(f'a playbook fails its checks: {e}') from None
    secrets = credentials(config)
    path = environ.get('PATH', '/usr/bin:/bin')
    call = RouterCall(
        oauth_token=secrets[OAUTH_VARIABLE],
        onboarding=Path.home() / '.claude.json',  # the image's docker/claude.json (R32)
        path=path,
        timeout_s=config.router_timeout_s,
    )
    version = await claude_version(path=path)  # R26
    pin = None
    if config.workspace_rules is not None:
        pin = functools.partial(pin_master, Runner(), secrets[TOKEN_VARIABLE], str(Path.home()), path)
    log.info(
        'playbooks %s from %s; Claude Code %s; workspace rules %s',
        ', '.join(sorted(playbooks)),
        config.playbooks_dir,
        version,
        config.workspace_rules or 'unset',
    )
    store = await PgStore.connect(config.database_url)  # store R4: the migrations first
    try:
        connection = await aio_pika.connect_robust(config.amqp_url, timeout=30)
        publisher = AmqpPublisher(connection)
        await publisher.setup()
        orchestrator = Orchestrator(
            store,
            publisher,
            playbooks=playbooks,
            call=call,
            claude_version=version,
            linear_keys=config.linear_keys,
            workspace_rules=config.workspace_rules,
            pin=pin,
        )
        watch_connection(connection, publisher, orchestrator)
        await orchestrator.start()
        await publisher.consume(orchestrator)
        READY_FILE.touch()  # R42: the start has succeeded; the decisions due may take minutes
        log.info('consuming %s and %s, a sweep every %.0f s', c.COMMANDS_QUEUE, c.RESULTS_QUEUE, config.sweep_s)
        await orchestrator.take_due()  # R1, R38: after the unpublished jobs, the decisions due
        while True:
            await asyncio.sleep(config.sweep_s)
            await orchestrator.tick()
    finally:
        await store.close()


def main() -> int:
    logging.basicConfig(level=logging.INFO, format='%(asctime)s %(levelname)s %(name)s: %(message)s')
    for name in ('aiormq', 'aio_pika'):
        logging.getLogger(name).setLevel(logging.WARNING)
    with contextlib.suppress(KeyboardInterrupt):
        asyncio.run(run())
    return 1  # it runs until stopped; Compose restarts it (R23)
