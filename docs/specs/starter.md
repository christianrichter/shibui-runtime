# Starter

- **Milestone:** M2, Linear GAM-213; M5 (the k8s backend), GAM-206; GAM-281 (a failed launch pauses, R6; the ready
  file, R19); GAM-294 (k8s only, [k8s](k8s.md) D30); GAM-289 (finished Jobs left to a TTL, D5).
- **Status:** its row in [README.md](README.md) ("The specs"); what was built when is in [HISTORY.md](../HISTORY.md).
- **Code:** `src/shibui_runtime/factory/starter/` (`python -m shibui_runtime.factory.starter`), and the RabbitMQ
  management API client it shares with the [API](api.md), `src/shibui_runtime/factory/management.py`. The protocol its
  backend implements, `starter/backend.py`, and its one backend, k8s's, `starter/k8s.py`; the worker's Job template is
  [k8s](k8s.md)'s (R4 there), whose TTL deletes finished Jobs (D5). The worker it starts: [worker.md](worker.md).

## The task

The starter starts one worker per job waiting in `factory.jobs.default`, up to a limit, as a Job on x500's cluster
([k8s](k8s.md)). It only counts: each worker takes its message itself (DESIGN.md "Starter").

## Decisions

- **D1** A workload of the factory, not a process on a host, so that the factory comes up as a whole, its restarts
  included (Christian, Nov 2 2026): the StatefulSet `starter` ([k8s](k8s.md) R3), the one pod of the factory with a
  ServiceAccount token, its means to start workers ([k8s](k8s.md) D8).
- **D2** At most three workers at once, and a deadline of 4.5 hours per container, both set by the environment. The API
  refuses a job longer than 3 hours ([api](api.md) R5), so a job fits even at every limit: five setup commands at
  worker D19's 15 minutes, 3 hours of run, two stop grace periods, the uploads' retries and 5 minutes for the final
  message (worker R21) come to about 4 hours 22 minutes (Christian, Nov 2 2026: three at once, and 4.5 hours, since
  the worst case is above 4).
- **D3** It polls every 2 seconds. A container it started counts against the queue for its first 60 seconds: the old
  pipeline's watcher subtracted every running container from the queue's depth, which left slots unused while long jobs
  ran. After a worker exits with 3, launches pause for 60 seconds. A restart takes over the workers already running and
  never stops them (proposed with this spec; Christian, Nov 2 2026).
- **D4** Nothing but the starter starts a worker: the worker's Job template is never applied as an object
  ([k8s](k8s.md) R4), so a deploy starts no worker outside the starter's count (Christian, Nov 2 2026).
- **D5** The starter deletes no finished Job: a finished worker counts for nothing (R3, R8, R15), and k8s deletes its
  Job, with its pod and its log, an hour after it ended, by the worker template's `ttlSecondsAfterFinished: 3600`
  ([k8s](k8s.md) R4). So every worker's log can be read for an hour after it ends (`kubectl logs job/<name>`), one taken
  over at a restart included (D6): a starter restarted by a deploy doesn't follow the workers it takes over, and their
  logs went with the Jobs it deleted, on every merge (Christian, Nov 15 2026, GAM-289; it replaces the removal at every
  poll, taken while implementing on Nov 2 2026). Not taken: following the workers it took over by their Job's name. A
  worker stopped by R7 or R17 loses its log with its Job: R16's delete is the stop, and k8s deletes a failed Job's pods
  too.
- **D6** A worker taken over at a restart (R8) is counted and kept to its deadline, but its output from the starter's
  stop on and its exit code don't reach the starter's log, and its exit with 3 pauses nothing (R6; D3's pause covers
  the workers the starter started): the starter follows only its own launches' logs (R14), and a launch goes with the
  starter that made it (taken while implementing, Nov 2 2026). Its log stays readable for an hour after it ends, with
  `kubectl logs job/<name>` (D5).
- **D7** The starter makes the workers' broker account (R9a), through the management API it already uses (Christian,
  Nov 5 2026). It runs before every worker, and a new volume and an existing one take the same path, with no step by
  hand.
