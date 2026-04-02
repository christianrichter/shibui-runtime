# Claude CLI Stream-JSON Protocol & Persistent Worker Design

Research from 2026-03-25. Protocol details sourced from Claude Code CLI v2.1.81 binary analysis, Agent SDK source, and community implementations. The protocol is largely undocumented by Anthropic ([tracking issue](https://github.com/anthropics/claude-code/issues/24594)).

## Current Architecture (one-shot)

```
rabbitmq-client.py → RabbitMQ → docker_rabbitmq.py → container → claude_worker.py → claude -p "prompt"
```

One container per message. Session continuity via `--resume <session_id>`. Process exits after each response.

## Stream-JSON Alternative (persistent)

```
rabbitmq-client.py → RabbitMQ → docker_rabbitmq.py → long-lived container → claude_worker.py
                                                                                  │
                                                                           claude -p --input-format stream-json
                                                                           (one process, multiple messages via stdin)
```

One container with one claude process that stays alive. Messages fed via stdin (NDJSON). No `--resume` needed.

---

## Stream-JSON Input Protocol

### CLI invocation

```bash
claude -p \
  --input-format stream-json \
  --output-format stream-json \
  --verbose \
  --dangerously-skip-permissions \
  --mcp-config /home/richter/worker/mcp.json \
  --allowedTools "mcp__shibui-finance__*" \
  --include-partial-messages
```

No prompt in argv, no `--resume`. Stdin is the input channel. Process stays alive until stdin closes.

### Input messages (parent → claude, one JSON per line on stdin)

#### User message
```json
{"type": "user", "message": {"role": "user", "content": "your prompt here"}}
```
- `message.role` must be `"user"` (CLI validates this)
- `content`: string or array of content blocks
- Optional: `uuid` for tracking

#### Cancel current response
```json
{"type": "control", "action": "cancel"}
```
- Gracefully stops current response generation
- Process stays alive, ready for next message
- Claude emits a `result` with subtype `error_during_execution`
- Gotcha: resuming a cancelled session with `--resume` can fail (Agent SDK issue #69). Not relevant in persistent mode since the process stays alive

#### Permission response
```json
{"type": "control_response", "response": {"request_id": "req_1_abc", "subtype": "success"}}
```
Not needed with `--dangerously-skip-permissions`.

#### Keep-alive heartbeat
```json
{"type": "keep_alive"}
```
Prevents timeout. No response emitted.

#### Update environment variables
```json
{"type": "update_environment_variables", "variables": {"KEY": "value"}}
```

#### Error handling
- Unknown message types: logged as warning, ignored, won't crash
- Invalid JSON (malformed line): logs error, exits with code 1. Must validate before writing

### Output messages (claude → parent, NDJSON on stdout)

| Type | Subtype | Meaning |
|---|---|---|
| `system` | `init` | Session started. Contains `session_id` |
| `stream_event` | (content_block_delta) | Thinking/text deltas (same as current one-shot output) |
| `assistant` | — | Complete assistant message |
| `result` | `success` | Task completed, contains `result` text |
| `result` | `error_during_execution` | Runtime error (e.g. after cancel) |
| `result` | `error_max_turns` | Hit turn limit |
| `result` | `error_max_budget_usd` | Hit cost limit |

All result types include: `total_cost_usd`, `usage`, `num_turns`, `session_id`.

After emitting a `result`, the process waits for the next stdin message. It does NOT exit.

### Process lifecycle

| Event | Behavior |
|---|---|
| Send user message | Claude processes it, emits stream events + result |
| Send cancel | Current response stops, `error_during_execution` result emitted |
| Send keep_alive | No response, resets timeout |
| Close stdin (EOF) | Pending tool permissions rejected. Current response finishes. Process exits cleanly |
| SIGTERM/SIGINT/SIGHUP | Immediate `process.exit()` — no graceful shutdown in `--print` mode |

**Key implication:** to cancel cleanly, use the cancel message, not signals. To shut down cleanly, close stdin.

---

## Implementation Design

### Mode selection

Environment variable `WORKER_MODE`:
- `oneshot` (default): current behavior, unchanged
- `persistent`: long-lived process with stream-json

### RabbitMQ message format

```python
# One-shot (current, default)
headers = {"session_id": "abc", "repo": "shibuihq"}

# Persistent session message
headers = {"session_id": "abc", "repo": "shibuihq", "mode": "persistent"}

# Cancel command
headers = {"session_id": "abc", "action": "cancel"}
```

### claude_worker.py: new `run_claude_persistent()` function

```python
async def run_claude_persistent(channel) -> None:
    """Long-lived worker: keep one claude process, feed messages from queue."""
    cmd = [
        "claude", "-p",
        "--input-format", "stream-json",
        "--output-format", "stream-json",
        "--verbose",
        "--dangerously-skip-permissions",
        "--mcp-config", os.path.join(WORKER_DIR, "mcp.json"),
        "--allowedTools", "mcp__shibui-finance__*",
        "--include-partial-messages",
    ]

    proc = await asyncio.create_subprocess_exec(
        *cmd,
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
        limit=10 * 1024 * 1024,
    )

    # Drain stderr concurrently (same pattern as one-shot)
    stderr_chunks: list[bytes] = []
    async def drain_stderr():
        async for chunk in proc.stderr:
            stderr_chunks.append(chunk)
            log.warning("claude stderr: %s", chunk.decode(errors="replace").rstrip())
    asyncio.create_task(drain_stderr())

    # Background task: read stdout, publish events, collect results
    result_queue: asyncio.Queue[dict] = asyncio.Queue()
    session_id: str | None = None

    async def read_stdout():
        nonlocal session_id
        async for raw_line in proc.stdout:
            line = raw_line.decode(errors="replace").strip()
            if not line:
                continue
            try:
                event = json.loads(line)
            except json.JSONDecodeError:
                continue

            # Capture session_id from init
            if event.get("subtype") == "init" and event.get("session_id"):
                session_id = event["session_id"]
                log.info("session: %s", session_id)

            # Stream thinking/text deltas
            if (event.get("type") == "stream_event"
                    and event.get("event", {}).get("type") == "content_block_delta"):
                delta = event["event"].get("delta", {})
                delta_type = delta.get("type")
                if delta_type == "thinking_delta":
                    await channel.default_exchange.publish(
                        aio_pika.Message(body=delta["thinking"].encode(), content_type="text/plain"),
                        routing_key=THINKING_QUEUE,
                    )
                elif delta_type == "text_delta":
                    await channel.default_exchange.publish(
                        aio_pika.Message(body=delta["text"].encode(), content_type="text/plain"),
                        routing_key=TEXT_QUEUE,
                    )

            # Collect result events
            if event.get("type") == "result":
                await result_queue.put(event)

    stdout_task = asyncio.create_task(read_stdout())

    # Main loop: consume messages from RabbitMQ, feed to claude stdin
    input_q = await channel.declare_queue(INPUT_QUEUE, durable=True)

    async def send_to_claude(msg_json: str):
        proc.stdin.write((msg_json + "\n").encode())
        await proc.stdin.drain()

    try:
        while proc.returncode is None:
            msg = await input_q.get(fail=False)
            if msg is None:
                await send_to_claude('{"type": "keep_alive"}')
                await asyncio.sleep(2)
                continue

            async with msg.process():
                headers = msg.headers or {}
                action = headers.get("action")

                if action == "cancel":
                    log.info("cancel requested")
                    await send_to_claude('{"type": "control", "action": "cancel"}')
                    result = await asyncio.wait_for(result_queue.get(), timeout=30)
                    await channel.default_exchange.publish(
                        aio_pika.Message(
                            body=json.dumps({"cancelled": True}).encode(),
                            content_type="text/plain",
                            correlation_id=msg.correlation_id,
                            headers={"session_id": session_id} if session_id else {},
                        ),
                        routing_key=OUTPUT_QUEUE,
                    )
                    continue

                # Regular user message
                prompt = msg.body.decode(errors="replace").strip()
                log.info("sending to claude: %s", repr(prompt[:80]))
                user_msg = json.dumps({
                    "type": "user",
                    "message": {"role": "user", "content": prompt},
                })
                await send_to_claude(user_msg)

                result = await result_queue.get()
                response = result.get("result", json.dumps(result))
                await channel.default_exchange.publish(
                    aio_pika.Message(
                        body=response.encode(),
                        content_type="text/plain",
                        correlation_id=msg.correlation_id,
                        headers={"session_id": session_id} if session_id else {},
                    ),
                    routing_key=OUTPUT_QUEUE,
                )
                log.info("published %d chars to %s", len(response), OUTPUT_QUEUE)

    finally:
        if proc.stdin and not proc.stdin.is_closing():
            proc.stdin.close()
        await stdout_task
        await proc.wait()
        log.info("claude process exited %d", proc.returncode)
```

### claude_worker.py: modified `main()`

```python
async def main():
    mode = os.environ.get("WORKER_MODE", "oneshot")

    conn = await aio_pika.connect_robust(AMQP_URL)
    channel = await conn.channel()

    await channel.declare_queue(INPUT_QUEUE, durable=True)
    await channel.declare_queue(OUTPUT_QUEUE, durable=True)
    await channel.declare_queue(THINKING_QUEUE, durable=True)
    await channel.declare_queue(TEXT_QUEUE, durable=True)

    if mode == "persistent":
        log.info("starting in persistent mode")
        await run_claude_persistent(channel)
    else:
        # Existing one-shot logic (unchanged)
        ...

    await conn.close()
```

### rabbitmq-client.py: add `/cancel @agent`

```python
if line.startswith("/cancel "):
    name = line.split()[1].lstrip("@")
    agent = agents_by_name.get(name)
    if not agent:
        print(f"No agent '{name}'")
        continue
    headers = {"action": "cancel"}
    if agent.session_id:
        headers["session_id"] = agent.session_id
    ch.basic_publish(
        exchange="",
        routing_key=INPUT_QUEUE,
        body=b"",
        properties=pika.BasicProperties(
            correlation_id=name,
            headers=headers,
        ),
    )
    print(f"[{name}] cancel sent")
```

### docker_rabbitmq.py changes

For persistent mode, the orchestrator needs to:
1. Spawn a long-lived container (not `--rm` per message)
2. Track which sessions have running containers
3. Route messages to the right container (or let the container pull from a session-specific queue)

Simplest approach: one persistent container pulls from the shared `claude.input` queue. Start simple, add per-session routing later if needed.

---

## Known Gotchas

1. **Orphaned processes**: If the container dies without closing stdin, the claude process may linger (Agent SDK issue [#142](https://github.com/anthropics/claude-agent-sdk-typescript/issues/142)). Mitigation: `--init` flag in Docker (tini as PID 1 reaps orphans).

2. **Resume after cancel**: `--resume` on a cancelled session can fail (Agent SDK issue [#69](https://github.com/anthropics/claude-agent-sdk-typescript/issues/69)). Not an issue in persistent mode (same process), but matters if switching back to one-shot for the same session.

3. **Invalid JSON kills the process**: A malformed line on stdin causes exit code 1. Must validate JSON before writing to stdin.

4. **Memory accumulation**: Persistent process accumulates conversation context. Context compaction kicks in but memory usage may grow over long sessions.

5. **Single consumer**: One persistent container consumes from the shared queue. Multiple persistent containers would compete for messages. For multi-session support, use per-session queues or add routing logic.
