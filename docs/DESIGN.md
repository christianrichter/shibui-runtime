# Software factory design

The rebuild of runtime, written Nov 1 2026. What exists: the worker; the API, Postgres and the clients; the orchestrator
with the router, the guards and the playbooks; the Linear adapter; the factory on a k8s cluster, whose operator
starts the workers (M7), from M9 reconciles each task as a `PlaybookRun` ("Operator", "Runs and messages") and,
from M10, each workspace playbook as a `Playbook` ("Playbooks").
"Where it heads" says what follows. "Milestones" has each milestone's state and what is planned,
[specs/README.md](specs/README.md) each spec's status.
[OVERVIEW.md](OVERVIEW.md) is a shorter map of what is built.

![The factory's components](factory-architecture.svg)

The drawing's source is [factory-architecture.excalidraw](factory-architecture.excalidraw): open it on excalidraw.com
(menu, Open), edit it, save it back here and export the SVG next to it. It shows the factory as built after M10, and in
grey, dashed, what is still planned: the web UI, `ClaudeAgent` and M11's `Workspace`.

This document says why, and how the parts fit. What exactly each part does is in [specs/](specs/README.md), one per
component; the messages' fields are code, `src/shibui_runtime/factory/contracts.py`.

## Goal

Unattended planning, implementation and review sessions that end in an MR for Christian to check and merge. The one
exception: a workspace's playbook may leave the merge to its repo's CI, on a label its report sets (Christian, Nov 22
2026).

- A task is described in Linear or the TUI, with a few rounds of back and forth until it has settled. Then a planning
  session, then the implementation, then a review loop that runs until the review finds nothing left to fix.
- The process it automates is the one of a data project: a task prompt that answers the decisions upfront (its
  `TASK_PROMPT.md`), a session that implements alone and stops at defined points, and a review loop with a fresh
  reviewer each round (its `REVIEW_LOOP.md`).
- The same machinery runs other work: a data backfill, a QA run, a report. A new kind of work is a new playbook, not new
  orchestrator code.
- It works with GitLab and GitHub repos alike: an MR on GitLab, a pull request on GitHub, each forge's commands chosen
  by the host of the repo's URL ([specs/playbooks.md](specs/playbooks.md) D32).
- It runs on a k8s cluster, with its own S3 bucket and user ([specs/k8s.md](specs/k8s.md), M5).

## Principles

1. **Postgres holds the truth.** RabbitMQ moved the workers' live output alone after M9 (before it commands and
   status events too), and from M11's step 1 no worker publishes: a job's live output is its pod's log
   ([specs/worker.md](specs/worker.md) D52); Kubernetes runs each job as a resource of the factory's own, a `FactoryJob` (M7), and from M9 holds each
   task as a `PlaybookRun` and each reply, approval or cancel as a `RunMessage` ("Runs and messages"); S3 holds
   sessions, artifacts and a task's files.
2. **A job is one run**, of Claude Code or of a command: input in, a structured result out, its session ID chosen
   before it starts, nothing left behind in the container.
3. **Code runs, a router decides.** After each result a Haiku call picks the next step from a closed set of actions;
   code checks the pick against the guards and carries it out.
4. **Waiting for Christian is a task state:** a row with the question, not a message waiting in a queue.
5. **Clients talk only to the API.** No client connects to RabbitMQ. One exception: the Linear adapter keeps what is
   its own (which session holds which task, what it has posted) in tables of its own in Postgres
   ([specs/linear.md](specs/linear.md) D14); everything about a task goes through the API.
6. **No shared directories and no Claude Code memory in workers.** A job's behaviour depends on the repo at a commit,
   the job's prompt and the files it names.
7. **The orchestrator's code knows no workflow.** Phases, job kinds, limits and what a result contains live in
   playbooks, templates and schemas. Postgres stores each result as its job's JSON, whatever the workflow.

## Components

### Backend API

FastAPI: REST for tasks, replies, approvals and cancels; server-sent events (SSE) for streams.

- It creates what comes in as a resource: a `PlaybookRun` for a new task and a `RunMessage` for a reply, an approval or
  a cancel, and writes nothing in Postgres: the orchestrator records them ("Runs and messages"). Until M9 it wrote them
  to Postgres and published a command to `commands`. Its checks stay, a first answer
  that the orchestrator checks again ([specs/api.md](specs/api.md) D24).
- It reads tasks, jobs and results from Postgres for the clients.
- Each API instance binds its own queue to the `events` exchange and fans the events out to its SSE clients, filtered
  by task. Every client gets every event of the tasks it follows, independent of the other clients. A task's status
  events come from a table the orchestrator writes in Postgres, and the queue carried the workers' live output, which
  from M11's step 1 no worker publishes ([specs/api.md](specs/api.md) D27, [specs/worker.md](specs/worker.md) D52).

### RabbitMQ

