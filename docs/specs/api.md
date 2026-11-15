# API

- **Milestone:** M2, Linear GAM-213; M3 (a task's playbook, the decisions), GAM-214. M4 adds a task's optional Linear
  issue ([linear](linear.md) D13, R40); the webhook is the Linear adapter's, not the API's ([linear](linear.md) D1). M5
  (the token, k8s), GAM-206.
- **Status:** its row in [README.md](README.md) ("The specs"); what was built when is in [HISTORY.md](../HISTORY.md).
- **Code:** `src/shibui_runtime/factory/api/` (`python -m shibui_runtime.factory.api`), with its request and response
  models in code (FastAPI serves them at `/openapi.json`), and the RabbitMQ management API client it shares with the
  [starter](starter.md), `src/shibui_runtime/factory/management.py`. The store: [store.md](store.md); the contracts:
  [contracts.md](contracts.md); its clients: [clients.md](clients.md).

## The task

The API is the clients' only way into the factory (DESIGN.md, principle 5). It stores what comes in, publishes the
command for it, serves the tasks and their timelines from Postgres, and streams each task's events over server-sent
events (SSE). It runs in Compose on the workstation, reachable from that host only, and from M5 on x500's k8s cluster,
reachable on the tailnet ([k8s](k8s.md)); on both it asks every client for its token.

## Decisions

- **D1** FastAPI (DESIGN.md), a release with its built-in SSE (`fastapi.sse.EventSourceResponse`), served by uvicorn;
  asyncpg
  ([store](store.md) D1); httpx in the tests (proposed with this spec; Christian, Nov 2 2026).
- **D2** The API is reached on `127.0.0.1:8000` on the host, without authentication: whatever can reach localhost there
  can read `.env.docker` too, and a job's container is on another network and doesn't reach it ([worker](worker.md)
  D25). Every host port of the Compose file is published on 127.0.0.1 only, so RabbitMQ and Postgres aren't reachable
  from the LAN either. The `linear` service reaches it on Compose's default network, and M4's Funnel route ends at that
  service, not here ([linear](linear.md) D1). A token comes when the API leaves the host (M5's x500); until then it
  stays off tp2's tailnet, whose other devices are servers (Christian, Nov 2 2026). M5: D16 adds the token, on Compose
  too.
- **D3** A new task carries a job template: the fields of a `ClaudeJob` a client chooses (repo, ref, prompt, result
  schema, tools, model, effort, limits, pool), without the IDs, the attempt and the session. The orchestrator renders
  the job from it (Christian, Nov 2 2026). From M3 only a task whose playbook has `task_template` carries one (D14).
- **D4** The API's commands go through the outbox ([store](store.md) D3, D4) and are published with confirms until the
  broker has them. A command can go out twice; the orchestrator's contracts R10 makes it take effect once (proposed
  with this spec; Christian, Nov 2 2026).
- **D5** No S3 for the API: `srt session pull` uses the host's AWS profile ([clients](clients.md) D2), and the API
  refuses a job spec above 1 MiB instead of storing its prompt in S3 (`prompt_key`). The API's AWS identity comes when
  clients leave the host (Christian, Nov 2 2026).
- **D6** SSE: one queue per API instance, bound per task while the task has a follower; a stream opens with the task's
  state; no replay (proposed with this spec; Christian, Nov 2 2026).
- **D7** The API refuses a template the factory can't run: a repo the worker doesn't know, a pool other than
  `default`, a time limit above 3 hours (the starter's deadline is 4.5, [starter](starter.md) D2), a job spec above
  1 MiB (proposed with this spec; Christian, Nov 2 2026).
- **D8** When the API's broker connection comes back, every open stream gets a fresh `state`, since events were missed
  meanwhile (proposed with this spec; Christian, Nov 2 2026).
- **D9** The API gets no `.env.docker`: it needs none of its secrets (proposed with this spec, for the orchestrator
  too; Christian, Nov 2 2026). The orchestrator reads two of them ([orchestrator](orchestrator.md) D19).
- **D10** rabbitscout's host port moves from 3000 to 3001: another project's container holds 3000 on tp2, and a full
  `docker compose up` failed on it (Christian, Nov 2 2026).
- **D11** A template ignores the fields it doesn't know, as the contracts' models do (contracts R9), so a job spec of
  M1, which carries a `session`, serves as a template (orchestrator I1 submits M1's I1 job) (taken while implementing,
  by the implementing session, Nov 2 2026).
- **D12** The API's queue for events is named `factory.api.<8 random hex digits>`, so the management API shows whose it
  is (I4); FastAPI's keep-alive comment is `: ping` (taken while implementing, by the implementing session, Nov 2
  2026).
- **D13** The Compose file names its project `factory`, each container but the workers' `factory-<service>`, and its
  volumes by fixed names, as gamble2sql's compose file does, so the names come from the file, not from its directory,
  `docker`, which any compose file in a `docker/` directory shares. RabbitMQ gets a fixed hostname, so a recreated
  container finds its queues (its data lives under its node's name, `rabbit@<hostname>`), and a named volume, so they
  outlast a `down` too (Christian, Nov 2 2026, after M2's runs).
- **D14** (M3) A new task names a playbook ([playbooks](playbooks.md) D7), or gets the default, `question`; a playbook
  with `task_template` (M3's `job`) carries M2's job template (Christian, Nov 3 2026).
- **D15** (M3) An approval is refused while a job of the task is queued or running, as a reply is
  ([orchestrator](orchestrator.md) D15), and when the task's newest question names no job to approve: it would approve
  nothing (Christian, Nov 3 2026; the second from !70's review).
- **D16** (M5) A bearer token, one for all clients, on Compose and on k8s alike: on x500 the API is on the tailnet, and
  every pod of the cluster reaches it, a job's included, since the cluster enforces no NetworkPolicy and its
  configuration stays as it is ([k8s](k8s.md) D1 to D3). One token and no users: Christian is the one user, and `srt`,
  the TUI and the Linear adapter send it (Christian, Nov 9 2026). The token is `docker/.env`'s, made as the broker's
  password is (RUNTIME.md), and never `.env.docker`'s, which every job gets.
- **D17** (M5) R24's header is read as HTTP reads credentials, `auth-scheme 1*SP token68` (RFC 9110 11.4, which
  replaced RFC 7235 with the same grammar). First the spaces and tabs at the start and the end of the field's value are
  left out, since they aren't part of it (RFC 9110 5.5; uvicorn strips them already, an ASGI transport may not). What
  is left passes only when it is `Bearer` in any case (RFC 9110 11.1), one or more spaces, and the token, exactly.
  Anything else gets 401, as a header without the token does: a tab between `Bearer` and the token (alone or with
  spaces), `Bearer` with nothing after it, `Bearer` with the token right after it, white space inside the token, or
  another token (taken while implementing, by the session that fixed !104's review, Nov 10 2026: a split at the first
  space alone refused `Bearer  <the token>`). So does a header with another white-space character at either end, a
  vertical tab or a form feed: RFC 9110 5.5's optional white space is spaces and tabs only, so that character stays
  part of the value. Only the request's first `Authorization` header is read, since a sender sends the field once
  (RFC 9110 5.3: it isn't a list); a later one is not looked at (Christian, Nov 10 2026, after !104).
- **D18** (M5; proposed Nov 11 2026 with the MR that marks M5 built; Christian, Nov 13 2026) No send timeout and no TCP
  keepalive on the streams. On k8s the API's peer is the operator's proxy, which kept its connection while the client's
  host was off the tailnet, and the same stream resumed with every event ([k8s](k8s.md) O2): a keepalive would reach
  only the proxy, and a send timeout would fire only once the proxy's and the kernels' buffers are full (not tested). A
  stale stream costs its buffer and its task's binding until its connection fails (R18).

## Requirements

### Start

- **R1** `python -m shibui_runtime.factory.api`, configured by `DATABASE_URL`, `AMQP_URL`, `RABBITMQ_MANAGEMENT_URL`
  (with its credentials, in Compose `admin` and the password of [contracts](contracts.md) R5a), `FACTORY_API_PORT`
  (default 8000) and, from M5, `FACTORY_API_TOKEN` (R24). It
  listens on all interfaces of its container; Compose publishes the port on 127.0.0.1 only (D2, R21).
- **R2** At start: the store's migrations ([store](store.md) R4); then the broker: it declares `factory.commands`,
  `factory.events` and the dead letters (contracts R3), and its own queue for events (exclusive, auto-delete, no
  bindings yet); then it serves. A failure exits non-zero. M3: before the broker, the playbooks from
  `FACTORY_PLAYBOOKS_DIR` ([playbooks](playbooks.md) R5); a playbook that fails its checks, or a
  `FACTORY_DEFAULT_PLAYBOOK` that names none of them, exits non-zero.
- **R3** `GET /health`: 200 when Postgres and the broker answer; 503, naming which doesn't, otherwise.

### Tasks

- **R4** (M3) `POST /tasks` takes `playbook` (D14; default `FACTORY_DEFAULT_PLAYBOOK`, `question` unless set) and
  `source` (`tui`, `web`, `linear` or `api`, the contracts' values; default `api`; `linear` from M4, [linear](linear.md)
  R40). M4: an optional `linear_issue`, for every playbook, `job` included ([linear](linear.md) D13, R40): the task's
  Linear issue, stored on the task and never changed afterwards ([store](store.md) R21), and not a field of a job
  template. For a playbook with `task_template` ([playbooks](playbooks.md) R2), the rest is a template (D3): `repo`,
  `ref` (default `master`), `prompt`, `result_schema`, `tools`, `model`, `effort`, `limits`, `pool` (default
  `default`); each field means what it means in `ClaudeJob`, and the contracts' models validate it (`ToolPolicy`,
  `Limits`). For any other playbook, the rest is `repo`, `ref` (default `master`) and `prompt`; a template's field is
  refused (422), since the playbook's templates declare them.
- **R5** The checks of D7, each a 422 with its reason: the playbook is one the API loaded (R2; the reason names them);
  the repo is in the worker's map (`REPO_URLS`, worker R9). For a playbook with `task_template`: the pool is `default`,
  the only one before M6; `limits.timeout_s` is at most 10,800; a `ClaudeJob` rendered from the template validates, and
  its JSON is at most 1 MiB. For the other playbooks: the prompt is at most 64 KiB of UTF-8. M4: a `linear_issue`
  matches `^[A-Z][A-Z0-9]*-[0-9]+$`; any other string, the empty string included, is refused (absent or `null` means
  none). It isn't checked against `FACTORY_LINEAR_KEYS`, which are the orchestrator's.
- **R6** In one transaction ([store](store.md) R13): the task, in state `running`, with its playbook and, for a playbook
  with `task_template`, its template; its first message (`prompt`, the prompt's text); a `TaskCreated` in the outbox.
  The answer: 201 with the task's ID.
- **R7** `GET /tasks`: the newest first, filtered by `state` (repeatable) and `id_prefix`, at most `limit` (default 50,
  at most 500). Each task with its ID, repo, ref, state, phase, question, cost, `status_seq` (the `seq` its next status
  event takes), creation and last change, and its latest job's ID, state and attempt. M3: and its playbook. M4: and its
  `linear_issue`, `null` without one ([linear](linear.md) R40).
- **R8** `GET /tasks/{id}`, the task's timeline: R7's fields (M4: `linear_issue` among them) and its template; its
  jobs in order, each with its state, attempt, the session its spec writes to and the session it reported (a job that
  failed in its setup reports none), the job it resumes, worker, times, lease, result, failure, cost, turns, duration,
  artifact keys and warnings, its second worker and whether that run has ended; its messages in order, each with the
  job it started and whether it was refused ([orchestrator](orchestrator.md) R6a). M3: also the task's playbook, spec
  and `workspace`; each job's template and `params`; each message's `taken_at` and `approves_job_id`; and the
  decisions in order, each with its trigger, call, action, template, reason, verdict, the job or question it led to,
  model, cost, duration and time, without its input and output (R23). An unknown task: 404.

### Commands

- **R9** `POST /tasks/{id}/messages` (`text`, `source`): 409 unless the task is `done`, `failed` or `waiting` with no
  job queued or running and no second run still going (a task is `running` while its job is,
  [orchestrator](orchestrator.md) D6; a job started twice, orchestrator R13; M3: a task is `running` while a decision is
  due, orchestrator R30); 422 when the job the reply would start fails R5's checks (M3: for a playbook with
  `task_template` only, where the reply is the next job's prompt; for the other playbooks, a reply above 64 KiB of
  UTF-8); otherwise, in one transaction, the message (`reply`) and a `UserMessage` with its ID; 202 with the message's
  ID.
- **R10** (M3) `POST /tasks/{id}/approvals` (`approved`, `text`, `source`): 409 unless the task is `waiting` with no job
  queued or running and no second run still going, and its newest question names a job (its `approves_job_id`,
  [store](store.md) R19) (D15); when it names none, the 409's detail says to reply instead; 422 for a text above 64 KiB
  of UTF-8; otherwise the message (`approval`) and an `Approval`; 202. The orchestrator hands it to the router
  ([orchestrator](orchestrator.md) R9).
- **R11** `POST /tasks/{id}/cancel` (`reason`, `source`): 409 for a cancelled task, 422 for a reason above 64 KiB of
  UTF-8; otherwise the message (`cancel`, the reason as its text) and a `Cancel`; 202.
- **R12** R9 to R11 answer 404 for an unknown task. Their checks read the task's committed state; the orchestrator
  checks again when the command arrives, since the state can change meanwhile ([orchestrator](orchestrator.md) R8 to
  R10).
- **R13** The outbox: a background task publishes the commands not yet published, oldest first, persistent and with a
  confirm (contracts R6, R7), to `factory.commands`, and records the confirm. It runs at start, after each new command,
  and every 5 seconds. A publish that fails ends its task's commands for that round, so each task's commands go out in
  the order they came, while the other tasks' go on; the next round tries it first. A command confirmed but not yet
  recorded goes out again (D4).

### Queues

- **R14** `GET /queues`: for `factory.jobs.default`, `factory.commands`, `factory.results` and `factory.dead-letters`,
  from RabbitMQ's management API: the messages ready and unacknowledged, and the consumers. 503 when the management API
  doesn't answer.

### Events

- **R15** `GET /tasks/{id}/events`, `text/event-stream`; 404 for an unknown task. First the API makes sure its queue is
  bound to `task.<id>.#` (one binding per task with at least one open stream, contracts R4), then sends `event: state`
  with the task as R8 gives it, then each of the task's events as it arrives: `event: <the event's kind>`, `data: <the
  event's JSON>`, unchanged. Since the binding comes before the state, no event falls between the two. A status event
  can be in both: one whose `seq` is below the state's `status_seq` is in the state already, and the first one after
  it should carry `status_seq` (contracts R16). A job's own events count from 0 per attempt, and the state shows its
  jobs, not their streams' positions.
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
  is back it is unbound if the task still has no stream.
- **R20** Each event is validated against the contracts' `Event` before it is sent; an invalid one is dropped and
  logged (contracts R8; events are transient, and the API's queue has no dead-letter exchange), and so is a status from
  anyone but the orchestrator (contracts R4a). A stream doesn't end on
  its own: the client closes it, or a stop of the API (SIGTERM), which cuts the open streams after 3 seconds so that
  it exits within Docker's 10 seconds; uvicorn's graceful shutdown would wait for every stream.

### Compose

- **R21** The Compose service `api`: the runtime image with the entrypoint `python3 -m shibui_runtime.factory.api`, the
  port `127.0.0.1:8000:8000`, `DATABASE_URL`, `AMQP_URL` and `RABBITMQ_MANAGEMENT_URL`, `restart: unless-stopped`, a
  health check on `/health`, started once `postgres` and `rabbitmq` are healthy. No `.env.docker` (D9). M5:
  `FACTORY_API_TOKEN` from `docker/.env` (R24), and `DATABASE_URL` with Postgres's password ([store](store.md) R23).
  On k8s: the Deployment `api` ([k8s](k8s.md) R3).
- **R22** Every host port of the Compose file is published on 127.0.0.1 only (D2): RabbitMQ's 5672 and 15672,
  Postgres's 5433, rabbitscout's 3001 (D10), the API's 8000 and the Linear adapter's 8010 ([linear](linear.md) R45).
  `rabbitmq` gets a health check (`rabbitmq-diagnostics ping`) and `restart: unless-stopped`. The file's top-level
  `name` is `factory`; every service but `factory-worker` has the `container_name` `factory-<service>` (the starter
  names each worker, starter R4); the volumes are named `factory-pgdata` (store R16) and `factory-rabbitmq`,
  RabbitMQ's `/var/lib/rabbitmq`, with the hostname `rabbitmq`, since RabbitMQ keeps its data under its node's name,
  `rabbit@<hostname>` (D13).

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
  open, for people and for Compose's health check.

## Not in scope

- Users, scopes or a token per client (D16); the webhook, which is the [Linear adapter](linear.md)'s; a web UI.
- S3 and `prompt_key` (D5); deleting tasks.

## Open checks

- **O1** Whether FastAPI's SSE response notices a client that went away by the next keep-alive comment (R18), so that
  its binding goes. **Answered (I4) for a connection that closes: it does, sooner;** R18 stays. **Answered for a client
  host that vanishes without closing it** (M5, [k8s](k8s.md) O2, Nov 11 2026): it isn't noticed by the next comment; R18
  and D18 say what such a stream keeps.

## Acceptance

Offline, in CI, with a fake store and a fake broker (`tests/factory_fakes.py`); the requests through httpx's ASGI
transport, the event streams through uvicorn on `127.0.0.1:0` in the test's process, since httpx's ASGI transport
returns a response only after the app has finished (httpx 0.28.1), and a stream doesn't finish (R20):

- **A1** R4 to R6: a valid template gives 201 and one transaction with the task, its message and its command; each
  check of R5 gives 422.
- **A2** R9 to R12: 202 or 409 for each task and job state; a reply that would make a job spec above 1 MiB gives 422,
  and so do an approval text and a cancel reason above 64 KiB; 404 for an unknown task.
- **A3** R13: the outbox's commands go out oldest first, each recorded after its confirm; a failed publish holds back
  its task's later commands, not another task's, and is tried again first; what is left at start goes out.
- **A4** R15 to R20: the binding comes before the `state` event, which carries `status_seq`; two streams of one task
  each get every event; a slow stream is cut with `overflow` while the other gets everything; a client that
  disconnects is noticed and the binding goes after the last stream; a restored connection sends `state` again; an
  invalid event is dropped.
- **A5** R3 and R14 with a stubbed management API.
- **A6** The Compose file: every published port on 127.0.0.1; `api` without `env_file`; R22's names: the project
  `factory`, every container but the workers' `factory-<service>`, the named volumes, RabbitMQ's volume and hostname (a
  test reads `docker/docker-compose.yml`).
- **A7** (M3) R4 to R6 per playbook: `job` with M2's template and its checks; `question` with a repo and a prompt, and
  as the default; `FACTORY_DEFAULT_PLAYBOOK` honoured; a template's field with a playbook without `task_template`, an
  unknown playbook and a prompt above 64 KiB each 422; R10's 409 for a task that isn't waiting, has a job queued or
  running, or whose newest question names no job; R8's new fields and decisions; R23 with the inputs.
- **A8** (M4) R4, R5, R7, R8 ([linear](linear.md) R40): a valid `linear_issue` stored, for `software-change` and for
  `job`, where it stays out of the template; `GET /tasks` and `GET /tasks/{id}` give it, `null` without one; a 422 for
  lower case, no number, the empty string and spaces, nothing written; `source` `linear` taken by tasks, replies,
  approvals and cancels, their messages and commands carrying it.
- **A9** (M5) R24: every route but `/health`, the event stream and FastAPI's own included, answers 401 without the
  header, with another token, with a scheme other than `Bearer`, for an unknown task and for a body that doesn't
  validate, and answers as before with the token; nothing is written or published on a 401; the start fails without
  the variable and with a short one; no log line holds the token. A6: the Compose file gives `api` `FACTORY_API_TOKEN`
  from `docker/.env`. D17's header:
  - what D17 lets pass passes, including `Bearer` in any case (`Bearer`, `bearer`, `BEARER`), more than one space
    after the scheme, and spaces and tabs at the value's start and at its end;
  - each form D17 lists as refused gets 401: a tab between `Bearer` and the token, alone or with spaces; `Bearer`
    alone, or followed only by spaces; `Bearer` with the token right after it; white space inside the token; another
    token; another white-space character at either end (a vertical tab, a form feed);
  - two `Authorization` headers: the token first gives 200, the token second 401.

Integration runs with Haiku, in Compose (M3's through `srt`, [orchestrator](orchestrator.md) I11 to I20):

- **I1** The outbox: with RabbitMQ stopped, `POST /tasks` answers 201; once the broker is back, the command goes out and
  the task runs.
- **I2** A client reconnects (GAM-213's second acceptance line): a follower stopped during a job and started again gets
  a `state` with the job's state and lease, then the live events; after the job, `GET /tasks/{id}` shows the timeline,
  the job with its result and cost, and the messages.
- **I3** `docker compose up -d` starts every service but `factory-worker`, and `ss -ltn` on the host shows 8000, 8010,
  5672, 15672, 5433 and 3001 listening on 127.0.0.1 only.
- **I4** (O1) A follower killed: the binding `task.<id>.#` is gone from the API's queue within 15 seconds (the
  management API's bindings).

## Stops

- Anything that needs a token other than R24's (users, scopes or a token per client, D16), S3, or a contract change
  beyond an added optional field.
- A check of R5 that refuses a job spec M1's integration runs used.
