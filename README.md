# shibui-runtime

Infrastructure runtime for headless Claude Code workers with RabbitMQ messaging.

Prompts go into a RabbitMQ queue, Docker containers pick them up, run Claude Code, and stream results back. Three components:

- **Worker** (`worker.py`) -- runs inside Docker, processes one message and exits
- **Client** (`srt` CLI) -- sends prompts, reads results, interactive REPL and TUI
- **Watcher** (`srt-watcher`) -- monitors the queue, spawns Docker containers on demand

## Install

```bash
uv sync --extra tui    # includes textual, prompt-toolkit, rich
```

## Usage

```bash
# Start RabbitMQ
docker compose -f docker/docker-compose.yml up rabbitmq -d

# Send a prompt and read the result
srt send "What are the top 5 S&P 500 stocks by dividend yield?"
srt read

# Interactive REPL with multi-agent support
srt repl

# TUI with split panes (agents, thinking stream, output, input)
srt tui

# Auto-spawn containers when messages arrive
srt-watcher
```

## Docker

```bash
docker build --network=host --secret id=env,src=.env.docker -t shibui-runtime .
docker compose -f docker/docker-compose.yml run claude
```

See [docs/RUNTIME.md](docs/RUNTIME.md) for full build/run instructions and [docs/STREAM-JSON.md](docs/STREAM-JSON.md) for the stream-json protocol design.
