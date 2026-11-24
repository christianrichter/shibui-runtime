"""The Linear service as a whole (docs/specs/linear.md A1: R1, R2; A10: R46): its start with Linear and the API
away, the webhook's hand-off to the worker (R18b), its stop on SIGTERM, its logs, `.env.linear` kept out of git and the
image, and the bounds the adapter keeps (D1, D7, D14)."""

from __future__ import annotations

import ast
import asyncio
import base64
import fnmatch
import logging
import signal
import sys
from collections.abc import AsyncIterator
from datetime import UTC
from datetime import datetime
from pathlib import Path
from typing import Any

import httpx
import pytest

from shibui_runtime.factory.linear import main as linear_main
from shibui_runtime.factory.linear.main import run
from shibui_runtime.factory.linear.main import serve
from shibui_runtime.factory.linear.main import server
from shibui_runtime.factory.linear.record import MemoryLinearRecord
from shibui_runtime.factory.linear.record.postgres import PgLinearRecord
from shibui_runtime.factory.linear.webhook import create_app
from shibui_runtime.factory.linear.worker import Worker
from tests.factory_http import API_TOKEN
from tests.factory_linear import CLIENT_ID
from tests.factory_linear import CLIENT_SECRET
from tests.factory_linear import HELD_REPLY
from tests.factory_linear import MENTION
from tests.factory_linear import OWNER
from tests.factory_linear import TOKEN
from tests.factory_linear import WEBHOOK_SECRET
from tests.factory_linear import World
from tests.factory_linear import activity_node
from tests.factory_linear import connect
from tests.factory_linear import deliver
from tests.factory_linear import delivery
from tests.factory_linear import ignore
from tests.factory_linear import issue_node
from tests.factory_linear import load_payload
from tests.factory_linear import prompt_pages

ROOT = Path(__file__).resolve().parent.parent
PACKAGE = ROOT / 'src' / 'shibui_runtime' / 'factory' / 'linear'
FIXTURE_ISSUE = '7a8cb2db-9fa3-4037-a5f6-114d2714fa58'
FIXTURE_SESSION = '510a1a69-6c9b-4c75-b633-b1b11529133c'
ENV = {
    'DATABASE_URL': 'postgresql://factory:factory@postgres/factory',
    'FACTORY_API_URL': 'http://api:8000',
    'LINEAR_CLIENT_ID': CLIENT_ID,
    'LINEAR_CLIENT_SECRET': CLIENT_SECRET,
    'LINEAR_WEBHOOK_SECRET': WEBHOOK_SECRET,
    'LINEAR_OWNER_ID': OWNER,
    'FACTORY_API_TOKEN': API_TOKEN,  # R1, R48 (M5)
}


@pytest.fixture
async def world() -> AsyncIterator[World]:
    w = World()
    w.issues[FIXTURE_ISSUE] = issue_node(
        FIXTURE_ISSUE,
        'GAM-223',
        title='test issue',
        description='test the linear integration',
        labels=('Other', 'repo:runtime'),
    )
    yield w
    await w.close()


# --- R1, R2: the start and the stop ---


async def test_run_builds_the_service_in_r2s_order(monkeypatch: pytest.MonkeyPatch) -> None:
    """R2: the record (Postgres and the store's migrations), the first start, then the server and the worker; the
    clients time out after 5 seconds (R7) and call the API as `linear`; after the stop the clients and the record are
    closed."""
    record = MemoryLinearRecord()
    closed: list[str] = []
    seen: dict[str, Any] = {}

    async def connect_record(cls: type, url: str, **fields: Any) -> MemoryLinearRecord:
        seen['url'] = url
        return record

    async def close() -> None:
        closed.append('record')

    async def serving(worker: Worker, uvicorn_server: Any) -> None:
        seen['worker'] = worker
        seen['state'] = record.tables.state
        seen['port'] = uvicorn_server.config.port

    monkeypatch.setattr(PgLinearRecord, 'connect', classmethod(connect_record))
    monkeypatch.setattr(record, 'close', close)
    monkeypatch.setattr(linear_main, 'serve', serving)
    await run(ENV | {'FACTORY_LINEAR_PORT': '8011'})
    worker = seen['worker']
    assert seen['url'] == ENV['DATABASE_URL']
    assert seen['state'] is not None  # R37 before the server
    assert seen['port'] == 8011
    assert worker.linear.http.timeout == httpx.Timeout(5.0)
    assert worker.api.http.timeout == httpx.Timeout(5.0)
    assert (worker.api.url, worker.api.source, worker.owner) == ('http://api:8000', 'linear', OWNER)
    assert worker.api.http.headers['authorization'] == f'Bearer {API_TOKEN}'  # R48 (M5)
    assert worker.linear.http.is_closed
    assert worker.api.http.is_closed
    assert closed == ['record']


