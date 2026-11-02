# runtime

The software factory: headless Claude Code jobs, one per container, started through RabbitMQ, with their sessions and
artifacts in S3. The design is [docs/DESIGN.md](docs/DESIGN.md); what each part does is in [docs/specs/](docs/specs/).

Built so far is M1, the worker ([docs/specs/worker.md](docs/specs/worker.md)): it takes one job spec from
`factory.jobs.<pool>`, clones the job's repo, runs `claude -p` with the job's result schema, streams events, uploads
the session and the artifacts to S3, reports the result and exits. Until M2 (the API and an orchestrator) a dev tool
starts jobs by hand.

## Install

```bash
make init               # uv sync: runtime deps + dev tooling
make check              # what CI runs: lock, lint, format, mypy, tests
make build              # the worker image, shibui-runtime (needs .env.docker as the build secret)
```

## Usage

```bash
docker compose -f docker/docker-compose.yml up rabbitmq -d
uv run python -m shibui_runtime.factory.devtool submit job.json --follow --run
```

See [CLAUDE.md](CLAUDE.md) ("Running the factory worker") for the dev tool and [docs/RUNTIME.md](docs/RUNTIME.md) for
the image. The old pipeline (`srt`, the TUI, the Plan → Implement → Review stages) was deleted on Nov 2 2026; its code
is at commit `945bbc7`.
