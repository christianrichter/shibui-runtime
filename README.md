# shibui-runtime

Infrastructure runtime for headless Claude Code workers with RabbitMQ messaging.

Tasks are submitted to a RabbitMQ-based pipeline, routed through multi-stage workflows (default: Plan → Implement → Review), and executed by Docker containers running Claude Code. Three components:

- **Pipeline worker** (`pipeline_worker.py`) -- stage-aware, runs inside Docker, reads one envelope, runs Claude with the stage prompt, routes the envelope to the next stage
- **Client** (`srt` CLI) -- submits pipeline tasks, inspects stage results, runs the TUI
- **Watcher** (`srt-watcher`) -- monitors stage queues and spawns Docker containers on demand

## Install

```bash
uv sync                 # runtime deps (TUI included) + dev tooling; same as make init
uv tool install --python 3.12 --editable .    # srt and srt-watcher on PATH; once, in the main checkout
```

The tool is editable, so `srt` runs the main checkout's current code. Rerun the install with `--reinstall` after a dependency change.

## Usage

```bash
# Start RabbitMQ and Postgres (task state)
docker compose -f docker/docker-compose.yml up rabbitmq postgres -d

# Submit a pipeline task
srt pipeline "Add a /health endpoint to serve.py" --repo shibuihq

# Show stage results for a task
srt show <task-id>

# Interactive TUI for monitoring and submitting tasks
srt tui

# Auto-spawn containers when messages arrive on stage queues
srt-watcher
```

## Docker

```bash
docker build --secret id=env,src=.env.docker -t shibui-runtime .
docker compose -f docker/docker-compose.yml run -e STAGE=plan claude-pipeline
```

See [docs/RUNTIME.md](docs/RUNTIME.md) for full build/run instructions and [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) for the pipeline component model. [docs/DESIGN.md](docs/DESIGN.md) is the planned rebuild as a software factory.
