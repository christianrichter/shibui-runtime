# Contracts

- **Milestone:** every milestone; first used by M1; M7 (no jobs queue, the sync call's shapes); M8 (a job's
  outcome as its termination message, its start and end through the sync call, no results queue); M8b (a job's
  structured result through the operator's end report, not S3); M9 (the run call's shapes, the status events in the
  record, and from its cleanup no commands); M10 (the playbook call's shapes, and M10's steps); M11 (no broker and no
  job events, and M11's steps); M12 (the workspace call's shapes, a job's part of its workspace, a run's workspace, and
  M12's steps).
- **Status:** its row in [README.md](README.md) ("The specs").
- **Code:** `src/shibui_runtime/factory/contracts.py` (the fields, the S3 keys),
  [schemas/](schemas/) (the JSON Schemas generated from it by `src/shibui_runtime/factory/schemas.py` with
  `make schemas`; `tests/test_factory_contracts.py` fails when they are stale).

## The task

The status events the orchestrator records, the job spec, the shapes of the operator's sync calls with the
orchestrator (M7; from M9 the run call's too, from M10 the playbook call's, from M12 the workspace call's), the
worker's outcome, which the operator reads from its pod (M8), the result the operator sends in its end report (M8b),
and the names they use in S3. Nothing goes through a broker: a task and its inputs come as resources, which the
operator brings to the orchestrator in the run call (D28, D29), and from M11 there is no broker and no job event (D33).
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
  R17a); the orchestrator takes the structured result from the operator's end report (D23, from M8b) and checks it
  against the outcome's SHA-256 ([orchestrator](orchestrator.md) R46). `started`, `heartbeat`, `finished` and `failed`
  go, and with them `factory.results` and `factory.results-in` (D11), at M8's cleanup (D20). Why: a job's end has one
  source, its pod's status, which no worker can write for another job (a worker's container has no Kubernetes token,
  and from M8b its sidecar's may only patch `JobResult`s, [k8s](k8s.md) D42), while
  the workers' broker account could send a result for any job whose IDs it knew; and a result that another job
  changed (its `JobResult`, which any job's sidecar may patch, [k8s](k8s.md) D42) fails the hash.
- **D19** (M8) `JobOutcome` carries the fields of `JobFinished` and `JobFailed` (R12) but the message's own (`type`,
  `message_id`, `sent_at` and the IDs, which the pod names) and `result`, the structured output, which stays in the
  job's `result.json` ([worker](worker.md) R20), and from M8b's step 2 in its `JobResult` too (D23); and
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
  4. the cleanup: the worker no longer publishes `started`, `heartbeat`, `finished` or `failed`, the orchestrator takes
     a job's start from the operator's start report and no longer consumes `factory.results`, and every item these
     specs, DESIGN.md and OVERVIEW.md mark as holding until the cleanup goes, and the cleanup's MR description gives the
     commands that check the merge condition below; the orchestrator creates each `FactoryJob` with its finalizer, and
     an end without an outcome makes a job lost at once ([orchestrator](orchestrator.md) R44); after its deploy
     `factory.results` and `factory.results-in` are deleted by hand, as M7's empty jobs queue was, with the commands the
     cleanup wrote into RUNTIME.md, which its git history keeps.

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
  status events from there ([api](api.md) D27, R30); from the cleanup (D29) it publishes none. A job's events stayed on
  the broker, never stored, until M11 took them off it (D33). The events keep their fields and their `seq`, so `srt`,
  the TUI and the API's other clients stay as they are (Christian, Dec 10 2026). It replaces R17's "events are never
  stored" for the status events.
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
  record's `tasks.run_uid` and `jobs`, which RUNTIME.md at commit `79c032b` gives), and `factory.commands` holds no
  message (`srt queues`) (Christian, Dec 10 and 11 2026); its MR's description gives the commands that check it, and
  they run again after its deploy. Why: after it nothing takes the inputs of a task without a run or creates its
  `FactoryJob`s, so one that runs or waits would stay so, while a `done` or `failed` one only refuses a reply
  ([api](api.md) D24); and a cancelled task without a run can keep a `queued` job or a `Pending` `FactoryJob`, whose
  worker no repeated `cancelled` stops after the cleanup ([orchestrator](orchestrator.md) R44), so it would run its
  whole job. Accepted (Christian, Dec 11 2026): a reply to a `done` task without a run sent between the merge and the
  end of its deploy goes through the old API's outbox, and its task's next job can stay `queued` for good, which the
  check after the deploy shows; a `FactoryJob` of such a task that runs is stopped by deleting it by hand
  ([operator](operator.md) R15b). After its deploy
  `factory.commands` is deleted by hand, as M7's jobs queue and M8's results queues were, with the commands RUNTIME.md
  held, which its git history keeps. Why this order: nothing goes through the new paths before step 5, so each step
  builds on the one before it (the orchestrator's call on the operator's shapes, the API's stream on the orchestrator's
  table), and the chart's parts go with the step that needs them, as M8b's did (D24).
- **D29** (M9) What goes at M9's cleanup, D28's step 6 (Christian, Dec 10 2026): the commands `TaskCreated`,
  `UserMessage`, `Approval` and `Cancel`, their queue `factory.commands` (R1), the API's outbox ([api](api.md) R13) and
  the orchestrator's consumer ([orchestrator](orchestrator.md) R1); the status events on the broker, which the
  orchestrator no longer publishes (D27), and with them R4's status key, R4a's stamp and the workers' binding of it;
  and the workers' account's rights but its write of job events (R5a), since a worker declares no status queue any
  more ([worker](worker.md) D51). What stays keeps its fields, so `version` stays 1, and a removed command has neither
  producer nor consumer after it. Why: the inputs come as resources ([api](api.md) D24), the orchestrator holds no
  broker connection ([orchestrator](orchestrator.md) D49), and a cancel reaches a worker as SIGTERM
  ([worker](worker.md) D50). M11 removes what was left on the broker (D33).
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
  (the commands in [RUNTIME.md](../RUNTIME.md) at commit `79c032b`) (Christian, Dec 15 2026). After its deploy the
  deployment's playbook ConfigMaps, `factory-playbook-<name>`, are deleted by hand, with the commands in RUNTIME.md at
  that commit. Why: after the cleanup the orchestrator and the API take a workspace's playbook only from the record, so
  a folder without its `Playbook` would go out of use at its deploy; and the ConfigMaps aren't the release's
  ([k8s](k8s.md) D35), so Helm leaves them. Why this order: each step builds on the one before it (the orchestrator's
  call on the operator's shapes, the API's read on the orchestrator's tables), as M9's did (D28).
- **D32** (M10) What goes at M10's cleanup, D31's step 5 (Christian, Dec 15 2026): the chart's values
  `workspace.playbooks` and `workspace.playbooksChecksum`, the mounts of the playbooks' ConfigMaps and the annotation
  `checksum/playbooks` of `api` and `orchestrator` ([k8s](k8s.md) D49); the workspace's playbook directory in the
  orchestrator's and the API's start, which then load the built-in playbooks from the image and a workspace's from the
  record alone ([playbooks](playbooks.md) R1, D61; [orchestrator](orchestrator.md) D54; [api](api.md) D31), until the
  image's playbooks went too, on Dec 18 2026, and every playbook came from the record ([orchestrator](orchestrator.md)
  D55, [api](api.md) D36);
  `srt conf check --values`' check of `workspace.playbooks` ([clients](clients.md) R2); and every item these specs,
  DESIGN.md, RUNTIME.md and OVERVIEW.md mark as holding until M10's cleanup. No contract changes: `PlaybookObserved`
  and `PlaybookAnswer` stay as they are. Why: from the switch every workspace playbook is a `Playbook` (D31), and a
  folder mounted beside it would be a second home for it.
- **D33** (M11) No broker (Christian, Dec 17 2026): its names, the routing keys, the accounts, the AMQP properties and
  the dead letters go (R1 to R4, R5a, R6, R7), and so do the five job event models, `ThinkingDelta`, `TextDelta`,
  `ToolUse`, `ToolResult` and `ResultDelta`: a job's live output is its worker's log lines ([worker](worker.md) D52,
  R42), which are for people, not a contract. `Event` keeps `JobStatus` and `TaskStatus`, the status events the
  orchestrator records (D27) and the API streams ([api](api.md) D33), and `make schemas` gives the smaller
  `event.schema.json`. `version` stays 1: the job event models have no producer after M11's step 1 and no consumer
  after its step 3 (D34), and every status event keeps its fields; an `srt` of M11 that follows an older API prints a
  job event as an `[invalid event]` line and goes on (R8). Why: since M9's cleanup the broker carried only the live
  output, best effort, while the API's start depended on it; the pod's log gives `kubectl logs` the same content with
  nothing more to run.
- **D34** (M11) M11 is deployed in four steps, each a factory task and its own MR, then a step by hand (Christian, Dec
  17 2026):
  1. the worker: its live output as log lines, and no broker ([worker](worker.md) D52, D53, R42); the chart still sets
     its `AMQP_URL`, which it ignores and keeps from the jobs until M11's cleanup ([worker](worker.md) D18);
  2. the TUI goes ([clients](clients.md) D21), before step 3 removes the job event models and `GET /queues`, which it
     uses;
  3. the API, `srt follow` and these contracts: the API reaches no broker, its stream holds the status events alone,
     and `GET /queues` and `srt queues` go ([api](api.md) D33, D34; [clients](clients.md) D22, R2); the broker's names,
     accounts and properties and the job event models leave `contracts.py` (D33); until M11's cleanup the chart still
     runs RabbitMQ and sets the API's broker variables, which the API ignores ([api](api.md) R1);
  4. the cleanup: the chart's RabbitMQ, its values and every broker variable ([k8s](k8s.md) D50), `aio-pika`,
     `AMQP_URL` in the worker's `WORKER_ONLY` ([worker](worker.md) D18), RUNTIME.md, `charts/factory/Chart.yaml`'s
     `version` raised to 0.8.0, and every item these specs, DESIGN.md, RUNTIME.md and OVERVIEW.md mark as holding until
     M11's cleanup.

  After step 4's deploy, by hand on a deployment, with the commands in RUNTIME.md at commit `79c032b`: its values'
  `rabbitmq` and its Secret's `FACTORY_RABBITMQ_PASSWORD` are removed (the chart names that key until step 4, so it goes
  only after the deploy), and the claim `data-rabbitmq-0`, which a StatefulSet's removal leaves, is deleted. Each step
  deploys while jobs run: after step 1 no worker publishes, after step 3 nothing connects to RabbitMQ, and step 4
  removes it once no image in use needs it, so no worker of an older image starts without its broker. Why: one release
  would have worked, an older worker only losing its live events, but four steps keep each MR small and leave nothing
  to the order within a deploy.
