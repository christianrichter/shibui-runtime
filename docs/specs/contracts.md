# Contracts

- **Milestone:** every milestone; first used by M1; M7 (no jobs queue, the sync call's shapes); M8 (a job's
  outcome as its termination message, its start and end through the sync call, no results queue); M8b (a job's
  structured result through the operator's end report, not S3); M9 (the run call's shapes, the status events in the
  record, and from its cleanup no commands); M10 (the playbook call's shapes, and M10's steps).
- **Status:** its row in [README.md](README.md) ("The specs").
- **Code:** `src/shibui_runtime/factory/contracts.py` (the fields, the names, the queue arguments, the AMQP properties),
  [schemas/](schemas/) (the JSON Schemas generated from it by `src/shibui_runtime/factory/schemas.py` with
  `make schemas`; `tests/test_factory_contracts.py` fails when they are stale).

## The task

The job events the workers publish and the status events the orchestrator records, the job spec, the shapes of the
operator's sync calls with the orchestrator (M7; from M9 the run call's too, from M10 the playbook call's), the worker's
outcome, which the operator reads from its pod (M8), the result the operator sends in its end report (M8b), and the
names they use on the broker and in S3. No command goes through the broker: a task and its inputs come as resources,
which the operator brings to the orchestrator in the run call (D28, D29). Every component depends on them, so they come
first, and their fields live in code. This document holds the rules the code can't express: how messages move, when they
are acknowledged, how they may change.

## Decisions

- **D1** A message carries IDs and what one step needs, never a task's accumulated state; Postgres is the only record
  (Christian, Nov 1 2026; DESIGN.md "Messages and state").
- **D2** Replaced by D16 (M7, Dec 7 2026): a job reaches its worker as a file, and there is no job message to
  acknowledge.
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
  password reaches no job (R5a), and an account per job would have to be made and removed for every job. The
  exchange goes with `factory.results` at M8's cleanup (D18, D20).
- **D12** Removed (M9's cleanup, D29): no status event goes through the broker; the API takes a task's status events
  from the record and drops every one the broker brings ([api](api.md) R30), so no stamp tells the orchestrator's
  apart (R4a).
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
  R17a); the orchestrator takes the structured result from the operator's end report (D23, from M8b) and checks it
  against the outcome's SHA-256 ([orchestrator](orchestrator.md) R46). `started`, `heartbeat`, `finished` and `failed`
  go, and with them `factory.results` and `factory.results-in` (D11), at M8's cleanup (D20). Why: a job's end has one
  source, its pod's status, which no worker can write for another job (a worker's container has no Kubernetes token,
  and from M8b its sidecar's may only patch `JobResult`s, [k8s](k8s.md) D42), while
  the workers' broker account can send a result for any job whose IDs it knows (R5a); and a result that another job
  changed (its `JobResult`, which any job's sidecar may patch, [k8s](k8s.md) D42) fails the hash.
- **D19** (M8) `JobOutcome` carries the fields of `JobFinished` and `JobFailed` (R12) but the message's own (`type`,
  `message_id`, `sent_at` and the IDs, which the pod names) and `result`, the structured output, which stays in the
  job's `result.json` ([worker](worker.md) R20), and from M8b's step 2 in its `JobResult` too (D23); and
  `claude_version`, which `started` carried, and for a `finished` `result_sha256`, the SHA-256 of `result.json` as
  the worker wrote it ([worker](worker.md) R36): `version` 1, `state` (`finished` or `failed`), `reason` (a `failed`'s
  `FailureReason`), `detail`,
  `session_id`, `cost_usd`, `own_cost_usd`, `num_turns`, `duration_s`,
  `artifact_keys`, `warnings`, `claude_version` and `result_sha256`. Its JSON is at most 3,072 bytes in UTF-8, which the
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
  so a value it doesn't know, a new `FailureReason`, is still an outcome to it (Christian, Dec 9 2026).
