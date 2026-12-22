# Architecture

shibui-runtime is a Kubernetes application. A task is a custom resource, an operator reconciles the factory's
resources, and a decision service picks each task's next step. Each step runs as a job: one pod, one headless Claude
Code session.

[![The factory's components, the custom resources between them, and what flows where](images/factory-architecture.svg)](images/factory-architecture.svg)

*Blue: the operator, the only writer of every resource's status. Purple: the orchestrator, which decides and keeps the
record. Green: the factory's custom resources.*

## The components

**API.** The entry point for clients: REST for tasks, replies, approvals and cancels, and server-sent events for a
task's status. It turns a new task into a `PlaybookRun` and each reply, approval or cancel into a `RunMessage`. It reads
the record from Postgres and writes nothing there; it stores the files attached to a task in S3.

**Linear adapter.** Optional. It receives Linear's webhook, turns an issue delegated to the factory into a task through
the API, and posts what the task does back to the issue's agent session. It keeps its own tables in Postgres.

**Operator.** A controller in Java, on the Java Operator SDK. It reconciles every resource of the factory and is the
only writer of their status. For each `PlaybookRun` it asks the orchestrator what should exist and creates each
`FactoryJob` the answer names. For each `FactoryJob` it starts a worker pod, within a limit of running jobs, and reports
the job's start and end to the orchestrator. It touches no database and no bucket.

**Orchestrator.** A decision service in Python, and the only writer of the record. It records each task, message and
job, and after each event asks the router, a small model, for the next step; guards in code check every pick. It checks
and records each version of a playbook or a workspace, and renders each job's spec. It holds no Kubernetes credentials
and reads nothing from S3.

**Worker.** One pod per job. The worker clones the repo, runs Claude Code with the job's prompt, uploads the session
and the job's artifacts to S3, and exits. A sidecar in the same pod writes the job's structured result into its
`JobResult`, and the worker's outcome comes back as its container's termination message. The pod's log is the job's
live output.

**Postgres.** The record: tasks, jobs, messages, the router's decisions with their reasons, the status events, and
every version of a playbook or a workspace that was used.

**S3.** Each session's transcript, each job's artifacts, and the files attached to a task.

## The resources

The factory's resources are in the API group `shibui-runtime.crichter.io/v1alpha1`.

| Resource | What it is | Created by |
|---|---|---|
| `Playbook` | A kind of work: its job templates, limits, approvals and the rules the router follows | The Helm chart for the built-in ones, `kubectl` for a workspace's own |
| `Workspace` | The repos a task can target, the repos its jobs only read, an MCP server catalog and rules | `kubectl` |
| `PlaybookRun` | One task: a playbook run on one repo | The API, or `kubectl` |
| `RunMessage` | A reply, an approval or a cancel, owned by its task's `PlaybookRun` | The API, or `kubectl` |
| `FactoryJob` | One attempt at one job, owned by its task's `PlaybookRun`. Those waiting for a free slot are the job queue | The operator, from the orchestrator's answer |
| `JobResult` | A finished job's structured result | The operator; the worker's sidecar fills it |

Whoever creates a resource writes its spec; the operator alone writes its status. A cancel deletes the task's
`FactoryJob` resources, which stops their pods.

## A task, end to end

1. A client submits a task, and the API creates its `PlaybookRun`. With access to the cluster, `kubectl apply` does the
   same.
2. The operator calls the orchestrator with the `PlaybookRun`. The orchestrator records the task, renders the playbook's
   first job and answers with the `FactoryJob` that should exist, which the operator creates.
3. When a slot is free, the operator starts the job's Kubernetes Job and hands the worker its job as a file.
4. The worker clones the repo and runs Claude Code. At the end it uploads the transcript and artifacts to S3, its
   sidecar writes the result into the `JobResult`, and the worker exits with its outcome as its termination message.
5. The operator reports the end, with the outcome and the result, to the orchestrator. The orchestrator records it,
   checks the result against the hash in the outcome, and asks the router for the next step. The guards check the
   pick.
6. The next step is another job, a question for a person, or the end of the task. While a question is open, the task
   waits; a reply or an approval arrives as a `RunMessage` and leads to the next decision.

A running job's output is its pod's log. A task's status streams from Postgres through the API.

## Playbooks and workspaces as resources

A `Playbook` or a `Workspace` changes without a restart. When one is applied, the operator sends it to the
orchestrator, which checks it and records a valid version. A playbook's new version applies from each task's next
decision, a workspace's from the next job. A broken version shows `Ready` false, and the version before it stays in
use.

## Design principles

- **One writer per kind of state.** The operator writes the resources' status, the orchestrator writes the record, and
  each worker writes its own job's transcript, artifacts and result.
- **Code runs, a model decides.** After each event a small model picks the next step from a closed set of actions.
  Code checks the pick against guards and carries it out.
- **The orchestrator knows no workflow.** Phases, kinds of job, limits and the shape of each result live in playbooks.
  A new kind of work is a new playbook, not new code.
- **Every job starts clean.** A fresh clone of the repo, no memory and nothing from the host: what a job needs is in its
  spec.
- **Waiting for a person is a state.** A task that waits holds its question in the record, not in a queue.

## Further reading

- What a job can and cannot reach: [Home, "Jobs are not sandboxed"](../#security).
- The repository's own reference, written for working on the factory:
  [the design](https://github.com/christianrichter/shibui-runtime/blob/master/docs/DESIGN.md), with the reasons
  behind each choice; [the specs](https://github.com/christianrichter/shibui-runtime/blob/master/docs/specs/README.md),
  one per component; and
  [the operations guide](https://github.com/christianrichter/shibui-runtime/blob/master/docs/RUNTIME.md), with the
  setup of a deployment.
