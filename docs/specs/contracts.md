# Contracts

- **Milestone:** every milestone; first used by M1; M7 (no jobs queue, the sync call's shapes); M8 (a job's
  outcome as its termination message, its start and end through the sync call, no results queue); M8b (a job's
  structured result through the operator's end report, not S3); M9 (the run call's shapes, the status events in the
  record); M10 (the playbook call's shapes); M11 (no broker and no job events); M12 (the workspace call's shapes, a
  job's part of its workspace, a run's workspace).
- **Status:** its row in [README.md](README.md) ("The specs").
- **Code:** `src/shibui_runtime/factory/contracts.py` (the fields, the S3 keys),
  [schemas/](schemas/) (the JSON Schemas generated from it by `src/shibui_runtime/factory/schemas.py` with
  `make schemas`; `tests/test_factory_contracts.py` fails when they are stale).

## The task

The status events the orchestrator records, the job spec, the shapes of the operator's sync calls with the
orchestrator (the per-job call's, M7; the run call's, M9; the playbook call's, M10; the workspace call's, M12), the
worker's outcome, which the operator reads from its pod (M8), the result the operator sends in its end report (M8b),
and the names they use in S3. There is no broker and no job event (D33): a task and its inputs come as resources,
which the operator brings to the orchestrator in the run call (D25; [api](api.md) D24).
Every component depends on them, so they come first, and their fields live in code. This document holds the rules the
code can't express: how messages move, when they are acknowledged, how they may change.

## Decisions

- **D1** A message carries IDs and what one step needs, never a task's accumulated state; Postgres is the only record
  (Christian, Nov 1 2026; DESIGN.md "Messages and state").
- **D2** Replaced by D16 (M7, Dec 7 2026): a job reaches its worker as a file, and there is no job message to
  acknowledge.
- **D3** The fields are defined in code; the JSON Schemas are generated from it and a test keeps them current
  (Christian, Nov 1 2026, with the spec approach).
- **D4** Removed (M11, D33): no broker, so no names on it.
- **D5** One job kind for now, `claude`. `command` jobs come later, if a step doesn't fit a job, as an added variant
  (proposed with this spec; Christian, Nov 2 2026; Christian, Dec 23 2026: it replaces M6's `command` jobs on a pool
  of a node outside the cluster). Why: a job runs a data project's steps on that node itself, over SSH, so it builds,
  reads and fixes in one session (DESIGN.md "Milestones", M6).
- **D6** Removed (M11, D33): no broker, so no queues.
- **D7** (M3) `FailureReason` gains `cancelled`: a job its worker stopped because its task was cancelled
  ([worker](worker.md) D20, R30). A value added to a field is more than an added optional field, so it needed
  Christian's go; it keeps `version` 1, and as R9 asks of an added kind, its consumer, the orchestrator, takes it
  before any worker sends it: both change in the same MR and run on the same image (Christian, Nov 3 2026).
- **D8** Removed (Nov 18 2026): `ClaudeJob`'s `workspace` went (D15).
- **D9** (M3) `ToolPolicy` gains `credentials`, optional, default `true`: `false` runs the job without the GitLab and
  GitHub tokens, and from Dec 28 2026 without every other credential-named variable ([worker](worker.md) D22, R32). An
  added optional field: `version` 1, nothing else (R9) (Christian, Nov 3 2026, for the review job, after the spec
  check: a job with Bash and the tokens gets past any deny list).
- **D10** `JobFinished`'s `cost_usd` becomes optional, default none, as `JobFailed`'s is: a `success` result event
  without `total_cost_usd` gave a `finished` with 0.0, which the orchestrator recorded as the session's total. A field
  made optional is more than an added one, so, as D7 asks, its consumer, the orchestrator, takes it before any worker
  sends it: it already takes a final message without a cost ([orchestrator](orchestrator.md) R18), and both change in
  the same MR and run on the same image. It keeps `version` 1, and a float still validates, so messages already queued
  are unaffected (Christian, Nov 4 2026).
- **D11** Removed (M11, D33): no broker and no workers' account; the workers' exchange had gone at M8's cleanup (D18,
  D20).
