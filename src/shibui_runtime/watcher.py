"""Long-running RabbitMQ watcher: monitors claude.input queue via the
RabbitMQ management API and spawns Docker containers to process messages.

Instead of running claude directly, it starts a container per message.
The container's worker.py handles consumption, Claude execution, and
result publishing.
"""

import asyncio
import base64
import json
import logging
import sys
import time
import urllib.error
import urllib.request

from shibui_runtime.constants import DEFAULT_PASS
from shibui_runtime.constants import DEFAULT_USER
from shibui_runtime.constants import INPUT_QUEUE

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


def get_queue_depth() -> int:
    """Check messages_ready via RabbitMQ management HTTP API."""
    url = f'{RABBITMQ_API_URL}/queues/%2F/{INPUT_QUEUE}'
    credentials = base64.b64encode(f'{DEFAULT_USER}:{DEFAULT_PASS}'.encode()).decode()
    req = urllib.request.Request(url)  # noqa: S310
    req.add_header('Authorization', f'Basic {credentials}')
    try:
        with urllib.request.urlopen(req, timeout=5) as resp:  # noqa: S310
            data = json.loads(resp.read())
            return data.get('messages_ready', 0)
    except urllib.error.HTTPError as e:
        if e.code == 404:
            # Queue doesn't exist yet -- nothing to process
            return 0
        log.warning('management API error: %s', e)
        return 0
    except (urllib.error.URLError, json.JSONDecodeError) as e:
        log.warning('failed to check queue depth: %s', e)
        return 0


container_counter = 0


async def run_container(cid: int) -> int:
    """Start a Docker container to process one message. Returns exit code."""
    tag = f'container-{cid}'
    started = time.monotonic()
    log.info('[%s] spawning', tag)

    proc = await asyncio.create_subprocess_exec(
        'docker',
        'compose',
        '-f',
        COMPOSE_FILE,
        'run',
        '--rm',
        '--remove-orphans',
        'claude',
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


async def main() -> None:
    global container_counter

    log.info(
        'Docker RabbitMQ watcher starting (compose: %s, poll: %ds, max: %d, timeout: %ds)',
        COMPOSE_FILE,
        POLL_INTERVAL,
        MAX_CONTAINERS,
        CONTAINER_TIMEOUT,
    )

    running: set[asyncio.Task[int]] = set()
    polls_since_log = 0

    while True:
        # Reap finished tasks
        done = {t for t in running if t.done()}
        for t in done:
            running.discard(t)
            try:
                t.result()  # surface exceptions
            except Exception:
                log.exception('container task failed')

        available = MAX_CONTAINERS - len(running)
        if available > 0:
            depth = get_queue_depth()
            # Subtract running containers -- they've already claimed a message
            # but the management API still reports it until ack
            effective = max(depth - len(running), 0)
            to_launch = min(effective, available)
            if to_launch > 0:
                log.info('queue depth: %d, running: %d, launching: %d', depth, len(running), to_launch)
                for _ in range(to_launch):
                    container_counter += 1
                    task = asyncio.create_task(run_container(container_counter))
                    running.add(task)
                polls_since_log = 0

        # Log idle status every ~60s so the log isn't completely silent
        polls_since_log += 1
        if polls_since_log >= 120:
            log.info('idle: queue empty, %d container(s) running', len(running))
            polls_since_log = 0

        await asyncio.sleep(POLL_INTERVAL)


def main_sync() -> None:
    """Entry point for srt-watcher CLI."""
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        log.info('shutting down')
