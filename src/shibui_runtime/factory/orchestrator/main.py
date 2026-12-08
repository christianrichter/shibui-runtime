"""The orchestrator's start (R1) and its broker: the events without confirms (R22), the commands and the results
consumed with a prefetch of 1 each, and the connection's loss and return (R19a). From M3: the playbooks first, the
router's credential from `FACTORY_ENV_FILE` (R40) and the router's call (R32). From M7: the workers' broker account
after the declarations (R45, D38), the `FactoryJob`s through the Kubernetes client (D35, D39) and the sync call (R43).
Once the consumers run and the sync call's server listens, it writes `READY_FILE`, which k8s's readiness probe looks
for (R42, k8s D29). From M8 its bucket, region and AWS role (R1, D43): nothing of S3 is built before the ready file;
then one `HeadBucket` in the background, its result only logged, and R46's client built at its first read."""

from __future__ import annotations

import asyncio
import contextlib
import functools
import logging
import os
from collections.abc import Callable
from collections.abc import Mapping
from dataclasses import dataclass
from dataclasses import field
from pathlib import Path
from typing import Any

import aio_pika
from pydantic import BaseModel

from shibui_runtime.factory import contracts as c
from shibui_runtime.factory.envfile import CLAUDE_CREDENTIALS
from shibui_runtime.factory.envfile import EnvFileError
from shibui_runtime.factory.envfile import claude_credential
from shibui_runtime.factory.envfile import read_env_file
from shibui_runtime.factory.management import ManagementClient
from shibui_runtime.factory.management import ManagementUnavailableError
from shibui_runtime.factory.management import split_credentials
from shibui_runtime.factory.orchestrator.core import Orchestrator
from shibui_runtime.factory.orchestrator.k8s import K8sFactoryJobs
from shibui_runtime.factory.orchestrator.sync import SYNC_PORT
from shibui_runtime.factory.orchestrator.sync import create_sync_app
from shibui_runtime.factory.orchestrator.sync import serving
from shibui_runtime.factory.playbooks import PLAYBOOKS_DIR
from shibui_runtime.factory.playbooks import WORKSPACE_PLAYBOOKS_DIR
from shibui_runtime.factory.playbooks import PlaybookError
from shibui_runtime.factory.playbooks import load_playbooks
from shibui_runtime.factory.router.call import TIMEOUT_S
from shibui_runtime.factory.router.call import RouterCall
from shibui_runtime.factory.router.call import claude_version
from shibui_runtime.factory.storage import ROLE_VARIABLE
from shibui_runtime.factory.storage import LazyStorage
from shibui_runtime.factory.storage import Storage
from shibui_runtime.factory.storage import limited_s3_client
from shibui_runtime.factory.topology import declare_durable_queue
from shibui_runtime.factory.topology import declare_orchestrator_topology

log = logging.getLogger(__name__)

EVENT_PUBLISH_TIMEOUT_S = 2.0

READY_FILE = Path('/tmp/ready')  # noqa: S108 (R42, k8s D29: the readiness probe's file, written once)
DEFAULT_REGION = 'eu-central-1'  # R1: AWS_REGION's, as the worker's and the API's

# R1: each one missing or empty stops the start
REQUIRED = (
    'DATABASE_URL',
    'AMQP_URL',
    'FACTORY_ENV_FILE',
    'FACTORY_OPERATOR_TOKEN',
    'RABBITMQ_MANAGEMENT_URL',
    'FACTORY_WORKER_AMQP_URL',
    'FACTORY_S3_BUCKET',
)


