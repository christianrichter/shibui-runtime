# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Project Overview

shibui-runtime is the infrastructure layer for headless Claude Code workers. It provides a RabbitMQ-based messaging system where tasks flow through configurable multi-stage workflows (e.g. Plan → Implement → Review) with automatic rework loops and structured output via MCP tools.

Three main components: pipeline worker (stage-aware, runs inside Docker), client (runs on host), and watcher (spawns Docker containers on demand).

## Repository Structure

```
src/shibui_runtime/       Python package (src-layout, hatchling)
  common/                 Shared contract: both client and server import from here
    constants.py          Queue names, AMQP defaults, pipeline constants
    db.py                 TaskStore: async PostgreSQL task state (shared by worker + clients)
    envelope.py           TaskEnvelope model, WORKFLOWS config, StageResult
    topology.py           RabbitMQ exchange/queue declarations (from WORKFLOWS)
    progress.py           ProgressEvent model for stage lifecycle events
    management_api.py     RabbitMQ management HTTP API helpers (queue depths)
    migrations/           SQL schema files (run by TaskStore.ensure_schema)
  client/                 CLI client (srt command, runs on host)
    cli.py                Argparse entry point (3 subcommands: tui, pipeline, show)
    pipeline.py           Submit tasks + show stage results
    pipeline_task.py      PipelineTask model + row_to_pipeline_task DB helper
    tui/                  Textual TUI subpackage
      app.py              PipelineTUI App class + tui() entry
      commands.py         Command dispatch / submit / reply / advance
      messages.py         AMQP consumer callbacks (progress/response/result/failure)
      widgets.py          HistoryTextArea (multi-line input with history)
      format.py           Pure display helpers (age_str, stage_display, STATUS_ICONS)
  server/                 Worker-side code (runs inside Docker container)
    claude.py             Shared Claude execution: run claude -p, stream to queues
    pipeline_worker.py    Stage-aware pipeline worker (envelope routing)
    watcher.py            Long-running queue poller, spawns Docker containers
    mcp_pipeline_result.py  MCP server: report_result tool for structured output
    prompts/              System prompt templates per workflow/stage
      plan-implement-review/
        plan.md           Planner prompt template
        implement.md      Implementer prompt template
        review.md         Reviewer prompt template
      direct/
        execute.md        Single-pass execution prompt template
docker/                   Docker support files
  docker-compose.yml      RabbitMQ + PostgreSQL + claude-pipeline services
  entrypoint.sh           Repo clone/pull, plugin install
  rabbitmq.conf           RabbitMQ config
  mcp-pipeline.json       MCP config for pipeline worker (exposes report_result)
  claude.json             Claude Code session config
  settings.json           Claude Code settings
k8s/                      Kubernetes manifests (pod.yaml)
docs/                     RUNTIME.md (build/run), STREAM-JSON.md (protocol)
Dockerfile                Ubuntu 24.04 image with Claude Code + tooling
```

## Development Commands

```bash
uv sync                     # Install all runtime dependencies (TUI included)
uv sync --extra dev         # Add dev tooling (pytest, ruff, mypy)
ruff check src tests        # Lint
ruff format src tests       # Format
mypy src                    # Type check
pytest                      # Run tests
```

## CLI Usage

```bash
srt tui                     # Interactive TUI for pipeline task monitoring and submission
srt pipeline "task description" --repo shibuihq   # Submit to plan-implement-review pipeline
srt pipeline "task" --workflow plan-implement-review --max-iterations 3
srt show <task-id>          # Show stage results for a pipeline task
srt show <task-id> --stage plan  # Show only plan results

# Watcher (spawns containers)
srt-watcher                 # Long-running queue poller, spawns containers
```

## Docker

```bash
docker build --network=host --secret id=env,src=.env.docker -t shibui-runtime .
docker compose -f docker/docker-compose.yml up rabbitmq postgres -d
docker compose -f docker/docker-compose.yml run -e STAGE=plan claude-pipeline  # pipeline worker
```

## Architecture

See [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) for the full pipeline component model (workflows, stages, verdicts, session resume, routing).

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
- **WORKFLOWS** — config dict in `common/envelope.py` mapping workflow names to ordered stage lists. Four workflows: `plan-implement-review` (3 stages), `brainstorm-pipeline` (4 stages: chat + plan-implement-review), `direct` (single-pass), and `ask` (post-mortem Q&A). Adding a new workflow = new entry + new prompt files.
- **Verdicts** — routing decisions (`complete`, `fail`, `prev`, `respond`, or absent) that control how the envelope moves through the workflow.
- **report_result** — MCP tool that Claude calls to submit structured output. Pipeline worker reads the result file after Claude exits. Each task gets its own result file via `PIPELINE_RESULT_PATH` env var.
- **Session resume** — on rework iterations and chat continuation, the pipeline worker passes `--resume` with the previous session ID so Claude retains full conversation context.
- **TaskStore** — async PostgreSQL store (`common/db.py`) that centralises task state. The worker writes state transitions (stage started, completed, failed); clients read from the DB. Connection via `DATABASE_URL` env var (default `postgresql://shibui:shibui@localhost:5433/shibui_runtime`). Schema auto-created on first connect.

## Prompt Templates

Templates in `src/shibui_runtime/server/prompts/` are rendered with jinja2. The reserved sequences are `{{ var }}` for substitution and `{% tag %}` for control flow — single `{` and `}` characters are safe (e.g. JSON examples need no escaping). Templates receive `envelope.model_dump()` as context, so any `TaskEnvelope` field is a top-level variable and accumulated stage outputs use dot-access (`{{ results.plan.data.response }}`). To embed a literal `{{` use `{{ '{{' }}`.

## Code Style

Single quotes, 120 char lines, ruff lint+format, mypy strict-ish.
