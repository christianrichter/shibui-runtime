# Contracts

- **Milestone:** every milestone; first used by M1.
- **Status:** implemented, Nov 2 2026: `contracts.py`, written with the specs (!60, Nov 1 2026) and extended by M1's
  worker (!62) and M2's specs (!65), used by M1's and M2's integration runs (!63, !67); the draft of Nov 2 was checked
  by a fresh session the same day, its findings fixed. M3's D7 to D9 (Nov 3 2026) implemented the same day: in
  `contracts.py` with !70, used by the integration runs of !73. D10 implemented, Nov 4 2026.
- **Code:** `src/shibui_runtime/factory/contracts.py` (the fields, the names, the queue arguments, the AMQP
  properties), [schemas/](schemas/) (the JSON Schemas generated from it with `make schemas`;
  `tests/test_factory_contracts.py` fails when they are stale).

## The task

The messages between the API, the orchestrator and the workers, and the names they use on the broker and in S3. Every
component depends on them, so they come first, and their fields live in code. This document holds the rules the code
can't express: how messages move, when they are acknowledged, how they may change.

## Decisions

- **D1** A message carries IDs and what one step needs, never a task's accumulated state; Postgres is the only record
  (Christian, Nov 1 2026; DESIGN.md "Messages and state").
- **D2** A job message is acknowledged when its job starts, once the broker has confirmed `started` (Christian, Nov 1
  2026).
- **D3** The fields are defined in code; the JSON Schemas are generated from it and a test keeps them current
  (Christian, Nov 1 2026, with the spec approach).
- **D4** The names on the broker carry a `factory.` prefix, so the factory can share a broker with today's pipeline
  until M2 switches that off (proposed with this spec; Christian, Nov 2 2026). The old pipeline was deleted after M1,
  the same day; the prefix stays.
- **D5** One job kind for now, `claude`. `command` jobs come with the 5950x pool (M6) as an added variant (proposed with
  this spec; Christian, Nov 2 2026).
- **D6** Classic queues, not quorum queues: one broker node, and a quorum queue's delivery limit would add a second
  retry rule next to the orchestrator's (proposed with this spec; Christian, Nov 2 2026).
- **D7** (M3) `FailureReason` gains `cancelled`: a job its worker stopped because its task was cancelled
  ([worker](worker.md) D20, R30). A value added to a field is more than an added optional field, so it needed
  Christian's go; it keeps `version` 1, and as R9 asks of an added kind, its consumer, the orchestrator, takes it
  before any worker sends it: both change in the same MR and run on the same image (Christian, Nov 3 2026).