- **D8** (M5) On k8s the starter starts the workers with a backend behind a protocol (`workers`, `launch`, `stop`),
  through `kubectl`, which the image has (Christian, Nov 9 2026, not KEDA: [k8s](k8s.md) D5); since GAM-294
  its only backend ([k8s](k8s.md) D30). It talks to the cluster with its pod's ServiceAccount, the only pod of the
  factory that mounts a token ([k8s](k8s.md) D8). The rules stay in the shared loop, and the protocol gives them what
  the backend can tell (proposed with this spec):
  - a worker carries its creation time as well as its container's start, which is empty until the container has
    started: the Job's creation and its worker container's start, which can come minutes later, after the pod is
    scheduled and its image pulled;
  - R3's starting workers count by the container's start, not by the launch's clock, and every listed worker counts,
    not only the starter's own launches: counted from the launch, a slow pull would end the 60 seconds before the
    worker could take its message, and a worker taken over after a restart while its image is pulled would count as
    running but not as starting; either way the starter would launch a second worker for one message;
  - R7's deadline counts from the creation, so that a worker stuck before its start is stopped too;
  - a launch can end without an exit code (a Job deleted, or stopped at its deadline, leaves none), which is logged and
    pauses nothing.

  Where k8s does a part itself, the starter still does it: it stops a worker at its deadline (R7), and the Job's
  `activeDeadlineSeconds` is that deadline plus 5 minutes, a backstop for while the starter is down that doesn't race
  its own stop; but it leaves finished Jobs to the template's TTL (D5).
- **D9** (M5) A worker whose container hasn't started 5 minutes after its creation (its image can't be pulled, no node
  takes it, or the Job can't make a pod) would hold its slot until the deadline: so it is stopped, and launches pause
  as after an exit with 3 (R6), since the next one would wait the same way; its message stays queued. The rule is the
  shared loop's (proposed with this spec). On x500 a node's first pull of the image is well within the 5 minutes
  (HISTORY.md, k8s O6).

## Requirements

- **R1** `python -m shibui_runtime.factory.starter`, configured by `RABBITMQ_MANAGEMENT_URL`, `FACTORY_POOL` (default
  `default`), `FACTORY_STARTER_MAX_CONTAINERS` (default 3), `FACTORY_STARTER_DEADLINE_S` (default 16,200),
  `FACTORY_STARTER_POLL_S` (default 2), `FACTORY_WORKER_AMQP_URL` (the workers' `AMQP_URL`, for R9a; required, with a
  user) and R12's two.
- **R2** At each poll it reads the jobs queue's `messages_ready` from RabbitMQ's management API. A queue that doesn't
  exist counts 0; a management API that doesn't answer starts nothing, is logged, and is asked again at the next poll.
- **R3** The workers it counts are R15's listing, whoever started them. M5 (D8): the starting ones are the listed
  workers that haven't finished and whose container hasn't started, or started less than 60 seconds ago, by the start
  the listing gives, whoever launched them, and its own launches not listed yet (D3: a worker that has finished no
  longer waits for a message). It starts `min(ready − starting, max − running)` workers, or none when that is below 1.
  A listing that fails starts nothing that poll, is logged, and is asked again at the next poll.
- **R4** A worker is named `factory-worker-<8 random hex digits>`, the starter's own choice, so that it knows each one;
  its Job is R14's.
- **R5** The output of each worker it started goes to the starter's log, each line prefixed with the worker's name, and
  its exit code is logged with its meaning (worker R22); M5 (D8): a launch that ends without one is logged so, with the
  backend's reason. Of a worker it took over (R8), the starter's log holds neither the output from the starter's stop
  on nor the exit code (D6); its log stays readable for an hour after it ends, with `kubectl logs job/<name>` (D5).
