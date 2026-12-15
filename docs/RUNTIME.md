# The factory's image

The Docker image `shibui-runtime` runs every part of the software factory but the operator, which has an image of its
own, `shibui-runtime-operator` ([specs/operator.md](specs/operator.md) R21). Its entrypoint is the worker's, `python3
-m shibui_runtime.factory.worker` ([specs/worker.md](specs/worker.md)): one job spec per container, from its job file,
which the operator mounts (worker D42), then it exits. The workloads `api`, `linear` and `orchestrator` on a
deployment's cluster run the same image with their own entrypoints, and the workload `operator` runs its own
([specs/k8s.md](specs/k8s.md) R3; [specs/api.md](specs/api.md) R21, [specs/linear.md](specs/linear.md) R45,
[specs/orchestrator.md](specs/orchestrator.md) R23, [specs/operator.md](specs/operator.md) R1; "Run", below). How to
run it day to day: [OVERVIEW.md](OVERVIEW.md)'s "What you type".

## Environment variables

Stored in `.env.docker` (not committed). Every worker gets it as its environment, plus `AMQP_URL` and `AWS_REGION`,
and from the operator `FACTORY_JOB_FILE` (worker R1, R24); the API gets `FACTORY_S3_BUCKET`, and `AWS_ACCESS_KEY_ID`,
`AWS_SECRET_ACCESS_KEY` and `FACTORY_AWS_ROLE_ARN` when the file has them, to put a task's files and read the sessions
([specs/inputs.md](specs/inputs.md) R2, [specs/api.md](specs/api.md) R26); the orchestrator gets none of its variables
([specs/orchestrator.md](specs/orchestrator.md) D44), but the file mounted (it reads Claude Code's credential,
`CLAUDE_CODE_OAUTH_TOKEN` or `ANTHROPIC_API_KEY`, from it for the router, [specs/orchestrator.md](specs/orchestrator.md)
R40), and `srt replay` reads the checkout's copy on the host (or `FACTORY_ENV_FILE`'s) for the router's credential:

| Variable | Source | Purpose |
|---|---|---|
| `GITHUB_TOKEN` | GitHub PAT | A job: git, through its credential helper, which reads it from the environment, and `gh` for GitHub (worker R4, D32) |
| `GITLAB_TOKEN` | GitLab PAT | A job: git, through its credential helper, which reads it from the environment, and `glab` for GitLab (worker R4, D32) |
| `ANTHROPIC_API_KEY` | An API key from the Claude Console | Claude Code auth, the jobs' and the router's: this or `CLAUDE_CODE_OAUTH_TOKEN` |
| `CLAUDE_CODE_OAUTH_TOKEN` | `claude setup-token`, on a Claude subscription | Claude Code auth, the jobs' and the router's: this or `ANTHROPIC_API_KEY` |
| `AWS_ACCESS_KEY_ID`, `AWS_SECRET_ACCESS_KEY` | The keys of the deployment's IAM user for its workers: the user that holds the S3 policy, or a minimal one that can only assume the role; none on EKS | The worker's S3 access, and the API's for a task's files and the sessions ("The S3 bucket and the workers' identity", below) |
| `FACTORY_AWS_ROLE_ARN` | The ARN of the workers' role, with a minimal user's keys; optional | The role the worker and the API assume with the keys, and reach S3 with (worker D41) |
| `FACTORY_S3_BUCKET` | The deployment's bucket | The factory's bucket ("The S3 bucket and the workers' identity", below) |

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

A deployment's `.env.docker` may hold other credentials of its own, which reach every job too (worker D22); nothing in
this repo reads them. The worker keeps its own credentials (the AWS keys, `AMQP_URL`, the `FACTORY_*` variables) out of
the environment of a job's commands; that is no boundary, since a job's tool can read them from the worker's process
(worker D18, an accepted risk).

`docker/.env` (not committed, mode 600) holds four variables. The deployment makes the Secret `factory-env` from
them ("The Secrets", below), and each workload the table names takes its own by key ([specs/k8s.md](specs/k8s.md)
R9, R10); the worker gets none of them. They must stay out of `.env.docker`, which every job gets, and `.dockerignore`
keeps the file out of the build. Each is made with `openssl rand -hex 32`: a value that goes into a URL has to be
URL-safe, as hex is, and its 64 characters are above the token's 32 ([specs/api.md](specs/api.md) R24). On the host
the file may also hold the setting of `srt session pull`, which `srt` reads as it reads the token and no workload
reads ([specs/clients.md](specs/clients.md) R2, D14): `FACTORY_WORK_ROOT`, the directory that holds the host's
checkouts; add it by hand as a `NAME=value` line. The `create secret` line of "The Secrets" copies it into
`factory-env` as a key no pod reads; it isn't secret, and that is accepted. The pull downloads through the API with
the token and needs no AWS credentials ([specs/clients.md](specs/clients.md) D19).

| Variable | What it is | Who gets it |
|---|---|---|
| `FACTORY_RABBITMQ_PASSWORD` | The broker's admin password and Erlang cookie ([specs/contracts.md](specs/contracts.md) R5a) | `rabbitmq` and `api` |
| `FACTORY_POSTGRES_PASSWORD` | Postgres's password for the user `factory` ([specs/store.md](specs/store.md) R23) | `postgres`, and the `DATABASE_URL` of `api`, `linear` and `orchestrator` |
| `FACTORY_API_TOKEN` | The API's bearer token, which every client sends ([specs/api.md](specs/api.md) R24) | `api` and `linear`; `srt` and the TUI on the host read it from this file ([specs/clients.md](specs/clients.md) D14), so nothing exports it |
| `FACTORY_OPERATOR_TOKEN` | The token of the orchestrator's sync call, which the operator sends ([specs/orchestrator.md](specs/orchestrator.md) R43, [specs/k8s.md](specs/k8s.md) D40) | `operator` and `orchestrator` |

To make the file, when there is none: the command makes the four values first and writes nothing when one fails
(`set -e`, so a missing `openssl` leaves no file of empty values behind), and `noclobber` makes it refuse an existing
file, whose broker's password the broker's volume already holds:

```bash
(set -e; umask 077; r=$(openssl rand -hex 32); p=$(openssl rand -hex 32); t=$(openssl rand -hex 32); o=$(openssl rand -hex 32); set -o noclobber; printf 'FACTORY_RABBITMQ_PASSWORD=%s\nFACTORY_POSTGRES_PASSWORD=%s\nFACTORY_API_TOKEN=%s\nFACTORY_OPERATOR_TOKEN=%s\n' "$r" "$p" "$t" "$o" > docker/.env)
```

A deployment from before M7 has a file of three: this command adds `FACTORY_OPERATOR_TOKEN` alone to it. It refuses a
file that holds the key already, and writes nothing when `openssl` fails; the blank line it writes first keeps a last
line without a line break whole:

```bash
(set -e; test -f docker/.env || { echo 'there is no docker/.env' >&2; exit 1; }; if grep -q '^FACTORY_OPERATOR_TOKEN=' docker/.env; then echo 'docker/.env holds FACTORY_OPERATOR_TOKEN already' >&2; exit 1; fi; o=$(openssl rand -hex 32); printf '\nFACTORY_OPERATOR_TOKEN=%s\n' "$o" >> docker/.env)
```

No command here prints a value or reads one back to check it.

RabbitMQ keeps its queues on its claim ([specs/k8s.md](specs/k8s.md) R3, D13). So `admin` is the user of its first
start (`RABBITMQ_DEFAULT_USER` and `_PASS` apply only then). The workers' account `factory-worker` is the API's, which
makes it at its start ([specs/api.md](specs/api.md) R31, D28). So after RabbitMQ's volume is replaced, restart the API:

```bash
kubectl -n factory rollout restart deployment/api
```

Removing the volume loses only the messages in `factory.dead-letters`: the jobs waiting to start are `FactoryJob`s,
and a task's state is Postgres's ([specs/orchestrator.md](specs/orchestrator.md) "Not in scope").

## The S3 bucket and the workers' identity

Each deployment has its own bucket and an AWS identity for its workers, made outside this repo
([specs/worker.md](specs/worker.md) D17), which makes no IAM resource; the policies below are examples to adapt. They
have these settings and this policy:

- **The bucket,** its name including the environment, in eu-central-1, with:
  - all four Block Public Access settings on, and ACLs disabled (bucket owner enforced);
  - default encryption (SSE-S3);
  - a lifecycle rule that expires every object 90 days after it was written, and aborts incomplete multipart uploads
    after 7 days.
- **The workers' identity:** an IAM user, or a role, whose only policy allows `s3:ListBucket` on the bucket and
  `s3:GetObject` and `s3:PutObject` on its objects; nothing else, not even deleting, which the lifecycle rule does
  ([specs/worker.md](specs/worker.md) R28). The API uses it too, to put a task's files and read the sessions, with no
  identity of its own ([specs/inputs.md](specs/inputs.md) D3, [specs/api.md](specs/api.md) D21). The policy, with the
  bucket's name in place of `BUCKET`:

  ```json
  {
    "Version": "2012-10-17",
    "Statement": [
      {"Effect": "Allow", "Action": "s3:ListBucket", "Resource": "arn:aws:s3:::BUCKET"},
      {"Effect": "Allow", "Action": ["s3:GetObject", "s3:PutObject"], "Resource": "arn:aws:s3:::BUCKET/*"}
    ]
  }
  ```

The worker and the API take their AWS credentials from boto3's default chain, and with `FACTORY_AWS_ROLE_ARN` assume
that role with them ([specs/worker.md](specs/worker.md) D41). So a deployment reaches the bucket in one of three ways:

- **Plain keys:** an IAM user with the policy above; its access keys go into `.env.docker` as `AWS_ACCESS_KEY_ID` and
  `AWS_SECRET_ACCESS_KEY`.
- **A minimal key and a role:** the role holds the policy above, and an IAM user may do nothing but assume it. Its keys
  go into `.env.docker` as above, and the role's ARN as `FACTORY_AWS_ROLE_ARN`. The worker and the API assume the
  role on their first request to S3, as the session `factory`, for the
  role's default hour, and again before its credentials expire. The user's only policy, with the role's ARN in place
  of `ROLE_ARN`:

  ```json
  {
    "Version": "2012-10-17",
    "Statement": [{"Effect": "Allow", "Action": "sts:AssumeRole", "Resource": "ROLE_ARN"}]
  }
  ```

  and the role's trust policy, naming that user (`USER_ARN`):

  ```json
  {
    "Version": "2012-10-17",
    "Statement": [{"Effect": "Allow", "Principal": {"AWS": "USER_ARN"}, "Action": "sts:AssumeRole"}]
  }
  ```

- **EKS:** the role holds the policy above and reaches the pods of `api` (until M9's step 3) and, until M8b's step 2,
  the workers through the chart's ServiceAccount, from M8b's step 2 the workers' through theirs, `factory-worker`, and
  from M9's step 3 the API's through its own, `factory-api` ([specs/k8s.md](specs/k8s.md) D43); each carries the same
  `serviceAccount.annotations` (k8s D35, D42): `serviceAccount.enabled: true` in the deployment's values, the chart's
  own named `serviceAccount.name` (default `factory`) until M9's step 3, which removes it and that value (k8s D43), in
  the release's namespace (k8s D35). `.env.docker` holds no AWS key and no
  `FACTORY_AWS_ROLE_ARN`. Either:
  - IRSA: the role's ARN in `serviceAccount.annotations` as `eks.amazonaws.com/role-arn`, and the role's trust policy
    naming the cluster's OIDC provider (`OIDC_PROVIDER`, the cluster's issuer without `https://`, registered in IAM)
    and the ServiceAccount, `NAMESPACE` and `NAME` (the `sub` condition a list of every ServiceAccount above:
    `system:serviceaccount:NAMESPACE:NAME` until M9's step 3, `system:serviceaccount:NAMESPACE:factory-worker` from
    M8b's step 2, and `system:serviceaccount:NAMESPACE:factory-api` from M9's step 3, each added before its deploy):

    ```json
    {
      "Version": "2012-10-17",
      "Statement": [{
        "Effect": "Allow",
        "Principal": {"Federated": "arn:aws:iam::ACCOUNT:oidc-provider/OIDC_PROVIDER"},
        "Action": "sts:AssumeRoleWithWebIdentity",
        "Condition": {"StringEquals": {
          "OIDC_PROVIDER:aud": "sts.amazonaws.com",
          "OIDC_PROVIDER:sub": ["system:serviceaccount:NAMESPACE:NAME",
                                "system:serviceaccount:NAMESPACE:factory-worker",
                                "system:serviceaccount:NAMESPACE:factory-api"]
        }}
      }]
    }
    ```

  - or EKS Pod Identity: no annotation, the cluster's EKS Pod Identity Agent, an association of the role with the
    release's namespace and the ServiceAccount's name (`aws eks create-pod-identity-association --cluster-name CLUSTER
    --role-arn ROLE_ARN --namespace NAMESPACE --service-account NAME`, until M9's step 3, from M8b's step 2 a second
    one with `--service-account factory-worker`, and from M9's step 3 a third with `--service-account factory-api`,
    each made before its deploy), and the role's trust policy:

    ```json
    {
      "Version": "2012-10-17",
      "Statement": [{
        "Effect": "Allow",
        "Principal": {"Service": "pods.eks.amazonaws.com"},
        "Action": ["sts:AssumeRole", "sts:TagSession"]
      }]
    }
    ```

  The factory relies on EKS mounting its AWS token into a pod that mounts no ServiceAccount token
  (`automountServiceAccountToken: false`, k8s D8; from M8b a worker's pod mounts one into its sidecar alone, k8s D42,
  and from M9's step 3 the API's pod mounts its own, for the Kubernetes API, k8s D43): that token's audience,
  `sts.amazonaws.com` for IRSA and `pods.eks.amazonaws.com` for Pod Identity, isn't the Kubernetes API's. This is
  unverified on a live cluster as of Dec 3 2026. The trust policies follow AWS's EKS user guide as read on Dec 3 2026.

