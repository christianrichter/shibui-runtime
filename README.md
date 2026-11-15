# runtime

The software factory: headless Claude Code jobs, one per container, started through RabbitMQ, with their sessions and
artifacts in S3, ending in merge requests. A Haiku router picks each task's next step from a playbook's rules, and
guards in code check every pick.

What exists: the worker; the API, Postgres, the starter and the clients (`srt` and its TUI); the orchestrator with the
router, the guards and the playbooks (`question`, `job`, `software-change`); the Linear adapter. Each milestone's state,
and what is planned: [docs/DESIGN.md](docs/DESIGN.md) ("Milestones").

- [docs/OVERVIEW.md](docs/OVERVIEW.md): how it works, in short: the parts, a software-change task, what you type.
- [docs/DESIGN.md](docs/DESIGN.md): why, and how the parts fit; the milestones and their state.
- [docs/specs/](docs/specs/README.md): what each part does exactly, one spec per component, with each one's status.
- [docs/RUNTIME.md](docs/RUNTIME.md): the image, its env files, and the factory on x500's cluster.
- [docs/HISTORY.md](docs/HISTORY.md): the old pipeline this replaced, and the MRs that built the factory.

## Install

```bash
make init               # uv sync: runtime deps + dev tooling
make check              # what CI runs: lock, lint, format, mypy, tests (kubectl on PATH)
make build              # the factory's image, shibui-runtime
```

## Usage

The factory runs on x500's microk8s cluster, where CI deploys every merge to master (`k8s/`,
[docs/RUNTIME.md](docs/RUNTIME.md), "The factory on x500"). `srt` reaches its API on the tailnet (`FACTORY_API_URL`,
CLAUDE.md, "Running the factory") with the token in `docker/.env`, the file of the broker's and Postgres's passwords and
the API's token: [docs/RUNTIME.md](docs/RUNTIME.md) has the command that makes it.

```bash
uv tool install --editable .                          # srt on the host
srt submit runtime 'What does the starter do?' --follow
srt submit runtime '<the task>' --playbook software-change
srt tui
```

See [CLAUDE.md](CLAUDE.md) ("Running the factory") for every `srt` command.