- **D12** Removed (M9's cleanup, D29): no status event goes through the broker; the API takes a task's status events
  from the record ([api](api.md) R30), so no stamp tells the orchestrator's apart (R4a).
- **D13** Removed (M11, D33): no job events; a tool's result is a line of its worker's log ([worker](worker.md) R42).
- **D14** `JobFinished` and `JobFailed` gain an optional field, `own_cost_usd` (default none, at least 0): the run's own
  cost from Claude Code's stream ([worker](worker.md) R19), while `cost_usd` stays Claude Code's `total_cost_usd`
  (Christian, Nov 15 2026; [orchestrator](orchestrator.md) D30). An added optional field keeps `version` 1 (R9), and
  its consumer, the orchestrator, takes a message without it, an older worker's during a deploy, and records no cost
  for it ([orchestrator](orchestrator.md) R18).
- **D15** `ClaudeJob` loses `workspace`, and `Workspace` goes (Christian, Nov 18 2026): the orchestrator pins no
  workspace rules any more ([orchestrator](orchestrator.md) R39, removed), and the worker writes the factory's
  workspace file for every job ([worker](worker.md) R31, D35). It keeps `version` 1 (R9): the field was optional, so a
  spec without it was valid before, and a spec queued or stored with it, before the deploy, still validates, the field
  ignored (R9's consumers ignore fields they don't know). Accepted: a worker of the image before it, still started
  during the deploy, runs a spec without `workspace` as it ran one before, with no workspace file above the repo.
- **D16** (M7) No jobs queue: a job reaches its worker as a `FactoryJob` and the file the operator mounts from it
  ([operator](operator.md) D2, [worker](worker.md) D42), so `factory.jobs.<pool>` goes, and the workers' account loses
  its read on the jobs queues: a job holding the account can no longer take or purge another job (Christian, Dec 6
  2026; it replaces D2). The `ClaudeJob` keeps its fields and `version` 1: it is the content of the file and of the
  `FactoryJob`'s `spec.job`.
- **D17** (M7) The small sync call's shapes are contracts like the messages: models in `contracts.py`, their JSON
  Schemas generated with `make schemas`, and the operator's Java classes generated from those schemas
  ([operator](operator.md) R22), so the shapes keep one home in two languages (Christian, Dec 6 2026). They come into
  `contracts.py` with the operator's MR, their first consumer (Christian, Dec 7 2026).
- **D18** (M8) A job's end comes back through Kubernetes, and its liveness through probes (Christian, Dec 8
  2026; DESIGN.md "A job's start, liveness and end"): the worker writes its outcome, a `JobOutcome` (D19), as its
  container's termination message, and the files two probes check ([worker](worker.md) R36 to R38); the operator
  reports the start and the end, the end with the outcome, through the sync call (R19; [operator](operator.md) R17,
  R17a); the orchestrator takes the structured result from the operator's end report (D23) and checks it
  against the outcome's SHA-256 ([orchestrator](orchestrator.md) R46). Why: a job's end has one
  source, its pod's status, which no worker can write for another job (a worker's container has no Kubernetes token,
  and its sidecar's may only patch `JobResult`s, [k8s](k8s.md) D42), while
  the workers' broker account could send a result for any job whose IDs it knew; and a result that another job
  changed (its `JobResult`, which any job's sidecar may patch, [k8s](k8s.md) D42) fails the hash.
- **D19** (M8) `JobOutcome` carries the fields of `JobFinished` and `JobFailed` (R12) but the message's own (`type`,
  `message_id`, `sent_at` and the IDs, which the pod names) and `result`, the structured output, which stays in the
  job's `result.json` ([worker](worker.md) R20), and in its `JobResult` too (D23); and
  `claude_version`, which `started` carried, and for a `finished` `result_sha256`, the SHA-256 of `result.json` as
  the worker wrote it ([worker](worker.md) R36): `version` 1, `state` (`finished` or `failed`), `reason` (a `failed`'s
  `FailureReason`), `detail`,
  `session_id`, `cost_usd`, `own_cost_usd`, `num_turns`, `duration_s`,
  `warnings`, `claude_version` and `result_sha256`. Its JSON is at most 3,072 bytes in UTF-8, which the
  worker keeps by cutting `detail` and the warnings ([worker](worker.md) R36) (Christian, Dec 8 2026). Why: the
  kubelet keeps a termination message's last 4,096 bytes ([operator](operator.md), "Kubernetes, JOSDK and fabric8 as
  found"), so a longer message loses its start and is no JSON; the cap leaves a quarter of that free. It is one
  model, `version` and `state` required and every other field optional, and a termination message is an outcome only
  when it validates and has the fields its state's message requires: `reason` and `detail` for a `failed`,
  `session_id`, `num_turns` and `duration_s` for a `finished` ([orchestrator](orchestrator.md) R46 fails a `finished`
  without `result_sha256`). Its consumers, the operator and the orchestrator, both take anything else for no outcome
  ([operator](operator.md) D21, [orchestrator](orchestrator.md) R44), and R9 holds for both (from the spec check, Dec 8
  2026). Only the orchestrator also checks the schema's other rules, a value it doesn't know included, and takes a
  report whose outcome breaks one without the outcome; the operator checks `version`, `state` and the state's fields,
  so a value it doesn't know, a new `FailureReason`, is still an outcome to it (Christian, Dec 9 2026). Its
  `artifact_keys` went (Christian, Dec 18 2026): no client read them, and each key follows from the task's ID, the
  job's ID and the file's name (`artifact_key`, R5). An older consumer reads an outcome without them as one with none,
  and an older worker's outcome that holds them is still taken (R9).
