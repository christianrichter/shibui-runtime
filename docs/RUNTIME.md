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
4. Installs the `shibui-workflow` Claude plugin from its GitHub marketplace
5. Runs the provided command

## Environment variables

Stored in `.env.docker` (not committed):

| Variable | Source | Purpose |
|---|---|---|
| `GITHUB_TOKEN` | GitHub PAT | Clone shibuihq and the shibui-workflow plugin; push/PR (required) |
| `GITLAB_TOKEN` | GitLab PAT | Clone gamble, gamble2sql, runtime; push/MR (required) |
| `CLAUDE_CODE_OAUTH_TOKEN` | Anthropic | Claude Code auth |

The file also carries X API and email-server credentials; nothing in this repo reads them.

Pipeline containers also receive `STAGE` (any stage in `WORKFLOWS`) from the watcher and `DATABASE_URL` from `docker/docker-compose.yml`.

## Build

```bash
docker build --network=host --secret id=env,src=.env.docker -t shibui-runtime .
```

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

The watcher polls every `{stage}.work` queue (one per stage in `WORKFLOWS`: `plan`, `implement`, `review`, `chat`, `execute`, `ask`) and spawns `claude-pipeline` with `STAGE=<stage>`, which runs `python3 -m shibui_runtime.server.pipeline_worker`. For example:

| Queue | Service | Command |
|---|---|---|
| `plan.work` | `claude-pipeline` (STAGE=plan) | `python3 -m shibui_runtime.server.pipeline_worker` |
| `implement.work` | `claude-pipeline` (STAGE=implement) | `python3 -m shibui_runtime.server.pipeline_worker` |
| `review.work` | `claude-pipeline` (STAGE=review) | `python3 -m shibui_runtime.server.pipeline_worker` |

### Pipeline workflow

```
srt pipeline "task" --repo X
  → agent.exchange (topic exchange) → task.plan → plan.work queue
    → Planner explores repo, produces plan, calls report_result(response=...)
      → task.implement → implement.work queue
        → Implementer writes code, opens PR, calls report_result(pr_url=..., branch=...)
          → task.review → review.work queue
            → Reviewer checks PR, runs tests, calls report_result(verdict=...)
              → complete: results.queue
              → prev: back to implement (iteration++, session resumed)
              → fail: failures.queue
```

### Adding a new workflow

Adding a workflow requires no changes to the pipeline worker, watcher, or MCP server — only config and prompt files.

1. Add a `WorkflowDef` entry to `WORKFLOWS` in `src/shibui_runtime/common/envelope.py` (see [ARCHITECTURE.md](ARCHITECTURE.md) for the fields):
   ```python
   'my-workflow': WorkflowDef(
       name='my-workflow',
       stages=('analyse', 'execute', 'verify'),
       description='Analyse, execute, verify',
   ),
   ```

2. Create prompt templates in `src/shibui_runtime/server/prompts/<workflow-name>/`:
   ```
   prompts/my-workflow/analyse.md
   prompts/my-workflow/execute.md
   prompts/my-workflow/verify.md
   ```

3. Rebuild the Docker image. Queues, bindings, and watcher polling are auto-generated from `WORKFLOWS`.

4. Submit: `srt pipeline "do the thing" --workflow my-workflow`

### RabbitMQ topology

The pipeline uses a topic exchange (`agent.exchange`) with per-stage queues:

| Queue | Binding Key | Purpose |
|---|---|---|
| `plan.work` | `task.plan` | Planning tasks |
| `implement.work` | `task.implement` | Implementation tasks (incl. rework) |
| `review.work` | `task.review` | Review tasks |
| `chat.work`, `execute.work`, `ask.work` | `task.chat`, `task.execute`, `task.ask` | Other workflows' stages |
| `results.queue` | `task.complete` | Successfully completed tasks |
| `failures.queue` | `task.failed` | Failed / rejected tasks |
| `pipeline.progress` | `pipeline.progress` | Stage started/completed events |

Work queues have a 1-hour TTL and dead-letter to `agent.dlx`. Topology is declared automatically by the watcher, the worker and the TUI on startup and by the `srt pipeline` client on first use. Clients don't read these durable queues: each TUI binds its own exclusive queues, including `claude.thinking` and `claude.text` for the streamed output (see [ARCHITECTURE.md](ARCHITECTURE.md#rabbitmq-topology)).

### MCP result server

Pipeline containers include a `pipeline-result` MCP server that exposes the `report_result` tool. Claude calls this to submit structured output (plan spec, PR details, review verdict). The worker passes a per-task path in `PIPELINE_RESULT_PATH` (`/tmp/pipeline_result_<task-id>.json`) and reads that file after Claude exits.

The MCP server is invoked as a module (`python3 -m shibui_runtime.server.mcp_pipeline_result`), configured in `docker/mcp-pipeline.json`.

## Run on Kubernetes (microk8s)

`k8s/pod.yaml` is a stub: a single pod (image `test`) that runs one fixed `claude -p` prompt, not the pipeline worker. [K8S-OPERATOR.md](K8S-OPERATOR.md) is the design for running the pipeline on Kubernetes; it isn't built. Fill in the Secret values first:

```bash
kubectl apply -f k8s/pod.yaml
```

Requires a volume mount for `/home/richter/.claude/projects` (hostPath or PVC).

## Installed tooling

- Claude Code (native installer, ~/.local/bin/claude)
- shibui-runtime package (system-wide, provides srt + srt-watcher CLIs)
- Python 3.12+ with pip, venv, dev headers
- uv (Astral)
- Node.js 22
- kubectl
- ripgrep, jq, git, curl, zsh, sudo, build-essential, gh, glab
- Pre-cached MCP server packages (server-postgres, gemini-mcp-tool, context7-mcp, mcp-email-server, mcp-atlassian)
- ubuntu-standard meta package
