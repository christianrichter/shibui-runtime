# The factory's image

The Docker image `shibui-runtime` runs every part of the software factory. Its entrypoint is the worker's, `python3 -m
shibui_runtime.factory.worker` ([specs/worker.md](specs/worker.md)): one job spec per container, from
`factory.jobs.<pool>`, then it exits. The Compose services `api`, `orchestrator` and `starter` run the same image with
their own entrypoints ([specs/api.md](specs/api.md) R21, [specs/orchestrator.md](specs/orchestrator.md) R23,
[specs/starter.md](specs/starter.md) R10). How to run the factory: CLAUDE.md, "Running the factory".

## Environment variables

Stored in `.env.docker` (not committed); the Compose service `factory-worker` reads it and adds `AMQP_URL`,
`FACTORY_POOL` and `AWS_REGION` (worker R1, R24):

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

## Build

```bash
make build                  # docker build --secret id=env,src=.env.docker -t shibui-runtime ...
```

The Claude Code version is pinned by the build argument `CLAUDE_CODE_VERSION` (the build fails if `claude --version`
differs) and auto-update is off (`DISABLE_AUTOUPDATER=1`): a session resumes reliably only on the version that wrote it.
The build also installs the `shibui-workflow` plugin, copies the factory's MCP catalog `docker/mcp-servers.json` to
`/home/richter/factory/`, and fills uv's cache from throwaway clones of the four repos, deleted in the same step
(worker R23). The `shibui-runtime` package is installed system-wide with `uv pip install --system`.

## Run

```bash
docker compose -f docker/docker-compose.yml up rabbitmq -d             # the broker (UI at http://localhost:15672)
docker compose -f docker/docker-compose.yml run --rm factory-worker     # one job from factory.jobs.default, then exit
docker run -it --rm --env-file .env.docker --entrypoint zsh shibui-runtime   # a shell in the image
```

The starter runs the second command for each waiting job, with `--no-deps --name factory-worker-<8 hex>` (starter R4); a
container takes one message and exits with worker R22's code (0 on an empty queue).

## Run on Kubernetes (microk8s)

`k8s/pod.yaml` is a stub: a single pod (image `test`) that runs one fixed `claude -p` prompt, not the factory worker.
Running the worker on Kubernetes is milestone M5 of [DESIGN.md](DESIGN.md) (KEDA on x500); it isn't built. Fill in the
Secret values first:

```bash
kubectl apply -f k8s/pod.yaml
```

## Installed tooling

- Claude Code (native installer, ~/.local/bin/claude), the version of `CLAUDE_CODE_VERSION`, auto-update off
- The `shibui-workflow` plugin; the factory's MCP catalog at `/home/richter/factory/mcp-servers.json`; uv's package
  cache for the four repos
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
