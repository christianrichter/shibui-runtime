# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Project Overview

runtime (older docs: shibui-runtime) is the software factory: headless Claude Code jobs, one per container, started through RabbitMQ, with their sessions and artifacts in S3, ending in MRs for Christian. The design is [docs/DESIGN.md](docs/DESIGN.md); what each part does is in [docs/specs/](docs/specs/), one spec per milestone.

Built so far is M1, the worker ([docs/specs/worker.md](docs/specs/worker.md)): it takes one job spec from `factory.jobs.<pool>`, clones the job's repo, runs `claude -p` with the job's result schema, streams what happens, uploads the session and the artifacts to S3, reports the result and exits. Until M2 (the API, Postgres, a minimal orchestrator) a dev tool starts jobs by hand.

The old pipeline (the `srt` CLI and TUI, the Plan → Implement → Review stages, the watcher) was deleted after M1, on Nov 2 2026; nobody used it. Its code is at commit `945bbc7`, and DESIGN.md ("The old pipeline's code") names what M2 and M3 port from it.

## Where to start a session

Claude Code loads the launch directory's CLAUDE.md, the workspace `../CLAUDE.md` and the launch directory's auto-memory only (`~/.claude/projects/<launch-path>/memory/`, first 200 lines of MEMORY.md). A session started here does not load another repo's CLAUDE.md or memory.

- Start here for the software factory: the worker, the dev tool, the contracts and specs, the image (`Dockerfile`, `docker/`), and the milestones still to build.
- A job's change lands in its target repo, so review or fix that change from a session in that repo. Why a job behaved as it did (its spec, the image, the command line, what it loaded) is debugged here; its transcript and artifacts are in S3 ("Running the factory worker"). The full repo and skill table is in the workspace CLAUDE.md (`../shibuihq/WORKSPACE.md`).
- Launch in this main checkout, not in a `../runtime-<name>` worktree: the memory dir is keyed on the launch path. Create worktrees from the session.
- Other repos' memory, read by path when a task touches them: `~/.claude/projects/-home-richter-work-shibui-shibuihq/memory/MEMORY.md` (product context, the repo standard), `~/.claude/projects/-home-richter-work-shibui-shibui-workflow/memory/MEMORY.md` (the skills, among them the plugin the image installs). Save a new memory into the dir of the repo it is about, even when the session started here.
- Factory jobs load no memory and no workspace rules ("What a job loads"): a rule a job in a target repo must follow belongs in that repo's CLAUDE.md.

## Working conventions

- **Worktrees.** Never switch branches or edit files in `/home/richter/work/shibui/runtime`: it stays on master. Work in `git -C /home/richter/work/shibui/runtime worktree add -b <branch> ../runtime-<name> origin/master` (then `make init` there), and remove the worktree and the branch after the merge.
- **Run `make check` before pushing:** a push runs it as the CI `test` job ("CI"). Check the branch's pipeline is green before asking for a merge (`glab api 'projects/stock2market%2Fruntime/pipelines?ref=<branch>' | cat`); GitLab merges only on a green pipeline. Keep the suite free of RabbitMQ, S3 and the network: the tests use the fakes in `tests/factory_fakes.py` (a stub `claude`, a broker, S3, git).
- **Submit** with `/shibui-workflow:submit`. GitLab squashes with the template `fix: %{title}`, so MR titles are plain imperatives without a `fix:`/`feat:` prefix (a prefixed title gives `fix: feat: ...`, as in 8d71718).
- **Specs.** `docs/specs/README.md` holds the rules: one home per fact, requirements cited by number in code, tests and commits ("worker R9"), and a change that deviates from a spec changes it in the same MR. The contracts are code (`factory/contracts.py`); `make schemas` regenerates `docs/specs/schemas/`, and a test fails when they are stale.
- **Jobs run the image, not this checkout.** The package, the `docker/*.json` configs and the `shibui-workflow` plugin reach the factory worker only after `make build` (or `make pull` of a release). Each job clones its own repo afresh, at its ref (worker R9).
- **The repos a job can target are listed in two places** that must agree (a test checks it): `REPO_URLS` in `factory/worker/repo.py` and the `git clone` list of the uv cache step in `Dockerfile`. Each target repo keeps a `make init` target (a workspace rule): the worker runs it in every job's clone, and the image build runs it to fill uv's cache.

## Repository Structure