- **D8** (M3) `ClaudeJob` gains `workspace`, optional: the shibuihq `commit` the orchestrator pinned for the task and
  the `path` of the shared rules file in it ([orchestrator](orchestrator.md) R39, [worker](worker.md) R31). An added
  optional field: `version` 1, nothing else (R9) (Christian, Nov 3 2026, as `workspace_commit`; the path joined it while
  the spec was written, so that a task's commit and the file's path can't disagree after a rename in shibuihq).
- **D9** (M3) `ToolPolicy` gains `credentials`, optional, default `true`: `false` runs the job without the GitLab and
  GitHub tokens ([worker](worker.md) D22, R32). An added optional field: `version` 1, nothing else (R9) (Christian, Nov
  3 2026, for the review job, after the spec check found that a job with Bash and the tokens gets past any deny list).
- **D10** `JobFinished`'s `cost_usd` becomes optional, default none, as `JobFailed`'s is: a `success` result event
  without `total_cost_usd` gave a `finished` with 0.0, which the orchestrator recorded as the session's total. A field
  made optional is more than an added one, so, as D7 asks, its consumer, the orchestrator, takes it before any worker
  sends it: it already takes a final message without a cost ([orchestrator](orchestrator.md) R18), and both change in
  the same MR and run on the same image. It keeps `version` 1, and a float still validates, so messages already queued
  are unaffected (Christian, Nov 4 2026).

## Requirements

### Names

- **R1** The broker:

  | Name | Kind | Carries |
  |---|---|---|
  | `factory.commands` | durable classic queue | commands, API to orchestrator |
  | `factory.jobs.<pool>` | durable classic queue, one per pool (`default` first) | job specs, orchestrator to workers |
  | `factory.results` | durable classic queue | `started`, `heartbeat`, `finished`, `failed`, workers to orchestrator |
  | `factory.events` | durable topic exchange | events, workers and orchestrator to each API instance's own queue |
  | `factory.dlx`, `factory.dead-letters` | durable fanout exchange, durable classic queue | messages no consumer could take |

  The functions in `contracts.py` build the names (`jobs_queue`, `job_event_key`, `task_status_key`).
- **R2** Every durable queue but `factory.dead-letters` is declared with `DURABLE_QUEUE_ARGUMENTS`: classic, dead-lettering
  to `factory.dlx`, with no TTL and no length limit.
- **R3** Every component declares, at start, the queues and exchanges it uses, and also `factory.dlx` and
  `factory.dead-letters` bound to it. Declaring is idempotent; different arguments fail loudly, and that failure is
  wanted.
- **R4** Routing keys on `factory.events`: a worker publishes a job's events under `task.<task id>.job.<job id>.<kind>`;
  the orchestrator publishes a task's status events, `task_status` and `job_status`, under `task.<task id>.status`. A
  client that follows a task binds `task.<task id>.#`; from M3 a worker binds its own task's `task.<task id>.status`,
  for a cancel ([worker](worker.md) R30).
- **R5** S3: the bucket named by `FACTORY_S3_BUCKET` (eu-central-1). The keys are `sessions/<session id>.jsonl`,
  `sessions/<session id>/…` and `artifacts/<task id>/<job id>/<name>`, built by `session_key`, `session_dir_prefix` and
  `artifact_key`. `project_dir_name` gives the directory under `~/.claude/projects/` that a session started in a
  working directory belongs to.

### Messages

- **R6** A message is one JSON object in UTF-8. Its AMQP properties come from `amqp_properties()`: `content_type`
  `application/json`; `type` from the message's discriminator (a job's `kind`, a result's or command's `type`, an
  event's `kind`); `message_id` as `<job id>:<attempt>` for a job spec, the `message_id` of a result message, the
  `command_id` of a command, and none for an event.
- **R7** Messages on durable queues are persistent and published with publisher confirms. Events are transient and
  published without confirms.
- **R8** A consumer validates every message against its model. A message that doesn't validate, has a `version` it
  doesn't know, or is of a type or kind it doesn't know, is rejected without requeue, so it lands in
  `factory.dead-letters`, and is logged. It is never retried.
- **R9** Consumers ignore fields they don't know, so an added optional field keeps `version` 1 and needs nothing else. An
  added message type, event kind or job kind keeps `version` 1 too, but its consumers are updated before anything sends
  it, since an older consumer dead-letters it (R8). Removing or renaming a field, or changing what it means, raises
  `version`, and the consumers of the old version change in the same MR.
- **R10** A message takes effect once. The orchestrator records the IDs of the messages it processed (`message_id`,
  `command_id`) and ignores a repeat.

### A job's lifecycle

- **R11** A worker takes one job spec, publishes `started` and waits for the broker's confirm, then acknowledges the job
  message. Without the confirm it rejects the job message with requeue and exits without running the job.
- **R12** From the confirm of `started` until its final message is out, the worker publishes `heartbeat` at the interval
  it reported in `started` (`heartbeat_s`, 60 seconds by default), and at the end exactly one of `finished` and
  `failed`. A heartbeat can arrive after the attempt's final message: the worker sends them until the final message is
  confirmed, and a confirm can be lost after the message arrived. It changes no state; the orchestrator records when it
  arrived, which tells that the second run of a job started twice is still going ([orchestrator](orchestrator.md) R14,
  R19b) (Christian, Nov 2 2026, from the review of the worker; reworded with M2's spec, Christian, the same day).
- **R13** A job whose lease runs out before its `finished` or `failed` arrives is lost. The orchestrator's spec (M2) sets
  the lease; it is at least three of the job's `heartbeat_s`.
- **R14** A message for an attempt that is no longer the job's current one (it arrived after the job was declared lost
  and retried) is recorded and changes nothing.
- **R15** Two `started` for the same attempt mean a worker died between the confirm and its acknowledgement and another
  worker ran the job too. The orchestrator records it and puts the task into waiting, with the question for Christian.

### Events

- **R16** An event belongs to one stream: a job attempt's events, from its worker, or a task's status events, from the
  orchestrator. Within its stream `seq` starts at 0 and grows by one, so a client can tell when it missed events.
- **R17** Events are never stored. A client that reconnects gets the state from the API and the live stream from then
  on.
- **R18** Workers forward deltas as they arrive; `tool_use` carries the tool's input as JSON, cut at 2,000 characters.

## Not in scope

- The database tables and the API endpoints (M2's specs); the playbook and template format
  ([playbooks](playbooks.md)).
- `command` jobs and their fields (M6).

## Open checks

- **O1** Whether one event per delta is too chatty with several clients on a long run. If it is, workers batch deltas
  per 100 ms (changes R18). Checked in M2 with two clients. **Answered ([clients](clients.md) O1, I1, Nov 2 2026): it
  isn't;** R18 stays.

## Acceptance

- **A1** (CI) `tests/test_factory_contracts.py`: the models' rules, the names, the queue arguments, the AMQP properties,
  the S3 keys, the session directory names, and the committed schemas equal the generated ones.
- **A2** (CI, M1) The worker's tests show R11 and R12 with a stubbed broker.
- **I1** (M1) A job spec with `version` 2 lands in `factory.dead-letters`.

## Stops

- A change that needs `version` 2.
- A contract change that contradicts DESIGN.md.
