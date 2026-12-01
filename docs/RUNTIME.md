# The factory's image

The Docker image `shibui-runtime` runs every part of the software factory. Its entrypoint is the worker's, `python3 -m
shibui_runtime.factory.worker` ([specs/worker.md](specs/worker.md)): one job spec per container, from
`factory.jobs.<pool>`, then it exits. The workloads `api`, `linear`, `orchestrator` and `starter` on x500's cluster run
the same image with their own entrypoints ([specs/k8s.md](specs/k8s.md) R3; [specs/api.md](specs/api.md) R21,
[specs/linear.md](specs/linear.md) R45, [specs/orchestrator.md](specs/orchestrator.md) R23,
[specs/starter.md](specs/starter.md) R10; "The factory on x500", below). How to run it day to day:
"Operating", below, and [OVERVIEW.md](OVERVIEW.md)'s "What you type".

## Environment variables

Stored in `.env.docker` (not committed). Every worker gets it as its environment, plus `AMQP_URL`, `FACTORY_POOL` and
`AWS_REGION` (worker R1, R24); the API gets three of its variables, `FACTORY_S3_BUCKET`, `AWS_ACCESS_KEY_ID` and
`AWS_SECRET_ACCESS_KEY`, to put a task's files ([specs/inputs.md](specs/inputs.md) R2); the orchestrator gets it
mounted (it reads Claude Code's credential, `CLAUDE_CODE_OAUTH_TOKEN` or `ANTHROPIC_API_KEY`, from it for the router,
[specs/orchestrator.md](specs/orchestrator.md) R40), and `srt replay` reads the checkout's copy on the host (or
`FACTORY_ENV_FILE`'s) for the router's credential:

| Variable | Source | Purpose |
|---|---|---|
| `GITHUB_TOKEN` | GitHub PAT | A job: git, through its credential helper, which reads it from the environment, and `gh` for GitHub (worker R4, D32) |
| `GITLAB_TOKEN` | GitLab PAT | A job: git, through its credential helper, which reads it from the environment, and `glab` for GitLab (worker R4, D32) |
| `ANTHROPIC_API_KEY` | An API key from the Claude Console | Claude Code auth, the jobs' and the router's: this or `CLAUDE_CODE_OAUTH_TOKEN` |
| `CLAUDE_CODE_OAUTH_TOKEN` | `claude setup-token`, on a Claude subscription | Claude Code auth, the jobs' and the router's: this or `ANTHROPIC_API_KEY` |
| `AWS_ACCESS_KEY_ID`, `AWS_SECRET_ACCESS_KEY` | IAM user `shibui-factory-worker-dev` | The worker's S3 access, and the API's for a task's files ("The S3 bucket and the workers' identity", below) |
| `FACTORY_S3_BUCKET` | `shibui-factory-dev` | The factory's bucket ("The S3 bucket and the workers' identity", below) |

Claude Code's credential is exactly one of `ANTHROPIC_API_KEY` and `CLAUDE_CODE_OAUTH_TOKEN`; an empty value counts as
unset. With both set or neither, the worker exits with 3 before it takes a job, the orchestrator doesn't start, and
`srt replay` exits with 2, each naming both variables (worker R1, R2; orchestrator R40; clients R12). Claude Code gets
the one given, the job's setup commands neither (worker R3, D18). Each deployment uses its own credential. For
automated use, such as the factory's, the API key is the one to use. Anthropic's [legal and compliance
page](https://code.claude.com/docs/en/legal-and-compliance) (read Dec 1 2026) says, under "Authentication and credential
use", that "Developers building products or services … should use API key authentication", and, under "Can customers
offer Claude Code in their products?", that "Each end user must authenticate with their own Anthropic API key, Claude
subscription plan credentials, or 3P inference provider credential" and that customers "may not remove, disable, or
restrict any authentication method built into it": the image's Claude Code takes either credential.

On x500 the workers and the orchestrator get the same file through Secrets, with `.env.x500`'s three variables, x500's
bucket and IAM user, in place of its `FACTORY_S3_BUCKET`, `AWS_ACCESS_KEY_ID` and `AWS_SECRET_ACCESS_KEY`
([specs/k8s.md](specs/k8s.md) D14, D15, R9; "The factory on x500", below), and the API those three by key
([specs/k8s.md](specs/k8s.md) R10).

The file also carries X API and email-server credentials; nothing in this repo reads them. The worker keeps its own
credentials (the AWS keys, `AMQP_URL`, the `FACTORY_*` variables) out of the environment of a job's commands; that is
no boundary, since a job's tool can read them from the worker's process (worker D18, an accepted risk).

`docker/.env` (not committed, mode 600) holds three variables. The deployment makes the Secret `factory-env` from
them ("The Secrets", below), and each workload the table names takes its own by key ([specs/k8s.md](specs/k8s.md)
R9, R10); the worker gets none of them. They must stay out of `.env.docker`, which every job gets, and `.dockerignore`
keeps the file out of the build. Each is made with `openssl rand -hex 32`: a value that goes into a URL has to be
URL-safe, as hex is, and its 64 characters are above the token's 32 ([specs/api.md](specs/api.md) R24).

| Variable | What it is | Who gets it |
|---|---|---|
| `FACTORY_RABBITMQ_PASSWORD` | The broker's admin password and Erlang cookie ([specs/contracts.md](specs/contracts.md) R5a) | `rabbitmq`, `api`, `orchestrator`, `starter` |
| `FACTORY_POSTGRES_PASSWORD` | Postgres's password for the user `factory` ([specs/store.md](specs/store.md) R23) | `postgres`, and the `DATABASE_URL` of `api`, `linear` and `orchestrator` |
| `FACTORY_API_TOKEN` | The API's bearer token, which every client sends ([specs/api.md](specs/api.md) R24) | `api` and `linear`; `srt` and the TUI on the host read it from this file ([specs/clients.md](specs/clients.md) D14), so nothing exports it |

To make the file, when there is none: the command makes the three values first and writes nothing when one fails
(`set -e`, so a missing `openssl` leaves no file of empty values behind), and `noclobber` makes it refuse an existing
file, whose broker's password the broker's volume already holds:

```bash
(set -e; umask 077; r=$(openssl rand -hex 32); p=$(openssl rand -hex 32); t=$(openssl rand -hex 32); set -o noclobber; printf 'FACTORY_RABBITMQ_PASSWORD=%s\nFACTORY_POSTGRES_PASSWORD=%s\nFACTORY_API_TOKEN=%s\n' "$r" "$p" "$t" > docker/.env)
```

No command here prints a value or reads one back to check it. By hand, against x500's Postgres, the suites' database
(`factory_test`, [specs/store.md](specs/store.md) I2) takes the same login, so its URL is built from `docker/.env` by
the shell:

```bash
(. docker/.env; FACTORY_TEST_DATABASE_URL=postgresql://factory:$FACTORY_POSTGRES_PASSWORD@127.0.0.1:5433/factory_test uv run pytest …)
```

RabbitMQ keeps its queues on its claim ([specs/k8s.md](specs/k8s.md) R3, D13). So `admin` is the user of its first
start (`RABBITMQ_DEFAULT_USER` and `_PASS` apply only then), and the workers' account `factory-worker` is the
starter's ([specs/starter.md](specs/starter.md) R9a). Removing the volume loses the queued jobs
([specs/orchestrator.md](specs/orchestrator.md) "Not in scope").

## The S3 bucket and the workers' identity

Each environment has a bucket and an IAM user for its workers, both made by hand by Christian with the AWS profile
`richter` ([specs/worker.md](specs/worker.md) D17): the development environment's `shibui-factory-dev` and
`shibui-factory-worker-dev`, and x500's `shibui-factory-x500` and `shibui-factory-worker-x500`
([specs/k8s.md](specs/k8s.md) D14). The repo holds no policy file and no commands for them. A change to them, and the
resources of another environment, are Christian's or need his go, until gamble-infra's Terraform project manages them.

- **The bucket,** its name including the environment, in eu-central-1, with:
  - all four Block Public Access settings on, and ACLs disabled (bucket owner enforced);
  - default encryption (SSE-S3);
  - a lifecycle rule that expires every object 90 days after it was written, and aborts incomplete multipart uploads
    after 7 days.
- **The workers' identity:** an IAM user whose only policy allows `s3:ListBucket` on the bucket and `s3:GetObject` and
  `s3:PutObject` on its objects; nothing else, not even deleting, which the lifecycle rule does
  ([specs/worker.md](specs/worker.md) R28). The API uses it too, to put a task's files, with no IAM user of its own
  ([specs/inputs.md](specs/inputs.md) D3). Its access keys go into `.env.docker` as `AWS_ACCESS_KEY_ID` and
  `AWS_SECRET_ACCESS_KEY`; x500's go into `.env.x500` ([specs/k8s.md](specs/k8s.md) D14, R9; "Rebuilding x500's
  factory from scratch", below).

## The Linear adapter's setup

The service `linear` ([specs/linear.md](specs/linear.md)) is the only part of the factory with Linear's secrets. They
are in `.env.linear` (R46), not committed, mode 600, and outside the image (`.dockerignore` is an allowlist); never in
`.env.docker`, which every job gets:

| Variable | Purpose |
|---|---|
| `LINEAR_CLIENT_ID`, `LINEAR_CLIENT_SECRET` | The OAuth app's client credentials: a token by client credentials (R24, D11) |
| `LINEAR_WEBHOOK_SECRET` | The webhook's signing secret, as Linear shows it, `lin_wh_` included (R4) |
| `LINEAR_OWNER_ID` | The user whose sessions count, Christian (D3, R13) |

The workload `linear` gets the file as the Secret `factory-env-linear` when its pod starts: after a change to the file,
make the Secrets, then restart ("The Secrets", below). Saving the app's webhook form can
give the webhook a new signing secret (linear R4): copy it into `LINEAR_WEBHOOK_SECRET`, make the Secrets
and restart `linear`, or every delivery gets 401. Linear doesn't retry a delivery refused with 401, so until then only
the sweep brings the prompts in, within `FACTORY_LINEAR_SWEEP_S` (linear R35). A worktree Claude creates gets a copy of
the file through `.worktreeinclude`.

The setup from scratch (R47):

1. The OAuth app, in Linear's API settings: a callback URL such as `http://localhost:8765/callback`, on which nothing
   needs to listen; not public; client credentials on; the "GitHub username" field empty.
2. Its webhook, set before the install: the Funnel's URL of `/hooks/linear` (step 4), Agent session events and
   Permission changes (D12). Its signing secret is shown only after saving: copy it then.
3. One install by a workspace admin: open the app's authorize URL with `actor=app`, `response_type=code` and
   `scope=read,write,app:assignable,app:mentionable`. Its code needn't be exchanged.
4. The Funnel Ingress `factory-hooks` serves it ([specs/k8s.md](specs/k8s.md) R7),
   `https://factory-hooks.tail464dff.ts.net/hooks/linear`. Only this path is public; `/health` isn't.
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

After an unplanned outage (an x500 reboot, the `linear` workload down for longer than a restart), check that the app's
webhook is still enabled in Linear and that the Ingress `factory-hooks` serves `/hooks/linear`. Then look in its log
(`kubectl --context microk8s -n factory logs statefulset/linear`) for the sweep's warning "which no delivery brought
(R37)": each one is a prompt whose delivery didn't arrive.

## Adding a target repo

The repos a job can target are the tables of the workspace's `repos.toml` ([specs/worker.md](specs/worker.md) D29 to
D31), on x500 rendered from `shibui-factory`'s `values-x500.yaml`, its `workspace.repos`, and mounted at
`/opt/factory/conf/repos.toml` (k8s D34, D35); the worker, the API, the orchestrator and the Linear adapter read them
through `REPO_URLS`. To add one:

