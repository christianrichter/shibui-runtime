# The factory's image

The Docker image `shibui-runtime` runs every part of the software factory but the operator, which has an image of its
own, `shibui-runtime-operator` ([specs/operator.md](specs/operator.md) R21). Its entrypoint is the worker's, `python3
-m shibui_runtime.factory.worker` ([specs/worker.md](specs/worker.md)): one job spec per container, from its job file,
which the operator mounts (worker D42), then it exits. The workloads `api`, `linear` and `orchestrator` on a
deployment's cluster run the same image with their own entrypoints, and the workload `operator` runs its own
([specs/k8s.md](specs/k8s.md) R3; [specs/api.md](specs/api.md) R21, [specs/linear.md](specs/linear.md) R45,
[specs/orchestrator.md](specs/orchestrator.md) R23, [specs/operator.md](specs/operator.md) R1; "Run", below). How to
run it day to day: [OVERVIEW.md](OVERVIEW.md)'s "What you type". The steps for a deployment older than the chart
0.10.0, its upgrades and the ways back, are in this file at commit `79c032b`; those for one whose workspace is still in
its values' `workspace`, which the chart reads up to 0.14.0, at commit `93ae709` ("A deployment's workspaces").

## Environment variables

Stored in `.env.docker` (not committed). Every worker gets it as its environment, plus `AWS_REGION`, and from the
operator `FACTORY_JOB_FILE` (worker R1, R24); the API gets `FACTORY_S3_BUCKET`, and `AWS_ACCESS_KEY_ID`,
`AWS_SECRET_ACCESS_KEY` and `FACTORY_AWS_ROLE_ARN` when the file has them, to put a task's files and read the sessions
([specs/inputs.md](specs/inputs.md) R2, [specs/api.md](specs/api.md) R26); the orchestrator gets none of its variables
([specs/orchestrator.md](specs/orchestrator.md) D44), but the file mounted (it reads Claude Code's credential,
`CLAUDE_CODE_OAUTH_TOKEN` or `ANTHROPIC_API_KEY`, from it for the router, [specs/orchestrator.md](specs/orchestrator.md)
R40), and `srt replay` reads the checkout's copy on the host (or `FACTORY_ENV_FILE`'s) for the router's credential:

| Variable | Source | Purpose |
|---|---|---|
| `GITHUB_TOKEN` | A GitHub PAT; a classic one needs the scopes `repo`, and `workflow` for a job that changes a file under `.github/workflows/`: GitHub refuses that push without it | A job: git, through its credential helper, which reads it from the environment, and `gh` for GitHub (worker R4, D32) |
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

A deployment's `.env.docker` may hold other credentials of its own, which nothing in this repo reads; they reach every
job with credentials too, while a job without credentials lacks every variable whose name ends in `_TOKEN`, `_KEY`,
`_SECRET` or `_PASSWORD` (worker D22, R32). The worker keeps its own credentials (the AWS keys and the `FACTORY_*`
variables) out of the environment of a job's commands; that is no boundary, since a job's tool can read them from the
worker's process (worker D18, an accepted risk).

`docker/.env` (not committed, mode 600) holds three variables. The deployment makes the Secret `factory-env` from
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
| `FACTORY_POSTGRES_PASSWORD` | Postgres's password for the user `factory` ([specs/store.md](specs/store.md) R23) | `postgres`, and the `DATABASE_URL` of `api`, `linear` and `orchestrator` |
| `FACTORY_API_TOKEN` | The API's bearer token, which every client sends ([specs/api.md](specs/api.md) R24) | `api` and `linear`; `srt` on the host reads it from this file ([specs/clients.md](specs/clients.md) D14), so nothing exports it |
| `FACTORY_OPERATOR_TOKEN` | The token of the orchestrator's sync call, which the operator sends ([specs/orchestrator.md](specs/orchestrator.md) R43, [specs/k8s.md](specs/k8s.md) D40) | `operator` and `orchestrator` |

To make the file, when there is none: the command makes the three values first and writes nothing when one fails
(`set -e`, so a missing `openssl` leaves no file of empty values behind), and `noclobber` makes it refuse an existing
file, whose Postgres password the database's volume already holds:

```bash
(set -e; umask 077; p=$(openssl rand -hex 32); t=$(openssl rand -hex 32); o=$(openssl rand -hex 32); set -o noclobber; printf 'FACTORY_POSTGRES_PASSWORD=%s\nFACTORY_API_TOKEN=%s\nFACTORY_OPERATOR_TOKEN=%s\n' "$p" "$t" "$o" > docker/.env)
```

No command here prints a value or reads one back to check it.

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

- **EKS:** the role holds the policy above and reaches the workers' pods through their ServiceAccount,
  `factory-worker`, and the API's through its own, `factory-api` ([specs/k8s.md](specs/k8s.md) D42, D43), both in the
  release's namespace; each carries the same `serviceAccount.annotations` from the deployment's values whenever they
  hold any (k8s D35). `.env.docker` holds no AWS key and no `FACTORY_AWS_ROLE_ARN`. Either:
  - IRSA: the role's ARN in `serviceAccount.annotations` as `eks.amazonaws.com/role-arn`, and the role's trust policy
    naming the cluster's OIDC provider (`OIDC_PROVIDER`, the cluster's issuer without `https://`, registered in IAM)
    and both ServiceAccounts in the release's namespace, `NAMESPACE` (the `sub` condition a list of the two):

    ```json
    {
      "Version": "2012-10-17",
      "Statement": [{
        "Effect": "Allow",
        "Principal": {"Federated": "arn:aws:iam::ACCOUNT:oidc-provider/OIDC_PROVIDER"},
        "Action": "sts:AssumeRoleWithWebIdentity",
        "Condition": {"StringEquals": {
          "OIDC_PROVIDER:aud": "sts.amazonaws.com",
          "OIDC_PROVIDER:sub": ["system:serviceaccount:NAMESPACE:factory-worker",
                                "system:serviceaccount:NAMESPACE:factory-api"]
        }}
      }]
    }
    ```

  - or EKS Pod Identity: no annotation, the cluster's EKS Pod Identity Agent, an association of the role with the
    release's namespace and each ServiceAccount's name (`aws eks create-pod-identity-association --cluster-name CLUSTER
    --role-arn ROLE_ARN --namespace NAMESPACE --service-account factory-worker`, and a second one with
    `--service-account factory-api`), and the role's trust policy:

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
  (`automountServiceAccountToken: false`, k8s D8; a worker's pod mounts one into its sidecar alone, k8s D42, and the
  API's pod mounts its own, for the Kubernetes API, k8s D43): that token's audience,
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

6. Any `repo:<name>` labels in Linear, `<name>` one of the repos the API's `GET /repos` lists (linear D33): an issue
   with exactly one starts its task in that repo; without one, the chat asks which (R22). Each is a label of its own
   named `repo:<name>`, not a label `runtime` in a group `repo`: Linear gives that label by its own name, `runtime`,
   which names no repo (`LinearIssue` in `linear/client.py`, linear R22).
7. Any `playbook:<name>` labels, such as `playbook:small-change`, `<name>` a playbook the deployment has: an issue
   with one starts each of its tasks in that playbook, and one without in `software-change`; with two, nothing starts.
   Each is a label of its own, outside any label group, as a repo label is (linear R22a).
8. The team's key or keys, comma-separated, in the chart's `orchestrator.linearKeys`: with them, the orchestrator's MR
   guard refuses an MR whose text names another issue of those keys (orchestrator R36); without them, it refuses
   nothing (orchestrator D34).

After the setup, the webhook goes off with the Ingress `factory-hooks`, or with the `linear` service behind it when
that stops for longer than a restart, and back on with them: off before they go, and on only once the Ingress serves
`/hooks/linear` at its public URL (step 4) and the service runs. Linear retries a failed delivery three times over
about 7 hours and may disable a webhook whose deliveries keep failing; while it is off, Linear opens no agent session
for the app, and only a person turns it on again (linear R37).

## Adding a target repo

The repos a job can target are the targets of the deployment's `Workspace`s, its `spec.repos`, each repo a target of
one workspace at most ("A deployment's workspaces", below; [specs/worker.md](specs/worker.md) D30, D31, D54). To add
one:

1. In that repo: a `make init` target (one that installs nothing is fine; the worker runs it in every job's clone,
   worker R9); `local_state` and `.local` in its `.gitignore`; and a CLAUDE.md whose rules hold for a headless job and
   that names the checks a job runs, or says CI is the check.
2. In its workspace's file: its entry in `spec.repos`, its `url` an `https://` URL on github.com or gitlab.com, the
   hosts `FORGES` knows ([specs/playbooks.md](specs/playbooks.md) D32), with no user name or password in it, and its
   `context` list, the other repos its jobs read beside it, each a target of the same workspace or one of its
   `contextRepos`; a public repo gets none, so a job there has no private repo to copy from (worker D30, R33). Another
   repo's list may name it too. Its `mcpServers` list, the servers of the workspace's catalog every job there gets
   (below; worker D31, R34), or no key for none. `srt conf check` checks the file
   ([specs/clients.md](specs/clients.md) R2), and the orchestrator checks it again once it is applied: `kubectl get
   ws` shows it `Ready`, and the next task can use the repo, with no deploy.
3. The factory's tokens reach it: the GitHub token's repository list, or GitLab's group.
4. In Linear: a `repo:<name>` label in the team the app serves, outside any label group ("The Linear adapter's setup",
   step 6).

## The MCP catalog

A job gets the MCP servers its template's tool policy names and those of its repo's `mcpServers` list in its
workspace, which the render adds to that policy, each with its allow rule `mcp__<name>`
([specs/worker.md](specs/worker.md) D31, R34; [specs/playbooks.md](specs/playbooks.md) D43). Every name comes from the
workspace's catalog, its `spec.mcpServers`, whose entries the job's spec carries
([specs/contracts.md](specs/contracts.md) R25); a repo's own `.mcp.json` is ignored (worker D15). The catalog's rules
(worker D31):

- Remote HTTP servers only: no local commands (`npx`, `uvx`), which would run fetched code with the job's tokens.
- No server that needs an interactive login (such as Linear's) or acts outward (such as email).
- No secret in an entry: the workspace stands in Postgres and in every `FactoryJob`. A server that needs one, a token
  in a header, names it as a variable of the workers' environment, which Claude Code fills in from it:
  `"Authorization": "Bearer ${DOCS_SEARCH_TOKEN}"`, with `DOCS_SEARCH_TOKEN` a line of `.env.docker`, so a key of
  `factory-env-docker`, which every worker gets ("The Secrets", below). Give it a name that ends in `_TOKEN`, `_KEY`,
  `_SECRET` or `_PASSWORD`, so that its value, of at least 8 characters, is masked in the job's artifacts and log
  (worker R19), and none of these: a name starting with `AWS_` or `FACTORY_`, which the worker keeps from Claude Code;
  `ANTHROPIC_API_KEY` or `CLAUDE_CODE_OAUTH_TOKEN`, Claude Code's own credential, which no server gets; `GITHUB_TOKEN`
  or `GITLAB_TOKEN`, the forge's tokens (worker D18, D31). A variable that isn't set is sent as the text
  `${DOCS_SEARCH_TOKEN}`: the server refuses it, and the job runs without that server's tools (Claude Code 2.1.353, Dec
  20 2026). Every job with credentials can read the variable, as it can `.env.docker`'s other secrets; a job without
  credentials lacks every such variable, not only `GITHUB_TOKEN` and `GITLAB_TOKEN`, so its server refuses it (worker
  D22, R32, D31).
- Adding a server is a change to the workspace: its entry in `spec.mcpServers`, then the `mcpServers` lists of the
  repos whose jobs get it, checked with `srt conf check`, which checks every name against the catalog
  ([specs/clients.md](specs/clients.md) R2); `examples/workspaces/example.yaml`'s `docs-search` is an example. Jobs get
  it from the next job of each task on, once the `Workspace` is `Ready` with the new version.

## The Secrets

The chart reads three Secrets in the release's namespace, plus a fourth, `factory-env-linear`, with `linear.enabled`
([specs/k8s.md](specs/k8s.md) D36), and holds none of them, nor does this repo: the deployment
makes them, from its env files with the commands below or with a secret manager ([specs/k8s.md](specs/k8s.md) R9).
Their names are the chart's `secrets` values, which a deployment may change; their keys are fixed (k8s R10). The
defaults:

| Secret (its value) | Keys | Who reads it |
|---|---|---|
| `factory-env` (`secrets.env`) | `FACTORY_POSTGRES_PASSWORD`, `FACTORY_API_TOKEN`, `FACTORY_OPERATOR_TOKEN`: `docker/.env`'s three | each workload its own keys ("Environment variables", above) |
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

A new `FACTORY_POSTGRES_PASSWORD` takes effect in the database only on an empty volume (k8s R9). So, with the new
value in `docker/.env`, set it in the running database first, then make the Secrets, then restart, `postgres` too, one
right after the other (between the first step and the restarts a new connection with the old password fails);
`printf` is a shell builtin, so the password is on no command line:

```bash
(. docker/.env; printf "ALTER USER factory PASSWORD '%s';\n" "$FACTORY_POSTGRES_PASSWORD" | kubectl -n factory exec -i postgres-0 -- psql -U factory -d factory -q -v ON_ERROR_STOP=1)
kubectl -n factory create secret generic factory-env --from-env-file=docker/.env --dry-run=client -o yaml | kubectl apply --server-side -f -
kubectl -n factory rollout restart statefulset/postgres deployment/api statefulset/orchestrator deployment/operator
```

A new `FACTORY_API_TOKEN` or `FACTORY_OPERATOR_TOKEN` needs only the last two; `srt` reads the API's token from
`docker/.env`.

## The chart's definitions

The chart's `crds/` holds the definitions of the factory's resources, `FactoryJob`, `JobResult`, `PlaybookRun`,
`RunMessage`, `Playbook` and `Workspace`, generated from the operator's classes
([specs/operator.md](specs/operator.md) R22, D15). Helm installs `crds/` only with a release's first install and never
upgrades it, and an upgrade that brings a kind the cluster doesn't know fails. So apply the chart's definitions before
each upgrade, those of what that upgrade installs ([specs/k8s.md](specs/k8s.md) R11). They are cluster-wide objects, so
this needs rights on the whole cluster, not only on the release's namespace.

From a checkout, at the commit the deploy runs:

```bash
kubectl apply -f charts/factory/crds/
```

For the published chart, from the chart version the upgrade installs, unpacked into a new, empty directory;
`shibui-runtime` is the chart's name, the folder the pull unpacks:

```bash
dir=$(mktemp -d)
helm pull oci://ghcr.io/christianrichter/charts/shibui-runtime --version <version> --untar --untardir "$dir"
kubectl apply -f "$dir/shibui-runtime/crds/"
```

Not `helm show crds`: it prints the definitions without separators between them, so kubectl reads them as one and
applies only the last, without an error (helm 3.22.2, Dec 18 2026, with the five of then: only `RunMessage`).

A deploy that a merge to master triggers (CI's job `deploy`, [specs/k8s.md](specs/k8s.md) D37) applies the chart's
definitions itself, before its upgrade.

## The operator

The operator ([specs/operator.md](specs/operator.md)) starts a worker for each `FactoryJob`, which it creates for each
job the orchestrator names in its answer to the run call ([specs/operator.md](specs/operator.md) D26,
[specs/orchestrator.md](specs/orchestrator.md) R53).

It starts only on a cluster whose authorization limits each token to its Role, RBAC: it refuses to start when it may
read the Secrets of its namespace, which its Role doesn't grant (operator D25, R2a), since each worker's pod holds a
token in its sidecar (k8s D42). Where RBAC is off, turn it on before the install (on microk8s
`microk8s enable rbac`), and check that the cluster's own parts still work: each kubelet, add-on and controller then
needs rights of its own, which differ per cluster.

After a deploy, the operator's pod is ready:

```bash
kubectl -n factory rollout status deployment/operator
```

## Runs and messages

A task is a `PlaybookRun` and each reply, approval or cancel a `RunMessage` (DESIGN.md "Runs and messages"). A task
the record holds without a run takes no input (the API answers 409, [specs/api.md](specs/api.md) R28). The tasks on
the cluster, and the input each run took:

```bash
kubectl -n factory get pbr
kubectl -n factory get rmsg
```

A task by hand: a `PlaybookRun` whose name is a new UUID (`uuidgen`, lower case) is the task, and its ID
([specs/operator.md](specs/operator.md) R23); a `RunMessage` whose `spec.run` names the run, of `type` `reply`,
`approval` or `cancel`, is a reply, an approval or a cancel (operator R24). Neither can be changed once created.

## A workspace's playbooks

A workspace's own playbook is a `Playbook` in the release's namespace, named like the playbook, whose `spec.files`
holds its folder's files (DESIGN.md "Playbooks"; [specs/operator.md](specs/operator.md) R32). `srt playbook render`
prints a folder as one ([specs/clients.md](specs/clients.md) R14), and `srt conf check` checks the folders first.
Apply it server-side: a client-side apply copies the whole object into an annotation, and an object's annotations may
hold 256 KiB in all, as far as I know Kubernetes' validation (not checked on a cluster), while the largest playbook
folder is 76 KB (Dec 15 2026).

```bash
srt conf check conf/
srt playbook render conf/playbooks/summarize | kubectl -n factory apply --server-side -f -
kubectl -n factory get pb
```

The operator sends it to the orchestrator, which checks it, records its version and uses it from the next decision, with
no pod restarted. `Ready` true with its `version` once checked; `Ready` false with the check's text in its message when
it fails, and the version before it, if any, stays in use. Deleted, it is refused for new tasks, and a task on it waits
at its next decision, whatever its name.

The chart installs the built-in `question`, `job`, `software-change` and `small-change` as `Playbook`s in the release's
namespace, each with its folder's files, so `kubectl get pb` lists them beside the workspace's own
([specs/k8s.md](specs/k8s.md) D51). The image holds no playbooks, so these four `Playbook`s are a deployment's only copy
of them: the orchestrator and the API know only the record's playbooks, a built-in playbook's name like any other
([specs/orchestrator.md](specs/orchestrator.md) D55, [specs/api.md](specs/api.md) D36). A fresh install refuses tasks
(422) until the operator has delivered them, usually within seconds of its start. A later change to one of the four
reaches a deployment that installs the chart from a checkout with its next deploy, and one that installs the published
chart with the next raised chart version ("CI and releases", below).

Don't change a built-in playbook through a `Playbook` of its name: copy its folder under a new name and change the copy.
Helm refuses an install or an upgrade, before it changes anything, while the release's namespace holds a `Playbook`
named `question`, `job`, `software-change` or `small-change` (the chart 0.12.0 installs it) that its release didn't
make: delete that one first, while the orchestrator runs (the delete waits for a running orchestrator,
[specs/operator.md](specs/operator.md) R36): `kubectl -n factory delete pb question`, for one. A built-in playbook's
`Playbook` that someone deletes by hand is out of use like any other: new tasks of it are refused, and its running tasks
ask at their next decision, until the next upgrade with Helm makes it again.

The chart doesn't install `test-flow` and `test-guards`; whoever runs the integration checks applies them from a
checkout ([specs/orchestrator.md](specs/orchestrator.md)'s integration runs):

```bash
srt playbook render playbooks/test-flow playbooks/test-guards | kubectl -n factory apply --server-side -f -
```

Who may create or change a `Playbook` programs the factory's jobs: their prompts, their tools and, through a template's
`tools.credentials`, the forge tokens; give that right as you would the chart's values ([specs/k8s.md](specs/k8s.md)
D47). The chart grants it only to the operator.

## A deployment's workspaces

A deployment's workspace is a `Workspace` in the release's namespace (DESIGN.md "Workspaces";
[specs/operator.md](specs/operator.md) R37): its target repos, the repos only read there, its MCP catalog and its
rules. Write each as a file of its own in the deployment's repo, one YAML document per file, at
`conf/workspaces/<name>.yaml`, where `srt conf check conf/` finds it ([specs/clients.md](specs/clients.md) R2):

```yaml
apiVersion: shibui-runtime.crichter.io/v1alpha1
kind: Workspace
metadata:
  name: example                # lower case, digits and `-`, at most 63 characters
spec:
  repos:                       # the targets: a repo is a target of one workspace at most
    web-app:
      url: https://github.com/example-org/web-app.git
      context: [shared-lib]    # read beside its clone: targets of this workspace or its contextRepos
    shared-lib:
      url: https://gitlab.com/example-org/shared-lib.git
      mcpServers: [docs-search]
  contextRepos:                # only read here, never a target here; may be another workspace's target
    style-guide:
      url: https://github.com/example-org/style-guide.git
  mcpServers:                  # the catalog ("The MCP catalog", above)
    docs-search:
      type: http
      url: https://mcp.example.com/mcp
  rules: |                     # the workspace's rules, a bullet list without a heading (worker R31, D35)
    - **Run the repo's checks before you push.** Its CLAUDE.md names them.
```

Check it, apply it server-side, and wait for `Ready`. `Ready` carries as its `observedGeneration` the `generation` it
was answered for ([specs/operator.md](specs/operator.md) R40), and kubectl from 1.22 on takes a condition whose
`observedGeneration` is below the `Workspace`'s `generation` as not met: right after a change, the one wait waits for
the answer to the spec you applied. A `Workspace` the check refuses (`Ready` `False`) makes the wait time out;
`kubectl get ws` and the `Workspace`'s events show why:

```bash
srt conf check conf/
kubectl -n factory apply --server-side -f conf/workspaces/example.yaml
kubectl -n factory wait --for=condition=Ready --timeout=3m ws/example
kubectl -n factory get ws
```

A deploy that restarts the orchestrator with the `Workspace` unchanged moves no generation: its `Ready` is the old
orchestrator's answer until the operator's next call, at most 10 minutes later, which brings `Ready` false if the new
image's check refuses it ([specs/orchestrator.md](specs/orchestrator.md) D57).

The operator sends it to the orchestrator, which checks it, records its version and uses it from every task's next job,
with no pod restarted ([specs/orchestrator.md](specs/orchestrator.md) D56). `Ready` true with its `version` and its
counts (Repos, Context, MCP) once checked; `Ready` false with the check's text in its message when it fails, and the
version before it, if any, stays in use. A running job ends with what it started with.

- **A repo moved to another workspace:** take it out of the first and apply that, then add it to the second and apply
  that. In the other order the second is `Ready` false, naming the first, until its next call, at most 10 minutes
  later ([specs/operator.md](specs/operator.md) D38); a decision of a task on that repo in between asks you
  ([specs/orchestrator.md](specs/orchestrator.md) D58).
- **A deleted workspace** (`kubectl -n factory delete ws example`, while the operator and the orchestrator run, since
  its finalizer waits for them): its repos take no new task, and a task on one of them waits at its next decision
  with a question naming the repo; a running job goes on.
- **Who may change one** chooses the repos the factory's tokens clone and push to, the rules every job follows and the
  MCP servers its jobs call; give that right as you would the chart's values ([specs/k8s.md](specs/k8s.md) D52). The
  chart grants it only to the operator.

## Build

```bash
make build                  # docker build -t shibui-runtime ...
```

The Claude Code version is pinned by the build argument `CLAUDE_CODE_VERSION` (the build fails if `claude --version`
differs) and auto-update is off (`DISABLE_AUTOUPDATER=1`): a session resumes reliably only on the version that wrote it.
The build also copies the factory's workspace file `docker/workspace.md` to `/opt/factory/`, and no playbooks and no
workspace's files: a deployment applies its workspaces as `Workspace`s ("A deployment's workspaces", above;
[specs/worker.md](specs/worker.md) R23), and gets its playbooks as `Playbook`s, the chart's and its own ("A workspace's
playbooks", above). The `shibui-runtime` package is installed system-wide with `uv pip install --system`, its
dependencies at `uv.lock`'s versions, the ones CI tested: the lock exported with `uv export --frozen --no-dev` and its
hashes, then the package with `--no-deps`, without a uv cache. The build reads no secret and clones no repo, and a
job's `make init` downloads its dependencies (worker D28).

A host's `make build` reads and writes no build cache. Its variables `cache_from=<image>` (`--cache-from`: that
image's inline cache, read only) and `inline_cache=1` (`--build-arg BUILDKIT_INLINE_CACHE=1`: the inline cache written
into the built image) are CI's ("CI and releases", below; [specs/k8s.md](specs/k8s.md) D56).

