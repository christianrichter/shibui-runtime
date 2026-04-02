# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Project Overview

shibui-runtime is the infrastructure layer for headless Claude Code workers. It provides a RabbitMQ-based messaging system where prompts are published to a queue, picked up by Docker containers running Claude Code, and results streamed back. Three main components: worker (runs inside Docker), client (runs on host), and watcher (spawns Docker containers on demand).

## Repository Structure

```
src/shibui_runtime/       Python package (src-layout, hatchling)
  constants.py            Queue names, AMQP defaults, shared config
  agent.py                Agent model + state persistence
  worker.py               Single-shot RabbitMQ worker (async, aio-pika)
  watcher.py              Long-running queue poller, spawns Docker containers
  client/                 CLI client with 5 subcommands
    cli.py                Argparse entry point (srt command)
    send.py, read.py      Simple queue publish/consume
    stream.py             Stream thinking/text queues to stdout
    repl.py               Interactive multiplexed REPL (prompt-toolkit)
    tui.py                Textual TUI with split panes
docker/                   Docker support files (compose, entrypoint, rabbitmq.conf, mcp.json)
k8s/                      Kubernetes manifests
docs/                     RUNTIME.md (build/run), STREAM-JSON.md (protocol design)
Dockerfile                Ubuntu 24.04 image with Claude Code + tooling
```

## Development Commands

```bash
uv sync --all-extras        # Install all dependencies (including TUI + dev)
uv sync                     # Install base dependencies only (worker/watcher)
ruff check src tests        # Lint
ruff format src tests       # Format
mypy src                    # Type check
pytest                      # Run tests
```

## CLI Usage

```bash
srt send "prompt"           # Publish a prompt to the input queue
srt read                    # Read the next output message
srt repl                    # Interactive multiplexed REPL with agent management
srt stream                  # Stream thinking/text queues to stdout
srt tui                     # Textual TUI with split panes
srt-watcher                 # Long-running queue poller, spawns containers
```

## Docker

```bash
docker build --network=host --secret id=env,src=.env.docker -t shibui-runtime .
docker compose -f docker/docker-compose.yml up rabbitmq -d
docker compose -f docker/docker-compose.yml run claude
```

## Architecture

Messages flow: srt (client) -> RabbitMQ -> srt-watcher -> Docker container -> worker.py -> claude -p
Results flow: claude stdout -> worker.py -> RabbitMQ -> srt (client)
Stream flow: thinking/text deltas published to separate queues, consumed by srt stream/tui

## Code Style

Single quotes, 120 char lines, ruff lint+format, mypy strict-ish.
