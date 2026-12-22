# shibui-runtime

Run Claude Code agents on your own Kubernetes: playbooks, review loops and approvals, from issue to merge request.

## What it is

shibui-runtime runs headless Claude Code jobs, each in a container of its own. Between jobs a router (Claude Haiku)
picks each task's next step from a playbook's rules, and guards in code check every pick. Tasks start from Linear's
agent sessions or from the CLI `srt`, and a change ends in a merge request for a person to review.

## Why

I built it as a budget solution, to get my AI loops off my laptop and onto a box at home.

- **Open and fully self-hosted, with a fresh container per step.** The factory's parts (the API, the orchestrator,
  the operator, Postgres, the Linear adapter and the workers) run in your own cluster, installed from one Helm chart,
  and keep their transcripts and artifacts in your own S3 bucket. Each step is a job in a new container with a
  fresh clone of its repo, where the repo's Claude Code configuration is stripped down to its `CLAUDE.md` files and
  rules, hooks are off, and only allow-listed MCP servers run: those the job's template and its repo name, from the
  workspace's catalog.
- **Playbooks as data.** A playbook is a folder of rules and prompts, not code. A router picks each step from its
  rules, and guards in code check every pick. The built-in `software-change` playbook stops twice for your approval,
  of the spec and of the plan, then implements the change, opens a merge request and runs a review loop on it. The
  built-in `small-change`, for a change whose text already settles every decision, goes straight to the merge request
  and its review, without an approval. A Linear issue delegated to the factory runs `software-change`, or the playbook
  its `playbook:<name>` label names. Other tasks run the playbook they name, and `srt submit` without `--playbook`
  starts `question`, a read-only answer from the repo. The factory never merges or approves a merge request, except
  where a workspace's own playbook leaves the merge to its repo's CI.
- **Linear-native, on GitLab and GitHub.** Delegate a Linear issue to the factory and work with it in the issue's agent
  session: its questions, your replies and approvals, a stop. The repos it changes are on GitHub or GitLab.

Frameworks such as kagent are the infrastructure layer for agents on Kubernetes. shibui-runtime is an open, self-hosted
workflow layer for coding work, from issue to merge request; it neither uses nor needs kagent.

How the parts work together, and a software-change task step by step: [docs/OVERVIEW.md](docs/OVERVIEW.md), "The parts"
and "A software-change task".

## Quick start

### What a deployment needs

- A Kubernetes cluster (tested on 1.36) and Helm 3.
- An S3 bucket and an AWS identity for the workers: an IAM user's keys, a role that a minimal key assumes, or on EKS a
  role through the chart's ServiceAccount: [docs/RUNTIME.md](docs/RUNTIME.md), "The S3 bucket and the workers'
  identity".
- A GitHub or GitLab token for the jobs: [docs/RUNTIME.md](docs/RUNTIME.md), "Environment variables".
- Claude Code's credential, exactly one of `ANTHROPIC_API_KEY` and `CLAUDE_CODE_OAUTH_TOKEN`; which one suits automated
  use: [docs/RUNTIME.md](docs/RUNTIME.md), "Environment variables".

### 1. The image

Every merge to master publishes the image `ghcr.io/christianrichter/shibui-runtime:<commit>`, and the published chart
(step 3) runs it by default: nothing to build.

Or build your own and push it to a registry your cluster pulls from:

```bash
make build                                               # the image, tagged shibui-runtime
docker tag shibui-runtime <your registry>/<name>:<tag>
docker push <your registry>/<name>:<tag>
make operator-build                                      # the operator's image, tagged shibui-runtime-operator
docker tag shibui-runtime-operator <your registry>/<name>-operator:<tag>
docker push <your registry>/<name>-operator:<tag>
```

Its repository and its tag then go into your values' `image.repository` and `image.tag`, and the operator's
repository, `<your registry>/<name>-operator`, into `operator.image.repository`; the operator's tag follows `image.tag`
([charts/factory/values.yaml](charts/factory/values.yaml)). Without that value the chart runs the published operator
image at your tag, which isn't found there.

### 2. The env files, the namespace and the Secrets

The env files, the namespace and the three Secrets the chart reads, plus a fourth with Linear (step 5), made from those
files: [docs/RUNTIME.md](docs/RUNTIME.md), "Environment variables" and "The Secrets".