async def test_run_hands_a_repeated_prompted_delivery_to_its_worker(monkeypatch: pytest.MonkeyPatch) -> None:
    """R18b, D22: the app `run` builds hands the activity's ID of a repeated `prompted` delivery to the worker it
    serves with, and not the first delivery's, which it stored."""
    record = MemoryLinearRecord()
    handed: list[tuple[Worker, str]] = []
    seen: dict[str, Any] = {}

    async def connect_record(cls: type, url: str, **fields: Any) -> MemoryLinearRecord:
        return record

    def released(self: Worker, activity_id: str) -> None:
        handed.append((self, activity_id))

    async def serving(worker: Worker, uvicorn_server: Any) -> None:
        seen['worker'] = worker
        app = uvicorn_server.config.app
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://linear') as client:
            for _ in range(2):
                body = delivery(load_payload(HELD_REPLY), datetime.now(UTC))
                assert (await deliver(client, body)).status_code == 200

    monkeypatch.setattr(PgLinearRecord, 'connect', classmethod(connect_record))
    monkeypatch.setattr(Worker, 'released', released)
    monkeypatch.setattr(linear_main, 'serve', serving)
    await run(ENV)
    assert handed == [(seen['worker'], load_payload(HELD_REPLY)['agentActivity']['id'])]
    assert len(record.tables.prompts) == 1


async def test_postgres_not_answering_fails_the_start(monkeypatch: pytest.MonkeyPatch) -> None:
    """R2, store R4."""

    async def refuse(cls: type, url: str, **fields: Any) -> None:
        raise OSError('connection refused')

    monkeypatch.setattr(PgLinearRecord, 'connect', classmethod(refuse))
    with pytest.raises(OSError, match='refused'):
        await run(ENV)


async def test_the_service_starts_and_takes_a_delivery_with_linear_and_the_api_down(
    world: World, caplog: pytest.LogCaptureFixture
) -> None:
    """A1, R2: neither Linear nor the API answers; the start's sweep fails and is logged, a delivery is stored and
    answered 200, and its prompt stays unhandled."""
    caplog.set_level(logging.INFO)
    world.linear.fail(TOKEN, connect(), times=1000)
    world.api.down = True
    worker = await world.started(poll_s=0.05)
    uvicorn_server = server(
        create_app(world.record, worker.wake, world.clock, WEBHOOK_SECRET, released=ignore), 0, host='127.0.0.1'
    )
    serving = asyncio.create_task(serve(worker, uvicorn_server))
    try:
        while not uvicorn_server.started:
            await asyncio.sleep(0.01)
        port = uvicorn_server.servers[0].sockets[0].getsockname()[1]
        async with httpx.AsyncClient(base_url=f'http://127.0.0.1:{port}', timeout=5) as client:
            response = await deliver(client, delivery(load_payload(MENTION), world.clock.at))
            assert response.status_code == 200
            assert (await client.get('/health')).status_code == 200
        await asyncio.sleep(0.2)
    finally:
        uvicorn_server.should_exit = True
        await serving
    [row] = world.record.tables.prompts.values()
    assert (row.came_by, row.outcome) == ('webhook', None)
    assert 'the sweep fails for now' in caplog.text
    assert world.activities() == []


async def test_sigterm_cancels_the_worker_and_the_cleanup_runs() -> None:
    """R2: a SIGTERM (a pod's stop) stops the server; then the worker is cancelled and what follows `serve`
    runs, though uvicorn raises the signal again once it stopped. In a process of its own (factory_linear_server)."""
    process = await asyncio.create_subprocess_exec(
        sys.executable, '-m', 'tests.factory_linear_server', cwd=ROOT, stdout=asyncio.subprocess.PIPE
    )
    try:
        assert process.stdout is not None
        port = int(await asyncio.wait_for(process.stdout.readline(), 30))
        async with httpx.AsyncClient(base_url=f'http://127.0.0.1:{port}', timeout=5) as client:
            assert (await client.get('/health')).status_code == 200
        process.send_signal(signal.SIGTERM)
        out, _ = await asyncio.wait_for(process.communicate(), 10)
    finally:
        if process.returncode is None:
            process.kill()
            await process.wait()
    assert out.decode().strip() == 'worker cancelled'
    assert process.returncode == 0


