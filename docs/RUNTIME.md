# The factory's image

The Docker image `shibui-runtime` runs every part of the software factory. Its entrypoint is the worker's, `python3 -m
shibui_runtime.factory.worker` ([specs/worker.md](specs/worker.md)): one job spec per container, from
`factory.jobs.<pool>`, then it exits. The Compose services `api`, `linear`, `orchestrator` and `starter` run the same
image with their own entrypoints ([specs/api.md](specs/api.md) R21, [specs/linear.md](specs/linear.md) R45,
[specs/orchestrator.md](specs/orchestrator.md) R23, [specs/starter.md](specs/starter.md) R10). How to run the factory:
CLAUDE.md, "Running the factory".

## Environment variables

Stored in `.env.docker` (not committed). The Compose service `factory-worker` reads it as its env file and adds
`AMQP_URL`, `FACTORY_POOL` and `AWS_REGION` (worker R1, R24); the orchestrator and the starter get it mounted (the
orchestrator reads `CLAUDE_CODE_OAUTH_TOKEN` and `GITHUB_TOKEN` from it for the router and the workspace pin,
[specs/orchestrator.md](specs/orchestrator.md) R40; the starter for Compose's `env_file`), and `srt replay` reads
the checkout's copy on the host (or `FACTORY_ENV_FILE`'s) for the router's token:

| Variable | Source | Purpose |
|---|---|---|
| `GITHUB_TOKEN` | GitHub PAT | The build: the shibuihq clone. A job: git and `gh` for GitHub (worker R4) |
| `GITLAB_TOKEN` | GitLab PAT | The build: the gamble, gamble2sql and runtime clones. A job: git and `glab` for GitLab (R4) |
| `CLAUDE_CODE_OAUTH_TOKEN` | Anthropic | Claude Code auth |
| `AWS_ACCESS_KEY_ID`, `AWS_SECRET_ACCESS_KEY` | IAM user `shibui-factory-worker-dev` | The worker's S3 access ([specs/worker.md](specs/worker.md) R28) |
| `FACTORY_S3_BUCKET` | `shibui-factory-dev` | The factory's bucket (worker R27) |

The file also carries X API and email-server credentials; nothing in this repo reads them. The worker keeps its own
credentials (the AWS keys, `AMQP_URL`, the `FACTORY_*` variables) out of the environment of a job's commands; that is
no boundary, since a job's tool can read them from the worker's process (worker D18, an accepted risk).

`docker/.env` (not committed, mode 600) holds three variables. Compose reads the file by itself and hands each to the
services the table names; the worker gets none of them. They must stay out of `.env.docker`, which every job gets, and
`.dockerignore` keeps the file out of the build. Each is made with `openssl rand -hex 32`: a value that goes into a URL
has to be URL-safe, as hex is, and its 64 characters are above the token's 32 ([specs/api.md](specs/api.md) R24).

| Variable | What it is | Who gets it |
|---|---|---|
| `FACTORY_RABBITMQ_PASSWORD` | The broker's admin password and Erlang cookie ([specs/contracts.md](specs/contracts.md) R5a) | `rabbitmq`, `api`, `orchestrator`, `starter`, `rabbitscout` |
| `FACTORY_POSTGRES_PASSWORD` | Postgres's password for the user `factory` ([specs/store.md](specs/store.md) R23) | `postgres`, and the `DATABASE_URL` of `api`, `linear` and `orchestrator` |
| `FACTORY_API_TOKEN` | The API's bearer token, which every client sends ([specs/api.md](specs/api.md) R24) | `api` and `linear`; `srt` and the TUI on the host read it from this file ([specs/clients.md](specs/clients.md) D14), so nothing exports it |

To make the file, when there is none: the command makes the three values first and writes nothing when one fails
(`set -e`, so a missing `openssl` leaves no file of empty values behind), and `noclobber` makes it refuse an existing
file, whose broker's password the volume `factory-rabbitmq` already holds (for tp2's existing file, see below):

```bash
(set -e; umask 077; r=$(openssl rand -hex 32); p=$(openssl rand -hex 32); t=$(openssl rand -hex 32); set -o noclobber; printf 'FACTORY_RABBITMQ_PASSWORD=%s\nFACTORY_POSTGRES_PASSWORD=%s\nFACTORY_API_TOKEN=%s\n' "$r" "$p" "$t" > docker/.env)
```

The compose file requires all three, so `docker compose up` fails without one, and so does the starter's `docker
compose run`, which reads the whole file with `docker/.env`: no worker starts until all three are there. On a volume
that already has `admin`, also run `(. docker/.env; docker exec factory-rabbitmq rabbitmqctl change_password admin
"$FACTORY_RABBITMQ_PASSWORD")`. In a worktree, copy the file rather than link it: the starter mounts `docker/` at the
main checkout's path, where a link to that path would point at itself.

On tp2's running factory, which had neither Postgres's password nor the token (M5), in this order:

1. Both new variables into the existing `docker/.env`, with `>>`, never `>`, which would overwrite the broker's
   password:

   ```bash
   (umask 077; for name in FACTORY_POSTGRES_PASSWORD FACTORY_API_TOKEN; do echo "$name=$(openssl rand -hex 32)" >> docker/.env; done)
   ```

2. `make build`.
3. The password on the existing volume `factory-pgdata`, where `POSTGRES_PASSWORD` changes nothing (it applies only to a
   new volume), right before `up`, which recreates the services with the new URL and the token: between the two, a new
   connection with the old password fails.

   ```bash
   (. docker/.env; printf "ALTER USER factory PASSWORD '%s';\n" "$FACTORY_POSTGRES_PASSWORD" | docker exec -i factory-postgres psql -U factory -d factory -q -v ON_ERROR_STOP=1)
   docker compose -f docker/docker-compose.yml up -d
   ```

   `printf` is a shell builtin, so the value is on no command line and in no `ps`; psql over the container's local
   socket needs no password, and a hex value needs no quoting beyond the quotes.
4. `uv tool install --editable .`, so that `srt` finds the checkout's `docker/.env` ([specs/clients.md](specs/clients.md)
   R1).

No command here prints a value or reads one back to check it. The suites' database (`factory_test`,
[specs/store.md](specs/store.md) I2) takes the same login, so its URL is built from `docker/.env` by the shell:

```bash
(. docker/.env; FACTORY_TEST_DATABASE_URL=postgresql://factory:$FACTORY_POSTGRES_PASSWORD@127.0.0.1:5433/factory_test uv run pytest …)
```

RabbitMQ keeps its queues on the volume `factory-rabbitmq` ([specs/api.md](specs/api.md) R22). So `admin` is the user
of its first start (`RABBITMQ_DEFAULT_USER` and `_PASS` apply only then), and the workers' account `factory-worker` is
the starter's ([specs/starter.md](specs/starter.md) R9a). Before a newer `rabbitmq:4-management` image takes the volume
over, enable the stored node's feature flags (`docker exec factory-rabbitmq rabbitmqctl enable_feature_flag all`).
Removing the volume loses the queued jobs ([specs/orchestrator.md](specs/orchestrator.md) "Not in scope").

## The Linear adapter's setup

The service `linear` ([specs/linear.md](specs/linear.md)) is the only part of the factory with Linear's secrets. They
are in `.env.linear` (R46), not committed, mode 600, and outside the image (`.dockerignore` is an allowlist); never in
`.env.docker`, which every job gets:

| Variable | Purpose |
|---|---|
| `LINEAR_CLIENT_ID`, `LINEAR_CLIENT_SECRET` | The OAuth app's client credentials: a token by client credentials (R24, D11) |
| `LINEAR_WEBHOOK_SECRET` | The webhook's signing secret, as Linear shows it, `lin_wh_` included (R4) |
| `LINEAR_OWNER_ID` | The user whose sessions count, Christian (D3, R13) |

Compose reads the file as the service's `env_file`, when it creates the container: after a change to the file, `docker
compose -f docker/docker-compose.yml up -d linear` recreates it. Saving the app's webhook form can give the webhook a
new signing secret (Nov 9 2026): copy it into `LINEAR_WEBHOOK_SECRET` and recreate the service, or every delivery gets
401. Linear doesn't retry a delivery refused with 401 (none came 6 hours later), so until then only the sweep brings the
prompts in, within `FACTORY_LINEAR_SWEEP_S` (linear R35). A missing file fails `docker compose up`, and not the
starter's `docker compose run factory-worker`, which leaves other services' env files unread (checked with a dry run,
Compose 5.7.0). In a worktree, link it as `.env.docker` is linked:
`ln -s /home/richter/work/shibui/runtime/.env.linear`.

The setup from scratch (R47):

1. The OAuth app, in Linear's API settings: a callback URL such as `http://localhost:8765/callback`, on which nothing
   needs to listen; not public; client credentials on; the "GitHub username" field empty.
2. Its webhook, set before the install: the Funnel's URL of `/hooks/linear` (step 4), Agent session events and
   Permission changes (D12). Its signing secret is shown only after saving: copy it then.
3. One install by a workspace admin: open the app's authorize URL with `actor=app`, `response_type=code` and
   `scope=read,write,app:assignable,app:mentionable`. Its code needn't be exchanged.
4. The Funnel on tp2, by hand, with `tailscaled` enabled (it is since Nov 6 2026): `sudo tailscale funnel --bg
   --set-path /hooks/linear http://127.0.0.1:8010/hooks/linear`. Only this path is public; `/health` isn't.
5. `.env.linear` with the four variables above:

   ```bash
   (umask 077; cat > .env.linear) <<'EOF'
   LINEAR_CLIENT_ID=...
   LINEAR_CLIENT_SECRET=...
   LINEAR_WEBHOOK_SECRET=lin_wh_...
   LINEAR_OWNER_ID=...
   EOF
   ```

6. Any `repo:<name>` labels in Linear, `<name>` one of the repos the worker knows: an issue with exactly one starts
   its task in that repo; without one, the chat asks which (R22). Each is a label of its own named `repo:<name>`, not a
   label `runtime` in a group `repo`: Linear gives that label by its own name, `runtime`, which names no repo
   (`LinearIssue` in `linear/client.py`, linear R22).

After the setup, the webhook goes off with Funnel, or with the `linear` service behind it when that stops for longer
than a restart, and back on with them: off before they go, and on only once Funnel serves `/hooks/linear` (step 4)
and the service runs. Linear retries a failed delivery three times over about 7 hours and may disable a
webhook whose deliveries keep failing; while it is off, Linear opens no agent session for the app, and only a person
turns it on again (linear R37).

After an unplanned outage (a tp2 reboot, `tailscaled` stopped, the `linear` service down for longer than a restart),
check that the app's webhook is still enabled in Linear and that `tailscale funnel status` lists `/hooks/linear`. Then
look in `docker logs factory-linear` for the sweep's warning "which no delivery brought (R37)": each one is a prompt
whose delivery didn't arrive.

## Build

```bash
make build                  # docker build --secret id=env,src=.env.docker -t shibui-runtime ...
```

The Claude Code version is pinned by the build argument `CLAUDE_CODE_VERSION` (the build fails if `claude --version`
differs) and auto-update is off (`DISABLE_AUTOUPDATER=1`): a session resumes reliably only on the version that wrote it.
The build also copies the factory's MCP catalog `docker/mcp-servers.json`, the playbooks (`playbooks/`) and the
factory's workspace file `docker/workspace.md` to `/home/richter/factory/`, and fills uv's cache from throwaway clones
of the four repos, deleted in the same step (worker R23). The `shibui-runtime` package is installed system-wide with
`uv pip install --system`.

## CI and releases

CI's `build` job (`make ci-build`) builds the image on x500's Docker, the group runner. The uv cache step's clones need
the masked project variables `GITHUB_TOKEN` and `GITLAB_TOKEN`, copies of `.env.docker`'s; `ci-build` writes them to a
temp file for `--secret` and removes it. `upload` pushes `stock2market/runtime:<commit>` of branches and master to
registry.matheplus.ninja, as gamble's branch images: that registry serves pulls without credentials and is reachable
only on the local LAN. The image holds no clone of a target repo and no plugin (worker D26), but branch images stay on
that registry until a check of a built image shows whether uv's cache holds private code, the target repos' own
packages; then Christian decides whether that limit goes (Nov 6 2026). A release's tag pipeline pushes to ECR
`stock2market/runtime`: `upload-prod` the `:<commit>`, `release` the `:<version>` and `:latest`. ECR keeps the newest
10 images, like gamble's. The image goes nowhere else.

## Run

The factory runs with Compose: CLAUDE.md, "Running the factory". The starter runs one `factory-worker` container per
waiting job, with `--no-deps --name factory-worker-<8 hex>` (starter R4); a container takes one message and exits with
worker R22's code (0 on an empty queue).

```bash
docker run -it --rm --env-file .env.docker --entrypoint zsh shibui-runtime   # a shell in the image
```

## Installed tooling

- Claude Code (native installer, ~/.local/bin/claude), the version of `CLAUDE_CODE_VERSION`, auto-update off
- Under `/home/richter/factory/` the MCP catalog `mcp-servers.json`, the playbooks and `workspace.md`; uv's package
  cache for the four repos
- The shibui-runtime package (system-wide: the factory worker, the API, the orchestrator, the starter and `srt`)
- Python 3.12+ with pip, venv, dev headers
- uv (Astral)
- Node.js 22
- kubectl, from the Kubernetes apt repository of v1.36, the cluster's minor version (k8s R5); the starter's k8s backend
  runs it with its pod's ServiceAccount (starter R12)
- tini, the first process on k8s (`tini --`), where Compose has `init: true` (k8s D18)
- The Docker CLI and its compose plugin (`docker-ce-cli`, `docker-compose-plugin`, from Docker's apt repository): the
  starter runs `docker compose run` per worker through the host's socket, which only its service mounts (starter R10,
  R11)
- ripgrep, jq, git, curl, zsh, sudo, build-essential; gh from GitHub's apt repo (pinned over Ubuntu's), glab from
  GitLab's release `.deb`, its version and SHA-256 pinned in the Dockerfile (Ubuntu's 1.36.0 can't create an MR)
- ubuntu-standard meta package