1. In that repo: a `make init` target (one that installs nothing is fine; the worker runs it in every job's clone,
   worker R9); `local_state` and `.local` in its `.gitignore`; and a CLAUDE.md whose rules hold for a headless job and
   that names the checks a job runs, or says CI is the check.
2. In `shibui-factory`: its table in `values-x500.yaml`'s `workspace.repos`, its URL on github.com or gitlab.com, the
   hosts `FORGES` knows (its `make check` checks it with `srt conf check`, [specs/clients.md](specs/clients.md) R2;
   [specs/playbooks.md](specs/playbooks.md) D32), and its `context` list, the other repos its jobs read beside it; a
   public repo gets none, so a job there has no private repo to copy from (worker D30, R33). Another repo's list may
   name it too. Its `mcp_servers` list, the servers of the MCP catalog every job there gets (below; worker D31, R34), or
   no key for none. `shibui-factory`'s deploy takes it to x500.
3. The factory's tokens reach it: the GitHub token's repository list, or GitLab's group.
4. In Linear: a `repo:<name>` label in team Gamble, outside any label group ("The Linear adapter's setup", step 6).
5. In shibuihq: its row in `WORKSPACE.md`'s repo table ("Where to start a session"), from a session in shibuihq.

## The MCP catalog

A job gets the MCP servers its template's tool policy names and those of its repo's `mcp_servers` list in the
workspace's `repos.toml`, which the render adds to that policy, each with its allow rule `mcp__<name>`
([specs/worker.md](specs/worker.md) D31, R34; [specs/playbooks.md](specs/playbooks.md) D43). Every name comes from the
workspace's catalog `mcp-servers.json`, at `/opt/factory/conf/mcp-servers.json` in a worker's pod; a repo's own
`.mcp.json` is ignored (worker D15). Today the catalog holds `shibui-finance`, which gamble2sql, gamble, shibuihq and
steve-screener get. The catalog's rules (worker D31):