## CI and releases

CI is the GitHub Actions workflow `.github/workflows/ci.yml` ([specs/k8s.md](specs/k8s.md) D37, R5). A push to master
and every pull request run its job `test`, `make check` with a `postgres:16` service, its login CI-only and written in
the workflow, so the store's and the Linear record's suites run against Postgres on every run
([specs/store.md](specs/store.md) I2); helm and uv come from their release tarballs, at the Dockerfile's versions, each
checked against its SHA-256. Beside it the job `operator` runs `make operator-check`, the operator's Gradle checks,
with the JDK from Temurin's release tarball at the Dockerfile's version, checked against its SHA-256. After both, the
job `build` builds the two images, the runtime's (`make build`) and the operator's (`make operator-build`, from
`operator/Dockerfile`), to show they build.

The runtime image's build reads an inline cache ([specs/k8s.md](specs/k8s.md) D56): the one in the image of the
previous master commit, `ghcr.io/christianrichter/shibui-runtime:<commit>`, the commit master was at before a push, or
a pull request's base. The step "Build the image" reads that commit from the event's payload with `jq`, and the build
pulls the cache without a login, so a fork's pull request reads it too. The build then reruns only the steps whose
inputs changed, and the steps after them: a change to `src/` or `README.md` rebuilds and pushes only the steps from the
package's copy on, about 26 MB instead of about 760 MB. It misses, and builds every step, when that image is missing or
holds no cache, when `ubuntu:24.04`'s digest changed, or when the payload names no commit; a miss never fails the
build. Nothing refreshes the cached steps on a schedule, so between two updates of the base image the image picks up no
Ubuntu package updates. Only a master push that pushes the images writes the cache, into the image it pushes; a pull
request's run, a fork's included, reads it and writes nothing.