- **D20** (M8) Done: M8 was deployed in four steps, built Dec 9 2026 (DESIGN.md, "Milestones"); the steps are in git.
- **D21** (M8) `FailureReason` gains `upload` (a `finished` job whose artifacts the worker couldn't write,
  [worker](worker.md) R20), `result_mismatch` (the result missing or not matching the outcome's hash,
  [orchestrator](orchestrator.md) R46) and `deleted` (the job's `FactoryJob` was deleted before its end,
  [orchestrator](orchestrator.md) R44). As D7 asks, the consumers take them before anything sends them (the
  orchestrator, and in a `JobOutcome` the operator too, D19), and the worker that sends `upload` in its `failed` and
  the orchestrator that records it run on one image; `version` stays 1 (Christian, Dec 8 2026). `upload` is also a
  `finished` job's result that the worker couldn't hand to its sidecar, or one above 512 KiB ([worker](worker.md)
  D48); a failed upload of `result.json` to S3 isn't one ([worker](worker.md) D48, R20).
- **D22** (M8) `JobObserved` gains the phase `Running`, for the operator's start report ([operator](operator.md)
  R17a); the `reason`s `Started` (the start report's), `Hung` (a liveness probe's kill, [operator](operator.md)
  R15) and `Deleted` ([operator](operator.md) R15b); and three optional fields, `pod` (the worker's pod),
  `started_at` (when its container started) and `outcome` (the worker's `JobOutcome`, when its termination
  message is one). The operator sends them and the orchestrator takes them; `version` stays 1 (R9) (Christian, Dec 8
  2026).
- **D23** (M8b) `JobObserved` gains `result`, optional, a string: the text the job's `JobResult` holds, which its
  worker's sidecar wrote from `result.json` ([worker](worker.md) D48, D49), sent by the operator in an end report
  whose outcome is a `finished` with `result_sha256` ([operator](operator.md) R17). The orchestrator takes the job's
  structured result from it, and checks its bytes in UTF-8 against the outcome's `result_sha256`
  ([orchestrator](orchestrator.md) D44, R46). `version` stays 1 (Christian, Dec 10 2026). Why a string: the hash
  covers `result.json`'s bytes, which an object parsed and written again on the way wouldn't keep.
- **D24** (M8b) Done: M8b was deployed in three steps, built Dec 11 2026 (DESIGN.md, "Milestones"); the steps are in
  git.
- **D25** (M9) The run call's shapes, `RunObserved` and `RunAnswer` (R22), are contracts as D17's are: models in
  `contracts.py`, their JSON Schemas generated with `make schemas`, and the operator's Java classes generated from them
  ([operator](operator.md) R22) (Christian, Dec 10 2026). The operator sends `RunObserved`, and the orchestrator
  serves the call. Why: the shapes keep one home in two languages, as the per-job call's do (D17).
- **D26** (M9) `Source` gains `kubectl`, the source of a run or a message made without one, with `kubectl` or another
  client of the cluster, which the orchestrator records so ([operator](operator.md) R23, R24;
  [orchestrator](orchestrator.md) R48, R50) (Christian, Dec 10 2026). A value added to a field is more than an added
  optional field, so as D7 asks, every reader of the record has it before anything records it; `version` stays 1.
  Why: a task's and a message's source stays one of the contracts' values, and one that no client of the API made says
  so.
- **D27** (M9) A task's status events are kept in the record: the orchestrator writes each `task_status` and
  `job_status`, with its `seq` (R16), into `status_events` ([store](store.md) R34) in the transaction of the change it
  reports ([orchestrator](orchestrator.md) D47, R54), and publishes none, and the API sends a followed task's status
  events from there ([api](api.md) D27, R30). The events keep their fields and their `seq`, so `srt` and the API's
  other clients stay as they are (Christian, Dec 10 2026). It replaces R17's "events are never stored" for the status
  events.
  Why: the orchestrator holds no broker connection ([orchestrator](orchestrator.md) D49), and a resource's status can't
  give each event its `seq`, since one write of it can stand for several changes.
- **D28** (M9) Done: M9 was deployed in six steps, built Dec 15 2026 (DESIGN.md, "Milestones"); the steps are in git.
  Its cleanup, which removed the commands (D29), was merged only when no task without a run was `running` or `waiting`
  and no job of such a task was `queued` or `running` (Christian, Dec 10 and 11 2026).
- **D29** (M9) Done: M9's cleanup removed the commands, their queue and the status events on the broker; M9 was built
  Dec 15 2026 (DESIGN.md, "Milestones"); the list is in git.
- **D30** (M10) The playbook call's shapes, `PlaybookObserved` and `PlaybookAnswer` (R23), are contracts as D17's and
  D25's are: models in `contracts.py`, their JSON Schemas generated with `make schemas`, and the operator's Java classes
  generated from them ([operator](operator.md) R22) (Christian, Dec 15 2026). The operator sends `PlaybookObserved`,
  and the orchestrator serves the call ([orchestrator](orchestrator.md) R57). Why: the shapes keep one home in two
  languages, as the other two calls' do.
- **D31** (M10) Done: M10 was deployed in five steps, built Dec 17 2026 (DESIGN.md, "Milestones"); the steps are in git.
- **D32** (M10) Done: M10's cleanup removed the playbook folders the chart mounted and their values; M10 was built Dec
  17 2026 (DESIGN.md, "Milestones"); the list is in git.
- **D33** (M11) No broker (Christian, Dec 17 2026): its names, the routing keys, the accounts, the AMQP properties and
  the dead letters go (R1 to R4, R5a, R6, R7), and so do the five job event models, `ThinkingDelta`, `TextDelta`,
  `ToolUse`, `ToolResult` and `ResultDelta`: a job's live output is its worker's log lines ([worker](worker.md) D52,
  R42), which are for people, not a contract. `Event` keeps `JobStatus` and `TaskStatus`, the status events the
  orchestrator records (D27) and the API streams ([api](api.md) D33), and `make schemas` gives the smaller
  `event.schema.json`. `version` stays 1: no component produces or consumes a job event, and every status event keeps
  its fields; `srt` prints an event that doesn't validate as an `[invalid event]` line and goes on (R8). Why: the
  broker had come to carry only the live output, best effort, while the API's start depended on it; the pod's log
  gives `kubectl logs` the same content with nothing more to run.
- **D34** (M11) Done: M11 was deployed in four steps and a step by hand, built Dec 18 2026 (DESIGN.md, "Milestones");
  the steps are in git.
- **D35** (M12) The workspace call's shapes, `WorkspaceObserved` and `WorkspaceAnswer` (R24), are contracts as D30's
  are: models in `contracts.py`, their JSON Schemas generated with `make schemas`, and the operator's Java classes
  generated from them ([operator](operator.md) R22). Two fields are added beside them: `RunAnswer`'s `workspace`, the
  name of the task's workspace (R22), and `ClaudeJob`'s `workspace`, the job's part of its workspace (R25). All of it
  is added and optional, so `version` stays 1 (R9) (Christian, Dec 20 2026). The operator sends `WorkspaceObserved`
  and reads `RunAnswer`'s `workspace`, and the orchestrator serves the call and fills both fields
  ([orchestrator](orchestrator.md) R64, R71). The name `workspace` was `ClaudeJob`'s until Nov 18 2026, with another
  shape (D15): a spec stored before then holds that field and doesn't validate as a `ClaudeJob`. Nothing validates
  one: the orchestrator validates only a `queued` job's spec ([orchestrator](orchestrator.md) R53); no job of a task
  without a run, as every task of that time is, was `queued` or `running` when the commands went (D28), and such a
  task takes no input ([api](api.md) D24); and R29's retry copies a spec without validating it
  ([orchestrator](orchestrator.md) R29). Why: the shapes keep one home in two languages, as the other
  three calls' do; and a job carries what it needs of its workspace, so a worker reads no mounted file and a retry runs
  with what its attempt 1 had.
- **D36** (M12) Done: M12 was deployed in five steps, built Dec 21 2026 (DESIGN.md, "Milestones"); the steps are in git.
- **D37** (M12) Done: M12's cleanup removed the chart's value `workspace`, its ConfigMap `factory-conf` and every
  reading of the files mounted from it; M12 was built Dec 21 2026 (DESIGN.md, "Milestones"); the list is in git.

## Requirements

### Names

- **R1** Removed (M11, D33): no broker, and no exchange or queue on it.
- **R2** Removed (M11, D33): no durable queue.
- **R3** Removed (M11, D33): nothing declares anything; the API, the orchestrator and the workers hold no broker
  connection.
- **R4** Removed (M11, D33): no routing keys; a task's status events come from the record (D27).
- **R4a** Removed (M9's cleanup, D29): no status event goes through the broker, so none carries the orchestrator's
  stamp; the API takes the status events from the record ([api](api.md) R30).
- **R5** S3: the bucket named by `FACTORY_S3_BUCKET` (eu-central-1). The keys are `sessions/<session id>.jsonl`,
  `sessions/<session id>/…`, `artifacts/<task id>/<job id>/<name>` and `inputs/<task id>/<message id>/<name>`, built by
  `session_key`, `session_dir_prefix`, `artifact_key` and `input_key` ([inputs](inputs.md) R6); `session_path` gives
  the path of a file of a session's directory, `<session id>/<relative>` normalised, or none for an empty path, one
  ending in `/` or one outside `<session id>/`. `project_dir_name` gives the directory under `~/.claude/projects/` that
  a session started in a working directory belongs to.
- **R5a** Removed (M11, D33): `contracts.py` holds no broker account.

### Messages

- **R6** Removed (M11, D33): no AMQP properties; the sync calls' shapes are JSON bodies (R19, R22, R23).
- **R7** Removed (M11, D33): nothing is published.
- **R8** A consumer validates every message against its model. A message that doesn't validate, has a `version` it
  doesn't know, or is of a type or kind it doesn't know, is refused and logged: the orchestrator answers such a call's
  body with 422 ([orchestrator](orchestrator.md) R43, R47, R57, R64), and the operator sends the call again at growing
  intervals ([operator](operator.md) R17, R27, R34, R39) until an orchestrator takes it (a start report until its end
  report takes its place, [operator](operator.md) R17a); the API drops such a status event
  ([api](api.md) R20).
- **R9** Consumers ignore fields they don't know, so an added optional field keeps `version` 1 and needs nothing else. An
  added message type, event kind or job kind keeps `version` 1 too, but its consumers are updated before anything sends
  it, since an older consumer refuses it (R8). Removing or renaming a required field, or changing what a field
  means, raises `version`, and the consumers of the old version change in the same MR. Removing an optional field
  keeps `version` 1: a message without it was valid already, so every consumer accepts one, and a consumer ignores the
  field in an older message. The decision that removes it says what an older consumer does with a message without it
  (D15).
- **R10** An input takes effect once: a run and a message that the run call brings are recorded under their resources'
  names, the task's and the message's IDs ([orchestrator](orchestrator.md) R48, R50), so a call that brings one again
  changes nothing.

### A job's lifecycle

- **R11** Removed (M8's cleanup): no `started`; a job's start is the operator's start report (R20;
  [orchestrator](orchestrator.md) R44).
- **R12** Removed (M8's cleanup): no heartbeats and no final message; the alive file and the outcome (R20).
- **R13** Removed (M8's cleanup): no lease; an end without an outcome makes a job that may have run lost (R21).
- **R14** A report for an attempt that is no longer the job's current one (it arrived after the job was declared lost
  and retried) is recorded and changes nothing.
- **R15** Removed (M8's cleanup): no `started`, so nothing flags an attempt started twice; `jobs.second_worker` keeps
  the earlier ones' ([store](store.md) R33).
- **R20** (M8, D18) A worker reads one job spec from its file ([worker](worker.md) R5) and, once it has validated it,
  writes its ready file ([worker](worker.md) D51); the operator reports the job's start once the worker's
  container is ready ([worker](worker.md) R38, [operator](operator.md) R17a). From its start the worker touches its
  alive file every 60 seconds, and at its end, after its uploads and its result's handover
  ([worker](worker.md) R39), it writes exactly one `JobOutcome` as its termination message ([worker](worker.md) R36,
  R37).
- **R21** (M8, D18) The operator reports each `FactoryJob`'s end, with the worker's `JobOutcome` when its termination
  message is one ([operator](operator.md) R17). An end with an outcome is the job's end; one without, other than
  `Deleted` (which fails the job), of a job that may have run, makes the job lost
  ([orchestrator](orchestrator.md) R44, D42).

### Events

- **R16** An event is a task's status event, `task_status` or `job_status`, from the orchestrator; there is no
  other stream (D33). Within a task's stream `seq` starts at 0 and grows by one,
  so a client can tell when it missed events.
- **R17** A task's status events are stored, in the record (D27), and not replayed: a client that reconnects
  gets the state from the API and the status events from its `status_seq` on ([api](api.md) R16, R30).
- **R18** Replaced by [worker](worker.md) R42 (M11): a job's live output is its worker's log lines, redacted and cut
  there.

### The sync call

- **R19** (M7, D17) The small sync call's request and answer ([orchestrator](orchestrator.md) R43):
  - `JobObserved`, which the operator sends: the `FactoryJob`'s `phase` (`Succeeded` or `Failed`, and
    `Running` for the start report), its `exit_code` (none when the worker container left none), its `reason`, one
    of a closed set ([operator](operator.md) R13 to R15b, R17a): `Completed`, `Error`, `OOMKilled`,
    `DeadlineExceeded`, `InvalidJobFile`, `TooManyRestarts`, `JobGone`, `Started`, `Hung` and `Deleted`;
    its `message` and its `restarts`; `pod`, `started_at` and `outcome` (D22); `result` (D23);
  - `JobObservedAnswer`, which the orchestrator gives: `recorded`, true once the report's unit has committed.

  R9's rules for changing a field hold for both, the operator being `JobObserved`'s producer and the orchestrator its
  consumer, and the other way for the answer.
- **R22** (M9, D25) The run call's request and answer ([orchestrator](orchestrator.md) R47, [operator](operator.md)
  R27):
  - `RunObserved`, which the operator sends for a `PlaybookRun`: its `uid`; its `spec` as the resource holds it, a
    `RunSpec` with the definition's field names ([operator](operator.md) R23); `deleted`, true once the run is being
    deleted ([operator](operator.md) R31); `messages`, its `RunMessage`s not yet `Accepted` or `Refused`, each with its
    `name`, `type`, `text`, `approved`, `files`, `source` and `created_at` ([operator](operator.md) R24); and
    `factory_jobs`: each of its `FactoryJob`s with its `name` and `phase`, and each create of one the cluster refused,
    with the `FactoryJob`'s `name` and `refused`, the API server's message ([operator](operator.md) R28);
  - `RunAnswer`, which the orchestrator gives: `recorded`, false in a refused answer, and otherwise true when the record
    holds the run's task after the call's unit, or the call said `deleted` and its unit has committed; `refused`, a
    refused run's reason, none otherwise, and a refused answer carries nothing else; the task's `state`, `phase`,
    `question` and `cost_usd`; `messages`, each message the call brought, with its `name`, its `verdict`, `accepted` or
    `refused`, and the `reason` of a refusal; `factory_jobs`, each `queued` job of the task whose `FactoryJob` the
    request didn't list, with its `FactoryJob`'s `name` and its `job`, the stored `ClaudeJob`; `deciding`, true
    while the task has a decision due; and `workspace`, the name of the task's workspace, the one the record
    holds on the task ([store](store.md) R44; [orchestrator](orchestrator.md) R71), none for a task without one and in
    a refused answer, from which the operator labels the run ([operator](operator.md) R42).

  `RunObserved`'s fields have plain JSON types, the ones the definitions give the resources' fields (strings, a boolean,
  numbers, lists and objects), and none of the contracts' constraints: no `Source` or `type` value list, no `InputFile`
  pattern, no size; and every field of `spec`, of a message and of a file is optional (absent or null) but
  `spec.playbook`, and a message's `name`, `type` and `created_at`, which the definition or the message's metadata
  always gives (a message carries no `run`: the call is its run's), so a value missing from a resource fails the
  orchestrator's checks, not the body's validation. So a body the operator builds from a resource the API server took
  always validates ([orchestrator](orchestrator.md) R47's 422 is for a body that isn't that shape), and every rule of
  the values is the orchestrator's, which refuses an input that breaks one ([orchestrator](orchestrator.md) R48, R50;
  [inputs](inputs.md) R23). `RunAnswer`'s `job` is an object in the JSON Schema, without its fields, so the operator's
  generated class keeps it whole, as `FactoryJob`'s `spec.job` is kept ([operator](operator.md) D5, R28).

  R9's rules for changing a field hold for both, as for R19's.
- **R23** (M10, D30) The playbook call's request and answer ([orchestrator](orchestrator.md) R57,
  [operator](operator.md) R34):
  - `PlaybookObserved`, which the operator sends for a `Playbook`: `files`, its `spec.files` as the resource holds it,
    an object of file name to text ([operator](operator.md) R32), which may be empty in a call that says `deleted`;
    and `deleted`, true once the `Playbook` is being deleted ([operator](operator.md) R36);
  - `PlaybookAnswer`, which the orchestrator gives once the call's unit has committed, so it carries no `recorded`:
    `ready`, true when the files passed the checks ([orchestrator](orchestrator.md) R58), false otherwise and in the
    answer to a call that says `deleted`; `playbook_version`, the version of the playbook ([playbooks](playbooks.md)
    R6) the orchestrator decides with for its name after the unit, none when none, whatever the name
    ([orchestrator](orchestrator.md) R59 to R61, D55); and `message`, the failed check's text, none when `ready` is
    true.
    As every call shape, it carries the contract's `version`, 1.

  `PlaybookObserved`'s fields have plain JSON types, as `RunObserved`'s (R22), and none of the playbooks' rules: no
  constraint on a file's name, its text or their number, which are the orchestrator's checks
  ([playbooks](playbooks.md) R5; [orchestrator](orchestrator.md) R58), so a body the operator builds from a `Playbook`
  the API server took always validates. R9's rules for changing a field hold for both, the operator being
  `PlaybookObserved`'s producer and the orchestrator its consumer, and the other way for the answer.
- **R24** (M12, D35) The workspace call's request and answer ([orchestrator](orchestrator.md) R64,
  [operator](operator.md) R39):
  - `WorkspaceObserved`, which the operator sends for a `Workspace`: `spec`, a `WorkspaceSpec`, the resource's spec
    as it holds it, with the definition's field names ([operator](operator.md) R37); and `deleted`, true once the
    `Workspace` is being deleted ([operator](operator.md) R41);
  - `WorkspaceSpec`: `repos`, an object of a target's name to its `WorkspaceRepo`; `contextRepos`, an object of a
    context repo's name to its `ContextRepo`, or none; `mcpServers`, an object of a server's name to its entry, an
    object of any fields, kept whole, or none; and `rules`, a text, or none. `WorkspaceRepo`: `url`; `context`, a list
    of names, or none; `mcpServers`, a list of names, or none. `ContextRepo`: `url`;
  - `WorkspaceAnswer`, which the orchestrator gives once the call's unit has committed, so it carries no `recorded`:
    `ready`, true when the spec passed the check ([orchestrator](orchestrator.md) R65), false otherwise and in the
    answer to a call that says `deleted`; `workspace_version`, the version of the workspace the orchestrator decides
    with for its name after the unit ([orchestrator](orchestrator.md) R66 to R68), none when none; `message`, the
    check's text ([orchestrator](orchestrator.md) R65), none when `ready` is true; and `repos`, `context_repos` and
    `mcp_servers`, integers, the numbers of entries of that version's `repos`, `contextRepos` and `mcpServers`, none
    when it has no version.
    As every call shape, it carries the contract's `version`, 1.

  `WorkspaceSpec`'s fields have plain JSON types, the ones the definition gives the resource's fields, and the
  definition's required fields, `repos` and each `url`, but none of the orchestrator's rules: no pattern, no minimum
  and no size, and no rule on an entry of `mcpServers`, which are the orchestrator's check
  ([orchestrator](orchestrator.md) R65), so a body the operator builds from a `Workspace` the API server took always
  validates. R9's rules for changing a field hold for both, the operator being `WorkspaceObserved`'s producer and the
  orchestrator its consumer, and the other way for the answer.