- **D35** (M12) The workspace call's shapes, `WorkspaceObserved` and `WorkspaceAnswer` (R24), are contracts as D30's
  are: models in `contracts.py`, their JSON Schemas generated with `make schemas`, and the operator's Java classes
  generated from them ([operator](operator.md) R22). Two fields are added beside them: `RunAnswer`'s `workspace`, the
  name of the task's workspace (R22), and `ClaudeJob`'s `workspace`, the job's part of its workspace (R25). All of it
  is added and optional, so `version` stays 1 (R9) (Christian, Dec 20 2026). The call's shapes and `RunAnswer`'s
  `workspace` come into `contracts.py` with M12's first step, the operator's (D36), which sends `WorkspaceObserved` and
  reads `RunAnswer`'s `workspace` before any orchestrator sends it, and `ClaudeJob`'s `workspace` with the second
  step's first MR, the worker's (D36); the orchestrator serves the call and fills both fields from the second
  ([orchestrator](orchestrator.md) R64, R71), and until then the operator's call for a `Workspace` applied by hand
  fails and is tried again ([operator](operator.md) R39). A worker of an image before step 2's first MR ignores a
  job's `workspace` and reads the mounted files, which until the switch hold every repo (D36). The name `workspace` was
  `ClaudeJob`'s until Nov 18 2026, with another shape (D15): a spec stored before then holds that field and doesn't
  validate as a `ClaudeJob` from M12 on. Nothing validates one: the orchestrator validates only a `queued` job's spec
  ([orchestrator](orchestrator.md) R53), and no job of a task without a run, as every task of that time is, was
  `queued` or `running` at M9's cleanup (D28); R29's retry copies a spec without validating it
  ([orchestrator](orchestrator.md) R29). Why: the shapes keep one home in two languages, as the other three calls' do;
  and a job carries what it needs of its workspace, so a worker reads no mounted file and a retry runs with what its
  attempt 1 had.
