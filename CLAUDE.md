# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Project Overview

runtime (older docs: shibui-runtime) is the software factory: headless Claude Code jobs, one per container, started through RabbitMQ, with their sessions and artifacts in S3, ending in MRs for Christian. The design is [docs/DESIGN.md](docs/DESIGN.md); what each part does is in [docs/specs/](docs/specs/), one spec per component; [docs/OVERVIEW.md](docs/OVERVIEW.md) is a short map of the built factory, and [docs/HISTORY.md](docs/HISTORY.md) holds its history.

Built are M1, the worker ([docs/specs/worker.md](docs/specs/worker.md)): it takes one job spec from `factory.jobs.<pool>`, clones the job's repo, runs `claude -p` with the job's result schema, streams what happens, uploads the session and the artifacts to S3, reports the result and exits; M2: Postgres as the record ([store.md](docs/specs/store.md)), the API ([api.md](docs/specs/api.md)), the orchestrator ([orchestrator.md](docs/specs/orchestrator.md)), the starter, which runs a worker container per waiting job ([starter.md](docs/specs/starter.md)), and `srt` with its TUI ([clients.md](docs/specs/clients.md)); and M3: the router, a Haiku call that picks each task's next step, the guards that check it, and the playbooks, folders of Markdown and JSON Schema that say what a kind of work does (`question`, the default; `job`, M2's templates; `software-change`, from spec to MR through the review loop) ([orchestrator.md](docs/specs/orchestrator.md), [playbooks.md](docs/specs/playbooks.md)); a task's jobs read the shared workspace rules at one pinned shibuihq commit. Each spec's status is in [docs/specs/README.md](docs/specs/README.md). M4's code, the Linear adapter ([linear.md](docs/specs/linear.md)), is built, its integration runs (linear I1 to I8) pending.

The old pipeline (Plan → Implement → Review, deleted on Nov 2 2026) is at commit `945bbc7`; [docs/HISTORY.md](docs/HISTORY.md) says what was ported and replaced.

## Where to start a session

