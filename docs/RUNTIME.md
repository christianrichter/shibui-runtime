# The factory's image

The Docker image `shibui-runtime` runs every part of the software factory. Its entrypoint is the worker's, `python3 -m
shibui_runtime.factory.worker` ([specs/worker.md](specs/worker.md)): one job spec per container, from
`factory.jobs.<pool>`, then it exits. The Compose services `api`, `linear`, `orchestrator` and `starter` run the same
image with their own entrypoints ([specs/api.md](specs/api.md) R21, [specs/linear.md](specs/linear.md) R45,
[specs/orchestrator.md](specs/orchestrator.md) R23, [specs/starter.md](specs/starter.md) R10), and so do the workloads
of the same names on x500's cluster ([specs/k8s.md](specs/k8s.md) R3; "The factory on x500", below). How to run the
factory: CLAUDE.md, "Running the factory".

## Environment variables

Stored in `.env.docker` (not committed). The Compose service `factory-worker` reads it as its env file and adds
`AMQP_URL`, `FACTORY_POOL` and `AWS_REGION` (worker R1, R24); the orchestrator and the starter get it mounted (the
orchestrator reads `CLAUDE_CODE_OAUTH_TOKEN` and `GITHUB_TOKEN` from it for the router and the workspace pin,
[specs/orchestrator.md](specs/orchestrator.md) R40; the starter for Compose's `env_file`), and `srt replay` reads
the checkout's copy on the host (or `FACTORY_ENV_FILE`'s) for the router's token:

| Variable | Source | Purpose |
|---|---|---|
| `GITHUB_TOKEN` | GitHub PAT | A job: git, through its credential helper, which reads it from the environment, and `gh` for GitHub (worker R4, D32) |
| `GITLAB_TOKEN` | GitLab PAT | A job: git, through its credential helper, which reads it from the environment, and `glab` for GitLab (worker R4, D32) |
| `CLAUDE_CODE_OAUTH_TOKEN` | Anthropic | Claude Code auth |
| `AWS_ACCESS_KEY_ID`, `AWS_SECRET_ACCESS_KEY` | IAM user `shibui-factory-worker-dev` | The worker's S3 access ([specs/worker.md](specs/worker.md) R28) |
| `FACTORY_S3_BUCKET` | `shibui-factory-dev` | The factory's bucket (worker R27) |

On x500 the workers and the orchestrator get the same file through Secrets, with `.env.x500`'s three variables, x500's
bucket and IAM user, in place of its `FACTORY_S3_BUCKET`, `AWS_ACCESS_KEY_ID` and `AWS_SECRET_ACCESS_KEY`
([specs/k8s.md](specs/k8s.md) D14, D15, R9; "The factory on x500", below).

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

On x500 the same three reach the same workloads, rabbitscout aside, through the Secret `factory-env`
([specs/k8s.md](specs/k8s.md) R9, R10); the file's other settings (`DOCKER_GID`) are Compose's alone.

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

No command here prints a value or reads one back to check it. By hand, against x500's Postgres, the suites' database
(`factory_test`, [specs/store.md](specs/store.md) I2) takes the same login, so its URL is built from `docker/.env` by
the shell:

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
compose -f docker/docker-compose.yml up -d linear` recreates it (on x500: `make -C k8s secrets env=x500`, then the
restart it names, "The factory on x500"). Saving the app's webhook form can give the webhook a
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
   --set-path /hooks/linear http://127.0.0.1:8010/hooks/linear`. Only this path is public; `/health` isn't. On x500
   the Funnel Ingress `factory-hooks` serves it instead ([specs/k8s.md](specs/k8s.md) R7).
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
whose delivery didn't arrive. On x500 the log is `kubectl --context microk8s -n factory logs statefulset/linear`, and
the route the Ingress `factory-hooks`.

## Adding a target repo

The repos a job can target are the tables of `src/shibui_runtime/factory/repos.toml` ([specs/worker.md](specs/worker.md)
D29 to D31); the worker, the API, the orchestrator and the Linear adapter read them through `REPO_URLS`. To add one:

1. In that repo: a `make init` target (one that installs nothing is fine; the worker runs it in every job's clone,
   worker R9); `local_state` and `.local` in its `.gitignore`; and a CLAUDE.md whose rules hold for a headless job and
   that names the checks a job runs, or says CI is the check.
