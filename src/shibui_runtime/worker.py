"""Single-shot RabbitMQ worker: fetch one message, run claude, publish result."""

import asyncio
import json
import logging
import os
import sys

import aio_pika

AMQP_URL = os.environ.get('AMQP_URL', 'amqp://admin:admin@rabbitmq/')
INPUT_QUEUE = 'claude.input'
OUTPUT_QUEUE = 'claude.output'
THINKING_QUEUE = 'claude.thinking'
TEXT_QUEUE = 'claude.text'
WORK_DIR = '/home/richter/work/shibui'
WORKER_DIR = '/home/richter/worker'
PROMPT_SUFFIX = (
    '\n\nAfter completing your task, if you modified any files, '
    'submit your changes: create a branch, commit, push, and open a PR/MR.'
)

logging.basicConfig(
    level=logging.DEBUG,
    format='%(asctime)s [%(levelname)s] %(message)s',
    handlers=[logging.StreamHandler(sys.stderr)],
)
log = logging.getLogger('worker')
logging.getLogger('aio_pika').setLevel(logging.WARNING)
logging.getLogger('aiormq').setLevel(logging.WARNING)
logging.getLogger('pamqp').setLevel(logging.WARNING)


async def run_claude(
    prompt: str,
    session_id: str | None,
    repo: str | None,
    channel: aio_pika.abc.AbstractChannel,
    suffix: str = PROMPT_SUFFIX,
    mcp_config: str = os.path.join(WORKER_DIR, 'mcp.json'),
) -> tuple[dict, str | None]:
    """Run claude -p, stream thinking to queue, return (result, session_id)."""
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

    stderr_chunks: list[bytes] = []

    async def drain_stderr() -> None:
        async for chunk in proc.stderr:
            stderr_chunks.append(chunk)
            text = chunk.decode(errors='replace').rstrip()
            if text:
                log.debug('[claude-stderr] %s', text)

    stderr_task = asyncio.create_task(drain_stderr())

    result = {}
    thinking_count = 0
    text_count = 0
    async for raw_line in proc.stdout:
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
                    ),
                    routing_key=THINKING_QUEUE,
                )
                thinking_count += 1

            elif delta_type == 'text_delta':
                await channel.default_exchange.publish(
                    aio_pika.Message(
                        body=delta['text'].encode(),
                        content_type='text/plain',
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


async def main() -> None:
    conn = await aio_pika.connect_robust(AMQP_URL)
    channel = await conn.channel()

    input_q = await channel.declare_queue(INPUT_QUEUE, durable=True)
    await channel.declare_queue(OUTPUT_QUEUE, durable=True)
    await channel.declare_queue(THINKING_QUEUE, durable=True)
    await channel.declare_queue(TEXT_QUEUE, durable=True)

    msg = await input_q.get(fail=False)
    if msg is None:
        log.info('no message in %s, exiting', INPUT_QUEUE)
        await conn.close()
        return

    async with msg.process():
        prompt = msg.body.decode(errors='replace').strip()
        headers = msg.headers or {}
        session_id = headers.get('session_id')
        repo = headers.get('repo')
        log.info('received: %r (session=%s, repo=%s)', prompt[:200], session_id or 'new', repo or '-')

        result, session_id = await run_claude(prompt, session_id, repo, channel)

        response = result.get('result', json.dumps(result))
        headers = {'session_id': session_id} if session_id else {}
        await channel.default_exchange.publish(
            aio_pika.Message(
                body=response.encode(),
                content_type='text/plain',
                correlation_id=msg.correlation_id,
                headers=headers,
            ),
            routing_key=OUTPUT_QUEUE,
        )
        log.info('published %d chars to %s (session=%s)', len(response), OUTPUT_QUEUE, session_id or 'none')

    await conn.close()


if __name__ == '__main__':
    asyncio.run(main())
