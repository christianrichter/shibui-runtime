# Jobs

A job is one step of a task: one run of one template, as a `FactoryJob` resource with a Kubernetes Job and its pod, and
one headless Claude Code session (`claude -p`). It gets everything it needs in its spec, does its work, hands back a
result and exits.

## The job queue

The orchestrator decides which job comes next, and the operator creates its `FactoryJob`. A `FactoryJob` waits as
`Pending` until a slot is free: the `Pending` ones are the job queue, and the operator starts them within a limit of
jobs running at once. A task runs one job at a time.

```bash
kubectl -n factory get fj
```

## What a job starts with

- **A fresh clone of the repo,** at the task's ref or, once the task has one, its own branch (`factory/<task>`). The
  repo's `make init` runs in it first.
- **The workspace's context repos** beside it, at `master` and read-only.
- **The files attached to the task** in `local_state/inputs/`.
- **Its prompt,** rendered from the template with what the task needs from earlier jobs.

And nothing else: no memory, nothing from the host, no hooks of the repo, and only the MCP servers that its template
and its repo name from the workspace's catalog. Of the repo's Claude Code configuration, only the `CLAUDE.md` files and
the rules stay in the clone.

A job gets the forge's token only when its template asks for it: in `software-change`, `implement` and `fix` do, and
`shape`, `plan` and `review` don't. No job gets the API's token or the database's password. What a job can still reach
is on [Home, "Jobs are not sandboxed"](../../#security).

## Sessions

A template declares its session:

- **new:** a fresh conversation;
- **resume:** the continuation of the newest session of the templates it names;
- **fork:** a branch of an ended job's session, which the router names.

In `software-change`, `plan`, `implement` and every `fix` continue one conversation, so the code is written by the
session that planned it, and every `review` starts fresh, with no memory of the code's making. An `ask` job forks an
earlier job's session to answer a question about its work.

Every session's transcript goes to S3. `srt session pull <session id> <repo>` puts it where `claude -r <session id>`
opens it, to read or continue a job's work locally.

## Outcome and result

A job ends with:

- **an outcome,** `finished` or `failed` with a reason, its cost and its session, written as its container's
  termination message;
- **a result,** JSON in the shape of its template's schema, which the pod's sidecar writes into the job's `JobResult`;
- **its artifacts in S3:** the rendered prompt, the context, the result, stderr and the full event stream.

The operator reports the end to the orchestrator, which checks the result against a hash in the outcome and asks the
router for the next step. A job that ends without an outcome (a crash, a killed pod, a time limit) is lost; it is
retried if its template allows it, as the same job with a second `FactoryJob` (`<job id>-a2`), and otherwise the router
decides what follows.

## Watching a job

A running job's output is its pod's log, a line per step of the session:

```bash
kubectl -n factory logs -f -c factory-worker -l shibui-runtime.crichter.io/factoryjob=<factoryjob name>
```

Once the pod is gone, the event stream in S3 and the transcript are the complete record. Following tasks and jobs, their
records, costs and failures: [Operating the factory](../guides/operating.md).
