# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Project Overview

runtime (older docs: shibui-runtime) is the software factory: headless Claude Code jobs, one per container, started
through RabbitMQ, with their sessions and artifacts in S3, ending in MRs for Christian. A Haiku router picks each task's
next step from a playbook's rules, and guards in code check every pick; the Linear adapter turns an issue delegated to
the factory into a task.

- [docs/OVERVIEW.md](docs/OVERVIEW.md): how it works, in short: the parts, a task, what you type.
- [docs/DESIGN.md](docs/DESIGN.md): why, and how the parts fit; its "Milestones" table holds each milestone's state.
- [docs/specs/](docs/specs/README.md): what each part does, one spec per component; the README holds the rules and each
  spec's status.
- [docs/RUNTIME.md](docs/RUNTIME.md): the image, the env files, the Linear adapter's setup, CI's registries.
- [docs/HISTORY.md](docs/HISTORY.md): the old pipeline this replaced, what was built when, the integration runs'
  records.

## Where to start a session

- Start here for the software factory: the worker, the API, the store, the orchestrator, the starter, `srt` and the
  TUI, the contracts and specs, the image (`Dockerfile`, `docker/`), and the milestones still to build.
- A job's change lands in its target repo, so review or fix that change from a session in that repo. Why a job behaved
  as it did (its spec, the image, the command line, what it loaded) is debugged here, from its record in S3 ("Running
  the factory"). The full repo and skill table is in the workspace CLAUDE.md (`../shibuihq/WORKSPACE.md`).
- Launch in this main checkout, not in a `../runtime-<name>` worktree: the memory dir is keyed on the launch path.
  Create worktrees from the session.
- Other repos' memory, read by path when a task touches them:
  `~/.claude/projects/-home-richter-work-shibui-shibuihq/memory/MEMORY.md` (product context, the repo standard),
  `~/.claude/projects/-home-richter-work-shibui-shibui-workflow/memory/MEMORY.md` (the skills). Save a new memory into
  the dir of the repo it is about, even when the session started here.
- Factory jobs load no memory and not the host's workspace rules ("What a job loads"). A rule a job in a target repo
  must follow belongs in that repo's CLAUDE.md, or in `WORKSPACE_SHARED.md` when every repo's jobs must follow it.

## Working conventions

- **Worktrees.** Never switch branches or edit files in `/home/richter/work/shibui/runtime`: it stays on master. Work
  in `git -C /home/richter/work/shibui/runtime worktree add -b <branch> ../runtime-<name> origin/master` (then
  `make init` there), and remove the worktree and the branch after the merge.
- **Run `make check` before pushing:** a push runs it as the CI `test` job ("CI"). Check the branch's pipeline is green
  before asking for a merge (`glab api 'projects/stock2market%2Fruntime/pipelines?ref=<branch>' | cat`); GitLab merges
  only on a green pipeline. Keep the suite free of RabbitMQ, S3 and the network: the tests use the fakes in
  `tests/factory_fakes.py` (a stub `claude`, a broker, S3, git).
- **Submit** with `/shibui-workflow:submit`. GitLab squashes with the template `fix: %{title}`, so MR titles are plain
  imperatives without a `fix:`/`feat:` prefix (a prefixed title gives `fix: feat: ...`, as in 8d71718).
- **Specs.** `docs/specs/README.md` holds the rules: one home per fact, requirements cited by number in code, tests and
  commits ("worker R9"), and a change that deviates from a spec changes it in the same MR. A test's docstring cites
  the spec's number (for example "playbooks D22") instead of restating the rule, so that a later change to the spec
  can't leave the test describing the old rule. The contracts are code (`factory/contracts.py`); `make schemas`
  regenerates `docs/specs/schemas/`, and a test fails when they are stale.
- **Jobs run the image, not this checkout.** The package and the `docker/*.json` configs reach the factory worker only
  after `make build` (or `make pull` of a release). Each job clones its own repo afresh, at its ref (worker R9).
- **The repos a job can target are listed in two places** that must agree (a test checks it): `REPO_URLS` in
  `factory/worker/repo.py` and the `git clone` list of the uv cache step in `Dockerfile`. Each target repo keeps a
  `make init` target (a workspace rule): the worker runs it in every job's clone, and the image build runs it to fill
  uv's cache.

## Repository Structure

Each package's spec names its modules in its **Code** line, and each module's docstring cites the requirements it
builds.

```
src/shibui_runtime/factory/  The factory (Python, src-layout, hatchling)
  contracts.py               The messages, broker names, S3 keys (contracts.md); schemas.py: `make schemas`
  topology.py                The queues and exchanges (contracts R1 to R3), declared by the worker, API, orchestrator
  worker/                    worker.md: one job per container, the image's entrypoint
  store/                     store.md: migrations/NNNN_<name>.sql (the tables' one home; applied files never change)
  api/                       api.md
  orchestrator/, router/     orchestrator.md; router/: the router's call, its frame, the guards
  playbooks/                 playbooks.md: loading, checking, rendering; template.py: a task's job template
  starter/                   starter.md
  client/                    clients.md: srt and the TUI
  linear/                    linear.md: the Linear adapter, with its own record (record/)
  management.py, envfile.py  RabbitMQ's management API (api, starter); .env.docker's credentials (orchestrator R40)
tests/                       test_factory_*.py and their helpers: factory_fakes.py (stub claude, broker, S3, git),
                             factory_rows.py (rows, a clock), factory_router.py (the router's stub claude),
                             factory_world.py (the orchestrator's world), factory_http.py and factory_api_server.py
                             (the API served), factory_samples.py, factory_prompts.py (every rendered prompt's case),
                             factory_linear.py and factory_linear_server.py (a fake Linear, the service served),
                             factory_pg.py (the record suites' Postgres), factory_starter.py (the starter's fake
                             Docker, stub kubectl and harness), fixtures/factory/
playbooks/                   question, job, software-change, test-flow, test-guards (playbooks.md)
docker/                      docker-compose.yml (the factory), mcp-servers.json (worker D15), claude.json (the
                             onboarding state), settings.json (worker D16), workspace.md (above every job's repo, R31)
docs/                        DESIGN.md, OVERVIEW.md, specs/, RUNTIME.md, HISTORY.md ("Project Overview")
Dockerfile, .dockerignore    The image ("Docker")
Makefile, .gitlab-ci.yml     The commands and CI (below)
```

## Development Commands

```bash
make init                   # = uv sync (runtime deps + the dev group: pytest/ruff/mypy)
make lint                   # ruff check src tests
make format                 # ruff format src tests
make typecheck              # mypy src
make test                   # pytest (coverage on by default), JUnit + coverage XML into reports/
make format-check           # ruff format --check src tests
make lock-check             # uv.lock up to date with pyproject.toml
make check                  # what the CI test job runs: lock-check init lint format-check typecheck test
make schemas                # docs/specs/schemas/ from factory/contracts.py (a test fails when they are stale)
make build                  # the factory's image: shibui-runtime + stock2market/runtime:{latest,<commit>} (Docker)
make pull                   # newest release from ECR, tagged shibui-runtime (tag=<version> pins one)
```

`make upload` and `make release` are the CI's ("CI"). All AWS calls use the profile `richter` locally (`AWS` in the
Makefile); CI has the group's AWS keys.

