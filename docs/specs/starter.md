# Starter

- **Milestone:** M2, Linear GAM-213; M5 (the k8s backend), GAM-206; GAM-281 (a failed launch pauses, R6; the ready
  file, R19).
- **Status:** its row in [README.md](README.md) ("The specs"); what was built when is in [HISTORY.md](../HISTORY.md).
- **Code:** `src/shibui_runtime/factory/starter/` (`python -m shibui_runtime.factory.starter`), and the RabbitMQ
  management API client it shares with the [API](api.md), `src/shibui_runtime/factory/management.py`. M5: the protocol
  both backends implement, `starter/backend.py`, and the k8s backend, `starter/k8s.py`; the worker's Job template is
  [k8s](k8s.md)'s (R4 there). The worker it starts:
  [worker.md](worker.md).

## The task

The starter starts one worker container per job waiting in `factory.jobs.default`, up to a limit, on Docker Compose
and, from M5, as a Job on k8s ([k8s](k8s.md)). It only counts: each worker takes its message itself (DESIGN.md
"Starter").

## Decisions

- **D1** A Compose service, not a process on the host, so that `docker compose up` brings up the whole factory, its
  restarts included. Its container gets the Docker socket, and the compose file and `.env.docker` at their host paths,
  and runs `docker compose run` for each worker, so the `factory-worker` service (worker R24) stays the one definition
  of a worker. The runtime image gets the Docker CLI and the compose plugin, and the API, the orchestrator and the
  starter all run it. The socket gives root on the host, as the docker group does already (Christian, Nov 2 2026).
- **D2** At most three workers at once, and a deadline of 4.5 hours per container, both set by the environment. The API
  refuses a job longer than 3 hours ([api](api.md) R5), so a job fits even at every limit: five setup commands at
  worker D19's 15 minutes, 3 hours of run, two stop grace periods, the uploads' retries and 5 minutes for the final
  message (worker R21) come to about 4 hours 22 minutes; a normal setup takes about 22 seconds (Christian, Nov 2 2026:
  three at once and 4 hours; the deadline raised to 4.5 hours after the spec check found the worst case above 4).
- **D3** It polls every 2 seconds. A container it started counts against the queue for its first 60 seconds: the old
  pipeline's watcher subtracted every running container from the queue's depth, which left slots unused while long jobs
  ran. After a worker exits with 3, launches pause for 60 seconds. A restart takes over the workers already running and
  never stops them (proposed with this spec; Christian, Nov 2 2026).
- **D4** Workers are started with `--no-deps`, so the starter never starts or recreates `rabbitmq`, and the service
  `factory-worker` gets the Compose profile `worker`, so `docker compose up` doesn't start a worker outside the
  starter's count; `docker compose run` names it, which enables its profile (checked on Compose 5.6.1, Nov 2 2026)
  (proposed with this spec; Christian, Nov 2 2026).
- **D5** An exited worker container that isn't one of its own running launches is removed at every poll, not only at
  start, so a container whose `docker compose run` went with a stopped starter goes once it exits (R8, O1). The
  `docker compose run` client runs in its own session, so a signal to the starter's process group doesn't reach it
  (taken while implementing, by the implementing session, Nov 2 2026).
- **D6** A worker taken over at a restart (R8) is counted and kept to its deadline, but its output from the starter's
  stop on and its exit code don't reach the starter's log, and its exit with 3 pauses nothing (R6; D3's pause covers
  the workers the starter started): they came through its `docker compose run` client, which went when the starter's
  container stopped (I2), and the starter doesn't follow a container's logs (taken while implementing, by the
  implementing session, Nov 2 2026).
- **D7** The starter makes the workers' broker account (R9a), through the management API it already uses (Christian,
  Nov 5 2026). It runs before every worker, and a new volume and an existing one take the same path, with no step by
  hand.