- **R6** A worker it started that exits with 3 (its configuration check, worker R2) pauses all launches for 60
  seconds, logged as an error: the next one would fail the same way, and the job stays in the queue. A launch that
  fails (the backend's launch raises, such as a `kubectl create` the cluster refuses, R14) pauses all launches for 60
  seconds too, as an exit with 3 does, logged as an error naming the failure and the pause (Christian, Nov 15 2026,
  GAM-281). A worker it took over pauses nothing (D6).
- **R7** A worker created `FACTORY_STARTER_DEADLINE_S` seconds ago (M5, D8: the seconds count from its creation) is
  stopped (R16's delete), and that is logged. The worker sends no final message; the orchestrator finds the job lost by
  its lease ([orchestrator](orchestrator.md) D5). A worker is stopped once
  (`test_a_worker_past_the_deadline_is_stopped_once`), and a stop whose delete fails is logged and tried again at the
  next poll.
- **R8** Stopping or restarting the starter doesn't stop a running worker. At start it takes over the running workers
  by R15's listing: it counts them, and applies R7 and R17 from their creation (M5, D8). A finished worker it finds
  counts for nothing, and k8s deletes it an hour after it ended (D5).
- **R9** It uses `kubectl` and the management API, and neither AMQP nor the database, so it declares nothing (contracts
  R3 is for the components that use the broker; the orchestrator declares the jobs queue).
- **R9a** Before it starts a worker, it makes sure the workers' account exists ([contracts](contracts.md) R5a), by three
  idempotent `PUT`s to the management API: the user and password of `FACTORY_WORKER_AMQP_URL`, without tags; its
  permissions; its topic permissions on `factory.events`. It does so before every launch, so a broker replaced under it
  has the account at the next one; a worker running through that replacement is refused at its reconnect. A failure
  starts nothing, is logged, and is tried at the next poll. R6's pause is checked again after these calls, the only wait
  between that check and the launches. RabbitMQ answers 400 to topic permissions on an exchange that doesn't exist,
  which a waiting job rules out: the orchestrator declared `factory.events` before it published the job. The URL has to
  name a password, and a user other than the management API's and the orchestrator's, whose rights R9a would overwrite.
- **R10** The StatefulSet `starter` ([k8s](k8s.md) R3): the runtime image with the entrypoint `python3 -m
  shibui_runtime.factory.starter` after `tini --` ([k8s](k8s.md) D18), the only pod of the factory with a
  ServiceAccount token ([k8s](k8s.md) D8), and the worker's Job template mounted from a ConfigMap ([k8s](k8s.md) R4).
- **R11** It runs the image's kubectl ([k8s](k8s.md) R5).

### M5: the k8s backend

- **R12** `FACTORY_K8S_JOB_TEMPLATE` (the path of the worker's Job template, [k8s](k8s.md) R4; required) and
  `FACTORY_K8S_NAMESPACE` (default: the pod's own, from its ServiceAccount's `namespace` file). `kubectl` uses the pod's
  ServiceAccount (its in-cluster configuration), and every call but R14's log has a timeout of 60 seconds
  (`KUBECTL_TIMEOUT_S`); a call that times out counts as one that failed (R3). A missing `FACTORY_K8S_JOB_TEMPLATE`, or
  a template that is missing, isn't one Job, or doesn't set `automountServiceAccountToken: false` in its pod's spec
  ([k8s](k8s.md) D8), fails the start with a non-zero exit. The template is read once, at start: a change to it takes
  effect when the starter restarts (`kubectl rollout restart statefulset/starter`).
- **R13** At start the backend reads its own pod's image (`kubectl get pod <its host name>`, its container's `image`),
  and every Job it creates runs that image ([k8s](k8s.md) D10). A failure fails the start.
- **R14** A launch creates a Job from the template (`kubectl create -f -`): named R4's `factory-worker-<8 random hex
  digits>`, the labels `app.kubernetes.io/name: factory-worker` and `app.kubernetes.io/part-of: factory` on it and on
  its pod, R13's image, and `activeDeadlineSeconds` of `FACTORY_STARTER_DEADLINE_S` plus 300 (D8). It learns its worker
  container's state from the poll's listing (R15), at every poll (`FACTORY_STARTER_POLL_S`), and makes no reads of its
  own: once the listing shows the container started (running, or already ended), it follows the container's log
  (`kubectl logs -f --timestamps --tail=-1`, the pod found by the label k8s gives it, `batch.kubernetes.io/job-name`;
  without `--tail=-1` kubectl gives only the last 10 lines of a pod found by a label,
  `test_a_log_followed_late_gets_every_line`) into the starter's log as R5 says, line by line: a line above 1 MiB is
  dropped whole when its end has come, and otherwise its first MiB is, and its rest comes as a line of its own. A
  stream that ends while the listing shows the container running is followed again from the time of the last line that
  carried one (`--since-time`), and lines already logged, by their time and text, are dropped; the rest of a line above
  1 MiB, which carries no time, is logged as it comes. Once the listing shows the container terminated, the launch
  reads the rest of the log until its stream ends, at most 30 seconds, so that the last lines (a configuration check's
  reason before an exit with 3) reach the starter's log; then it ends with the exit code the listing gave, read also
  while the pod is being deleted: R7's stop gives 143 or 137. When the listing no longer shows the Job or its pod
  before a code was read, the launch ends without one (D8), logged with the reason the starter knows: its own stop (R7,
  R17), or, when k8s ended the Job, its `Failed` condition's reason, or before that one is set its `FailureTarget`
  condition's (`DeadlineExceeded`, D8's backstop; `test_a_job_ended_by_k8s_is_logged_with_deadline_exceeded`); it
  pauses nothing. The launch also ends without a code, logged and pausing nothing, when the listing shows its Job
  finished while its pod is still listed with neither a running nor a terminated worker container, such as a pod the
  kubelet rejected before the container started, so that its slot is freed; its reason is one of those, or else "the
  Job finished without its container's exit code"
  (`test_a_job_that_failed_before_its_container_started_ends_its_launch`,
  `test_a_job_that_finished_without_a_code_or_a_reason_is_not_called_gone`). A failed `kubectl create` ends the launch
  with an error, logged, and pauses the launches for 60 seconds (R6); a create that timed out may still have made the
  Job, which then shows in R15's listing and counts like a worker taken over (R8). A log stream that fails is logged and
  tried again at the next poll; a log that can't be read loses only its lines, not the exit code. A listing that fails
  is R3's: that poll starts nothing, and the launches wait for the next.
- **R15** The workers (R3) are what one poll lists, with two calls: the Jobs labelled `app.kubernetes.io/name:
  factory-worker` in the namespace, and their pods. Each worker has its name, its creation (the Job's), its container's
  start (the worker container's `startedAt`, empty while it has none), its container's state and exit code once it has
  terminated, and whether it has finished (a condition `Complete` or `Failed`). A Job that hasn't finished is running,
  its pod pending included, and so is one being deleted, until it is gone, so it holds its slot. A finished Job and its
  pods are listed until the template's TTL deletes them, an hour after it ended, and count for nothing (D5). R3's
  starting workers, R7's deadline, R8's takeover, R14's launches and R17 use this listing (D8).
- **R16** Stopping a worker (R7) deletes its Job in the foreground (`kubectl delete job <name> --cascade=foreground
  --wait=false`): k8s sends the worker SIGTERM and kills it after the pod's grace period, and the Job stays, being
  deleted, until its pod is gone (R15).
- **R17** D9, in the shared loop: a worker whose container hasn't started 5 minutes after its creation is stopped
  (R16's delete) and logged as an error with the backend's reason (the worker container's waiting reason, such as
  `ErrImagePull` or `ImagePullBackOff`; for a pod not yet scheduled, the reason of its `PodScheduled` condition, such
  as `Unschedulable`; or "no pod" when the Job has none), and launches pause for 60 seconds, as R6's do; one taken over
  at a restart (R8) is stopped the same way, and pauses nothing (D6). A stop whose delete fails is logged and tried
  again at the next poll, as R7's, and the retry doesn't pause the launches again: the pause comes once per worker
  (`test_a_failed_r17_stop_is_tried_again_and_pauses_the_launches_once`).
- **R18** Removed (GAM-294).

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

- **O1** Removed (GAM-294).

## Acceptance

Offline, in CI, with a stub `kubectl` and a stubbed management API:

- **A1** R3: the launches for given numbers of ready, starting and running workers and a maximum, never above it;
  workers taken over count.
- **A2** R6's pause after an exit with 3; R7's stop at the deadline; R8's takeover, finished workers counted for
  nothing and never deleted.
- **A3** R2: a missing queue counts 0; a management API that doesn't answer starts nothing.
- **A4** R4's name, `factory-worker-` and 8 hex digits; a failing listing starts nothing and is logged. The worker's
  Job and the variables it shares with the starter: [k8s](k8s.md) A2, A3.
- **A5** R9a: the account's three `PUT`s before every launch; none without a job to start; a failure starts nothing and
  is tried again; an exit with 3 during the calls still pauses; the URL's credentials decoded, and refused without a
  password or with a privileged user.
- **A6** (M5)
  - D8, D9 in the shared loop:
    - a launch not listed yet, and a listed worker without a container start, its own or taken over, count as
      starting;
    - one started 60 seconds ago no longer does;
    - R7's deadline from the creation, a worker without a start included;
    - R17's stop after 5 minutes without a start, its pause, and none for a worker taken over;
    - a launch without an exit code logged and pausing nothing.
  - The k8s backend (R12 to R16):
    - the configuration and its start's failures, a missing `FACTORY_K8S_JOB_TEMPLATE` and a template without
      `automountServiceAccountToken: false` among them;
    - the template read once;
    - R13's image in every Job;
    - R14's Job (the name, both labels, the image, the deadline plus 300 seconds), no reads of its own but the poll's
      listing, the log followed once the listing shows the container started, a stream that ends early followed again
      without a line twice, a failed log stream tried again without ending the launch, the exit code from the pod's
      status, and a Job that ended without one logged with its reason;
    - R15's listing, a pending pod and a Job being deleted running, a Job without a pod listed without a start;
    - R16's foreground delete;
    - R17's reasons, a pod not yet scheduled's from its `PodScheduled` condition;
    - the log read to its end after the container terminated, a line above 1 MiB as R14 says;
    - a stopped worker's 143 read while its pod is deleted, and a Job gone before any code logged with the starter's
      own stop as its reason;
    - a failed create logged and pausing the launches for 60 seconds (R6,
      `test_a_failed_create_is_logged_and_ends_the_launch`).
- **A7** R19, with the file's path under the test's directory: a k8s backend whose start fails writes no file; a first
  poll that raises writes none; once the first poll has returned, the next one finds the file
  (`test_the_ready_file_once_the_first_poll_has_returned`).

Integration runs with Haiku:

- **I1** to **I4** Moved to HISTORY.md, "The integration runs' records" (GAM-294).
- **I5** (M5) I1 to I4 on k8s: [k8s](k8s.md) I7.

## Stops

- A starter that would need the database, the broker or a contract.