2. Here: its table in `repos.toml`, its URL on github.com or gitlab.com, the hosts `FORGES` knows (a test checks it,
   [specs/playbooks.md](specs/playbooks.md) D32), and its `context` list, the other repos its jobs read beside it; a
   public repo gets none, so a job there has no private repo to copy from (worker D30, R33). Another repo's list may
   name it too. Its `mcp_servers` list, the servers of the MCP catalog every job there gets (below; worker D31, R34),
   or no key for none. CI deploys the merge to x500; Compose takes it with `make build` or `make pull`.
3. The factory's tokens reach it: the GitHub token's repository list, or GitLab's group.
4. In Linear: a `repo:<name>` label in team Gamble, outside any label group ("The Linear adapter's setup", step 6).
5. In shibuihq: `WORKSPACE_SHARED.md`'s lists of the repos a job clones, from a session in shibuihq.

## The MCP catalog

A job gets the MCP servers its template's tool policy names and those of its repo's `mcp_servers` list in
`repos.toml`, which the render adds to that policy, each with its allow rule `mcp__<name>`
([specs/worker.md](specs/worker.md) D31, R34; [specs/playbooks.md](specs/playbooks.md) D43). Every name comes from the
catalog `docker/mcp-servers.json`, in the image at `/home/richter/factory/mcp-servers.json`; a repo's own `.mcp.json`
is ignored (worker D15). Today the catalog holds `shibui-finance`, which gamble2sql, gamble, shibuihq and
steve-screener get. The catalog's rules (worker D31):

