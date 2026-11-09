# Starter

- **Milestone:** M2, Linear GAM-213. On k8s (M5) a KEDA ScaledJob takes its place.
- **Status:** its row in [README.md](README.md) ("The specs"); what was built when is in [HISTORY.md](../HISTORY.md).
- **Code:** `src/shibui_runtime/factory/starter/` (`python -m shibui_runtime.factory.starter`), and the RabbitMQ
  management API client it shares with the [API](api.md), `src/shibui_runtime/factory/management.py`. The worker it
  starts: [worker.md](worker.md).

## The task

The starter starts one worker container per job waiting in `factory.jobs.default`, up to a limit, on Docker Compose. It
only counts: each worker takes its message itself (DESIGN.md "Starter").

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
  compose config` without the services' env files (`.env.docker`; the project's `.env`, `docker/.env`, is read, as
  `run` reads it, and both fail without it) and kept once Compose has named it. The workers are found by Compose's labels, whoever started them;
  the starting ones are those it started itself less than 60 seconds ago whose `docker compose run` hasn't returned (D3:
  a worker that has exited no longer waits for a message). It starts `min(ready − starting, max − running)` containers,
  or none when that is below 1. A `docker compose config` that fails or names no project, or a listing that fails,
  starts nothing that poll, is logged, and is asked again at the next poll.
- **R4** A worker is started with `docker compose -f <FACTORY_COMPOSE_FILE> run --rm --no-deps --name
  factory-worker-<8 random hex digits> factory-worker`, so the starter knows each container's name.
  `--no-deps` keeps the starter from starting or recreating any other service, such as `rabbitmq` (D4).
- **R5** The output of each worker it started goes to the starter's log, each line prefixed with the container's name,
  and its exit code is logged with its meaning (worker R22). Of a worker it took over (R8), the starter's log holds
  neither the output from the starter's stop on nor the exit code (D6).
- **R6** A worker it started that exits with 3 (its configuration check, worker R2) pauses all launches for 60
  seconds, logged as an error: the next one would fail the same way, and the job stays in the queue. A worker it took
  over pauses nothing (D6).
- **R7** A worker whose container has run `FACTORY_STARTER_DEADLINE_S` seconds is stopped (`docker stop`), and that is
  logged. The worker sends no final message; the orchestrator finds the job lost by its lease
  ([orchestrator](orchestrator.md) D5).
- **R8** Stopping or restarting the starter doesn't stop a running worker. At start it takes over the running workers by
  R3's labels: it counts them, and applies R7 from their containers' start times. An exited worker container it finds
  is removed.
- **R9** It uses Docker and the management API, and neither AMQP nor the database, so it declares nothing (contracts R3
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

## Not in scope

- k8s and KEDA (M5); pools other than `default` (M6).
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

Integration runs with Haiku, in Compose:

- **I1** Five tasks at once: never more than three workers (`docker ps` every 2 seconds), and all five `done`.
- **I2** (O1) The starter stopped while a worker runs: the worker goes on and its job finishes; started again, the
  starter counts it; after it exits, no container is left behind.
- **I3** The deadline: with `FACTORY_STARTER_DEADLINE_S=60` and a job that runs about 120 seconds, the container is
  stopped at about 60 seconds, the job is lost after its lease, and its task fails.
- **I4** A worker that fails its configuration check (`FACTORY_COMPOSE_FILE` names an uncommitted copy of the compose
  file whose `factory-worker` sets a `FACTORY_S3_BUCKET` that doesn't exist): one container, exit 3, then 60 seconds
  without a launch, and the job still in the queue.

## Stops

- A starter that would need the database, the broker or a contract.
- Anything for k8s.