- Remote HTTP servers only: no local commands (`npx`, `uvx`), which would run fetched code with the job's tokens.
- No server that needs an interactive login (such as Linear's) or acts outward (such as email).
- Adding a server is a change in `shibui-factory`'s `values-x500.yaml`: its entry in `workspace.mcpServers`, then the
  `mcp_servers` lists in `workspace.repos` of the repos whose jobs get it, checked by its `make check` (`srt conf check`
  checks every name against the catalog, [specs/clients.md](specs/clients.md) R2). Jobs get it once `shibui-factory`
  deploys, since each new worker pod reads `factory-conf`'s current content (k8s D34, D35).

gamble2sql's Caddy allows 150 `tools/call` an hour and 350 a day per client IP, and every job on x500 shares its home
IP; a job that hits the limit gets the tool's error and reports it (worker D31).

## The Secrets

The chart reads four Secrets in the release's namespace and holds none of them, nor does this repo: the deployment
makes them, from its env files with the commands below or with a secret manager ([specs/k8s.md](specs/k8s.md) R9).
Their names are the chart's `secrets` values, which a deployment may change; their keys are fixed (k8s R10). The
defaults:

| Secret (its value) | Keys | Who reads it |
|---|---|---|
| `factory-env` (`secrets.env`) | `FACTORY_RABBITMQ_PASSWORD`, `FACTORY_POSTGRES_PASSWORD`, `FACTORY_API_TOKEN`: `docker/.env`'s three | each workload its own keys ("Environment variables", above) |
| `factory-env-docker` (`secrets.envDocker`) | a key per variable of `.env.docker` | the workers, all of it; `api`, `FACTORY_S3_BUCKET`, `AWS_ACCESS_KEY_ID` and `AWS_SECRET_ACCESS_KEY` |
| `factory-env-docker-file` (`secrets.envDockerFile`) | `.env.docker`, the whole file | `orchestrator`, mounted as its `FACTORY_ENV_FILE` |
| `factory-env-linear` (`secrets.envLinear`) | a key per variable of `.env.linear` | `linear`, all of it |

Write each value unquoted on a `NAME=value` line, so that `kubectl`, the factory's env-file reader
(`envfile.parse_env`) and a shell all read the same value: each file is UTF-8 and holds only such lines, blank lines
and whole-line comments, with no quote, `export`, `#` or `$`, no white space at either end of a value, and no line
break but `\n` (the reasons: k8s R9). Nothing checks this, and a line that breaks it can silently give a pod a
different value.

Before the first install, make the namespace and set its `default` ServiceAccount to mount no token (k8s D8); the
chart holds neither (k8s D35). The commands here use `factory`, x500's namespace; a deployment puts its own in its
place, in the manifest and in every `-n`:

```bash
kubectl apply --server-side -f - <<'EOF'
apiVersion: v1
kind: Namespace
metadata:
  name: factory
---
apiVersion: v1
kind: ServiceAccount
metadata:
  name: default
  namespace: factory
automountServiceAccountToken: false
EOF
```

Then the Secrets, from the files in the checkout's root. `create` only builds each one (`--dry-run=client`), and the
server-side apply makes or replaces it without copying a value into an annotation, so no value is printed; the same
lines replace a Secret after its file changed:

```bash
kubectl -n factory create secret generic factory-env --from-env-file=docker/.env --dry-run=client -o yaml | kubectl apply --server-side -f -
kubectl -n factory create secret generic factory-env-docker --from-env-file=.env.docker --dry-run=client -o yaml | kubectl apply --server-side -f -
kubectl -n factory create secret generic factory-env-docker-file --from-file=.env.docker=.env.docker --dry-run=client -o yaml | kubectl apply --server-side -f -
kubectl -n factory create secret generic factory-env-linear --from-env-file=.env.linear --dry-run=client -o yaml | kubectl apply --server-side -f -
```

To check a Secret, `kubectl -n factory describe secret factory-env` shows its keys and their sizes. Never `kubectl get
secret` with `-o yaml`, `-o json` or a `jsonpath` (k8s R9): the values would reach the terminal, and a Claude Code
session's transcript.

A secret manager (External Secrets, Sealed Secrets) can make them instead: it must give the same four Secrets, with the
same names, keys and values, in the release's namespace. The namespace and its `default` ServiceAccount are made as
above.

A pod reads a Secret only when it is recreated (k8s R9), so after a change restart what reads them; the workers need
no restart, since the next ones take the Secret and running ones keep theirs:

```bash
kubectl -n factory rollout restart deployment/api statefulset/orchestrator statefulset/linear statefulset/starter
```

A new `FACTORY_RABBITMQ_PASSWORD` or `FACTORY_POSTGRES_PASSWORD` takes effect in the broker or the database only on an
empty volume (k8s R9). So, with the new value in `docker/.env`, set it in the running broker and database first, then
make the Secrets, then restart, `rabbitmq` and `postgres` too, one right after the other (between the first step and
the restarts a new connection with the old password fails); `printf` is a shell builtin, so the Postgres password is
on no command line:

```bash
(. docker/.env; kubectl -n factory exec rabbitmq-0 -- rabbitmqctl change_password admin "$FACTORY_RABBITMQ_PASSWORD")
(. docker/.env; printf "ALTER USER factory PASSWORD '%s';\n" "$FACTORY_POSTGRES_PASSWORD" | kubectl -n factory exec -i postgres-0 -- psql -U factory -d factory -q -v ON_ERROR_STOP=1)
kubectl -n factory create secret generic factory-env --from-env-file=docker/.env --dry-run=client -o yaml | kubectl apply --server-side -f -
kubectl -n factory rollout restart statefulset/rabbitmq statefulset/postgres deployment/api statefulset/orchestrator statefulset/linear statefulset/starter
```

A new `FACTORY_API_TOKEN` needs only the last two; `srt` and the TUI read it from `docker/.env`.

On x500 ("The factory on x500", below), `stock2market/shibui-factory`'s `make secrets env=x500` makes the namespace
`factory`, its `default` ServiceAccount and the Secrets; its files and its rules are in that repo's README (k8s R9).
There it takes the place of the namespace's manifest and of every `create secret` line above, the one among a new
password's commands included. x500's `factory-env-docker` and `factory-env-docker-file` hold `.env.docker` with
`.env.x500`'s three variables in place of its `FACTORY_S3_BUCKET`, `AWS_ACCESS_KEY_ID` and `AWS_SECRET_ACCESS_KEY`
("Environment variables", above), and its Secrets were applied with a field manager of their own (`--field-manager`):
the `create secret` lines above fail on a conflict when they change a value, and otherwise leave in the Secret a key
that its file no longer holds. The other commands above stay, each with `--context microk8s`: `describe`, the two
`exec` lines that set a new password in the running broker and database, and `rollout restart`.

## The factory on x500

The factory runs on x500's microk8s cluster, in the namespace `factory`: one image, its entrypoints, its variables and
credentials from the env files on tp2, with x500's own S3 bucket and IAM user ([specs/k8s.md](specs/k8s.md)). A
deployment installs runtime's Helm chart, `charts/factory/`, with a values file, `helm upgrade --install -n
<namespace>` (k8s D35; `examples/values.yaml` is an example). x500's is the release `factory` of the chart in the
namespace `factory`, with the values file `values-x500.yaml`; those values and the deploy (`make apply env=x500`, its
pipeline) are the private GitLab project `stock2market/shibui-factory`'s (k8s D33):

- `rabbitmq` and `postgres`: StatefulSets on worker2 (D13), their data on 5 Gi claims; `api`: a Deployment;
  `orchestrator`, `linear` and `starter`: StatefulSets of one (D23). A worker is a Job the starter creates from the
  chart's template `charts/factory/templates/_worker-job.tpl`, at most 4 at once, spread over the nodes (R4, D17); its
  pod's name, `factory-worker-<8 hex>-<5 characters>`, is the record's `worker` (D11).
- The API on the tailnet, `https://factory-api.tail464dff.ts.net`, and Linear's webhook through Funnel,
  `https://factory-hooks.tail464dff.ts.net/hooks/linear`, both through the Tailscale operator (R7); nothing on the LAN
  (R8).
- Only the starter's pod mounts a ServiceAccount token (R2, D8).
- The workspace is `shibui-factory`'s, in the format `examples/values.yaml` documents: its files (`repos.toml`, the MCP
  catalog, the workspace's rules) are `values-x500.yaml`'s `workspace`, which the chart renders into its ConfigMap
  `factory-conf`, and its playbooks are the folders of its `conf/playbooks/`, one ConfigMap `factory-playbook-<name>`
  each, which its `make apply` applies before the install and `workspace.playbooks` names (k8s D33, D35). They are
  mounted below `/opt/factory/conf/`: each file at its own path, and each playbook as its folder. The image holds no
  workspace, so that directory holds only what is mounted, and the workspace's playbooks in `api` and `orchestrator`
  are exactly those the chart mounts (k8s D34).

### Rebuilding x500's factory from scratch

By hand, in k8s R14's order (k8s D21, D26); x500 starts on an empty record. A deploy needs the namespace, which only
step 2 makes, so every deploy of master's merges fails until then (k8s R14, D9). Until the last step's mention, nobody
writes in Linear's agent sessions (k8s R14, D21).

1. Before:
   1. The Tailscale operator: a component of gamble-infra, installed by Christian with Helm, with the tailnet's OAuth
      client and policy steps in its README (k8s R13, D20).
   2. x500's bucket and IAM user, `shibui-factory-x500` and `shibui-factory-worker-x500` (k8s D14): the settings and
      the policy of "The S3 bucket and the workers' identity" (above), the policy on that bucket only, as one inline
      policy `factory-s3`. Christian makes both by hand from the commands that made the development ones (the host
      keeps them in `local_state/AWS_SETUP.md`), and checks them as k8s I13 says.
   3. `.env.x500` at the checkout's root, ignored by git's `.env*`, mode 600, with exactly the three variables (the
      command refuses an existing file; a worktree Claude creates gets a copy through `.worktreeinclude`):

      ```bash
      (umask 077; set -o noclobber; cat > .env.x500) <<'EOF'
      FACTORY_S3_BUCKET=shibui-factory-x500
      AWS_ACCESS_KEY_ID=...
      AWS_SECRET_ACCESS_KEY=...
      EOF
      ```

   4. `FACTORY_POSTGRES_PASSWORD` and `FACTORY_API_TOKEN` in `docker/.env` ("Environment variables", above).
   5. The image of master's head in the registry (master's pipeline pushed it). No Secrets yet.