| Name | Type | From | To | Carries |
|---|---|---|---|---|
| `events` | topic exchange | worker | each API instance's own queue | until M11's step 1, thinking and text deltas and tool calls; nothing since (a worker's live output is its log, [specs/worker.md](specs/worker.md) R42) |

- On the broker the names carry a `factory.` prefix ([specs/contracts.md](specs/contracts.md) D4). Until M7 a `jobs`
  queue per pool carried the job specs to the workers; since M7 a job is a `FactoryJob` ("Operator";
  [specs/contracts.md](specs/contracts.md) D16).
- Routing keys on `events`: `task.<task id>.job.<job id>.<kind>` from workers, until M11's step 1. Before M9's
  cleanup a `commands` queue carried the API's commands to the orchestrator, and `task.<task id>.status` its status
  events ([specs/contracts.md](specs/contracts.md) D29).
- A job's live output is never stored as such: until M11's step 1 it was the job's events, from then its worker's log
  lines, kept until its Job goes ([specs/operator.md](specs/operator.md) D8); a task's status events are rows in
  Postgres ("Runs and messages"). A running job is visible as it runs; once it ends, its transcript in S3 is the
  complete record.
- A job waits for a free worker as a `Pending` `FactoryJob`. Time limits are the orchestrator's (see "Guards").
- The broker carried only the workers' live output after M9's cleanup, and from M11's step 1 nothing: a command is a
  resource, a status event a row in Postgres ([specs/contracts.md](specs/contracts.md) D29), and a job's live output
  its worker's log ([specs/worker.md](specs/worker.md) D52).

### Orchestrator

One process: code plus the router. It owns every state change in Postgres and writes the status events there. The
operator reports each `FactoryJob`'s start and end to it through a small HTTP call, the sync call, the end with the
worker's outcome and, from M8b, the job's structured result; the orchestrator reads nothing from S3
([specs/orchestrator.md](specs/orchestrator.md) D36, D42, D44). Before M9's cleanup it consumed `commands`, created a
`FactoryJob` for each job and published the status events.

From M9 it is a decision service. The operator calls it for each `PlaybookRun` with the run, its messages not yet
recorded and its `FactoryJob`s; it records what is new, checks each input again, answers what should exist (the
run's state, each message's verdict, the `FactoryJob`s to create), and decides in the background as before. It writes
each status event into Postgres in the transaction of its change. It consumes no commands, creates no `FactoryJob` and
holds no Kubernetes token and no broker connection ([specs/orchestrator.md](specs/orchestrator.md) D45 to D49).

From M10 the operator also calls it for each `Playbook`, a workspace's playbook as a resource: it checks the files with
the playbooks' loader, records a valid version in Postgres and decides with it from the next decision on, without a
restart; a broken one leaves the version before it in use. Each task records its playbook's version, and each job the
version it was rendered from ([specs/orchestrator.md](specs/orchestrator.md) D51 to D53).

- **Deterministic paths in code,** kept few: a new task starts its playbook's first job; a lost job is
  retried once, if its template allows it ("A job's start, liveness and end"); a cancel ends the task. When something
  underneath fails, the factory asks Christian itself, without the router
  ([specs/orchestrator.md](specs/orchestrator.md) R7, R13, R21a, R30, R35).
- **Everything else goes through the router** (below).
- It acknowledges a message only after its state change is committed. A message delivered twice is recognised by its ID
  and ignored.

### Operator

Starts one worker per job, as Kubernetes runs any workload (M7, [specs/operator.md](specs/operator.md)).

- Each job attempt is a custom resource, a `FactoryJob`, which the orchestrator creates after it records the job. The
  `FactoryJob`s waiting for a slot are the job queue: `kubectl get fj`.
- A controller in Java, on the Java Operator SDK, reconciles each one: it starts a worker's Job within a limit per
  pool, delivers the job to the worker as a file, gives a worker that ends before it began a new pod, writes the
  `FactoryJob`'s status and events, and reports its start and its end, the end with the worker's outcome, to the
  orchestrator; from M8 a finalizer keeps each `FactoryJob` until its end is reported; from M8b it creates each job's
  `JobResult`, which the worker's sidecar fills, and sends its text in the end report.
- From M9 a second controller reconciles each `PlaybookRun` with its `RunMessage`s: it calls the orchestrator for the
  run, creates the `FactoryJob`s the answer names, owned by the run, writes the run's and each message's status, and
  on a cancel deletes the run's `FactoryJob`s at once ([specs/operator.md](specs/operator.md) D26 to D31).
- From M10 a third controller reconciles each `Playbook`: it sends its files to the orchestrator and writes the
  answer as its `Ready` condition and the version in use, so `kubectl get pb` shows a broken playbook; a finalizer
  brings each delete to the orchestrator ([specs/operator.md](specs/operator.md) D32 to D35).
- It touches no RabbitMQ, Postgres or S3. Its pod is the only one of the factory with a ServiceAccount token but, from
  M8b, the workers' sidecars ("A job's start, liveness and end") and, from M9, the API's; the orchestrator's went at
  M9's cleanup ([specs/k8s.md](specs/k8s.md) D8, D43).
- It replaces the starter (Christian, Dec 5 and 6 2026), a process that counted the jobs queue's depth and started a
  worker per message, which took its message itself; the starter had replaced KEDA, the plan until M5's spec
  ([specs/k8s.md](specs/k8s.md) D5).

### Worker

The wrapper around `claude -p`: one job per container, then it exits.

1. Reads its job from the file the operator mounts and writes its ready file, the job's start ("A job's start,
   liveness and end").
2. Makes a full clone of the target repo at the job's ref, at `/home/factory/work/<repo>`. Its `make init` installs
   its dependencies from PyPI ([worker](specs/worker.md) D28). Beside it, the repo's context repos (the workspace's
   `repos.toml`), at master and read-only: Claude Code reads them through its settings' `additionalDirectories`, edits
   there are denied, and they have no push URL ([worker](specs/worker.md) D30, R33).
3. For a resumed job, downloads the session from S3 to `~/.claude/projects/<encoded cwd>/<session id>.jsonl`.
4. For a task with files attached, downloads them from S3 to `local_state/inputs/` and lists them in
   `local_state/manifest.json` ([specs/inputs.md](specs/inputs.md) R13, R14).
5. Runs Claude Code ("Running Claude Code" below), writes its live output to its log, a line per block
   ([specs/worker.md](specs/worker.md) R42; until M11 it published its stream to `events`), and touches its alive file
   about every minute.
6. Uploads the session and the job's artifacts to S3, also when the run failed.
7. From M8b, hands a finished job's `result.json` to its pod's sidecar, which writes it into the job's `JobResult`.
8. Writes its outcome, `finished` or `failed`, as its container's termination message.

A cancel deletes the job's `FactoryJob`, and the worker stops the run on the SIGTERM, uploads its session and artifacts
and exits ([specs/worker.md](specs/worker.md) D50). It listens for no status event (D51); before M9's cleanup it did,
and stopped the run on a cancel as at its limit (decided Nov 3 2026).

The worker has no database access: everything it needs is in the job spec, and everything it reports goes through
its pod's status and log, S3 and, from M8b, its sidecar (until M11 also `events`).

### Postgres

The tables are in [specs/store.md](specs/store.md); none of them is specific to a workflow:

- `tasks`: the repo, the playbook, the spec, the phase (a name from the playbook), the state (`running`, `waiting`,
  `done`, `failed`, `cancelled`), the totals.