@dataclass(frozen=True)
class Config:
    """R1: the orchestrator's settings, from its environment. The operator's token, the management URL and the
    workers' credentials stay out of its repr; the database's and the broker's URLs, which hold passwords too, are in
    it."""

    database_url: str
    amqp_url: str
    env_file: Path
    operator_token: str = field(repr=False)  # R43
    management_url: str = field(repr=False)  # R45
    worker_credentials: tuple[str, str] = field(repr=False)  # R45
    bucket: str  # R1, R46, D43
    region: str = DEFAULT_REGION  # R1: AWS_REGION
    role_arn: str = ''  # R1: FACTORY_AWS_ROLE_ARN, the role assumed with the default chain's credentials (worker D41)
    sweep_s: float = 30.0
    playbooks_dir: Path = PLAYBOOKS_DIR
    linear_keys: tuple[str, ...] = ()  # R36, D34: no default
    router_timeout_s: float = TIMEOUT_S  # R32

    @classmethod
    def from_env(cls, env: Mapping[str, str]) -> Config:
        missing = [name for name in REQUIRED if not env.get(name)]
        if missing:
            raise SystemExit(f'missing configuration: {", ".join(missing)}')
        _, broker_login = split_credentials(env['AMQP_URL'])
        if broker_login is None or broker_login[0] != c.ORCHESTRATOR_USER:
            # the broker would refuse every status event's `user_id` (contracts R4a)
            raise SystemExit(f'AMQP_URL must name the user {c.ORCHESTRATOR_USER}')
        keys = tuple(k.strip() for k in env.get('FACTORY_LINEAR_KEYS', '').split(',') if k.strip())
        return cls(
            database_url=env['DATABASE_URL'],
            amqp_url=env['AMQP_URL'],
            env_file=Path(env['FACTORY_ENV_FILE']),
            operator_token=env['FACTORY_OPERATOR_TOKEN'],
            management_url=env['RABBITMQ_MANAGEMENT_URL'],
            worker_credentials=worker_credentials(env),
            bucket=env['FACTORY_S3_BUCKET'],
            region=env.get('AWS_REGION') or DEFAULT_REGION,
            role_arn=env.get(ROLE_VARIABLE, ''),
            sweep_s=float(env.get('FACTORY_SWEEP_S') or 30),
            playbooks_dir=Path(env.get('FACTORY_PLAYBOOKS_DIR') or PLAYBOOKS_DIR),
            linear_keys=keys,
            router_timeout_s=float(env.get('FACTORY_ROUTER_TIMEOUT_S') or TIMEOUT_S),
        )


def worker_credentials(env: Mapping[str, str]) -> tuple[str, str]:
    """R45: `FACTORY_WORKER_AMQP_URL` names a user and a password, and a user other than the orchestrator's and the
    management API's, whose rights the `PUT`s would overwrite. A message names no password."""
    _, credentials = split_credentials(env['FACTORY_WORKER_AMQP_URL'])
    if credentials is None or not credentials[1]:
        raise SystemExit('FACTORY_WORKER_AMQP_URL names no user and password')
    _, management = split_credentials(env['RABBITMQ_MANAGEMENT_URL'])
    privileged = {c.ORCHESTRATOR_USER, *(management[:1] if management else ())}
    if credentials[0] in privileged:
        raise SystemExit(f'FACTORY_WORKER_AMQP_URL names the privileged user {credentials[0]}')
    return credentials