- Remote HTTP servers only: no local commands (`npx`, `uvx`), which would run fetched code with the job's tokens.
- No server that needs an interactive login (such as Linear's) or acts outward (such as email).
- Adding a server is a change here: its entry in `docker/mcp-servers.json`, then the `mcp_servers` lists of the repos
  whose jobs get it (a test checks every name against the catalog). Jobs get it with the image of that merge.

gamble2sql's Caddy allows 150 `tools/call` an hour and 350 a day per client IP, and every job on x500 shares its home
IP; a job that hits the limit gets the tool's error and reports it (worker D31).

## The factory on x500

The factory runs on x500's microk8s cluster, in the namespace `factory`, as it runs on Compose: one image, the same
entrypoints, the same variables and credentials, from the same env files, but for x500's own S3 bucket and IAM user
([specs/k8s.md](specs/k8s.md); every difference is in R3's table). One factory at a time: tp2's Compose, `linear`
included, stays stopped while x500's stack is deployed (D16, R15). The manifests are `k8s/base/` and the overlay
`k8s/x500/` (Kustomize), applied by `k8s/Makefile` from tp2 or from CI's `deploy-k8s`:

- `rabbitmq` and `postgres`: StatefulSets on worker2 (D13), their data on 5 Gi claims; `api`: a Deployment;
  `orchestrator`, `linear` and `starter`: StatefulSets of one (D23). A worker is a Job the starter creates from the
  template `k8s/base/worker-job.yaml`, at most 4 at once, spread over the nodes (R4, D17); its pod's name,
  `factory-worker-<8 hex>-<5 characters>`, is the record's `worker` (D11).
- The API on the tailnet, `https://factory-api.tail464dff.ts.net`, and Linear's webhook through Funnel,
  `https://factory-hooks.tail464dff.ts.net/hooks/linear`, both through the Tailscale operator (R7); nothing on the LAN
  (R8).
- Only the starter's pod mounts a ServiceAccount token (R2, D8).

### Before the first deploy

1. The Tailscale operator: a component of gamble-infra, installed by Christian with Helm, with the tailnet's OAuth
   client and policy steps in its README (R13, D20).
2. x500's bucket and IAM user, `shibui-factory-x500` and `shibui-factory-worker-x500` (D14): worker R27's settings, and
   R28's policy on that bucket only, as one inline policy `factory-s3`. Christian makes both by hand from the commands
   that made the development ones (the host keeps them in `local_state/factory-design/AWS_SETUP.md`), and checks them as
   k8s I13 says.
3. `.env.x500` at the checkout's root, ignored by git's `.env*`, mode 600, with exactly the three variables (the
   command refuses an existing file); in a worktree, link it as `.env.docker` is linked:

   ```bash
   (umask 077; set -o noclobber; cat > .env.x500) <<'EOF'
   FACTORY_S3_BUCKET=shibui-factory-x500
   AWS_ACCESS_KEY_ID=...
   AWS_SECRET_ACCESS_KEY=...
   EOF
   ```

4. `FACTORY_POSTGRES_PASSWORD` and `FACTORY_API_TOKEN` in `docker/.env` ("Environment variables", above).

### The Secrets

`make -C k8s secrets env=x500` (`python -m shibui_runtime.factory.k8s_secrets`, k8s R9) reads `.env.docker`,
`.env.x500`, `.env.linear` and `docker/.env` at the checkout's root, makes the namespace `factory` when it is missing,
and creates or replaces four Secrets in it, with the context `K8S_CONTEXT` (default `microk8s`):

| Secret | From | Who gets it (R10) |
|---|---|---|
| `factory-env-docker` | `.env.docker` with `.env.x500`'s three variables in place of its own, a key per variable | every worker, all of it |
| `factory-env-docker-file` | the same content, as one file under the key `.env.docker` | the orchestrator, mounted at `FACTORY_ENV_FILE`'s path |
| `factory-env-linear` | `.env.linear`, a key per variable | `linear`, all of it |
| `factory-env` | `docker/.env`'s `FACTORY_RABBITMQ_PASSWORD`, `FACTORY_POSTGRES_PASSWORD` and `FACTORY_API_TOKEN`, no other | each workload the variables Compose gives it, by key |

Before any `kubectl` call it checks every line of the four files, since `kubectl` reads an env file otherwise than
Compose: a line has to be `NAME=value` (no `export`), blank, or a whole-line comment, and a value has no quote, no `#`,
no `$` and no white space at its start or end. Write values unquoted. It refuses otherwise, naming the file and the
line's number, never the line; it also refuses a missing file, a `.env.x500` with another variable or without one of
its three, and a `docker/.env` without one of its three. It builds the Secrets in memory, applies them server-side
(`kubectl apply --server-side`, which copies no value into an annotation) and writes nothing to disk. Each Secret
carries the SHA-256 of its content in the annotation `factory.shibui.finance/source-sha256`, which it reads back, and
not the values, so that it prints which Secrets changed and the restart each needs: none for `factory-env-docker` (the
next workers take it, running ones keep theirs); `kubectl --context microk8s -n factory rollout restart
statefulset/orchestrator` for `factory-env-docker-file`; `statefulset/linear` for `factory-env-linear`; all six
workloads for `factory-env`, after the password step below. A comment or `DOCKER_GID` changes no hash. A `kubectl`
call that fails stops it. Its first call is a probe, `kubectl --context microk8s get namespace factory`, which sends and
reads no Secret: when it fails, or `create namespace` does, it prints the call, its exit code and `kubectl`'s whole
message, so a wrong context, a refused connection or a missing login shows there. A failed hash read prints only
`kubectl --context microk8s -n factory get secret <name>` and its exit code, and a failed apply only the Secret's name
and its exit code, or that it did not end within 60 s: `kubectl` can echo a Secret it was given or read, in any
encoding, so nothing of its output is printed. After a failed apply it says that running `make -C k8s secrets
env=x500` again is safe, and lists the restarts of the Secrets it found changed up to and including the failed one: do
them once a run succeeds, since that run finds those already stored unchanged.

To check a Secret, `kubectl --context microk8s -n factory describe secret <name>` shows its keys and their sizes.
Never read one with `kubectl get secret` and `-o yaml`, `-o json` or a `jsonpath`: the values would reach the terminal,
and a Claude Code session's transcript.

A new `FACTORY_RABBITMQ_PASSWORD` or `FACTORY_POSTGRES_PASSWORD` takes effect in the broker or the database only on an
empty volume (`RABBITMQ_DEFAULT_PASS`, `POSTGRES_PASSWORD`). So, with the new value in `docker/.env`, set it in the
running broker and database first, then make the Secrets, then restart, one right after the other (between the first
step and the restarts a new connection with the old password fails); `printf` is a shell builtin, so the Postgres
password is on no command line:

```bash
(. docker/.env; kubectl --context microk8s -n factory exec rabbitmq-0 -- rabbitmqctl change_password admin "$FACTORY_RABBITMQ_PASSWORD")
(. docker/.env; printf "ALTER USER factory PASSWORD '%s';\n" "$FACTORY_POSTGRES_PASSWORD" | kubectl --context microk8s -n factory exec -i postgres-0 -- psql -U factory -d factory -q -v ON_ERROR_STOP=1)
make -C k8s secrets env=x500
kubectl --context microk8s -n factory rollout restart statefulset/rabbitmq statefulset/postgres deployment/api statefulset/orchestrator statefulset/linear statefulset/starter
```

A new `FACTORY_API_TOKEN` needs only the last two; `srt` and the TUI read it from `docker/.env` as on Compose.

### The first deploy

By hand, in this order (k8s R14, D21, D26); x500 starts on an empty record, and nothing moves from tp2. CI has
applied the manifests on every merge since before it ("K8S_CONFIG", below): the workloads exist, on empty volumes, and
wait for the Secrets, and each master pipeline's `deploy-k8s` fails at its rollout wait until this is done.

1. Before: the steps above, and the image of master's head in the registry (master's pipeline pushed it). No Secrets
   yet: they start the applied workloads, `linear` among them.
2. On tp2: the factory stopped (`docker compose -f docker/docker-compose.yml stop`) and its Funnel off for
   `/hooks/linear` (`sudo tailscale funnel --set-path /hooks/linear off`; `tailscale funnel status` no longer lists
   it). From here to step 6's mention, nobody writes in Linear's agent sessions.
3. `make -C k8s secrets env=x500` ("The Secrets", above), only now, with tp2's factory stopped: the pods start. On this
   first run all four Secrets are new, so it reports each as changed, with its restart and, for `factory-env`, the
   password step. None of that applies yet: no pod has started and the volumes are empty, so the pods that waited for
   the Secrets start by themselves. The migrations make the tables (store R4), and the adapter records its first start
   (linear R37). `kubectl --context microk8s -n factory get pods` shows every pod ready; one that couldn't reach
   Postgres or the broker at its start has restarted meanwhile (R3's start order).
4. From a checkout of master's head on tp2: `make -C k8s apply env=x500`, which replaces no pod when CI's last deploy
   was that commit (`postgres` and `rabbitmq` may show `configured`, a change of metadata only); the rollout finishes.
5. `FACTORY_API_URL=https://factory-api.tail464dff.ts.net srt tasks` on tp2 answers, with no task. Then the probe of the
   hook's name from outside the tailnet: an unsigned delivery (M4's `deliver.py`) to
   `https://factory-hooks.tail464dff.ts.net/hooks/linear`, repeated until it gets 401, so that the name answers with its
   certificate before any delivery of Linear's. A name's first connection can provision its certificate and be slow (k8s
   O5). On Nov 11 2026 the hook's name answered its first connection in 0.48 seconds, its certificate likely fetched
   when its proxy started (not verified), and the probe got its 401 at its first try; the API's name's first connection
   took 6.2 seconds, all of it the TLS handshake.
6. In Linear: the Factory app's webhook URL changed to `https://factory-hooks.tail464dff.ts.net/hooks/linear`, and
   saved. If saving gave it a new signing secret: into `.env.linear`, `make -C k8s secrets env=x500`, `kubectl
   --context microk8s -n factory rollout restart statefulset/linear`. Then a mention on a test issue arrives as a prompt
   `came_by` `webhook` and starts a task on x500.

### Deploying

- **CI** (k8s D9, R5): every master pipeline's `deploy-k8s` runs `make -C k8s apply env=x500` after its `upload`, a
  merge that brings a migration included: the services apply it at their start (store R4), with no dump taken first.
  One deploy runs at a time (`resource_group: x500`). A deploy that fails, or whose rollout doesn't finish within 5
  minutes, fails its job and its pipeline.
- **By hand**, from tp2 (R11): `make -C k8s apply env=x500` deploys the checkout it runs in, its manifests and the image
  of its commit; `make -C k8s dry-run env=x500` applies with `--dry-run=client`; `make -C k8s test env=x500` only
  builds. `apply` first checks that the registry has `stock2market/runtime:<version>`: in a full clone `git describe`
  can give 9 digits where CI's shallow clone gave 8, and then `version=<the tag the pipeline's upload pushed>` names it.
  The overlay's `kustomization.yaml` is put back as committed, whatever failed. `K8S_CONTEXT` (default `microk8s`)
  names the context.
- **Going back** to an earlier commit is `apply` in a worktree of that commit, or a retry of that commit's pipeline's
  `deploy-k8s` in GitLab, which runs as a rollback (R5; shown on Nov 11 2026), but neither across a migration: a
  component refuses to start on a record that holds a migration its code doesn't know (store R3), so past one the way
  is forward, a new merge. Retrying the newest pipeline's `deploy-k8s` brings master's head back. A commit whose image
  x500's weekly cleanup removed is pushed again by retrying its pipeline's `build` and `upload` jobs.
- **What an apply leaves:** it prunes nothing, so an object a commit removes is deleted by hand, as the MR that removes
  it says. A field the manifests set and that was changed by hand (`kubectl set env`, `kubectl edit`) goes back to the
  manifest's; a field they don't set, such as a variable added by hand, stays until it is removed by hand (`kubectl set
  env statefulset/<name> NAME-`).
- **A singleton crashing at its start** (`orchestrator`, `linear`, `starter`): k8s replaces its pod by itself once the
  apply mends its template, within seconds (k8s O8, D23), so nothing is deleted by hand. `linear`, `orchestrator` or
  `starter` running but still unready when the apply's rollout wait fails (not tried; the orchestrator and the starter
  are ready once they wrote `/tmp/ready`, k8s D29): `kubectl --context microk8s -n factory delete pod linear-0` (or
  `orchestrator-0`, `starter-0`), so that it starts again on the current template.
- **While jobs run** (R12): running workers keep their image to the end, and the next ones take the new starter's
  (D10); a restarted starter takes over the running workers, a restarted orchestrator gives every running job a fresh
  lease. The starter reads the worker's template at its start (starter R12), and every deploy restarts it.
- **The API at a deploy** (k8s R3, D28): a deploy, CI's `deploy-k8s` or `make -C k8s apply` by hand, and a `rollout
  restart deployment/api` ("The Secrets") start the new pod beside the old one, which stops once the new one is ready,
  so there is no time without an API. A request that reaches the old pod in the instant it stops can still be refused,
  and is run again as before: an `srt` command ends with exit code 3 (clients R4), and the Linear adapter tries again
  at its next tick (linear R8). A stream open on the old pod (`srt follow`, `submit --follow`, `reply --follow`, the
  TUI) is cut 3 s after its SIGTERM (api R20) and opens again on the new one after 2 s (clients R2, R6). A new API that
  fails its start never becomes ready: the old one keeps serving until the fix is deployed, and the rollout wait fails
  CI's `deploy-k8s` (k8s R11).

### K8S_CONFIG

The kubeconfig CI's `.common` writes to `/kubeconfig` (R5), its value the kubeconfig in base64 on one line
(`base64 -w0`). It is the GitLab group `stock2market`'s variable, set for gamble2sql's k8s deploy and neither
protected nor masked, so every pipeline of the group's projects has it, a branch's included (k8s R17), and every
master pipeline of runtime has `deploy-k8s` (Christian, Nov 11 2026: it stays). It can do anything in the cluster:
Christian manages it in the group's settings (CI/CD, Variables) by hand, outside any Claude Code session and never
through `glab` or a command whose output a session would hold. The project's setting "Prevent outdated deployment
jobs" (CI/CD, General pipelines) is on, so that GitLab skips an older pipeline's deploy after a newer one's, and so is
"Allow job retries for rollback deployments", so that a retry by hand of an older pipeline's `deploy-k8s` runs ("Going
back", above).

### Operating

- `srt` and the TUI on tp2: `FACTORY_API_URL=https://factory-api.tail464dff.ts.net` (or `--api-url`), with the token
  from the checkout's `docker/.env` as on Compose (clients D14). A transcript: `srt session pull --bucket
  shibui-factory-x500 <session id> <repo>`, with the host's profile (D14).
- RabbitMQ's UI (no rabbitscout on k8s, D19): `kubectl --context microk8s -n factory port-forward svc/rabbitmq
  15672:15672`, then `http://127.0.0.1:15672` (admin, the password in `docker/.env`).
- Logs: `kubectl --context microk8s -n factory logs statefulset/<name>` (`deployment/api` for the API); every worker's
  lines are in the starter's (starter R5), and `kubectl get jobs` shows only the running workers (the starter removes
  finished Jobs).
