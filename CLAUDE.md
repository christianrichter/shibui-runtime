# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Project Overview

runtime (older docs: shibui-runtime) is the infrastructure layer for headless Claude Code workers. It provides a RabbitMQ-based messaging system where tasks flow through configurable multi-stage workflows (e.g. Plan → Implement → Review) with automatic rework loops and structured output via MCP tools. Workers run in Docker containers against the Shibui repos (shibuihq, gamble, gamble2sql, runtime).

Three main components: pipeline worker (stage-aware, runs inside Docker), client (`srt` CLI + TUI, runs on host), and watcher (spawns Docker containers on demand).

## Where to start a session

Claude Code loads the launch directory's CLAUDE.md, the workspace `../CLAUDE.md` and the launch directory's auto-memory only (`~/.claude/projects/<launch-path>/memory/`, first 200 lines of MEMORY.md). A session started here does not load another repo's CLAUDE.md or memory.

- Start here for the software factory: the pipeline worker, the watcher, the `srt` CLI and TUI, the stage prompts, and the worker image (`Dockerfile`, `docker/`).
- A worker's change lands in its target repo, so review or fix that change from a session in that repo. Why a worker behaved as it did (prompt, image, routing, what it loaded) is debugged here. Rules workers follow are edited at their source: the workspace rules in `../shibuihq/WORKSPACE.md`, a target repo's rules in its own CLAUDE.md, skills such as `code-review` and `submit` in `../shibui-workflow`. The full repo and skill table is in the workspace CLAUDE.md (`../shibuihq/WORKSPACE.md`).
- Launch in this main checkout, not in a `../runtime-<name>` worktree: the memory dir is keyed on the launch path. Create worktrees from the session.
- Other repos' memory, read by path when a task touches them: `~/.claude/projects/-home-richter-work-shibui-shibuihq/memory/MEMORY.md` (product context, the repo standard), `~/.claude/projects/-home-richter-work-shibui-shibui-workflow/memory/MEMORY.md` (the skills workers run). Save a new memory into the dir of the repo it is about, even when the session started here.
- Pipeline workers that target runtime load this repo's memory too (see "What a worker loads"). Write notes so they hold for a headless worker, or say they are for interactive sessions only.

## Working conventions

- **Worktrees.** Never switch branches or edit files in `/home/richter/work/shibui/runtime`: it stays on master. Work in `git -C /home/richter/work/shibui/runtime worktree add -b <branch> ../runtime-<name> origin/master` (then `make init` there), and remove the worktree and the branch after the merge.
- **Run `make check` before pushing:** a push runs it as the CI `test` job ("CI"). Check the branch's pipeline is green before asking for a merge (`glab api 'projects/stock2market%2Fruntime/pipelines?ref=<branch>' | cat`); GitLab merges only on a green pipeline. Keep the suite free of RabbitMQ, Postgres and the network (the DB tests mock asyncpg).
- **Submit** with `/shibui-workflow:submit`. GitLab squashes with the template `fix: %{title}`, so MR titles are plain imperatives without a `fix:`/`feat:` prefix (a prefixed title gives `fix: feat: ...`, as in 8d71718).
- **Workers run the image, not this checkout.** The package (prompts included), `docker/entrypoint.sh`, the `docker/*.json` configs and the `shibui-workflow` plugin reach workers only after `make build` (or `make pull` of a release). The target repos are the exception: the entrypoint re-pulls them at every container start.
- **The repos workers can target are listed in four places** that must agree: `REPOS` in `common/constants.py` (the TUI's `#repo`), the two `git clone` lists in `Dockerfile` (the pre-clones and the factory's uv cache step), `REPO_URLS` plus the loop in `docker/entrypoint.sh`, and the factory worker's `REPO_URLS` in `factory/worker/repo.py`. Each target repo keeps a `make init` target (a workspace rule; the image runs it) and gitignores `local_state`.
- **Stage prompts are a contract** with `report_result` (field names, verdicts) and with the `/shibui-workflow:code-review` skill: `review.md` translates that skill's `approved`/`rework`/`rejected` into `complete`/`prev`/`fail`. A change to the skill's output is a change here. `review.md` runs `uv run pytest -v` in every target repo.

