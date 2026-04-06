"""Shared Claude execution: run claude -p, stream thinking/text to queues."""

import asyncio
import contextlib
import json
import logging
import os

import aio_pika

WORK_DIR = os.environ.get('WORK_DIR', '/home/richter/work/shibui')
WORKER_DIR = os.environ.get('WORKER_DIR', '/home/richter/worker')
DEFAULT_MCP_CONFIG = os.path.join(WORKER_DIR, 'mcp.json')

THINKING_QUEUE = 'claude.thinking'
TEXT_QUEUE = 'claude.text'

log = logging.getLogger(__name__)


async def run_claude(
    prompt: str,
    session_id: str | None,
    repo: str | None,
    channel: aio_pika.abc.AbstractChannel,
    suffix: str = '',
    mcp_config: str = DEFAULT_MCP_CONFIG,
    correlation_id: str | None = None,
) -> tuple[dict, str | None]:
    """Run claude -p, stream thinking/text to queues, return (result, session_id).

    If *correlation_id* is provided it is included in the headers of every
    thinking/text message so consumers can filter by task.
    """
    cmd = [
        'claude',
        '-p',
        '--output-format',
        'stream-json',
        '--verbose',
        '--dangerously-skip-permissions',
        '--mcp-config',
        mcp_config,
        '--include-partial-messages',
    ]
    if session_id:
        cmd += ['--resume', session_id]
    cmd.append(prompt + suffix)

    cwd = None
    if repo:
        repo_path = os.path.join(WORK_DIR, repo)
        if os.path.isdir(repo_path):
            cwd = repo_path
            log.info('working directory: %s', cwd)
        else:
            log.warning('repo dir not found: %s, using default cwd', repo_path)

    log.info('running: claude -p %s (session=%s)', repr(prompt[:80]), session_id or 'new')

    proc = await asyncio.create_subprocess_exec(
        *cmd,
        stdin=asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
        cwd=cwd,
        limit=10 * 1024 * 1024,  # 10MB line buffer for large stream-json events
    )

    assert proc.stdout is not None
    assert proc.stderr is not None
    stderr_stream = proc.stderr
    stdout_stream = proc.stdout

    stderr_chunks: list[bytes] = []

    async def drain_stderr() -> None:
        async for chunk in stderr_stream:
            stderr_chunks.append(chunk)
            text = chunk.decode(errors='replace').rstrip()
            if text:
                log.debug('[claude-stderr] %s', text)

    stderr_task = asyncio.create_task(drain_stderr())

    headers: dict[str, aio_pika.abc.FieldValue] = {}
    if correlation_id:
        headers['correlation_id'] = correlation_id

    result = {}
    thinking_count = 0
    text_count = 0
    async for raw_line in stdout_stream:
        line = raw_line.decode(errors='replace').strip()
        if not line:
            continue
        log.info('(session=%s) %s', session_id or 'new', line)

        try:
            event = json.loads(line)
        except json.JSONDecodeError:
            continue

        if event.get('subtype') == 'init' and event.get('session_id'):
            session_id = event['session_id']
            log.info('session: %s', session_id)

        if event.get('type') == 'stream_event' and event.get('event', {}).get('type') == 'content_block_delta':
            delta = event['event'].get('delta', {})
            delta_type = delta.get('type')

            if delta_type == 'thinking_delta':
                await channel.default_exchange.publish(
                    aio_pika.Message(
                        body=delta['thinking'].encode(),
                        content_type='text/plain',
                        headers=headers or None,
                    ),
                    routing_key=THINKING_QUEUE,
                )
                thinking_count += 1

            elif delta_type == 'text_delta':
                await channel.default_exchange.publish(
                    aio_pika.Message(
                        body=delta['text'].encode(),
                        content_type='text/plain',
                        headers=headers or None,
                    ),
                    routing_key=TEXT_QUEUE,
                )
                text_count += 1

        if event.get('type') == 'result':
            result = event
            break  # have what we need, don't wait for process exit

    # Grace period for clean exit, then kill (MCP connections can hang)
    try:
        await asyncio.wait_for(proc.wait(), timeout=5)
    except TimeoutError:
        log.warning('claude did not exit after result, killing')
        proc.kill()
        await proc.wait()

    stderr_task.cancel()
    with contextlib.suppress(asyncio.CancelledError):
        await stderr_task

    if thinking_count:
        log.info('streamed %d thinking chunks to %s', thinking_count, THINKING_QUEUE)
    if text_count:
        log.info('streamed %d text chunks to %s', text_count, TEXT_QUEUE)

    if proc.returncode != 0:
        err = b''.join(stderr_chunks).decode(errors='replace').strip()
        log.error('claude exited %d: %s', proc.returncode, err[:500])
        if result:
            result['exit_code'] = proc.returncode
            result['stderr'] = err
            return result, session_id
        return {'error': err or 'claude exited with no output', 'exit_code': proc.returncode}, session_id

    return result or {'result': ''}, session_id
