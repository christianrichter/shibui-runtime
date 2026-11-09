# runtime

The software factory: headless Claude Code jobs, one per container, started through RabbitMQ, with their sessions and
artifacts in S3, ending in merge requests. A Haiku router picks each task's next step from a playbook's rules, and
guards in code check every pick.

Built: M1, the worker; M2, the API, Postgres, the starter and the clients (`srt` and its TUI); M3, the orchestrator with
the router, the guards and the playbooks (`question`, `job`, `software-change`); M4, the Linear adapter, whose
integration runs (linear I1 to I8) are pending. Later milestones are planned.

- [docs/OVERVIEW.md](docs/OVERVIEW.md): how it works, in short: the parts, a software-change task, what you type.
- [docs/DESIGN.md](docs/DESIGN.md): why, and how the parts fit; the milestones.
- [docs/specs/](docs/specs/README.md): what each part does exactly, one spec per component, with each one's status.
- [docs/RUNTIME.md](docs/RUNTIME.md): the image.
- [docs/HISTORY.md](docs/HISTORY.md): the old pipeline this replaced, and the MRs that built the factory.

## Install

```bash
make init               # uv sync: runtime deps + dev tooling
make check              # what CI runs: lock, lint, format, mypy, tests
make build              # the factory's image, shibui-runtime (needs .env.docker as the build secret)
```

## Usage

The first start needs `docker/.env`, the broker's password: [docs/RUNTIME.md](docs/RUNTIME.md) has the command.

```bash
docker compose -f docker/docker-compose.yml up -d     # the factory: every service but the worker, which the starter runs
uv tool install --editable .                          # srt on the host
srt submit runtime 'What does the starter do?' --follow
srt submit runtime '<the task>' --playbook software-change
srt tui
```

See [CLAUDE.md](CLAUDE.md) ("Running the factory") for every `srt` command.
