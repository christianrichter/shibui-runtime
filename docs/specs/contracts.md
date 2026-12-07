# Contracts

- **Milestone:** every milestone; first used by M1; M7 (no jobs queue, the sync call's shapes).
- **Status:** its row in [README.md](README.md) ("The specs").
- **Code:** `src/shibui_runtime/factory/contracts.py` (the fields, the names, the queue arguments, the AMQP properties),
  [schemas/](schemas/) (the JSON Schemas generated from it by `src/shibui_runtime/factory/schemas.py` with
  `make schemas`; `tests/test_factory_contracts.py` fails when they are stale).

## The task

The messages between the API, the orchestrator and the workers, the shapes of the operator's sync call with the
orchestrator (M7), and the names they use on the broker and in S3. Every component depends on them, so they come
first, and their fields live in code. This document holds the rules the code
can't express: how messages move, when they are acknowledged, how they may change.

## Decisions

- **D1** A message carries IDs and what one step needs, never a task's accumulated state; Postgres is the only record
  (Christian, Nov 1 2026; DESIGN.md "Messages and state").
- **D2** Replaced by D16 (M7, Dec 7 2026): a job reaches its worker as a file, and there is no job message to
  acknowledge; the worker still runs a job only once the broker has confirmed `started` (R11).
- **D3** The fields are defined in code; the JSON Schemas are generated from it and a test keeps them current
  (Christian, Nov 1 2026, with the spec approach).
- **D4** The names on the broker carry a `factory.` prefix, which kept them apart from the old pipeline's while both
  shared a broker; the old pipeline is deleted, and the prefix stays (proposed with this spec; Christian, Nov 2 2026).
- **D5** One job kind for now, `claude`. `command` jobs come with a pool on a node outside the cluster (M6) as an added
  variant (proposed with this spec; Christian, Nov 2 2026).
- **D6** Classic queues, not quorum queues: one broker node, and a quorum queue's delivery limit would add a second
  retry rule next to the orchestrator's (proposed with this spec; Christian, Nov 2 2026).
- **D7** (M3) `FailureReason` gains `cancelled`: a job its worker stopped because its task was cancelled
  ([worker](worker.md) D20, R30). A value added to a field is more than an added optional field, so it needed
  Christian's go; it keeps `version` 1, and as R9 asks of an added kind, its consumer, the orchestrator, takes it
  before any worker sends it: both change in the same MR and run on the same image (Christian, Nov 3 2026).
- **D8** Removed (Nov 18 2026): `ClaudeJob`'s `workspace` went (D15).
- **D9** (M3) `ToolPolicy` gains `credentials`, optional, default `true`: `false` runs the job without the GitLab and
  GitHub tokens ([worker](worker.md) D22, R32). An added optional field: `version` 1, nothing else (R9) (Christian, Nov
  3 2026, for the review job, after the spec check: a job with Bash and the tokens gets past any deny list).
- **D10** `JobFinished`'s `cost_usd` becomes optional, default none, as `JobFailed`'s is: a `success` result event
  without `total_cost_usd` gave a `finished` with 0.0, which the orchestrator recorded as the session's total. A field
  made optional is more than an added one, so, as D7 asks, its consumer, the orchestrator, takes it before any worker
  sends it: it already takes a final message without a cost ([orchestrator](orchestrator.md) R18), and both change in
  the same MR and run on the same image. It keeps `version` 1, and a float still validates, so messages already queued
  are unaffected (Christian, Nov 4 2026).
- **D11** Workers publish their results to an exchange of their own, declare only their status queue and have a broker
  account of their own (Christian, Nov 5 2026). A job can read the worker's login ([worker](worker.md) D18), so what that login allows,
  a job can do. Publishing through the default exchange takes write on `amq.default`, RabbitMQ's name for it in its
  checks, and that reaches every queue: a `Cancel`, which needs only a task ID, on `factory.commands`, or a forged job on
  `factory.jobs.default`. Declaring takes `configure`, which also allows `queue.delete`. So `factory.results-in` takes
  the results, under a name other than the queue's, so that a write pattern can match the exchange and not the queue.
  It changes no message, and `version` stays 1. Accounts per service or per job stay out: the other services'
  password reaches no job (R5a), and an account per job would have to be made and removed for every job.
- **D12** Only the orchestrator's task and job statuses count, and the broker vouches for who sent one (R4a; Christian,
  Nov 5 2026). Permissions can't say it: the worker needs `configure` for its status queue, RabbitMQ's patterns don't
  tell queues from exchanges, so a job can declare an exchange under the same name and bind it into `factory.events`,
  and a topic permission is checked only at the exchange a message is published to. And a body can claim
  any kind under any routing key. Validated `user_id` closes both, since RabbitMQ refuses a `user_id` that isn't the
  sender's login. An exchange for statuses that workers may only read would also stop R5a's replay, at the price of a
  second binding per followed task in the API and of the consumers still telling the two apart; not now.