### 3. The values and the install

Write a values file like [examples/values.yaml](examples/values.yaml), with the image if you built your own, each key
explained in the file's comments; it holds no workspace. Write your workspace (the repos jobs may target, the MCP
servers they may use and your rules) as a `Workspace` file like
[examples/workspaces/example.yaml](examples/workspaces/example.yaml), in a folder's `workspaces/` beside its
`playbooks/`; the values' comments say how your playbooks are applied as `Playbook` resources. Check the folder as the
factory reads it, install the published chart at one of its versions, then apply the `Workspace` server-side and wait
for it to be `Ready` ([docs/RUNTIME.md](docs/RUNTIME.md), "A deployment's workspaces"). Put your values file, and
your folder and its `Workspace` file, in place of the example's:

```bash
uv run srt conf check examples/
helm upgrade --install factory oci://ghcr.io/christianrichter/charts/shibui-runtime --version <version> -n factory -f values.yaml
kubectl -n factory apply --server-side -f examples/workspaces/example.yaml
```

Only the 5 newest versions of the published chart keep their images: CI's weekly cleanup deletes the images of older
ones, unless a tag added by hand keeps them ([docs/RUNTIME.md](docs/RUNTIME.md), "CI and releases").

Or install the chart from a clone, with `image.repository` and `image.tag` set in your values, since a chart from a
clone has no image of its own:

```bash
helm upgrade --install factory charts/factory -n factory -f values.yaml
```

### 4. `srt` and a first task

```bash
uv tool install --editable .
```

`srt` talks to the API at `FACTORY_API_URL`, by default `http://127.0.0.1:8000`. The API is the chart's Service `api`,
on port 8000: reach it, for example, with `kubectl -n factory port-forward svc/api 8000:8000`, or through the chart's
`ingress.api`. `srt` takes the API's token from `FACTORY_API_TOKEN` when that is set, and otherwise from the checkout's
`docker/.env`, where the token was made; the install is editable so that `srt` finds that file.

A first task, a question about one of your workspace's repos:

```bash
srt submit <repo> '<question>' --follow
```

Every `srt` command: [docs/OVERVIEW.md](docs/OVERVIEW.md), "What you type".

### 5. Optional: Linear

To delegate Linear issues to the factory, set `linear.enabled: true` in your values, make the Secret
`factory-env-linear` from `.env.linear`, and install again. The Linear app, its webhook, the hooks Ingress and your
team's keys: [docs/RUNTIME.md](docs/RUNTIME.md), "The Linear adapter's setup" and "The Secrets".

## Limits

- Claude only: the jobs run Claude Code, and the router is a Claude model.
- No network egress limits per job unless your cluster enforces a NetworkPolicy, which the chart doesn't ship: without
  one, a job's pod reaches the internet and every pod and Service of the cluster
  ([docs/specs/k8s.md](docs/specs/k8s.md), D1 and R17).
- Run by one deployment so far.
- No web UI: a CLI, `srt`.

## Support, security and license

- **Support:** I maintain shibui-runtime as I need it. Issues are welcome; there are no promises, no response times and
  no roadmap.
- **Security:** please report a vulnerability as [SECURITY.md](SECURITY.md) says, not in a public issue.
- **License:** Apache 2.0, in [LICENSE](LICENSE).

## Development

```bash
make init            # uv sync: the runtime's dependencies and the dev tools
make check           # what CI's job test runs: the lock, lint, format, mypy and the tests (helm on PATH)
make operator-check  # what CI's job operator runs: the operator's Gradle checks (a JDK 25 on PATH)
make build           # the image, shibui-runtime
```

- [shibui-runtime.crichter.io](https://shibui-runtime.crichter.io/): the public docs site: how it works, the concepts and the architecture.
- [docs/OVERVIEW.md](docs/OVERVIEW.md): how it works, in short.
- [docs/DESIGN.md](docs/DESIGN.md): why, and how the parts fit.
- [docs/specs/](docs/specs/README.md): what each part does, one spec per component.
- [docs/RUNTIME.md](docs/RUNTIME.md): the image, the env files, the Linear adapter's setup and the Secrets.
