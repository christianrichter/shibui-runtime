"""Long-running RabbitMQ watcher: monitors work queues via the
RabbitMQ management API and spawns Docker containers to process messages.

Watches both the legacy claude.input queue (single-shot worker) and
pipeline stage queues (plan.work, implement.work, review.work).
"""

import asyncio
import base64
import json
import logging
import sys
import time
import urllib.error
import urllib.request

import aio_pika

from shibui_runtime.constants import DEFAULT_AMQP_URL
from shibui_runtime.constants import DEFAULT_PASS
from shibui_runtime.constants import DEFAULT_USER
from shibui_runtime.constants import INPUT_QUEUE
from shibui_runtime.envelope import WORKFLOWS
from shibui_runtime.topology import declare_topology

RABBITMQ_API_URL = 'http://localhost:15672/api'
COMPOSE_FILE = 'docker/docker-compose.yml'
POLL_INTERVAL = 0.5  # seconds between queue checks
CONTAINER_TIMEOUT = 3600  # max seconds per container run
MAX_CONTAINERS = 3  # max concurrent containers
HEARTBEAT_INTERVAL = 30  # seconds between "still alive" logs

logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s [%(levelname)s] %(message)s',
    handlers=[
        logging.FileHandler('docker_rabbitmq.log'),
        logging.StreamHandler(sys.stderr),
    ],
)
log = logging.getLogger('docker-bridge')


def build_queue_stage_map() -> dict[str, str | None]:
    """Build mapping of queue names to stage names (None for legacy)."""
    mapping: dict[str, str | None] = {INPUT_QUEUE: None}
    for stages in WORKFLOWS.values():
        for stage in stages:
            mapping[f'{stage}.work'] = stage
    return mapping


QUEUE_STAGE_MAP = build_queue_stage_map()


def get_queue_depth(queue_name: str) -> int:
    """Check messages_ready via RabbitMQ management HTTP API."""
    url = f'{RABBITMQ_API_URL}/queues/%2F/{queue_name}'
    credentials = base64.b64encode(f'{DEFAULT_USER}:{DEFAULT_PASS}'.encode()).decode()
    req = urllib.request.Request(url)  # noqa: S310
    req.add_header('Authorization', f'Basic {credentials}')
    try:
        with urllib.request.urlopen(req, timeout=5) as resp:  # noqa: S310
            data = json.loads(resp.read())
            return data.get('messages_ready', 0)
    except urllib.error.HTTPError as e:
        if e.code == 404:
            return 0
        log.warning('management API error for %s: %s', queue_name, e)
        return 0
    except (urllib.error.URLError, json.JSONDecodeError) as e:
        log.warning('failed to check queue depth for %s: %s', queue_name, e)
        return 0


container_counter = 0