- `jobs`: the template, the session, the job it resumes or forks, the state, the attempt, the result (JSONB, in the
  template's schema), its own cost and its session's running total, the times.
- `messages`: what Christian said, and the questions the factory asked.
- `decisions`: every router call: its input, the action, the reason, the guards' verdict, the cost.
- `outbox` and `received`: the API's commands and the messages the orchestrator took before M9's cleanup; unused
  since, kept as their record.
- `status_events` (M9): each task's status events, which the orchestrator writes and the API streams
  ([specs/store.md](specs/store.md) R34).
- `inputs`: the files attached to a task, each with its message ([specs/inputs.md](specs/inputs.md) R8).
- `playbook_versions` and `playbooks` (M10): from M10 every playbook version a task, job or decision names, with its
  files, and each workspace playbook's current version ([specs/store.md](specs/store.md) R37, R38).

A workflow's own data lives in its jobs' results. A review's findings are fields of the `review` result, their
dispositions fields of the `fix` result; the next round's "Not findings" are written by the `review` template from the
task's earlier results ("Playbooks").

### S3

AWS S3 (decided Nov 1 2026), in eu-central-1: one bucket per environment.

- `sessions/<session id>.jsonl`, plus the `<session id>/` directory when a session has one.
- `artifacts/<task id>/<job id>/`: the rendered prompt, the context, the result, stderr and the event stream
  ([specs/worker.md](specs/worker.md) R20).
- `inputs/<task id>/<message id>/<name>`: the files attached to a task, which the API puts and every job of the task
  downloads ([specs/inputs.md](specs/inputs.md) R6, R13).
- A transcript holds everything its session saw. The bucket blocks public access, is encrypted, and expires objects 90
  days after they were written ([RUNTIME.md](RUNTIME.md), "The S3 bucket and the workers' identity"). The workers get
  an IAM identity that reaches this bucket only (since M1), and the API uses the same identity, with none of its own,
  to put a task's files and to read the sessions that `srt session pull` downloads through it
  ([specs/inputs.md](specs/inputs.md) D3, [specs/api.md](specs/api.md) D21), so `srt` needs only the API's URL and
  token. Each deployment has a bucket and an identity of its own: an IAM user, or a role that a minimal key assumes
  or EKS gives the pods ([specs/worker.md](specs/worker.md) D41).
- The test suite stays offline: S3 and RabbitMQ are mocked, and Postgres too, except for the store's and the Linear
  record's suites, which CI runs against a `postgres:16` service ([specs/store.md](specs/store.md) I2).

## Messages and state

Postgres is the only record of where a task stands. A message carries IDs and what its receiver needs for one step,
never the task's accumulated results. A message that carried the earlier results would be a stale copy while it waits
in a queue (a cancel or a reply in the meantime doesn't reach it), a second record next to Postgres, growing with every
round, and it would hand every job everything earlier jobs produced.

- **The job spec,** complete for one run and no more: a `FactoryJob`'s `spec.job`, and its worker's job file. The
  orchestrator renders it before it creates the `FactoryJob`:

  ```json
  {"job_id": "…", "task_id": "…", "attempt": 1, "repo": "web-app", "ref": "origin/master",
   "session": {"mode": "resume", "source_session_id": "…"}, "prompt": "…rendered…",
   "result_schema": {"…": "…"}, "tools": {"…": "…"}, "limits": {"max_turns": 200, "timeout_s": 3600}}
  ```

  The prompt holds whatever history the template takes from earlier results. A job spec above 256 KiB is refused; a
  prompt in S3 (the spec's `prompt_key`, which the worker reads) comes later ([specs/api.md](specs/api.md) D5, D22). The
  files attached to the task travel through S3, and the spec lists them (`inputs`, [specs/inputs.md](specs/inputs.md)
  R9, R10).
- **The outcome** (M8): the worker's termination message, finished or failed, the reason, the cost, the session ID
  and the SHA-256 of `result.json`, which holds the structured result ([specs/contracts.md](specs/contracts.md)
  D19).
- **The result** (M8b): `result.json`'s text, in the job's `JobResult`, which the operator sends in its end report
  ([specs/contracts.md](specs/contracts.md) D23).
- **A run and its messages** (M9): a `PlaybookRun`'s spec holds the task (playbook, repo, ref, prompt, its files as
  references), a `RunMessage`'s spec one reply, approval or cancel; both are written once, and the resource's name, a
  UUID, is the task's or the message's ID ([specs/operator.md](specs/operator.md) R23, R24).
- **`events`:** until M11's step 1, deltas keyed by task and job ID, since then a worker's log lines
  ([specs/worker.md](specs/worker.md) R42); the status changes are rows in Postgres (M9).

### A job's start, liveness and end

From M8 a job's start, liveness and end come back through Kubernetes, and from M8b its result too
([specs/contracts.md](specs/contracts.md) D18, D24):

1. The worker reads its job file and writes its ready file. A readiness probe sees it and the operator reports the job's
   start, on which the orchestrator marks the job running.
2. While the job runs, the worker touches its alive file about every minute. A liveness probe kills a worker whose file
   is five minutes old; with `restartPolicy: Never` its pod fails, and nothing restarts it.
3. At its end the worker uploads its session and `result.json` to S3, the archive. From M8b it then hands `result.json`
   to its pod's sidecar, which writes it into the job's `JobResult`, a resource the operator made for the job. Then it
   writes its outcome as its container's termination message: finished or failed, the reason, the cost, the session ID
   and the SHA-256 of `result.json`, in at most 3,072 bytes. The operator copies it into the `FactoryJob`'s status and
   reports the end, from M8b with the `JobResult`'s text, and the orchestrator checks that text against the hash
   ([specs/orchestrator.md](specs/orchestrator.md) R44, R46).

The orchestrator decides without S3 (Christian, Dec 9 2026): the hash in the pod's status, which no
job can write for another, makes a result the job's own, whichever way its bytes come. The sidecar is the only
container of the worker's pod with a ServiceAccount token, in a container of its own, as another user, without a
shared process namespace, so job code can't use it; its Role lets it patch `JobResult`s and nothing else, and a result
another job changed fails the hash ([specs/k8s.md](specs/k8s.md) D42, [specs/worker.md](specs/worker.md) D48, D49).
So the factory needs RBAC from M8b: where authorization allows everything, the sidecar's token could do anything, and
the operator refuses to start there ([specs/operator.md](specs/operator.md) D25). Argo Workflows reports a step's
outputs the same way, through a `WorkflowTaskResult` its executor writes.

An end without an outcome (a crash, the liveness probe, the OOM killer, the deadline, a Job deleted) makes a job that
may have run lost at once. It is retried once if its template allows a retry, resuming its session or starting fresh as
the template declares (an `implement` job may already have pushed); otherwise it goes to the router as failed. A
`FactoryJob` keeps a finalizer until its end is reported, so that one deleted by hand still reaches the record; its job
fails, without a retry ([specs/operator.md](specs/operator.md) D23).

Until M7 the job was a message, acknowledged once `started` was confirmed: a message held unacknowledged for a whole
run is requeued once RabbitMQ's delivery acknowledgement timeout passes, and a second worker would run the same job.
Since M7 nothing waits on an acknowledgement: the job waits as a `Pending` `FactoryJob`, and a worker that ends before
its start gets a new pod. One that ends after it never does, and a lost job's retry is a new attempt. An attempt
runs twice only when the operator missed a start (restarted during its own delete of a pod it took for not started,
or down for a whole run whose container record the runtime then lost; [specs/operator.md](specs/operator.md) R5,
R12): nothing flags it.

### Runs and messages

From M9 a task and what Christian says to it are resources the operator reconciles, and the orchestrator is a
decision service the operator calls (Christian, Dec 6 and 10 2026; [specs/operator.md](specs/operator.md) D26 to D31,
[specs/orchestrator.md](specs/orchestrator.md) D45 to D50, [specs/contracts.md](specs/contracts.md) D28):

1. **A new task:** the API checks it as before and creates a `PlaybookRun` named by the task's ID; a user with access
   to the cluster may `kubectl apply` one instead, the same path from here on. The operator calls the orchestrator for
   the run; the orchestrator checks it again, records the task and its prompt, renders the first job and answers with
   the `FactoryJob` that should exist, which the operator creates, owned by the run. A run the orchestrator refuses
   shows why in its status and isn't recorded.
2. **A reply or an approval:** the API checks the task's state as before and creates a `RunMessage`, owned by the run,
   which can't be changed afterwards. The operator's next call brings it; the orchestrator records it, checks it again
   and marks a decision due. While the answer says a decision is due, the operator calls again every 2 seconds, and
   the call waits for the decision, so the next `FactoryJob` comes right after it.
3. **A cancel:** a `RunMessage` too. The operator deletes the run's `FactoryJob`s at once, also while the orchestrator
   is down; each worker stops on the SIGTERM and uploads what it has, and the orchestrator records the cancel at the
   next call.
4. **A deleted run:** a finalizer holds it until the orchestrator has recorded the delete, which cancels a task that
   hasn't ended.

The job's own path, its start, end and result, stays the per-job report of "A job's start, liveness and end". The API
answers a task the orchestrator hasn't recorded yet from its run, so a read right after a write finds it. The status
stream comes from Postgres, where the orchestrator writes each status event with its change; `srt`, the TUI and the
Linear adapter call the API as before, and the adapter's link to a new task waits until the task is recorded
([specs/linear.md](specs/linear.md) D30). Runs stay until deleted by hand; a task from before M9 has none, and takes
no input.

### Checking the state

- `GET /tasks`: each task's status and phase, and the question when it waits for Christian.
- `GET /tasks/{id}`: the task's timeline: its jobs (status, result, cost), the
  router's decisions with their reasons, and the messages.
- `GET /tasks/{id}/events`: the live stream.
- `srt tasks`, `srt show <id>` and the TUI read these endpoints.
- The jobs waiting to start: the jobs recorded `queued`, through the API (`GET /queues`), and `kubectl get fj` on the
  cluster.
- From M9 the tasks on the cluster: `kubectl get pbr` (each run's state, phase and cost) and `kubectl get rmsg`.
- A job's full record is its transcript in S3: `srt session pull <session id> <repo>` puts it where
  `claude -r <session id>` finds it on the host.

## Running Claude Code

Checked on Claude Code 2.1.316 (Nov 1 2026, with Haiku runs; the rest in M1's integration runs, Nov 2, in the worker's
container, [specs/worker.md](specs/worker.md) O1 to O8):

| Need | How |
|---|---|
| The session ID set from outside | `--session-id <uuid>` for a new session; `--resume <id>` keeps that ID; `--resume <id> --fork-session --session-id <uuid>` gives the copy that ID, and leaves the source as it was. |
| A session in a new container | Its `.jsonl` downloaded into `~/.claude/projects/<project dir>/` is enough to resume it. The session's directory (`<id>/`, for example its subagents' transcripts) goes with it. |
| A structured result | `--json-schema <schema>`. Claude Code adds a `StructuredOutput` tool whose input schema is the job's schema; the model ends by calling it, and the `result` event carries `structured_output`. The fields' `description`s reach the model with the tool's schema. |
| Streaming | `--output-format stream-json --verbose --include-partial-messages`: `thinking_delta`, `text_delta`, `input_json_delta` (also for `StructuredOutput`, so a client can watch the result being written), tool calls, and the final `result` with the cost and the session ID. In `-p` the `thinking_delta`s carry no text, only `estimated_tokens`, even with `showThinkingSummaries` (2.1.316, Haiku 5.5 and Sonnet 5.5). |
| No memory | `CLAUDE_CODE_DISABLE_AUTO_MEMORY=1` |
| A config dir per job | The container's own `~/.claude`, since a container runs one job; `CLAUDE_CONFIG_DIR` if a worker ever runs several. |
| Limits | `--max-turns`, `--max-budget-usd` (an estimate that can overshoot); the wall clock in the wrapper. |
| Stopping a run | SIGINT ends the turn, also inside a running tool, which is aborted: a `result` event (`error_during_execution`) follows at once and Claude Code exits 0. The session resumes later; the model sees the interrupted turn. |
| Tools per job kind | `--disallowedTools` (a reviewer: no edits, no push, no merge) and a permission mode, never `--dangerously-skip-permissions`. |
| What else a job gets | No repo hooks (`--settings '{"disableAllHooks": true}'`; the repo's CLAUDE.md still loads); only the MCP servers its tool policy names, its template's plus its repo's from the workspace's `repos.toml`, which the render adds (`--strict-mcp-config` keeps a repo's `.mcp.json` out); the effort per job, as `--effort` and as `CLAUDE_CODE_EFFORT_LEVEL` in `--settings`, since the image's settings set that variable and it outranks `--effort` ([specs/worker.md](specs/worker.md) D14 to D16, D31, R14); a clone without the repo's Claude Code configuration, whose `env` block, helper commands and skills' hooks Claude Code would use even in an untrusted folder: a sparse checkout keeps only `rules/` and `CLAUDE.md` of every `.claude/` folder, at any depth, and leaves out a symlink named `.claude` and the root `.mcp.json` ([specs/worker.md](specs/worker.md) D37, R35). |

What the wrapper has to handle:

- **The prompt goes on stdin.** Options that take a list (`--disallowedTools`, `--tools`) swallow a prompt that follows
  them.
- **A missing `structured_output` is a failed job,** whatever `subtype` says. A schema the model can't satisfy ends
  that way: Claude Code returns the schema error to the model, enforces one more `StructuredOutput` call, then ends with
  `success` and no `structured_output`; the result's text says why.
- **A forked skill takes the structured output.** Claude Code's built-in `/code-review` runs forked, in a subagent, and
  that subagent sees the session's `StructuredOutput` tool and calls it itself, so its findings never reach the main
  session's result. A prompt that starts with a slash command is that command's argument, whole: the main session takes
  no turn, whatever else the prompt asks. Through the Skill tool the skill's result is only "Skill execution
  completed". With a forked command as the prompt, nothing reaches stdout until it ends. When the forked skill ends
  with text instead, which it did in four runs of five on Nov 3 2026, that text is the Skill tool's result
  ([specs/playbooks.md](specs/playbooks.md) D10).
- **Auth:** exactly one of `ANTHROPIC_API_KEY` and `CLAUDE_CODE_OAUTH_TOKEN` (from `claude setup-token`), each
  deployment its own; the API key for automated use, as Anthropic's terms for Claude Code in a product ask, and the
  image removes no authentication method ([RUNTIME.md](RUNTIME.md), "Environment variables").
- **The Claude Code version is pinned** in the image, and auto-update is off. The transcript format is internal, and a
  session resumes reliably only on the version that wrote it.
- **Every `result` subtype but `success` fails the job,** with the subtype as the reason: `error_max_turns`,
  `error_max_budget_usd`, `error_during_execution`, `error_max_structured_output_retries`. A run stopped at the limit
  ends with `error_during_execution` and fails as `timeout`.
- **The container runs with an init process** (`--init`, tini): a `claude` process can outlive its parent when a
  container dies (seen in Mar 2026, CLI 2.1.81).

The open checks of [specs/worker.md](specs/worker.md) were answered in M1 (O1 to O8, Nov 2 2026); the table and the
list above hold the answers.

## The router

A Haiku call for every event that needs a decision: every `finished` or `failed` of a task's newest job, every lost
job that isn't retried, and every reply and approval. A new task's first job, a lost job's retry and a cancel are code
([specs/orchestrator.md](specs/orchestrator.md) D12).

- `claude -p --model haiku --tools "" --json-schema <decision>`, run by the orchestrator itself, with no session. No
  container: a decision takes seconds and about a cent.
- **Input:** the task's spec, a compact history (each job's kind and structured result, the earlier decisions), the new
  result or message, and the playbook.
- **Output,** one of these, always with a `reason`:
  - `start_job`: a template of the playbook and its parameters, the ended job whose session it forks when the template
    forks one, and notes for the job; the template, not the decision, sets the session mode, the tools and the model;
  - `ask_user`: the question, and the job it asks Christian to approve, if it asks for an approval (`/approve` then
    approves that job);
  - `complete`: the summary for the MR (and for Linear, from M4);
  - `fail`: the reason.
- **Templates over free text.** The router picks a template and fills its parameters; its own words reach the job's
  prompt only in a marked notes section. What a job may do comes from its kind, never from the decision.
- **Information it lacks** comes from a `research` job at first. Later the router gets read-only tools on a small MCP
  server of the factory's own (the task's history, a job's result, the pipeline status, the issue's comments), scoped to
  the task.
- **Every decision is stored** (`decisions`). "Why did it start this?" is one row, and recorded decisions can be
  replayed against a changed playbook or model before the change goes live.
- The model is Haiku unless the playbook names another.

### Guards

In code, not in the router:

- The templates a playbook allows, and each template's tools and session mode, as the playbook declares them. The
  router can't change either: a reviewer can't edit, commit, push or merge, runs without the GitLab and GitHub tokens,
  and always starts a fresh session.
- Limits per stint ([specs/orchestrator.md](specs/orchestrator.md) D32): jobs per template as the playbook declares
  them (`software-change`: 5 reviews), jobs in total, cost; wall-clock time stays per job.
- Christian's approvals, as the playbook's front matter lists them (`software-change`: the spec before `plan`, the
  plan before `implement` and `fix`; decided Nov 1 2026, relaxed per repo once the factory has earned it).
- The MR guard: the title, description and branch name no Linear issue but the task's own. Linear's GitLab
  integration closes every issue an MR names. Checked on what the job's result reports (decided Nov 3 2026), with the
  jobs' tool policies denying merges, approvals and force pushes.
- Never a merge, an approval or a Linear status of Done. A workspace's playbook's report job may add the label on
  which its repo's CI merges (the Goal's exception); it still merges nothing itself.

A decision that breaks a guard, or isn't valid, goes back to the router once, with the reason. If the second decision
fails too, the task waits for Christian.

### Playbooks

Markdown in this repo (`playbooks/<name>/`), versioned and built into the factory's image:

- `playbook.md`: the phases, the templates each phase uses, when to stop and when to ask, in prose for the router. Its
  front matter holds what the guards enforce: the templates the playbook allows and the limits per template.
- Per template: the prompt, the result schema, and front matter with its session mode (new, resume or fork), tools,
  model and retry (none, fresh or resume, for a lost job). A template is rendered with the task (spec,
  phase, messages) and its earlier jobs' results, so it derives what it needs from them: the `review` template writes
  "Not findings" from the earlier `fix` results.

Five are built in: `question`, the default (one read-only answer); `job` (a task's own job template, any fields);
`software-change` (below); and `test-flow` and `test-guards`, which the tests and the integration checks use. A
workspace may add its own, each with its own spec, as a `Playbook` resource, which `srt playbook render <dir>` prints
from the folder and `kubectl apply` or GitOps applies ([specs/playbooks.md](specs/playbooks.md) R1, D61). A new kind of
work is a new playbook folder; the orchestrator's code doesn't change.

A target repo's rules stay in that repo: its CLAUDE.md, and a `.factory/` folder for what the factory needs (the
reviewer's prompt fragment, the commands a reviewer may not run, the check command, the number of review rounds).
A data project's would carry the data-quality bar and the comment rule from its `TASK_PROMPT.md` and
`REVIEW_LOOP.md`. `.factory/` comes with the data project's in M6; until then `software-change` holds the defaults
(decided Nov 3 2026).

The workspace rules reach jobs as the factory's own workspace file, `docker/workspace.md`, which the worker writes above
every job's repo, followed by the workspace's rules, its `workspace.md`, then lines naming the job's context repos and
MCP servers ([specs/worker.md](specs/worker.md) R31, D35). The factory's file holds what holds for every job of the
factory, the workspace's rules this workspace's habits and Shibui's lines; together they hold the rules every job
follows that no target repo owns; a rule about one subject (a repo's workflow, SQL, content) lives in the repo that
owns it, which a job reads in its clone or, when its repo has that one as a context repo, beside it. Jobs never load
the host's workspace file, the rules of its interactive sessions.

## Job kinds

Two kinds, run by the same worker; only `claude` is built:

- **`claude`:** a prompt from a template, a repo and ref, a tool policy, a JSON schema, and a session (new, resume or
  fork).
- **`command`** (M6, [specs/contracts.md](specs/contracts.md) D5): a script on a pool, with a longer timeout (for
  example a re-parse on a node outside the cluster, about two hours). Its result is the exit status, the log's S3
  key and the declared outputs.

The `software-change` playbook's templates:

| Template | Session | Tools | Result (main fields) |
|---|---|---|---|
| `shape` | one per task, resumed for each of Christian's messages | read-only; no tokens | `reply`, `spec` (the task, the decisions, not in scope, the bar, the stops), `open_questions`, `ready` |
| `plan` | new, resumed after a reply | read-only; no tokens | `steps` (files, tests, the proof per step), `questions` |
| `implement` | resumes the plan's | full; push and MR with `glab` or `gh` | `branch`, `head`, `mr_url`, `checks`, `handoff`, `proposals` |
| `review` | new, every round | no edits but its own mutations, each undone; no commits or pushes; no tokens | `findings` (`file`, `line`, `kind`: code, test, docs, precision or wording, `summary`, `failure_scenario`), `suppressed` |
| `fix` | resumes the implement session | full | per finding a `disposition` (fix, reject with evidence, leave as a follow-up, ask), `commit`, `checks` |
| `research` | new | read-only | `answer`, `sources` |
| `ask` | forks an ended job's session (`finished` or `failed`) | none | `answer` |
| `report` | new | `glab mr note`, `glab ci get` and `glab mr update --ready`, or `gh pr comment`, `gh pr view` and `gh pr ready`, and writes in `local_state/` only | `posted`, `note`, `pipeline` |

- **`review` runs Claude Code's built-in `/code-review`:** round 1 reviews the changes since `origin/master`, later
  rounds the changes since the previous round's commit. The skill's level is `high` for a round over the whole MR and
  `medium` for a round over fix commits (from M6 the repo's `.factory/` may set another), never `max` or `ultra`, which
  start many reviewers. Given a commit, the skill reviews that commit itself, not the commits after it (M1,
  [specs/worker.md](specs/worker.md) O4), so the job moves git's base to the round's start in its own clone
  (`git reset --soft <base>`) and the skill reviews "the current diff"; it runs the skill through the Skill tool, takes
  the findings from the tool's result (its transcript as the fallback, "Running Claude Code"), drops those that match
  "Not findings" into `suppressed`, and returns the rest (decided Nov 3 2026 after six Haiku runs,
  [specs/playbooks.md](specs/playbooks.md) D10). Each round the job also looks for test gaps itself: it names changes
  to the code the tests wouldn't catch and runs up to three, and one that survives is a `test` finding
  ([specs/playbooks.md](specs/playbooks.md) D37).
- **`proposals` replace memory writes:** doc or rule changes a job suggests, with the reason. Christian promotes them,
  as a doc MR.
- **`ask` is the data project's "asking the previous session":** a question to the session that did earlier work, on
  a copy of it, with no tools.

## The software-change playbook

1. **Shape.** Christian describes the task in the TUI, or in a Linear issue from M4; each message resumes the shape
   session. The phase ends when he approves the spec (`/approve` in the TUI; the Approve button in Linear from M4).
2. **Plan.** A new session reads the spec and the repo. Open questions put the task into waiting; after a reply to
   them it resumes its session, after a rejection it starts a new one.
3. **Approval** of the plan by Christian, while the factory is new.
4. **Implement.** Code, tests, the repo's checks, push, the MR. It stops at a decision outside the spec, a check it
   can't fix, or the budget.
5. **Review loop.** Each round a fresh `review`, then a `fix` that sorts every finding and pushes one commit. It fixes
   only a finding that breaks something written down (the spec, the repo's specs or CLAUDE.md, a check, what the MR says
   it does) and leaves the rest as follow-ups ([specs/playbooks.md](specs/playbooks.md) D22). The rules, from the data
   project's loop:
   - a finding sorted `ask`: the task waits for Christian;
   - no findings, or none left to fix: done;
   - a round whose fixed findings are all `wording` or `precision`: done after its commit;
   - a finding on code the previous round changed for the same concern: simplified, left when its input can't occur
     (D53) or when it is about how closely a test checks a text (D59), or asked, never patched again
     ([specs/playbooks.md](specs/playbooks.md) D40);
   - after round 5: the task waits for Christian;
   - the next round's "Not findings", written by the `review` template from the spec and the earlier `fix` results:
     the spec's decisions, the rejected findings with their evidence, the suggestions left as follow-ups.
6. **Done.** A report on the MR (and from M4 a comment on the Linear issue): per round the findings fixed, rejected and
   open, the commits, the cost and the session IDs. The MR, a draft since implement opened it, is marked ready by the
   report, except in the cases that [specs/playbooks.md](specs/playbooks.md) D54 numbers for the report note's `MR:`
   line. Christian merges.

## Clients

- **`srt` and its TUI** (`srt tui`): a CLI and a Textual client over HTTP and SSE
  ([specs/clients.md](specs/clients.md)).
- **Web UI:** later, on the same API.
- **Linear** (M4, [specs/linear.md](specs/linear.md)): the workload `linear`, a client of the API over HTTP as
  the TUI is, and the only part of the factory that talks to Linear. Delegating an issue to the factory's Linear app
  starts a `software-change` task, with the issue's title and description as its text, and the repo from a `repo:<name>`
  label or a choice in buttons. The conversation runs in Linear's agent session, the chat next to the issue: the
  factory's questions, Christian's answers, Approve and Reject, "Stop session". Each job's result is a read-only comment
  on the issue, of shape and plan only the approved version. The factory moves the issue to the first started state
  when the task starts and to In Review once the report has marked the MR ready, never back and never to Done: the MR
  names the issue, so his merge closes it. A reply after the task is done or has failed goes on
  with it, on its branch and MR, while the issue is open; once the issue is closed, after a stop, or with `/new
  <request>`, a new task starts from master, with its own branch and MR, in the same session.

**The public route** (M4; Tailscale Funnel decided Nov 1 2026, its target Nov 6 2026): Tailscale Funnel, no Caddy, for
the path `/hooks/linear` only, to the service `linear`. The API stays off the internet.

- On the cluster (M5): a Funnel Ingress of the Tailscale Kubernetes operator, which routes only that path.
- The public name is one of the tailnet's, `<name>.<tailnet>.ts.net`: Funnel serves only the tailnet's own names, on
  port 443, 8443 or 10000.
- Linear retries a failed delivery three times (after 1 minute, 1 hour and 6 hours) and may disable a webhook that stays
  unreachable. So the service also sweeps: at start and on a timer it asks Linear for the prompts no delivery brought.
- The endpoint checks every request: the `Linear-Signature` header (an HMAC-SHA256 of the raw body with the webhook's
  secret) and a `webhookTimestamp` no older than a minute. It stores the prompt under its activity's ID, which also
  drops a delivery that came twice, and answers 200 at once; calls to the API and to Linear come after.
- Sessions Christian didn't start, and prompts from anyone else, start nothing.

## Deployment

- **A k8s cluster** (built, M5, [specs/k8s.md](specs/k8s.md)), its configuration as it is: the factory doesn't rely
  on the cluster's NetworkPolicies and also runs on a cluster whose network plugin enforces none; until M8b it didn't
  rely on its authorization either, and from M8b it needs RBAC on: the operator refuses to start where authorization
  allows everything ([specs/k8s.md](specs/k8s.md) D1, [specs/operator.md](specs/operator.md) D25). One replica of each:
  the API as a Deployment; the operator as a Deployment with leader election; the orchestrator and the `linear` service
  as StatefulSets, so that two of one never run at once; Postgres and RabbitMQ as StatefulSets with their volumes; the
  operator creates a Job for each pod of a `FactoryJob`, labelled with its task's and job's IDs; the definitions of
  `FactoryJob`, `JobResult` (M8b), from M9 `PlaybookRun` and `RunMessage` and from M10 `Playbook` in the chart's
  `crds/`, applied by hand ([specs/k8s.md](specs/k8s.md) D40, D45, D48); the Tailscale Kubernetes operator for the
  Funnel Ingress of `/hooks/linear` and the API's name on the tailnet; Secrets made from the env files on the host. The
  factory's Python services and its workers run one image, the operator one of its own; S3 is AWS's. CI pushes the
  images only from master and deploys every merge to master, migrations included ([specs/k8s.md](specs/k8s.md) D9). The
  record's `worker`, the pod's name, says which job ran where (`srt show`).
- Data a job reads beyond its repo (a data project's dev database, its parsed Parquet, its archives on a node outside
  the cluster) is a network service or an S3 object, never a mounted directory. Jobs that write shared data (dbt
  builds, loads, re-parses) take a Postgres advisory lock.

## Security

- Workers read untrusted text: filings, web pages, MR and Linear comments. Nothing they produce widens what a later job
  may do: tools come from the job kind, the router picks from a closed set, and the guards are code.
- A reviewer never edits, pushes or merges; it runs without the GitLab and GitHub tokens (decided Nov 3 2026,
  [specs/worker.md](specs/worker.md) D22), since a deny list doesn't stop a job with Bash and a token.
- A job's pod reaches every pod of the cluster, and credentials keep it from the factory: the API's token, Postgres's
  password, the broker's accounts (the workers' may only publish job events, [specs/contracts.md](specs/contracts.md)
  R5a), the sync call's token, Linear's signature, and no ServiceAccount token in any pod of the factory but the
  operator's (M7; the starter's before, and the orchestrator's from M7 until M9's step 6) and, from M8b, each worker's
  sidecar's, which job code can't reach and which may only patch `JobResult`s ([specs/k8s.md](specs/k8s.md) D42); from
  M9 the API's, which may only create and read runs and messages ([specs/k8s.md](specs/k8s.md) D43). An approval is a
  `RunMessage`, which only the API and a user with rights on the cluster can create, and no status goes through the
  broker. Until M8b, on a cluster whose authorization allows everything, every other pod
  held a token that can do anything, so a flaw in an add-on a job can reach would give it the cluster (Christian, Nov 9
  2026; [specs/k8s.md](specs/k8s.md) D1, R17); from M8b the factory needs RBAC ([specs/operator.md](specs/operator.md)
  D25). It reaches the
  internet, and any LAN or tailnet its nodes reach ([specs/k8s.md](specs/k8s.md) O4): accepted.
- Transcripts and artifacts are private, encrypted and expire.
- The broker, the database and the API are never reachable from the internet; only `/hooks/linear` of the `linear`
  service is, through Funnel, and only signed, fresh deliveries get past it. That service alone holds the Linear
  secrets, in `.env.linear`, which no job gets. The API asks every client for its token
  ([specs/api.md](specs/api.md) D16).

## Milestones

| | What | Done when | Status |
|---|---|---|---|
| M1 | The worker: the wrapper changes above, sessions in S3, no memory, no mounts | A job resumes in a new container from S3, results match their schema, and the open checks under "Running Claude Code" are answered | built, Nov 2 2026 |
| M2 | The API, Postgres, the four RabbitMQ parts, the starter and SSE; a minimal orchestrator (a command starts one job, results and leases are kept); `srt` and the TUI over HTTP; one `claude` job kind | Two clients stream the same job independently | built, Nov 2 2026 |
| M3 | The full orchestrator: the router, the guards and the `software-change` playbook | A task on runtime itself goes from spec to MR through the review loop, with the approval step on | built, Nov 3 2026 |
| M4 | The Linear adapter, with the Funnel route | A Linear issue goes through shape, questions and answers in its agent session, to an MR whose merge closes it | built, Nov 9 2026 |
| M5 | The factory on k8s beside Compose, the API's token, Postgres's password | A software-change task runs on the cluster as on Compose, a pod killed in a job is found by its lease, and from the internet only `/hooks/linear` answers ([specs/k8s.md](specs/k8s.md)) | built, Nov 11 2026 |
| M6 | A data project: the data as services, the lock, a pool on a node outside the cluster, its `.factory/` | One MR of the data project goes through the factory with every approval step on; its pool is a `FactoryJob` pool | planned, after M7 |
| M7 | Step 1: an operator in Java replaces the starter, with a `FactoryJob` per job ([specs/operator.md](specs/operator.md)) | A software-change task runs end to end on a deployment with every job started by the operator, a worker that fails before `started` gets a new pod, and the starter is gone | built, Dec 8 2026 |
| M8 | Step 2: a job's start and outcome come back through its pod and the operator, its result from S3, its liveness through a probe, deployed in four steps ([specs/contracts.md](specs/contracts.md) D18, D20) | A job's outcome reaches Postgres through its termination message and the operator, a hung worker is stopped by its liveness probe and its job is lost, and no `started`, heartbeat or result goes through RabbitMQ ([specs/operator.md](specs/operator.md) I8 to I13) | built, Dec 9 2026 |
| M8b | A job's structured result reaches the orchestrator in the operator's end report, from a `JobResult` the worker's sidecar writes, not from S3; RBAC required; deployed in three steps ([specs/contracts.md](specs/contracts.md) D23, D24) | A finished job's result reaches Postgres through the operator's report, the orchestrator reads nothing from S3 and uses no AWS identity, and every artifact still reaches S3 ([specs/operator.md](specs/operator.md) I14, I15; [specs/orchestrator.md](specs/orchestrator.md) I22) | built, Dec 11 2026 |
| M9 | Step 3: runs and messages: a task is a `PlaybookRun` and each reply, approval or cancel a `RunMessage`, reconciled by the operator through the run's sync call; the status stream from Postgres; a cancel deletes the run's `FactoryJob`s; deployed in six steps ([specs/contracts.md](specs/contracts.md) D28) | A task from Linear and one made with `kubectl apply` both run as `PlaybookRun`s, `factory.commands` and the outbox's relay are gone, and the orchestrator holds no Kubernetes token and no broker connection ([specs/operator.md](specs/operator.md) I16 to I23, [specs/orchestrator.md](specs/orchestrator.md) I23) | built, Dec 15 2026 |
| M10 | `Playbook` as a resource: a workspace's playbooks applied with `kubectl`, checked and recorded by the orchestrator through the operator's call, used from the next decision without a restart; each task and job records its playbook's version; deployed in five steps ([specs/contracts.md](specs/contracts.md) D31) | A playbook applied with `kubectl` is used by the next task without a pod restarting, a broken change shows `Ready` false while the version before it stays in use, and no workspace playbook is mounted from a ConfigMap ([specs/operator.md](specs/operator.md) I24 to I28, [specs/orchestrator.md](specs/orchestrator.md) I24 to I26) | built, Dec 17 2026 |
| M11 | No broker, no TUI: a worker's live output becomes its pod's log lines, the API's event stream holds the status events from Postgres alone, and RabbitMQ and the TUI go; deployed in four steps ([specs/contracts.md](specs/contracts.md) D34) | No RabbitMQ object is left on a deployment and a task runs end to end; a worker's live output shows in `kubectl logs`; `srt follow` shows the state and the status lines; `srt tui` is gone | planned |
| M12 | `Workspace` as a resource | Two workspaces run in one factory, each task with its own workspace's repos, rules and playbooks | planned |
| later | `ClaudeAgent` as a resource: an agent profile (model, effort, tools, MCP servers, credentials, image, resources, timeouts), once a second one is needed | Settled by its spec | planned |

M12's line and the later one are proposed; each is settled by its milestone's spec.

## Where it heads

runtime becomes a Kubernetes-native application, step by step (Christian, Dec 5 and 6 2026): what a user manages and
watches lives in custom resources that one operator reconciles, so the factory reads like any operator-run system
(`kubectl get`, k9s, GitOps), and building the operator is how to learn how one works. In the target, the operator
reconciles every resource and is the only writer of their status; the orchestrator is a decision service the operator
calls, and the only writer of the factory's record in Postgres; a job's outcome and result come back through
Kubernetes, with S3 as the archive; a worker's live output is its pod's log (M11). M7 to M12, with M8b, are its steps,
each of which stands alone, and each step's design comes into this document with its milestone's spec.

## Open decisions

None. The last one, a stream client whose host vanishes without closing its connection, was settled by
[specs/api.md](specs/api.md) D18 (Christian, Nov 13 2026).