## Repository Structure

```
src/shibui_runtime/       Python package (src-layout, hatchling)
  common/                 Shared contract: both client and server import from here
    constants.py          Routing keys, queue names, AMQP defaults, REPOS (worker targets), DATABASE_URL
    db.py                 TaskStore: async PostgreSQL task state (shared by worker + clients)
    envelope.py           TaskEnvelope, StageResult, WorkflowDef + WORKFLOWS registry
    topology.py           RabbitMQ exchange/queue declarations (from WORKFLOWS)
    progress.py           ProgressEvent model for stage lifecycle events
    management_api.py     RabbitMQ management HTTP API helpers (queue depths)
    migrations/           SQL schema files (run by TaskStore.ensure_schema)
  client/                 CLI client (srt command, runs on host)
    cli.py                Argparse entry point (3 subcommands: tui, pipeline, show)
    pipeline.py           srt pipeline (submit via pika) + srt show
    pipeline_task.py      PipelineTask model + row_to_pipeline_task DB helper
    tui/                  Textual TUI subpackage
      app.py              PipelineTUI App class + tui() entry; binds the per-TUI queues
      commands.py         Command dispatch / submit / reply / advance / ask
      messages.py         AMQP consumer callbacks (progress/response/result/failure/thinking/text)
      widgets.py          HistoryTextArea (multi-line input with history)
      format.py           Pure display helpers (age_str, stage_display, STATUS_ICONS)
  server/                 Worker-side code (runs inside Docker container)
    claude.py             run_claude(): claude -p in the target repo, publish thinking/text deltas
    pipeline_worker.py    Stage-aware pipeline worker: one envelope per run, then exit
    watcher.py            srt-watcher: polls queue depths, spawns worker containers
    mcp_pipeline_result.py  MCP server: report_result tool for structured output
    prompts/              Jinja2 prompt templates, {workflow}/{stage}.md
      plan-implement-review/  plan.md, implement.md, review.md (fallback for every workflow)
      brainstorm-pipeline/    chat.md
      direct/                 execute.md
      ask/                    ask.md
      _shared/                reply.md (included when user_reply is set)
  factory/                The software factory (docs/DESIGN.md), built next to the pipeline until M2 replaces it
    contracts.py          The messages (job spec, results, events, commands), broker names, S3 keys
    schemas.py            make schemas: docs/specs/schemas/ from contracts.py
    topology.py           Declares the factory's queues and exchanges (contracts R1 to R3)
    worker/               The factory worker (docs/specs/worker.md): python3 -m shibui_runtime.factory.worker
    devtool.py            Starts jobs by hand until M2: submit, follow, session pull (worker R26)
docker/                   Docker support files
  docker-compose.yml      rabbitmq, postgres, rabbitscout (queue UI, :3000), claude-pipeline, factory-worker
  entrypoint.sh           Pull target repos, make init, local_state + workspace symlinks, plugin install
  rabbitmq.conf           RabbitMQ config
  mcp-pipeline.json       Worker MCP config: shibui-finance (live MCP server) + pipeline-result
  mcp-servers.json        The factory's MCP catalog (worker D15): the servers a job's tool policy may name
  claude.json             Claude Code account/onboarding state (copied to ~/.claude.json)
  settings.json           Claude Code settings for workers (max effort, thinking on)
k8s/pod.yaml              Stub pod manifest (image `test`, fixed prompt); not used by the pipeline
docs/                     ARCHITECTURE.md (today's pipeline, deleted when M2 replaces it), RUNTIME.md
                          (build/run); DESIGN.md: the software factory, the planned rebuild (Nov 2026, not
                          current behavior), drawn in factory-architecture.excalidraw/.svg; specs/: what each
                          factory part does, per milestone (README.md: the rules and the template)
Dockerfile                Ubuntu 24.04 + Claude Code + tooling; pre-clones the target repos
.dockerignore             Allowlist of the files the image build reads (keeps .env.docker out)
Makefile                  init/lint/format/typecheck/test, the CI checks (check), image build/upload/release/pull,
                          deploy (copied from gamble; deploy/envs/ doesn't exist)
.gitlab-ci.yml            CI: test → build → upload → release, each job one make target
```