def credentials(config: Config) -> tuple[str, str]:
    """R40: Claude Code's credential, `CLAUDE_CODE_OAUTH_TOKEN` or `ANTHROPIC_API_KEY`, exactly one of the two set
    (an empty value counts as unset): the name of the one set and its value; nothing else of the file. Both or neither
    stop the start, naming both and never a value. Neither value is ever logged."""
    try:
        values = read_env_file(config.env_file, [], CLAUDE_CREDENTIALS)
        return claude_credential(values, f'the env file {config.env_file}')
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
        self._topology: aio_pika.abc.AbstractChannel | None = None
        self._events_channel: aio_pika.abc.AbstractChannel | None = None
        self._events: aio_pika.abc.AbstractExchange | None = None
        self._consumers: list[aio_pika.abc.AbstractChannel] = []

    @property
    def connected(self) -> bool:
        return self.up and not self.connection.is_closed

    async def setup(self) -> tuple[aio_pika.abc.AbstractQueue, aio_pika.abc.AbstractQueue]:
        """R1: the declarations (contracts R3). Returns the commands and the results queue."""
        self._topology = await self.connection.channel(publisher_confirms=False)
        queues = await declare_orchestrator_topology(self._topology)
        self._events_channel = await self.connection.channel(publisher_confirms=False)
        self._events = await self._events_channel.get_exchange(c.EVENTS_EXCHANGE, ensure=False)
        return queues

    async def consume(self, orchestrator: Orchestrator) -> None:
        """R1: `factory.commands` and `factory.results`, each on a channel of its own, kept (above)."""
        for queue_name in (c.COMMANDS_QUEUE, c.RESULTS_QUEUE):
            self._consumers.append(await consume(self.connection, queue_name, orchestrator))

    async def publish_event(self, event: BaseModel, routing_key: str) -> None:
        assert self._events is not None
        try:
            # not mandatory: an event nobody follows is dropped, not returned
            await self._events.publish(
                c.amqp_message(event, persistent=False, user_id=c.ORCHESTRATOR_USER),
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
        # R1: the built-in playbooks and the workspace's (playbooks R1, R5), loaded and checked before anything else
        playbooks = load_playbooks(config.playbooks_dir, workspace=WORKSPACE_PLAYBOOKS_DIR)
    except PlaybookError as e:
        raise SystemExit(f'a playbook fails its checks: {e}') from None
    credential = credentials(config)
    path = environ.get('PATH', '/usr/bin:/bin')
    call = RouterCall(
        credential=credential,
        onboarding=Path.home() / '.claude.json',  # the image's docker/claude.json (R32)
        path=path,
        timeout_s=config.router_timeout_s,
    )
    version = await claude_version(path=path)  # R26
    log.info(
        'playbooks %s, looked up in %s and %s; Claude Code %s',
        ', '.join(sorted(playbooks)),
        config.playbooks_dir,
        WORKSPACE_PLAYBOOKS_DIR,
        version,
    )
    store = await PgStore.connect(config.database_url)  # store R4: the migrations first
    async with contextlib.AsyncExitStack() as stack:  # closed in reverse: the sync call's server, then the clients
        stack.push_async_callback(store.close)
        connection = await aio_pika.connect_robust(config.amqp_url, timeout=30)
        publisher = AmqpPublisher(connection)
        await publisher.setup()
        await workers_account(config, stack)  # R45: after the declarations, before the fresh leases
        build = functools.partial(limited_s3_client, config.region, config.role_arn)  # R1: nothing of S3 built yet
        orchestrator = Orchestrator(
            store,
            publisher,
            playbooks=playbooks,
            call=call,
            claude_version=version,
            linear_keys=config.linear_keys,
            factory_jobs=K8sFactoryJobs(environ=environ),  # D39
            s3=LazyStorage(build, config.bucket),  # R46: its client built at its first read
        )
        watch_connection(connection, publisher, orchestrator)
        await orchestrator.start()
        await stack.enter_async_context(serving(create_sync_app(orchestrator, config.operator_token), SYNC_PORT))  # R43
        await publisher.consume(orchestrator)
        READY_FILE.touch()  # R42: the start has succeeded; the decisions due may take minutes
        check = asyncio.create_task(check_bucket(build, config.bucket))  # R1, D43: nothing waits for it
        stack.callback(check.cancel)  # kept referenced until the orchestrator stops
        log.info('consuming %s and %s, a sweep every %.0f s', c.COMMANDS_QUEUE, c.RESULTS_QUEUE, config.sweep_s)
        await orchestrator.take_due()  # R1, R38: after the jobs not yet sent, the decisions due
        while True:
            await asyncio.sleep(config.sweep_s)
            await orchestrator.tick()


async def check_bucket(build: Callable[[], Any], bucket: str) -> None:
    """R1, D43: once the ready file is written, one `HeadBucket` with a client of its own, built here in a thread; its
    result only logged, a failure to build the client or its credentials as one of the `HeadBucket`. It never raises:
    nothing depends on it."""
    try:
        client = await asyncio.to_thread(build)
        await Storage(client, bucket).check()
    except Exception as e:
        log.error('S3 bucket check failed: %s', e)
        return
    log.info('S3 bucket check passed')


async def workers_account(config: Config, stack: contextlib.AsyncExitStack) -> None:
    """R45, D38: the workers' broker account (contracts R5a), through the management client the API shares, closed
    when the orchestrator stops. A call that fails stops the start."""
    management = ManagementClient(config.management_url)
    stack.push_async_callback(management.close)
    try:
        await management.ensure_worker_user(*config.worker_credentials)
    except ManagementUnavailableError as e:
        raise SystemExit(f"the workers' broker account (R45) could not be made: {e}") from None
    log.info("the workers' broker account %s is made", config.worker_credentials[0])


def main() -> int:
    logging.basicConfig(level=logging.INFO, format='%(asctime)s %(levelname)s %(name)s: %(message)s')
    for name in ('aiormq', 'aio_pika'):
        logging.getLogger(name).setLevel(logging.WARNING)
    with contextlib.suppress(KeyboardInterrupt):
        asyncio.run(run())
    return 1  # it runs until stopped; k8s restarts it (R23)