Leave a key's line out of `.env.docker` rather than set it empty: boto3 (botocore 1.43.123) takes an empty
`AWS_ACCESS_KEY_ID` as unset, but a key beside an empty `AWS_SECRET_ACCESS_KEY` stops the start of the worker (exit 3)
and of the API (`PartialCredentialsError`). A wrong or missing credential, or a role that can't be assumed, fails the
worker's bucket check (worker R2: it exits with 3 and takes no job), and the API's first put or read, answered 503
([specs/inputs.md](specs/inputs.md) R2).

## The Linear adapter's setup

The adapter is optional, and off by default: the chart renders the StatefulSet `linear` and its Services `linear` and
`linear-pods`, and lets `ingress.hooks` render the Ingress `factory-hooks`, only with `linear.enabled: true` in the
deployment's values ([specs/k8s.md](specs/k8s.md) D36). So set that first. Without it none of these four objects
exists, and there is no Linear app and no Secret `factory-env-linear`.

The service `linear` ([specs/linear.md](specs/linear.md)) is the only part of the factory with Linear's secrets. They
are in `.env.linear` (R46), not committed, mode 600, and outside the image (`.dockerignore` is an allowlist); never in
`.env.docker`, which every job gets:

| Variable | Purpose |
|---|---|
| `LINEAR_CLIENT_ID`, `LINEAR_CLIENT_SECRET` | The OAuth app's client credentials: a token by client credentials (R24, D11) |
| `LINEAR_WEBHOOK_SECRET` | The webhook's signing secret, as Linear shows it, `lin_wh_` included (R4) |
| `LINEAR_OWNER_ID` | The one user whose sessions count (D3, R13) |