```
src/shibui_runtime/       Python package (src-layout, hatchling)
  factory/                The software factory (docs/DESIGN.md)
    contracts.py          The messages (job spec, results, events, commands), broker names, S3 keys
    schemas.py            make schemas: docs/specs/schemas/ from contracts.py
    topology.py           Declares the factory's queues and exchanges (contracts R1 to R3)
    devtool.py            Starts jobs by hand until M2: submit, follow, session pull (worker R26)
    worker/               The factory worker (docs/specs/worker.md): python3 -m shibui_runtime.factory.worker
      main.py             The start: the configuration check (R1 to R4), then one job
      job.py              One job, from the message to the exit code (R5 to R22)
      broker.py           RabbitMQ: the job message, result messages with confirms, heartbeats, events
      repo.py             git's credentials, the partial clone at the job's ref, no workspace rules (R4, R9, R10)
      command.py          The `claude -p` command line and the MCP selection (R14, D15)
      process.py          Running `claude -p`: stdin, stdout line by line, the wall-clock limit (R18)
      stream.py           stream-json lines to events (R16, R17); stream.jsonl (R20)
      outcome.py          The outcome from the last result event (R19)
      storage.py          S3: the bucket check, the prompt, the session restore, the uploads (R2, R11, R12, R20)
      config.py           The configuration and the environment Claude Code runs in (R1, R3, R15)
tests/                    test_factory_*.py; factory_fakes.py (stub claude, fake broker, S3, git); fixtures/factory/
docker/                   Docker support files
  docker-compose.yml      rabbitmq, rabbitscout (queue UI, :3000), factory-worker; postgres for M2 (unused yet)
  rabbitmq.conf           RabbitMQ config (Compose doesn't mount it)
  mcp-servers.json        The factory's MCP catalog (worker D15): the servers a job's tool policy may name
  claude.json             Claude Code account/onboarding state (copied to ~/.claude.json)
  settings.json           Claude Code settings for jobs (max effort, thinking on; worker D16)
k8s/pod.yaml              Stub pod manifest (image `test`, fixed prompt); Kubernetes is M5
docs/                     DESIGN.md: the software factory (M1 built, M2 to M6 planned), drawn in
                          factory-architecture.excalidraw/.svg; specs/: what each part does, per milestone
                          (README.md: the rules and the template; schemas/: generated); RUNTIME.md: the image
Dockerfile                Ubuntu 24.04 + Claude Code (pinned) + tooling, the plugin, the MCP catalog, uv's cache
.dockerignore             Allowlist of the files the image build reads (keeps .env.docker out)
Makefile                  init/lint/format/typecheck/test, the CI checks (check), schemas, image
                          build/upload/release/pull, deploy (copied from gamble; deploy/envs/ doesn't exist)
.gitlab-ci.yml            CI: test → build → upload → release, each job one make target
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
make build                  # the worker image: shibui-runtime + stock2market/runtime:{latest,<commit>} (Docker)
make pull                   # newest release from ECR, tagged shibui-runtime (tag=<version> pins one)
```

`make upload` and `make release` are the CI's ("CI"). All AWS calls use the profile `richter` locally (`AWS` in the Makefile); CI has the group's AWS keys. `make deploy` is gamble's, unchanged: it needs `deploy/envs/<env>.env`, which doesn't exist, and CI doesn't run it.

## CI

GitLab CI (`.gitlab-ci.yml`) has gamble's and gamble2sql's stages, test → build → upload → release, without a deploy, every job one make target in the builder image `disco-builder` (the `default: image`, with uv, a Python 3.12, Docker and the AWS CLI):