- **D13** A new job event kind, `tool_result`: `ToolResult`, with `name` (the tool's, from its tool use), `is_error`
  and `preview` (the result's text, at most 2,000 characters), one per tool result in Claude Code's stream
  ([worker](worker.md) R16), so that a job's live stream shows what each tool returned, not only its call (Christian,
  Nov 15 2026). An added event kind keeps `version` 1 (R9), and its consumers take it before any worker sends
  it: the API relays any `Event` unchanged ([api](api.md) R20) and runs on the workers' image, and `srt` and the TUI
  print it as one line ([clients](clients.md) D16). An `srt` or a TUI older than this change prints an
  `[invalid event]` line and a gap in `seq` for it, and goes on.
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
  2026; it replaces D2). Until M7's cleanup the queue and that read stay ([orchestrator](orchestrator.md) D40). The
  `ClaudeJob` keeps its fields and `version` 1: it is the content of the file and of the `FactoryJob`'s `spec.job`.
- **D17** (M7) The small sync call's shapes are contracts like the messages: models in `contracts.py`, their JSON
  Schemas generated with `make schemas`, and the operator's Java classes generated from those schemas
  ([operator](operator.md) R22), so the shapes keep one home in two languages (Christian, Dec 6 2026). They come into
  `contracts.py` with the operator's MR, their first consumer (Christian, Dec 7 2026).

## Requirements

### Names

- **R1** The broker:

  | Name | Kind | Carries |
  |---|---|---|
  | `factory.commands` | durable classic queue | commands, API to orchestrator |
  | `factory.results` | durable classic queue | `started`, `heartbeat`, `finished`, `failed`, workers to orchestrator, through `factory.results-in` |
  | `factory.results-in` | durable fanout exchange, bound to `factory.results` and nothing else | what a worker publishes its results to (D11) |
  | `factory.events` | durable topic exchange | events, workers and orchestrator to each API instance's own queue |
  | `factory.dlx`, `factory.dead-letters` | durable fanout exchange, durable classic queue | messages no consumer could take |

  The functions in `contracts.py` build the names (`job_event_key`, `task_status_key`, `events_key`). The jobs queues,
  `factory.jobs.<pool>`, go with M7 (D16).
- **R2** Every durable queue but `factory.dead-letters` is declared with `DURABLE_QUEUE_ARGUMENTS`: classic, dead-lettering
  to `factory.dlx`, with no TTL and no length limit.
- **R3** The orchestrator and the API declare, at start, the queues and exchanges they use, and also `factory.dlx` and
  `factory.dead-letters` bound to it. Declaring is idempotent; different arguments fail loudly, and that failure is
  wanted. A worker declares only its own status queue ([worker](worker.md) R30): it looks up `factory.results-in`
  and `factory.events`, and a missing one fails its start ([worker](worker.md) R2).
- **R4** Routing keys on `factory.events`: a worker publishes a job's events under `task.<task id>.job.<job id>.<kind>`;
  the orchestrator publishes a task's status events, `task_status` and `job_status`, under `task.<task id>.status`. A
  client that follows a task binds `task.<task id>.#`; from M3 a worker binds its own task's `task.<task id>.status`,
  for a cancel ([worker](worker.md) R30).
- **R4a** A status event counts only when its AMQP `user_id` is `ORCHESTRATOR_USER`, `admin`, the account the orchestrator
  connects with, which it checks at its start (D12). The orchestrator sets `user_id` on every status event; the API and
  the worker drop a `task_status` or `job_status` without it and log that ([api](api.md) R20, [worker](worker.md) R30).
  So the stamp proves that the sender holds the admin password, which no job does (R5a): the API holds it too, and
  only the orchestrator publishes a status.