The workload `linear` gets the file as the Secret `factory-env-linear` when its pod starts: after a change to the file,
make the Secrets, then restart ("The Secrets", below). Saving the app's webhook form can
give the webhook a new signing secret (linear R4): copy it into `LINEAR_WEBHOOK_SECRET`, make the Secrets
and restart `linear`, or every delivery gets 401. Linear doesn't retry a delivery refused with 401, so until then only
the sweep brings the prompts in, within `FACTORY_LINEAR_SWEEP_S` (linear R35). A worktree Claude creates gets a copy of
the file through `.worktreeinclude`.

The setup from scratch (R47):

1. The OAuth app, in Linear's API settings: a callback URL such as `http://localhost:8765/callback`, on which nothing
   needs to listen; not public; client credentials on; the "GitHub username" field empty.
2. Its webhook, set before the install: the deployment's public URL of `/hooks/linear` (step 4), Agent session events
   and Permission changes (D12). Its signing secret is shown only after saving: copy it then.
3. One install by a workspace admin: open the app's authorize URL with `actor=app`, `response_type=code` and
   `scope=read,write,app:assignable,app:mentionable`. Its code needn't be exchanged.
4. The Ingress `factory-hooks`, enabled by the chart's `ingress.hooks` ([specs/k8s.md](specs/k8s.md) R7), serves
   `/hooks/linear` at the deployment's own public URL. Only this path is public; `/health` isn't.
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
7. The team's key or keys, comma-separated, in the chart's `orchestrator.linearKeys`: with them, the orchestrator's MR
   guard refuses an MR whose text names another issue of those keys (orchestrator R36); without them, it refuses
   nothing (orchestrator D34).