## Development Commands

```bash
make init                   # = uv sync (runtime deps, TUI included, + the dev group: pytest/ruff/mypy)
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
- **`build`**: `make ci-build`, the image on x500's Docker (the group runner). The clones need the masked project variables `GITHUB_TOKEN` and `GITLAB_TOKEN` (copies of `.env.docker`'s); `ci-build` writes them to a temp file for `--secret` and removes it.
- **`upload`**, branches and master: `stock2market/runtime:<commit>` to registry.matheplus.ninja, as gamble's branch images. That registry serves pulls without credentials and the image holds the four private clones; accepted on Nov 1 2026.
- **`version`** (manual, master) tags the next semver with go-semrel (the squash template's `fix:` gives a patch). The tag's pipeline runs `upload-prod` (`:<commit>` to ECR `stock2market/runtime`) and `release` (`:<version>` and `:latest` there). ECR keeps the newest 10 images, like gamble's.
- **No deploy job**: the workers run on the workstation (tp2), which CI on x500 doesn't reach. Take a release with `make pull`; a local `make build` serves too.

uv's version is set in three places, moved together: the builder image (`disco-builder`'s Dockerfile, then the `default: image` here), the `Dockerfile`'s `COPY --from=ghcr.io/astral-sh/uv:<version>`, and `[tool.uv] required-version` in `pyproject.toml` (a floor).

## CLI Usage

`srt` and `srt-watcher` come from a uv tool installed from the main checkout: `uv tool install --python 3.12 --editable /home/richter/work/shibui/runtime`. It is editable, so after a pull they run master's code; rerun it with `--reinstall` when the dependencies change. Without the tool, `uv run srt ...` works inside the repo.

```bash
srt tui                     # Interactive TUI for pipeline task monitoring and submission
srt pipeline "task description" --repo gamble2sql            # plan-implement-review (default)
srt pipeline "task" --workflow direct --tag docs --tag quick   # --tag is repeatable
srt pipeline "task" --repo gamble --max-iterations 3           # rework limit (default 3)
srt show <task-id-prefix>   # Show stage results for a pipeline task (from Postgres)
srt show <task-id> --stage plan
srt --host <rabbitmq-host> ...   # default localhost

