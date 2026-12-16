# API

- **Milestone:** M2; M3 (a task's playbook, the decisions). M4 adds a task's optional Linear
  issue ([linear](linear.md) D13, R40); the webhook is the Linear adapter's, not the API's ([linear](linear.md) D1). M5
  (the token, k8s). M7 (a job spec's limit, the queued jobs from Postgres). M8 (a job's lease and `factory.results` go
  at M8's cleanup, [contracts](contracts.md) D20). M9 (a task as a `PlaybookRun` and each reply, approval or cancel a
  `RunMessage`, which the API creates; the status stream from Postgres; the workers' broker account; a Kubernetes token
  of its own). M10 (a workspace's playbooks read from the record).
- **Status:** its row in [README.md](README.md) ("The specs").
- **Code:** `src/shibui_runtime/factory/api/` (`python -m shibui_runtime.factory.api`), with its request and response
  models in `src/shibui_runtime/factory/api_models.py` (FastAPI serves them at `/openapi.json`; the Linear adapter reads
  the API's answers with them), and the RabbitMQ management API client, `src/shibui_runtime/factory/management.py` (R14,
  R31); from M9 its Kubernetes client in `api/` (R32), and its checks of R5 and R9 to R11's 422s in
  `src/shibui_runtime/factory/checks.py`, which the orchestrator's run call runs too ([orchestrator](orchestrator.md)
  D46). The store: [store.md](store.md); the contracts: [contracts.md](contracts.md); its clients:
  [clients.md](clients.md).

## The task

The API is the clients' only way into the factory (DESIGN.md, principle 5). It checks what comes in and creates it as a
resource, serves the tasks and their timelines from Postgres, and streams each task's events over server-sent
events (SSE). It runs on a k8s cluster, reachable on the tailnet ([k8s](k8s.md)), and asks every client for its
token. From M9 a new task is a `PlaybookRun` and each reply, approval or cancel a `RunMessage`, which the API creates
and the [operator](operator.md) brings to the orchestrator, the record's only writer; the API then only reads Postgres,
the status stream included (D24, D27). From M10 a workspace's playbooks are `Playbook` resources, which the orchestrator
checks and records; the API reads them from the record when a task names one (D31).

## Decisions

- **D1** FastAPI (DESIGN.md), a release with its built-in SSE (`fastapi.sse.EventSourceResponse`), served by uvicorn;
  asyncpg
  ([store](store.md) D1); httpx in the tests (proposed with this spec; Christian, Nov 2 2026).
- **D2** Removed (Nov 15 2026); the API's reach is [k8s](k8s.md) R7's, its token D16's.
- **D3** A new task carries a job template: the fields of a `ClaudeJob` a client chooses (repo, ref, prompt, result
  schema, tools, model, effort, limits, pool), without the IDs, the attempt and the session. The orchestrator renders
  the job from it (Christian, Nov 2 2026). From M3 only a task whose playbook has `task_template` carries one (D14).
- **D4** Removed (M9's cleanup, [contracts](contracts.md) D29): the API publishes no command; a task and its inputs
  are resources (D24).
- **D5** The API refuses a job spec above 1 MiB instead of storing its prompt in S3 (`prompt_key`) (Christian, Nov 2
  2026); the limit is 256 KiB since M7 (D22). Its "no S3 for the API" is replaced by [inputs](inputs.md) D3 for a task's
  inputs, which the API puts into S3 with the workers' identity, and by D21 for sessions, which it reads with the same
  identity.
- **D6** SSE: one queue per API instance, bound per task while the task has a follower; a stream opens with the task's
  state; no replay (proposed with this spec; Christian, Nov 2 2026). From M9 the binding carries the job events
  alone, and the status events come from the record (D27).
- **D7** The API refuses a template the factory can't run: a repo the worker doesn't know, a pool other than
  `default`, a time limit above 3 hours (a worker's deadline is 4.5, [operator](operator.md) D9), a job spec above
  its limit (D5, D22) (proposed with this spec; Christian, Nov 2 2026).
- **D8** When the API's broker connection comes back, every open stream gets a fresh `state`, since events were missed
  meanwhile (proposed with this spec; Christian, Nov 2 2026).
- **D9** The API gets no `.env.docker`: it needs none of its secrets (proposed with this spec, for the orchestrator
  too; Christian, Nov 2 2026). The orchestrator reads one of them ([orchestrator](orchestrator.md) D19). Amended by
  [inputs](inputs.md) D3: the API takes the bucket and the workers' AWS credentials of the workers' Secret, and none of
  its other variables.
- **D10** Removed (Nov 15 2026).
- **D11** A template ignores the fields it doesn't know, as the contracts' models do (contracts R9), so a job spec of
  M1, which carries a `session`, serves as a template (orchestrator I1 submits M1's I1 job) (taken while implementing,
  by the implementing session, Nov 2 2026).
- **D12** The API's queue for events is named `factory.api.<8 random hex digits>`, so the management API shows whose it
  is (I4); FastAPI's keep-alive comment is `: ping` (taken while implementing, by the implementing session, Nov 2
  2026).
- **D13** Removed (Nov 15 2026); the names on k8s are [k8s](k8s.md) D12's and R3's.
- **D14** (M3) A new task names a playbook ([playbooks](playbooks.md) D7), or gets the default, `question`; a playbook
  with `task_template` (M3's `job`) carries M2's job template (Christian, Nov 3 2026).
- **D15** (M3) An approval is refused while a job of the task is queued or running, as a reply is
  ([orchestrator](orchestrator.md) D15), and when the task's newest question names no job to approve: it would approve
  nothing (Christian, Nov 3 2026).
- **D16** (M5) A bearer token, one for all clients: the API is on the tailnet, and every pod of the
  cluster reaches it, a job's included, on a cluster that enforces no NetworkPolicy and whose configuration stays as
  it is ([k8s](k8s.md) D1 to D3). One token and no users: Christian is the one user, and `srt`,
  the TUI and the Linear adapter send it (Christian, Nov 9 2026). The token is `docker/.env`'s, made as the broker's
  password is (RUNTIME.md), and never `.env.docker`'s, which every job gets.
- **D17** (M5) R24's header is read as HTTP reads credentials, `auth-scheme 1*SP token68` (RFC 9110 11.4, which
  replaced RFC 7235 with the same grammar). First the spaces and tabs at the start and the end of the field's value are
  left out, since they aren't part of it (RFC 9110 5.5; uvicorn strips them already, an ASGI transport may not). What
  is left passes only when it is `Bearer` in any case (RFC 9110 11.1), one or more spaces, and the token, exactly.
  Anything else gets 401, as a header without the token does: a tab between `Bearer` and the token (alone or with
  spaces), `Bearer` with nothing after it, `Bearer` with the token right after it, white space inside the token, or
  another token (taken while implementing, Nov 10 2026). So does a header with another white-space character at either
  end, a vertical tab or a form feed: RFC 9110 5.5's optional white space is spaces and tabs only, so that character
  stays part of the value. Only the request's first `Authorization` header is read, since a sender sends the field
  once (RFC 9110 5.3: it isn't a list); a later one is not looked at (Christian, Nov 10 2026).
- **D18** (M5; proposed Nov 11 2026; Christian, Nov 13 2026) No send timeout and no TCP
  keepalive on the streams. On k8s the API's peer is the operator's proxy, which kept its connection while the client's
  host was off the tailnet for about 70 seconds, and the same stream resumed with every event, the held ones in one
  burst about 40 seconds after the tailnet was back, none lost or doubled ([k8s](k8s.md) O2, Nov 11 2026, before
  [clients](clients.md) D15's read timeout): a keepalive would reach
  only the proxy, and a send timeout would fire only once the proxy's and the kernels' buffers are full (not tested). A
  stale stream costs its buffer and its task's binding until its connection fails (R18).
- **D19** The four writes, `POST /tasks`, `/tasks/{id}/messages`, `/tasks/{id}/approvals` and `/tasks/{id}/cancel`,
  take an optional `request_id`, a UUID the client chooses, which becomes the new task's or message's own ID and the
  answer's `id`; a client that lost an answer sends the write again with the same ID and gets the first answer (R25).
  Without one the API makes the ID, as before; `srt` and the TUI send none. It isn't called `id`: a template ignores
  the fields it doesn't know (D11), so a stray `id` in an old template would pin a task's ID. The primary keys of
  `tasks` and `messages` are its uniqueness constraint, so the store doesn't change (Christian, Nov 15 and 16 2026:
  the Linear adapter then sends a write whose answer it lost again, [linear](linear.md) D25).
- **D20** (Christian, Nov 22 2026) The management API's client opens a new connection for every call, with no
  keep-alive (`httpx.Limits(max_keepalive_connections=0)`). RabbitMQ's management server closes an idle keep-alive
  connection after 5 seconds, and httpx keeps an idle one for 5 seconds too (its default `keepalive_expiry`, httpx
  0.28.1), so the first call of the TUI's poll of `/queues` every 5 seconds ([clients](clients.md) D4, R5) raced the
  server's close, and R14 answered 503 to 8 polls of 1216 on the cluster. The cost: a TCP connection per call inside
  the cluster, four per `/queues` poll. The client makes the workers' account too (R31), under the same rule.
- **D21** (Christian, Dec 2 2026) `srt session pull` downloads through the API, so `srt` needs only the API's URL and
  token ([clients](clients.md) D19). The API serves a session file by file, a listing and one file per request, not one
  archive, so that a later web viewer can open single files (a transcript, a tool result, a subagent's transcript).
  The listing and the reading are functions of `storage.py`, beside the worker's restore and with its path checks
  (R26), which a later server-rendered viewer can call directly. The API reads with the workers' identity, which it
  holds for a task's inputs ([inputs](inputs.md) D3) and whose policy allows `s3:ListBucket` on the bucket and
  `s3:GetObject` on its objects (RUNTIME.md), so no IAM user, policy or Secret changes; it hands out no presigned links,
  as [inputs](inputs.md) D2 has it. Replaces D5's "no S3 for the API" for sessions: AWS credentials on the host were
  the one thing `srt` needed beyond the API.
- **D22** (M7) A job spec is at most 256 KiB, not 1 MiB (`MAX_SPEC_BYTES` in `contracts.py`) (Christian, Dec 6 2026).
  Why: a job's spec is also its `FactoryJob`'s `spec.job` and its ConfigMap's file ([operator](operator.md) D5, D6),
  and 256 KiB, four times the largest real one (a prompt of 60 KB, Dec 6 2026), keeps a wide margin below a
  ConfigMap's 1 MiB. It replaces D5's and D7's 1 MiB.
- **D23** (M7) `GET /queues` counts the jobs waiting to start from Postgres, the jobs recorded `queued`, in place of
  the jobs queue's depth (Christian, Dec 6 2026). Why: the waiting jobs are `FactoryJob`s, and the API needs no
  Kubernetes token to count them; `srt queues` and the TUI's footer keep working unchanged.
- **D24** (M9) A task is a `PlaybookRun`, and a reply, an approval or a cancel a `RunMessage` ([operator](operator.md)
  R23, R24), which the API creates in place of its rows (R27, R28); the orchestrator records them when the operator's
  call brings them ([orchestrator](orchestrator.md) D45), so the API writes no row ([store](store.md) R36). Its checks
  (R5, R9 to R11) stay, and are advisory: they read the record, which may not hold an input just created, and the
  orchestrator checks every input again, its verdict the one that counts ([orchestrator](orchestrator.md) D46). A task
  without a run, one made before the switch, takes no input: it gets a 409 (R28) (Christian, Dec 10 2026; from M9's
  cleanup, [contracts](contracts.md) D29, before which such a task took its input through the outbox). Why: a task
  made through the API and one made with `kubectl apply` take one path, the orchestrator is the record's only writer,
  and the checks still answer `srt`, the TUI and the Linear adapter at once. It replaces D4's outbox and
  [store](store.md) D4's writes.
- **D25** (M9) A run's or a message's name is its ID, a UUID: the request's `request_id`, or one the API draws (D19); a
  run or a message of that name that exists, found before the create or by the create's "already exists", makes the
  request R25's repeat (Christian, Dec 10 2026). Why: the `request_id` stays the task's or the message's own ID, so
  R25, the Linear adapter's lookup of its own writes ([linear](linear.md) R10, R16) and the inputs' keys
  ([inputs](inputs.md) R6, D18) stay as they are, and the API knows the ID before it uploads a task's files. The
  resource's `metadata.uid` as the ID was not taken: the API would learn it only from the create's answer.
- **D26** (M9) The API reads the record from Postgres. A task Postgres doesn't hold yet, whose run exists, is answered
  from the run (R29), so a read right after `POST /tasks` finds the task; a message not yet recorded isn't merged into a
  timeline (Christian, Dec 10 2026). Why: a run reaches the record only at the operator's next call, a second or so
  later; a write sent again is R25's repeat, and `srt reply --follow` waits for `taken_at` anyway ([clients](clients.md)
  R2), while merging the run's messages would cost a Kubernetes list on every timeline read. A run the orchestrator
  refuses after the API's 201 (their checks are advisory, D24, and may disagree during a deploy) is never recorded: the
  Linear adapter, whose link to a task waits for the task's record and repeats its write until then ([linear](linear.md)
  D30), then gets R25's 422 and shows the refusal, and `srt` R30's close.
- **D27** (M9) The status stream comes from Postgres: the API sends a followed task's rows of `status_events`
  ([store](store.md) R34), which the orchestrator writes in the transaction of the change each reports
  ([orchestrator](orchestrator.md) D47), read at least once a second; the job events still come from RabbitMQ, and a
  status event from the broker is dropped (R30) (Christian, Dec 10 2026). It replaces D6's binding of `task.<id>.#` for
  the status events. Why: the orchestrator has no broker connection ([orchestrator](orchestrator.md) D49); the events,
  their `seq` and every client stay as they are, and a stream can't miss a status event between its `state` and the rows
  after it. A watch on the runs was not taken: one status write can stand for several changes, so it can't give each
  event its `seq`.
- **D28** (M9) The API makes the workers' broker account at its start (R31), with the admin account and the management
  API's client it holds (D20; [contracts](contracts.md) R5a) (Christian, Dec 10 2026). Why: the orchestrator keeps no
  broker access ([orchestrator](orchestrator.md) D49). Its three idempotent `PUT`s set the account's rights whatever
  they were, so an account made before M9's cleanup is narrowed to [contracts](contracts.md) R5a's at the API's start
  ([contracts](contracts.md) D29). Accepted: a broker whose volume is replaced while the API runs has no workers'
  account until the API restarts, which [RUNTIME.md](../RUNTIME.md) says to do.
- **D29** (M9) The API reaches the Kubernetes API with httpx and the token of its own ServiceAccount, `factory-api`
  ([k8s](k8s.md) D43), read from its file for each call, since the kubelet rotates it; its Role allows
  `create` and `get` on `playbookruns` and `runmessages` and nothing else ([k8s](k8s.md) R2) (Christian, Dec 9 and 10
  2026). Why: the API creates the resources and reads one by name (R25, R28 to R30), and needs neither a watch nor a
  patch, since a cancel is a message; it must never hold the workers' ServiceAccount or an admin token. D16's bearer
  token stays the clients' way into the API.
- **D30** Removed (M9's cleanup, [contracts](contracts.md) D29): `FACTORY_API_RUNS` and the chart's `api.runs`
  ([k8s](k8s.md) D46) went; every new task is a run (R27), and a value still set is ignored (R1).
- **D31** (M10) A workspace's playbooks come from the record: when a task names one, the API reads its current version
  from Postgres ([store](store.md) R38), which the orchestrator writes once it has checked the `Playbook`
  ([orchestrator](orchestrator.md) D51, R59), and loads it with the playbooks' loader, once per version (R33). The
  built-in playbooks come from the image, loaded at the start as before (R2), and until M10's cleanup
  ([contracts](contracts.md) D32) the mounted folders too, a recorded playbook taking a folder's place (Christian, Dec
  15 2026). Why: a new or changed playbook reaches the API with no ConfigMap and no restart, and a broken one in the
  record can't stop the API's start, which reads none of them; the checks stay advisory (D24), so a version the
  orchestrator takes a moment later changes nothing that counts.
- **D32** (M10) `FACTORY_DEFAULT_PLAYBOOK` names a built-in playbook or, until M10's cleanup, a mounted folder, checked
  at the start as before (R2); one that names a playbook only the record holds fails the start (Christian, Dec 15
  2026). Why: the chart doesn't set it, so it is `question` on a deployment, and the start reads nothing of the
  record's playbooks (D31).

## Requirements

### Start

- **R1** `python -m shibui_runtime.factory.api`, configured by `DATABASE_URL`, `AMQP_URL`, `RABBITMQ_MANAGEMENT_URL`
  (with its credentials, `admin` and the password of [contracts](contracts.md) R5a), `FACTORY_API_PORT` (default 8000)
  and, from M5, `FACTORY_API_TOKEN` (R24); for a task's inputs and the sessions (R26), `FACTORY_S3_BUCKET`,
  `AWS_REGION` and the AWS credentials ([inputs](inputs.md) R2). It listens on all interfaces of its container; from
  outside the cluster only the tailnet's Ingress reaches it ([k8s](k8s.md) R7, R8). From M9 also
  `FACTORY_WORKER_AMQP_URL` (R31), required, and its pod's ServiceAccount token, CA and namespace, read as R32 says;
  `FACTORY_API_RUNS`, which an older chart set, isn't read, and any value of it is ignored ([contracts](contracts.md) D29).
- **R2** At start: the store's migrations ([store](store.md) R4); then the broker: it declares `factory.events` and the
  dead letters (contracts R3), from M9 makes the workers' broker account (R31),
  and declares its own queue for events (exclusive, auto-delete, no bindings yet); then it serves. A failure exits
  non-zero. M3: before the broker, the playbooks from `FACTORY_PLAYBOOKS_DIR` and the workspace's
  ([playbooks](playbooks.md) R1, R5); a playbook that fails its checks, or a `FACTORY_DEFAULT_PLAYBOOK` that names none
  of them, exits non-zero. (M10) The workspace's are the conf directory's folders until M10's cleanup, and none after
  it; the start reads no playbook of the record (D31), so none there stops it, and `FACTORY_DEFAULT_PLAYBOOK` names one
  the start loaded (D32).
- **R3** `GET /health`: 200 when Postgres and the broker answer; 503, naming which doesn't, otherwise.

### Tasks

- **R4** (M3) `POST /tasks` takes `playbook` (D14; default `FACTORY_DEFAULT_PLAYBOOK`, `question` unless set) and
  `source` (`tui`, `web`, `linear`, `api` or `kubectl`, the contracts' values; default `api`; `linear` from M4,
  [linear](linear.md) R40; `kubectl` from M9, [contracts](contracts.md) D26). M4: an optional `linear_issue`, for every
  playbook, `job` included ([linear](linear.md) D13, R40): the task's Linear issue, stored on the task and never
  changed afterwards ([store](store.md) R21), and not a field of a job template. For a playbook with `task_template`
  ([playbooks](playbooks.md) R2), the rest is a template (D3): `repo`, `ref` (default `master`), `prompt`,
  `result_schema`, `tools`, `model`, `effort`, `limits`, `pool` (default `default`); each field means what it means in
  `ClaudeJob`, and the contracts' models validate it (`ToolPolicy`, `Limits`). For any other playbook, the rest is
  `repo`, `ref` (default `master`) and `prompt`; a template's field is refused (422), since the playbook's templates
  declare them. An optional `request_id`, for every playbook, the task's own ID (R25), and not a field of a job
  template. Optional `files`, for every playbook, and not a field of a job template either ([inputs](inputs.md) R1,
  R4). (M9) The task is a `PlaybookRun` (R27).
- **R5** The checks of D7, each a 422 with its reason: the playbook is one the API loaded (R2, from M10 R33; the reason
  names them); the repo is in the factory's map (`REPO_URLS`, worker R9). For a playbook with `task_template`: the pool
  is `default`, the only one before M6; `limits.timeout_s` is at most 10,800; a `ClaudeJob` rendered from the template
  validates, and its JSON is at most 256 KiB (D22). For the other playbooks: the prompt is at most 64 KiB of UTF-8. M4:
  a `linear_issue` matches `^[A-Z][A-Z0-9]*-[0-9]+$`; any other string, the empty string included, is refused (absent or
  `null` means none). It isn't checked against `FACTORY_LINEAR_KEYS`, which are the orchestrator's. (M9) The checks
  are advisory for a run (D24): the orchestrator checks it again ([orchestrator](orchestrator.md) D46, R48).
- **R6** Removed (M9's cleanup, [contracts](contracts.md) D29): `POST /tasks` creates a `PlaybookRun` (R27) and writes
  no row.
- **R7** `GET /tasks`: the newest first, filtered by `state` (repeatable) and `id_prefix`, at most `limit` (default 50,
  at most 500). Each task with its ID, repo, ref, state, phase, question, cost, `status_seq` (the `seq` its next status
  event takes), creation and last change, and its latest job's ID, state and attempt. M3: and its playbook. M4: and its
  `linear_issue`, `null` without one ([linear](linear.md) R40).
- **R8** `GET /tasks/{id}`, the task's timeline: R7's fields (M4: `linear_issue` among them) and its template; its jobs
  in order, each with its state, attempt, the session its spec writes to and the session it reported (a job that failed
  in its setup reports none), the job it resumes, worker, times, result, failure, cost, turns, duration, artifact keys
  and warnings, its second worker
  ([orchestrator](orchestrator.md) R13); its messages in order, each with the job it started and whether it was refused
  ([orchestrator](orchestrator.md) R6a), and its inputs ([inputs](inputs.md) R7). M3: also the task's playbook and spec;
  each job's template and `params`; each message's `taken_at` and `approves_job_id`; and the decisions in order, each
  with its trigger, call, action, template, reason, verdict, the job or question it led to, model, cost, duration and
  time, without its input and output (R23). An unknown task: 404. The task and its timeline are read in one read-only
  transaction, one snapshot ([store](store.md) R27), here and for R15's `state`. Accepted (Christian, Dec 9 2026), as
  [store](store.md) R30 recorded the same window for 0009: until the same rollout replaces it, a `linear` pod of the
  image before M8's cleanup, whose job model requires `lease_until`, `last_heartbeat_at` and `heartbeat_s`, can't read
  a new `api` pod's timeline, which no longer carries them ([store](store.md) R33): its reads of a timeline fail for
  now, and its prompts wait for its next sweep ([linear](linear.md) R8, R10). (M9) A task Postgres doesn't hold yet:
  R29.

### Inputs

- **R9** `POST /tasks/{id}/messages` (`text`, `source`, and optional `files`, [inputs](inputs.md) R1): 409 unless the
  task is `done`, `failed` or `waiting` with no job queued or running (a task is `running` while its job is,
  [orchestrator](orchestrator.md) R7, R34; M3: a task is
  `running` while a decision is due, orchestrator R30); 422 when the job the reply would start fails R5's checks (M3:
  for a playbook with `task_template` only, where the reply is the next job's prompt; for the other playbooks, a reply
  above 64 KiB of UTF-8); then the checks of its files ([inputs](inputs.md) R5); otherwise R28's `RunMessage`, its
  files put before it ([inputs](inputs.md) R6); 202 with the message's ID, `request_id` when given (R25).
- **R10** (M3) `POST /tasks/{id}/approvals` (`approved`, `text`, `source`): 409 unless the task is `waiting` with no job
  queued or running, and its newest question names a job (its `approves_job_id`,
  [store](store.md) R19) (D15); when it names none, the 409's detail says to reply instead; 422 for a text above 64 KiB
  of UTF-8; otherwise R28's `RunMessage`; 202 (R25). The orchestrator hands it to the router
  ([orchestrator](orchestrator.md) R9).
- **R11** `POST /tasks/{id}/cancel` (`reason`, `source`): 409 for a cancelled task, 422 for a reason above 64 KiB of
  UTF-8; otherwise R28's `RunMessage`, the reason as its text; 202 (R25).
- **R12** R9 to R11 answer 404 for an unknown task, from M9 one Postgres doesn't hold and no run has (R29). Their
  checks read the task's committed state, or R29's for a task not yet recorded, and from M9 they are advisory (D24);
  the orchestrator checks again when the operator's call brings the message, since the state can change meanwhile
  ([orchestrator](orchestrator.md) R8 to R10, R50). R28 makes their writes, and gives a task without a run its 409.
- **R13** Removed (M9's cleanup, [contracts](contracts.md) D29): no outbox; the API publishes no command.

### Queues

- **R14** `GET /queues`: first, from M7 (D23), the entry `jobs.default`, which always exists and whose messages ready
  are the jobs recorded `queued` in Postgres, with none unacknowledged and no consumers; then, for
  `factory.dead-letters`, from RabbitMQ's management API: the messages ready
  and unacknowledged, and the consumers. 503 when the management API doesn't answer.

### Events

- **R15** `GET /tasks/{id}/events`, `text/event-stream`; 404 for an unknown task. First the API makes sure its queue is
  bound to `task.<id>.#` (one binding per task with at least one open stream, contracts R4), then sends `event: state`
  with the task as R8 gives it, then each of the task's events as it arrives: `event: <the event's kind>`, `data: <the
  event's JSON>`, unchanged. Since the binding comes before the state, no event falls between the two. A status event
  can be in both: one whose `seq` is below the state's `status_seq` is in the state already, and the first one after
  it should carry `status_seq` (contracts R16). A job's own events count from 0 per attempt, and the state shows its
  jobs, not their streams' positions. (M9) From M9 the binding is `task.<id>.job.#` and the status events come from
  Postgres (R30), from the state's `status_seq` on, so none of them is in the state already.
- **R16** No replay (contracts R17): the stream sends no `id:` and ignores `Last-Event-ID`. A client that reconnects
  gets a new `state` and the live stream from then on.
- **R17** Each stream has its own buffer of 10,000 events. A stream that falls that far behind gets `event: overflow`
  and is closed; the other streams don't wait for it (DESIGN.md "Backend API": every client independent of the
  others).
- **R18** A comment line every 15 seconds keeps an idle stream open. A client that disconnects is noticed by the next
  one at the latest; its buffer goes, and after a task's last stream the task's binding. M5: a client whose host
  vanishes without closing its connection isn't noticed by the next comment, and the stream stays until its connection
  fails (D18, [k8s](k8s.md) O2).
- **R19** When the API's broker connection was lost and is back (aio-pika's robust connection restores the queue and
  its bindings), every open stream gets a new `state` event, since events were missed meanwhile (D8). A binding whose
  unbind failed while the connection was down stays recorded, as aio-pika keeps it to restore, and once the connection
  is back it is unbound if the task still has no stream. (M9) The stream's status events go on from that new state's
  `status_seq` (R30).
- **R20** Each event is validated against the contracts' `Event` before it is sent; an invalid one is dropped and logged
  (contracts R8; events are transient, and the API's queue has no dead-letter exchange), and so is every status from
  the broker (R30). A stream ends only at R17's
  `overflow`, from M9 at R30's close for a run refused or gone, when the client closes it or its connection fails (R18),
  or at a stop of the API (SIGTERM), which cuts the open streams after 3 seconds so that it exits within the pod's
  10-second grace period ([k8s](k8s.md) R2); uvicorn's graceful shutdown would wait for every stream.

### Deployment

- **R21** The Deployment `api` ([k8s](k8s.md) R3, D28): the runtime image with the entrypoint `python3 -m
  shibui_runtime.factory.api`, the port 8000, `DATABASE_URL` with Postgres's password ([store](store.md) R23),
  `AMQP_URL`, `RABBITMQ_MANAGEMENT_URL` and `FACTORY_API_TOKEN` (R24), the passwords and the token from the Secret
  `factory-env` ([k8s](k8s.md) R10), ready once its port listens ([k8s](k8s.md) D24). No `.env.docker` (D9); three of
  its variables by key from `factory-env-docker`, and `AWS_REGION` ([inputs](inputs.md) R2), for a task's inputs and
  the sessions (R26). (M9) Its pod runs as the ServiceAccount `factory-api` and mounts its token ([k8s](k8s.md) D43,
  R2); it gets `FACTORY_WORKER_AMQP_URL` as the workers' `AMQP_URL` ([k8s](k8s.md) R4) (R31).
- **R22** Removed (Nov 15 2026); the ports, the names and RabbitMQ's node are [k8s](k8s.md) R3's and R8's.

### Decisions (M3)

- **R23** (M3) `GET /tasks/{id}/decisions`: the task's decisions in order, each as R8 gives it and with its input and
  its output or failure ([store](store.md) R17), for `srt replay` ([clients](clients.md) R12). An unknown task: 404.

### M5: the token

- **R24** `FACTORY_API_TOKEN` is required, at least 32 characters; a missing or shorter one fails the start, naming the
  variable and not its value. Every route but `GET /health`, FastAPI's own (`/docs`, `/openapi.json`) included, asks
  for `Authorization: Bearer <the token>`, read as D17 says and compared in constant time; without it, or with
  another, the answer is 401 with `WWW-Authenticate: Bearer`, before anything else is read or checked, the body
  included (a middleware, ahead of FastAPI's routing, which would parse and validate the body first), so neither a 422
  nor an unknown task's 404 comes before it. The token is never logged, and neither is the header. `/health` stays
  open, for people.

### Repeatable writes

- **R25** (D19) A request whose `request_id` names a row that exists is a repeat: for `POST /tasks` a task with that
  ID, for R9 to R11 a message of that ID, of the task and of the route's kind (`reply`, `approval`, `cancel`). It is
  answered with the first request's status (201 for a task, 202 for a message) and that ID, and nothing is written,
  published or woken; its body isn't compared. The lookup comes after R24's token, the body's validation (FastAPI's
  422) and R12's 404, and before every other check: R5's, the state and job checks of R9 to R11, and the 64 KiB
  checks. So a cancel repeated after its task ended, or an approval repeated after a newer question, still gets its
  first 202. A `request_id` on R9 to R11 that names a message of another task, or of another kind, gets 422 saying
  so. Only a request that was taken is remembered: one answered 4xx wrote nothing, and its repeat is a new request. A
  repeat sent while the first's transaction is still open waits on the key and, once the first commits, fails with
  the key's conflict, which answers 500, left unhandled; its next try gets the first answer. (M9, D25) A row is also a
  resource: for `POST /tasks` a `PlaybookRun` of that name; for R9 to R11 a `RunMessage` of that name whose `run` is
  the task and whose `type` is the route's kind, another `run` or `type` getting the 422 above. The lookup reads
  Postgres, then the cluster (a `get`, which fails as R29's does), and a create answered "already exists" (R27, R28)
  is looked up the same way and answered as a repeat, so a repeat sent while the first is still under way gets the
  first answer; a repeat of `POST /tasks` whose run is `Refused` ([operator](operator.md) R29) gets 422 with the
  run's `message`, as its `GET` gets R29's answer. A `request_id` on `POST /tasks` that names no task and no run, but
  a recorded message, gets 422 saying so, since a run's prompt message takes the task's ID
  ([orchestrator](orchestrator.md) R48).

### Sessions

- **R26** (D21) A session's files as [worker](worker.md) R12 restores them, read from S3 by `storage.py`'s
  `session_files` and `read_session_file`:
  - `GET /sessions/{session_id}`: a JSON list of the session's files, each with its `path` and its size in `bytes`,
    from one listing: first the transcript, `sessions/<session id>.jsonl`, as `<session id>.jsonl`; then each object
    under `sessions/<session id>/`, in the listing's order, as `<session id>/<its path under the directory>`,
    normalised. The paths are relative to the directory `claude -r` reads. A key ending in `/`, an empty path, or a
    path that resolves outside `<session id>/` is never listed (`contracts.session_path`), only logged.
  - `GET /sessions/{session_id}/files/{path}`: one file's bytes, whole, as `application/octet-stream`. `path`, which
    may contain `/`, is a path that a fresh listing holds; nothing else is served.
  - 404 for a session without a transcript in the bucket, and so for every file of it; for a path the listing doesn't
    hold, a path outside the session's keys among them; and for an object gone between the listing and the read (the
    bucket's lifecycle rule). The detail names the missing key or path.
  - 503 when S3, AWS or the network fails (the errors `storage.py`'s `_s3_errors` names), as for an input's put (R6),
    with a detail that names the failing call, `listing s3://…` or `reading s3://…`, and never a credential. Anything
    else, a bug, isn't caught (500).
  - A `session_id` that isn't a UUID gets FastAPI's 422. R24's 401 comes before any of them.

### M9: runs and messages

- **R27** (M9, D24, D25) `POST /tasks`, after R25's repeat lookup, R5's checks and the files' checks and puts
  ([inputs](inputs.md) R5, R6), creates in its namespace a `PlaybookRun` ([operator](operator.md) R23) named by the
  task's ID, with `fieldValidation=Strict`: `playbook` (the request's, or the default, R4), `repo`, `ref` and `prompt`;
  for a playbook with `task_template` also `template`, the job template as R4 takes it and the task's `template` holds
  it ([store](store.md) R6); `linearIssue` when given; `source`; and `files`, each put file's `name`, `key`, `sha256`
  and `bytes`. It writes nothing in Postgres. The answer: 201 with the task's ID, `request_id` when given (R25). A
  create the cluster answers with 409 (already exists) is R25's repeat; with 400 or 422 (the cluster refuses the
  object): 422 with the API server's message; no answer within 30 seconds, a 403, a 429 or a 5xx: 503, naming the call.
  After a refusal or a failure the files already put stay, as [inputs](inputs.md) R6's failed put leaves them.
- **R28** (M9, D24, D25) R9 to R11 for a task with a run, one whose `run_uid`
  Postgres holds ([store](store.md) R35) or one Postgres doesn't hold whose run exists (R29): after R25's repeat lookup,
  R12's 404 and their own checks (their 409s and 422s, and a reply's files, [inputs](inputs.md) R5, R6), the API gets
  the run and creates in its namespace a `RunMessage` ([operator](operator.md) R24) named by the message's ID, with
  `fieldValidation=Strict`: `run` the task's ID, `type` the route's (`reply`, `approval` or `cancel`), `text` (a
  cancel's `reason`), `approved` for an approval, `files` for a reply (as R27's), `source`; with the label
  `shibui-runtime.crichter.io/run`, the task's ID, and an owner reference to the run, with its uid, `controller: true`
  and no `blockOwnerDeletion`, as [operator](operator.md) R25 gives one. It writes nothing in Postgres, and answers 202
  with the ID. For a task Postgres holds, a run the `get` doesn't find (deleted by hand, [operator](operator.md) D31) or
  one whose uid isn't the task's `run_uid` (a run applied again under its name, which [orchestrator](orchestrator.md)
  R49 refuses): 409, saying that the task's run is gone. A task Postgres doesn't hold whose run R28's `get` finds
  `Refused` or doesn't find, also when R12's `get` still found it, is R29's: 404. The create's answers are R27's. A task
  Postgres holds without a run, one made before runs, gets 409 saying that the task was made before runs, after R25's
  lookup in Postgres (a repeat of a write the old API took gets its first answer) and before R9 to R11's own checks,
  any file's upload and any cluster call: nothing is written, put or created.
- **R29** (M9, D26) A task Postgres doesn't hold is looked for as a run of its ID (a `get`). Found, and its status not
  `Refused` ([operator](operator.md) R29), `GET /tasks/{id}` and R15's `state` answer it from the run: its ID, repo,
  ref, playbook, `linear_issue`, template and source from its spec; state `running`, no phase, question or job, cost
  0, `status_seq` 0, created and last changed at the run's `creationTimestamp`; and one message, its prompt (kind
  `prompt`, the task's ID as its ID, the spec's `prompt`, its `files` as its inputs, not refused and not taken). R23
  answers it no decisions, and R9 to R11 check it in that state. A run whose status is `Refused` is no task: 404, its
  detail naming the run's `message`. No run: 404, as before. A `get` that fails (no answer within 30 seconds, a 403,
  a 429, a 5xx): 503, naming the call. `GET /tasks` lists only the tasks Postgres holds.