- **D20** (M8) M8 is deployed in four steps, each a factory task and its own MR, each consumer before what it
  consumes (R9) (Christian, Dec 8 2026):
  1. the worker writes its outcome (D19) and its ready and alive files, and the chart's worker template gets the
     probes that read them ([worker](worker.md) R36 to R38, D45 to D47; [k8s](k8s.md) R4, D41); `FailureReason`
     gains its values (D21);
  2. the orchestrator takes `JobObserved`'s added fields (D22), and a job's end from a report's outcome, with
     its access to S3 ([orchestrator](orchestrator.md) D42, D43, R1, R44, R46; [k8s](k8s.md) D35, R2, R10);
  3. the operator sends them, and holds each `FactoryJob` with a finalizer until its end is reported
     ([operator](operator.md) D21 to D23, R5, R15, R15b, R17 to R17b), with the changed definition applied by
     hand before its deploy ([operator](operator.md) D15);
  4. the cleanup: the worker no longer publishes `started`, `heartbeat`, `finished` or `failed`, the orchestrator
     takes a job's start from the operator's start report and no longer consumes `factory.results`, and every
     item these specs, DESIGN.md and OVERVIEW.md mark as holding until the cleanup goes, and the cleanup's MR
     description gives the commands that check the merge condition below; the orchestrator creates each
     `FactoryJob` with its finalizer ([orchestrator](orchestrator.md) R20), and an end without an outcome makes a job
     lost at once ([orchestrator](orchestrator.md) R44); after its deploy
     `factory.results` and `factory.results-in` are deleted by hand, as M7's empty jobs queue was, with the commands
     the cleanup writes into RUNTIME.md.

  Until the cleanup, the worker still publishes `started`, its heartbeats and its final message, and the orchestrator
  still keeps the lease, as the items marked so say. Steps 1 to 3 deploy while jobs run: each takes what the step before
  it sends, and sends nothing that step can't take. The cleanup is merged only when no `FactoryJob` is `Starting` or
  `Running` (Christian, Dec 8 2026), nor `Pending` or without a phase yet (`kubectl get fj`), and no job in the record
  is `running`, or `queued` with a lease or with its `FactoryJob` not yet created ([orchestrator](orchestrator.md) R21)
  (from the spec check, Dec 8 2026), so that no job is left to a lease the cleanup removes
  ([orchestrator](orchestrator.md) D37) and no worker of the image before it starts during its deploy and publishes
  `started` with a write the cleanup takes from the workers' account (R5a); a job stuck `queued` without a lease (its
  `FactoryJob` deleted before the operator saw it, [operator](operator.md) "Not in scope") doesn't hold it up. The
  orchestrator's log also shows its bucket check passed since its last start ([orchestrator](orchestrator.md) R1, D43;
  Christian, Dec 8 2026), so that a wrong S3 credential shows before the cleanup makes every `finished` job's end
  report read S3; when it shows none (a failed check, or a log that no longer holds the line), the credential is
  mended if the line names one, the orchestrator restarted, and its log looked at again. After the cleanup's deploy,
  its own orchestrator's line is looked at the same way: a failure there is mended the same way, and the operator's
  repeated reports then end the jobs ([operator](operator.md) R17). Accepted:
  a job that starts between the merge and the end of its deploy (CI's build and the deploy), a new task's or one that a
  reply, an approval or a decision already due starts, can run a worker of the image before it, whose `started` the
  cleanup's orchestrator no longer takes; that job may end lost, retried or decided as its template says
  ([orchestrator](orchestrator.md) R44), or, when its worker ended without an outcome before the deploy, stay `queued`
  or `running`, its task then cancelled by hand.
- **D21** (M8) `FailureReason` gains `upload` (a `finished` job whose artifacts the worker couldn't write,
  [worker](worker.md) R20), `result_mismatch` (the result missing or not matching the outcome's hash,
  [orchestrator](orchestrator.md) R46) and `deleted` (the job's `FactoryJob` was deleted before its end,
  [orchestrator](orchestrator.md) R44). As D7 asks, the consumers take them before anything sends them (the
  orchestrator, and in a `JobOutcome` the operator too, D19): step 1 (D20) brings them, with the worker that
  sends `upload` in its `failed` and the orchestrator that records it, on one image; `version` stays 1 (Christian,
  Dec 8 2026). From M8b's step 2 (D24) `upload` is also a `finished` job's result that the worker couldn't hand to
  its sidecar, or one above 512 KiB ([worker](worker.md) D48); a failed upload of `result.json` to S3 isn't one
  ([worker](worker.md) D48, R20).
- **D22** (M8) `JobObserved` gains the phase `Running`, for the operator's start report ([operator](operator.md)
  R17a); the `reason`s `Started` (the start report's), `Hung` (a liveness probe's kill, [operator](operator.md)
  R15) and `Deleted` ([operator](operator.md) R15b); and three optional fields, `pod` (the worker's pod),
  `started_at` (when its container started) and `outcome` (the worker's `JobOutcome`, when its termination
  message is one). The orchestrator takes them from step 2 (D20), the operator sends them from step 3; `version`
  stays 1 (R9) (Christian, Dec 8 2026).
- **D23** (M8b) `JobObserved` gains `result`, optional, a string: the text the job's `JobResult` holds, which its
  worker's sidecar wrote from `result.json` ([worker](worker.md) D48, D49), sent by the operator in an end report
  whose outcome is a `finished` with `result_sha256` ([operator](operator.md) R17). The orchestrator takes the job's
  structured result from it, and checks its bytes in UTF-8 against the outcome's `result_sha256`
  ([orchestrator](orchestrator.md) D44, R46). `version` stays 1 (Christian, Dec 10 2026). Why a string: the hash
  covers `result.json`'s bytes, which an object parsed and written again on the way wouldn't keep.
- **D24** (M8b) M8b is deployed in three steps, each a factory task and its own MR (Christian, Dec 10 2026):
  1. the operator creates each `FactoryJob`'s `JobResult`, reads it at the end and sends its text as `result` (D23),
     and refuses to start where its authorization allows everything ([operator](operator.md) D24, D25, R2, R2a, R8,
     R9, R17, R22; [k8s](k8s.md) R2), with the definition of `JobResult` applied by hand before its deploy
     ([operator](operator.md) D15); `JobObserved` gains `result`, which the orchestrator ignores until step 3 (R9);
  2. the worker hands a `finished` job's `result.json` to a sidecar, which writes it into the `JobResult`, and the
     chart's worker template gets the sidecar, its token and the workers' ServiceAccount and Role
     ([worker](worker.md) D48, D49, R36, R39, R40; [k8s](k8s.md) D42, R2, R4, R6); the orchestrator still reads S3;
  3. the cleanup: the orchestrator takes the result from the end report and reads nothing from S3, without its S3
     client, bucket, AWS settings and bucket check; the chart gives it no key of `factory-env-docker` and its
     ServiceAccount no AWS annotations; a failed upload of `result.json` is a warning again
     ([orchestrator](orchestrator.md) D43, D44, R1, R43, R46; [k8s](k8s.md) D35, R9, R10; [worker](worker.md)
     D47); and every item these specs, DESIGN.md, RUNTIME.md and OVERVIEW.md mark as holding until M8b's cleanup
     goes. It is merged after step 2's deploy, and only when every `FactoryJob` is `Reported` ([operator](operator.md)
     R17): none is `Pending`, `Starting` or `Running`, without a phase yet, or ended with its report not yet recorded.
     Its MR's description gives the command that checks it, so that no job a worker without a sidecar ran is recorded
     after it.

  Steps 1 and 2 deploy while jobs run: the orchestrator ignores step 1's `result` (R9), and an operator of step 1
  sends none while the `JobResult` holds no text, as without a sidecar. Why three steps, not D20's four, each consumer
  first: the orchestrator, the consumer, ignores the field until the cleanup, so it needs no S3 fallback that the
  cleanup would remove.
