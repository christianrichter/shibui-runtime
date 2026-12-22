# shibui-runtime

A Kubernetes operator for agentic workflows on git repositories: each step a headless Claude Code session in a pod of
its own, a model picking the next step within guards written in code, and people approving at the gates. Its built-in
workflows take a change from an issue to a reviewed merge request.

Documentation: [shibui-runtime.crichter.io](https://shibui-runtime.crichter.io/), with a walkthrough of one real task,
the concepts, guides for setting a factory up and working with it, and the architecture.

## What it is

A workflow is a `Playbook`: a folder of prompts and rules, applied as a resource. Each task is a `PlaybookRun`, and
each of its steps a job, run as a `FactoryJob` with a pod of its own, in a fresh clone of the task's repo. After each
job, a router (a small Claude model) picks the next step from the playbook's rules, and guards in code check every
pick: the router can't skip an approval, change a job's model or tools, or go past a limit. A person's reply, approval
or cancel is a `RunMessage`. A `Workspace` names the repos the factory works on, the MCP servers its jobs may use and
the rules they follow.

The operator, written in Java on the Java Operator SDK, reconciles these resources and starts the jobs. A decision
service, the orchestrator, keeps the record in Postgres and decides each task's next step; an API serves the record,
the files and the clients. Tasks start from the command line (`srt`), from a Linear issue delegated to the factory, or
with `kubectl apply`.

## Why

The project set out to build a Kubernetes operator for agentic workflows: workflows whose steps are agent sessions and
whose path a model chooses, run and watched like any other workload on a cluster, with `kubectl`, k9s and GitOps. It
started as a way to move AI coding loops from a laptop onto a home server, and runs that way today.

- **Self-hosted, a fresh pod per step.** All its parts run in one namespace of the cluster, installed from one Helm
  chart, and keep transcripts and artifacts in an S3 bucket of the deployment's own. A job starts from a fresh clone of
  its repo, without memory or hooks, and with only the MCP servers its template and its repo name.
- **Workflows as data.** A new kind of work is a new playbook, not new code. The built-in `software-change` playbook
  stops twice for a person's approval, of the spec and of the plan, then writes the code, opens a merge request and
  runs review and fix rounds on it. `small-change` goes straight to the merge request when the task's text already
  settles every decision, and `question` answers from a repo without changing it.
- **People decide.** The factory never merges or approves a merge request, except where a workspace's own playbook
  leaves the merge to its repo's CI.
- **Linear, GitHub and GitLab.** An issue delegated to the factory runs as a task, with its questions, replies and
  approvals in the issue's agent session. The repos it changes are on GitHub or GitLab.

Projects such as kagent make agents Kubernetes resources. shibui-runtime makes workflows of agent steps Kubernetes
resources, and works on its own, without kagent.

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
(step 3) runs it by default, so there is nothing to build.

A deployment can also build its own images and push them to a registry its cluster pulls from:

```bash
make build                                               # the image, tagged shibui-runtime
docker tag shibui-runtime <registry>/<name>:<tag>
docker push <registry>/<name>:<tag>
make operator-build                                      # the operator's image, tagged shibui-runtime-operator
docker tag shibui-runtime-operator <registry>/<name>-operator:<tag>
docker push <registry>/<name>-operator:<tag>
```

The image's repository and tag then go into the values' `image.repository` and `image.tag`, and the operator's
repository, `<registry>/<name>-operator`, into `operator.image.repository`; the operator's tag follows `image.tag`
([charts/factory/values.yaml](charts/factory/values.yaml)). The operator's repository needs setting too: without it,
the chart looks for the operator's image at the published repository, which has no image with the deployment's tag.

### 2. The env files, the namespace and the Secrets

The env files, the namespace and the three Secrets the chart reads, plus a fourth with Linear (step 5), made from those
files: [docs/RUNTIME.md](docs/RUNTIME.md), "Environment variables" and "The Secrets".

### 3. The values and the install

A deployment has a values file like [examples/values.yaml](examples/values.yaml), with the image if it built its own,
each key explained in the file's comments; it holds no workspace. The workspace (the repos jobs may target, the MCP
servers they may use and the rules) is a `Workspace` file like
[examples/workspaces/example.yaml](examples/workspaces/example.yaml), in a folder's `workspaces/` beside its
`playbooks/`; the values' comments say how the playbooks are applied as `Playbook` resources. `srt conf check` checks
the folder as the factory reads it; then the published chart is installed at one of its versions, and the `Workspace`
applied server-side, until it is `Ready` ([docs/RUNTIME.md](docs/RUNTIME.md), "A deployment's workspaces"). The
commands use the example's files:

