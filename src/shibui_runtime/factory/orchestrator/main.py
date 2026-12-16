"""The orchestrator's start (R1, R62): the playbooks first, the built-in ones and until M10's cleanup the workspace's
mounted folders, the router's credential from `FACTORY_ENV_FILE` (R40) and the router's call (R32), then the store's
migrations, then the playbooks' versions and the record's playbooks (R62), then the sync calls' server (R43, R47, R57).
Once it listens, it writes `READY_FILE`, which k8s's readiness probe looks for (R42, k8s D29), then takes the decisions
due, and every `FACTORY_SWEEP_S` seconds again (R19, R38). It reaches only Postgres, its playbooks and the router's
call: no broker, no Kubernetes API and no S3 (D44, D49)."""

from __future__ import annotations

import asyncio
import contextlib
import logging
import os
from collections.abc import Mapping
from dataclasses import dataclass
from dataclasses import field
from pathlib import Path

from shibui_runtime.factory.envfile import CLAUDE_CREDENTIALS
from shibui_runtime.factory.envfile import EnvFileError
from shibui_runtime.factory.envfile import claude_credential
from shibui_runtime.factory.envfile import read_env_file
from shibui_runtime.factory.orchestrator.core import Orchestrator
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

log = logging.getLogger(__name__)

READY_FILE = Path('/tmp/ready')  # noqa: S108 (R42, k8s D29: the readiness probe's file, written once)

# R1: each one missing or empty stops the start
REQUIRED = ('DATABASE_URL', 'FACTORY_ENV_FILE', 'FACTORY_OPERATOR_TOKEN')


@dataclass(frozen=True)
class Config:
    """R1: the orchestrator's settings, from its environment. The operator's token stays out of its repr; the
    database's URL, which holds a password too, is in it. A variable it doesn't read, such as a broker's URL an older
    chart set, is ignored (D49)."""

    database_url: str
    env_file: Path
    operator_token: str = field(repr=False)  # R43
    sweep_s: float = 30.0
    playbooks_dir: Path = PLAYBOOKS_DIR
    linear_keys: tuple[str, ...] = ()  # R36, D34: no default
    router_timeout_s: float = TIMEOUT_S  # R32

    @classmethod
    def from_env(cls, env: Mapping[str, str]) -> Config:
        missing = [name for name in REQUIRED if not env.get(name)]
        if missing:
            raise SystemExit(f'missing configuration: {", ".join(missing)}')
        keys = tuple(k.strip() for k in env.get('FACTORY_LINEAR_KEYS', '').split(',') if k.strip())
        return cls(
            database_url=env['DATABASE_URL'],
            env_file=Path(env['FACTORY_ENV_FILE']),
            operator_token=env['FACTORY_OPERATOR_TOKEN'],
            sweep_s=float(env.get('FACTORY_SWEEP_S') or 30),
            playbooks_dir=Path(env.get('FACTORY_PLAYBOOKS_DIR') or PLAYBOOKS_DIR),
            linear_keys=keys,
            router_timeout_s=float(env.get('FACTORY_ROUTER_TIMEOUT_S') or TIMEOUT_S),
        )


def credentials(config: Config) -> tuple[str, str]:
    """R40: Claude Code's credential, `CLAUDE_CODE_OAUTH_TOKEN` or `ANTHROPIC_API_KEY`, exactly one of the two set
    (an empty value counts as unset): the name of the one set and its value; nothing else of the file. Both or neither
    stop the start, naming both and never a value. Neither value is ever logged."""
    try:
        values = read_env_file(config.env_file, [], CLAUDE_CREDENTIALS)
        return claude_credential(values, f'the env file {config.env_file}')
    except EnvFileError as e:
        raise SystemExit(str(e)) from None


async def run(env: Mapping[str, str] | None = None) -> None:
    from shibui_runtime.factory.store.postgres import PgStore

    environ = os.environ if env is None else env
    config = Config.from_env(environ)
    try:
        # R1: the built-in playbooks and the workspace's (playbooks R1, R5), loaded and checked before anything else
        playbooks = load_playbooks(config.playbooks_dir, workspace=WORKSPACE_PLAYBOOKS_DIR)
    except PlaybookError as e:
        raise SystemExit(f'a playbook fails its checks: {e}') from None
    # R62: the image's are the built-in directory's; the others, until M10's cleanup, the workspace's mounted folders
    builtins = {name: p for name, p in playbooks.items() if p.path.parent == config.playbooks_dir}
    mounted = {name: p for name, p in playbooks.items() if name not in builtins}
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
    async with contextlib.AsyncExitStack() as stack:  # closed in reverse: the sync calls' server, then the store
        stack.push_async_callback(store.close)
        orchestrator = Orchestrator(
            store,
            builtins=builtins,
            mounted=mounted,
            call=call,
            claude_version=version,
            linear_keys=config.linear_keys,
        )
        try:
            await orchestrator.load_record()  # R62: the playbooks' versions, then the record's playbooks
        except PlaybookError as e:  # D52: a recorded current version whose name is a built-in's
            raise SystemExit(f'a playbook fails its checks: {e}') from None
        await stack.enter_async_context(serving(create_sync_app(orchestrator, config.operator_token), SYNC_PORT))
        READY_FILE.touch()  # R42: the start has succeeded; the decisions due may take minutes
        log.info('a sweep every %.0f s', config.sweep_s)
        await orchestrator.take_due()  # R1, R38
        while True:
            await asyncio.sleep(config.sweep_s)
            await orchestrator.take_due()  # R19


def main() -> int:
    logging.basicConfig(level=logging.INFO, format='%(asctime)s %(levelname)s %(name)s: %(message)s')
    with contextlib.suppress(KeyboardInterrupt):
        asyncio.run(run())
    return 1  # it runs until stopped; k8s restarts it (R23)