async def run_container(cid: int, stage: str | None = None) -> int:
    """Start a Docker container to process one message. Returns exit code.

    If stage is None, runs the legacy 'claude' service.
    If stage is set, runs 'claude-pipeline' with the STAGE env var.
    """
    tag = f'container-{cid}'
    if stage:
        tag = f'{stage}-{cid}'
    started = time.monotonic()
    log.info('[%s] spawning', tag)

    cmd = ['docker', 'compose', '-f', COMPOSE_FILE, 'run', '--rm', '--remove-orphans']
    if stage:
        cmd += ['-e', f'STAGE={stage}', 'claude-pipeline']
    else:
        cmd.append('claude')

    proc = await asyncio.create_subprocess_exec(
        *cmd,
        stdout=asyncio.subprocess.DEVNULL,
        stderr=asyncio.subprocess.PIPE,
        limit=10 * 1024 * 1024,  # 10MB line buffer (Claude JSON can be large)
    )
    log.info('[%s] pid=%s', tag, proc.pid)

    lines_seen = 0
    last_output = time.monotonic()

    # Stream stderr to host terminal in real time
    async def stream_and_wait() -> None:
        nonlocal lines_seen, last_output
        async for line in proc.stderr:
            text = line.decode(errors='replace').rstrip()
            if text:
                lines_seen += 1
                last_output = time.monotonic()
                log.info('[%s] %s', tag, text)
        await proc.wait()

    # Periodic heartbeat so silent containers are still visible
    async def heartbeat() -> None:
        while proc.returncode is None:
            await asyncio.sleep(HEARTBEAT_INTERVAL)
            if proc.returncode is not None:
                break
            elapsed = int(time.monotonic() - started)
            silent = int(time.monotonic() - last_output)
            log.info('[%s] heartbeat: %ds elapsed, %d stderr lines, silent %ds', tag, elapsed, lines_seen, silent)

    hb_task = asyncio.create_task(heartbeat())

    try:
        await asyncio.wait_for(stream_and_wait(), timeout=CONTAINER_TIMEOUT)
    except TimeoutError:
        elapsed = int(time.monotonic() - started)
        log.error('[%s] timed out after %ds (%d stderr lines), killing', tag, elapsed, lines_seen)
        proc.kill()
        await proc.wait()
        hb_task.cancel()
        return -1

    hb_task.cancel()
    elapsed = int(time.monotonic() - started)

    if proc.returncode != 0:
        log.error('[%s] exited %d after %ds (%d stderr lines)', tag, proc.returncode, elapsed, lines_seen)
    else:
        log.info('[%s] finished successfully in %ds (%d stderr lines)', tag, elapsed, lines_seen)

    return proc.returncode


async def ensure_topology() -> None:
    """Connect to RabbitMQ and declare the pipeline topology."""
    try:
        conn = await aio_pika.connect_robust(DEFAULT_AMQP_URL.replace('rabbitmq', 'localhost'))
        channel = await conn.channel()
        await declare_topology(channel)
        await conn.close()
        log.info('pipeline topology declared')
    except Exception:
        log.exception('failed to declare topology (will retry on next startup)')


async def main() -> None:
    global container_counter

    log.info(
        'Docker RabbitMQ watcher starting (compose: %s, poll: %ds, max: %d, timeout: %ds, queues: %s)',
        COMPOSE_FILE,
        POLL_INTERVAL,
        MAX_CONTAINERS,
        CONTAINER_TIMEOUT,
        list(QUEUE_STAGE_MAP.keys()),
    )

    await ensure_topology()

    running: dict[str, set[asyncio.Task[int]]] = {q: set() for q in QUEUE_STAGE_MAP}
    polls_since_log = 0

    while True:
        # Reap finished tasks across all queues
        for queue_name in QUEUE_STAGE_MAP:
            done = {t for t in running[queue_name] if t.done()}
            for t in done:
                running[queue_name].discard(t)
                try:
                    t.result()  # surface exceptions
                except Exception:
                    log.exception('container task failed')

        total_running = sum(len(s) for s in running.values())
        available = MAX_CONTAINERS - total_running

        if available > 0:
            for queue_name, stage in QUEUE_STAGE_MAP.items():
                if available <= 0:
                    break
                depth = get_queue_depth(queue_name)
                effective = max(depth - len(running[queue_name]), 0)
                to_launch = min(effective, available)
                if to_launch > 0:
                    log.info(
                        '[%s] depth=%d, running=%d, launching=%d',
                        queue_name,
                        depth,
                        len(running[queue_name]),
                        to_launch,
                    )
                    for _ in range(to_launch):
                        container_counter += 1
                        task = asyncio.create_task(run_container(container_counter, stage))
                        running[queue_name].add(task)
                        available -= 1
                    polls_since_log = 0

        # Log idle status every ~60s so the log isn't completely silent
        polls_since_log += 1
        if polls_since_log >= 120:
            log.info('idle: all queues empty, %d container(s) running', total_running)
            polls_since_log = 0

        await asyncio.sleep(POLL_INTERVAL)


def main_sync() -> None:
    """Entry point for srt-watcher CLI."""
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        log.info('shutting down')