async def serving_with(world: World, run: Any) -> tuple[bool, Any]:
    """`serve` over the world's worker, its loop replaced by `run`, a server on 127.0.0.1:0; serve's answer and the
    server."""
    worker = await world.started()
    worker.run = run  # type: ignore[method-assign]
    uvicorn_server = server(
        create_app(world.record, worker.wake, world.clock, WEBHOOK_SECRET, released=ignore), 0, host='127.0.0.1'
    )
    return await asyncio.wait_for(serve(worker, uvicorn_server), 10), uvicorn_server


@pytest.mark.parametrize('how', ['an-exception', 'a-return'])
async def test_serve_reports_a_worker_that_ended_by_itself(
    world: World, caplog: pytest.LogCaptureFixture, how: str
) -> None:
    """Change 7 (linear R2): a worker that ends by itself, by an exception or a return, stops the server, is logged
    at ERROR with its error, and `serve` reports it."""

    async def run() -> None:
        await asyncio.sleep(0.05)
        if how == 'an-exception':
            raise RuntimeError('the loop broke')

    crashed, uvicorn_server = await serving_with(world, run)
    assert crashed is True
    assert uvicorn_server.should_exit
    [record] = [r for r in caplog.records if 'the worker ended by itself' in r.getMessage()]
    assert record.levelno == logging.ERROR
    assert (record.exc_info is not None and record.exc_info[1] is not None) is (how == 'an-exception')


async def test_serve_reports_no_crash_after_a_stop(world: World) -> None:
    """R2: the server stopped from outside, as a SIGTERM stops it: the worker is cancelled and `serve` reports no
    crash."""
    cancelled: list[bool] = []

    async def run() -> None:
        uvicorn_server.should_exit = True  # the stop, once the worker runs
        try:
            await asyncio.sleep(30)
        except asyncio.CancelledError:
            cancelled.append(True)
            raise

    worker = await world.started()
    worker.run = run  # type: ignore[method-assign]
    app = create_app(world.record, worker.wake, world.clock, WEBHOOK_SECRET, released=ignore)
    uvicorn_server = server(app, 0, host='127.0.0.1')
    crashed = await asyncio.wait_for(serve(worker, uvicorn_server), 10)
    assert (crashed, cancelled) == (False, [True])


@pytest.mark.parametrize(('crashed', 'code'), [(True, 1), (False, 0)])
def test_main_exits_1_after_a_crash_and_0_after_a_stop(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, crashed: bool, code: int
) -> None:
    """Change 7 (linear R2): `main` returns 1 when the worker ended by itself, after logging it, and 0 after a stop."""

    async def run(env: Any = None) -> bool:
        return crashed

    monkeypatch.setattr(linear_main, 'run', run)
    assert linear_main.main() == code
    assert any('exit 1' in r.getMessage() and r.levelno == logging.ERROR for r in caplog.records) is crashed


# --- R1: no secret, token, body or header in the logs ---


