# Orchestrator

- **Milestone:** M2 (the minimal orchestrator), Linear GAM-213. M3 (GAM-214) extends this spec with the router, the
  guards and the playbooks.
- **Status:** implemented, Nov 2 2026 (M2's part: the code with !66; R19a's consumer channels fixed and I1 to I10b
  run with !67 the same day). The draft of that day was checked by a fresh session, its findings fixed.
- **Code:** `src/shibui_runtime/factory/orchestrator/` (`python -m shibui_runtime.factory.orchestrator`). The
  store: [store.md](store.md); the contracts: [contracts.md](contracts.md); the worker: [worker.md](worker.md).

## The task

The orchestrator consumes `factory.commands` and `factory.results`, owns every state change in Postgres, and publishes
the jobs and the status events (DESIGN.md "Orchestrator"). M2's is minimal: a new task starts one job from its
template, a reply resumes the task's last session, the results and the leases are kept, and a job whose lease ran out
is marked lost. There is no router, no guard and no playbook yet; M3 adds them here.

## Decisions

- **D1** One instance, which applies one change at a time: the commands, the results and the sweep take turns, and a
  change's events are published before the next change starts. M2's load is a few messages a minute; this keeps each
  task's status events in `seq` order (contracts R16) without row locks (proposed with this spec; Christian, Nov 2
  2026).
- **D2** A new task's one job is rendered from the task's template ([api](api.md) D3) (Christian, Nov 2 2026).
- **D3** A reply, when no job of the task is queued or running, starts a job that resumes the task's last session, with
  the reply as its prompt and the template for the rest; a done or failed task runs again. M3's router replaces this
  rule (Christian, Nov 2 2026).
- **D4** A cancel ends the task at once. A queued or running job runs to its end, its result is recorded, and nothing
  follows. How a cancel stops a running job is open (DESIGN.md "Open decisions"): Compose and k8s differ (Christian,
  Nov 2 2026).
- **D5** The lease is 5 × the job's `heartbeat_s` (contracts R13: at least three), from `started` and from each
  heartbeat; a sweep every 30 seconds marks the jobs whose lease ran out lost. A lost job is final in M2, which
  retries nothing yet, and its task fails. A `finished` or `failed` of that attempt that arrives later is still taken
  (Christian, Nov 2 2026). It is recorded on its job but changes the task only when that job is the task's newest: a
  reply may have started another job meanwhile (narrowed after the spec check; Christian, Nov 2 2026).
- **D6** A task is `running` while its job is queued or running, `done` when the job finishes, `failed` when it fails or
  is lost; a job started twice puts it into `waiting` whatever its state, unless it is cancelled (contracts R15;
  orchestrator R13). An approval is stored and changes nothing: no playbook waits for one in M2 (proposed with this
  spec; Christian, Nov 2 2026).
- **D7** A job is published after its row is committed, and the jobs not yet published go out at start and in each
  sweep. A crash between the broker's confirm and its record sends a job twice, and contracts R15 catches the second
  run (proposed with this spec; Christian, Nov 2 2026).
- **D8** At start the orchestrator gives every running job a fresh lease: it took no heartbeats while it was down, and
  its first sweep would otherwise mark those jobs lost (proposed with this spec; Christian, Nov 2 2026). The same holds
  for an outage of its broker or its database while it runs: no sweep while either is unreachable, and every running
  job gets a fresh lease once both are back (after the spec check; Christian, Nov 2 2026).
- **D9** A database failure requeues the message after 5 seconds; any other error with a valid message dead-letters it,
  so that one message can't block its queue (proposed with this spec; Christian, Nov 2 2026). A database failure means
  the database is unreachable, going away or out of resources: a lost connection, a timeout, SQLSTATE class 08
  (connection), 53 (disk full, out of memory, too many connections), 58 (system errors) or 57P01 to 57P03. An
  error about the data (classes 22 and 23, such as a NUL character in a text) is a message's own, and dead-letters it,
  since a requeued message comes back to the head of its queue and would block every heartbeat behind it (from the
  spec check, Nov 2 2026).
- **D10** A reply to a task none of whose jobs reported a session (its first job failed in its setup, or was lost)
  starts a new session, with the reply as its prompt (proposed with this spec; Christian, Nov 2 2026).
- **D11** A third `started` of the same attempt is handled as the second (R13): the job records the newest worker, and
  that run counts as going (taken while implementing, by the implementing session, Nov 2 2026).

## Requirements

### Start

- **R1** `python -m shibui_runtime.factory.orchestrator`, configured by `DATABASE_URL`, `AMQP_URL` and
  `FACTORY_SWEEP_S` (default 30). At start: the store's migrations ([store](store.md) R4); it declares
  `factory.commands`, `factory.results`, `factory.jobs.default`, `factory.events` and the dead letters (contracts R3);
  it gives every `running` job a fresh lease, now plus 5 × its `heartbeat_s` (D8); it publishes the jobs not yet
  published (R21); then it consumes `factory.commands` and `factory.results`, each with a prefetch of 1.