Claude Code loads the launch directory's CLAUDE.md, the workspace's two files, `../CLAUDE.md` (the host's rules, shibuihq's `WORKSPACE.md`) and `../.claude/CLAUDE.md` (the rules every session shares, shibuihq's `WORKSPACE_SHARED.md`), and the launch directory's auto-memory only (`~/.claude/projects/<launch-path>/memory/`, first 200 lines of MEMORY.md). A session started here does not load another repo's CLAUDE.md or memory.

- Start here for the software factory: the worker, the API, the store, the orchestrator, the starter, `srt` and the TUI, the contracts and specs, the image (`Dockerfile`, `docker/`), and the milestones still to build.
- A job's change lands in its target repo, so review or fix that change from a session in that repo. Why a job behaved as it did (its spec, the image, the command line, what it loaded) is debugged here; its transcript and artifacts are in S3 ("Running the factory"). The full repo and skill table is in the workspace CLAUDE.md (`../shibuihq/WORKSPACE.md`).
- Launch in this main checkout, not in a `../runtime-<name>` worktree: the memory dir is keyed on the launch path. Create worktrees from the session.
- Other repos' memory, read by path when a task touches them: `~/.claude/projects/-home-richter-work-shibui-shibuihq/memory/MEMORY.md` (product context, the repo standard), `~/.claude/projects/-home-richter-work-shibui-shibui-workflow/memory/MEMORY.md` (the skills). Save a new memory into the dir of the repo it is about, even when the session started here.
- Factory jobs load no memory and not the host's workspace rules; they load the shared rules (`WORKSPACE_SHARED.md`) once `FACTORY_WORKSPACE_RULES` is set, as Compose sets it ("What a job loads"). A rule a job in a target repo must follow belongs in that repo's CLAUDE.md, or in `WORKSPACE_SHARED.md` when every repo's jobs must follow it.

## Working conventions

- **Worktrees.** Never switch branches or edit files in `/home/richter/work/shibui/runtime`: it stays on master. Work in `git -C /home/richter/work/shibui/runtime worktree add -b <branch> ../runtime-<name> origin/master` (then `make init` there), and remove the worktree and the branch after the merge.
- **Run `make check` before pushing:** a push runs it as the CI `test` job ("CI"). Check the branch's pipeline is green before asking for a merge (`glab api 'projects/stock2market%2Fruntime/pipelines?ref=<branch>' | cat`); GitLab merges only on a green pipeline. Keep the suite free of RabbitMQ, S3 and the network: the tests use the fakes in `tests/factory_fakes.py` (a stub `claude`, a broker, S3, git).
- **Submit** with `/shibui-workflow:submit`. GitLab squashes with the template `fix: %{title}`, so MR titles are plain imperatives without a `fix:`/`feat:` prefix (a prefixed title gives `fix: feat: ...`, as in 8d71718).
- **Specs.** `docs/specs/README.md` holds the rules: one home per fact, requirements cited by number in code, tests and commits ("worker R9"), and a change that deviates from a spec changes it in the same MR. The contracts are code (`factory/contracts.py`); `make schemas` regenerates `docs/specs/schemas/`, and a test fails when they are stale.
- **Jobs run the image, not this checkout.** The package and the `docker/*.json` configs reach the factory worker only after `make build` (or `make pull` of a release). Each job clones its own repo afresh, at its ref (worker R9).
- **The repos a job can target are listed in two places** that must agree (a test checks it): `REPO_URLS` in `factory/worker/repo.py` and the `git clone` list of the uv cache step in `Dockerfile`. Each target repo keeps a `make init` target (a workspace rule): the worker runs it in every job's clone, and the image build runs it to fill uv's cache.

## Repository Structure

```
src/shibui_runtime/       Python package (src-layout, hatchling)
  factory/                The software factory (docs/DESIGN.md)
    contracts.py          The messages (job spec, results, events, commands), broker names, S3 keys
    schemas.py            make schemas: docs/specs/schemas/ from contracts.py
    topology.py           Declares the factory's queues and exchanges (contracts R1 to R3)
    template.py           A task's job template, which the `job` playbook runs (api D3, playbooks R4)
    envfile.py            .env.docker's two credentials the orchestrator and `srt replay` read (orchestrator R40)
    management.py         RabbitMQ's management API: queue depths (api R14, starter R2), the workers' account (R9a)
    playbooks/            playbooks/<name>/ (docs/specs/playbooks.md): load.py (loading and checking, R1 to R6),
                          render.py (a template into a job spec, R7 to R10)
    router/               The router (orchestrator R24 to R36): decision.py (the Decision, its schema), prompt.md
                          (the frame), input.py (R31, the cap), call.py (`claude -p`, R32), guards.py (R33, R36)
    store/                Postgres, the factory's record (docs/specs/store.md)
      migrations/         NNNN_<name>.sql, the tables' one home (R1, R6 to R11): 0001_initial (M2), 0002_router (M3),
                          0003_own_cost (a job's own cost, D8), 0004_linear_issue (a task's Linear issue, R21),
                          0005_linear (the Linear adapter's record, R22)
      migrate.py          The runner: in order, under an advisory lock, applied files never change (R1 to R4)
      base.py             The rows and the store's interface; NUL replaced before every write (R12a)
      postgres.py         asyncpg and plain SQL (D1); memory.py: the in-memory store the tests use (A3)
    linear/               The Linear adapter (docs/specs/linear.md): python3 -m shibui_runtime.factory.linear
      main.py             The start (R1, R2): the configuration, the record, the server and the worker in one loop
      webhook.py          The endpoint (R3 to R6): /health, /hooks/linear (the signature, the timestamp, the prompt)
      worker.py           The one loop (R7, R8): the rounds, the hold, the tick and the pass, the checkpoint, the
                          sweep's timer, a database failure
      prompts.py          A prompt to its outcome (R9 to R22): the notes, the stop, approvals, replies, R10's `sending`
      start.py            A task's start (R21 to R23): the repo from the labels, the request, the prompt, its cut
      render.py           What a task posts (R28, R29): the posts in order with their keys, the comments' and the
                          ends' texts; pure
      follow.py           The pass (R30 to R32): the tasks to read, the posts in order, `seen_seq`; the running line
                          (R34)
      timeline.py         A task as the adapter reads it (GET /tasks/{id}, GET /tasks, its decisions); a read that
                          fails is R8's
      sweep.py            The sweep (R35 to R37): every page of the prompts, stored oldest first in one transaction
      record/             Its own tables, which only it touches (R38, D14): base.py (the rows, the interface),
                          memory.py (the in-memory record), postgres.py (over a pool of its own; the store's runner)
      client.py           Linear's GraphQL API: the token, the calls, the reads (the viewer, the prompts, an issue),
                          the issue's state and its move (D7), R8's and R26's errors, the ID's answer (R24)
      posts.py            The keyed posts: the ID from the key, the keys, R26's hold, R27's cut (R25 to R27); the
                          move; each session's last activity (R34)
    orchestrator/         The orchestrator (docs/specs/orchestrator.md): python3 -m ...factory.orchestrator
      core.py             One unit at a time: commands, results, the sweep, the fresh lease (R2 to R22); the
                          decisions under the lock (R30 to R35, R38), the retry (R29)
      main.py             The start (R1, R40), jobs with confirms, events, the consumers, the broker's loss (R19a)
      workspace.py        The workspace pin: shibuihq's master by `git ls-remote` (R39)
    api/                  The API (docs/specs/api.md): python3 -m shibui_runtime.factory.api
      main.py             The start (R1, R2): the store's migrations, the playbooks, the broker, then it serves
      models.py           The request and response models (served at /openapi.json)
      app.py              The endpoints: tasks, replies, approvals, cancels, the decisions (R23), queues, health, the
                          SSE stream
      events.py           The event fan-out: a binding per followed task, a buffer per stream (R15 to R20)
      outbox.py           The commands to factory.commands, with confirms (R13); broker.py: the API's AMQP
    starter/              The starter (docs/specs/starter.md): one worker container per waiting job, by
                          `docker compose run` (main.py; docker.py: the containers by Compose's labels)
    client/               srt and the TUI (docs/specs/clients.md): cli.py (srt), api.py (HTTP, SSE),
                          follow.py (a task's stream, srt show), replay.py (srt replay, R12), tui/
                          (app.py, the Textual app; widgets.py; format.py, the display helpers)
    worker/               The factory worker (docs/specs/worker.md): python3 -m shibui_runtime.factory.worker
      main.py             The start: the configuration check (R1 to R4), then one job
      job.py              One job, from the message to the exit code (R5 to R22)
      broker.py           RabbitMQ: the job message, result messages with confirms, heartbeats, events
      repo.py             git's credentials, the clone at the job's ref, the workspace rules' file and the check of
                          what lies above the repo (R4, R9, R10, R31), the credentials' removal (R32)
      command.py          The `claude -p` command line and the MCP selection (R14, D15)
      process.py          Running `claude -p`: stdin, stdout line by line, the wall-clock limit (R18)
      stream.py           stream-json lines to events (R16, R17); stream.jsonl (R20)
      outcome.py          The outcome from the last result event (R19)
      storage.py          S3: the bucket check, the prompt, the session restore, the uploads (R2, R11, R12, R20)
      config.py           The configuration and the environment Claude Code runs in (R1, R3, R15)
tests/                    test_factory_*.py; factory_fakes.py (stub claude, fake broker, S3, git); factory_rows.py
                          (rows, a clock); factory_router.py (the router's stub claude); factory_world.py (the
                          orchestrator's tests' world); factory_http.py (uvicorn on 127.0.0.1:0);
                          factory_api_server.py (the API served in a process of its own, stopped with SIGTERM);
                          factory_samples.py (software-change's template result samples); factory_prompts.py
                          (every rendered prompt's case, fixed IDs, playbooks D34); factory_linear.py (the fake
                          Linear on httpx's mock transport, with the teams' workflow states and the move's check
                          (D7), the fake API, the webhook's deliveries, a hanging server, the Linear record's rows,
                          the World of the Linear service's tests); factory_linear_server.py
                          (the Linear service in a process of its own, stopped with SIGTERM); factory_pg.py (the
                          Postgres test database of the record suites, store I2); fixtures/factory/ (linear/:
                          Christian's three redacted webhook payloads, their IDs replaced by fakes)
playbooks/                The playbooks (docs/specs/playbooks.md): question, job, software-change, test-flow,
                          test-guards; each playbook.md (front matter, the router's prose) and its templates
docker/                   Docker support files
  docker-compose.yml      The factory: rabbitmq, postgres, api, linear (:8010), orchestrator, starter, rabbitscout
                          (queue UI, :3001), factory-worker (profile worker: the starter runs it); host ports on
                          127.0.0.1 only;
                          the network workers: factory-worker and rabbitmq alone (worker D25)
  mcp-servers.json        The factory's MCP catalog (worker D15): the servers a job's tool policy may name
  claude.json             Claude Code account/onboarding state (copied to ~/.claude.json; the router's HOME, R32)
  settings.json           Claude Code settings for jobs (max effort, thinking on; worker D16)
  workspace.md            The factory's workspace file, above every job's repo (worker R23, R31)
docs/                     DESIGN.md: why, and how the parts fit; the milestones (M1 to M3 built, M4's code built
                          with its integration runs pending, M5 and M6 planned), drawn in
                          factory-architecture.excalidraw/.svg; OVERVIEW.md: a short map of the built
                          factory; specs/: what each part does, one per component (README.md: the rules, the
                          template, each spec's status; schemas/: generated); RUNTIME.md: the image; HISTORY.md:
                          the old pipeline, the MRs that built the factory, where the integration runs' records are
Dockerfile                Ubuntu 24.04 + Claude Code (pinned) + tooling (the Docker CLI for the starter),
                          the MCP catalog, uv's cache
.dockerignore             Allowlist of the files the image build reads (keeps .env.docker, .env.linear and
                          docker/.env out)
Makefile                  init/lint/format/typecheck/test, the CI checks (check), schemas, image
                          build/ci-build/upload/release/pull, clean
.gitlab-ci.yml            CI: test → build → upload → release, each job one make target but `version`'s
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

`make upload` and `make release` are the CI's ("CI"). All AWS calls use the profile `richter` locally (`AWS` in the Makefile); CI has the group's AWS keys. There is no deploy target: the factory runs on the workstation ("CI").

## CI

GitLab CI (`.gitlab-ci.yml`) has gamble's and gamble2sql's stages, test → build → upload → release, without a deploy, every job but `version` one make target in the builder image `disco-builder` (the `default: image`, with uv, a Python 3.12, Docker and the AWS CLI):

- **`test`**, on every pipeline: `make check` runs `uv lock --check` first (`uv sync` and `uv run` would rewrite a stale lock), then `make init`, `lint`, `format-check`, `typecheck` and `test`. Its JUnit and Cobertura reports (`reports/`) and coverage show in the pipeline's Tests tab and the MR. A failing `test` stops the pipeline, and the project merges an MR only on a green pipeline.
- **`build`**: `make ci-build`, the image on x500's Docker (the group runner). The uv cache step's clones need the masked project variables `GITHUB_TOKEN` and `GITLAB_TOKEN` (copies of `.env.docker`'s); `ci-build` writes them to a temp file for `--secret` and removes it.
- **`upload`**, branches and master: `stock2market/runtime:<commit>` to registry.matheplus.ninja, as gamble's branch images. That registry serves pulls without credentials and is reachable only on the local LAN. The image holds no clone of a target repo and no plugin (worker D26); branch images stay on that registry until a check of a built image shows whether uv's cache holds private code, the target repos' own packages, and then Christian decides whether that limit goes (Nov 6 2026).
- **`version`** (manual, master) tags the next semver with go-semrel (the squash template's `fix:` gives a patch). The tag's pipeline runs `upload-prod` (`:<commit>` to ECR `stock2market/runtime`) and `release` (`:<version>` and `:latest` there). ECR keeps the newest 10 images, like gamble's.
- **No deploy job**: the workers run on the workstation (tp2), which CI on x500 doesn't reach. Take a release with `make pull`; a local `make build` serves too.

uv's version is set in three places, moved together: the builder image (`disco-builder`'s Dockerfile, then the `default: image` here), the `Dockerfile`'s `COPY --from=ghcr.io/astral-sh/uv:<version>`, and `[tool.uv] required-version` in `pyproject.toml` (a floor).

## Running the factory

`docker compose up` starts the whole factory but the worker, as the project `factory` (containers `factory-<service>`,
volumes `factory-pgdata` and `factory-rabbitmq`, from whichever checkout): RabbitMQ, Postgres, the API on
127.0.0.1:8000, the Linear adapter on 127.0.0.1:8010, the orchestrator, and the starter, which runs one
`factory-worker` container per waiting job (at most three, starter D2). The API, the Linear adapter, the orchestrator
and the starter run the image (`make build` or `make pull`), as the workers do, and the playbooks built into it. In a
worktree, copy `docker/.env` from the main checkout ([docs/RUNTIME.md](docs/RUNTIME.md)) and link `.env.docker` and
`.env.linear` first (`ln -s /home/richter/work/shibui/runtime/.env.docker`, `ln -s
/home/richter/work/shibui/runtime/.env.linear`): the worker's `env_file` and the starter's and the orchestrator's
mounts read `.env.docker` from the checkout Compose runs in (the orchestrator takes `CLAUDE_CODE_OAUTH_TOKEN` and
`GITHUB_TOKEN` from it, orchestrator R40), and the Linear adapter's `env_file` reads `.env.linear`, without which
`docker compose up` fails (linear R46).

```bash
docker compose -f docker/docker-compose.yml up -d     # every service but factory-worker; RabbitMQ's UI at :15672 (admin, password in docker/.env)
uv tool install --editable .                          # srt on the host (clients R1); FACTORY_API_URL, default :8000
srt submit runtime 'What does the starter do?' --follow    # the default playbook, question (Sonnet, read-only)
srt submit runtime '<the task>' --playbook software-change # from spec to MR through the review loop
srt submit --template job.json --follow               # the job playbook: any template fields (api R4), M1 job specs too
srt tasks; srt show <id>; srt follow <id>             # an ID or a unique prefix; show lists the router's decisions
srt reply <id> 'And the orchestrator?' --follow       # the router decides what follows (orchestrator R8)
srt approve|reject <id> [text]; srt cancel <id> [reason]; srt queues; srt tui    # in the TUI: #runtime/<playbook>, /go
srt replay <id> [--playbooks <dir>]                   # a task's decisions made again with a checkout's playbooks
FACTORY_S3_BUCKET=shibui-factory-dev srt session pull <session id> <repo>   # then: claude -r <session id>
```

- A task carries a playbook (playbooks D7, `playbooks/<name>/`): a new task starts its `first` template; after every
  result, lost job without a retry, reply and approval a Haiku call, the router, picks the next step, which code
  checks against the guards (orchestrator R30 to R35); every call is in the task's decisions (`srt show`, `GET
  /tasks/{id}/decisions`). An approval counts for the job the question names (`/approve approves <template> job
  <8 hex>`). `srt` exits 0 for done, 5 failed, 6 cancelled, 7 waiting when it follows a task, 8 when `srt replay`
  found a changed decision, 9 when `srt session pull` finds no transcript in the bucket, 10 when it fails on S3 or AWS
  (clients D7, R4, D11).
- `session pull` downloads a transcript to `~/.claude/projects/<project dir>/` with the host's AWS profile `richter`,
  so `claude -r <session id>` opens it in `/home/richter/work/shibui/<repo>`. A job's artifacts (`prompt.md`,
  `context.json`, `result.json`, `stderr.log`, `stream.jsonl`) are in the bucket under `artifacts/<task id>/<job id>/`,
  the transcripts under `sessions/` (`artifact_key`, `session_key` in `factory/contracts.py`).
- The Linear adapter, the service `linear` ([docs/specs/linear.md](docs/specs/linear.md)), is the only part that
  talks to Linear: it answers Linear's webhook at `/hooks/linear`, which the Funnel on tp2 publishes (linear R47),
  turns an issue delegated to the factory's Linear app into a `software-change` task, passes the chat's replies,
  approvals and stop to the API over HTTP, and sweeps Linear for prompts no delivery brought (R35). It keeps its own
  record, the `linear_*` tables (R38). Linear's secrets are in `.env.linear` (R46), never `.env.docker`; its setup from
  scratch is in [docs/RUNTIME.md](docs/RUNTIME.md). Each tick its pass posts what a task does back to Linear (R28 to
  R34): the issue's move to the first started state, each job's result as an issue comment, a line per ended job, the
  questions with Approve and Reject, the MR in the session's header, a running line, and the task's end. Its
  integration runs (linear I1 to I8) are pending.
- The record is Postgres (127.0.0.1:5433, database and user `factory`); the store suite runs against a database of its
  own with `FACTORY_TEST_DATABASE_URL=postgresql://factory:factory@127.0.0.1:5433/factory_test` (store I2).
- RabbitMQ keeps its queues on the volume `factory-rabbitmq` (api R22). So `admin` is the user of its first start
  (`RABBITMQ_DEFAULT_USER` and `_PASS` apply only then), the workers' account `factory-worker` is the starter's (starter R9a), and before a newer `rabbitmq:4-management` image takes it over,
  enable the stored node's feature flags (`docker exec factory-rabbitmq rabbitmqctl enable_feature_flag all`); removing
  the volume loses the queued jobs (orchestrator "Not in scope").
- The integration runs' records: [docs/HISTORY.md](docs/HISTORY.md) ("The integration runs' records") names the MR
  descriptions and, on the host, `local_state/factory-design/runs/` (the run books, their scripts and templates).

## Docker

```bash
make build                  # docker build --secret id=env,src=.env.docker, tagged shibui-runtime and stock2market/runtime
                            # (in a worktree: build_env=/home/richter/work/shibui/runtime/.env.docker)
make pull                   # or take a release from ECR (see CI)
docker run -it --rm --env-file .env.docker --entrypoint zsh shibui-runtime   # a shell in the image
```

`.env.docker` (gitignored) is the build secret and the worker's env file: `GITHUB_TOKEN` and `GITLAB_TOKEN` (the build's uv cache clones, and the worker's git credentials, worker R4), `CLAUDE_CODE_OAUTH_TOKEN`, `AWS_ACCESS_KEY_ID` and `AWS_SECRET_ACCESS_KEY` (the IAM user `shibui-factory-worker-dev`, R28), `FACTORY_S3_BUCKET` (R27), plus X API and email-server credentials that nothing in this repo reads. [docs/RUNTIME.md](docs/RUNTIME.md) has the variables and the image's contents.

`docker/.env` (gitignored) holds the broker's admin password; it must stay out of `.env.docker`, which every job gets ([docs/RUNTIME.md](docs/RUNTIME.md)).

The image's entrypoint is the factory worker. It holds no clone of a target repo (the uv cache step deletes its clones in the same step) and no plugin (worker D26). CI pushes branch builds to registry.matheplus.ninja, which serves pulls without credentials but is reachable only on the local LAN, until a check shows whether uv's cache holds private code ("CI"), and releases to ECR; push it nowhere else. `.dockerignore` is an allowlist and the Dockerfile copies named files, not `.`, so `.env.docker`, `.git` and `.venv` stay out of the layers. A new file the build reads goes into both.

## What a job loads

A job is a headless `claude -p` session in a fresh clone of its repo, at the host's path (`/home/richter/work/shibui/<repo>`, worker D7). It loads ([docs/specs/worker.md](docs/specs/worker.md) R10, R14, R15):

- the repo's committed CLAUDE.md and, above it, the factory's workspace file `/home/richter/work/shibui/CLAUDE.md`, which the worker writes when the job spec carries `workspace` (R31, D21): `docker/workspace.md`, then shibuihq's `WORKSPACE_SHARED.md` at the commit the orchestrator pinned when the task started (orchestrator R39; Compose's `FACTORY_WORKSPACE_RULES`). Not the host's `WORKSPACE.md` (D12). Any other `CLAUDE.md`, `CLAUDE.local.md`, `.claude/CLAUDE.md` or `.claude/rules/` above the repo fails the job (R10);
- no memory (`CLAUDE_CODE_DISABLE_AUTO_MEMORY=1`, D5) and nothing from the host: no mounts;
- no repo hooks (`--settings` with `disableAllHooks`, D14) and no repo `.mcp.json` (`--strict-mcp-config`); only the MCP servers its tool policy names, from `docker/mcp-servers.json` (D15);
- no plugin its image installs (D26), and the image's `docker/settings.json`: max effort unless the job sets `effort` (D16);
- its prompt on stdin, and its result schema as `--json-schema` (D2).

## Code Style

Single quotes, 120 char lines, ruff lint+format (force-single-line imports), mypy with `disallow_untyped_defs`.