- **`test`**, on every pipeline: `make check` runs `uv lock --check` first (`uv sync` and `uv run` would rewrite a stale lock), then `make init`, `lint`, `format-check`, `typecheck` and `test`. Its JUnit and Cobertura reports (`reports/`) and coverage show in the pipeline's Tests tab and the MR. A failing `test` stops the pipeline, and the project merges an MR only on a green pipeline.
- **`build`**: `make ci-build`, the image on x500's Docker (the group runner). The uv cache step's clones and the plugin need the masked project variables `GITHUB_TOKEN` and `GITLAB_TOKEN` (copies of `.env.docker`'s); `ci-build` writes them to a temp file for `--secret` and removes it.
- **`upload`**, branches and master: `stock2market/runtime:<commit>` to registry.matheplus.ninja, as gamble's branch images. That registry serves pulls without credentials and is reachable only on the local LAN, which is why private code in branch images is accepted: the clones of the four private target repos until Nov 2 2026 (accepted on Nov 1 2026), and since !63 (worker D13) the private `shibui-workflow` plugin (accepted by Christian on Nov 2 2026, for that reason).
- **`version`** (manual, master) tags the next semver with go-semrel (the squash template's `fix:` gives a patch). The tag's pipeline runs `upload-prod` (`:<commit>` to ECR `stock2market/runtime`) and `release` (`:<version>` and `:latest` there). ECR keeps the newest 10 images, like gamble's.
- **No deploy job**: the workers run on the workstation (tp2), which CI on x500 doesn't reach. Take a release with `make pull`; a local `make build` serves too.

uv's version is set in three places, moved together: the builder image (`disco-builder`'s Dockerfile, then the `default: image` here), the `Dockerfile`'s `COPY --from=ghcr.io/astral-sh/uv:<version>`, and `[tool.uv] required-version` in `pyproject.toml` (a floor).

## Running the factory worker

From the repo root, with RabbitMQ up; the worker never needs Postgres (worker R25). In a worktree, link `.env.docker` from the main checkout first (`ln -s /home/richter/work/shibui/runtime/.env.docker`): Compose's `factory-worker` reads it from the checkout it runs in, and without it `--run` fails after the job is published, which leaves the job in the queue for the next container.

```bash
docker compose -f docker/docker-compose.yml up rabbitmq -d   # management UI at http://localhost:15672 (admin/admin)
uv run python -m shibui_runtime.factory.devtool submit job.json --follow --run   # publish, start one container, print
uv run python -m shibui_runtime.factory.devtool follow <task id>                 # a task that is already running
FACTORY_S3_BUCKET=shibui-factory-dev uv run python -m shibui_runtime.factory.devtool session pull <session id> <repo>
```

- A job spec is `ClaudeJob` in `factory/contracts.py` (its JSON Schema in `docs/specs/schemas/`); `submit` fills in the IDs, `attempt` and `created_at`. `--run` runs `docker compose -f docker/docker-compose.yml run --rm factory-worker`, which takes one message and exits (0 on an empty queue).
- `session pull` downloads a transcript to `~/.claude/projects/<project dir>/` with the host's AWS profile `richter`, so `claude -r <session id>` opens it in `/home/richter/work/shibui/<repo>`. A job's artifacts (`prompt.md`, `context.json`, `result.json`, `stderr.log`, `stream.jsonl`) are in the bucket under `artifacts/<task id>/<job id>/`, the transcripts under `sessions/` (`artifact_key`, `session_key` in `factory/contracts.py`).
- M1's integration runs, what each job did and showed: the descriptions of !62 and !63; on the host, the run book and the records in `local_state/factory-design/mr-b/` (`RUNS.md`, `RESULTS.md`).

## Docker

```bash
make build                  # docker build --secret id=env,src=.env.docker, tagged shibui-runtime and stock2market/runtime
                            # (in a worktree: build_env=/home/richter/work/shibui/runtime/.env.docker)
make pull                   # or take a release from ECR (see CI)
docker run -it --rm --env-file .env.docker --entrypoint zsh shibui-runtime   # a shell in the image
```

`.env.docker` (gitignored) is the build secret and the worker's env file: `GITHUB_TOKEN` and `GITLAB_TOKEN` (the build's clones and plugin, and the worker's git credentials, worker R4), `CLAUDE_CODE_OAUTH_TOKEN`, `AWS_ACCESS_KEY_ID` and `AWS_SECRET_ACCESS_KEY` (the IAM user `shibui-factory-worker-dev`, R28), `FACTORY_S3_BUCKET` (R27), plus X API and email-server credentials that nothing in this repo reads. [docs/RUNTIME.md](docs/RUNTIME.md) has the variables and the image's contents.

The image's entrypoint is the factory worker. It holds no clone of a target repo (the uv cache step deletes its clones in the same step), but it holds the private `shibui-workflow` plugin: CI pushes branch builds to registry.matheplus.ninja (which serves pulls without credentials but is reachable only on the local LAN, so the plugin there is accepted) and releases to ECR ("CI"); push it nowhere else. `.dockerignore` is an allowlist and the Dockerfile copies named files, not `.`: before Nov 2026 `COPY .` baked `.env.docker`, `.git` and `.venv` into a layer. A new file the build reads goes into both.

## What a job loads

A job is a headless `claude -p` session in a fresh clone of its repo, at the host's path (`/home/richter/work/shibui/<repo>`, worker D7). It loads ([docs/specs/worker.md](docs/specs/worker.md) R10, R14, R15):

- the repo's committed CLAUDE.md, and nothing above it: no workspace rules (D12). A `CLAUDE.md`, `CLAUDE.local.md`, `.claude/CLAUDE.md` or `.claude/rules/` above the repo fails the job (R10);
- no memory (`CLAUDE_CODE_DISABLE_AUTO_MEMORY=1`, D5) and nothing from the host: no mounts;
- no repo hooks (`--settings` with `disableAllHooks`, D14) and no repo `.mcp.json` (`--strict-mcp-config`); only the MCP servers its tool policy names, from `docker/mcp-servers.json` (D15);
- the plugins of its image (`shibui-workflow` as of the build, D13) and the image's `docker/settings.json`: max effort unless the job sets `effort` (D16);
- its prompt on stdin, and its result schema as `--json-schema` (D2).

## Code Style

Single quotes, 120 char lines, ruff lint+format (force-single-line imports), mypy with `disallow_untyped_defs`.