async def test_nothing_secret_is_logged(world: World, caplog: pytest.LogCaptureFixture) -> None:
    """A1, R1: a delivery, a prompt handled into a task, a sweep and a held reply, at DEBUG across all loggers:
    none of the four variables' values, no token, and no body (the deliveries', the issue's, what was posted, the
    task's prompt) in the records."""
    caplog.set_level(logging.DEBUG)
    worker = await world.started()
    app = create_app(world.record, worker.wake, world.clock, WEBHOOK_SECRET, released=ignore)
    swept = activity_node(
        'session-swept', world.clock.at, body='a swept body never logged', issue=(FIXTURE_ISSUE, 'GAM-223')
    )
    world.linear.answers['PromptActivities'] = prompt_pages([swept])
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://linear') as client:
        for name in (MENTION, HELD_REPLY):
            assert (await deliver(client, delivery(load_payload(name), world.clock.at))).status_code == 200
            await worker.round()
    await worker.sweep_once()
    await worker.round()
    outcomes = sorted(p.outcome or '' for p in world.record.tables.prompts.values())
    assert outcomes == ['noted', 'noted', 'started']  # a task, D5's note, D6's refusal in the swept session
    records = [*caplog.get_records('setup'), *caplog.get_records('call')]
    assert records
    logged = '\n'.join(logging.Formatter('%(name)s %(levelname)s %(message)s').format(r) for r in records)
    basic = base64.b64encode(f'{CLIENT_ID}:{CLIENT_SECRET}'.encode()).decode()
    for secret in (CLIENT_ID, CLIENT_SECRET, WEBHOOK_SECRET, OWNER, basic, *world.linear.tokens):
        assert secret not in logged
    [submitted] = world.api.bodies('submit')
    bodies = [
        'O4 test: read this comment',
        "hey, what's up",
        'a swept body never logged',
        'test the linear integration',
        submitted['prompt'],
        *world.linear.posted_bodies(),
    ]
    for body in bodies:
        assert body not in logged


# --- A10: R46 ---


def test_env_linear_is_gitignored_and_outside_the_image() -> None:
    """A10, R46: `.env.linear` is ignored by git and not in `.dockerignore`'s allowlist."""
    ignored = [line.strip() for line in (ROOT / '.gitignore').read_text().splitlines()]
    assert any(
        fnmatch.fnmatch('.env.linear', pattern) for pattern in ignored if pattern and not pattern.startswith('#')
    )
    allowed = [line[1:] for line in (ROOT / '.dockerignore').read_text().splitlines() if line.startswith('!')]
    assert allowed
    assert not any(fnmatch.fnmatch('.env.linear', pattern) or pattern.startswith('.env') for pattern in allowed)


# --- the bounds (Stops, D1, D7, D14) ---

# what of the store the adapter may import: the store's classifier of a database failure (orchestrator D9), and the
# bases the record builds on (store D11), whose Postgres one runs R2's migrations; none of its tables
STORE_NAMES = {
    'shibui_runtime.factory.store': {'is_db_failure'},
    'shibui_runtime.factory.store.database': {
        'MemoryDatabase',
        'PgDatabase',
        'insert_sql',
        'stored_row',
        'update_by_key',
        'updated',
    },
}
# the broker's libraries; which modules of the factory the adapter may import is the table of
# tests/test_factory_imports.py, the rule's one home
FORBIDDEN_MODULES = (
    'aio_pika',
    'aiormq',
)


def imports(source: Path) -> list[tuple[str, list[str]]]:
    found = []
    for node in ast.walk(ast.parse(source.read_text())):
        if isinstance(node, ast.ImportFrom) and node.module:
            found.append((node.module, [alias.name for alias in node.names]))
        elif isinstance(node, ast.Import):
            found += [(alias.name, []) for alias in node.names]
    return found


def test_the_adapter_keeps_to_its_bounds() -> None:
    """D1, D14 and the MR's stops: no broker, the environment read in `main.py` alone, of the store only the runner,
    the classifier and the record's helpers; and nothing outside the package imports it or names Linear's secrets. The
    factory's modules it may import are test_factory_imports.py's table. D7's and D29's bound, the moves to the first
    started state and forward to In Review only, is linear A6's (test_factory_linear_render.py)."""
    sources = sorted(PACKAGE.rglob('*.py'))
    assert len(sources) >= 16
    for source in sources:
        text = source.read_text()
        assert 'amqp' not in text.lower(), source
        if source.name != 'main.py':
            assert 'os.environ' not in text, source
            assert 'getenv' not in text, source
        for module, names in imports(source):
            assert not module.startswith(FORBIDDEN_MODULES), (source, module)
            if module.startswith('shibui_runtime.factory.store'):
                assert set(names) <= STORE_NAMES.get(module, set()), (source, module, names)
    for source in (ROOT / 'src').rglob('*.py'):
        if PACKAGE in source.parents:
            continue
        text = source.read_text()
        assert 'factory.linear' not in text, source
        assert 'LINEAR_CLIENT_SECRET' not in text, source
        assert 'LINEAR_WEBHOOK_SECRET' not in text, source