srt-watcher                 # Run from the repo root: uses docker/docker-compose.yml, logs to ./docker_rabbitmq.log
```

TUI (Enter: newline, Ctrl+J or Ctrl+Enter: submit, Ctrl+Up/Down: history, Ctrl+D: delete selected task, Esc: focus input, Ctrl+Q: quit):

- `/workflow <name-prefix> [#repo] [+tag] <message>`: submit to a workflow (prefix match on `WORKFLOWS`; `/workflow` alone lists them).
- Plain text: a reply if the selected task is awaiting input, otherwise a new `direct` task.
- `#<repo>` (one of `REPOS`) and `+<tag>` tokens work anywhere in the line.
- `/advance [summary]`: move the selected awaiting-input task to its next stage, with the conversation packed into the prompt (fresh session).
- `/ask [task-id] <question>`: follow-up question on a complete or failed task; runs the `ask` workflow, resuming that task's session.
- `/tasks`, `/task <id-prefix>`, `/prune [days]` (default 7; skips running and pending tasks), `/help`.

## Docker

```bash
make build                  # docker build --secret id=env,src=.env.docker, tagged shibui-runtime and stock2market/runtime
                            # (in a worktree: build_env=/home/richter/work/shibui/runtime/.env.docker)
make pull                   # or take a release from ECR (see CI)
docker compose -f docker/docker-compose.yml up rabbitmq postgres -d    # both needed by srt, the TUI and workers
docker compose -f docker/docker-compose.yml run -e STAGE=plan claude-pipeline  # one worker run by hand
```

`.env.docker` (gitignored) is the build secret and the workers' env file: `GITHUB_TOKEN` and `GITLAB_TOKEN` (required by the entrypoint), `CLAUDE_CODE_OAUTH_TOKEN`, plus X API and email-server credentials that nothing in this repo reads.

The image holds clones of the four private target repos. CI pushes branch builds to registry.matheplus.ninja (which serves pulls without credentials; accepted Nov 1 2026) and releases to ECR ("CI"); push it nowhere else. `.dockerignore` is an allowlist and the Dockerfile copies named files, not `.`: before Nov 2026 `COPY .` baked `.env.docker`, `.git` and `.venv` into a layer. A new file the build reads goes into both.

## Architecture

See [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) for the full pipeline component model (workflows, stages, verdicts, session resume, routing) and [docs/RUNTIME.md](docs/RUNTIME.md) for building and running the image.

### Multi-stage pipeline flow

```
srt pipeline / TUI → agent.exchange (topic) → task.plan → plan.work
  → srt-watcher sees depth > 0 → docker compose run -e STAGE=plan claude-pipeline → pipeline_worker.py
    → claude -p (plan.md) → report_result(response) → task.implement
      → worker (STAGE=implement) → claude -p → report_result(pr_url, branch) → task.review
        → worker (STAGE=review) → claude -p → report_result(verdict)
          → complete: task.complete → results.queue
          → prev:     task.implement (iteration++, session resumed; fails at max_iterations)
          → fail:     task.failed → failures.queue
          → respond:  task.review.response → TUI (user replies, or /advance)
```

The watcher polls the management API every 0.5 s and runs at most 3 containers at a time, each with a 1-hour timeout. A worker takes one envelope, runs one stage and exits.

### Key concepts

- **TaskEnvelope**: JSON message that accumulates context as it flows through stages: workflow, current stage, iteration, repo, tags, session ID, and the `StageResult` of each completed stage.
- **WORKFLOWS**: `WorkflowDef` registry in `common/envelope.py` (stages, description, `interactive`, `requires_repo`). Four workflows: `plan-implement-review` (3 stages, needs a repo), `brainstorm-pipeline` (chat + plan-implement-review, interactive, needs a repo), `direct` (single `execute` stage), and `ask` (post-mortem Q&A). Adding a workflow = new entry + prompt files for new stages; queues, watcher polling and the TUI's `/workflow` follow automatically.
- **Verdicts**: routing decisions (`complete`, `fail`, `prev`, `respond`, or absent = next stage) that control how the envelope moves through the workflow.
- **report_result**: MCP tool that Claude calls to submit structured output. The worker sets `PIPELINE_RESULT_PATH=/tmp/pipeline_result_<task-id>.json` and reads the file after Claude exits; no file means the task fails with `report_result tool not called`.
- **Session resume**: on rework iterations and chat continuation, the pipeline worker passes `--resume` with the previous session ID so Claude retains full conversation context. Sessions live in the host's `~/.claude/projects`, which compose mounts into every worker, so any container can resume them.
- **TaskStore**: async PostgreSQL store (`common/db.py`) that centralises task state. The worker writes state transitions (stage started, completed, failed); clients read from the DB. Connection via `DATABASE_URL` env var (default `postgresql://shibui:shibui@localhost:5433/shibui_runtime`). Schema auto-created on first connect.

### RabbitMQ topology

- Everything goes through `agent.exchange` (topic, durable). The worker, the watcher and the TUI declare the topology with `topology.declare_topology()`; `srt pipeline` declares its workflow's queues itself with pika (keep the queue arguments in sync).
- `{stage}.work` is bound to `task.{stage}` for every stage in `WORKFLOWS` (`plan`, `implement`, `review`, `chat`, `execute`, `ask`): durable, 1-hour TTL, dead-lettered to `agent.dlx` (fanout) → `agent.dead-letters`.
- `results.queue` ← `task.complete`, `failures.queue` ← `task.failed`, `pipeline.progress` ← `pipeline.progress`: durable and without TTL. Nothing consumes them, so they only grow; the TUI reads its own copies.
- Each TUI binds exclusive auto-delete queues to `task.complete`, `task.failed`, `pipeline.progress`, `task.*.response`, `claude.thinking` and `claude.text`, so every client gets every message. Thinking/text deltas carry a `correlation_id` header.

### How a task targets a repo

- The repo is set with `--repo` (CLI) or `#<repo>` (TUI; only names in `REPOS`: shibuihq, gamble, gamble2sql, runtime). `requires_repo` workflows refuse to submit without one.
- The worker runs `claude -p` with cwd `/home/richter/work/shibui/<repo>`, the same path as on the host. If that dir doesn't exist (an unknown `--repo`, which the CLI doesn't check), it logs a warning and runs in `/home/richter`; so does any task without a repo.
- At every container start the entrypoint fetches and hard-resets each target repo to the branch its clone tracks (the default branch) and runs `make init` there. The implement stage creates branch `agent/<task-id>`, pushes and opens the PR/MR.
- `local_state`, the scratch-dir convention of the workspace CLAUDE.md ("Scratch directories"): the entrypoint symlinks `<repo>/local_state` → `/shared_runner/<repo>`, and compose mounts `~/Nextcloud/shared_runner` there. The host checkouts' `local_state` symlinks point to the same `~/Nextcloud/shared_runner/<repo>` dirs, so host sessions and workers share one gitignored, per-repo scratch dir. The stage prompts don't mention it; a task uses it only when its prompt or the repo's own rules say so.