- Events (`kubectl --context microk8s -n factory get events`): x500's cluster keeps them for only a few minutes, so for
  a pod's events (its scheduling, the image pull and how long it took, a failed mount), read them while the pod starts.
  Seen on Nov 11 2026 (UTC): a deploy's events from 19:33 were gone by 19:46, and a worker's from 19:41 by about 19:48;
  why so soon was not checked. Afterwards the pod keeps only its creation and start times, `.metadata.creationTimestamp`
  and `.status.containerStatuses[0].state.running.startedAt`, the two k8s O6 is measured with, and a worker's pod keeps
  them only until the starter deletes its Job, and the pod with it (starter R16).
- The suites' Postgres side (store I2, linear I1, k8s R15), by hand; CI runs it on every pipeline: `kubectl --context
  microk8s -n factory port-forward svc/postgres 5433:5432`, then the `FACTORY_TEST_DATABASE_URL` command of
  "Environment variables", which builds the URL from `docker/.env`; the suites refuse every database but
  `factory_test`.
- A backup, by hand, when Christian wants one (R16, D4); a deploy doesn't wait for one:

  ```bash
  mkdir -p local_state/backups && kubectl --context microk8s -n factory exec postgres-0 -- pg_dump -U factory -d factory > local_state/backups/factory-$(date +%F).sql
  ```

### What a job reaches

A job's pod reaches every pod and Service of the cluster, the LAN, x500's host and its open ports (gamble's dev database
on 15439), the tailnet through x500's NAT (every device and port the tailnet policy lets x500 reach, k8s O4), and the
internet; the cluster enforces no NetworkPolicy and its authorization allows everything (k8s D1). It holds no
ServiceAccount token, so the k8s API answers it 401. Credentials keep it from the factory: the API's token and
Postgres's password, which no job gets; the broker's workers' account and its permissions (contracts R5a); Linear's
signature on every delivery (linear R4); the operator's keys in the namespace `tailscale`. Accepted as well (k8s R17,
D25): CI, where every branch a job pushes runs on x500's runner with its Docker socket and with `K8S_CONFIG`, which a
branch's CI can print into a log the job reads; every other pod's token that can do anything; the registry, where a job
can push and delete, the factory's tags included; RabbitMQ's metrics on 15692 and other running jobs' open ports.

## Build

```bash
make build                  # docker build -t shibui-runtime ...
```

The Claude Code version is pinned by the build argument `CLAUDE_CODE_VERSION` (the build fails if `claude --version`
differs) and auto-update is off (`DISABLE_AUTOUPDATER=1`): a session resumes reliably only on the version that wrote it.
The build also copies the factory's MCP catalog `docker/mcp-servers.json`, the playbooks (`playbooks/`) and the
factory's workspace file `docker/workspace.md` to `/home/richter/factory/` (worker R23). The `shibui-runtime` package
is installed system-wide with `uv pip install --system`, its dependencies at `uv.lock`'s versions, the ones CI tested:
the lock exported with `uv export --frozen --no-dev` and its hashes, then the package with `--no-deps`, without a uv
cache. The build reads no secret and clones no repo, and a job's `make init` downloads its dependencies (worker D28).

## CI and releases

CI's `test` job (`make check`) runs with a `postgres:16` service, its login CI-only and written in `.gitlab-ci.yml`, so
the store's and the Linear record's suites run against Postgres on every pipeline ([specs/store.md](specs/store.md)
I2).

CI's `build` job (`make build`) builds the image on x500's Docker, the group runner, on every pipeline. A branch builds
the image, to show it builds, and pushes nothing. A master pipeline's `upload` pushes `stock2market/runtime:<commit>`
to registry.matheplus.ninja, so that registry holds only merged commits, the ones x500 runs, and its `deploy-k8s`
deploys that tag to x500's cluster ("The factory on x500", [specs/k8s.md](specs/k8s.md) D9, R5). That registry serves
pulls without credentials and is reachable only on the local LAN. The image holds no clone of a target repo and no
plugin (worker D26), but its images stay on that registry (Nov 6 2026). A release's tag pipeline pushes to ECR
`stock2market/runtime`: `upload-prod` the `:<commit>`, `release` the `:<version>` and `:latest`. ECR keeps the newest
10 images, like gamble's. The image goes nowhere else.

## Run

The factory runs on x500's cluster ("The factory on x500"), or with Compose on tp2 while x500's stack isn't deployed:
CLAUDE.md, "Running the factory". On Compose the starter runs one `factory-worker` container per waiting job, with
`--no-deps --name factory-worker-<8 hex>` (starter R4); on k8s a Job of that name (starter R14). A worker takes one
message and exits with worker R22's code (0 on an empty queue).

```bash
docker run -it --rm --env-file .env.docker --entrypoint zsh shibui-runtime   # a shell in the image
```

## Installed tooling

- Claude Code (native installer, ~/.local/bin/claude), the version of `CLAUDE_CODE_VERSION`, auto-update off
- Under `/home/richter/factory/` the MCP catalog `mcp-servers.json`, the playbooks and `workspace.md`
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
- ripgrep, jq, bc, git, curl, zsh, sudo, build-essential; gh from GitHub's apt repo (pinned over Ubuntu's), glab from
  GitLab's release `.deb`, its version and SHA-256 pinned in the Dockerfile (Ubuntu's 1.36.0 can't create an MR)
- ubuntu-standard meta package