2. `shibui-factory`'s `make secrets env=x500` ("The Secrets", above): it makes the namespace `factory`, its `default`
   ServiceAccount and the Secrets, and starts nothing. The restarts its last line names don't apply yet: no pod runs.
3. A run of `shibui-factory`'s pipeline by hand ("Deploying"): it installs the release `factory` with master's head,
   and the pods start on their empty volumes, `linear` among them (k8s D16). The migrations make the tables (store
   R4), and the adapter records its first start (linear R37). The rollout finishes: `kubectl --context microk8s -n
   factory get pods` shows every pod ready; one that couldn't reach Postgres or the broker at its start has restarted
   meanwhile (k8s R3).
4. `FACTORY_API_URL=https://factory-api.tail464dff.ts.net srt tasks` on tp2 answers, with no task. Then the probe of the
   hook's name from outside the tailnet: an unsigned delivery (M4's `deliver.py`) to
   `https://factory-hooks.tail464dff.ts.net/hooks/linear`, repeated until it gets 401, so that the name answers with its
   certificate before any delivery of Linear's (k8s R14).
5. In Linear: check that the Factory app's webhook URL is k8s R7's,
   `https://factory-hooks.tail464dff.ts.net/hooks/linear`, and save it if it isn't. If saving gave it a new signing
   secret: into `.env.linear`, `shibui-factory`'s `make secrets env=x500`, `kubectl --context microk8s -n factory
   rollout restart statefulset/linear`. Then a mention on a test issue arrives as a prompt `came_by` `webhook` and starts a task on
   x500.

### Deploying

- **CI** (k8s D9, R5): every merge to master is deployed: its pipeline's `deploy-k8s` starts `shibui-factory`'s
  pipeline after `upload`, which deploys runtime's master head. A deploy that fails shows as a failed `deploy-k8s`, and
  so a failed pipeline (k8s R5, R11).
- **By hand**: a run of `shibui-factory`'s pipeline in GitLab deploys runtime's master head, or an older commit the
  run names (k8s D9).
- **Going back** to an earlier commit: a run by hand that names it, but never across a migration: past one, go forward
  with a new merge (k8s D9). A commit whose image x500's weekly cleanup removed is pushed again by retrying its
  pipeline's `build` and `upload` jobs (k8s R11).
- **What a deploy leaves** (k8s R11): an object a commit drops from the chart is deleted by the next deploy, unless it
  carries `helm.sh/resource-policy: keep`. A field the chart sets that was changed by hand goes back to the chart's
  value at the next deploy; a variable added by hand stays until it is removed by hand (`kubectl set env
  statefulset/<name> NAME-`).
- **A singleton crashing at its start** (`orchestrator`, `linear`, `starter`): deploy the fix, and k8s replaces its pod
  by itself (k8s R11, D23). One still unready when the deploy's rollout wait fails: `kubectl --context microk8s -n
  factory delete pod linear-0` (or `orchestrator-0`, `starter-0`), so that it starts again on the current template.
- **While jobs run**, deploy as usual (k8s R12). The starter reads the worker's template at its start (starter R12), and
  every deploy restarts it.
- **The API at a deploy** (k8s D28): the new pod starts beside the old one, so a deploy, or a `rollout restart
  deployment/api` ("The Secrets"), leaves no time without an API. An `srt` command that reaches the old pod as it
  stops ends with exit code 3 (clients R4): run it again; the Linear adapter tries again by itself (linear R8). A
  stream open on the old pod (`srt follow`, the TUI) opens again on the new one (api R20; clients R2, R6). A new API
  that never becomes ready leaves the old one serving and fails `deploy-k8s`: deploy the fix (k8s D28, R11).

### Operating

- `srt` and the TUI on tp2: `FACTORY_API_URL=https://factory-api.tail464dff.ts.net` (or `--api-url`), with the token
  from the checkout's `docker/.env` (clients D14). A transcript: `srt session pull --bucket
  shibui-factory-x500 <session id> <repo>`, with the host's profile (k8s D14).
- RabbitMQ's UI (k8s D19): `kubectl --context microk8s -n factory port-forward svc/rabbitmq
  15672:15672`, then `http://127.0.0.1:15672` (admin, the password in `docker/.env`).