Only a push to master in `christianrichter/shibui-runtime` publishes, after these jobs succeeded, in this order:

- the image, `ghcr.io/christianrichter/shibui-runtime:<commit>` (`make upload`), its tag the Makefile's `COMMIT_HASH`,
  so the registry holds only merged commits, those the cleanup below keeps ([specs/k8s.md](specs/k8s.md) D55), with
  no `latest` and no release tags but for a tag added by hand to keep an image;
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

The registry's cleanup has a workflow of its own too, `.github/workflows/cleanup.yml` ([specs/k8s.md](specs/k8s.md)
D55), so that a failed cleanup never holds up `ci.yml`. Every Monday at 04:00 UTC, and when run by hand, it deletes the
versions of the two images that no one needs any more. It keeps, in both images, the 20 newest commits, the commits
the 5 highest versions of the chart run by default, and any commit whose version in either image carries a tag that
isn't a commit tag (8 or more lowercase hex digits); it deletes every other version, an untagged one included, and
never a version of the chart. A run by hand is a dry run unless it says otherwise: it lists what it would delete, with
the counts of the versions kept and deleted, and deletes nothing.

```bash
gh workflow run cleanup.yml                   # a dry run: what it would delete
gh workflow run cleanup.yml -f dry_run=false  # deletes, as the weekly run does
```