- **D25** (M9) The run call's shapes, `RunObserved` and `RunAnswer` (R22), are contracts as D17's are: models in
  `contracts.py`, their JSON Schemas generated with `make schemas`, and the operator's Java classes generated from them
  ([operator](operator.md) R22) (Christian, Dec 10 2026). They come into `contracts.py` with M9's first step, the
  operator's (D28), which sends `RunObserved`; the orchestrator, which serves the call, takes them in the second, and
  before the switch (D28's step 5) the API makes no run to call it for, only a run applied by hand
  ([operator](operator.md) I16) does. Why: the shapes keep one home in two languages, as the per-job call's do (D17).
- **D26** (M9) `Source` gains `kubectl`, the source of a run or a message made without one, with `kubectl` or another
  client of the cluster, which the orchestrator records so ([operator](operator.md) R23, R24;
  [orchestrator](orchestrator.md) R48, R50) (Christian, Dec 10 2026). A value added to a field is more than an added
  optional field, so as D7 asks, every reader of the record has it before anything records it: it comes with D28's step
  1, into the image every component runs from that step's deploy, while the orchestrator records runs from step 2 and
  the API makes them only from step 5; `version` stays 1. Why: a task's and a message's source stays one of the
  contracts' values, and one that no client of the API made says so.
- **D27** (M9) A task's status events are kept in the record: from D28's step 2 the orchestrator writes each
  `task_status` and `job_status`, with its `seq` (R16), into `status_events` ([store](store.md) R34) in the transaction
  of the change it reports ([orchestrator](orchestrator.md) D47, R54), and from step 3 the API sends a followed task's
  status events from there ([api](api.md) D27, R30); from the cleanup (D29) it publishes none. A job's events stay on
  the broker, never stored (R17). The events keep their fields and their `seq`, so `srt`, the TUI and the API's other
  clients stay as they are (Christian, Dec 10 2026). It replaces R17's "events are never stored" for the status events.
  Why: the orchestrator holds no broker connection ([orchestrator](orchestrator.md) D49), and a resource's status can't
  give each event its `seq`, since one write of it can stand for several changes.
- **D28** (M9) M9 is deployed in six steps, the fifth by hand and each other a factory task and its own MR (Christian,
  Dec 10 2026):
  1. the operator: the definitions of `PlaybookRun` and `RunMessage`, applied by hand before its deploy
     ([operator](operator.md) D15, [k8s](k8s.md) D45), and the run controller with its Role ([operator](operator.md)
     D26 to D31, R23 to R31; [k8s](k8s.md) R2); `RunObserved`, `RunAnswer` (D25) and `Source`'s `kubectl` (D26) come
     into `contracts.py`;
  2. the orchestrator: the run call, which records runs and messages ([orchestrator](orchestrator.md) D45, D46, D48 to
     D50, R47 to R56), the status events in the record (D27) and migration `0013` ([store](store.md) R34, R35); it
     still consumes `factory.commands`, publishes the status events and creates the `FactoryJob`s of a task without a
     run;
  3. the API: its write path to runs and messages behind `FACTORY_API_RUNS`, off by default ([api](api.md) D24, D25,
     D30, R27, R28; [k8s](k8s.md) D46), a task not yet recorded answered from its run ([api](api.md) D26, R29), the
     status stream from the record ([api](api.md) D27, R30), the workers' broker account ([api](api.md) D28, R31), which
     the orchestrator makes too until the cleanup, and its ServiceAccount, Role and Kubernetes client ([api](api.md)
     D29, R32; [k8s](k8s.md) D43); the Linear adapter's link that waits for its task's record ([linear](linear.md) D30),
     which must run before the switch;
  4. the worker: its stop on SIGTERM ([worker](worker.md) D50, R41) and the template's grace period
     ([k8s](k8s.md) D44);
  5. the switch, by hand: the deployment's `api.runs` set to true ([k8s](k8s.md) D46), then the integration runs
     ([operator](operator.md) I17 to I23);
  6. the cleanup (D29), with every item these specs, DESIGN.md, RUNTIME.md and OVERVIEW.md mark as holding until M9's
     cleanup.

  Steps 1 to 4 deploy while jobs run: the API makes no run before step 5, so their new paths carry nothing until then
  but a run applied by hand ([operator](operator.md) I16), and the operator of step 1 calls the run route only for a
  run, whose reconcile it retries until the orchestrator of step 2 serves the route. A task without a run keeps the
  commands' path until the cleanup ([orchestrator](orchestrator.md) D49, [api](api.md) D24), so the switch needs no
  quiet moment: a task in flight finishes on that path, its inputs through the outbox; and `api.runs` turned off again
  goes back, until the cleanup, as [api](api.md) D30 says. The cleanup is merged after step 5, and only when no task
  without a run is `running` or `waiting` and no job of such a task is `queued` or `running` (two queries of the
  record's `tasks.run_uid` and `jobs`, which RUNTIME.md gives), and `factory.commands` holds no message (`srt queues`)
  (Christian, Dec 10 and 11 2026); its MR's description gives the commands that check it, and they run again after its
  deploy. Why: after it nothing takes the inputs of a task without a run or creates its `FactoryJob`s, so one that runs
  or waits would stay so, while a `done` or `failed` one only refuses a reply ([api](api.md) D24); and a cancelled task
  without a run can keep a `queued` job or a `Pending` `FactoryJob`, whose worker no repeated `cancelled` stops after
  the cleanup ([orchestrator](orchestrator.md) R44), so it would run its whole job. Accepted (Christian, Dec 11 2026): a
  reply to a `done` task without a run sent between the merge and the end of its deploy goes through the old API's
  outbox, and its task's next job can stay `queued` for good, which the check after the deploy shows; a `FactoryJob` of
  such a task that runs is stopped by deleting it by hand ([operator](operator.md) R15b). After its deploy
  `factory.commands` is deleted by hand, as M7's jobs queue and M8's results queues were, with the commands in
  RUNTIME.md. Why this order: nothing goes through the new paths before step 5, so each step builds on the one before it
  (the orchestrator's call on the operator's shapes, the API's stream on the orchestrator's table), and the chart's
  parts go with the step that needs them, as M8b's did (D24).
- **D29** (M9) What goes at M9's cleanup, D28's step 6 (Christian, Dec 10 2026): the commands `TaskCreated`,
  `UserMessage`, `Approval` and `Cancel`, their queue `factory.commands` (R1), the API's outbox ([api](api.md) R13) and
  the orchestrator's consumer ([orchestrator](orchestrator.md) R1); the status events on the broker, which the
  orchestrator no longer publishes (D27), and with them R4's status key, R4a's stamp and the workers' binding of it;
  and the workers' account's rights but its write of job events (R5a), since a worker declares no status queue any
  more ([worker](worker.md) D51). What stays keeps its fields, so `version` stays 1, and a removed command has neither
  producer nor consumer after it. Why: the inputs come as resources ([api](api.md) D24), the orchestrator holds no
  broker connection ([orchestrator](orchestrator.md) D49), and a cancel reaches a worker as SIGTERM
  ([worker](worker.md) D50).
- **D30** (M10) The playbook call's shapes, `PlaybookObserved` and `PlaybookAnswer` (R23), are contracts as D17's and
  D25's are: models in `contracts.py`, their JSON Schemas generated with `make schemas`, and the operator's Java classes
  generated from them ([operator](operator.md) R22) (Christian, Dec 15 2026). They come into `contracts.py` with M10's
  first step, the operator's (D31), which sends `PlaybookObserved`; the orchestrator, which serves the call
  ([orchestrator](orchestrator.md) R57), takes them in the second, and until then the operator's call for a `Playbook`
  applied by hand fails and is tried again ([operator](operator.md) R34). Why: the shapes keep one home in two
  languages, as the other two calls' do.
- **D31** (M10) M10 is deployed in five steps, the fourth by hand and each other a factory task and its own MR
  (Christian, Dec 15 2026):
  1. the operator: the definition of `Playbook`, applied by hand before its deploy ([operator](operator.md) D15,
     [k8s](k8s.md) D48), and the `Playbook` controller with its Role ([operator](operator.md) D32 to D35, R32 to R36;
     [k8s](k8s.md) D47, R2); `PlaybookObserved` and `PlaybookAnswer` (D30) come into `contracts.py`;
  2. the orchestrator: the playbook call, which checks a `Playbook`'s files and records them, the playbooks recorded at
     its start and the versions on tasks and jobs ([orchestrator](orchestrator.md) D51 to D54, R57 to R63), and
     migration `0014` ([store](store.md) D17, R37 to R40); the workspace's folders the chart mounts still load, until
     the cleanup;
  3. the API: a workspace's playbook read from the record ([api](api.md) D31, D32, R33), and `srt playbook render`
     ([clients](clients.md) D20, R14);
  4. the switch, on a deployment, by hand: each playbook of its workspace applied as a `Playbook` from `srt playbook
     render`, `Ready` with its folder's version, and a task of it run, then the integration runs
     ([operator](operator.md) I24 to I28, [orchestrator](orchestrator.md) I24, I25); the deployment then applies
     `Playbook`s instead of its playbooks' ConfigMaps. Until the cleanup a new workspace playbook still needs its
     ConfigMap and its name in `workspace.playbooks` too, since `srt conf check --values` asks every folder to be named
     there ([clients](clients.md) R2) and the chart mounts every name it holds ([k8s](k8s.md) D35);
  5. the cleanup (D32), with every item these specs, DESIGN.md, RUNTIME.md and OVERVIEW.md mark as holding until M10's
     cleanup, and `charts/factory/Chart.yaml`'s `version` raised.

  Steps 1 to 3 deploy while jobs run: no `Playbook` exists before step 4 but one applied by hand, so their new paths
  carry nothing until then; the operator of step 1 calls the playbook route only for a `Playbook`, whose reconcile it
  retries until the orchestrator of step 2 serves the route; and until the cleanup the orchestrator and the API load
  the folders the chart mounts as before, a `Playbook` of a folder's name taking the folder's place
  ([orchestrator](orchestrator.md) D54, [api](api.md) D31). So the switch needs no quiet moment: a task in flight takes
  the `Playbook`'s version at its next decision, which is its folder's version when the files are the same
  ([playbooks](playbooks.md) R6). The cleanup is merged after step 4, and only when every name in the deployment's
  `workspace.playbooks` has a `Playbook` that is `Ready` and holds its folder's files, so its folder's version
  (the commands in [RUNTIME.md](../RUNTIME.md)) (Christian, Dec 15 2026). After its deploy the deployment's
  playbook ConfigMaps, `factory-playbook-<name>`, are deleted by hand, with the commands in RUNTIME.md. Why: after the
  cleanup the orchestrator and the API take a workspace's playbook only from the record, so a folder without its
  `Playbook` would go out of use at its deploy; and the ConfigMaps aren't the release's ([k8s](k8s.md) D35), so Helm
  leaves them. Why this order: each step builds on the one before it (the orchestrator's call on the operator's shapes,
  the API's read on the orchestrator's tables), as M9's did (D28).
- **D32** (M10) What goes at M10's cleanup, D31's step 5 (Christian, Dec 15 2026): the chart's values
  `workspace.playbooks` and `workspace.playbooksChecksum`, the mounts of the playbooks' ConfigMaps and the annotation
  `checksum/playbooks` of `api` and `orchestrator` ([k8s](k8s.md) D49); the workspace's playbook directory in the
  orchestrator's and the API's start, which then load the built-in playbooks from the image and a workspace's from the
  record alone ([playbooks](playbooks.md) R1, D61; [orchestrator](orchestrator.md) D54; [api](api.md) D31);
  `srt conf check --values`' check of `workspace.playbooks` ([clients](clients.md) R2); and every item these specs,
  DESIGN.md, RUNTIME.md and OVERVIEW.md mark as holding until M10's cleanup. No contract changes: `PlaybookObserved`
  and `PlaybookAnswer` stay as they are. Why: from the switch every workspace playbook is a `Playbook` (D31), and a
  folder mounted beside it would be a second home for it.

## Requirements

### Names

- **R1** The broker:

  | Name | Kind | Carries |
  |---|---|---|
  | `factory.events` | durable topic exchange | a job's events, workers to each API instance's own queue |
  | `factory.dlx`, `factory.dead-letters` | durable fanout exchange, durable classic queue | messages no consumer could take |

  The functions in `contracts.py` build the names (`job_event_key`, `events_key`). There are no jobs queues (D16), and
  no `factory.commands` (D29).
- **R2** Every durable queue but `factory.dead-letters` is declared with `DURABLE_QUEUE_ARGUMENTS`: classic, dead-lettering
  to `factory.dlx`, with no TTL and no length limit.
- **R3** The API declares, at start, the exchange it uses, `factory.events`, and also `factory.dlx` and
  `factory.dead-letters` bound to it; the orchestrator holds no broker connection ([orchestrator](orchestrator.md)
  D49). Declaring is idempotent; different arguments fail loudly, and that failure is wanted. A worker declares nothing
  ([worker](worker.md) D51): it looks up `factory.events`, and a missing one fails its start ([worker](worker.md) R2).
- **R4** Routing keys on `factory.events`: a worker publishes a job's events under
  `task.<task id>.job.<job id>.<kind>`. A client that follows a task, the API, binds `task.<task id>.job.#`
  ([api](api.md) R30); a task's status events come from the record (D27).
- **R4a** Removed (M9's cleanup, D29): no status event goes through the broker, so none carries the orchestrator's
  stamp; the API takes the status events from the record ([api](api.md) R30) and drops every one the broker brings.
- **R5** S3: the bucket named by `FACTORY_S3_BUCKET` (eu-central-1). The keys are `sessions/<session id>.jsonl`,
  `sessions/<session id>/…`, `artifacts/<task id>/<job id>/<name>` and `inputs/<task id>/<message id>/<name>`, built by
  `session_key`, `session_dir_prefix`, `artifact_key` and `input_key` ([inputs](inputs.md) R6). `project_dir_name`
  gives the directory under `~/.claude/projects/` that a session started in a working directory belongs to.
- **R5a** The broker's accounts. `admin` is for the API; its password comes from `docker/.env`
  ([RUNTIME.md](../RUNTIME.md)), through the Secret made from it ([k8s](k8s.md) R9), and never from `.env.docker`,
  which every job gets. It is the Erlang cookie too: RabbitMQ's distribution port answers every pod, and the cookie it
  generates is short. `factory-worker` is for the workers: no tags, so it can't log in to the management API, made by
  the API at its start ([api](api.md) R31). Its password, in the worker's Job template, is no secret: a job can read
  it, and the permissions are what limit it. Those are `WORKER_*` in `contracts.py`, its write of job events and
  nothing else (D29):
  - configure: none;
  - write: `factory.events`, for its job events;
  - read: none;
  - topic permissions on `factory.events`: publishing R4's job event keys, and binding none.

  A right withheld is the pattern `^$`, which matches no name, never an empty string (D29).

  What that leaves a job holding the login:
  - it can send a job event for a task or job whose IDs it knows, which a stream shows;
  - it can read RabbitMQ's metrics on port 15692, which has no login: queue names and depths;
  - it can load the factory: the account has no limit on connections or messages, and each forged status the API drops
    writes a log line. The account limits what a job may do, not how much of it.

  It can't take or purge a job, make up a status that counts, read a queue or another job's events, declare, bind or
  delete a queue or an exchange, or publish anywhere but `factory.events` under a job event key.

### Messages

- **R6** A message is one JSON object in UTF-8. Its AMQP properties come from `amqp_properties()`: `content_type`
  `application/json`; `type` its event's `kind`; and no `message_id` for an event.
- **R7** Events are transient and published without confirms; nothing is published onto a durable queue (D29).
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
  alive file every `heartbeat_s`, and at its end, after its uploads and, from M8b's step 2, its result's handover
  ([worker](worker.md) R39), it writes exactly one `JobOutcome` as its termination message ([worker](worker.md) R36,
  R37).
- **R21** (M8, D18) The operator reports each `FactoryJob`'s end, with the worker's `JobOutcome` when its termination
  message is one ([operator](operator.md) R17). An end with an outcome is the job's end; one without, other than
  `Deleted` (which fails the job), of a job that may have run, makes the job lost from M8's cleanup
  ([orchestrator](orchestrator.md) R44, D42).

### Events

- **R16** An event belongs to one stream: a job attempt's events, from its worker, or a task's status events, from the
  orchestrator. Within its stream `seq` starts at 0 and grows by one, so a client can tell when it missed events.
- **R17** A job's events are never stored; from M9 a task's status events are, in the record (D27), and still not
  replayed. A client that reconnects gets the state from the API and the live stream from then on.
- **R18** Workers forward deltas as they arrive, one event per delta, which isn't too chatty (O1: with two clients on a
  long run none lagged more than a second behind the worker's `sent_at`, and the API stayed below 20 % of a core,
  Nov 2 2026). The worker redacts every job event ([worker](worker.md) D34), then
  cuts `tool_use`'s input, as JSON, and `tool_result`'s text at 2,000 characters (D13).

### The sync call

- **R19** (M7, D17) The small sync call's request and answer ([orchestrator](orchestrator.md) R43):
  - `JobObserved`, which the operator sends: the `FactoryJob`'s `phase` (`Succeeded` or `Failed`, and from M8
    `Running` for the start report), its `exit_code` (none when the worker container left none), its `reason`, one
    of a closed set ([operator](operator.md) R13 to R15b, R17a): `Completed`, `Error`, `OOMKilled`,
    `DeadlineExceeded`, `InvalidJobFile`, `TooManyRestarts`, `JobGone`, and from M8 `Started`, `Hung` and `Deleted`;
    its `message` and its `restarts`; from M8 `pod`, `started_at` and `outcome` (D22); from M8b `result` (D23);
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
    request didn't list, with its `FactoryJob`'s `name` and its `job`, the stored `ClaudeJob`; and `deciding`, true
    while the task has a decision due.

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
    R6) the orchestrator decides with for its name after the unit, none when none and none for a built-in's name
    ([orchestrator](orchestrator.md) R59 to R61); and `message`, the failed check's text, none when `ready` is true.
    As every call shape, it carries the contract's `version`, 1.

  `PlaybookObserved`'s fields have plain JSON types, as `RunObserved`'s (R22), and none of the playbooks' rules: no
  constraint on a file's name, its text or their number, which are the orchestrator's checks
  ([playbooks](playbooks.md) R5; [orchestrator](orchestrator.md) R58), so a body the operator builds from a `Playbook`
  the API server took always validates. R9's rules for changing a field hold for both, the operator being
  `PlaybookObserved`'s producer and the orchestrator its consumer, and the other way for the answer.