- Logs: `kubectl --context microk8s -n factory logs statefulset/<name>` (`deployment/api` for the API). The starter's
  log holds the lines of the workers that starter launched (starter R5); a worker it took over at a restart, and every
  deploy restarts it, isn't followed (starter D6). A worker's log, taken over or not, can be read for an hour after it
  ends: `kubectl --context microk8s -n factory logs job/<name>`. Then k8s deletes its Job, and the pod and its log with
  it (starter D5), so `kubectl get jobs` lists finished workers for an hour. A worker the starter stopped (at its
  deadline, or not started, starter R7, R17) loses its log: the stop deletes its Job.
- Events (`kubectl --context microk8s -n factory get events`): x500's cluster keeps them for only a few minutes,
  so for a pod's events (its scheduling, the image pull and how long it took, a failed mount), read
  them while the pod starts. Afterwards the pod keeps only its creation and start times, `.metadata.creationTimestamp`
  and `.status.containerStatuses[0].state.running.startedAt`, and a worker's pod keeps them only until k8s deletes its
  Job, an hour after it ends, and the pod with it (starter D5).
- The suites' Postgres side (store I2, linear I1, k8s R15), by hand; CI runs it on every pipeline: `kubectl --context
  microk8s -n factory port-forward svc/postgres 5433:5432`, then the `FACTORY_TEST_DATABASE_URL` command of
  "Environment variables", which builds the URL from `docker/.env`; the suites refuse every database but
  `factory_test`.
- A backup, by hand, when Christian wants one (k8s R16, D4); a deploy doesn't wait for one:

  ```bash
  mkdir -p local_state/backups && kubectl --context microk8s -n factory exec postgres-0 -- pg_dump -U factory -d factory > local_state/backups/factory-$(date +%F).sql
  ```

### What a job reaches

What a job's pod reaches, what keeps it from the factory, and the risks accepted with it: k8s R17 (CI's runner: k8s
D25).

## Build

```bash
make build                  # docker build -t shibui-runtime ...
```

The Claude Code version is pinned by the build argument `CLAUDE_CODE_VERSION` (the build fails if `claude --version`
differs) and auto-update is off (`DISABLE_AUTOUPDATER=1`): a session resumes reliably only on the version that wrote it.
The build also copies the built-in playbooks (`playbooks/`) and the factory's workspace file `docker/workspace.md` to
`/opt/factory/`, and no workspace's files: a deployment mounts its own ("The factory on x500") (worker R23, D29). The
`shibui-runtime` package is installed system-wide with `uv pip install --system`, its dependencies at `uv.lock`'s
versions, the ones CI tested: the lock exported with `uv export --frozen --no-dev` and its hashes, then the package with
`--no-deps`, without a uv cache. The build reads no secret and clones no repo, and a job's `make init` downloads its
dependencies (worker D28).

## CI and releases

CI's `test` job (`make check`) runs with a `postgres:16` service, its login CI-only and written in `.gitlab-ci.yml`, so
the store's and the Linear record's suites run against Postgres on every pipeline ([specs/store.md](specs/store.md)
I2).

CI's `build` job (`make build`) builds the image on x500's Docker, the group runner, on every pipeline. Its RUN steps
use the runner host's network (`make build network=host`): the host reaches Launchpad's PPA, where the image's Ruby
comes from (worker D39), only over IPv6, and Docker's default bridge has only IPv4 (found Nov 30 2026). A branch builds
the image, to show it builds, and pushes nothing. A master pipeline's `upload` pushes `stock2market/runtime:<commit>`
to registry.matheplus.ninja, so that registry holds only merged commits, the ones x500 runs, and its `deploy-k8s`
starts `shibui-factory`'s pipeline, which deploys that tag to x500's cluster ("Deploying", [specs/k8s.md](specs/k8s.md)
D9, R5). That registry serves
pulls without credentials and is reachable only on the local LAN. The image holds no clone of a target repo and no
plugin (worker D26), but its images stay on that registry (Nov 6 2026). A release's tag pipeline pushes to ECR
`stock2market/runtime`: `upload-prod` the `:<commit>`, `release` the `:<version>` and `:latest`. ECR keeps the newest
10 images, like gamble's. The image goes nowhere else.

## Run

The factory runs on x500's cluster ("The factory on x500"). The starter runs one
worker per waiting job, a Job named `factory-worker-<8 hex>` (starter R4, R14). A worker takes one message and exits
with worker R22's code (0 on an empty queue).

```bash
docker run -it --rm --env-file .env.docker --entrypoint bash shibui-runtime   # a shell in the image
```

## Installed tooling

- Claude Code (native installer, ~/.local/bin/claude), the version of `CLAUDE_CODE_VERSION`, auto-update off
- Under `/opt/factory/` the built-in playbooks and the factory's workspace file `workspace.md`; no workspace's files
  (`/opt/factory/conf/` holds only what a deployment mounts)
- The shibui-runtime package (system-wide: the factory worker, the API, the orchestrator, the starter and `srt`)
- Python 3.12+ with pip, venv, dev headers
- uv (Astral)
- Node.js 22
- Ruby 3.4 with bundler and Ruby's headers, all in the package `ruby3.4` from `ppa:mubiinc/ruby`, its key pinned by
  fingerprint in the Dockerfile. No gems: each job's `make init` installs its repo's own (worker D39)
- kubectl, from the Kubernetes apt repository of v1.36, the cluster's minor version (k8s R5); the starter's k8s backend
  runs it with its pod's ServiceAccount (starter R12)
- helm, from its release tarball, its version (the CI builder image's) and SHA-256 pinned in the Dockerfile, for a
  job's `make check` in runtime
- tini, the first process of the long-running containers and the workers (`tini --`, k8s D18)
- ripgrep, jq, bc, git, curl, sudo, build-essential; gh from GitHub's apt repo (pinned over Ubuntu's), glab from
  GitLab's release `.deb`, its version and SHA-256 pinned in the Dockerfile (Ubuntu's 1.36.0 can't create an MR)
- ubuntu-standard meta package
