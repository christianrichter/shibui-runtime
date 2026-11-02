# Claude Code Runtime

Docker image for running Claude Code with access to all Shibui repos and development tooling. Tasks flow through configurable multi-stage pipelines (default: Plan → Implement → Review) with automatic rework loops and structured output via MCP tools.

## What the entrypoint does

1. Updates the repos pre-cloned into `/home/richter/work/shibui/` at build time (`git fetch` + `git reset --hard FETCH_HEAD`, or a shallow clone if one is missing):
   - `shibuihq` from GitHub
   - `gamble` from GitLab
   - `gamble2sql` from GitLab
   - `runtime` from GitLab
2. For each repo: symlinks `local_state` to `/shared_runner/<repo>` and runs `make init`
3. Links `/home/richter/work/shibui/CLAUDE.md` to `shibuihq/WORKSPACE.md`, so every repo loads the workspace rules as on the host
4. Installs the `shibui-workflow` Claude plugin from its GitHub marketplace. The build installed it already (for the
   factory worker), so this finds it there and fetches nothing: workers run the plugin of their image, and a change to
   the plugin reaches them with the next build or pull (accepted by Christian, Nov 2 2026)
5. Runs the provided command

The factory worker (`factory-worker`, below) doesn't run the entrypoint.

## Environment variables

Stored in `.env.docker` (not committed):

| Variable | Source | Purpose |
|---|---|---|
| `GITHUB_TOKEN` | GitHub PAT | Clone shibuihq and the shibui-workflow plugin; push/PR (required) |
| `GITLAB_TOKEN` | GitLab PAT | Clone gamble, gamble2sql, runtime; push/MR (required) |
| `CLAUDE_CODE_OAUTH_TOKEN` | Anthropic | Claude Code auth |
| `AWS_ACCESS_KEY_ID`, `AWS_SECRET_ACCESS_KEY` | IAM user `shibui-factory-worker-dev` | The factory worker's S3 access ([specs/worker.md](specs/worker.md) R28) |
| `FACTORY_S3_BUCKET` | `shibui-factory-dev` | The factory's bucket (worker R27) |

The file also carries X API and email-server credentials; nothing in this repo reads them.

Pipeline containers also receive `STAGE` (any stage in `WORKFLOWS`) from the watcher and `DATABASE_URL` from `docker/docker-compose.yml`.

## Build

```bash
docker build --secret id=env,src=.env.docker -t shibui-runtime .
```

The Claude Code version is pinned by the build argument `CLAUDE_CODE_VERSION` (the build fails if `claude --version`
differs) and auto-update is off (`DISABLE_AUTOUPDATER=1`): a session resumes reliably only on the version that wrote it.
The build also installs the `shibui-workflow` plugin, copies the factory's MCP catalog `docker/mcp-servers.json` to
`/home/richter/factory/`, and fills uv's cache from throwaway clones of the four repos (worker R23).

The `shibui-runtime` Python package is installed system-wide via `uv pip install --system` during the build. This provides:
- The `srt` and `srt-watcher` CLI commands on PATH
- All modules importable without PYTHONPATH hacks
- Prompt templates bundled as package data

## Run with Docker

### Interactive mode

```bash
docker run -it --init --env-file .env.docker \
    -v ${HOME}/.claude/projects:/home/richter/.claude/projects \
    -v ${HOME}/Nextcloud/shared_runner:/shared_runner \
    shibui-runtime claude
```

### Print mode (non-interactive)

```bash
docker run --env-file .env.docker \
    -v ${HOME}/.claude/projects:/home/richter/.claude/projects \
    -v ${HOME}/Nextcloud/shared_runner:/shared_runner \
    shibui-runtime claude -p "your prompt here"
```

### Shell access

```bash
docker run -it --env-file .env.docker \
    -v ${HOME}/.claude/projects:/home/richter/.claude/projects \
    -v ${HOME}/Nextcloud/shared_runner:/shared_runner \
    shibui-runtime /bin/bash
```