## CI

GitLab CI (`.gitlab-ci.yml`), test → build → upload → release, every job but `version` one make target in the builder
image `disco-builder` (the `default: image`, with uv, a Python 3.12, Docker and the AWS CLI):

- **`test`**, on every pipeline: `make check`, which runs `uv lock --check` first (`uv sync` and `uv run` would rewrite
  a stale lock). Its JUnit and coverage reports show in the pipeline and the MR. A failing `test` stops the pipeline,
  and the project merges an MR only on a green pipeline.
- **`build`** (`make ci-build`, on x500) and **`upload`** (branches and master: `:<commit>` to
  registry.matheplus.ninja); **`version`** (manual, master) tags the next semver with go-semrel (the squash template's
  `fix:` gives a patch), and the tag's pipeline pushes to ECR. The registries: [docs/RUNTIME.md](docs/RUNTIME.md) ("CI
  and releases").
- **No deploy job**: the factory runs on the workstation (tp2), which CI on x500 doesn't reach. Take a release with
  `make pull`; a local `make build` serves too.

uv's version is set in three places, moved together: the builder image (`disco-builder`'s Dockerfile, then the
`default: image` here), the `Dockerfile`'s `COPY --from=ghcr.io/astral-sh/uv:<version>`, and
`[tool.uv] required-version` in `pyproject.toml` (a floor).

## Running the factory

`docker compose up` starts the factory but the worker, as the project `factory` (containers `factory-<service>`):
RabbitMQ, Postgres, the API on 127.0.0.1:8000, the Linear adapter on 127.0.0.1:8010, the orchestrator, and the starter,
which runs one `factory-worker` container per waiting job. They run the image (`make build` or `make pull`) and the
playbooks built into it. In a worktree, first copy `docker/.env` from the main checkout and link `.env.docker` and
`.env.linear` (`ln -s /home/richter/work/shibui/runtime/.env.docker`, the same for `.env.linear`): Compose reads them
from the checkout it runs in, and `docker compose up` fails without `.env.linear` (linear R46). The env files and the
RabbitMQ volume: [docs/RUNTIME.md](docs/RUNTIME.md).