- **R2** One change at a time (D1). Handling a command, a result message or a sweep is one unit: its transaction, then
  the jobs it publishes, then its events, then the message's acknowledgement. The next unit starts after it.

### Every message

- **R3** A message that doesn't validate as a `Command` or a `ResultMessage` (its model, `version`, type) is rejected
  without requeue and logged (contracts R8).
- **R4** Contracts R10: the unit's transaction inserts the message's ID (`command_id`, `message_id`) into `received`,
  with its body and its effect ([store](store.md) R9), as an insert that does nothing on a conflict, not by catching
  the unique violation, which D9 would dead-letter as a data error. An ID that is there already is a repeat: no
  change, and the message is acknowledged.
- **R5** The acknowledgement follows the commit (DESIGN.md "Orchestrator"). A database failure as D9 defines it: the
  message is rejected with requeue after 5 seconds. Any other error with a valid message, a data error included: it is
  rejected without requeue and logged (D9); `factory.dead-letters` keeps it.
- **R6** A command for a task without a row, or a result message for a job without one: recorded as `unknown`, no
  change, logged.
- **R6a** A refused `message` marks its message (its `user_message_id`) as refused ([store](store.md) R8), and a
  refused `task_created` the task's `prompt` message, so that the timeline shows it ([api](api.md) R8) and `srt reply
  --follow` ends ([clients](clients.md) R2). A refused `cancel` names no message (the contracts' `Cancel` carries
  none) and is recorded only in `received`; its task is cancelled already.

### Commands

- **R7** `task_created` (D2): the task's first job, rendered from its template: a new `job_id`, `attempt` 1, a `new`
  session with a new `session_id`, the template's prompt, `created_at` now. It is stored `queued`, with its spec and
  session, and published (R20); events: `TaskStatus` (`running`) and `JobStatus` (`queued`). A `task_created` for a
  task that has a job already, or that isn't `running` (a cancel overtook it): `refused`.
- **R8** `message` (D3): a task in `done`, `failed` or `waiting`, with no job queued or running and no second run still
  going (R13), gets a job that resumes the session of its newest job, by creation, that reported one (the `session_id`
  of its `finished`, or of its `failed`, which the worker sends only when the transcript exists), passing over a session
  that a later job found missing (`session_restore`, R8a): `resume`, `source_session_id` that session, the job recorded
  as the one it resumes; the message's text is its prompt, and the template gives the rest. With no reported session,
  the job starts a `new` session with the message as its prompt (D10). The task becomes `running`, its question is
  cleared, and the message records the job. Any other task: `refused`.
- **R8a** `session_restore` means that the transcript to resume isn't in S3 (worker R12, contracts' `FailureReason`),
  not that S3 failed: the worker sends it today for any storage error of the restore (`job.py` catches `StorageError`,
  of which `MissingObjectError` is one kind), so a passing S3 failure would make R8 pass over a session that is there.
  M2's implementation changes the worker to send `session_restore` for a missing transcript only, and `setup` for any
  other storage error of the restore, and says so in worker R12, in the same MR (README: a spec stays true).
- **R9** `approval`: recorded, no change (D6).
- **R10** `cancel` (D4): a task not yet cancelled becomes `cancelled` and ends, with a `TaskStatus`; its jobs stay as
  they are. A cancelled task: `refused`.
- **R10a** A command's check reads the task as it is when the command arrives, not as the API saw it.

### Results

- **R11** A result message whose `attempt` isn't its job's current one: `stale_attempt`, no change (contracts R14). In
  M2 nothing retries, so only a message made by hand does this.
- **R12** `started`, the first one of the attempt: a `queued` job becomes `running`, with the worker, its Claude Code
  version and `heartbeat_s`, the start time, and `lease_until` now plus 5 × `heartbeat_s` (D5); `JobStatus`
  (`running`). The first `started` of a job that ended already (it came late): `after_end`.
- **R13** A second `started` for the same attempt (another `message_id`), contracts R15, of any job of the task: the job
  records the second worker, and its second run counts as going until a second final message of that attempt arrives
  (R17), or until no message of that attempt has arrived for 5 × `heartbeat_s` after the job ended, counted from the
  attempt's last message or the last fresh lease, whichever is later (R19b): a run that dies without a final message, as
  in DESIGN.md's own case (a worker that dies between the confirmed `started` and its acknowledgement), never sends one,
  and a run that is still going sends heartbeats until its final message is confirmed (worker R8). Unless it is
  cancelled, the task goes `waiting` with the question "Job <8 hex digits> attempt <n> was started twice, by <worker>
  and <worker>, and both runs write its session. Once both have ended, reply to resume the task's latest session, or
  cancel the task. A run that ends without a final message is counted as ended at least 5 × <its heartbeat interval>
  after the last message of that attempt (later after an orchestrator restart or outage); `docker ps` shows whether it
  still runs (a worker's name is its container's ID).", stored as a `question` message, with a `TaskStatus`. While the
  task waits, its jobs' ends leave it waiting (R15, R16).
- **R14** `heartbeat` of a running job: `lease_until` is now plus 5 × `heartbeat_s`, and the last heartbeat is recorded.
  Of a job that isn't running: `after_end`, no other change (contracts R12). Every message of a job's current attempt
  records when it arrived, as the attempt's last message, after the job's end too (R19b).
- **R15** `finished` of a job that hasn't ended or is `lost` (D5): it becomes `finished`, with the result, the session
  ID, the cost, turns, duration, artifact keys and warnings, and its end; `JobStatus` (`finished`); the task becomes
  `done` unless it is `cancelled` or `waiting`, or the job isn't the task's newest (D5).
- **R16** `failed` of a job that hasn't ended or is `lost`: it becomes `failed`, with the reason and the detail, the
  session ID and the cost when given, the artifact keys, and its end; `JobStatus` (`failed`); the task becomes
  `failed` unless it is `cancelled` or `waiting`, or the job isn't the task's newest (D5).
- **R17** `finished` or `failed` of a job that is `finished` or `failed` already: `after_end`, no change, except the
  second final message of an attempt started twice (R13), recorded as `applied`: the job records that its second run
  ended, the run's cost is added to the job's and the task's (R18), and a waiting task gets the question "Both runs of
  job <8 hex digits> have ended. Reply to resume the task's latest session, or cancel the task.", stored as a `question`
  message, with a `TaskStatus`. When R19b has counted that run as ended already, only its cost is added, with no
  question and no `TaskStatus`; a final message that then carries no cost changes nothing and is recorded as
  `after_end`.
- **R18** A task's cost is the sum of its jobs' costs, updated with each `finished` and `failed` that carries one, the
  second run's of R17 included.

### The sweep

- **R19** Every `FACTORY_SWEEP_S` seconds, as one unit (R2): each `running` job whose `lease_until` has passed becomes
  `lost` and ends, with a `JobStatus` (`lost`), and its task becomes `failed` unless it is `cancelled` or `waiting`
  (D5); then the jobs not yet published go out (R21).
- **R19a** When the broker connection is lost, or a unit hits a database failure (D9), the sweep stops, and it stays off
  until a unit that gave every `running` job a fresh lease, as at start, has committed. That unit is the orchestrator's
  own, tried every `FACTORY_SWEEP_S` seconds while the broker is up; or a message's unit, which then gives the fresh
  lease first (D8). So the sweep comes back without waiting for a message, and never without a fresh lease.
- **R19b** In the sweep, also: a job whose second run still counts as going (R13), that has ended, and whose attempt's
  last message (R14) is older than 5 × its `heartbeat_s`, records that its second run ended, and a waiting task gets
  R17's question, as a `question` message, with a `TaskStatus`. A fresh lease (R1, R19a) also sets the attempt's
  last-message time of every ended job whose second run still counts as going to now, whatever its age, since no message
  could arrive meanwhile, so an outage or a restart can't make a live second run look ended.

### Publishing

- **R20** A job is published after its unit's commit, persistent and with a confirm (contracts R6, R7), to
  `factory.jobs.<pool>`, and the confirm is recorded. Without the confirm it stays unpublished for the next sweep (D7).
- **R21** At start and in each sweep the `queued` jobs not yet published are published, oldest first.
- **R22** Status events: a `JobStatus` for each change of a job's state, a `TaskStatus` for each change of a task's
  state or question, under `task.<task id>.status` (contracts R4), transient and without a confirm (contracts R7), after
  the commit. Each takes its `seq` from the task's `status_seq`, which the unit's transaction increments
  ([store](store.md) R15); an event lost in a crash leaves a gap.

### Compose

- **R23** The Compose service `orchestrator`: the runtime image with the entrypoint `python3 -m
  shibui_runtime.factory.orchestrator`, `DATABASE_URL` and `AMQP_URL`, `restart: unless-stopped`, started once
  `postgres` and `rabbitmq` are healthy. No ports, and no `.env.docker` ([api](api.md) D9): in M2 it uses neither S3
  nor Claude Code.

## Not in scope

- M3's part: the router and its `decisions`, the guards and the per-task limits, playbooks and templates, the retry of a
  lost job (DESIGN.md "Acknowledgements and leases"), stopping a running job on a cancel.
- A RabbitMQ volume that is removed: its queued jobs are gone, while their rows stay `queued` and published. A
  recreated container keeps them: its fixed hostname finds its node's data, on the named volume `factory-rabbitmq`
  ([api](api.md) R22, D13).

## Open checks

None.

## Acceptance

Offline, in CI, with an in-memory store and the fake broker (`tests/factory_fakes.py`):

- **A1** Each command of R7 to R10 for each task state: the rows, the job published, the events, the effect in
  `received`.
- **A2** Each result message of R11 to R18 for each job state: a duplicate `started` (R13), a heartbeat after the end, a
  late `finished` of a lost job that is the newest and one that isn't (D5), a repeat by ID (R4) that changes nothing; a
  refused reply or `task_created` marks its message, a refused cancel is only in `received` (R6a); a job started twice:
  replies refused until its second run's final message, then the question changes and the run's cost is added (R13,
  R17), or until a lease without any message of the attempt (R19b); a resume that failed with `session_restore` is
  passed over (R8).
- **A3** The sweep: a lease that runs out gives `lost` and a failed task; heartbeats in time keep the job running; the
  unpublished jobs go out at start and in the sweep; an unconfirmed publish stays unpublished; the fresh lease at start
  (R1) and after a broker or database outage, with no sweep meanwhile and the sweep back without any message arriving
  (R19a), each one also restarting R19b's clock of an ended job whose second run counts as going; R17 after R19b adds
  only the cost.
- **A4** R2: a unit's events are published in `seq` order before the next unit starts, and the acknowledgement follows
  the commit; an invalid message is dead-lettered; a lost database connection requeues, a data error dead-letters (D9).
- **A5** The rendering: the `ClaudeJob` of R7 and of R8 validates and carries the template's fields; a resume names the
  latest job that reported a session, after a `finished` and after a `failed` with a session ID; with none (a setup
  failure, a lost job), the session is `new`.
- **A6** R8a, in the worker's tests: a restore that fails with a storage error other than a missing transcript fails
  the job with `setup`; a missing transcript with `session_restore`.

Integration runs with Haiku, in Compose, with `srt` ([clients](clients.md)):

- **I1** A task to `done`: `srt submit` with M1's I1 job (read a file, a code word) as its template; the job goes from
  `queued` to `finished`, its lease moves with the heartbeats, `received` holds each message once, and the status
  events come in order, `seq` from 0.
- **I2** A reply resumes: `srt reply` to I1's task gives a second job that resumes the first's session; the model
  recalls the code word; the task is `done` again.
- **I3** A cancel: a task cancelled while its job runs is `cancelled` at once; the job runs to its end and is
  `finished`; the task stays `cancelled`, and a reply gets 409.
- **I4** A lost job: the worker's container killed (`docker kill`) during the run; after 5 × `heartbeat_s` the job is
  `lost`, the task `failed`, and the stream shows the `JobStatus`.
- **I5** A restart: the orchestrator stopped during a job for longer than its lease, and started after the job ended,
  renews the lease (R1), takes the results waiting in `factory.results`, each once, and the job is `finished`, never
  `lost`.
- **I6** Messages made by hand: a second `started` with a new `message_id` (contracts R15) after the job ended puts the
  task into waiting with R13's question; a reply gets 409; a second `finished` of that attempt, by hand, gives R17's
  question, and a reply then resumes the task; a second `started` without a final message is counted as ended after 5 ×
  `heartbeat_s` (R19b); a result with another `attempt` is `stale_attempt`, a heartbeat after the end `after_end`, a
  result for a job that doesn't exist `unknown`, each in `received` with no change.
- **I7** A command with `version` 2, published by hand, lands in `factory.dead-letters` (contracts R8).
- **I8** A failing job and a reply to it: a template whose schema the model can't satisfy (M1's I5) ends `failed`
  (`no_structured_output`) with a session; a reply resumes that session (R8).
- **I9** A setup failure and a reply to it: a template with a ref that doesn't exist ends `failed` (`setup`) without a
  session; a reply starts a `new` session (D10).
- **I10** An outage longer than a lease: RabbitMQ stopped for about 6 minutes after the `started` of a job that streams
  for at least 10 minutes ([clients](clients.md) I1's); no job becomes `lost` (R19a); once the broker is back, the
  heartbeats and the `finished` arrive and the task is `done`. I10b: a short job that ends during an outage of about
  8 minutes; its worker gives up its final message after 5 minutes (worker R21, exit 4); once the broker is back the
  job gets a fresh lease without any message arriving, is `lost` 5 minutes later, and its task `failed`.

## Stops

- A contract change beyond an added optional field.
- Anything the router or a playbook decides, such as a retry of a lost job.