- **R30** (M9, D27) The status stream: R15's binding is `task.<id>.job.#`, the job events alone. After the `state`,
  beside the job events as they arrive, a stream gets each of its task's rows of `status_events` ([store](store.md) R34)
  whose `seq` is at least that `state`'s `status_seq`, in `seq` order and each once, as R15 sends an event (`event: <the
  event's kind>`, `data: <the event's JSON>`); the API reads the rows of every task with an open stream at least once a
  second. A new `state` (R19) moves the stream on to that state's `status_seq`. While the followed task isn't in
  Postgres, the API also gets its run once a second, with its read of the rows, when the read of the rows succeeds, and
  closes the stream once the run is `Refused` ([operator](operator.md) R29) or gone, so that a client that opens it
  again gets R29's 404 (`srt submit --follow` then ends with 1, [clients](clients.md) R4). A read that fails is logged
  and tried again a second later, and the streams stay open. Every `task_status` or `job_status` from the broker is
  dropped and logged (R20), whoever sent it.
- **R31** (M9, D28) At start, after its declarations (R2), the API makes sure the workers' broker account exists: three
  idempotent `PUT`s to the management API at `RABBITMQ_MANAGEMENT_URL`, through its client (D20): the user and password
  of `FACTORY_WORKER_AMQP_URL`, without tags; its permissions; its topic permissions on `factory.events`
  ([contracts](contracts.md) R5a), which narrow an existing account to those rights. The URL has to name a user and a
  password, and a user other than `AMQP_URL`'s and the management API's, whose rights the `PUT`s would overwrite. Such a
  URL, or a call that fails, fails the start with a non-zero exit, and k8s restarts it.
- **R32** (M9, D29) The Kubernetes client: httpx to the API server that k8s's `KUBERNETES_SERVICE_HOST` and
  `KUBERNETES_SERVICE_PORT` name ([k8s](k8s.md) R3), with the pod's ServiceAccount token, read from
  `/var/run/secrets/kubernetes.io/serviceaccount/token` for each call, and the cluster's CA and the namespace from the
  same directory; each call times out after 30 seconds. It makes only R25's and R27 to R30's calls: `create` and `get`
  of `playbookruns` and `runmessages` in that namespace. A missing token file fails the call (R27 to R29's 503), not the
  start. Neither the token nor the header is logged. The code that talks to Kubernetes is one module behind a small
  protocol, so that the tests use a fake (A12).

### M10: a workspace's playbooks

- **R33** (M10, D31) For `POST /tasks` naming a playbook that isn't a built-in (R2), R5's check of the playbook reads,
  in one read-only transaction ([store](store.md) R27), that name's row of `playbooks` ([store](store.md) R38). With a
  current version, the playbook is that version, loaded from its files in `playbook_versions` ([store](store.md) R37) as
  [orchestrator](orchestrator.md) R58 loads a `Playbook`'s (written into a folder named after the playbook, the
  playbooks' loader run on it unchanged, [playbooks](playbooks.md) R5, D61) the first time the API meets that version,
  and kept in memory by name and version for every later task that names it, since a version never changes. Until M10's
  cleanup a name with a current version takes the place of a mounted folder of that name, and one without (never
  recorded, or deleted, [orchestrator](orchestrator.md) R61) is the folder's when there is one. A name that doesn't
  match [playbooks](playbooks.md) R1's pattern (`contracts.NAME_PATTERN`, as [orchestrator](orchestrator.md) R58 checks
  it) has no row, since R58 records none, so its row isn't read: it is a name without a current version (Christian,
  Dec 16 2026). A name with neither is not loaded: R5's 422, whose reason names the built-ins, until the cleanup the
  folders, and the names `playbooks` holds with a current version, which the same transaction reads for this 422 alone
  (Christian, Dec 16 2026). A recorded version that fails to load (one the orchestrator took under an earlier image) is
  refused with 422 too, its reason saying that the playbook fails its checks, with the loader's first failure; it isn't
  kept, so a later task loads it again. Until M10's cleanup such a version gives a mounted folder of its name its place
  back, when there is one, as [orchestrator](orchestrator.md) R62 skips it for the folder. The read writes nothing; the
  orchestrator's check at the run call is the one that counts ([orchestrator](orchestrator.md) D46, R48).

## Not in scope

- Users, scopes or a token per client (D16); the webhook, which is the [Linear adapter](linear.md)'s; a web UI.
- S3 beyond a task's inputs ([inputs](inputs.md)) and R26's reads of sessions, and `prompt_key` (D5); deleting tasks.
- (M9) A timeline that shows messages not yet recorded, and `GET /tasks` listing tasks not yet recorded (D26); a watch
  on the resources (D27); a task's run made again from the record for a task whose run is gone (R28's 409).
- (M10) Reading a `Playbook` resource, or any Kubernetes right on `playbooks` ([k8s](k8s.md) D47): the API reads the
  record (D31); a workspace playbook read at the start; a `FACTORY_DEFAULT_PLAYBOOK` that names a playbook only the
  record holds (D32).

## Open checks

- **O1** Answered: see R18 and D18.

## Acceptance

Offline, in CI, with the in-memory store `MemoryStore` (`shibui_runtime.factory.store`) and the fake broker
`FakeApiBroker` (`tests/test_factory_api.py`); the requests through httpx's ASGI transport, the event streams through
uvicorn on `127.0.0.1:0` in the test's process, since httpx's ASGI transport returns a response only after the app has
finished (httpx 0.28.1), and a stream doesn't finish while it is followed (R20); and a few scenarios of A1, A2, A7 and
A10 (R8's timeline and R23's decisions read, R25's lookup of a message the record holds and of a task, R12's 404 and
R28's 409, one request after another) also over a `PgStore` on Postgres in CI, as
[store](store.md) I2:

- **A1** `tests/test_factory_api.py`: R4, R5 and R27, offline; R25's lookup of a task also on Postgres in CI.
- **A2** `tests/test_factory_api.py`: R9 to R12 and R28, offline; R12's 404 and R28's 409 also on Postgres in CI.
- **A3** Removed (M9's cleanup): R13 went.
- **A4** `tests/test_factory_api.py`: R15 to R20, offline.
- **A5** `tests/test_factory_api.py`: R3, R14, D20 and D23, offline.
- **A6** Removed (Nov 15 2026).
- **A7** `tests/test_factory_api.py`: R4, R5, R8, R10 and R23, offline; R8 and R23 also on Postgres in CI.
- **A8** `tests/test_factory_api.py`: R4, R5, R7, R8 and [linear](linear.md) R40, offline.
- **A9** `tests/test_factory_api.py`, `tests/test_factory_k8s.py`: R24, D16, D17 and [k8s](k8s.md) A6, offline.
- **A10** `tests/test_factory_api.py`: R5, R12, R25 and D19, offline and on Postgres in CI.
- **A11** `tests/test_factory_api_sessions.py`, `tests/test_factory_api.py`: R26 and D21, R24 on R26's routes included,
  offline.
- **A12** (M9) `tests/test_factory_api.py`: R1, R2, R4, R5, R7 to R12, R14, R15, R19, R20, R25 and R27 to R32, D24 to
  D29, and from M9's cleanup R28's 409 and `FACTORY_API_RUNS` ignored, with fakes of the Kubernetes client and the
  management API, offline; R30's read of
  `status_events` also on Postgres in CI.
- **A13** (M10) `tests/test_factory_api.py`: R2's and R5's M10 parts, R33, D31 and D32, with the record's playbooks in
  the in-memory store, offline; R33's reads of `playbooks` and `playbook_versions` also on Postgres in CI.

Integration runs with Haiku (M3's through `srt`, [orchestrator](orchestrator.md) I11 to I20):

- **I1** Removed (M9's cleanup): no outbox.
- **I2** A client reconnects (M2's second acceptance line): a follower stopped during a job and started again gets a
  `state` with the job's state, then the live events; after the job,
  `GET /tasks/{id}` shows the timeline, the job with its result and cost, and the messages.
- **I3** Removed (Nov 15 2026).
- **I4** (O1) A follower killed: the binding `task.<id>.#` is gone from the API's queue within 15 seconds (the
  management API's bindings).

## Stops

- Anything that needs a token other than R24's (users, scopes or a token per client, D16), S3 beyond a task's inputs
  ([inputs](inputs.md)) and R26's reads of sessions, or a contract change beyond an added optional field.
- A check of R5 that refuses a job spec M1's integration runs used.
- (M9) Kubernetes rights beyond D29's (`create` and `get` of `playbookruns` and `runmessages`), a watch or a patch, or
  a row the API writes; (M10) any right on `playbooks` (D31).
