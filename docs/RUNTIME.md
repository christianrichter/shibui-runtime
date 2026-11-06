# The factory's image

The Docker image `shibui-runtime` runs every part of the software factory. Its entrypoint is the worker's, `python3 -m
shibui_runtime.factory.worker` ([specs/worker.md](specs/worker.md)): one job spec per container, from
`factory.jobs.<pool>`, then it exits. The Compose services `api`, `orchestrator` and `starter` run the same image with
their own entrypoints ([specs/api.md](specs/api.md) R21, [specs/orchestrator.md](specs/orchestrator.md) R23,
[specs/starter.md](specs/starter.md) R10). How to run the factory: CLAUDE.md, "Running the factory".

## Environment variables

Stored in `.env.docker` (not committed). The Compose service `factory-worker` reads it as its env file and adds
`AMQP_URL`, `FACTORY_POOL` and `AWS_REGION` (worker R1, R24); the orchestrator and the starter get it mounted (the
orchestrator reads `CLAUDE_CODE_OAUTH_TOKEN` and `GITHUB_TOKEN` from it for the router and the workspace pin,
[specs/orchestrator.md](specs/orchestrator.md) R40; the starter for Compose's `env_file`), and `srt replay` reads
the checkout's copy on the host (or `FACTORY_ENV_FILE`'s) for the router's token:

| Variable | Source | Purpose |
|---|---|---|
| `GITHUB_TOKEN` | GitHub PAT | The build: the shibuihq clone and the shibui-workflow plugin. A job: git and `gh` for GitHub (worker R4) |
| `GITLAB_TOKEN` | GitLab PAT | The build: the gamble, gamble2sql and runtime clones. A job: git and `glab` for GitLab (R4) |
| `CLAUDE_CODE_OAUTH_TOKEN` | Anthropic | Claude Code auth |
| `AWS_ACCESS_KEY_ID`, `AWS_SECRET_ACCESS_KEY` | IAM user `shibui-factory-worker-dev` | The worker's S3 access ([specs/worker.md](specs/worker.md) R28) |
| `FACTORY_S3_BUCKET` | `shibui-factory-dev` | The factory's bucket (worker R27) |

The file also carries X API and email-server credentials; nothing in this repo reads them. The worker keeps its own
credentials (the AWS keys, `AMQP_URL`, the `FACTORY_*` variables) out of the environment of a job's commands; that is
no boundary, since a job's tool can read them from the worker's process (worker D18, an accepted risk).

`docker/.env` (not committed, mode 600) holds `FACTORY_RABBITMQ_PASSWORD`, the broker's admin password and Erlang cookie.
Compose reads the file by itself and hands the password to RabbitMQ, the API, the orchestrator, the starter and rabbitscout, and the worker
never gets it. It must stay out of `.env.docker`, which every job gets (contracts R5a), and `.dockerignore` keeps it out
of the build. It goes into URLs, so it has to be URL-safe, as hex is. To make it:

```bash
(umask 077; echo "FACTORY_RABBITMQ_PASSWORD=$(openssl rand -hex 32)" > docker/.env)
```

On a volume that already has `admin`, also run `(. docker/.env; docker exec factory-rabbitmq rabbitmqctl change_password
admin "$FACTORY_RABBITMQ_PASSWORD")`. In a worktree, copy the file rather than link it: the starter mounts
`docker/` at the main checkout's path, where a link to that path would point at itself.

## Build

```bash
make build                  # docker build --secret id=env,src=.env.docker -t shibui-runtime ...
```

The Claude Code version is pinned by the build argument `CLAUDE_CODE_VERSION` (the build fails if `claude --version`
differs) and auto-update is off (`DISABLE_AUTOUPDATER=1`): a session resumes reliably only on the version that wrote it.
The build also installs the `shibui-workflow` plugin, copies the factory's MCP catalog `docker/mcp-servers.json`, the
playbooks (`playbooks/`) and the factory's workspace file `docker/workspace.md` to `/home/richter/factory/`, and fills
uv's cache from throwaway clones of the four repos, deleted in the same step
(worker R23). The `shibui-runtime` package is installed system-wide with `uv pip install --system`.

## Run

The factory runs with Compose: CLAUDE.md, "Running the factory". The starter runs one `factory-worker` container per
waiting job, with `--no-deps --name factory-worker-<8 hex>` (starter R4); a container takes one message and exits with
worker R22's code (0 on an empty queue).

```bash
docker run -it --rm --env-file .env.docker --entrypoint zsh shibui-runtime   # a shell in the image
```

## Installed tooling

- Claude Code (native installer, ~/.local/bin/claude), the version of `CLAUDE_CODE_VERSION`, auto-update off
- The `shibui-workflow` plugin; under `/home/richter/factory/` the MCP catalog `mcp-servers.json`, the playbooks and
  `workspace.md`; uv's package cache for the four repos
- The shibui-runtime package (system-wide: the factory worker, the API, the orchestrator, the starter and `srt`)
- Python 3.12+ with pip, venv, dev headers
- uv (Astral)
- Node.js 22
- kubectl
- The Docker CLI and its compose plugin (`docker-ce-cli`, `docker-compose-plugin`, from Docker's apt repository): the
  starter runs `docker compose run` per worker through the host's socket, which only its service mounts (starter R10,
  R11)
- ripgrep, jq, git, curl, zsh, sudo, build-essential; gh from GitHub's apt repo (pinned over Ubuntu's), glab from
  GitLab's release `.deb`, its version and SHA-256 pinned in the Dockerfile (Ubuntu's 1.36.0 can't create an MR)
- ubuntu-standard meta package
