# Claude Code Runtime

Docker image for running Claude Code with access to all Shibui repos and development tooling. Supports two modes: single-shot worker (ad-hoc prompts) and multi-stage pipeline (Plan → Implement → Review workflows).

## What the entrypoint does

1. Clones/pulls repos into `/home/richter/work/shibui/`:
   - `shibuihq` from GitHub
   - `gamble` from GitLab
   - `gamble2sql` from GitLab
   - `runtime` from GitLab
2. Installs Claude plugins
3. Runs the provided command

## Environment variables

Stored in `.env.docker` (not committed):

| Variable | Source | Purpose |
|---|---|---|
| `GITHUB_TOKEN` | GitHub PAT | Clone shibuihq |
| `GITLAB_TOKEN` | GitLab PAT | Clone gamble, gamble2sql |
| `CLAUDE_CODE_OAUTH_TOKEN` | Anthropic | Claude Code auth |

Pipeline containers also receive `STAGE` (plan/implement/review) from the watcher.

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

### Single-shot worker (legacy)

The default CMD runs `python3 -m shibui_runtime.worker`, which fetches one message from RabbitMQ, runs Claude, publishes the result, and exits.

```bash
# Start RabbitMQ (management UI at http://localhost:15672, admin/admin)
docker compose -f docker/docker-compose.yml up rabbitmq -d

# Send a prompt via the CLI client
srt send "What are the top 5 S&P 500 stocks by dividend yield?"

# Start the watcher (detects messages, spawns containers)
srt-watcher

# Read the result
srt read
```

### Multi-stage pipeline

The pipeline routes tasks through configurable workflows (default: Plan → Implement → Review). Each stage runs in a separate container with a stage-specific system prompt. See [ARCHITECTURE.md](ARCHITECTURE.md) for the full component model (workflows, stages, verdicts, session resume).

```bash
# Start RabbitMQ
docker compose -f docker/docker-compose.yml up rabbitmq -d

# Submit a pipeline task
srt pipeline "Add a /health endpoint to serve.py" --repo shibuihq

# Start the watcher (handles both legacy and pipeline queues)
srt-watcher
```

The watcher detects messages across all queues and spawns the right container:

| Queue | Service | Command |
|---|---|---|
| `claude.input` | `claude` | `python3 -m shibui_runtime.worker` |
| `plan.work` | `claude-pipeline` (STAGE=plan) | `python3 -m shibui_runtime.pipeline_worker` |
| `implement.work` | `claude-pipeline` (STAGE=implement) | `python3 -m shibui_runtime.pipeline_worker` |
| `review.work` | `claude-pipeline` (STAGE=review) | `python3 -m shibui_runtime.pipeline_worker` |

### Pipeline workflow

```
srt pipeline "task" --repo X
  → agent.exchange (topic exchange) → task.plan → plan.work queue
    → Planner explores repo, produces plan, calls report_result(response=...)
      → task.implement → implement.work queue
        → Implementer writes code, opens PR, calls report_result(pr_url=..., branch=...)
          → task.review → review.work queue
            → Reviewer checks PR, runs tests, calls report_result(verdict=...)
              → approved: results.queue
              → rework: back to implement (iteration++, session resumed)
              → rejected: failures.queue
```

### Adding a new workflow

Adding a workflow requires no changes to the pipeline worker, watcher, or MCP server — only config and prompt files.

1. Add an entry to `WORKFLOWS` in `src/shibui_runtime/envelope.py`:
   ```python
   WORKFLOWS = {
       'plan-implement-review': ['plan', 'implement', 'review'],
       'tweet': ['research', 'draft', 'review', 'post'],  # new
   }
   ```

2. Create prompt templates in `src/shibui_runtime/prompts/<workflow-name>/`:
   ```
   prompts/tweet/research.md
   prompts/tweet/draft.md
   prompts/tweet/review.md
   prompts/tweet/post.md
   ```

3. Rebuild the Docker image. Queues, bindings, and watcher polling are auto-generated from `WORKFLOWS`.

4. Submit: `srt pipeline "tweet about today's top movers" --workflow tweet`

