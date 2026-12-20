# API

- **Milestone:** M2; M3 (a task's playbook, the decisions). M4 adds a task's optional Linear
  issue ([linear](linear.md) D13, R40); the webhook is the Linear adapter's, not the API's ([linear](linear.md) D1). M5
  (the token, k8s). M7 (a job spec's limit, the queued jobs from Postgres). M8 (a job's lease and `factory.results` go
  at M8's cleanup, [contracts](contracts.md) D20). M9 (a task as a `PlaybookRun` and each reply, approval or cancel a
  `RunMessage`, which the API creates; the status stream from Postgres; the workers' broker account; a Kubernetes token
  of its own). M10 (a workspace's playbooks read from the record). M11 (no broker: the stream holds the status events
  alone, no `GET /queues`, no workers' broker account; [contracts](contracts.md) D33, D34). M12 (a task's repo checked
  against the record's workspaces, `GET /repos`).
- **Status:** its row in [README.md](README.md) ("The specs").
- **Code:** `src/shibui_runtime/factory/api/` (`python -m shibui_runtime.factory.api`), with its request and response
  models in `src/shibui_runtime/factory/api_models.py` (FastAPI serves them at `/openapi.json`; the Linear adapter reads
  the API's answers with them); from M9 its Kubernetes client in `api/` (R32), and its checks of R5 and R9 to R11's
  422s in `src/shibui_runtime/factory/checks.py`, which the orchestrator's run call runs too
  ([orchestrator](orchestrator.md) D46). The store: [store.md](store.md); the contracts: [contracts.md](contracts.md);
  its clients: [clients.md](clients.md).

## The task

The API is the clients' only way into the factory (DESIGN.md, principle 5). It checks what comes in and creates it as a
resource, serves the tasks and their timelines from Postgres, and streams each task's status events over server-sent
events (SSE). It runs on a k8s cluster, reachable on the tailnet ([k8s](k8s.md)), and asks every client for its
token. From M9 a new task is a `PlaybookRun` and each reply, approval or cancel a `RunMessage`, which the API creates
and the [operator](operator.md) brings to the orchestrator, the record's only writer; the API then only reads Postgres,
the status stream included (D24, D27). From M10 a workspace's playbooks are `Playbook` resources, which the orchestrator
checks and records; the API reads them from the record when a task names one (D31). From M11 it reaches no broker: a
job's live output is its worker's log, which the API doesn't read (D33). From M12 a workspace is a `Workspace`
resource, which the orchestrator checks and records; the API checks a task's repo against the record's workspaces and
lists their repos (D37).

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
- **D5** The API refuses a job spec above 1 MiB instead of storing its prompt in S3 (Christian, Nov 2 2026); the limit
  is 256 KiB since M7 (D22). Its "no S3 for the API" is replaced by [inputs](inputs.md) D3 for a task's inputs, which
  the API puts into S3 with the workers' identity, and by D21 for sessions, which it reads with the same identity.
- **D6** SSE: one queue per API instance, bound per task while the task has a follower; a stream opens with the task's
  state; no replay (proposed with this spec; Christian, Nov 2 2026). From M9 the binding carries the job events
  alone, and the status events come from the record (D27). From M11 there is no queue and no binding: a stream opens
  with the task's state, then sends its status events from the record (D33).
- **D7** The API refuses a template the factory can't run: a repo the worker doesn't know, a pool other than
  `default`, a time limit above 3 hours (a worker's deadline is 4.5, [operator](operator.md) D9), a job spec above
  its limit (D5, D22) (proposed with this spec; Christian, Nov 2 2026).
- **D8** Removed (M11, [contracts](contracts.md) D33): no broker connection, so none comes back; a client that
  reconnects gets a fresh `state` (R16).
- **D9** The API gets no `.env.docker`: it needs none of its secrets (proposed with this spec, for the orchestrator
  too; Christian, Nov 2 2026). The orchestrator reads one of them ([orchestrator](orchestrator.md) D19). Amended by
  [inputs](inputs.md) D3: the API takes the bucket and the workers' AWS credentials of the workers' Secret, and none of
  its other variables.
- **D10** Removed (Nov 15 2026).
- **D11** Replaced by D35 (Dec 18 2026).
- **D12** FastAPI's keep-alive comment is `: ping` (taken while implementing, by the implementing session, Nov 2
  2026). The API's queue for events, `factory.api.<8 random hex digits>`, went with the broker (M11,
  [contracts](contracts.md) D33).
- **D13** Removed (Nov 15 2026); the names on k8s are [k8s](k8s.md) D12's and R3's.
- **D14** (M3) A new task names a playbook ([playbooks](playbooks.md) D7), or gets the default, `question`; a playbook
  with `task_template` (M3's `job`) carries M2's job template (Christian, Nov 3 2026).
- **D15** (M3) An approval is refused while a job of the task is queued or running, as a reply is
  ([orchestrator](orchestrator.md) D15), and when the task's newest question names no job to approve: it would approve
  nothing (Christian, Nov 3 2026).
- **D16** (M5) A bearer token, one for all clients: the API is on the tailnet, and every pod of the
  cluster reaches it, a job's included, on a cluster that enforces no NetworkPolicy and whose configuration stays as
  it is ([k8s](k8s.md) D1 to D3). One token and no users: Christian is the one user, and `srt` and
  the Linear adapter send it, until M11 the TUI too (Christian, Nov 9 2026). The token is `docker/.env`'s, made as
  Postgres's password is (RUNTIME.md), and never `.env.docker`'s, which every job gets.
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
  stale stream costs its read of the record once a second until its connection fails (R18, R30).
- **D19** The four writes, `POST /tasks`, `/tasks/{id}/messages`, `/tasks/{id}/approvals` and `/tasks/{id}/cancel`,
  take an optional `request_id`, a UUID the client chooses, which becomes the new task's or message's own ID and the
  answer's `id`; a client that lost an answer sends the write again with the same ID and gets the first answer (R25).
  Without one the API makes the ID, as before; `srt` sends none. It isn't called `id`: until D35 a template ignored
  the fields it didn't know (D11), so a stray `id` in an old template would have pinned a task's ID. The primary keys of
  `tasks` and `messages` are its uniqueness constraint, so the store doesn't change (Christian, Nov 15 and 16 2026:
  the Linear adapter then sends a write whose answer it lost again, [linear](linear.md) D25).
- **D20** Removed (M11, [contracts](contracts.md) D33): the API has no client of RabbitMQ's management API.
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
- **D23** Removed (M11, D34): no `GET /queues`.
- **D24** (M9) A task is a `PlaybookRun`, and a reply, an approval or a cancel a `RunMessage` ([operator](operator.md)
  R23, R24), which the API creates in place of its rows (R27, R28); the orchestrator records them when the operator's
  call brings them ([orchestrator](orchestrator.md) D45), so the API writes no row ([store](store.md) R36). Its checks
  (R5, R9 to R11) stay, and are advisory: they read the record, which may not hold an input just created, and the
  orchestrator checks every input again, its verdict the one that counts ([orchestrator](orchestrator.md) D46). A task
  without a run, one made before the switch, takes no input: it gets a 409 (R28) (Christian, Dec 10 2026; from M9's
  cleanup, [contracts](contracts.md) D29, before which such a task took its input through the outbox). Why: a task
  made through the API and one made with `kubectl apply` take one path, the orchestrator is the record's only writer,
  and the checks still answer `srt` and the Linear adapter at once. It replaces D4's outbox and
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
  Linear adapter, which links the task at the 201 ([linear](linear.md) D31), shows the refusal from the task's 404
  (R29), and `srt` R30's close.
- **D27** (M9) The status stream comes from Postgres: the API sends a followed task's rows of `status_events`
  ([store](store.md) R34), which the orchestrator writes in the transaction of the change each reports
  ([orchestrator](orchestrator.md) D47), read at least once a second; until M11 the job events came from RabbitMQ
  beside them (D33) (Christian, Dec 10 2026). It replaces D6's binding of `task.<id>.#` for
  the status events. Why: the orchestrator has no broker connection ([orchestrator](orchestrator.md) D49); the events,
  their `seq` and every client stay as they are, and a stream can't miss a status event between its `state` and the rows
  after it. A watch on the runs was not taken: one status write can stand for several changes, so it can't give each
  event its `seq`.
- **D28** Removed (M11, [contracts](contracts.md) D33): no broker, so no workers' broker account.
- **D29** (M9) The API reaches the Kubernetes API with httpx and the token of its own ServiceAccount, `factory-api`
  ([k8s](k8s.md) D43), read from its file for each call, since the kubelet rotates it; its Role allows
  `create` and `get` on `playbookruns` and `runmessages` and nothing else ([k8s](k8s.md) R2) (Christian, Dec 9 and 10
  2026). Why: the API creates the resources and reads one by name (R25, R28 to R30), and needs neither a watch nor a
  patch, since a cancel is a message; it must never hold the workers' ServiceAccount or an admin token. D16's bearer
  token stays the clients' way into the API.
- **D30** Removed (M9's cleanup, [contracts](contracts.md) D29): `FACTORY_API_RUNS` and the chart's `api.runs`
  ([k8s](k8s.md) D46) went; every new task is a run (R27), and a value still set is ignored (R1).
- **D31** (M10) A task's playbook comes from the record: for each task, the API reads the current version of the name
  it gives from Postgres ([store](store.md) R38), which the orchestrator writes once it has checked the `Playbook`
  ([orchestrator](orchestrator.md) D51, R59), and takes from it only whether it has `task_template`, read from its
  `playbook.md`'s front matter (R33). Every name comes from the record alone, a built-in playbook's as a workspace's
  ([contracts](contracts.md) D32, [orchestrator](orchestrator.md) D55) (Christian, Dec 15 2026; the front matter
  alone, the record first and nothing kept between tasks: Christian, Dec 18 2026; until the image's playbooks went, on
  Dec 18 2026, a built-in's name took the image's copy, loaded at the start, when the record had no current version of
  it whose front matter could be read). Why: a new or changed playbook reaches the API with no ConfigMap and no
  restart, and a broken one in the record can't stop the API's start, which reads none of them; the API's check needs
  only whether a playbook exists and has `task_template`, so a version this image's loader refuses no longer turns
  away a task the orchestrator would take or wait for; the checks stay advisory (D24), and the orchestrator's at the
  run call decides ([orchestrator](orchestrator.md) R48).
- **D32** Replaced by D36 (Dec 18 2026).
- **D33** (M11) The event stream holds the task's `state` and its status events from the record alone (R15, R30): a
  job's live output is its worker's log lines ([worker](worker.md) D52), which the API doesn't read, and for which it
  gets no Kubernetes right. The API reaches no broker: its start, `/health` and its streams depend on Postgres alone
  (R2, R3), and it makes no workers' broker account ([contracts](contracts.md) D33) (Christian, Dec 17 2026). Why:
  since M9's cleanup the broker carried only the live output, best effort, while the API's start depended on it; and
  streaming a pod's log would take a new right, parsing the worker's lines, and a fallback to S3 once the pod is gone.
  It replaces D6's queue and binding, D8, D12's queue, D20, D27's job events, D28, R17, R19 and R31.
- **D34** (M11) `GET /queues` goes, and `srt queues` with it ([clients](clients.md) R2) (Christian, Dec 17 2026). Why:
  without the broker it would hold one count, `jobs.default`, the jobs recorded `queued`, named after a queue gone
  since M7 (D23); the waiting jobs are `FactoryJob`s, which `kubectl get fj` shows. It replaces D23 and R14.
- **D35** A new task's field that nobody knows gets a 422 that names it: at the top of `POST /tasks`, whatever the
  playbook, from the request's model (R4); inside a job template's `tools` and `limits`, named with its path (for
  example `tools.disallowed`), from R5's check against the contracts' `ToolPolicy` and `Limits`; `result_schema`, a
  JSON Schema, isn't checked for unknown keys. A run's `template` is refused the same way
  ([orchestrator](orchestrator.md) R48). A task's stored template is read as before, its unknown fields ignored as the
  contracts' models ignore them ([contracts](contracts.md) R9), so a template stored before this never fails a reply
  (R9) or a job's render (Christian, Dec 18 2026). It replaces D11: a job spec of M1, which carries a `session`, no
  longer serves as a template. Why: a misspelt field was dropped without a word, so `"tools": {"disallowed": ["Bash"],
  "credential": false}` got a 201, and its job ran with no deny list and with the forge tokens.
- **D36** A task that names no playbook, none or an empty name, gets `question`, which no setting changes:
  `FACTORY_DEFAULT_PLAYBOOK` goes, and a value still set is ignored (R1, R4). The API's start reads no playbook (R2),
  and every name is looked up in the record (R33), `question` too, so on a fresh install the API refuses tasks (422)
  until the operator has delivered the chart's `Playbook`s, usually within seconds of its start (measured on x500 at
  the deploy of the chart 0.9.0: the three `Playbook`s were `Ready` 23 seconds after the new orchestrator's start)
  (Christian, Dec 18 2026). It replaces D32, which checked the setting at the start against the image's playbooks.
  Why: the chart never set it, and with the image holding no playbooks the start could no longer check it.
- **D37** (M12) A task's repo comes from the record: for each check of a repo (R5), the API reads the current version
  of every workspace from Postgres ([store](store.md) R43), which the orchestrator writes once it has checked the
  `Workspace` ([orchestrator](orchestrator.md) D56, R66), and takes from each only the names of its targets, the keys
  of its spec's `repos` (R34); and `GET /repos` lists those targets with their workspaces (R35), which the Linear
  adapter asks for its repos ([linear](linear.md) D33). Until M12's cleanup the repos of the mounted `repos.toml`
  count too, as the orchestrator's fallback ([orchestrator](orchestrator.md) D60). The API reads no `Workspace`
  resource and gets no right on them ([k8s](k8s.md) D52), and nothing is kept between requests (Christian, Dec 20
  2026). Why: a new or changed workspace reaches the API with no ConfigMap and no restart, as a playbook does (D31); the
  check stays advisory (D24), and the orchestrator's at the run call decides ([orchestrator](orchestrator.md) R48,
  R70); and the Linear adapter gets the list the factory uses without a Kubernetes token in the one pod the internet
  reaches.

## Requirements

### Start

- **R1** `python -m shibui_runtime.factory.api`, configured by `DATABASE_URL`, `FACTORY_API_PORT` (default 8000)
  and, from M5, `FACTORY_API_TOKEN` (R24); for a task's inputs and the sessions (R26), `FACTORY_S3_BUCKET`,
  `AWS_REGION` and the AWS credentials ([inputs](inputs.md) R2). It listens on all interfaces of its container; from
  outside the cluster only the tailnet's Ingress reaches it ([k8s](k8s.md) R7, R8). From M9 also its pod's
  ServiceAccount token, CA and namespace, read as R32 says; `FACTORY_API_RUNS`, which an older chart set, isn't read,
  and any value of it is ignored ([contracts](contracts.md) D29). (M11) `AMQP_URL`, `RABBITMQ_MANAGEMENT_URL` and
  `FACTORY_WORKER_AMQP_URL` aren't read either, and a value still set is ignored (D33); nor, from Dec 18 2026, are
  `FACTORY_PLAYBOOKS_DIR` and `FACTORY_DEFAULT_PLAYBOOK`, which an older API read (D36).
- **R2** At start: the store's migrations ([store](store.md) R4); then it serves. A failure exits non-zero. It reads
  no playbook, of a folder or of the record (D31, D36), so none stops it; M3's load of the built-in playbooks before it
  served, and M10's check of `FACTORY_DEFAULT_PLAYBOOK` against them, went with the image's playbooks on Dec 18 2026.
  (M11) No broker: it declares nothing, makes no account and has no queue of its own (D33). (M12) It reads no
  workspace of the record at its start (D37); until M12's cleanup it still stops at a start without the mounted
  `repos.toml`, with [worker](worker.md) D29's line.
- **R3** `GET /health`: 200 when Postgres answers; 503, naming `postgres`, otherwise. (M11) No broker to check (D33).

### Tasks

- **R4** (M3) `POST /tasks` takes `playbook` (D14; default `question`, also for an empty name, D36) and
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
  R4). Any other field is refused by the request's model, with FastAPI's 422 naming it, before R25's lookup: nothing
  is uploaded or created (D35). (M9) The task is a `PlaybookRun` (R27).
- **R5** The checks of D7, each a 422 with its reason: the playbook is, from M10, one the record holds with a current
  version (R33; the reason names them; until Dec 18 2026 a built-in one too, D36); the repo is, from M12, a target of a
  workspace the record holds with a current version, or until M12's cleanup a repo of the mounted `repos.toml` (R34;
  the reason names them). For a playbook with `task_template`: `tools` and `limits` hold no field that `ToolPolicy`
  and `Limits` don't know, the reason naming each such field with its path (D35); the pool is `default`, the only one;
  `limits.timeout_s` is at most 10,800; a `ClaudeJob` rendered from the template validates, and its JSON is at most
  256 KiB (D22). For the other playbooks: the prompt is at most 64 KiB of UTF-8. M4: a `linear_issue` matches
  `^[A-Z][A-Z0-9]*-[0-9]+$`; any other string, the empty string included, is refused (absent or `null` means none). It
  isn't checked against `FACTORY_LINEAR_KEYS`, which are the orchestrator's. (M9) The checks are advisory for a run
  (D24): the orchestrator checks it again ([orchestrator](orchestrator.md) D46, R48).