```bash
uv run srt conf check examples/
helm upgrade --install factory oci://ghcr.io/christianrichter/charts/shibui-runtime --version <version> -n factory -f values.yaml
kubectl -n factory apply --server-side -f examples/workspaces/example.yaml
```

The 5 newest versions of the published chart keep their images. CI's weekly cleanup removes the images of older ones,
and a tag added by hand keeps an image that is still needed ([docs/RUNTIME.md](docs/RUNTIME.md), "CI and releases").

The chart can also be installed from a clone, with `image.repository` and `image.tag` in the values, since a chart from
a clone has no image of its own:

```bash
helm upgrade --install factory charts/factory -n factory -f values.yaml
```

### 4. `srt` and a first task

```bash
uv tool install --editable .
```

`srt` talks to the API at `FACTORY_API_URL`, by default `http://127.0.0.1:8000`. The API is the chart's Service `api`,
on port 8000, reachable for example with `kubectl -n factory port-forward svc/api 8000:8000`, or through the chart's
`ingress.api`. `srt` takes the API's token from `FACTORY_API_TOKEN` when that is set, and otherwise from the checkout's
`docker/.env`, where the token was made; the install is editable so that `srt` finds that file.

A first task, a question about one of the workspace's repos:

```bash
srt submit <repo> '<question>' --follow
```

Every `srt` command: [docs/OVERVIEW.md](docs/OVERVIEW.md), "What you type".

### 5. Optional: Linear

Delegating Linear issues to the factory takes `linear.enabled: true` in the values, the Secret `factory-env-linear`
made from `.env.linear`, and another install. The Linear app, its webhook, the hooks Ingress and the team's keys:
[docs/RUNTIME.md](docs/RUNTIME.md), "The Linear adapter's setup" and "The Secrets".

## Good to know

- **Built on Claude:** the jobs run Claude Code, and the router is a Claude model.
- **One step at a time:** a task's jobs run one after another, so a playbook has no parallel branches.
- **One repo per task:** every task works on one git repo, with the repos its workspace adds beside it, read-only.
- **Network access:** the chart ships no NetworkPolicy, so unless the cluster adds one, a job's pod can reach the
  internet and every pod and Service of the cluster. The docs site's
  [security section](https://shibui-runtime.crichter.io/#security) says what that means and how to run it accordingly
  ([docs/specs/k8s.md](docs/specs/k8s.md), D1 and R17).
- **Young:** so far it runs in one deployment. Reports from other clusters are very welcome.
- **Interfaces:** the CLI `srt`, Linear and `kubectl`; there is no web UI.

## Support, security and license

- **Support:** issues, questions and ideas are welcome. shibui-runtime is maintained on a best-effort basis: every issue
  gets read, and is answered and accommodated as well as time allows.
- **Security:** vulnerabilities are best reported privately, as [SECURITY.md](SECURITY.md) describes, rather than in a
  public issue.
- **License:** Apache 2.0, in [LICENSE](LICENSE).

## Development

```bash
make init            # uv sync: the runtime's dependencies and the dev tools
make check           # what CI's job test runs: the lock, lint, format, mypy and the tests (helm on PATH)
make operator-check  # what CI's job operator runs: the operator's Gradle checks (a JDK 25 on PATH)
make build           # the image, shibui-runtime
```

The repository's own reference, written for working on the factory:

- [docs/OVERVIEW.md](docs/OVERVIEW.md): how it works, in short.
- [docs/DESIGN.md](docs/DESIGN.md): why, and how the parts fit.
- [docs/specs/](docs/specs/README.md): what each part does, one spec per component.
- [docs/RUNTIME.md](docs/RUNTIME.md): the image, the env files, the Linear adapter's setup and the Secrets.
