# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Project Overview

shibui-runtime is the infrastructure layer for headless Claude Code workers. It provides a RabbitMQ-based messaging system with two modes:

1. **Single-shot worker** — prompts published to a queue, picked up by Docker containers running Claude Code, results streamed back.
2. **Multi-stage pipeline** — tasks flow through configurable workflows (e.g. Plan → Implement → Review) with automatic rework loops and structured output via MCP tools.

Four main components: worker (single-shot, runs inside Docker), pipeline worker (stage-aware, runs inside Docker), client (runs on host), and watcher (spawns Docker containers on demand).

## Repository Structure

```
src/shibui_runtime/       Python package (src-layout, hatchling)
  constants.py            Queue names, AMQP defaults, pipeline constants
  agent.py                Agent model + state persistence
  worker.py               Single-shot RabbitMQ worker (async, aio-pika)
  pipeline_worker.py      Stage-aware pipeline worker (envelope routing)
  envelope.py             TaskEnvelope model, WORKFLOWS config, StageResult
  topology.py             RabbitMQ exchange/queue declarations (from WORKFLOWS)
  mcp_pipeline_result.py  MCP server: report_result tool for structured output
  watcher.py              Long-running queue poller, spawns Docker containers
  prompts/                System prompt templates per workflow/stage
    plan-implement-review/
      plan.md             Planner prompt template
      implement.md        Implementer prompt template
      review.md           Reviewer prompt template
  client/                 CLI client with 6 subcommands
    cli.py                Argparse entry point (srt command)
    send.py, read.py      Simple queue publish/consume
    stream.py             Stream thinking/text queues to stdout
    repl.py               Interactive multiplexed REPL (prompt-toolkit)
    tui.py                Textual TUI with split panes
    pipeline.py           Submit tasks to the multi-stage pipeline
docker/                   Docker support files
  docker-compose.yml      RabbitMQ + claude + claude-pipeline services
  entrypoint.sh           Repo clone/pull, plugin install
  rabbitmq.conf           RabbitMQ config
  mcp.json                MCP config for legacy worker
  mcp-pipeline.json       MCP config for pipeline worker (adds report_result)
  claude.json             Claude Code session config
  settings.json           Claude Code settings
k8s/                      Kubernetes manifests
docs/                     RUNTIME.md (build/run), STREAM-JSON.md (protocol)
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
# Single-shot flow
srt send "prompt"           # Publish a prompt to the input queue
srt read                    # Read the next output message
srt repl                    # Interactive multiplexed REPL with agent management
srt stream                  # Stream thinking/text queues to stdout
srt tui                     # Textual TUI with split panes

# Multi-stage pipeline
srt pipeline "task description" --repo shibuihq   # Submit to plan-implement-review pipeline
srt pipeline "task" --workflow plan-implement-review --max-iterations 3

# Watcher (spawns containers for both flows)
srt-watcher                 # Long-running queue poller, spawns containers
```

## Docker

```bash
docker build --network=host --secret id=env,src=.env.docker -t shibui-runtime .
docker compose -f docker/docker-compose.yml up rabbitmq -d
docker compose -f docker/docker-compose.yml run claude           # single-shot worker
docker compose -f docker/docker-compose.yml run -e STAGE=plan claude-pipeline  # pipeline worker
```

## Architecture

### Single-shot flow (legacy)

```
srt send → claude.input → watcher → Docker (claude service) → worker.py → claude -p
claude stdout → worker.py → claude.output → srt read
Streaming: thinking/text deltas → claude.thinking/claude.text → srt stream/tui
```

### Multi-stage pipeline flow

```
srt pipeline → agent.exchange (topic) → task.plan → plan.work
  → watcher → Docker (claude-pipeline, STAGE=plan) → pipeline_worker.py
    → claude -p (plan prompt) → report_result MCP tool → task.implement
      → pipeline_worker.py (STAGE=implement) → claude -p → report_result → task.review
        → pipeline_worker.py (STAGE=review) → claude -p → report_result
          → approved: task.complete → results.queue
          → rework:   task.implement (iteration++) — session resumed
          → rejected: task.failed → failures.queue
```

### Key concepts

- **TaskEnvelope** — JSON message that accumulates context as it flows through stages. Contains workflow name, current stage, iteration count, and results from each completed stage.
- **WORKFLOWS** — config dict mapping workflow names to ordered stage lists. Adding a new workflow = new entry + new prompt files.
- **report_result** — MCP tool that Claude calls to submit structured output. Pipeline worker reads the result file after Claude exits.
- **Session resume** — on rework iterations, the pipeline worker passes `--resume` with the previous session ID so Claude retains full conversation context.

## Code Style

Single quotes, 120 char lines, ruff lint+format, mypy strict-ish.