After the setup, the webhook goes off with the Ingress `factory-hooks`, or with the `linear` service behind it when
that stops for longer than a restart, and back on with them: off before they go, and on only once the Ingress serves
`/hooks/linear` at its public URL (step 4) and the service runs. Linear retries a failed delivery three times over
about 7 hours and may disable a webhook whose deliveries keep failing; while it is off, Linear opens no agent session
for the app, and only a person turns it on again (linear R37).

## Adding a target repo

The repos a job can target are the tables of the workspace's `repos.toml` ([specs/worker.md](specs/worker.md) D29 to
D31), rendered from the deployment's values, its `workspace.repos`, and mounted at `/opt/factory/conf/repos.toml` (k8s
D34, D35); the worker, the API, the orchestrator and the Linear adapter read them through `REPO_URLS`. To add one:

1. In that repo: a `make init` target (one that installs nothing is fine; the worker runs it in every job's clone,
   worker R9); `local_state` and `.local` in its `.gitignore`; and a CLAUDE.md whose rules hold for a headless job and
   that names the checks a job runs, or says CI is the check.
2. In the deployment's values: its table in `workspace.repos`, its URL on github.com or gitlab.com, the hosts `FORGES`
   knows ([specs/playbooks.md](specs/playbooks.md) D32), and its `context` list, the other repos its jobs read beside
   it; a public repo gets none, so a job there has no private repo to copy from (worker D30, R33). Another repo's list
   may name it too. Its `mcp_servers` list, the servers of the MCP catalog every job there gets (below; worker D31,
   R34), or no key for none. `srt conf check --values` checks them ([specs/clients.md](specs/clients.md) R2), and the
   deployment's deploy takes them to its cluster.
3. The factory's tokens reach it: the GitHub token's repository list, or GitLab's group.
4. In Linear: a `repo:<name>` label in the team the app serves, outside any label group ("The Linear adapter's setup",
   step 6).

## The MCP catalog

A job gets the MCP servers its template's tool policy names and those of its repo's `mcp_servers` list in the
workspace's `repos.toml`, which the render adds to that policy, each with its allow rule `mcp__<name>`
([specs/worker.md](specs/worker.md) D31, R34; [specs/playbooks.md](specs/playbooks.md) D43). Every name comes from the
workspace's catalog `mcp-servers.json`, at `/opt/factory/conf/mcp-servers.json` in a worker's pod; a repo's own
`.mcp.json` is ignored (worker D15). The catalog's rules (worker D31):

