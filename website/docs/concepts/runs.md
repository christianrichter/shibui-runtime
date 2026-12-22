# Tasks and messages

A task is one run of a playbook on one repo: a `PlaybookRun` resource, whose name, a UUID, is the task's ID. Its spec
holds the playbook, the repo, the ref to start from, the task's text and any attached files. It can't be changed once
created: what a person says to a running task arrives as a message.

How a task's text is written: [Writing a task](../guides/task.md); starting, answering and approving a task from a
Linear issue: [Working from Linear](../guides/linear.md).

## Starting a task

A task starts in one of three ways, and all three take the same path from the `PlaybookRun` on.

**From the command line,** with `srt`, which asks the factory's API to create the `PlaybookRun`:

```bash
srt submit web-app "Add a --json flag to the export command" --playbook software-change
srt follow <task id>
```

**From Linear,** by delegating an issue to the factory. The issue's title and description are the task's text, a
`repo:<name>` label picks the repo, and a `playbook:<name>` label the playbook (`software-change` without one). The
issue's agent session then carries the task's questions, the answers and the approvals.

**With `kubectl`,** by applying the `PlaybookRun` itself. Its name is a new lower-case UUID (`uuidgen | tr A-Z a-z`),
and the ref defaults to `master`:

```yaml
apiVersion: shibui-runtime.crichter.io/v1alpha1
kind: PlaybookRun
metadata:
  name: 3f6c1e2a-8b4d-4f7e-9c21-5a0d7e9b1c44
spec:
  playbook: software-change
  repo: web-app
  prompt: |
    Add a --json flag to the export command.
```

```bash
kubectl -n factory apply -f run.yaml
kubectl -n factory get pbr
```

The operator brings the `PlaybookRun` to the orchestrator, which checks it as the API does and records the task, or
refuses it: a refused `PlaybookRun` shows the reason in its status.

## A task's life

A task is `running` while a job runs or a decision is due, `waiting` while a question for a person is open, and in the
end `done`, `failed` or `cancelled`. Its phase is the playbook's name for the current step, such as `shape` or `review`.
`kubectl get pbr` shows each task's playbook, repo, cost, phase and step; `srt show` shows its whole timeline: each job
with its result and cost, each message, and each decision with its reason.

After each event the router picks the next step ([Playbooks](playbooks.md#the-router-and-the-guards)): another job, a
question, or the end of the task. A task stops and asks a person when a job has a question, a gate needs an approval, a
limit is reached, or something fails.

A while after a task ends, the operator deletes its `PlaybookRun` with its messages and `FactoryJob` resources. The task
stays in the record, where `srt show` still finds it.

## Messages

A message is a `RunMessage` resource that names its task's `PlaybookRun`. There are three types:

| Type | What it does | From |
|---|---|---|
| `reply` | An answer to a question, or new instructions; the router decides what it leads to | `srt reply`, the agent chat in Linear |
| `approval` | Approves, or with `approved: false` rejects, the job the open question names; a rejection's text says why | `srt approve`, `srt reject`, the Approve and Reject buttons in Linear |
| `cancel` | Ends the task; its running job is stopped | `srt cancel`, Stop in Linear |

A message's spec can't be changed either, and its status says whether the orchestrator accepted or refused it. Approvals
are taken only while the task waits. A reply also reaches a task that is done or failed, as long as its `PlaybookRun` is
still on the cluster, and continues it on its branch and merge request.

A message applied with `kubectl` names the task's `PlaybookRun` in `run`:

```yaml
apiVersion: shibui-runtime.crichter.io/v1alpha1
kind: RunMessage
metadata:
  name: 9b2d4c61-0e7a-4f3b-8a15-6c3e2d1f0a97
spec:
  run: 3f6c1e2a-8b4d-4f7e-9c21-5a0d7e9b1c44
  type: approval
  approved: true
  text: The spec is fine; keep the flag's name short.
```

## Cancelling

A cancel deletes the task's `FactoryJob` resources at once. Each running worker stops, uploads what it has and exits,
and the orchestrator records the cancel. Deleting the `PlaybookRun` itself cancels a task that hasn't ended.