#### Example: tweet workflow

The existing `shibui-workflow:tweet-next` skill (research trending topics, run a Shibui query, draft and post a tweet) can be decomposed into a multi-stage pipeline. This enables review before posting and automatic rework if the draft isn't good enough.

**Stages:**

| Stage | Queue | What Claude does | report_result fields |
|---|---|---|---|
| `research` | `research.work` | Query Shibui Finance MCP for trending data, identify an angle | `topic`, `data_summary`, `angle` |
| `draft` | `draft.work` | Write tweet text + optionally generate a data card image | `tweet_text`, `image_path` (optional) |
| `review` | `review.work` | Check tone, accuracy, character count, engagement potential | `verdict`, `issues`, `summary` |
| `post` | `post.work` | Post via X API using `scripts/post-to-x.py` | `tweet_id`, `tweet_url` |

**Flow:**
```
srt pipeline "tweet about today's top movers" --workflow tweet
  → research.work: Claude queries Shibui Finance MCP, finds top movers
    → draft.work: Claude drafts tweet, generates card image
      → review.work: Claude reviews draft for quality
        → approved: post.work → Claude posts to X → results.queue
        → rework: back to draft.work (iteration++)
```

**Prompt templates would instruct Claude to:**

- `research.md` — Use the `stock_data_query` and `load_screening_workflow` MCP tools to find interesting data. Call `report_result(topic=..., data_summary=..., angle=...)`.
- `draft.md` — Write a tweet under 280 chars based on the research. Use `scripts/generate_card.py` for data cards if applicable. Call `report_result(tweet_text=..., image_path=...)`.
- `review.md` — Check character count, factual accuracy against the data, tone consistency with @shibui_finance voice. Call `report_result(verdict=..., issues=..., summary=...)`.
- `post.md` — Run `python3 scripts/post-to-x.py "tweet text" --image path` and report the tweet URL. Call `report_result(tweet_id=..., tweet_url=...)`.

**What's shared with plan-implement-review:**

- The `review` stage uses the same `review.work` queue — both workflows have a review stage. The pipeline worker distinguishes them by the `workflow` field on the envelope, which selects the prompt from `prompts/tweet/review.md` vs `prompts/plan-implement-review/review.md`.
- The `report_result` MCP tool is generic — it accepts any keyword arguments, so tweet-specific fields (`tweet_text`, `tweet_url`) work without MCP server changes.
- The rework loop works identically — reviewer returns `verdict: rework`, envelope goes back to the previous stage with `iteration++` and session resumed.

**Both workflows can run in parallel.** They share the same `agent.exchange` and `MAX_CONTAINERS` pool but use separate queues for non-overlapping stages. A plan-implement-review task in `implement.work` and a tweet task in `draft.work` run simultaneously in different containers.

### RabbitMQ topology

The pipeline uses a topic exchange (`agent.exchange`) with per-stage queues:

| Queue | Binding Key | Purpose |
|---|---|---|
| `plan.work` | `task.plan` | Planning tasks |
| `implement.work` | `task.implement` | Implementation tasks (incl. rework) |
| `review.work` | `task.review` | Review tasks |
| `results.queue` | `task.complete` | Successfully completed tasks |
| `failures.queue` | `task.failed` | Failed / rejected tasks |

Work queues have a 1-hour TTL and dead-letter to `agent.dlx`. Topology is declared automatically by the watcher on startup and by the `srt pipeline` client on first use.

### MCP result server

Pipeline containers include a `pipeline-result` MCP server that exposes the `report_result` tool. Claude calls this to submit structured output (plan spec, PR details, review verdict). The pipeline worker reads the result file (`/tmp/pipeline_result.json`) after Claude exits.

The MCP server is invoked as a module (`python3 -m shibui_runtime.mcp_pipeline_result`), configured in `docker/mcp-pipeline.json`.

## Run on Kubernetes (microk8s)

Manifest at `k8s/pod.yaml`. Fill in the Secret values first:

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
- ripgrep, jq, git, curl, zsh, sudo, build-essential
- ubuntu-standard meta package