- **D8** (M5) On k8s the starter starts the workers too, with a second backend behind the protocol its Docker backend
  implements (`workers`, `launch`, `stop`, `remove`), through `kubectl`, which the image has (Christian, Nov 9 2026,
  not KEDA: [k8s](k8s.md) D5). It talks to the cluster with its pod's ServiceAccount, the only pod of the factory that
  mounts a token ([k8s](k8s.md) D8). The rules stay one set, in the shared loop, and the protocol gives them what both
  backends can tell (proposed with this spec):
  - a worker carries its creation time as well as its container's start, which is empty until the container has
    started: on Compose the container's `Created` and `StartedAt`, a second apart, since `docker compose run` creates
    and starts it at once; on k8s the Job's creation and its worker container's start, which can come minutes later,
    after the pod is scheduled and its image pulled;
  - R3's starting workers count by the container's start, not by the launch's clock, and every listed worker counts,
    not only the starter's own launches: counted from the launch, a slow pull on k8s would end the 60 seconds before
    the worker could take its message, and a worker taken over after a restart while its image is pulled would count
    as running but not as starting; either way the starter would launch a second worker for one message. On Compose
    the two times differ by the second `docker compose run` takes to start the container;
  - R7's deadline counts from the creation, so that a worker stuck before its start is stopped too;
  - a launch can end without an exit code (on k8s a Job deleted, or stopped at its deadline, leaves none), which is
    logged and pauses nothing.

  Where k8s does a part itself, the starter still does it as on Compose: it stops a worker at its deadline (R7), and
  the Job's `activeDeadlineSeconds` is that deadline plus 5 minutes, a backstop for while the starter is down that
  doesn't race its own stop; it removes finished Jobs (D5) rather than leaving them to a TTL.
- **D9** (M5) A worker whose container hasn't started 5 minutes after its creation (on k8s: its image can't be pulled,
  no node takes it, or the Job can't make a pod) would hold its slot until the deadline: so it is stopped, and launches
  pause as after an exit with 3 (R6), since the next one would wait the same way; its message stays queued. The rule is
  the shared loop's, on both backends; on Compose, where `docker compose run` starts the container at once or fails, it
  fires only for a container left in `created` (R18) (proposed with this spec). On x500 a node's first pull of the image
  is well within the 5 minutes ([k8s](k8s.md) O6).

## Requirements

- **R1** `python -m shibui_runtime.factory.starter`, configured by `RABBITMQ_MANAGEMENT_URL`, `FACTORY_POOL` (default
  `default`), `FACTORY_STARTER_MAX_CONTAINERS` (default 3), `FACTORY_STARTER_DEADLINE_S` (default 16,200),
  `FACTORY_STARTER_POLL_S` (default 2), `FACTORY_COMPOSE_FILE` (the compose file's host path, default
  `/home/richter/work/shibui/runtime/docker/docker-compose.yml`) and `FACTORY_WORKER_AMQP_URL` (the workers' `AMQP_URL`,
  for R9a; required, with a user).
- **R2** At each poll it reads the jobs queue's `messages_ready` from RabbitMQ's management API. A queue that doesn't
  exist counts 0; a management API that doesn't answer starts nothing, is logged, and is asked again at the next poll.