### The job's workspace

- **R25** (M12, D35) `ClaudeJob`'s `workspace`, optional, a `JobWorkspace`: the job's part of the workspace that has
  its repo as a target ([orchestrator](orchestrator.md) R70, D59), which the render writes into the spec
  ([playbooks](playbooks.md) D65) and the worker reads ([worker](worker.md) R43):
  - `name`, the workspace's name, and `version`, its version ([orchestrator](orchestrator.md) R66);
  - `url`, the clone URL of the job's repo;
  - `context`, the repo's context repos in its list's order, each a `JobContextRepo` with its `name` and its `url`;
  - `mcp_servers`, an object of each server the spec's `tools.mcp_servers` names to its entry in the workspace's
    catalog, an object of any fields, kept whole;
  - `rules`, the workspace's rules, a text, `""` when it has none.

  `name` and each context repo's `name` match `NAME_PATTERN`, as the job's `repo` does, since a context repo's name is
  a directory's ([worker](worker.md) R33); `version` is 64 lower-case hex digits. A spec without it is valid, but the
  worker refuses one ([worker](worker.md) D54); the field stays optional, so that a stored spec without it still
  validates (R9). Its JSON counts towards the spec's 256 KiB ([api](api.md) D22).

## Not in scope

- The database tables and the API endpoints (M2's specs); the playbook and template format
  ([playbooks](playbooks.md)).
- `command` jobs and their fields (later, D5).
- (M12) Secrets per workspace, and a field naming the variables a catalog entry needs: an entry names a secret as a
  variable of the workers' environment in its own text ([worker](worker.md) D31).

## Open checks

- **O1** Answered (Nov 2 2026: one event per delta wasn't too chatty), and moot since M11: the job events it measured
  went (D33).

## Acceptance

- **A1** `tests/test_factory_contracts.py`, `tests/test_factory_api.py`: D3, D29 and D33 (`Event`'s two kinds, the
  schemas current), offline.
- **A2** Removed (M8's cleanup): R11 and R12 went; A5 tests R20 on the worker's side.
- **A3** `tests/test_factory_contracts.py`: R19 and D17, the schemas in [schemas/](schemas/) current, offline.
- **A4** (M8) `tests/test_factory_contracts.py`: R19, D19, D21 and D22, the schemas current, offline.
- **A5** (M8) `tests/test_factory_worker_job.py`, `tests/test_factory_worker_outcome.py`: R20 on the worker's side,
  offline.
- **A6** (M8b) `tests/test_factory_contracts.py`: R19's `result` and D23, the schemas current, offline.
- **A7** (M9) `tests/test_factory_contracts.py`: R22, D25 and D26, the schemas current, offline.
- **A8** (M10) `tests/test_factory_contracts.py`: R23 and D30, the schemas current, offline.
- **A9** (M12) `tests/test_factory_contracts.py`: R22's `workspace`, R24, R25 and D35, the schemas in
  [schemas/](schemas/) current (`make schemas`), offline.
- **I1** Removed (M11, D33): no `factory.dead-letters`.
- **I2** Removed (M11, D33): no broker accounts.

## Stops

- A change that needs `version` 2.
- A contract change that contradicts DESIGN.md.