```bash
docker compose -f docker/docker-compose.yml up -d     # every service but factory-worker; RabbitMQ's UI at :15672 (admin, password in docker/.env)
uv tool install --editable .                          # srt on the host (clients R1); FACTORY_API_URL, default :8000; the API's token from docker/.env
srt submit runtime 'What does the starter do?' --follow    # the default playbook, question (Sonnet, read-only)
srt submit runtime '<the task>' --playbook software-change # from spec to MR through the review loop
srt submit --template job.json --follow               # the job playbook: any template fields (api R4), M1 job specs too
srt tasks; srt show <id>; srt follow <id>             # an ID or a unique prefix; show lists the router's decisions
srt reply <id> 'And the orchestrator?' --follow       # the router decides what follows (orchestrator R8)
srt approve|reject <id> [text]; srt cancel <id> [reason]; srt queues; srt tui    # in the TUI: #runtime/<playbook>, /go
srt replay <id> [--playbooks <dir>]                   # a task's decisions made again with a checkout's playbooks
FACTORY_S3_BUCKET=shibui-factory-dev srt session pull <session id> <repo>   # then: claude -r <session id>
```

- How a task runs, what you type in the TUI, and what the factory does from Linear:
  [docs/OVERVIEW.md](docs/OVERVIEW.md). `srt`'s exit codes: clients R4. The Linear adapter's secrets and setup:
  [docs/RUNTIME.md](docs/RUNTIME.md).
- A job's record in S3: its artifacts (`prompt.md`, `context.json`, `result.json`, `stderr.log`, `stream.jsonl`) under
  `artifacts/<task id>/<job id>/`, its transcript under `sessions/` (`artifact_key`, `session_key` in
  `factory/contracts.py`). `srt session pull` downloads a transcript with the host's AWS profile `richter`, so
  `claude -r <session id>` opens it in `/home/richter/work/shibui/<repo>`.
- `docker/.env` holds the broker's and Postgres's passwords and the API's token, never `.env.docker`, which every job
  gets ([docs/RUNTIME.md](docs/RUNTIME.md)). `srt` and the TUI send the token (api R24): `FACTORY_API_TOKEN` when it is
  set, or else, installed editable, its line in the checkout's `docker/.env` (clients D14). Nothing exports it: an
  exported token would be in the environment of every Claude Code session started from that shell.
- The record is Postgres (127.0.0.1:5433, database and user `factory`, the password `docker/.env`'s
  `FACTORY_POSTGRES_PASSWORD`, store R23); the store suite runs against a database of its own, its URL built from
  `docker/.env` by the shell (store I2):
  `(. docker/.env; FACTORY_TEST_DATABASE_URL=postgresql://factory:$FACTORY_POSTGRES_PASSWORD@127.0.0.1:5433/factory_test uv run pytest …)`.

## Docker

```bash
make build                  # docker build --secret id=env,src=.env.docker, tagged shibui-runtime and stock2market/runtime
                            # (in a worktree: build_env=/home/richter/work/shibui/runtime/.env.docker)
make pull                   # or take a release from ECR (see CI)
docker run -it --rm --env-file .env.docker --entrypoint zsh shibui-runtime   # a shell in the image
```

The image's entrypoint is the factory worker; it holds no clone of a target repo and no plugin (worker D26). Push it
nowhere but CI's registries ([docs/RUNTIME.md](docs/RUNTIME.md), which also has `.env.docker`'s variables and
`docker/.env`). `.dockerignore` is an allowlist and the Dockerfile copies named files, not `.`, so `.env.docker`, `.git`
and `.venv` stay out of the layers. A new file the build reads goes into both.

## What a job loads

A job is a headless `claude -p` session in a fresh clone of its repo, at the host's path
(`/home/richter/work/shibui/<repo>`, worker D7). It loads ([docs/specs/worker.md](docs/specs/worker.md) R10, R14, R15):

- the repo's committed CLAUDE.md and, above it, the factory's workspace file `/home/richter/work/shibui/CLAUDE.md`,
  which the worker writes when the job spec carries `workspace` (R31, D21): `docker/workspace.md`, then shibuihq's
  `WORKSPACE_SHARED.md` at the commit the orchestrator pinned when the task started (orchestrator R39; Compose's
  `FACTORY_WORKSPACE_RULES`). Not the host's `WORKSPACE.md` (D12). Any other `CLAUDE.md`, `CLAUDE.local.md`,
  `.claude/CLAUDE.md` or `.claude/rules/` above the repo fails the job (R10);
- no memory (`CLAUDE_CODE_DISABLE_AUTO_MEMORY=1`, D5) and nothing from the host: no mounts;
- no repo hooks (`--settings` with `disableAllHooks`, D14) and no repo `.mcp.json` (`--strict-mcp-config`); only the
  MCP servers its tool policy names, from `docker/mcp-servers.json` (D15);
- no plugin its image installs (D26), and the image's `docker/settings.json`: max effort unless the job sets `effort`
  (D16);
- its prompt on stdin, and its result schema as `--json-schema` (D2).

## Code Style

Single quotes, 120 char lines, ruff lint+format (force-single-line imports), mypy with `disallow_untyped_defs`.