- **R6** Removed (M9's cleanup, [contracts](contracts.md) D29): `POST /tasks` creates a `PlaybookRun` (R27) and writes
  no row.
- **R7** `GET /tasks`: the newest first, filtered by `state` (repeatable) and `id_prefix`, at most `limit` (default 50,
  at most 500). Each task with its ID, repo, ref, state, phase, question, cost, `status_seq` (the `seq` its next status
  event takes), creation and last change. M3: and its playbook. M4: and its `linear_issue`, `null` without one
  ([linear](linear.md) R40). It reads the tasks alone, none of their jobs (R8).
- **R8** `GET /tasks/{id}`, the task's timeline: R7's fields (M4: `linear_issue` among them) and its template; its jobs
  in order, each with its state, attempt, the session its spec writes to and the session it reported (a job that failed
  in its setup reports none), the job it resumes, worker, times, result, failure, cost, turns, duration and warnings;
  its messages in order, each with the job it started and whether it was refused
  ([orchestrator](orchestrator.md) R6a), and its inputs ([inputs](inputs.md) R7). M3: also the task's playbook and spec;
  each job's template and `params`; each message's `taken_at` and `approves_job_id`; and the decisions in order, each
  with its trigger, call, action, template, reason, verdict, the job or question it led to, model, cost, duration and
  time, without its input and output (R23). An unknown task: 404. The task and its timeline are read in one read-only
  transaction, one snapshot ([store](store.md) R27), here and for R15's `state`. Accepted (Christian, Dec 9 2026), as
  [store](store.md) R30 recorded the same window for 0009: until the same rollout replaces it, a `linear` pod of the
  image before M8's cleanup, whose job model requires `lease_until`, `last_heartbeat_at` and `heartbeat_s`, can't read
  a new `api` pod's timeline, which no longer carries them ([store](store.md) R33): its reads of a timeline fail for
  now, and its prompts wait for its next sweep ([linear](linear.md) R8, R10). Accepted the same way (Christian, Dec 18
  2026): R7's tasks and this timeline no longer carry the task's latest job, which no client read, with no field kept
  in its place; until the same rollout replaces it, a `linear` pod of the image before, whose `TaskSummary` and
  `TaskDetail` require it, can't read a new `api` pod's task list or timeline: its reads fail for now and are tried
  again ([linear](linear.md) R8). Accepted the same way (Christian, Dec 18 2026): a job of this timeline no longer
  carries its artifact keys, which no client read ([contracts](contracts.md) D19); until the same rollout replaces
  it, a `linear` pod of the image before, whose `JobView` requires them, can't read a new `api` pod's timeline: its
  reads fail for now and are tried again ([linear](linear.md) R8). Accepted the same way (Christian, Dec 18 2026): a
  job of this timeline no longer carries `published_at` and `second_worker`, which no client read ([store](store.md)
  R7); until the same rollout replaces it, a `linear` pod of the image before, whose `JobView` requires them, can't
  read a new `api` pod's timeline: its reads fail for now and are tried again ([linear](linear.md) R8), while a new
  `linear` pod reads an old `api` pod's timeline, since `JobView` ignores a field it doesn't know. (M9) A task
  Postgres doesn't hold yet: R29.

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

- **R14** Removed (M11, D34): no `GET /queues`.

### Events

- **R15** `GET /tasks/{id}/events`, `text/event-stream`; 404 for an unknown task. First `event: state` with the task as
  R8 gives it, then the task's status events from the record, from the state's `status_seq` on (R30), each as `event:
  <the event's kind>`, `data: <the event's JSON>`, unchanged; so none falls between the state and the rows after it,
  and none is in the state already. (M11) No job events and no binding: the stream holds the state and the status
  events alone (D33).
- **R16** No replay (contracts R17): the stream sends no `id:` and ignores `Last-Event-ID`. A client that reconnects
  gets a new `state` and the status events from its `status_seq` on (R30).
- **R17** Removed (M11, D33): only the status events from the record are left, read once a second, so a stream has no
  buffer and no `overflow`.
- **R18** A comment line every 15 seconds keeps an idle stream open. A client that disconnects is noticed by the next
  one at the latest, and its stream ends. M5: a client whose host vanishes without closing its connection isn't
  noticed by the next comment, and the stream stays until its connection fails (D18, [k8s](k8s.md) O2).
- **R19** Removed (M11, D33): no broker connection to lose; a client that reconnects gets a new `state` (R16).
- **R20** Each status event is validated against the contracts' `Event` before it is sent; an invalid row is dropped
  and logged, and the stream goes on with the next (contracts R8). A stream ends only at R30's close for a run refused
  or gone, when the client closes it or its connection fails (R18), or at a stop of the API (SIGTERM), which cuts the
  open streams after 3 seconds so that it exits within the pod's 10-second grace period ([k8s](k8s.md) R2); uvicorn's
  graceful shutdown would wait for every stream.

### Deployment

- **R21** The Deployment `api` ([k8s](k8s.md) R3, D28): the runtime image with the entrypoint `python3 -m
  shibui_runtime.factory.api`, the port 8000, `DATABASE_URL` with Postgres's password ([store](store.md) R23) and
  `FACTORY_API_TOKEN` (R24), the password and the token from the Secret `factory-env` ([k8s](k8s.md) R10), ready once
  its port listens ([k8s](k8s.md) D24). No `.env.docker` (D9); the variables [inputs](inputs.md) R2 takes by key from
  `factory-env-docker`, and `AWS_REGION`, for a task's inputs and the sessions (R26). (M9) Its
  pod runs as the ServiceAccount `factory-api` and mounts its token ([k8s](k8s.md) D43, R2).
- **R22** Removed (Nov 15 2026); the ports and the names are [k8s](k8s.md) R3's and R8's.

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
  with the ID. For a task Postgres holds, a run the `get` doesn't find (deleted by the operator 7 days after the task's
  end, [operator](operator.md) D36, or by hand) or one whose uid isn't the task's `run_uid` (a run applied again under
  its name, which [orchestrator](orchestrator.md) R49 refuses): 409, "the run of task `<id>` is gone, so it takes no
  more input: start a new task". A task Postgres doesn't hold whose run R28's `get` finds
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
- **R30** (M9, D27) The status stream: after the `state`, a stream gets each of its task's rows of `status_events`
  ([store](store.md) R34) whose `seq` is at least that `state`'s `status_seq`, in `seq` order and each once, as R15
  sends an event (`event: <the event's kind>`, `data: <the event's JSON>`); the API reads the rows of every task with
  an open stream at least once a second. While the followed task isn't in Postgres, the API also gets its run once a
  second, with its read of the rows, when the read of the rows succeeds, and closes the stream once the run is
  `Refused` ([operator](operator.md) R29) or gone, so that a client that opens it again gets R29's 404 (`srt submit
  --follow` then ends with 1, [clients](clients.md) R4). A read that fails is logged and tried again a second later,
  and the streams stay open. (M11) No job events beside the rows, and no binding (D33).
- **R31** Removed (M11, [contracts](contracts.md) D33): the API makes no workers' broker account.
- **R32** (M9, D29) The Kubernetes client: httpx to the API server that k8s's `KUBERNETES_SERVICE_HOST` and
  `KUBERNETES_SERVICE_PORT` name ([k8s](k8s.md) R3), with the pod's ServiceAccount token, read from
  `/var/run/secrets/kubernetes.io/serviceaccount/token` for each call, and the cluster's CA and the namespace from the
  same directory; each call times out after 30 seconds. It makes only R25's and R27 to R30's calls: `create` and `get`
  of `playbookruns` and `runmessages` in that namespace. A missing token file fails the call (R27 to R29's 503), not the
  start. Neither the token nor the header is logged. The code that talks to Kubernetes is one module behind a small
  protocol, so that the tests use a fake (A12).

### M10: a workspace's playbooks

- **R33** (M10, D31) For `POST /tasks`, R5's check of the playbook the task names, or of the default one (R4), reads
  in one read-only transaction ([store](store.md) R27) that name's row of `playbooks` ([store](store.md) R38) and, with
  a current version, that version's files in `playbook_versions` ([store](store.md) R37), for every task and every
  name, a built-in's too; nothing is kept between tasks (Christian, Dec 18 2026). A current version's `playbook.md`
  front matter alone decides whether the task carries a job template: its `task_template`, false when absent; no other
  field is looked at, so a version the playbooks' loader refuses for another reason (a missing `first`, an unknown
  field, a file it doesn't take) is taken, and the orchestrator's check at the run call decides
  ([orchestrator](orchestrator.md) D46, R48). The front matter can't be read when the files hold no `playbook.md`,
  when the playbooks' loader refuses its front matter as such (no first line `---`, no closing one, YAML that doesn't
  parse, YAML that isn't a mapping, [playbooks](playbooks.md) R2), or when its `task_template` isn't a YAML boolean
  (`null` included); then the task gets R5's 422 naming the playbook, its version and the problem. A name without a
  current version (never recorded, or deleted, [orchestrator](orchestrator.md) R61) gets R5's 422,
  `no playbook '<name>': recorded: <names>`, whose reason names the names `playbooks` holds with a current version, or
  `none`, which the same transaction reads for this 422 alone (Christian, Dec 16 and 18 2026). Both hold for every
  name, `question` and the other built-in playbooks' too, which until Dec 18 2026 took the image's copy instead
  (D36). A name that doesn't match [playbooks](playbooks.md) R1's pattern
  (`contracts.NAME_PATTERN`, as [orchestrator](orchestrator.md) R58 checks it) has no row, since R58 records none, so
  its row isn't read: it is a name without a current version (Christian, Dec 16 2026). The read writes nothing; a
  database failure is answered 500, as R25's read.

### M12: a workspace's repos

- **R34** (M12, D37) R5's check of a task's repo, for `POST /tasks` and for a reply's job template (R9, a task whose
  playbook has `task_template`), reads in one read-only transaction ([store](store.md) R27) every row of `workspaces`
  with a current version ([store](store.md) R43) and that version's spec in `workspace_versions` ([store](store.md)
  R42), and takes the keys of each spec's `repos`, its targets, for every check; nothing is kept between requests. The
  repo is known when it is one of them, or until M12's cleanup one of the mounted `repos.toml`'s repos (`REPO_URLS`,
  [worker](worker.md) D29). Otherwise R5's 422, `no workspace has the repo '<name>': recorded: <names>`, whose reason
  names those targets, until M12's cleanup with the file's repos, each once and sorted, or `none`. A repo the record
  holds that the orchestrator doesn't hold for now (one whose workspace a new image's check refuses,
  [orchestrator](orchestrator.md) R69) is known here, and the orchestrator decides at the run call
  ([orchestrator](orchestrator.md) R48, R70). The read writes nothing; a database failure is answered 500, as R33's
  read.
- **R35** (M12, D37) `GET /repos`: 200 with `{"repos": [{"name": <the repo>, "workspace": <its workspace>}, …]}`, one
  entry per target of a workspace the record holds with a current version, read as R34 reads them, with that
  workspace's name; until M12's cleanup also one per repo of the mounted `repos.toml` that no such workspace has, with
  `workspace` null ([orchestrator](orchestrator.md) D60); sorted by name. An empty record gives `{"repos": []}`. The
  token as for every route (R24); a database failure is answered 500. Its model is in `api_models.py`, which the
  Linear adapter reads it with ([linear](linear.md) R49).

## Not in scope

- Users, scopes or a token per client (D16); the webhook, which is the [Linear adapter](linear.md)'s; a web UI.
- S3 beyond a task's inputs ([inputs](inputs.md)) and R26's reads of sessions, and a prompt in S3 (D5); deleting
  tasks.
- (M9) A timeline that shows messages not yet recorded, and `GET /tasks` listing tasks not yet recorded (D26); a watch
  on the resources (D27); a task's run made again from the record for a task whose run is gone (R28's 409).
- (M10) Reading a `Playbook` resource, or any Kubernetes right on `playbooks` ([k8s](k8s.md) D47): the API reads the
  record (D31); a playbook read at the start (D36).
- (M11) A job's live output: it is its worker's log ([worker](worker.md) D52), which the API doesn't read (D33).
- (M12) Reading a `Workspace` resource, or any Kubernetes right on `workspaces` ([k8s](k8s.md) D52): the API reads the
  record (D37); a workspace read at the start; an `srt` command for `GET /repos`.

## Open checks

- **O1** Answered: see R18 and D18.

## Acceptance

Offline, in CI, with the in-memory store `MemoryStore` (`shibui_runtime.factory.store`); the requests through httpx's
ASGI transport, the event streams through
uvicorn on `127.0.0.1:0` in the test's process, since httpx's ASGI transport returns a response only after the app has
finished (httpx 0.28.1), and a stream doesn't finish while it is followed (R20); and a few scenarios of A1, A2, A7 and
A10 (R8's timeline and R23's decisions read, R25's lookup of a message the record holds and of a task, R12's 404 and
R28's 409, one request after another) also over a `PgStore` on Postgres in CI, as
[store](store.md) I2:

- **A1** `tests/test_factory_api.py`: R4, R5, R27 and D35, offline; R25's lookup of a task also on Postgres in CI.
- **A2** `tests/test_factory_api.py`: R9 to R12 and R28, offline; R12's 404 and R28's 409 also on Postgres in CI.
- **A3** Removed (M9's cleanup): R13 went.
- **A4** `tests/test_factory_api.py`: R15, R16, R18, R20 and D33, offline.
- **A5** `tests/test_factory_api.py`: R3 and D34, offline.
- **A6** Removed (Nov 15 2026).
- **A7** `tests/test_factory_api.py`: R4, R5, R8, R10 and R23, offline; R8 and R23 also on Postgres in CI.
- **A8** `tests/test_factory_api.py`: R4, R5, R7, R8 and [linear](linear.md) R40, offline.
- **A9** `tests/test_factory_api.py`, `tests/test_factory_k8s.py`: R24, D16, D17 and [k8s](k8s.md) A6, offline.
- **A10** `tests/test_factory_api.py`: R5, R12, R25 and D19, offline and on Postgres in CI.
- **A11** `tests/test_factory_api_sessions.py`, `tests/test_factory_api.py`: R26 and D21, R24 on R26's routes included,
  offline.
- **A12** (M9) `tests/test_factory_api.py`: R1, R2, R4, R5, R7 to R12, R15, R20, R25, R27 to R30 and R32, D24 to D27
  and D29, and from M9's cleanup R28's 409 and `FACTORY_API_RUNS` ignored, from M11 the broker's variables ignored
  (R1), with a fake of the Kubernetes client, offline; R30's read of `status_events` also on Postgres in CI.
- **A13** (M10) `tests/test_factory_api.py`: R2's and R5's M10 parts, R33, D31 and D36, with the record's playbooks in
  the in-memory store, offline; R33's reads of `playbooks` and `playbook_versions` also on Postgres in CI.
- **A14** (M12) `tests/test_factory_api.py`: R2's and R5's M12 parts, R34, R35 and D37, with the record's workspaces in
  the in-memory store, and until M12's cleanup the fixture's `repos.toml` beside them, offline; R34's and R35's reads
  of `workspaces` and `workspace_versions` also on Postgres in CI.

Integration runs with Haiku (M3's through `srt`, [orchestrator](orchestrator.md) I11 to I20):

- **I1** Removed (M9's cleanup): no outbox.
- **I2** A client reconnects (M2's second acceptance line): a follower stopped during a job and started again gets a
  `state` with the job's state, then the task's status events; after the job,
  `GET /tasks/{id}` shows the timeline, the job with its result and cost, and the messages.
- **I3** Removed (Nov 15 2026).
- **I4** Removed (M11, D33): no binding.
- **I5** (M11) On a deployment after M11's step 3 ([contracts](contracts.md) D34), with RabbitMQ still up: `srt follow`
  of a running task shows its `state` and its status events, nothing of its job's live output, and ends at the task's
  end; `GET /health` answers 200 with nothing down.

## Stops

- Anything that needs a token other than R24's (users, scopes or a token per client, D16), S3 beyond a task's inputs
  ([inputs](inputs.md)) and R26's reads of sessions, or a contract change beyond an added optional field.
- A check of R5 that refuses a job spec M1's integration runs used, but for its `session`, a field a template doesn't
  take (D35).
- (M9) Kubernetes rights beyond D29's (`create` and `get` of `playbookruns` and `runmessages`), a watch or a patch, or
  a row the API writes; (M10) any right on `playbooks` (D31); (M11) any right on a pod's log, or a broker connection
  (D33); (M12) any right on `workspaces` (D37).