To keep an image, for example the one a deployment is pinned to, add a tag that isn't a commit tag, such as
`keep-<name>`, to both images of its commit. `crane tag` (go-containerregistry's `crane`) puts the tag on the existing
version, the same manifest and digest, without pulling or pushing the image. It needs a token with the
`write:packages` scope: gh's default login has no package scopes, so add it once with
`gh auth refresh -s write:packages`, or give a personal access token (classic) with `write:packages` on stdin instead
of `gh auth token`. The package's settings on GitHub then show the tag on the commit's version.

```bash
gh auth refresh -s write:packages
gh auth token | crane auth login ghcr.io -u <user> --password-stdin
crane tag ghcr.io/christianrichter/shibui-runtime:<commit> keep-<name>
crane tag ghcr.io/christianrichter/shibui-runtime-operator:<commit> keep-<name>
```

A delete GitHub refuses, such as of a public version with more than 5,000 downloads, fails the run after the rest were
tried, and the run lists each refused version with GitHub's answer. A deleted version can be restored within 30 days
from the package's settings on GitHub.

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

The chart's `git.name` and `git.email` are the name and e-mail every job's commits are authored with
([specs/worker.md](specs/worker.md) D40): a forge links a commit to an account by its e-mail, and the default is
`Claude` and `claude@localhost`.

```bash
docker run -it --rm --env-file .env.docker --entrypoint bash shibui-runtime   # a shell in the image
```

## Uninstall

Each `Playbook`, the chart's and the deployment's own, and each `Workspace` carries the operator's finalizer, which
only a running operator removes, once the orchestrator has recorded the delete ([specs/operator.md](specs/operator.md)
R36, R41). So delete the `Playbook`s and the `Workspace`s while the operator and the orchestrator still run, then the
release; without an operator nothing removes their finalizer ([specs/k8s.md](specs/k8s.md) D51):

```bash
kubectl -n factory delete pb --all
kubectl -n factory delete ws --all
helm uninstall factory -n factory
```

Whoever deletes the whole namespace deletes its `PlaybookRun`s and `FactoryJob`s first too, with the `Playbook`s and
before the release, while the operator still runs, since they carry finalizers as well:

```bash
kubectl -n factory delete pbr --all
kubectl -n factory delete fj --all
```

## Installed tooling

- Claude Code (native installer, ~/.local/bin/claude), the version of `CLAUDE_CODE_VERSION`, auto-update off
- Under `/opt/factory/` the factory's workspace file `workspace.md`; no playbooks and no workspace's files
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