- **R5** S3: the bucket named by `FACTORY_S3_BUCKET` (eu-central-1). The keys are `sessions/<session id>.jsonl`,
  `sessions/<session id>/…`, `artifacts/<task id>/<job id>/<name>` and `inputs/<task id>/<message id>/<name>`, built by
  `session_key`, `session_dir_prefix`, `artifact_key` and `input_key` ([inputs](inputs.md) R6). `project_dir_name`
  gives the directory under `~/.claude/projects/` that a session started in a working directory belongs to.
- **R5a** The broker's accounts. `admin` is for the API and the orchestrator; its password comes from
  `docker/.env` ([RUNTIME.md](../RUNTIME.md)), through the Secret made from it ([k8s](k8s.md) R9), and never from
  `.env.docker`, which every job gets. It is the Erlang cookie too: RabbitMQ's distribution port answers every pod, and
  the cookie it generates is short. `factory-worker` is for the workers: no tags, so it can't log in to the management
  API, made by the orchestrator ([orchestrator](orchestrator.md) R45). Its password, in the worker's Job template, is
  no secret: a job
  can read it, and the permissions are what limit it. Those are
  `WORKER_*` in `contracts.py`:
  - configure: queues and exchanges named `factory.worker.*`, for its status queue ([worker](worker.md) D23);
  - write: `factory.results-in`, `factory.events` and `factory.worker.*`, for results, events and binding that queue;
  - read: `factory.events` and `factory.worker.*` (D16);
  - topic permissions on `factory.events`: publishing R4's job event keys, and binding R4's status keys, so that
    `task.<task id>.#` is the API's alone. The binding limit holds; the publishing limit only stops the direct way (D12),
    and R4a is what stops a forged status.

  What that leaves a job holding the login:
  - it can send a result or a job event for a task or job whose IDs it knows, which a stream shows;
  - it can follow the status of a task whose ID it knows, questions included;
  - it can replay such a status later, unchanged and still stamped, by dead-lettering it back onto `factory.events`, so
    followers can see an old state; a `cancelled` exists only for a task that is over, so this can't stop a job;
  - it can leave behind what nothing removes: queues and exchanges named `factory.worker.*`, durable ones too, which could
    fill the broker's disk, and bindings between the factory's exchanges (`factory.events` into `factory.results-in`
    fills `factory.dead-letters`);
  - it can read RabbitMQ's metrics on port 15692, which has no login: queue names and depths;
  - it can load the factory: the account has no limit on connections or messages, and each forged status the API drops
    writes a log line. The account limits what a job may do, not how much of it.

  It can't put anything on `factory.commands`, take or purge a job, make up a status that counts, read another queue
  or a job's events, or delete the factory's queues.

### Messages

- **R6** A message is one JSON object in UTF-8. Its AMQP properties come from `amqp_properties()`: `content_type`
  `application/json`; `type` from the message's discriminator (a result's or command's `type`, an event's `kind`);
  `message_id` as the `message_id` of a result message, the `command_id` of a command, and none for an event.
- **R7** Messages on durable queues are persistent and published with publisher confirms. Events are transient and
  published without confirms.
- **R8** A consumer validates every message against its model. A message that doesn't validate, has a `version` it
  doesn't know, or is of a type or kind it doesn't know, is rejected without requeue, so it lands in
  `factory.dead-letters`, and is logged. It is never retried.
- **R9** Consumers ignore fields they don't know, so an added optional field keeps `version` 1 and needs nothing else. An
  added message type, event kind or job kind keeps `version` 1 too, but its consumers are updated before anything sends
  it, since an older consumer dead-letters it (R8). Removing or renaming a required field, or changing what a field
  means, raises `version`, and the consumers of the old version change in the same MR. Removing an optional field
  keeps `version` 1: a message without it was valid already, so every consumer accepts one, and a consumer ignores the
  field in an older message. The decision that removes it says what an older consumer does with a message without it
  (D15).
- **R10** A message takes effect once. The orchestrator records the IDs of the messages it processed (`message_id`,
  `command_id`) and ignores a repeat.

### A job's lifecycle

- **R11** A worker reads one job spec from its file ([worker](worker.md) R5), publishes `started` and waits for the
  broker's confirm. Without the confirm it exits without running the job ([worker](worker.md) R7), and the operator
  gives it a new pod ([operator](operator.md) R11).
