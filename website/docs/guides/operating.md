# Operating the factory

Everything a task does leaves a record in three places: the factory's database holds every task's timeline, the
cluster holds a task's resources while it lasts, and S3 holds each job's artifacts and session after its pod is gone.
This guide follows a task through them, and shows what happens when a limit is reached, a job fails, or a task is
cancelled.

## Following a task

`srt` reads the record through the factory's API:

```bash
srt tasks --repo web-app --state waiting
srt follow <task id>
srt show <task id>
```

- **`srt tasks`** lists the tasks, newest first, each with its state, repo, age and cost.
- **`srt follow`** prints the task's status as it changes, a line for each job and phase, and ends when the task stops
  running. Its exit code says how: done, failed, cancelled, or waiting for a person.
- **`srt show`** prints the whole timeline: the task's spec, each job with its state, cost and session, each message,
  and each of the router's decisions with its reason. The reasons are the quickest way to see why a task did something
  ([How it works](../how-it-works.md#every-decision-has-a-reason)).

## In the cluster

While a task lasts, its resources are in the factory's namespace, its `FactoryJob` and `RunMessage` resources labelled
with the task's ID:

```bash
kubectl -n factory get pbr
kubectl -n factory get fj -l shibui-runtime.crichter.io/run=<task id>
kubectl -n factory get rmsg -l shibui-runtime.crichter.io/run=<task id>
kubectl -n factory logs -f -c factory-worker \
  -l shibui-runtime.crichter.io/factoryjob=<factoryjob name>
```

`kubectl get pbr` shows each task's playbook, repo, cost, phase and step, and `kubectl get fj` each attempt's job,
repo, task and phase. A running job's live output is its pod's log, a line for each step of its session. The pod stays
for a while after the job ends; after that, the job's record is in S3.

In k9s, Enter on a workspace can open its tasks, on a task its `FactoryJob` resources, and on a `FactoryJob` its pods,
with these jumps in `~/.config/k9s/jumps.yaml`:

```yaml
jumps:
  "shibui-runtime.crichter.io/v1alpha1/workspaces":
    targetGVR: "shibui-runtime.crichter.io/v1alpha1/playbookruns"
    labelSelector: "shibui-runtime.crichter.io/workspace={{.metadata.name}}"
  "shibui-runtime.crichter.io/v1alpha1/playbookruns":
    targetGVR: "shibui-runtime.crichter.io/v1alpha1/factoryjobs"
    labelSelector: "shibui-runtime.crichter.io/run={{.metadata.name}}"
  "shibui-runtime.crichter.io/v1alpha1/factoryjobs":
    targetGVR: "v1/pods"
    labelSelector: "shibui-runtime.crichter.io/factoryjob={{.metadata.name}}"
```

## A job's record

Each job leaves its artifacts in the deployment's S3 bucket, under `artifacts/<task id>/<job id>/`:

- `prompt.md`: the prompt the job was given, as rendered;
- `context.json`: the repo, the ref and the commit it started from, the commits of its context repos, the Claude Code
  version and the attached files' names;
- `result.json`: the job's result;
- `stderr.log`: Claude Code's error output;
- `stream.jsonl`: the session's whole event stream, every message, tool call and tool result.

Each session's transcript is beside them, under `sessions/`. `srt session pull` fetches one through the factory's API
and stores it where Claude Code looks for the sessions of the repo's local checkout, then prints the `claude -r`
command that opens it there. So a job's work can be read, or continued, on a person's own machine. `srt show` names
each job's session:

```bash
srt session pull <session id> web-app
```

## Limits and costs

A task's cost is the sum of its jobs' costs and of the router's calls. `srt tasks`, `srt show` and `kubectl get pbr`
show it, and `srt show` each job's.

A playbook's limits, on the jobs in all, on the cost and on the jobs of each template, count per stint. The first stint
starts with the task, and each reply starts a new one with fresh limits. When the stint's limits leave no room for
another job, the built-in playbooks ask a person, and a guard refuses any job started anyway; the reply goes on with a
new stint. A job's own budget is what is left of its stint's cost limit, or its template's budget when that is smaller;
its time and turn limits come from its template.

## When something fails

- **A failed job** ends with a reason: its setup failed, it reached its time, turn or budget limit, it returned no
  valid result, or Claude Code failed. The router decides what follows; the built-in playbooks ask a person, naming
  the job, its reason and its details.
- **A lost job** ended without an outcome, such as after a crash or a killed pod. When its template allows a retry,
  the same job runs again as a second `FactoryJob` attempt, `<job id>-a2`, with a fresh session or its old one resumed;
  otherwise the router decides.
- **A refused pick:** when the router's picks keep breaking the guards, the task stops and asks a person.
- **A failed task** goes on with a reply, on its branch and its merge request, as long as its `PlaybookRun` is on the
  cluster ([Tasks and messages](../concepts/runs.md#a-tasks-life)).

## Cancelling

```bash
srt cancel <task id> "Not needed any more"
kubectl -n factory delete pbr <task id>
```

Stop in Linear and a `cancel` `RunMessage` do the same. The task's `FactoryJob` resources are deleted at once, the
running worker stops, uploads what it has and exits, and the task ends `cancelled`, with its jobs' work in its record.

The rules behind each of these, the factory's limits among them, are in the specs of the
[orchestrator](https://github.com/christianrichter/shibui-runtime/blob/master/docs/specs/orchestrator.md), the
[worker](https://github.com/christianrichter/shibui-runtime/blob/master/docs/specs/worker.md) and the
[operator](https://github.com/christianrichter/shibui-runtime/blob/master/docs/specs/operator.md).