- **R3** The workers it counts are the running containers of the Compose service `factory-worker` of the project Compose
  names for the compose file, as it names each `docker compose run`'s (`factory`, [api](api.md) D13), asked with `docker
  compose config` without the services' env files (`.env.docker`; the project's `.env`, `docker/.env`, is read, as `run`
  reads it, and both fail without it) and kept once Compose has named it. The workers are found by Compose's labels,
  whoever started them; the starting ones are those it started itself less than 60 seconds ago whose `docker compose
  run` hasn't returned (D3: a worker that has exited no longer waits for a message). M5 (D8), on both backends: the
  starting ones are the listed workers that haven't finished and whose container hasn't started, or started less than 60
  seconds ago, by the start the backend lists, whoever launched them, and its own launches not listed yet. It starts
  `min(ready − starting, max − running)` containers, or none when that is below 1. A `docker compose config` that fails
  or names no project, or a listing that fails, starts nothing that poll, is logged, and is asked again at the next
  poll.
- **R4** A worker is started with `docker compose -f <FACTORY_COMPOSE_FILE> run --rm --no-deps --name
  factory-worker-<8 random hex digits> factory-worker`, so the starter knows each container's name.
  `--no-deps` keeps the starter from starting or recreating any other service, such as `rabbitmq` (D4).
- **R5** The output of each worker it started goes to the starter's log, each line prefixed with the container's name,
  and its exit code is logged with its meaning (worker R22); M5 (D8): a launch that ends without one is logged so,
  with the backend's reason. Of a worker it took over (R8), the starter's log holds
  neither the output from the starter's stop on nor the exit code (D6).
- **R6** A worker it started that exits with 3 (its configuration check, worker R2) pauses all launches for 60
  seconds, logged as an error: the next one would fail the same way, and the job stays in the queue. A launch that
  fails (the backend's launch raises, such as a `kubectl create` the cluster refuses, R14) pauses all launches for 60
  seconds too, as an exit with 3 does, logged as an error naming the failure and the pause (Christian, Nov 15 2026,
  GAM-281). A worker it took over pauses nothing (D6).
- **R7** A worker whose container has run `FACTORY_STARTER_DEADLINE_S` seconds is stopped (`docker stop`), and that is
  logged. M5 (D8): the seconds count from the worker's creation, on both backends. The worker sends no final message;
  the orchestrator finds the job lost by its lease ([orchestrator](orchestrator.md) D5).
- **R8** Stopping or restarting the starter doesn't stop a running worker. At start it takes over the running workers by
  R3's labels: it counts them, and applies R7 from their containers' start times (M5, D8: from their creation, and
  R17 too). An exited worker container it finds is removed.
- **R9** It uses Docker (on k8s, `kubectl`) and the management API, and neither AMQP nor the database, so it declares
  nothing (contracts R3
  is for the components that use the broker; the orchestrator declares the jobs queue).
- **R9a** Before it starts a worker, it makes sure the workers' account exists ([contracts](contracts.md) R5a), by three
  idempotent `PUT`s to the management API: the user and password of `FACTORY_WORKER_AMQP_URL`, without tags; its
  permissions; its topic permissions on `factory.events`. It does so before every launch, so a broker replaced under it
  has the account at the next one; a worker running through that replacement is refused at its reconnect. A failure
  starts nothing, is logged, and is tried at the next poll. R6's pause is checked again after these calls, the only wait
  between that check and the launches. RabbitMQ answers 400 to topic permissions on an exchange that doesn't exist,
  which a waiting job rules out: the orchestrator declared `factory.events` before it published the job. The URL has to
  name a password, and a user other than the management API's and the orchestrator's, whose rights R9a would overwrite.
- **R10** The Compose service `starter`: the runtime image with the entrypoint `python3 -m
  shibui_runtime.factory.starter`, `init: true`, `restart: unless-stopped`, started once `rabbitmq` is healthy; the
  Docker socket mounted, and the socket's group added (`group_add`, from `DOCKER_GID`, default 987, the docker group
  on tp2); the checkout's `docker/` directory, `docker/.env` with it, and `.env.docker` mounted read-only at their host
  paths (D1). No other
  service gets the socket. The service `factory-worker` (worker R24) gets the Compose profile `worker` (D4).
- **R11** The image (worker R23) adds the Docker CLI and the compose plugin from Docker's apt repository
  (`docker-ce-cli`, `docker-compose-plugin`). A worker has the CLI but no socket.

### M5: the k8s backend

- **R12** `FACTORY_STARTER_BACKEND`: `compose` (the default, R1 to R11) or `k8s`. With `k8s`: `FACTORY_K8S_JOB_TEMPLATE`
  (the path of the worker's Job template, [k8s](k8s.md) R4; required) and `FACTORY_K8S_NAMESPACE` (default: the pod's
  own, from its ServiceAccount's `namespace` file); `FACTORY_COMPOSE_FILE` isn't read. `kubectl` uses the pod's
  ServiceAccount (its in-cluster configuration), and every call but R14's log has the Docker backend's timeout, 60
  seconds (`DOCKER_TIMEOUT_S`); a call that times out counts as one that failed (R3). An unknown backend, or a template
  that is missing, isn't one Job, or doesn't set `automountServiceAccountToken: false` in its pod's spec
  ([k8s](k8s.md) D8), fails the start with a non-zero exit. The template is read once, at start: a change to it takes
  effect when the starter restarts (`kubectl rollout restart statefulset/starter`).
- **R13** At start the backend reads its own pod's image (`kubectl get pod <its host name>`, its container's `image`),
  and every Job it creates runs that image ([k8s](k8s.md) D10). A failure fails the start.
- **R14** A launch creates a Job from the template (`kubectl create -f -`): named R4's `factory-worker-<8 random hex
  digits>`, the labels `app.kubernetes.io/name: factory-worker` and `app.kubernetes.io/part-of: factory` on it and on
  its pod, R13's image, and `activeDeadlineSeconds` of `FACTORY_STARTER_DEADLINE_S` plus 300 (D8). It learns its worker
  container's state from the poll's listing (R15), at every poll (`FACTORY_STARTER_POLL_S`), and makes no reads of its
  own: once the listing shows the container started (running, or already ended), it follows the container's log
  (`kubectl logs -f --timestamps`, the pod found by the label k8s gives it, `batch.kubernetes.io/job-name`) into the
  starter's log as R5 says, read by the Docker backend's line reader, so that a line above 1 MiB fares as it does there.
  A stream that ends while the listing shows the container running is followed again from the time of the last line that
  carried one (`--since-time`), and lines already logged, by their time and text, are dropped; the rest of a line above
  1 MiB, which the reader passes on as a line of its own and which carries no time, is logged as it comes. Once the
  listing shows the container terminated, the launch reads the rest of the log until its stream ends, at most 30
  seconds, so that the last lines (a configuration check's reason before an exit with 3) reach the starter's log, as
  `docker compose run` gives all of its output before it returns; then it ends with the exit code the listing gave, read
  also while the pod is being deleted: R7's stop gives 143 or 137, as `docker stop` does on Compose. When the listing no
  longer shows the Job or its pod before a code was read, the launch ends without one (D8), logged with the reason the
  starter knows: its own stop (R7, R17), or, when k8s ended the Job, its `Failed` condition's reason
  (`DeadlineExceeded`, D8's backstop); it pauses nothing. A failed `kubectl create` ends the launch with an error,
  logged, and pauses the launches for 60 seconds (R6); a create that timed out may still have made the Job, which then shows in R15's listing and counts like a
  worker taken over (R8). A log stream that fails is logged and tried again at the next poll; a log that can't be read
  loses only its lines, not the exit code. A listing that fails is R3's: that poll starts nothing, and the launches wait
  for the next.
- **R15** The workers (R3) are what one poll lists, with two calls: the Jobs labelled `app.kubernetes.io/name:
  factory-worker` in the namespace, and their pods. Each worker has its name, its creation (the Job's), its container's
  start (the worker container's `startedAt`, empty while it has none), its container's state and exit code once it has
  terminated, and whether it has finished (a condition `Complete` or `Failed`). A Job that hasn't finished is running,
  its pod pending included, and so is one being deleted, until it is gone, so it holds its slot. R3's starting
  workers, R7's deadline, R8's takeover, R14's launches and R17 use this listing as they use Docker's (D8).
- **R16** Stopping a worker (R7) deletes its Job in the foreground (`kubectl delete job <name> --cascade=foreground
  --wait=false`): k8s sends the worker SIGTERM and kills it after the pod's grace period, as `docker stop` does after
  Docker's, and the Job stays, being deleted, until its pod is gone (R15). Removing one (R8, D5) deletes a finished Job.
- **R17** D9, in the shared loop: a worker whose container hasn't started 5 minutes after its creation is stopped (on
  k8s R16's delete) and logged as an error with the backend's reason (on k8s the worker container's waiting reason, such
  as `ErrImagePull` or `ImagePullBackOff`; for a pod not yet scheduled, the reason of its `PodScheduled` condition, such
  as `Unschedulable`; or "no pod" when the Job has none), and launches pause for 60 seconds, as R6's do; one taken over
  at a restart (R8) is stopped the same way, and pauses nothing (D6).
- **R18** (M5) The Compose backend's listing (D8): each container of the service `factory-worker`, with its name, its
  creation (Docker's `Created`), its start (`State.StartedAt`, empty for a container that never started) and its
  state: `exited`, `dead` and `removing` have finished; `created`, `running`, `paused` and `restarting` haven't, and
  count as running (R3). R7's or R17's stop of a container that never started is `docker rm -f`, since `docker stop`
  leaves a `created` container where it is (Christian, Nov 10 2026, while shaping).

### Readiness

- **R19** Once its first poll has returned, whatever that poll found (R2: a management API that doesn't answer, R3: a
  listing that fails, are the poll's own, logged, and asked again), the starter writes `/tmp/ready`, an empty file,
  which k8s's readiness probe looks for ([k8s](k8s.md) D29). A configuration that fails (R1, R12), a k8s backend whose
  start fails (R12, R13), or an exception that escapes the first poll leaves no file. The starter never removes the
  file or writes it again, so a crash later on isn't caught (Christian, Nov 15 2026, GAM-281).

## Not in scope

- KEDA ([k8s](k8s.md) D5); pools other than `default` (M6).
- Stopping a worker on a cancel: the worker stops its own run ([worker](worker.md) R30, [orchestrator](orchestrator.md)
  D17).

## Open checks

- **O1** Answered (I2): a worker keeps running when the starter's container stops, and Compose's `run --rm` removes its
  container when it exits (Docker's `AutoRemove`); R4 and R8 stay, and D5 as a guard.

## Acceptance

Offline, in CI, with a fake Docker and a stubbed management API:

- **A1** R3: the launches for given numbers of ready, starting and running containers and a maximum, never above it;
  workers taken over count.
- **A2** R6's pause after an exit with 3; R7's stop at the deadline; R8's takeover and the removal of exited
  containers.
- **A3** R2: a missing queue counts 0; a management API that doesn't answer starts nothing.
- **A4** R4's command line, exactly; R3's project from `docker compose config`, kept once Compose has named it; a
  failure or an answer without a name raised, nothing kept; a failing listing starts nothing and is logged. The Compose
  file (a test reads `docker/docker-compose.yml`): only `starter` mounts the socket; `factory-worker` has the profile
  `worker`, no socket and no `DATABASE_URL` (worker R25); only `factory-worker` and `rabbitmq` are on `workers`, the
  worker's URL equals the starter's, and the worker holds no admin password ([contracts](contracts.md) R5a).
- **A5** R9a: the account's three `PUT`s before every launch; none without a job to start; a failure starts nothing and
  is tried again; an exit with 3 during the calls still pauses; the URL's credentials decoded, and refused without a
  password or with a privileged user.
- **A6** (M5) D8, D9 in the shared loop, with the fake Docker and a fake `kubectl` alike: a launch not listed yet, and a
  listed worker without a container start, its own or taken over, count as starting; one started 60 seconds ago no
  longer does; R7's deadline from the creation, a worker without a start included; R17's stop after 5 minutes without a
  start, its pause, and none for a worker taken over; a launch without an exit code logged and pausing nothing. The k8s
  backend (R12 to R16): the backend's choice and its start's failures, a template without `automountServiceAccountToken:
  false` among them; the template read once; R13's image in every Job; R14's Job (the name, both labels, the image, the
  deadline plus 300 seconds), no reads of its own but the poll's listing, the log followed once the listing shows the
  container started, a stream that ends early followed again without a line twice, a failed log stream tried again
  without ending the launch, the exit code from the pod's status, and a Job that ended without one logged with its
  reason; R15's listing, a pending pod and a Job being deleted running, a Job without a pod listed without a start;
  R16's foreground delete; R17's reasons, a pod not yet scheduled's from its `PodScheduled` condition; the log read to
  its end after the container terminated, its lines through the Docker backend's reader; a stopped worker's 143 read
  while its pod is deleted, and a Job gone before any code logged with the starter's own stop as its reason; a failed
  create logged and pausing the launches for 60 seconds (R6, `test_a_failed_create_is_logged_and_ends_the_launch`). R18:
  Docker's states counted as it says, and a container left in `created` removed with `docker rm -f` after 5 minutes. A1
  to A3 and A5 pass with either backend.
- **A7** R19, with the file's path under the test's directory: a k8s backend whose start fails writes no file; a first
  poll that raises writes none; once the first poll has returned, the next one finds the file
  (`test_the_ready_file_once_the_first_poll_has_returned`).

Integration runs with Haiku, in Compose:

- **I1** Five tasks at once: never more than three workers (`docker ps` every 2 seconds), and all five `done`.
- **I2** (O1) The starter stopped while a worker runs: the worker goes on and its job finishes; started again, the
  starter counts it; after it exits, no container is left behind.
- **I3** The deadline: with `FACTORY_STARTER_DEADLINE_S=60` and a job that runs about 120 seconds, the container is
  stopped at about 60 seconds, the job is lost after its lease, and its task fails.
- **I4** A worker that fails its configuration check (`FACTORY_COMPOSE_FILE` names an uncommitted copy of the compose
  file whose `factory-worker` sets a `FACTORY_S3_BUCKET` that doesn't exist): one container, exit 3, then 60 seconds
  without a launch, and the job still in the queue.
- **I5** (M5) I1 to I4 on k8s: [k8s](k8s.md) I7.

## Stops

- A starter that would need the database, the broker or a contract.
- A rule that would hold on one backend and not the other (D8).