- **R12** From the confirm of `started` until its final message is out, the worker publishes `heartbeat` at the interval
  it reported in `started` (`heartbeat_s`, 60 seconds by default), and at the end exactly one of `finished` and
  `failed`. A heartbeat can arrive after the attempt's final message: the worker sends them until the final message is
  confirmed, and a confirm can be lost after the message arrived. It changes no state ([orchestrator](orchestrator.md)
  R14) (Christian, Nov 2 2026).
- **R13** A job whose lease runs out before its `finished` or `failed` arrives is lost. The orchestrator's spec (M2) sets
  the lease; it is at least three of the job's `heartbeat_s`.
- **R14** A message for an attempt that is no longer the job's current one (it arrived after the job was declared lost
  and retried) is recorded and changes nothing.
- **R15** Two `started` for the same attempt mean that two workers started it: since M7, a worker whose `started`
  arrived though its confirm was lost exited without running the job ([worker](worker.md) R7), and the new pod the
  operator gave it (R11) ran it. The orchestrator records the second worker
  and, unless the task has ended, puts it into waiting with the question for Christian ([orchestrator](orchestrator.md)
  R13).

### Events

- **R16** An event belongs to one stream: a job attempt's events, from its worker, or a task's status events, from the
  orchestrator. Within its stream `seq` starts at 0 and grows by one, so a client can tell when it missed events.
- **R17** Events are never stored. A client that reconnects gets the state from the API and the live stream from then
  on.
- **R18** Workers forward deltas as they arrive, one event per delta, which isn't too chatty (O1: with two clients on a
  long run none lagged more than a second behind the worker's `sent_at`, and the API stayed below 20 % of a core,
  Nov 2 2026). The worker redacts every job event ([worker](worker.md) D34), then
  cuts `tool_use`'s input, as JSON, and `tool_result`'s text at 2,000 characters (D13).

### The sync call

- **R19** (M7, D17) The small sync call's request and answer ([orchestrator](orchestrator.md) R43):
  - `JobObserved`, which the operator sends: the `FactoryJob`'s `phase` (`Succeeded` or `Failed`), its `exit_code`
    (none when the worker container left none), its `reason`, one of a closed set ([operator](operator.md) R13 to
    R15a): `Completed`, `Error`, `OOMKilled`, `DeadlineExceeded`, `InvalidJobFile`, `TooManyRestarts`, `JobGone`; its
    `message` and its `restarts`;
  - `JobObservedAnswer`, which the orchestrator gives: `recorded`, true once the report's unit has committed.

  R9's rules for changing a field hold for both, the operator being `JobObserved`'s producer and the orchestrator its
  consumer, and the other way for the answer.

## Not in scope

- The database tables and the API endpoints (M2's specs); the playbook and template format
  ([playbooks](playbooks.md)).
- `command` jobs and their fields (M6).

## Open checks

- **O1** Answered: see R18 ([clients](clients.md) I1).

## Acceptance

- **A1** `tests/test_factory_contracts.py`, `tests/test_factory_api.py`, `tests/test_factory_worker_broker.py`,
  `tests/test_factory_orchestrator.py`: R1, R4a, R5a, R18, D3 and D13, offline.
- **A2** `tests/test_factory_worker_job.py`, `tests/test_factory_worker_broker.py`,
  `tests/test_factory_worker_start.py`: R11 and R12 on the worker's side, offline.
- **A3** `tests/test_factory_contracts.py`: R19 and D17, the schemas in [schemas/](schemas/) current, offline.
- **I1** (M1) A job spec with `version` 2 lands in `factory.dead-letters`.
- **I2** R5a on a real RabbitMQ 4.4, by hand: the account refused for the default
  exchange, `amq.direct`, `amq.topic`, a task status, the binding keys `#`, `task.#` and `task.<id>.job.#`, reading the
  commands, results and dead-letter queues, deleting queues, declaring outside its prefix, a dead-letter or alternate
  route to the default exchange or `amq.direct`, binding `factory.commands`, reading `task.#` through an exchange of its
  own, `user_id` set to `admin`, and the management API; and `AmqpBroker`'s whole path working, also after a broker
  restart, with `admin` unaffected by the worker's topic permissions; and over AMQP 1.0, which the port serves too, the
  same refusals.

## Stops

- A change that needs `version` 2.
- A contract change that contradicts DESIGN.md.