- **D36** (M12) M12 is deployed in five steps, the fourth by hand (Christian, Dec 20 2026):
  1. the operator: the definition of `Workspace`, applied before its deploy ([operator](operator.md) D15,
     [k8s](k8s.md) D53), the `Workspace` controller with its Role, and the run's label ([operator](operator.md) D37 to
     D39, R37 to R42; [k8s](k8s.md) D52, R2); `WorkspaceObserved`, `WorkspaceAnswer` and `RunAnswer`'s `workspace`
     (D35) come into `contracts.py`;
  2. the orchestrator and the worker, in two MRs, each a factory task (Christian, Dec 21 2026). The first: the
     workspace call's check in `src/shibui_runtime/factory/workspaces.py` ([orchestrator](orchestrator.md) R65),
     `ClaudeJob`'s `workspace` (D35), which the worker takes ([worker](worker.md) D54, R43), and `srt conf check`'s
     reading of a directory's `workspaces/` ([clients](clients.md) D23, R2), with the example
     `examples/workspaces/example.yaml`. The second: the workspace call, the workspaces recorded at its start, a repo's
     workspace, the job's `workspace` built at the render and the versions on tasks and jobs
     ([orchestrator](orchestrator.md) D56 to D60, R64, R66 to R71; [playbooks](playbooks.md) D65), migration `0016`
     ([store](store.md) D20, R42 to R45), and `Story`'s `workspace` ([playbooks](playbooks.md) R19). The step ends with
     the second MR; the mounted files still serve every repo no `Workspace` has, until the cleanup;
  3. the API and the Linear adapter: a task's repo checked against the record, `GET /repos` ([api](api.md) D37, R34,
     R35), and the adapter's repos from it ([linear](linear.md) D33, R49); `charts/factory/Chart.yaml`'s `version`
     raised to 0.14.0, a published chart that holds both ways;
  4. the switch, on a deployment, by hand: a `Workspace` file with its values' `workspace` (each repo's `mcp_servers`
     becoming `mcpServers`), which its deploy applies after the chart and waits for until it is `Ready`, as its
     `Playbook`s; its check, `srt conf check` without `--values`; a task, then the integration runs
     ([operator](operator.md) I29 to I32, [orchestrator](orchestrator.md) I27 to I29, [worker](worker.md) I18,
     [linear](linear.md) I9). Until the cleanup a change of the workspace goes into the `Workspace`: the values'
     `workspace` serves only a repo that no `Workspace` has, and the chart still needs it to render
     ([k8s](k8s.md) D35);
  5. the cleanup (D37), with every item these specs, DESIGN.md, RUNTIME.md and OVERVIEW.md mark as holding until M12's
     cleanup, and `charts/factory/Chart.yaml`'s `version` raised to 0.15.0.

  Steps 1 to 3 deploy while jobs run: no `Workspace` exists before step 4 but one applied by hand, so their new paths
  carry nothing until then; the operator of step 1 calls the workspace route only for a `Workspace`, whose reconcile it
  retries until the orchestrator of step 2 serves the route; a worker of an older image that gets a job with a
  `workspace` ignores it and reads the mounted files (D35); and until the cleanup the orchestrator, the worker and the
  API take a repo that no `Workspace` has from the mounted files as before, a `Workspace` taking the place of the files
  for each repo it has, whole ([orchestrator](orchestrator.md) D60). So the switch needs no quiet moment: a task in
  flight takes the `Workspace` from its next job on, and a running job ends with what it started with. Until the
  cleanup the way back is to delete the `Workspace`, which gives each of its repos back to the files. The cleanup is
  merged after step 4, and only when every repo of the deployment's `workspace.repos` is a target of a `Workspace`
  that is `Ready`, no job without `workspace` is `queued` or `running` (`jobs.workspace` empty, [store](store.md) R44:
  the query in [RUNTIME.md](../RUNTIME.md) at commit `93ae709`), the deployment's check no longer passes `--values`,
  which the cleanup removes ([clients](clients.md) R2), and its playbook tests give `Story` their `Workspace`
  ([playbooks](playbooks.md) R19), since the cleanup removes the conf directory's maps they render with until then
  (Christian, Dec 20 2026; the playbook tests' condition taken in the spec's review the same day). After
  its deploy the deployment removes `workspace` from its values, which the chart ignores meanwhile ([k8s](k8s.md) D54).
  Why: after the cleanup a repo comes only from a `Workspace`, so a repo without one would go out of use at its deploy,
  and a worker of the cleanup's image refuses a job without `workspace` ([worker](worker.md) D54); the published chart
  0.14.0 lets another deployment switch before it takes the cleanup's, as 0.9.0 did before 0.10.0 ([k8s](k8s.md) D51).
  Why this order: each step builds on the one before it (the orchestrator's call on the operator's shapes, the API's
  read on the orchestrator's tables), as M10's did (D31).
- **D37** (M12) What goes at M12's cleanup, D36's step 5 (Christian, Dec 20 2026): the chart's value `workspace`, its
  ConfigMap `factory-conf`, the mounts of its files into `api`, `orchestrator`, `linear` and the workers' Job template,
  and the annotation `checksum/repos.toml` ([k8s](k8s.md) D54); the reading of `repos.toml` in `repos.py` (`repo_maps`,
  `REPO_URLS`, `REPO_CONTEXT`, `REPO_MCP_SERVERS`, `missing_workspace_file`) and the services' stop at a start without
  it ([worker](worker.md) D29); the mounted files as a source of a repo in the orchestrator, the render and the API
  ([orchestrator](orchestrator.md) D60, R70; [playbooks](playbooks.md) D65; [api](api.md) R34, R35), which then take a
  repo from a `Workspace` alone; the worker's reading of `/opt/factory/conf/`, after which it refuses a job without
  `workspace` ([worker](worker.md) D54, R43); `srt conf check`'s `--values` and its checks of `repos.toml`,
  `mcp-servers.json` and `workspace.md` ([clients](clients.md) R2); `examples/values.yaml`'s `workspace`; and every
  item these specs, DESIGN.md, RUNTIME.md and OVERVIEW.md mark as holding until M12's cleanup. No contract changes:
  `ClaudeJob`'s `workspace` stays optional, so that a spec stored without it still validates (R9), and the shapes of
  D35 stay as they are. Why: from the switch every repo of a deployment is a `Workspace`'s (D36), and the mounted files
  beside it would be a second home for it.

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
  ([api](api.md) R20). Until M11 a broker's consumer rejected it into `factory.dead-letters` (D33).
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
  alive file every 60 seconds, and at its end, after its uploads and, from M8b's step 2, its result's handover
  ([worker](worker.md) R39), it writes exactly one `JobOutcome` as its termination message ([worker](worker.md) R36,
  R37).
- **R21** (M8, D18) The operator reports each `FactoryJob`'s end, with the worker's `JobOutcome` when its termination
  message is one ([operator](operator.md) R17). An end with an outcome is the job's end; one without, other than
  `Deleted` (which fails the job), of a job that may have run, makes the job lost from M8's cleanup
  ([orchestrator](orchestrator.md) R44, D42).

### Events

- **R16** An event is a task's status event, `task_status` or `job_status`, from the orchestrator; from M11 there is no
  other stream, the job attempts' events having gone (D33). Within a task's stream `seq` starts at 0 and grows by one,
  so a client can tell when it missed events.
- **R17** From M9 a task's status events are stored, in the record (D27), and not replayed: a client that reconnects
  gets the state from the API and the status events from its `status_seq` on ([api](api.md) R16, R30).
- **R18** Replaced by [worker](worker.md) R42 (M11): a job's live output is its worker's log lines, redacted and cut
  there.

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
    request didn't list, with its `FactoryJob`'s `name` and its `job`, the stored `ClaudeJob`; `deciding`, true
    while the task has a decision due; and from M12 `workspace`, the name of the task's workspace, the one the record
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
  a directory's ([worker](worker.md) R33); `version` is 64 lower-case hex digits. A spec without it is valid, as is
  every job's spec recorded before M12's second step, but the worker refuses one ([worker](worker.md) D54); the field
  stays optional, so that a stored spec without it still validates (R9; D37). Its JSON counts towards the spec's
  256 KiB ([api](api.md) D22).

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