### What a worker loads

A worker is a headless `claude -p` session in the target repo, so it loads what an interactive session there would, minus the user's private `~/.claude/CLAUDE.md`:

- The target repo's committed CLAUDE.md, and the workspace rules: the entrypoint links `/home/richter/work/shibui/CLAUDE.md` to the shibuihq clone's committed `WORKSPACE.md`, as on the host.
- The host's auto-memory for that repo (compose mounts `~/.claude/projects` and the launch path matches), so MEMORY.md written in interactive sessions reaches workers, and workers can write memory back.
- The repo's committed `.claude/settings.json` and hooks. In shibuihq that includes the SessionStart pull and the SessionEnd hook that commits and pushes any uncommitted change to master.
- The `shibui-workflow` plugin as of the image build: the build installs it (factory worker D13), and the entrypoint's install at each start finds it there and fetches nothing, so a change to the plugin reaches workers with the next `make build` or `make pull` (accepted by Christian, Nov 2 2026). Then `docker/settings.json`, and the MCP servers in `docker/mcp-pipeline.json`.

## Prompt Templates

Templates in `src/shibui_runtime/server/prompts/` are rendered with jinja2. `build_prompt()` picks `{workflow}/{stage}.md` and falls back to `plan-implement-review/{stage}.md`, which is how `brainstorm-pipeline` reuses plan/implement/review. Interactive stages (`chat.md`, `review.md`) render `_shared/reply.md` instead when the envelope carries a `user_reply`.

The reserved sequences are `{{ var }}` for substitution and `{% tag %}` for control flow — single `{` and `}` characters are safe (e.g. JSON examples need no escaping). Templates receive `envelope.model_dump()` as context, so any `TaskEnvelope` field is a top-level variable and accumulated stage outputs use dot-access (`{{ results.plan.data.response }}`). To embed a literal `{{` use `{{ '{{' }}`.

## Code Style

Single quotes, 120 char lines, ruff lint+format (force-single-line imports), mypy with `disallow_untyped_defs`.