## Not in scope

- The database tables and the API endpoints (M2's specs); the playbook and template format
  ([playbooks](playbooks.md)).
- `command` jobs and their fields (M6).

## Open checks

- **O1** Answered: see R18 ([clients](clients.md) I1).

## Acceptance

- **A1** `tests/test_factory_contracts.py`, `tests/test_factory_api.py`, `tests/test_factory_worker_broker.py`: R1, R3,
  R5a, R18, D3, D13 and D29, offline.
- **A2** Removed (M8's cleanup): R11 and R12 went; A5 tests R20 on the worker's side.
- **A3** `tests/test_factory_contracts.py`: R19 and D17, the schemas in [schemas/](schemas/) current, offline.
- **A4** (M8) `tests/test_factory_contracts.py`: R19, D19, D21 and D22, the schemas current, offline.
- **A5** (M8) `tests/test_factory_worker_job.py`, `tests/test_factory_worker_outcome.py`: R20 on the worker's side,
  offline.
- **A6** (M8b) `tests/test_factory_contracts.py`: R19's `result` and D23, the schemas current, offline.
- **A7** (M9) `tests/test_factory_contracts.py`: R22, D25 and D26, the schemas current, offline.
- **A8** (M10) `tests/test_factory_contracts.py`: R23 and D30, the schemas current, offline.
- **I1** (M1) A job spec with `version` 2 lands in `factory.dead-letters`.
- **I2** R5a on a real RabbitMQ 4.4, by hand (and again after M9's cleanup, D29, with the account's narrower rights:
  also refused reading `factory.events`, binding `task.<id>.status` and declaring a `factory.worker.*` queue; and
  `factory.commands` gone from the broker): the account refused for the default exchange, `amq.direct`, `amq.topic`, a
  task status, the binding keys `#`, `task.#` and `task.<id>.job.#`, reading the commands, results and dead-letter
  queues, deleting queues, declaring outside its prefix, a dead-letter or alternate route to the default exchange or
  `amq.direct`, binding `factory.commands`, reading `task.#` through an exchange of its own, `user_id` set to `admin`,
  and the management API; and `AmqpBroker`'s whole path working, also after a broker restart, with `admin` unaffected by
  the worker's topic permissions; and over AMQP 1.0, which the port serves too, the same refusals.

## Stops

- A change that needs `version` 2.
- A contract change that contradicts DESIGN.md.