### Flags explained

- `--init` -- required for interactive mode (proper signal handling as PID 1)
- `-v .claude/projects:...` -- bind-mounts host conversation history and memory into the container
- `-v Nextcloud/shared_runner:/shared_runner` -- per-project scratch space for workflow stages. `entrypoint.sh` symlinks `local_state` inside each cloned repo (e.g. `runtime/local_state → /shared_runner/runtime`), giving workflow stages a gitignored working dir that persists across runs.
- `.claude.json` -- Claude Code session state (must be writable for interactive mode)

## Run with Docker Compose

The pipeline routes tasks through configurable workflows (default: Plan → Implement → Review). Each stage runs in a separate container with a stage-specific system prompt. See [ARCHITECTURE.md](ARCHITECTURE.md) for the full component model (workflows, stages, verdicts, session resume).

On the host, `srt` and `srt-watcher` come from a uv tool: `uv tool install --python 3.12 --editable .`, once, in the main checkout (see the README).

```bash
# Start RabbitMQ (management UI at http://localhost:15672, admin/admin) and Postgres (task state, port 5433)
docker compose -f docker/docker-compose.yml up rabbitmq postgres -d

# Submit a pipeline task
srt pipeline "Add a /health endpoint to serve.py" --repo shibuihq

# Start the watcher from the repo root (detects messages on stage queues, spawns containers)
srt-watcher
```

The watcher polls every `{stage}.work` queue (one per stage in `WORKFLOWS`: `plan`, `implement`, `review`, `chat`, `execute`, `ask`) and spawns `claude-pipeline` with `STAGE=<stage>`, which runs `python3 -m shibui_runtime.server.pipeline_worker`.

How a task flows through the stages, the RabbitMQ topology, the `report_result` MCP server and how to add a workflow: [ARCHITECTURE.md](ARCHITECTURE.md).

### The factory worker

The software factory's worker ([specs/worker.md](specs/worker.md)) is the service `factory-worker`: the same image,
the entrypoint `python3 -m shibui_runtime.factory.worker`, `init: true`, no volumes. It takes one job spec from
`factory.jobs.default`, runs it and exits (with 0 on an empty queue). Until M2 the dev tool starts it, from the repo
root, with RabbitMQ up; `session pull` uses the host's AWS profile `richter`:

```bash
docker compose -f docker/docker-compose.yml up rabbitmq -d
FACTORY_S3_BUCKET=shibui-factory-dev uv run python -m shibui_runtime.factory.devtool submit job.json --follow --run
FACTORY_S3_BUCKET=shibui-factory-dev uv run python -m shibui_runtime.factory.devtool session pull <session id> <repo>
```

## Run on Kubernetes (microk8s)

`k8s/pod.yaml` is a stub: a single pod (image `test`) that runs one fixed `claude -p` prompt, not the pipeline worker. Running the pipeline on Kubernetes is milestone M5 of [DESIGN.md](DESIGN.md) (KEDA on x500); it isn't built. Fill in the Secret values first:

```bash
kubectl apply -f k8s/pod.yaml
```

Requires a volume mount for `/home/richter/.claude/projects` (hostPath or PVC).

## Installed tooling

- Claude Code (native installer, ~/.local/bin/claude), the version of `CLAUDE_CODE_VERSION`, auto-update off
- The `shibui-workflow` plugin; the factory's MCP catalog at `/home/richter/factory/mcp-servers.json`; uv's package
  cache for the four repos
- shibui-runtime package (system-wide, provides srt + srt-watcher CLIs)
- Python 3.12+ with pip, venv, dev headers
- uv (Astral)
- Node.js 22
- kubectl
- ripgrep, jq, git, curl, zsh, sudo, build-essential, gh, glab
- Pre-cached MCP server packages (server-postgres, gemini-mcp-tool, context7-mcp, mcp-email-server, mcp-atlassian)
- ubuntu-standard meta package