- Remote HTTP servers only: no local commands (`npx`, `uvx`), which would run fetched code with the job's tokens.
- No server that needs an interactive login (such as Linear's) or acts outward (such as email).
- Adding a server is a change in the deployment's values: its entry in `workspace.mcpServers`, then the `mcp_servers`
  lists in `workspace.repos` of the repos whose jobs get it, checked with `srt conf check --values`, which checks every
  name against the catalog ([specs/clients.md](specs/clients.md) R2); `examples/values.yaml`'s `docs-search` is an
  example. Jobs get it once the deployment deploys, since each new worker pod reads `factory-conf`'s current content
  (k8s D34, D35).

## The Secrets

The chart reads three Secrets in the release's namespace, plus a fourth, `factory-env-linear`, with `linear.enabled`
([specs/k8s.md](specs/k8s.md) D36), and holds none of them, nor does this repo: the deployment
makes them, from its env files with the commands below or with a secret manager ([specs/k8s.md](specs/k8s.md) R9).
Their names are the chart's `secrets` values, which a deployment may change; their keys are fixed (k8s R10). The
defaults:

| Secret (its value) | Keys | Who reads it |
|---|---|---|
| `factory-env` (`secrets.env`) | `FACTORY_RABBITMQ_PASSWORD`, `FACTORY_POSTGRES_PASSWORD`, `FACTORY_API_TOKEN`, `FACTORY_OPERATOR_TOKEN`: `docker/.env`'s four | each workload its own keys ("Environment variables", above) |
| `factory-env-docker` (`secrets.envDocker`) | a key per variable of `.env.docker` | the workers, all of it; `api`, `FACTORY_S3_BUCKET`, and `AWS_ACCESS_KEY_ID`, `AWS_SECRET_ACCESS_KEY` and `FACTORY_AWS_ROLE_ARN` when it holds them |
| `factory-env-docker-file` (`secrets.envDockerFile`) | `.env.docker`, the whole file | `orchestrator`, mounted as its `FACTORY_ENV_FILE` |
| `factory-env-linear` (`secrets.envLinear`), only with `linear.enabled` | a key per variable of `.env.linear` | `linear`, all of it |

Write each value unquoted on a `NAME=value` line, so that `kubectl`, the factory's env-file reader
(`envfile.parse_env`) and a shell all read the same value: each file is UTF-8 and holds only such lines, blank lines
and whole-line comments, with no quote, `export`, `#` or `$`, no white space at either end of a value, and no line
break but `\n` (the reasons: k8s R9). Nothing checks this, and a line that breaks it can silently give a pod a
different value.

Before the first install, make the namespace and set its `default` ServiceAccount to mount no token (k8s D8); the
chart holds neither (k8s D35). The commands here use `factory`, an example namespace; a deployment puts its own in its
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
# only with linear.enabled
kubectl -n factory create secret generic factory-env-linear --from-env-file=.env.linear --dry-run=client -o yaml | kubectl apply --server-side -f -
```

To check a Secret, `kubectl -n factory describe secret factory-env` shows its keys and their sizes. Never `kubectl get
secret` with `-o yaml`, `-o json` or a `jsonpath` (k8s R9): the values would reach the terminal, and a Claude Code
session's transcript.

A secret manager (External Secrets, Sealed Secrets) can make them instead: it must give the same Secrets (three, or
four with `linear.enabled`), with the
same names, keys and values, in the release's namespace. The namespace and its `default` ServiceAccount are made as
above.

A pod reads a Secret only when it is recreated (k8s R9), so after a change restart what reads them; the workers need
no restart, since the next ones take the Secret and running ones keep theirs:

```bash
kubectl -n factory rollout restart deployment/api statefulset/orchestrator deployment/operator
```

With `linear.enabled` on, add `statefulset/linear` to this restart and to the one below (k8s R9).

A new `FACTORY_RABBITMQ_PASSWORD` or `FACTORY_POSTGRES_PASSWORD` takes effect in the broker or the database only on an
empty volume (k8s R9). So, with the new value in `docker/.env`, set it in the running broker and database first, then
make the Secrets, then restart, `rabbitmq` and `postgres` too, one right after the other (between the first step and
the restarts a new connection with the old password fails); `printf` is a shell builtin, so the Postgres password is
on no command line:

```bash
(. docker/.env; kubectl -n factory exec rabbitmq-0 -- rabbitmqctl change_password admin "$FACTORY_RABBITMQ_PASSWORD")
(. docker/.env; printf "ALTER USER factory PASSWORD '%s';\n" "$FACTORY_POSTGRES_PASSWORD" | kubectl -n factory exec -i postgres-0 -- psql -U factory -d factory -q -v ON_ERROR_STOP=1)
kubectl -n factory create secret generic factory-env --from-env-file=docker/.env --dry-run=client -o yaml | kubectl apply --server-side -f -
kubectl -n factory rollout restart statefulset/rabbitmq statefulset/postgres deployment/api statefulset/orchestrator deployment/operator
```

A new `FACTORY_API_TOKEN` or `FACTORY_OPERATOR_TOKEN` needs only the last two; `srt` and the TUI read the API's token
from `docker/.env`.

Before the deploy that brings the operator, which a deployment from before M7 hasn't run yet, `FACTORY_OPERATOR_TOKEN`
is in `docker/.env` ("Environment variables", above, adds it) and `factory-env` is made again with its line above. No
restart is needed then: that deploy starts the operator and replaces the orchestrator's pod, and both take the key
(k8s R11, D40). Without it neither of them starts.

## The definition of `FactoryJob`

The chart's `crds/` holds the definition of the operator's resource, `FactoryJob`
(`charts/factory/crds/factoryjobs.shibui-runtime.crichter.io-v1.yml`, generated from the operator's classes,
[specs/operator.md](specs/operator.md) R22). Helm installs it with a release's first install and never upgrades it
(operator D15, [specs/k8s.md](specs/k8s.md) D40). So a new or changed definition, and the first one for a release
installed before M7, is applied by hand before the deploy that needs it: the definition of the commit that deploy
runs. The definition is a cluster-wide object, so this needs rights on the whole cluster, not only on the release's
namespace. The command runs in a clone of runtime whose `origin` is the repository the deploy's commit comes from
(for CI's deploy, `christianrichter/shibui-runtime` on GitHub). It takes the file from that repository at `REF`,
fetched afresh, so the branch checked out in the clone and its uncommitted changes don't matter; the fetch changes no
checked-out file, sets `FETCH_HEAD` and, for a branch, updates its remote-tracking branch. It applies nothing when the
fetch fails or the file isn't there. `REF` is a full 40-character commit hash (a short one isn't fetched), a branch
such as `master`, or a pull request's head on GitHub, `pull/<number>/head`:

```bash
git fetch origin REF && \
  git show FETCH_HEAD:charts/factory/crds/factoryjobs.shibui-runtime.crichter.io-v1.yml | kubectl apply -f -
```

Where a merge to master triggers the deploy (CI's job `deploy` posts `ref=master`, k8s D37), each merge that changes
the definition gets its own apply, right before it:

1. The pull request that changes the definition is up to date with master and its checks are green: CI's job
    `operator` then shows that its file is the one the operator's classes generate (operator R22), and master holds
    the same file after the squash merge.
2. Its file is applied with `REF` `pull/<number>/head`.
3. It is merged. If its branch or master changes before that, the steps start again at 1: a pull request merged in
    between that changed the definition has replaced this one's in the cluster with its own.

A pull request closed unmerged after its apply leaves its definition in the cluster: master's file is applied again,
with `REF` `master`.

From M8b the chart's `crds/` also holds the definition of `JobResult`
(`charts/factory/crds/jobresults.shibui-runtime.crichter.io-v1.yml`, operator D24), applied the same way, with its
file's name in the command, before the deploy of M8b's step 1 ([specs/contracts.md](specs/contracts.md) D24), and
again before any deploy that changes it.

From M9 it also holds the definitions of `PlaybookRun` and `RunMessage`
(`charts/factory/crds/playbookruns.shibui-runtime.crichter.io-v1.yml` and
`charts/factory/crds/runmessages.shibui-runtime.crichter.io-v1.yml`, operator D27), each applied the same way, with
its file's name in the command, before the deploy of M9's step 1 ([specs/contracts.md](specs/contracts.md) D28,
[specs/k8s.md](specs/k8s.md) D45), and again before any deploy that changes it.

From M10 it also holds the definition of `Playbook` (`charts/factory/crds/playbooks.shibui-runtime.crichter.io-v1.yml`,
operator D32), applied the same way, with its file's name in the command, before the deploy of M10's step 1
([specs/contracts.md](specs/contracts.md) D31, [specs/k8s.md](specs/k8s.md) D48), and again before any deploy that
changes it.

## The operator

The operator ([specs/operator.md](specs/operator.md)) starts a worker for each `FactoryJob`, which it creates for each
job the orchestrator names in its answer to the run call ([specs/operator.md](specs/operator.md) D26,
[specs/orchestrator.md](specs/orchestrator.md) R53).

Before the deploy that brings the operator (k8s R11, D40):

- the definition of `FactoryJob` is applied, the one of the commit that deploy runs ("The definition of
  `FactoryJob`", above);
- `factory-env` holds `FACTORY_OPERATOR_TOKEN` ("The Secrets", above).

From M8b the operator starts only on a cluster whose authorization limits each token to its Role, RBAC: it refuses to
start when it may read the Secrets of its namespace, which its Role doesn't grant (operator D25, R2a), since each
worker's pod then holds a token in its sidecar (k8s D42). Where RBAC is off, turn it on before the deploy of M8b's
step 1 (on microk8s `microk8s enable rbac`), and check that the cluster's own parts still work: each kubelet, add-on
and controller then needs rights of its own, which differ per cluster.

After it, the operator's pod is ready:

```bash
kubectl -n factory rollout status deployment/operator
```

Once, after the deploy of M7's cleanup, which removes the starter and the jobs queue: delete the queue
`factory.jobs.default`, which nothing uses any more. `--if-empty` deletes it only if it is empty (checked on the
deployment's RabbitMQ 4):

```bash
kubectl -n factory exec rabbitmq-0 -- rabbitmqctl delete_queue factory.jobs.default --if-empty
```

and remove `orchestrator.jobDelivery` and `starter` from the deployment's values, which the chart no longer reads.

Once, after the deploy of M8's cleanup, which removes the workers' results (`started`, heartbeats, `finished` and
`failed`; [specs/contracts.md](specs/contracts.md) D20): delete the queue `factory.results` and the exchange
`factory.results-in`, which nothing uses any more. The chart's tag `rabbitmq:4-management` floats; on Dec 9 2026 it
was RabbitMQ 4.4.0, with `rabbitmqctl` and `rabbitmqadmin` 2.35.0, the CLI on the HTTP API, and no curl or wget; the
pod's environment has `RABBITMQ_DEFAULT_USER` and `RABBITMQ_DEFAULT_PASS`. The queue, deleted only if it is empty:

```bash
kubectl -n factory exec rabbitmq-0 -- rabbitmqctl delete_queue factory.results --if-empty
```

The exchange, its login read from the pod's environment so that no password is on a command line:

```bash
kubectl -n factory exec rabbitmq-0 -- sh -c 'RABBITMQADMIN_USERNAME="$RABBITMQ_DEFAULT_USER" RABBITMQADMIN_PASSWORD="$RABBITMQ_DEFAULT_PASS" rabbitmqadmin --non-interactive delete exchange --name factory.results-in'
```

When `--if-empty` refuses, look at the queue first:

```bash
kubectl -n factory exec rabbitmq-0 -- rabbitmqctl list_queues name messages consumers
```

What is left are results from workers of the image before the cleanup, which nothing consumes. Then delete the queue
with the same `delete_queue` command without `--if-empty`:

```bash
kubectl -n factory exec rabbitmq-0 -- rabbitmqctl delete_queue factory.results
```

After the deploy of M8b's cleanup ([specs/contracts.md](specs/contracts.md) D24), the orchestrator uses no AWS
identity: on EKS, IRSA's trust policy may drop `factory-orchestrator`, and Pod Identity's association with it may be
deleted (above, "The S3 bucket and the workers' identity"). Its mounted `.env.docker` still holds the workers' AWS
keys where they use keys (orchestrator D44).

## Runs and messages

From M9 a task is a `PlaybookRun` and each reply, approval or cancel a `RunMessage` (DESIGN.md "Runs and messages"),
deployed in six steps ([specs/contracts.md](specs/contracts.md) D28). Before the deploy of its step 1, both
definitions are applied ("The definition of `FactoryJob`", above).

Every new task is a `PlaybookRun`, and a reply, an approval or a cancel a `RunMessage`; a task from before M9 has no
run and takes no input (the API answers 409, [specs/api.md](specs/api.md) R28). The tasks on the cluster, and the
input each run took:

```bash
kubectl -n factory get pbr
kubectl -n factory get rmsg
```

A task by hand: a `PlaybookRun` whose name is a new UUID (`uuidgen`, lower case) is the task, and its ID
([specs/operator.md](specs/operator.md) R23); a `RunMessage` whose `spec.run` names the run, of `type` `reply`,
`approval` or `cancel`, is a reply, an approval or a cancel (operator R24). Neither can be changed once created.

Before M9's cleanup is merged, and again after its deploy, no task without a run is `running` or `waiting` and no
job of one is `queued` or `running` ([specs/contracts.md](specs/contracts.md) D28): both queries print no row (a task
with a run has its `run_uid`, which exists from M9's step 2), and `factory.commands` is empty:

```bash
kubectl -n factory exec postgres-0 -- psql -U factory -d factory -c "SELECT id, state FROM tasks WHERE run_uid IS NULL AND state IN ('running', 'waiting')"
kubectl -n factory exec postgres-0 -- psql -U factory -d factory -c "SELECT j.task_id, j.id, j.state FROM jobs j JOIN tasks t ON t.id = j.task_id WHERE t.run_uid IS NULL AND j.state IN ('queued', 'running')"
kubectl -n factory exec rabbitmq-0 -- rabbitmqctl list_queues name messages consumers
```

Don't reply to a task from before M9 between the cleanup's merge and the end of its deploy: the old API still takes
the reply, and its task's next job may never start. A `FactoryJob` of a task without a run that still runs after the
deploy is stopped by deleting it (`kubectl -n factory delete fj NAME`).

Once, after the deploy of M9's cleanup: delete the queue `factory.commands`, which nothing uses any more, and remove
`api.runs` from the deployment's values, which the chart no longer reads:

```bash
kubectl -n factory exec rabbitmq-0 -- rabbitmqctl delete_queue factory.commands --if-empty
```

From then on the orchestrator's pod holds no ServiceAccount token and no broker password, and a task from before M9
takes no reply, approval or cancel (the API answers 409; [specs/api.md](specs/api.md) R28).

## A workspace's playbooks

From M10 a workspace's own playbook is a `Playbook` in the release's namespace, named like the playbook, whose
`spec.files` holds its folder's files (DESIGN.md "Playbooks"; [specs/operator.md](specs/operator.md) R32), deployed in
five steps ([specs/contracts.md](specs/contracts.md) D31). Before the deploy of its step 1, its definition is applied
("The definition of `FactoryJob`", above). `srt playbook render` prints a folder as one
([specs/clients.md](specs/clients.md) R14), and `srt conf check` checks the folders first. Apply it server-side: a
client-side apply copies the whole object into an annotation, and an object's annotations may hold 256 KiB in all, as
far as I know Kubernetes' validation (not checked on a cluster), while the largest playbook folder is 76 KB (Dec 15
2026).

```bash
srt conf check --values values.yaml conf/
srt playbook render conf/playbooks/summarize | kubectl -n factory apply --server-side -f -
kubectl -n factory get pb
```

The operator sends it to the orchestrator, which checks it, records its version and uses it from the next decision, with
no pod restarted. `Ready` true with its `version` once checked; `Ready` false with the check's text in its message when
it fails, and the version before it, if any, stays in use. A `Playbook` named like a built-in playbook is `Ready` false.
Deleted, it is refused for new tasks, and a task on it waits at its next decision; until M10's cleanup, a mounted folder
of its name takes its place back instead.

A new image that brings a built-in playbook of a recorded `Playbook`'s name stops the orchestrator's start, its error
naming both ([specs/orchestrator.md](specs/orchestrator.md) R62). Before deploying such an image, take the name out of
use, in this order. Until M10's cleanup, first take its folder out of `workspace.playbooks` and the conf directory, in
a deploy of the image in use, as before M10: a mounted folder of a built-in's name stops the start of the orchestrator
and the API ([specs/playbooks.md](specs/playbooks.md) R5), and a deleted `Playbook` would give its folder its place
back ([specs/orchestrator.md](specs/orchestrator.md) D54). Then delete or rename the `Playbook`, so that the name is
refused for new tasks ([specs/orchestrator.md](specs/orchestrator.md) R48). Then cancel its tasks that shouldn't go on
with the built-in playbook: one with a job queued or running, and one that waits or has ended, which a reply makes run
again ([specs/orchestrator.md](specs/orchestrator.md) R8), would decide with the built-in once the new image runs. If
the orchestrator already stops at it: deploy the image before it again, do the same (the `Playbook`'s delete waits for
a running orchestrator, [specs/operator.md](specs/operator.md) R36), then deploy the new image again.

Who may create or change a `Playbook` programs the factory's jobs: their prompts, their tools and, through a template's
`tools.credentials`, the forge tokens; give that right as you would the chart's values ([specs/k8s.md](specs/k8s.md)
D47). The chart grants it only to the operator.

Until M10's cleanup a deployment's playbooks may still be ConfigMaps mounted through `workspace.playbooks`
([specs/k8s.md](specs/k8s.md) D35), and a `Playbook` of a folder's name takes that folder's place. Until then a new
workspace playbook also needs its ConfigMap and its name in `workspace.playbooks`: `srt conf check --values` asks every
folder to be named there, and the chart mounts every name ([specs/clients.md](specs/clients.md) R2,
[specs/k8s.md](specs/k8s.md) D35). The switch: apply each of `workspace.playbooks` as a `Playbook` from the folder its
ConfigMap was made from, and check that it is `Ready` with its folder's version
([specs/playbooks.md](specs/playbooks.md) R6): the two lines below print the same version, the first the `Playbook`'s,
the second the folder's, from the playbooks' loader.

```bash
kubectl -n factory get pb summarize -o jsonpath='{.status.version}{"\n"}'
uv run python -c 'import sys, pathlib; from shibui_runtime.factory.playbooks.load import version_of; print(version_of(pathlib.Path(sys.argv[1])))' conf/playbooks/summarize
```

Before M10's cleanup is merged, every name in the deployment's `workspace.playbooks` has a `Playbook` `Ready` with its
folder's version, checked so ([specs/contracts.md](specs/contracts.md) D31). Once, after the deploy of the cleanup:
remove `workspace.playbooks` and `workspace.playbooksChecksum` from the deployment's values (the chart no longer reads
them) and delete the playbooks' ConfigMaps:

```bash
kubectl -n factory delete configmap factory-playbook-<name>
```

## Build

```bash
make build                  # docker build -t shibui-runtime ...
```

The Claude Code version is pinned by the build argument `CLAUDE_CODE_VERSION` (the build fails if `claude --version`
differs) and auto-update is off (`DISABLE_AUTOUPDATER=1`): a session resumes reliably only on the version that wrote it.
The build also copies the built-in playbooks (`playbooks/`) and the factory's workspace file `docker/workspace.md` to
`/opt/factory/`, and no workspace's files: a deployment mounts its own through the chart `charts/factory/`
([specs/k8s.md](specs/k8s.md) D35; worker R23, D29), and from M10 applies its playbooks as `Playbook`s ("A
workspace's playbooks", above). The
`shibui-runtime` package is installed system-wide with `uv pip install --system`, its dependencies at `uv.lock`'s
versions, the ones CI tested: the lock exported with `uv export --frozen --no-dev` and its hashes, then the package with
`--no-deps`, without a uv cache. The build reads no secret and clones no repo, and a job's `make init` downloads its
dependencies (worker D28).

## CI and releases

CI is the GitHub Actions workflow `.github/workflows/ci.yml` ([specs/k8s.md](specs/k8s.md) D37, R5). A push to master
and every pull request run its job `test`, `make check` with a `postgres:16` service, its login CI-only and written in
the workflow, so the store's and the Linear record's suites run against Postgres on every run
([specs/store.md](specs/store.md) I2); helm and uv come from their release tarballs, at the Dockerfile's versions, each
checked against its SHA-256. Beside it the job `operator` runs `make operator-check`, the operator's Gradle checks,
with the JDK from Temurin's release tarball at the Dockerfile's version, checked against its SHA-256. After both, the
job `build` builds the two images, the runtime's (`make build`) and the operator's (`make operator-build`, from
`operator/Dockerfile`), to show they build.

Only a push to master in `christianrichter/shibui-runtime` publishes, after these jobs succeeded, in this order:

- the image, `ghcr.io/christianrichter/shibui-runtime:<commit>` (`make upload`), its tag the Makefile's
  `COMMIT_HASH`, so the registry holds only merged commits, with no `latest` and no release tags;
- the operator's image, `ghcr.io/christianrichter/shibui-runtime-operator:<commit>` (`make operator-upload`), under
  the same tag;
- the chart, `oci://ghcr.io/christianrichter/charts/shibui-runtime`, once per `version` of `charts/factory/Chart.yaml`:
  the workflow asks the registry for that version, and only its "not found" publishes it, packaged with the commit's
  tag as its `appVersion`, which the chart runs by default. A published version is never overwritten, so a published
  chart keeps running the image of the commit that published it unless the values set `image.tag`. To publish the
  next one, raise `version` in `Chart.yaml` by hand; the merge's run publishes it;
- the deploy: the job `deploy` posts to the pipeline trigger URL in the repository secret `DEPLOY_TRIGGER_URL`, with
  the token in `DEPLOY_TRIGGER_TOKEN` and `ref=master`, and doesn't wait for it; without either secret it skips its
  step.

A pull request's run, a fork's included, only checks and builds; a push to another branch, or a tag, runs nothing. The
images go nowhere but ghcr.io.

The docs site, `https://shibui-runtime.crichter.io/`, has a workflow of its own, `.github/workflows/docs.yml`
([specs/k8s.md](specs/k8s.md) D38), so that a failed site build never holds up `ci.yml`. Only a push to master runs it:
its job `build` installs uv as `test` does, runs `make docs` and uploads `site/`, then its job `publish` deploys it to
GitHub Pages, only in `christianrichter/shibui-runtime`, so a fork's run only builds. Pull requests don't build the
site. Made by hand, before its first run:

- the DNS record `shibui-runtime.crichter.io CNAME christianrichter.github.io`;
- the domain's verification in the account's GitHub Pages settings, with the TXT record GitHub names;
- the repository's Pages settings: the source "GitHub Actions", the custom domain `shibui-runtime.crichter.io`, and
  "Enforce HTTPS" once GitHub has issued the certificate;
- the repository's homepage field, the site's address.

`make build` runs its RUN steps on Docker's default bridge. A host whose bridge can't reach Launchpad's PPA, where the
image's Ruby comes from (worker D39), builds with the host's network, `make build network=host`: one host reached the
PPA only over IPv6, and Docker's default bridge has only IPv4 (found Nov 30 2026). `make upload` pushes
`<registry>/<scope>/<name>:<commit>`, by default the published image, after `make build`, with the caller's login; a
command line sets `registry`, `scope` and `name` for another registry. `make operator-build` and
`make operator-upload` do the same for the operator's image, `<registry>/<scope>/shibui-runtime-operator:<commit>`.

## Run

A deployment installs runtime's published Helm chart, `oci://ghcr.io/christianrichter/charts/shibui-runtime`, or the
chart of a clone, `charts/factory/`, with a values file, `helm upgrade --install -n <namespace>`
([specs/k8s.md](specs/k8s.md) D35, D37; `examples/values.yaml` is an example). The operator runs a worker for each
`FactoryJob`, a Job named `factory-worker-<job id>-a<attempt>-<restarts>` (operator R9; "The operator", above). A
worker reads its job file and exits with worker R22's code.

```bash
docker run -it --rm --env-file .env.docker --entrypoint bash shibui-runtime   # a shell in the image
```

## Installed tooling

- Claude Code (native installer, ~/.local/bin/claude), the version of `CLAUDE_CODE_VERSION`, auto-update off
- Under `/opt/factory/` the built-in playbooks and the factory's workspace file `workspace.md`; no workspace's files
  (`/opt/factory/conf/` holds only what a deployment mounts)
- The shibui-runtime package (system-wide: the factory worker, the API, the orchestrator and `srt`)
- Python 3.12+ with pip, venv, dev headers
- uv (Astral)
- Node.js 22
- Ruby 3.4 with bundler and Ruby's headers, all in the package `ruby3.4` from `ppa:mubiinc/ruby`, its key pinned by
  fingerprint in the Dockerfile. No gems: each job's `make init` installs its repo's own (worker D39)
- helm, from its release tarball, its version and SHA-256 pinned in the Dockerfile, the same as the workflow's, for a
  job's `make check` in runtime
- A JDK 25 (Eclipse Temurin), from its release tarball, its version and SHA-256 pinned in the Dockerfile, the same as
  the workflow's job `operator`, at `/opt/java/openjdk` with `JAVA_HOME` set, for jobs that build and test the
  operator; no Gradle: the operator's wrapper downloads it (worker D44)
- tini, the first process of the long-running containers and the workers (`tini --`, k8s D18)
- ripgrep, jq, bc, git, curl, sudo, build-essential; gh from GitHub's apt repo (pinned over Ubuntu's), glab from
  GitLab's release `.deb`, its version and SHA-256 pinned in the Dockerfile (Ubuntu's 1.36.0 can't create an MR)
- ubuntu-standard meta package
