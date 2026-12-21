# Operator

- **Milestone:** M7; M8 (the worker's outcome from its termination message, the start report, the finalizer); M8b
  (each job's `JobResult`, the result in the end report, a cluster whose authorization limits tokens); M9 (the
  `PlaybookRun` and `RunMessage` resources, the run controller and its call to the orchestrator, the cancel); M10 (the
  `Playbook` resource, its controller and its call to the orchestrator); M12 (the `Workspace` resource, its controller
  and its call to the orchestrator, the run's workspace label).
- **Status:** its row in [README.md](README.md) ("The specs").
- **Code:** `operator/` (a Gradle project in Java, `./gradlew check`), its image `operator/Dockerfile`, and the
  definitions of `FactoryJob`, from M8b `JobResult`, from M9 `PlaybookRun` and `RunMessage`, from M10 `Playbook` and
  from M12 `Workspace`, which fabric8's generator writes from their Java classes into `charts/factory/crds/` (R22). The
  chart's objects for it, its Deployment, ServiceAccount and Role, are [k8s](k8s.md)'s (R2, R3); the worker's Job
  template it fills is [k8s](k8s.md) R4's. The small sync call's other side is [orchestrator](orchestrator.md)'s (D36,
  R43, R44), its shapes are [contracts](contracts.md) R19's; the run call's (M9) is [orchestrator](orchestrator.md)'s
  (D45, R47 to R53), its shapes [contracts](contracts.md) R22's; the playbook call's (M10) is
  [orchestrator](orchestrator.md)'s (D51, R57 to R61), its shapes [contracts](contracts.md) R23's; the workspace call's
  (M12) is [orchestrator](orchestrator.md)'s (D56, R64 to R68), its shapes [contracts](contracts.md) R24's. The worker
  it starts: [worker.md](worker.md).

## The task

The operator starts the factory's workers. Each job attempt is a custom resource, a `FactoryJob`, which the operator
creates for a task's `PlaybookRun`, from the orchestrator's answer (M9, D26); from M7 until M9's cleanup the
orchestrator created it after it recorded the job. The operator reconciles each one:
it starts a worker's Job for it within a limit per pool, delivers the job to the worker as a file, makes a new pod for
a worker that ends before it began, writes the `FactoryJob`'s status and events, reports its start and its end to the
orchestrator, the end with the worker's outcome (M8) and the result its worker's sidecar wrote into the job's
`JobResult`, which the operator creates (M8b), and holds it with the finalizer it was created with until its end is
reported (M8); it then stays as long as its run (D36). The `FactoryJob`s waiting for a slot are the job queue
(`kubectl get fj`).
It replaces the starter (DESIGN.md "Operator"); it never touches RabbitMQ, Postgres or S3.

From M9 a task is a `PlaybookRun`, and each reply, approval or cancel a `RunMessage`, which the API or `kubectl`
creates. The operator reconciles each run: it sends the run's spec and its messages not yet recorded to the
orchestrator through the run call, whose answer says what should exist; it creates the run's `FactoryJob`s, owned by
the run, writes the run's and its messages' status, deletes a cancelled run's `FactoryJob`s at once, holds each run
with a finalizer until its deletion is recorded, and deletes each run 7 days after its last end, with all it owns
(D36). The orchestrator stays the only writer of the record, and the operator the only writer of the resources'
status.

From M10 a workspace's playbook is a `Playbook`, which a deployment applies with `kubectl` or GitOps. The operator
reconciles each one: it sends its files to the orchestrator through the playbook call, whose answer says whether they
pass the playbook checks and which version is in use; it writes that into the `Playbook`'s `Ready` condition and
status, and holds each `Playbook` with a finalizer until the orchestrator has recorded its deletion. The checks and
the record stay the orchestrator's ([orchestrator](orchestrator.md) D51); the image holds no playbooks, and the chart
installs the built-in `question`, `job`, `software-change` and `small-change` as `Playbook`s ([k8s](k8s.md) D51).

From M12 a workspace is a `Workspace`: its target repos, its context repos, its MCP catalog and its rules, which a
deployment applies with `kubectl` or GitOps. The operator reconciles each one as it reconciles a `Playbook`: it sends
its spec to the orchestrator through the workspace call, whose answer says whether it passes the orchestrator's check
and which version is in use, with that version's counts; it writes that into the `Workspace`'s `Ready` condition and
status, and holds each `Workspace` with a finalizer until the orchestrator has recorded its deletion. It also labels
each run with its task's workspace, from the run call's answer. The check and the record stay the orchestrator's
([orchestrator](orchestrator.md) D56).

## Kubernetes, JOSDK and fabric8 as found

Read in their documentation on Dec 6 2026, measured in a deployment's bucket the same day, read in the kubelet's
source on Dec 7 2026, and tried with Jobs made from a deployment's worker template on microk8s 1.36.2 on Dec 8 2026;
the facts D5, D11, D15, D16, D21 to D23 and R5's `message` and start rest on; and, for D27, fabric8's generator
annotations read in their jar on Dec 10 2026, and the definitions it wrote from them on Dec 13 2026.

- JOSDK never reconciles one resource twice at once, and it may reconcile different resources at the same time. With
  `JOSDK_WATCH_CURRENT` an operator watches only its own namespace. JOSDK's CI tests it on Java 17, 21 and 25.
- fabric8's CRD generator has a Maven plugin and no Gradle plugin; a Gradle build runs it from a task of its own build
  script, as fabric8's docs show.
- Helm installs a chart's `crds/` with the chart's first install, and never upgrades or deletes them.
- A ConfigMap holds at most 1 MiB.
- A container with `terminationMessagePolicy: FallbackToLogsOnError` that fails without writing a termination message
  gets the end of its log as its terminated `message`, at most 2,048 bytes or 80 lines (the Pod API reference).
- The kubelet, once it has stopped a pod's containers, reports each container whose status isn't terminated by then
  as terminated, exit 137, reason `ContainerStatusUnknown`, without a `startedAt`: one that never started, or one the
  container runtime lost or reports as unknown after it ran. A container it stopped after a start keeps its own
  terminated state and its `startedAt` (`TerminatePod` in `pkg/kubelet/status/status_manager.go` and
  `convertToAPIContainerStatuses` in `pkg/kubelet/kubelet_pods.go`, release 1.36). In a pod with init containers, as
  the worker's is from M8b (its sidecar), it does so for a regular container only once the pod has initialized, the
  worker's once its sidecar runs with `started` true (`hasPodInitialized`); before that the worker container keeps
  its waiting state (below), and the sidecar is the one reported `ContainerStatusUnknown`, exit 137.
- 1,057 prompts in a deployment's bucket had a median of 15.6 KB and a maximum of 60 KB; the result schemas at most
  3.2 KB.
- A container's terminated `message` is what it wrote to `/dev/termination-log`, which the worker image's user, uid
  1000, can write, and a message it wrote is kept also when it fails with `FallbackToLogsOnError`. The kubelet keeps
  a message's last 4,096 bytes, so a longer one loses its start (Dec 8 2026).
- A liveness probe that fails kills a container whose pod has `restartPolicy: Never` and doesn't restart it: the pod
  is `Failed`, its Job `Failed` with `BackoffLimitExceeded`, and the container's status shows only its exit code
  (143 after SIGTERM, 137 after the grace period's SIGKILL) and the reason `Error`; only the events say it was the
  probe. What an exec probe writes to `/dev/termination-log` is the container's message (Dec 8 2026).
- At a Job's `activeDeadlineSeconds` the Job controller deletes its pod at once: the pod's last status, with the
  message its container wrote on SIGTERM, is seen only in watch events, never in a pod that can be read afterwards
  (Dec 8 2026).
- A native sidecar, an init container with `restartPolicy: Always`, starts before the pod's containers, and the
  kubelet stops it with SIGTERM after the last of them has exited (0.26 to 0.64 seconds after, in six runs): a pod whose
  worker exited 0 and whose sidecar exited 0 on that SIGTERM is `Succeeded`, its Job `Complete`. The sidecar's status
  is in `initContainerStatuses`, the worker's stays in `containerStatuses`. At a deadline both get SIGTERM, the
  worker's container first, and the pod goes as without a sidecar (Dec 10 2026).
- Until a pod's native sidecar runs with `started` true, the pod's containers wait with the reason `PodInitializing`
  (`hasPodInitialized` in `pkg/kubelet/status/status_manager.go`, release 1.36, and a deployment's run whose sidecar's
  image couldn't be pulled, Dec 10 2026).
- The API server answers a merge patch of about 100 KB into an object in 48 milliseconds, and refuses a ConfigMap
  above 1 MiB with 422 `Invalid` (Dec 10 2026).
- fabric8 8.0.0's generator annotations hold `@ValidationRule`, a CEL rule with its message and `optionalOldSelf`,
  which may sit on a class, a field or a method (Dec 10 2026). Where the generator writes a class's rule, and what the
  API server takes there, follow.
- fabric8 8.0.0's generator writes a `@ValidationRule` on a resource's class (one extending `CustomResource`) into
  `x-kubernetes-validations` at the root of the definition's `openAPIV3Schema`, and one on its spec's class into
  `x-kubernetes-validations` on `spec`, each with its `message` (the files `make operator-crd` wrote, Dec 13 2026).
- The API server (microk8s 1.36.2) takes both rules: it refuses a run whose name isn't a UUID, and `self == oldSelf`
  on `spec` refuses a change inside a run's `template` too, though the definition keeps `template` under
  `x-kubernetes-preserve-unknown-fields` (I16, Dec 14 2026).
- fabric8 8.0.0's generator writes a `Map<String, ObjectNode>` field (Jackson 3's `ObjectNode`) as `type: object`
  with `additionalProperties: {type: object, x-kubernetes-preserve-unknown-fields: true}`, so each value is kept whole:
  R37's `mcpServers` rests on it (the `Workspace`'s generated definition, Dec 21 2026).
- fabric8 8.0.0's generator writes a definition's printer columns sorted by their JSON paths, case-insensitively,
  whatever the order of the annotations (`AbstractCustomResourceHandler.handlePrinterColumns` in its jar, Dec 21 2026).
  So `kubectl get` shows Age first, and the column lists of R4, R23, R24, R32 and R37 name the columns, not their
  order.
- fabric8 8.0.0's mock server, in CRUD mode, appends to an array on a JSON merge patch, where the API server replaces
  it (RFC 7386), so a merge patch that empties `finalizers` leaves them there; the operator writes a run's
  finalizers with a JSON Patch that replaces the list whole instead (R25, Dec 14 2026).
- fabric8 8.0.0's mock server gives a new object the `generation` 1 and raises it on a change of the spec, not on a
  write of the status or of the metadata, such as the finalizers (`PlaybookReconcilerTest`, Dec 19 2026).
- fabric8 8.0.0's client reads an object before it patches it from a text (`patch(PatchContext, String)`), so a test
  that counts an object's reads counts around its own patches (`FactoryJobReportTest`'s `patchReads`, Dec 19 2026).
- jsonschema2pojo 1.3.3's command line drops the fields a schema doesn't name, unlike its Maven plugin, unless it runs
  with `--enable-additional-properties`, which the build passes so that `RunAnswer` keeps each `job` whole (R22,
  Dec 14 2026).
- JOSDK 5.7's `getSecondaryResources` that takes an event source's name returns other primaries' secondary resources
  too, without the mappers' index (Dec 14 2026); the overload that takes the class alone goes through the index the
  secondary-to-primary mappers build, and returns only the primary's own (R25; corrected Dec 18 2026, JOSDK 5.7.0's
  sources).
- JOSDK 5.7's controller configuration takes a maximum interval (`withReconciliationMaxInterval`), after which JOSDK
  reconciles a resource that has had no event; the `FactoryJob` controller uses a minute and the run controller 10
  minutes (Christian, Dec 18 2026), and they share one retry, 2 seconds doubling to a minute, without end (R17, R27;
  the operator's code, Dec 15 2026). D35 rests on it. Its controllers are generation-aware unless configured otherwise
  (`isGenerationAware`, true in its jar, Dec 15 2026): a change of a resource that leaves its `generation`, a write of
  its status, makes no reconcile (R33).
- A `rescheduleAfter` that a reconcile returns replaces the maximum interval for its resource
  (`EventProcessor.reScheduleExecutionIfInstructed`, JOSDK 5.7.0's sources, Dec 18 2026); R26 rests on it.
- JOSDK 5.7 sends a resource that is being deleted to a plain reconciler only when that reconciler is called on every
  event (`withTriggerReconcilerOnAllEvents(true)`, which all four reconcilers' `register` use); otherwise only a
  `Cleaner` gets it, and JOSDK adds the `Cleaner`'s finalizer to every resource (`FactoryJobReconciler.register`, and
  `FactoryJobFinalizerTest`: a `FactoryJob` made without the finalizer keeps none, Dec 19 2026). R15b, R17b, D23, R31
  and R36 rest on it.

## Decisions

- **D1** An operator of runtime's own, in Java with the plain Java Operator SDK (JOSDK) on the fabric8 Kubernetes
  client, not the Quarkus Operator SDK (Christian, Dec 5 and 6 2026). Why: learning how an operator is built comes
  first; the leaner paths without one (resources read by the Python services, Kueue, Metacontroller, kro) were weighed
  and not taken.
- **D2** A `FactoryJob` per job attempt replaces the starter, and the pending ones are the job queue (Christian, Dec 5
  2026). Why: one resource per job counts nothing twice, which the starter's count of a queue's depth had to guard
  against (the starter's D3, before M7), and the queue is visible where the rest of the cluster is.
- **D3** The operator reads and writes Kubernetes objects and calls the orchestrator's small sync call, and from M9
  its run call (D28), and nothing else: no RabbitMQ, Postgres or S3. The operator creates the `FactoryJob`s, a run's
  from the orchestrator's answer (D26); before M9's cleanup the orchestrator created those of a task without a run
  (Christian, Dec 6 2026; replaces Dec 5 2026's operator that read the jobs queue). Why: one job per component, and
  the operator keeps no credential of the factory's but the sync call's token.
- **D4** The kind is `FactoryJob`, namespaced, short name `fj`, in the group and version
  `shibui-runtime.crichter.io/v1alpha1` (Christian, Dec 6 2026). Why: a domain he owns; `v1alpha1` until its shape has
  run through M9.
- **D5** `spec.job` holds the job as the orchestrator rendered it, the contracts' `ClaudeJob`, as JSON the operator
  doesn't interpret (`x-kubernetes-preserve-unknown-fields`); the fields the operator needs are copied beside it (R4)
  (Christian, Dec 6 2026). Why: the job's fields keep their one home, `contracts.py`, with no second copy in Java. A
  job spec is at most 256 KiB ([api](api.md) D22), so the resource and its ConfigMap keep a wide margin below a
  ConfigMap's 1 MiB.
- **D6** A job's spec has three copies, each with one role, each written once: Postgres's is the record, the
  `FactoryJob`'s the request to run it, the ConfigMap the delivery to the pod (Christian, Dec 6 2026). A retry is a new
  attempt, so a new `FactoryJob` ([orchestrator](orchestrator.md) R29). Why: each copy has its own reader, Postgres the
  factory's history, the resource the operator and `kubectl`, the ConfigMap the worker, which has no token to read the
  resource.
- **D7** A worker that ends before it began the job gets a new pod after a pause of 60 seconds, at most 10 times; then
  the `FactoryJob` fails, and the orchestrator fails its job (Christian, Dec 6 2026; replaces the starter's R6 and D9,
  before M7: "the message stays queued for the next worker", which had no cap). The operator tells such an end by the
  worker's exit code, 3 ([worker](worker.md) R22), or by a container that never started; any other end, an exit 1 or a
  kill included, may come after the worker began the job, and a new pod would run the job twice. A start the cluster
  refuses (R10) counts as such an end, the same pause and the same 10 times (Christian, Dec 18 2026). Why: a refusal
  left the `FactoryJob` `Pending` and tried it again every 60 seconds for ever, while its task stayed `running` and
  nobody was asked; accepted: a cluster that refuses for longer than about 10 minutes, such as one with a used-up
  quota, fails the job instead of keeping it waiting.
- **D8** A finished Job is kept for its log until the template's TTL deletes it, an hour after it ended
  ([k8s](k8s.md) R4), also one that ended before it began the job, whose log says why its configuration check failed;
  only a Job whose pod never started is deleted (Christian, Dec 7 2026; the rule of the starter's D5, before M7, kept).
  Nothing follows a worker's log into the operator's (it replaces the starter's R5 and R14, before M7): `kubectl logs`
  reads it.
- **D9** A job's deadline is its Job's `activeDeadlineSeconds`, 4.5 hours by default, which Kubernetes enforces
  (Christian, Dec 6 2026; replaces the starter's D8, before M7: its stop of its own with a backstop 5 minutes later).
  Why 4.5: the API refuses a job longer than 3 hours ([api](api.md) R5), so a job in a repo without context repos fits
  even at every limit: its five setup commands at [worker](worker.md) D19's 15 minutes, 3 hours of run, two stop grace
  periods, the uploads' retries and the handover's 630 seconds ([worker](worker.md) R39) come to about 4 hours 28
  minutes; each context repo's setup commands ([worker](worker.md) R33) add to that sum.
- **D10** At most `operator.maxRunning` `FactoryJob`s of a pool are `Starting` or `Running`, 4 by default, the
  starter's limit before it ([k8s](k8s.md) D35); the oldest `Pending` one takes the next slot (Christian, Dec 6 2026).
  Only the pool `default` exists until M6.
- **D11** The limit holds when JOSDK reconciles several `FactoryJob`s at the same time (Christian, Dec 7 2026). Why:
  two reconciles that each count the pool's `FactoryJob`s from the cache could both take the last slot.
- **D12** The workers run the chart's image, `<image.repository>:<image.tag>`, given to the operator as a setting
  (R1), so a deploy still moves the control plane and the workers together (the design, Christian, Dec 6 2026; it
  replaces [k8s](k8s.md) D10's "the starter's own image": the operator runs a Java image of its own).
- **D13** One replica, a Deployment, with leader election through a Lease, so a second pod, at a rollout or by hand,
  is a standby that reconciles nothing (Christian, Dec 6 2026). Why: JOSDK has leader election, so the operator needs
  none of [k8s](k8s.md) D23's StatefulSet.
- **D14** The operator reports each `FactoryJob`'s end to the orchestrator through the small sync call
  ([orchestrator](orchestrator.md) D36), and retries until the orchestrator answers that it has recorded it. The
  `FactoryJob`'s status owns where the pod is, Postgres owns what the job achieved: the operator never writes Postgres
  or a result, and the orchestrator never writes a `FactoryJob`'s status (Christian, Dec 6 2026). The call can wait
  for the orchestrator's lock, held by a decision for about two minutes at most ([orchestrator](orchestrator.md) D13),
  so its timeout allows for that (Christian, Dec 7 2026).
- **D15** The definition is generated from the Java classes, committed in the chart's `crds/`, and checked for
  staleness in CI; the chart's definitions are applied before each upgrade, as [RUNTIME.md](../RUNTIME.md) ("The
  chart's definitions") and [k8s](k8s.md) R11 say, since Helm installs `crds/` only with a release's first install and
  never upgrades it (Christian, Dec 6 2026).
  Installing it needs rights on the whole cluster, not only on the release's namespace; [k8s](k8s.md) D1 counts it as
  no change to the cluster's configuration. Since it is applied before the deploy that needs it, while the
  orchestrator and the operator of the deploy before still run, a changed definition keeps that orchestrator's
  `FactoryJob` and that operator's status writes valid: a field it adds stays optional until the running orchestrator
  and operator send it (R4's "every field required" holds for M7's own fields), and a field leaves the definition one
  deploy after they stopped sending it (proposed, Dec 7 2026). Why: [orchestrator](orchestrator.md) R20 fails a job
  whose `FactoryJob` the cluster refuses, and a refused status write stalls the operator's view of its `FactoryJob`s.
- **D16** Gradle and Java 25, with 21 as the fallback; fabric8's CRD generator runs from a task of the build script;
  the operator's checks run in a CI job of their own, not in `make check` (Christian, Dec 6 and 7 2026). Why: a change
  to the Python parts then doesn't build the Java, and the reverse; a job that changes `operator/` runs
  `./gradlew check` itself, with the image's JDK ([worker](worker.md) D44).
- **D17** Unit tests of the reconciler against fabric8's mock server, in its CRUD mode, in M7; an end-to-end test on a
  kind cluster later (Christian, Dec 6 2026). Why: the mock server runs in CI's job without a cluster, as the Python
  suite runs offline; a kind cluster in CI is more than M7 needs.
- **D18** Replaced by D36 (Dec 20 2026).
- **D19** `./gradlew check` runs the operator's static checks beside its tests, each tool at a fixed version: Spotless
  with palantir-java-format at 120 columns, javac's `-Xlint:all -Werror`, Error Prone with its default checks, a JaCoCo
  report without a threshold, Gradle's dependency locking and its dependency verification by SHA-256
  (`operator/gradle/verification-metadata.xml`); the sync call's generated classes (R22) are left out of Spotless,
  Error Prone and `-Werror`. The root `Makefile` runs the operator's commands: `make operator-check` (`./gradlew
  check`), `make operator-format` (`./gradlew spotlessApply`) and `make operator-crd` (R22), none of them in
  `make check` or `make init` (Christian, Dec 7 2026). Why: the Java gets the same gates as the Python, and the root
  Makefile stays the one place commands run from.
- **D20** The build resolves from Google's mirror of Maven Central,
  `https://maven-central.storage-download.googleapis.com/maven2/`, before Maven Central, and the plugins' markers
  (`*.gradle.plugin`) only from the Gradle Plugin Portal, which also serves the plugins the mirror doesn't have
  (Christian, Dec 7 2026). Why: every build of the operator starts with an empty Gradle cache (CI's job `operator`,
  the image's build in CI's job `build`, a factory job), and on Dec 7 2026 Maven Central answered two of CI's
  `operator` jobs on GitHub's shared runners with 429 Too Many Requests, after Gradle's own retries. The mirror serves
  Maven Central's files, which `gradle/verification-metadata.xml` checks by SHA-256 (D19), so it can't change what
  resolves. The Portal writes its own markers, and Maven Central's copy of Spotless's differs from the one the
  metadata pins, so a marker never comes from the mirror. Maven Central serves only what the mirror answers "not
  found"; an error of the mirror fails the build, as Maven Central's 429 did, and Gradle doesn't fall through to the
  next repository (checked Dec 7 2026), accepted.
- **D21** (M8) The operator reads the worker container's terminated `message` as a `JobOutcome`
  ([contracts](contracts.md) D19), and puts one that is an outcome into the status and the report; anything else, the
  end of a log, a cut message or a partial outcome, is no outcome, and stays the `message`. A message is an outcome
  when it reads as the class generated from `JobOutcome`'s schema (R22), has `version` 1, a JSON number equal to 1 in
  the message itself, as the orchestrator's model takes it (`1`, `1.0` or `1e0`; the generated class alone would also
  read `1.7` or `"1"` as 1, which that model refuses; `true`, which it takes as 1, is no number, and the worker writes
  `1`), and a `state`, and has its state's fields, not null: `reason` and `detail` for a `failed`, `session_id`,
  `num_turns` and `duration_s` for a `finished` ([contracts](contracts.md) D19). The schema's other rules (a
  `FailureReason` it doesn't know, the hash's pattern, a negative cost) only the orchestrator checks, which takes a
  report whose outcome breaks one without the outcome ([orchestrator](orchestrator.md) R44), so a `reason` the
  operator doesn't know is still an outcome (Christian, Dec 9 2026; it replaces Dec 8 2026's validation with the
  generated classes, which took a value it doesn't know for no outcome). The liveness probe's marker,
  `{"reason":"Hung"}` ([k8s](k8s.md) R4), gives the reason `Hung` (Christian, Dec 8 2026). Why: the orchestrator takes
  a job's end from the outcome ([orchestrator](orchestrator.md) R44), and without the marker a probe's kill shows in
  the status only as an exit code and `Error` (as found). Pydantic writes every optional field, `reason` included, as
  `anyOf` with null, which the generated class types as an untyped object, so it can't refuse a value it doesn't know;
  the orchestrator ships in the worker's image and knows every value a worker sends; and an operator older than the
  worker during a rollout no longer drops a valid outcome.
- **D22** (M8) The operator reports a job's start once its worker container is ready, which the worker's ready file
  and the template's readiness probe give ([worker](worker.md) D46), not once the container has started
  (Christian, Dec 8 2026). Why: a ready container has passed the worker's configuration check, so no pre-start end
  follows it (R11). Until M9 the orchestrator also repeated a cancelled task's `cancelled` at the start, which the
  worker heard only once it had subscribed; a cancel deletes a run's `FactoryJob`s instead (D29), and the repeat and
  the subscription went at M9's cleanup ([worker](worker.md) D51).
- **D23** (M8) A finalizer holds each `FactoryJob` until its end is reported; a `FactoryJob` deleted before its end has
  its Job deleted and is reported `Deleted`, and its job fails without a retry ([orchestrator](orchestrator.md) R44). No
  finalizer holds a worker's pod (Christian, Dec 8 2026). Why: a `FactoryJob` deleted by hand or, from M9, with its
  run, still reaches the record; a finalizer on the pod would keep the message a worker writes at its
  deadline (as found), at the price of a second finalizer to remove on every path, and the Job's `DeadlineExceeded` says
  enough. From Dec 18 2026 the finalizer holds each `FactoryJob` the operator creates (R28), and the operator no longer
  adds it to one without it (Christian): one made by hand without it isn't held (R17b).
- **D24** (M8b) A job's structured result reaches the operator as a `JobResult`, a resource of the factory's own in
  `FactoryJob`'s group and version (D4), namespaced, short name `jr`, whose `spec.result`, a string, is `result.json`'s
  text, which the worker's sidecar writes ([worker](worker.md) D49). The operator creates it empty before a
  `FactoryJob`'s first Job, named after the `FactoryJob` and owned by it (R8), reads it at the end and sends its text in
  the end report (R17; [contracts](contracts.md) D23), and leaves its check against the outcome's hash to the
  orchestrator ([orchestrator](orchestrator.md) R46). Its definition is generated, committed and applied as
  `FactoryJob`'s (D15) (Christian, Dec 9 and 10 2026). Why: the orchestrator decides without S3 (DESIGN.md "A job's
  start, liveness and end"); the operator, not the sidecar, creates it, so that it outlives the worker's Job, which
  goes an hour after its end (D8); and a kind of its own, not a ConfigMap, so that the workers' Role may patch results
  and nothing else ([k8s](k8s.md) D42).
- **D25** (M8b) The operator starts only on a cluster whose authorization limits what a token may do: it refuses to
  start when it may read the Secrets of its namespace, which its Role doesn't grant (R2a) (Christian, Dec 10 2026). It
  reverses [k8s](k8s.md) D1's "nor its authorization" for the factory. Why: from M8b each worker's pod holds a token
  in its sidecar, beside job code ([k8s](k8s.md) D42), and where authorization allows everything that token can do
  anything; with RBAC on the check costs one call at the start.
- **D26** (M9) A second controller reconciles each `PlaybookRun` (R23), with its `RunMessage`s (R24) and its
  `FactoryJob`s as secondary resources (R25), and the operator creates a run's `FactoryJob`s from the orchestrator's
  answer, owned by the run (R28); the `FactoryJob` controller (R4 to R19) stays as it is (Christian, Dec 10 2026). It
  replaces D3's "the orchestrator creates the `FactoryJob`s"; since M9's cleanup the orchestrator creates none
  ([orchestrator](orchestrator.md) D49). Why: a
  task from the API and one from `kubectl apply` take one path, the orchestrator becomes a decision service without
  Kubernetes access ([orchestrator](orchestrator.md) D45), and deleting a run deletes what it owns.
- **D27** (M9) The kinds `PlaybookRun`, short name `pbr`, and `RunMessage`, short name `rmsg`, namespaced, in
  `FactoryJob`'s group and version (D4); one kind of message, whose `type` is `reply`, `approval` or `cancel`. A run's
  name is its task's ID and a message's name the message's ID, each a UUID, which the definitions require, and the
  spec of either can't change after its creation, by a CEL rule (`self == oldSelf`) the definitions carry (R23, R24)
  (Christian, Dec 10 2026). Why: the API names a run or a message after the client's `request_id`
  ([api](api.md) R27, R28), so the record's IDs, [api](api.md) R25's repeats, the Linear adapter's lookup of its own
  writes and the inputs' S3 keys stay as they are; one kind, since a kind per type would only let Kubernetes' RBAC
  tell who may reply from who may approve, and the factory has one user; an unchangeable spec, since an input is
  recorded once and a changed spec would change nothing. Not taken: the run's `metadata.uid` as the task's ID, which
  leaves names free but tells the API the ID only after the create, too late for the task's files' keys.
- **D28** (M9) The operator sends each run to the orchestrator through a call of its own, `POST /runs/<name>/sync`
  (R27; [orchestrator](orchestrator.md) R47), beside the per-job call (R17, R17a), which stays as it is; while the
  answer says `deciding`, it reconciles the run again after 2 seconds, JOSDK's `rescheduleAfter` (Christian, Dec 10
  2026). Why: M8's and M8b's reports, finalizer and result stay untouched; the call waits for the orchestrator's lock,
  which a decision holds ([orchestrator](orchestrator.md) D13), so a call made during a decision returns right after
  it, and neither a long poll nor an event source of the operator's own is needed; a job's end reaches its run through
  its `FactoryJob`'s `Reported` condition, a change of a secondary resource (R25).
- **D29** (M9) A run with a `RunMessage` of `type` `cancel` has its `FactoryJob`s deleted at once, before the
  orchestrator records the cancel, and gets no `FactoryJob` unless the orchestrator refuses that cancel (R30)
  (Christian, Dec 10 2026). Each is
  reported as R15b says; its worker stops on SIGTERM ([worker](worker.md) D50, R41), and the orchestrator fails a
  cancelled task's job reported `Deleted` with `cancelled` ([orchestrator](orchestrator.md) D48). It replaces, for a
  task with a run, the `cancelled` the orchestrator repeats at a job's start (D22). Why: a cancel works while the
  orchestrator is down, and the worker needs no status event to stop.
- **D30** (M9) Each `PlaybookRun` carries the finalizer `shibui-runtime.crichter.io/record` until the orchestrator has
  recorded its deletion (R31): a run deleted before its task ended has its `FactoryJob`s deleted, and the orchestrator
  cancels the task ([orchestrator](orchestrator.md) R52) (Christian, Dec 10 2026). Why: without it a deleted run's
  task would stay `running` or `waiting` in the record for good, and a decision due could start a job whose
  `FactoryJob` nobody creates; D23 holds a `FactoryJob` the same way.
- **D31** Replaced by D36 (Dec 20 2026).
- **D32** (M10) A workspace's playbook is a `Playbook`, namespaced, short name `pb`, in `FactoryJob`'s group and
  version (D4), named like the playbook; its spec, `files`, maps each file name of the playbook's folder to its text
  ([playbooks](playbooks.md) R1), and may change, each change raising its `generation` (R32). The definition puts no
  rule on its name, its keys or its size: [playbooks](playbooks.md) R1's name pattern and R5's checks stay the
  orchestrator's ([orchestrator](orchestrator.md) R58), so a name Kubernetes takes and R1 doesn't (one with a `.`) is
  `Ready` false, not refused at its creation (Christian, Dec 15 2026). Why: the checks keep one home, in Python, where
  the loader, `srt conf check` and the playbooks' tests use them; the largest playbook folder is 76 KB (Dec 15 2026), a
  small object for the API server (as found: a merge patch of about 100 KB answered in 48 milliseconds). The built-in
  playbooks the chart installs as `Playbook`s ([k8s](k8s.md) D51) are reconciled like any other (D33); the image holds
  none.
- **D33** (M10) A third controller reconciles each `Playbook` (R33) and sends its files to the orchestrator through a
  call of its own, `POST /playbooks/<name>/sync` (R34; [orchestrator](orchestrator.md) R57), beside the per-job call
  and the run call; it writes the answer into the `Playbook`'s `Ready` condition and status (R35), and a call that
  fails is retried as the run call's (R27), the status left as it was (Christian, Dec 15 2026). Why: the orchestrator
  checks a playbook with the loader it decides with and records its version ([orchestrator](orchestrator.md) D51), so
  a playbook needs no ConfigMap, mount or restart, and one path serves everything the operator reconciles; a status
  left as it was while the orchestrator is down shows the last answer, not a guess.
- **D34** (M10) Each `Playbook` carries the finalizer `shibui-runtime.crichter.io/record`, a run's (D30), until the
  orchestrator has answered the call that says it is deleted (R36) (Christian, Dec 15 2026). Why: without it a delete
  never reaches the orchestrator, which would keep the playbook in use, so a deleted playbook would still take new
  runs ([orchestrator](orchestrator.md) R61). A finalizer removed by hand leaves the playbook in use (Not in scope).
- **D35** (M10) The `Playbook` controller reconciles each `Playbook` at least every 10 minutes (its maximum interval, as
  found), so each one's call is made again without a change (Christian, Dec 15 2026). Why: the orchestrator checks the
  record's playbooks again at its start and skips one that its new image refuses by a check made stricter
  ([orchestrator](orchestrator.md) R62); the next call brings `Ready` false within 10 minutes, at one call per
  `Playbook` every 10 minutes.
- **D36** (M9) A run and all it owns have one lifetime: the operator deletes a `PlaybookRun` 7 days after its last end,
  whether `Done`, `Failed`, `Cancelled` or `Refused`, which its condition `Ended` holds (R29), and Kubernetes deletes
  its `RunMessage`s and `FactoryJob`s by their owner references, each `FactoryJob` with its ConfigMap and its
  `JobResult` (R18, R26, R31). A `FactoryJob` has no lifetime of its own; a worker's Job still goes an hour after its
  end (D8). A reply that sets the run going again restarts the 7 days, which count from its next end; only an ended run
  is deleted, and one that waits for an answer stays, however old; a run that ended before Dec 20 2026, whose end the
  cluster doesn't hold, counts from the first reconcile that finds it ended. The 7 days are fixed in the operator's
  code, without a chart value. The record in Postgres stays for every task; once the run is gone, the API refuses a
  reply ([api](api.md) R28), and a new task is the way on. A reply the API creates in the moment the operator deletes
  the run is accepted as lost: the deletion's call brings it, and the orchestrator takes it and then records the task
  `cancelled` ([orchestrator](orchestrator.md) R52). A cancelled run's `FactoryJob`s still go at the cancel (R30), and
  one made by hand without a run the operator never deletes (Christian, Dec 20 2026). It replaces D18, a `FactoryJob`
  deleted a day after its report, and D31, under which the operator deleted no run or message. Why: 56 ended runs had
  piled up in a deployment in six days (Dec 20 2026), and the factory is to clean up after itself; the race needs a
  reply 7 days after the end, between the delete and the orchestrator's answer to its call: seconds, or as long as the
  orchestrator is away.
- **D37** (M12) A workspace is a `Workspace`, namespaced, short name `ws`, in `FactoryJob`'s group and version (D4),
  named like the workspace; its spec holds `repos`, the repos a task may target, each with its `url`, its `context`,
  the names of the repos a job there reads beside its clone, and its `mcpServers`, the names of the catalog's servers
  every job there gets; `contextRepos`, the repos only read in this workspace, each with its `url`; `mcpServers`, the
  catalog, each entry as Claude Code's `--mcp-config` takes it, a secret named by a variable
  ([worker](worker.md) D31); and `rules`, the workspace's rules (R37). A context repo is an object with its `url`, as a
  target is, so that a field added to either later breaks no spec. The spec may change, each change raising its
  `generation`. The definition gives the fields their JSON types and requires `spec.repos`, each repo's `url` and each
  context repo's `url`, and puts no other rule on the spec or the name: no pattern, no minimum, no size. Every other
  rule is the orchestrator's check ([orchestrator](orchestrator.md) R65), so a name or a spec that Kubernetes takes and
  the check doesn't is `Ready` false, not refused at its creation (Christian, Dec 20 2026). Why: the check keeps one
  home, in Python, where `srt conf check` runs it too ([clients](clients.md) D23); a changed workspace needs no deploy
  of the chart and no restart ([orchestrator](orchestrator.md) D56), and `kubectl get ws` shows every workspace with
  what it holds.
- **D38** (M12) A fourth controller reconciles each `Workspace` (R38) as the `Playbook` controller reconciles a
  `Playbook` (D33 to D35): it holds it with the finalizer `shibui-runtime.crichter.io/record` until the orchestrator
  has answered the call that says it is deleted (R41), sends its spec through a call of its own,
  `POST /workspaces/<name>/sync` (R39; [orchestrator](orchestrator.md) R64), beside the other three, writes the answer
  into the `Workspace`'s `Ready` condition and status (R40), retries a call that fails as the run call's (R27), the
  status left as it was, and reconciles each `Workspace` at least every 10 minutes, its maximum interval, so that its
  call is made again without a change (Christian, Dec 20 2026). Why: one path serves everything the operator
  reconciles, and the orchestrator checks and records every version ([orchestrator](orchestrator.md) D56); without the
  finalizer a delete would never reach the orchestrator, whose repos of that workspace would keep taking tasks; the
  next call brings `Ready` right within 10 minutes when a new image's stricter check skips a recorded workspace at the
  orchestrator's start ([orchestrator](orchestrator.md) R69) and when another workspace's change or delete frees a
  target this one names ([orchestrator](orchestrator.md) R65, a moved repo), at one call per `Workspace` every 10
  minutes.
- **D39** (M12) Each run carries the label `shibui-runtime.crichter.io/workspace`, the name of its task's workspace,
  which the operator takes from the run call's answer ([contracts](contracts.md) R22, [orchestrator](orchestrator.md)
  R71) and sets on the run alone (R42) (Christian, Dec 20 2026). Why: k9s's Enter on a workspace then lists its runs,
  and from there their `FactoryJob`s and pods ([OVERVIEW.md](../OVERVIEW.md)); the repo says which workspace a task is
  in, so a run's spec gains no field; one patch per run, of an object the operator patches already ([k8s](k8s.md) R2).

## Requirements

### Start

- **R1** Configured by the environment: `FACTORY_WORKER_IMAGE` (the workers' image, D12), `FACTORY_K8S_JOB_TEMPLATE`
  (the path of the worker's Job template, [k8s](k8s.md) R4), `FACTORY_ORCHESTRATOR_URL` (the sync call's base,
  `http://orchestrator:8020`), `FACTORY_OPERATOR_TOKEN` (the sync call's token, [k8s](k8s.md) R9), all four required;
  `FACTORY_OPERATOR_MAX_RUNNING` (D10, default 4) and `FACTORY_OPERATOR_DEADLINE_S` (D9, default 16,200). Its
  namespace is its pod's, and it watches only that one (`JOSDK_WATCH_CURRENT`). A variable missing, empty or not a
  positive number where one is asked fails the start with a non-zero exit, the message naming the variable and never
  the token's value. So does a `FACTORY_OPERATOR_TOKEN` with a character an HTTP header can't hold: anything but
  visible ASCII, U+0021 to U+007E, such as a line feed, a carriage return, a tab, a space, another control character
  or a non-ASCII one (Christian, Dec 18 2026); a bearer token (RFC 6750) never holds a space.
- **R2** At start it reads the template once: a file that is missing, isn't one Job, or doesn't set
  `automountServiceAccountToken: false` in its pod's spec ([k8s](k8s.md) D8) fails the start with a non-zero exit;
  from M8b so does one in which a container other than the init container `result-sidecar` mounts a volume whose
  `projected` sources include a `serviceAccountToken` ([k8s](k8s.md) D42). A template without the sidecar is valid. A
  change to the template takes effect when the operator restarts, which the chart's checksum annotation brings
  ([k8s](k8s.md) D35).
- **R2a** (M8b, D25) After R2 and before its leader election (R19), the operator creates a `SelfSubjectAccessReview`
  for `get` on `secrets` in its namespace. An answer with `allowed` true fails the start with a non-zero exit and a
  message saying that the cluster lets the operator read Secrets its Role doesn't grant, so a worker's sidecar token
  would reach beyond its Role ([k8s](k8s.md) D1, D42); a review that fails (no answer within 30 seconds, a refusal)
  fails the start too, and k8s restarts the pod.
- **R3** Once its start has succeeded (R1, R2, from M8b R2a), it answers `GET /ready` on port 8080 with 200, the
  chart's readiness probe ([k8s](k8s.md) R3); before that nothing listens on the port. A standby (R19) is ready too.

### The resource

- **R4** A `FactoryJob` (D4) has the `status` subresource and the printer columns Task, Job, Attempt, Repo, Phase and
  Age. Its name is `<job id>-a<attempt>`. Its spec, every field required:
  - `job`: the job spec, an object kept whole (D5), which the definition keeps under
    `x-kubernetes-preserve-unknown-fields`;
  - `taskId`, `jobId`, `attempt`, `repo` and `pool`: the job's `task_id`, `job_id`, `attempt`, `repo` and `pool`.
- **R5** Its status, which only the operator writes: `phase`; `jobName` and `podName`, its current Job and pod;
  `startedAt` and `finishedAt`, when its worker container started and when the `FactoryJob` ended; `exitCode` and
  `reason`, one word, and `message`, the text (R10 to R15b): the worker container's terminated `message`, which the
  template's `FallbackToLogsOnError` fills with the end of its log when it fails ([k8s](k8s.md) R4), or the
  operator's own where these requirements give one, and from M8 only when it isn't the worker's outcome (D21);
  `restarts`, the pods made again (R11, R12) and the refused starts (R10); from M8 `outcome`, the worker's
  `JobOutcome` (D21), an object the definition keeps under `x-kubernetes-preserve-unknown-fields`;
  `observedGeneration`; and `conditions`, among them `Reported` (R17) and from M8 `StartReported` (R17a). The phases:
  - `Pending`: no Job of its current pod exists, while it waits for a slot (R6) or for the pause (R7);
  - `Starting`: its Job exists and the worker container hasn't started;
  - `Running`: the worker container has started;
  - `Succeeded`: the worker exited with 0, and its Job didn't pass its deadline (R15);
  - `Failed`: any other end (R13 to R15a).

  A worker container has started when its status has a `startedAt` (running, or terminated after a start), or once
  the `FactoryJob`'s status has a `startedAt`, which the operator writes when it first sees one and R9 clears for each
  new Job. A container the kubelet stopped before it started shows terminated without one (as found), which isn't a
  start, as the starter told them apart; one the container runtime lost after it ran shows the same, and the recorded
  `startedAt` keeps it started.

### Admission

- **R6** For each pool, while fewer than `FACTORY_OPERATOR_MAX_RUNNING` of its `FactoryJob`s are `Starting` or
  `Running`, the operator starts its oldest `Pending` one, by creation time, then by name (creation time has
  one-second resolution). The limit holds when several `FactoryJob`s are reconciled at once (D11): a pool never has
  more `Starting` and `Running` `FactoryJob`s than the limit, also when more `Pending` ones than it allows are created
  at once. A slot that frees is taken within 5 seconds, and a new `FactoryJob` that finds a slot free is started
  within 5 seconds.
- **R7** The pause: after a pre-start end (R11, R12), a refused start (R10) of the ConfigMap's create, from M8b the
  `JobResult`'s, or the Job's among them (Christian, Dec 18 2026),
  the operator creates no Job, for any `FactoryJob`, for 60 seconds, logged and with an event naming the cause and the
  pause. The pause is held in the operator's memory, so a restart ends it: a restarted operator may start Jobs before
  the 60 seconds are over.

### Starting a `FactoryJob`

- **R8** Before its first Job, the operator creates a ConfigMap named after the `FactoryJob`, owned by it, with one key,
  `job.json`: `spec.job` as JSON. A ConfigMap that exists already, its own from an earlier reconcile, is used as it is.
  From M8b (D24), after the ConfigMap and before its first Job, it creates the `JobResult` named after the
  `FactoryJob`, owned by it, without a `result`; one that exists already is used as it is, whatever it holds.
- **R9** Each pod's Job is the template (R2) with:
  - the name `factory-worker-<FactoryJob name>-<restarts>`, so a create the operator repeats gets "already exists"
    and makes no second Job;
  - an owner reference to the `FactoryJob`, with `controller: true`;
  - the labels `shibui-runtime.crichter.io/factoryjob`, `shibui-runtime.crichter.io/task` and
    `shibui-runtime.crichter.io/job`, the `FactoryJob`'s name and its `taskId` and `jobId`, on the Job and its pod,
    beside the template's ([k8s](k8s.md) R4);
  - the image `FACTORY_WORKER_IMAGE` (D12), on the worker's container and, from M8b, on every init container of the
    template (the sidecar, [k8s](k8s.md) R4);
  - `activeDeadlineSeconds` of `FACTORY_OPERATOR_DEADLINE_S` (D9);
  - the ConfigMap (R8) as a volume, mounted read-only at `/opt/factory/job/`, and the variable
    `FACTORY_JOB_FILE=/opt/factory/job/job.json` ([worker](worker.md) R5).

  It records the Job's name in the status, clears `podName`, `startedAt`, `reason`, `message`, `exitCode` and, from
  M8, `outcome`, so that a new pod's status never carries an earlier pod's outcome (R13 takes the last end's `reason`
  and `message` at that end), and moves the `FactoryJob` to `Starting`.
- **R10** A refused start: the cluster answers the ConfigMap's create (R8), from M8b the `JobResult`'s (R8), or the
  Job's (R9) with a 4xx status other than 409 (R8's or R9's "already exists") and 429. It is a pre-start end (D7;
  Christian, Dec 18 2026): the `FactoryJob` goes back to `Pending` with `restarts` one up, `reason` `Refused` and as
  `message` what was refused and why, the object, the HTTP code and the API server's message (such as
  `the cluster refused to create the Job factory-worker-<name>-0: 422 <message>`, or `the ConfigMap <name>`,
  `the JobResult <name>`), without `exitCode` or `outcome`; a Warning event `Refused` with that `message`; and the
  pause (R7), whose Warning event `Paused` names it. No `Restarting` event, since no pod was made. As for R11's and
  R12's ends, the status write runs under the launches' lock with the pause, and the reconcile is checked again. A
  `FactoryJob` without a status gets one with `restarts` 0 first. Its next start makes the Job of the new `restarts`
  (R9); its ConfigMap and its `JobResult` keep their names, and R8's "already exists" holds for them. With 10
  restarts behind it, R13 fails it. `Refused` is the reason of a `Pending` `FactoryJob` only, never reported (R17). A
  429, a 5xx or no answer is no refusal: the reconcile fails and is retried, without the pause or an event, and
  `restarts` stays as it is.

### Watching a `FactoryJob`

- **R11** A pre-start end: the worker exits with 3 (its configuration check, [worker](worker.md) R2). The
  `FactoryJob` goes back to `Pending` with `restarts` one up, `reason` `ConfigurationCheck`, the container's
  `message` (R5), an event, and the pause (R7); the ended Job stays for its log (D8). Its next pod gets a Job of the new
  `restarts` (R9).
- **R12** A Job whose worker container never started (R5) is a pre-start end as in R11, with `reason` `NotStarted`:
  one that ended (its `Failed` condition set) while its pod shows the worker container not started (no status,
  waiting, or terminated without a start) or no pod is left (a pod evicted or rejected before the container started,
  or one no node took), and one whose worker container hasn't started 5 minutes after the Job's creation (its image
  can't be pulled, no node takes the pod, or the Job made no pod), which the operator deletes in the foreground after
  it has written `reason` `NotStarted` and the `message` below into the status, its end taken once the Job is gone, so
  that an operator restarted during the delete finishes R12 rather than apply R15a, unless R15a's exception for a
  started container holds. Its `message` is the worker container's waiting reason (such as `ImagePullBackOff`; when
  that is `PodInitializing`, which it shows while its pod's sidecar hasn't started, as found, the first entry of the
  pod's `initContainerStatuses` that waits with a reason, as `<name>: <reason>`, such as
  `result-sidecar: ImagePullBackOff`, if there is one), its terminated reason (such as `ContainerStatusUnknown`), the
  pod's reason (such as `Evicted`), the reason of the pod's `PodScheduled` condition (such as `Unschedulable`), or "no
  pod".
- **R13** A pre-start end (R11, R12), from Dec 18 2026 a refused start too (R10), when `restarts` is 10 already fails
  the `FactoryJob`, with `reason` `TooManyRestarts` and as `message` the last end's `reason` and `message` (for a
  refusal `Refused: the cluster refused to create …`, with the API server's message), and R16's Warning event
  `Failed`, `TooManyRestarts after <reason>`: at most 10 new starts after the first (D7).
- **R14** An exit with 2 (the job file doesn't validate, [worker](worker.md) R6) fails the `FactoryJob` with `reason`
  `InvalidJobFile` and the container's `message` (R5), which ends with the validation's errors the worker logged; no
  new pod.
- **R15** Any other end, no new pod:
  - a Job whose `Failed` condition is `DeadlineExceeded`: `Failed`, `reason` `DeadlineExceeded`, whatever its container
    left (its exit code kept when there is one);
  - otherwise an exit with 0: `Succeeded`, `reason` `Completed`;
  - otherwise, from M8, a terminated `message` that is the liveness probe's marker (D21): `Failed`, `reason` `Hung`,
    with the exit code;
  - otherwise `Failed`, with the exit code when there is one, and `reason` `OOMKilled` when the container's terminated
    reason is that, else `Error`; a reason Kubernetes gives other than these (the container's, or the Job's `Failed`
    condition's, such as `BackoffLimitExceeded`) goes first into `message`. So `reason` is always one of the contracts'
    ([contracts](contracts.md) R19).
- **R15a** A `Starting` or `Running` `FactoryJob` whose current Job is gone, or being deleted, before the operator saw
  it end (deleted by hand or by another controller, or by its TTL while the operator was down): `Failed`, `reason`
  `JobGone`, `message` "the Job was deleted before its end was seen", no new pod, since its worker may have started
  (D7). Gone means that the API server answers 404 for the Job's name, not that the informer's cache has no entry yet
  for a Job the operator has just created. An end that a Job being deleted still shows is taken as R11 to R15 say. R12's
  own delete, which `reason` `NotStarted` on a `Starting` `FactoryJob` marks (R9 clears it for every new Job), is set
  aside: it ends as R12 says, whatever its Job shows meanwhile, unless its worker container has started (R5): the
  `FactoryJob` is then `Running`, and its end is taken as for any Job being deleted (above). From M8, a `FactoryJob`
  that is being deleted itself is set aside too: its Job's delete is its own, and it ends as R15b says.
- **R15b** (M8, D23) A `FactoryJob` with the finalizer (R17b) being deleted (its `deletionTimestamp` set) before it
  ended is never started (R6): the operator deletes its current Job, when there is one, in the foreground, and once
  the Job is gone the `FactoryJob` is `Failed`, `reason` `Deleted`, `message` "the FactoryJob was deleted before its
  end", no new pod.
  While it is being deleted, only an end that carries the worker's outcome (D21) is taken as R13 to R15 say; any
  other end, a pre-start end included, is `Deleted`: the delete itself stops the worker with SIGTERM, and it ends
  with exit 143 and no outcome.
  A `FactoryJob` deleted after it ended keeps its end. Either way its end is reported (R17), then its finalizer
  removed (R17b).
- **R16** Every change of phase, every new pod and every end has an event on the `FactoryJob`. A Job or pod that the
  cluster's TTL or anyone else deleted after the `FactoryJob` ended changes nothing.

### The report

- **R17** Once a `FactoryJob` has `Succeeded` or `Failed`, the operator sends its end to the orchestrator,
  `POST <FACTORY_ORCHESTRATOR_URL>/jobs/<name>/observed` with the header `Authorization: Bearer <token>` and the
  contracts' `JobObserved` ([contracts](contracts.md) R19): its phase, exit code, `reason` (R13 to R15b), `message`
  and `restarts`, and from M8, each when there is one, `outcome` (D21), `pod`, its last pod's name, and `started_at`,
  that pod's worker container's `startedAt`; and from M8b `result` ([contracts](contracts.md) D23): for an end whose
  `outcome` is a `finished` with `result_sha256`, the operator gets the `FactoryJob`'s `JobResult` (D24) from the API
  server, not from a cache, before each try of the report, and sends its `spec.result` when that is a string that
  isn't empty. A `JobResult` that is missing (404) or holds no `result` sends none; a get that fails otherwise (no
  answer, a 5xx, a refusal) sends no report, and is tried again with it, as below. It sends the text as it finds it,
  without checking it ([orchestrator](orchestrator.md) R46 does).
  A 200 whose `JobObservedAnswer` says `recorded` sets the condition `Reported` true. Anything else (no answer within
  300 seconds, a refusal, a 503) is logged with an event, and the call is tried again, at growing intervals of at most
  a minute, until it is recorded. A `FactoryJob` that is `Reported` is never reported again.
  (M9, D29, D30) The end report of a `FactoryJob` owned by a run waits while that run has a `cancel` message without a
  `phase` yet (R30), or is being deleted and no call saying `deleted` has been answered `recorded` (R31): the
  `FactoryJob`'s reconcile tries again after 2 seconds, and its finalizer (R17b) holds it meanwhile. So the
  orchestrator has taken the cancel or the delete before the end, and records the job `cancelled`
  ([orchestrator](orchestrator.md) R55) rather than `deleted` with a decision due; the delete and its SIGTERM aren't
  held. The run's messages are read from the API server as two lists, those without the label
  `shibui-runtime.crichter.io/run` first, made with `kubectl` and not yet labelled (R25), then those labelled with the
  run; a cancel labelled with another run is seen only once its run's reconcile has labelled it with the run
  (Christian, Dec 18 2026).
- **R17a** (M8, D22) The start report: once the worker container of a `Running` `FactoryJob` is ready (its status's
  `ready` true, which the template's readiness probe gives, [k8s](k8s.md) R4), the operator sends `JobObserved` as
  R17 does, with the phase `Running`, `reason` `Started`, `restarts`, `pod` and `started_at`, and no exit code or
  outcome. A 200 whose answer says `recorded` sets the condition `StartReported` true; anything else is tried
  again as R17 says. It is sent once per `FactoryJob`, and not once the `FactoryJob` has ended: its end report
  (R17), which names the pod and its start too, takes its place.
- **R17b** (M8, D23) The finalizer `shibui-runtime.crichter.io/report`: every `FactoryJob` the operator creates has it
  (R28); the operator removes it once the `FactoryJob` is `Reported` (R17), and never adds it to one that exists. A
  `FactoryJob` without it (made by hand with `kubectl`) runs to its end and is reported as any other, and gets none; it
  is gone as soon as it is deleted, so a delete before its end isn't reported `Deleted` (R15b).

### Cleanup

- **R18** The operator deletes no `FactoryJob` for its age (D36): a `Reported` one (R17) loses its finalizer (R17b) and
  is otherwise left alone. A run's `FactoryJob` goes with its run, by its owner reference, and with it, by their owner
  references, its ConfigMap, from M8b its `JobResult`, and the Jobs still left; a cancelled run's go at the cancel
  (R30).

### Leader election

- **R19** Only the holder of the Lease `factory-operator` in its namespace reconciles; another pod waits as a standby
  and takes the Lease when its holder stops renewing it (D13). A holder that stops doesn't release the Lease, so the
  next pod, a rollout's or a standby, takes it once it expires: 15 to 18 seconds later in five handovers. Meanwhile no
  `FactoryJob`, from M9 no run, from M10 no `Playbook` and from M12 no `Workspace`, is reconciled, and a running worker
  goes on. Both controllers (D26), from M10 all three (D33) and from M12 all four (D38), run only in the Lease's
  holder.

### Boundaries

- **R20** The operator's environment holds none of `AMQP_URL`, `DATABASE_URL`, `FACTORY_S3_BUCKET` or an AWS
  credential, and it reaches only the Kubernetes API, with the Role [k8s](k8s.md) R2 gives it, and the orchestrator's
  calls, the sync call, from M9 the run call, from M10 the playbook call and from M12 the workspace call, with the one
  token (D3, D28, D33, D38).
  No error, log line or event of the operator holds that token (the user's decision, Dec 16 2026), whatever makes a
  call fail: an exception raised while a call's request is built or sent is named by its class alone, never by its
  message, which may quote a header's value; an answer by its status and the start of its body, which the
  orchestrator never fills with the token; and a token a header can't hold fails the start (R1) (Christian, Dec 18
  2026).
  The start of its leader election (R19) creates a `SelfSubjectRulesReview`, JOSDK's check of its rights on the Lease,
  which reads no object and which Kubernetes' default ClusterRole `system:basic-user` allows every authenticated
  identity, outside that Role (the user's decision, Dec 7 2026); from M8b, R2a's `SelfSubjectAccessReview` is allowed
  the same way.

### Build and image

- **R21** `operator/` is a Gradle project with the Gradle wrapper, whose distribution is pinned by its SHA-256
  (`distributionSha256Sum`), on Java 25 (D16), and JOSDK and fabric8 at fixed versions, resolved from D20's
  repositories. `./gradlew check` runs its tests (D17), its static checks (D19: Spotless, javac's lint, Error Prone)
  and R22's check; `make operator-check` runs it, `make operator-format` formats the Java and `make operator-crd`
  writes the definition (R22). Its image,
  built from `operator/Dockerfile` by `make operator-build`, is
  `ghcr.io/christianrichter/shibui-runtime-operator:<commit hash>`, the Makefile's `COMMIT_HASH`, which
  `make operator-upload` pushes; CI builds and pushes it as it does the runtime image ([k8s](k8s.md) R5, D37). The
  image runs as a non-root user whose uid and gid, 10001, its `USER` gives as numbers, so that a cluster that requires
  `runAsNonRoot` (Pod Security's restricted level) runs it without a change to the chart (the user's decision, Dec 7
  2026).
- **R22** fabric8's CRD generator writes the definition of `FactoryJob`, from M8b `JobResult`'s (D24), from M9
  `PlaybookRun`'s and `RunMessage`'s with their rules (D27, R23, R24), from M10 `Playbook`'s (D32, R32) and from M12
  `Workspace`'s with its required fields (D37, R37), from their Java classes to `charts/factory/crds/` (D15) when
  `make operator-crd` runs, and the files are committed; `./gradlew check` fails, naming `make operator-crd`, when a
  generated file differs from the committed one. The classes of the sync call's shapes, from M8 `JobOutcome`'s
  ([contracts](contracts.md) D19), from M9 the run call's, `RunObserved` and `RunAnswer` ([contracts](contracts.md)
  R22), from M10 the playbook call's, `PlaybookObserved` and `PlaybookAnswer` ([contracts](contracts.md) R23), and from
  M12 the workspace call's, `WorkspaceObserved` and `WorkspaceAnswer` ([contracts](contracts.md) R24), are generated
  from their JSON Schemas in [schemas/](schemas/) ([contracts](contracts.md) R19), so those shapes keep one home.

### Runs and messages (M9)

- **R23** (D27) A `PlaybookRun` has the `status` subresource, the short name `pbr` and the printer columns Playbook,
  Repo, Phase, Step (`status.playbookPhase`), Cost and Age. Its name is a UUID in its lower-case form, the task's ID,
  and the definition refuses another name and any change of the spec after the run's creation (O5). Its spec, the fields
  of [api](api.md) R4's `POST /tasks`, which the operator passes on without reading them
  ([orchestrator](orchestrator.md) R48 checks them): `playbook`, required; `repo`, `ref`, `prompt`; `template`, an
  object kept whole under `x-kubernetes-preserve-unknown-fields`, for a playbook with `task_template`; `linearIssue`;
  `source`, a string; `files`, each with `name`, `key`, `sha256` and `bytes`. The definition gives each of these fields
  its JSON type and no constraint on its value; the values' rules are the orchestrator's ([contracts](contracts.md)
  R22). Its status, which only the operator writes (R29): `phase`, `Pending` from the run's first reconcile, after its
  finalizer and before its first call (R26), until the task is recorded, then the task's state, `Running`, `Waiting`,
  `Done`, `Failed` or `Cancelled`, or `Refused` for a run the orchestrator refused; `playbookPhase`, `question` and
  `costUsd`; `reason` and `message`, a refusal's; `observedGeneration`; and `conditions`, `Recorded`, `Deciding` and
  `Ended` (D36).
- **R24** (D27) A `RunMessage` has the `status` subresource, the short name `rmsg` and the printer columns Run, Type,
  Phase and Age. Its name is a UUID in its lower-case form, the message's ID, and the definition refuses another name
  and any change of the spec after the message's creation (O5). Its spec: `run`, the run's name, and `type`, one of
  `reply`, `approval` and `cancel` (an enum in the definition), both required; `text`; `approved`, an approval's;
  `files`, a reply's, as a run's are; and `source`, a string. Its label `shibui-runtime.crichter.io/run` is its run's
  name. Its status, which only the operator writes (R29): `phase`, none before its verdict, then `Accepted` or
  `Refused`, and `reason`, a refusal's.
- **R25** (D26) The run controller reconciles `PlaybookRun`s; a `RunMessage` maps to the run its `spec.run` names, and
  a `FactoryJob` to the run that owns it, so a new message, and every change of a run's `FactoryJob` (its status and
  its conditions, `Reported` included), reconciles the run. A run's messages are those whose `spec.run` is its name.
  The operator gives a message without the label `shibui-runtime.crichter.io/run`, or without an owner reference to
  its run (one made with `kubectl`), both, by a patch of its metadata, with `controller: true` on the reference; it
  never writes a run's or a message's spec. A message whose run doesn't exist is left without a status until the run
  exists.
- **R26** (D28) A reconcile of a run, in this order, each step to its end before the next:
  1. a run being deleted goes to R31; otherwise its finalizer `shibui-runtime.crichter.io/record` is added when it
     has none (D30);
  2. R25's label and owner reference for its messages;
  3. for a run with a `cancel` message that isn't `Refused`, R30's deletes;
  4. the call (R27), skipped for a run whose `phase` is `Done`, `Failed` or `Cancelled`, that isn't being deleted and
     has no message without a `phase`: nothing is left for the orchestrator to record, so the reconciles of every run
     at the operator's start or a Lease's handover call only for the runs that have something; such a run's status
     keeps its last answer (a late job's cost isn't shown there, only in the record). A `Refused` run that isn't being
     deleted is never called: its messages without a `phase` become `Refused` with the run's `message` (R29). Either
     run found without the condition `Ended` true gets it, with the time of this reconcile (R29; D36: a run that ended
     before it). Once `Ended` has been true for 7 days, the run is deleted, with a log line, by a delete that names the
     `resourceVersion` the reconcile read, so that a run changed since then stays; from there its deletion goes as R31
     says (D36). Until then either run is reconciled again when its 7 days are over, in place of the maximum interval
     (R27; as found), or at its next event: a new message, a change of one of its `FactoryJob`s, its deletion, the
     operator's start or a Lease's handover (Christian, Dec 18 2026);
  5. the answer made real: R28's creates, then R29's statuses;
  6. while the answer says `deciding`, or a refused create is held (R28), the run is reconciled again after 2
     seconds.

  A step that fails ends the reconcile, which JOSDK retries; nothing of an answer is made real before the call has
  answered 200.
- **R27** (D28) The call: `POST <FACTORY_ORCHESTRATOR_URL>/runs/<name>/sync` with R17's header and the contracts'
  `RunObserved` ([contracts](contracts.md) R22): the run's `uid` and `spec`; `deleted` (R31); its messages whose status
  is neither `Accepted` nor `Refused`, by creation time, then name (creation time has one-second resolution), each
  with its `name`, `type`, `text`, `approved`, `files`, `source` and `created_at`; and its `FactoryJob`s, each with
  its `name` and `phase`, and each create the cluster refused (R28) with its `name` and `refused`, the API server's
  message. A 200 is the `RunAnswer`. Anything else (no answer within 300 seconds, a refusal, a 503) is logged with an
  event on the run and fails the reconcile, which is retried at growing intervals of at most a minute, as R17's are.
  Without an event, a run is reconciled again after the run controller's maximum interval, 10 minutes, as a
  `Playbook` (D35); every change brings its call at once: a new message, a change of one of the run's `FactoryJob`s
  (its reported end), a decision due (`deciding`, R26), a refused create held (R28), a failed call (above)
  (Christian, Dec 18 2026).
- **R28** (D26) For each `FactoryJob` the answer names that doesn't exist, unless the run is being deleted or has a
  `cancel` message that isn't `Refused` (R30), the operator creates it: the name, `spec.job` the answer's `job` copied
  as the JSON tree it came as ([contracts](contracts.md) R22), `taskId`, `jobId`, `attempt`, `repo` and `pool` from it,
  the finalizer `shibui-runtime.crichter.io/report` (R17b), the label `shibui-runtime.crichter.io/run`, the run's name,
  as a message's (R24), with `fieldValidation=Strict`; and an owner reference to
  the run, with `controller: true` and without `blockOwnerDeletion`, as the owner references of R8's and R9's objects
  are. "Already exists" counts as created. A 400 or 422 is a refused create, which the operator holds in its memory and
  sends with the next call (R27); a restarted operator creates it again. Any other failure fails the reconcile. A
  `FactoryJob` that exists and that the answer doesn't name is left as it is.
- **R29** From each 200 the operator writes the run's status first: `phase` from the answer's `state` (`running` gives
  `Running`, and so on), or `Refused`, with `reason` `Refused` and the answer's `refused` as `message`, when the answer
  has one; `playbookPhase`, `question` and `costUsd` from the answer's `phase`, `question` and `cost_usd`; `Recorded`
  true once an answer says `recorded`; `Deciding` as `deciding` says; `Ended` true while the `phase` is `Done`,
  `Failed`, `Cancelled` or `Refused`, else false, so that its `lastTransitionTime` is the time of the run's last end
  (D36); a condition's `lastTransitionTime` changes only when its status does. Then, once that write has succeeded,
  each message
  the answer names becomes `Accepted` or `Refused` with its `reason`, and for a refused answer each of the run's
  messages without a `phase` becomes `Refused` with the run's `message`; a message has no `phase` before its verdict,
  and keeps its `phase`: it never changes after that. So a message without a `phase` always means that its run's call
  or that call's answer is still due: R26 calls again or, for a `Refused` run, marks it. A `Refused` run is final: it
  is called again only once it is being deleted (R26, R31). Every change of a run's `phase`, and every refused run and
  message, has an event on it, a Warning for a `Failed` or `Refused` run and a refused message, else a Normal one.
  (M12) Between the run's status and its messages', R42 sets the run's workspace label from the answer.
- **R30** (D29) A run with a `RunMessage` of `type` `cancel` that isn't `Refused`, one without a `phase` included, has
  each of its `FactoryJob`s that isn't being deleted deleted in each reconcile, before its call (R26), also when the
  orchestrator doesn't answer, and gets no `FactoryJob` while it has one (R28). Each ends and is reported as R15b says:
  one whose end carries the worker's outcome as R13 to R15 say, any other `Deleted`; one that had ended keeps its end.
  The orchestrator refuses a cancel of a task cancelled already, which needs no `FactoryJob` either, and one that fails
  a check of [orchestrator](orchestrator.md) R50 (a `kubectl` user's: its text above 64 KiB, or files); after such a
  refusal the deletes made before it stand, their jobs fail `deleted` ([orchestrator](orchestrator.md) R44), and the
  run gets `FactoryJob`s again.
- **R31** (D30) A run being deleted (its `deletionTimestamp` set): the operator deletes its `FactoryJob`s that aren't
  being deleted, each ending and reported as R15b says, and creates none; then it calls as R27 says, with `deleted`
  true, until an answer says `recorded` or `refused` (a run never recorded); then it removes the finalizer
  `shibui-runtime.crichter.io/record`, and Kubernetes deletes the run's messages and `FactoryJob`s by their owner
  references, each `FactoryJob` once its own finalizer is gone (R17b).

### Playbooks (M10)

- **R32** (D32) A `Playbook` has the `status` subresource, the short name `pb` and the printer columns Ready (its
  `Ready` condition's status), Version (`status.version`) and Age. Its name is the playbook's. Its spec: `files`,
  required, an object whose keys are file names and whose values are strings, each a file's text; the definition gives
  them these JSON types and no other rule (D32), and the spec may change after the `Playbook`'s creation. Its status,
  which only the operator writes (R35): `version`, the version of the playbook ([playbooks](playbooks.md) R6) the
  orchestrator decides with for its name, absent when none, whatever the name ([orchestrator](orchestrator.md) R60,
  D55); `observedGeneration`, the `generation` of the spec the
  answer it holds was given for; and `conditions`, `Ready`. A `Playbook` has no status before its first answer.
- **R33** (D33) The `Playbook` controller reconciles a `Playbook` at its creation, at each change of its spec (a new
  `generation`), at its deletion, at the operator's start and a Lease's handover, and at least every 10 minutes (D35);
  a write of its own status makes no reconcile. A reconcile, in this order, each step to its end before the next:
  1. a `Playbook` being deleted goes to R36; otherwise its finalizer `shibui-runtime.crichter.io/record` is added when
     it has none (D34), with a JSON Patch that replaces the list whole, as a run's (as found);
  2. the call (R34);
  3. the status from the answer (R35).

  A step that fails ends the reconcile, which JOSDK retries with the run controller's retry (R27); nothing of an answer
  is written before the call has answered 200.
- **R34** (D33) The call: `POST <FACTORY_ORCHESTRATOR_URL>/playbooks/<name>/sync` with R17's header and the contracts'
  `PlaybookObserved` ([contracts](contracts.md) R23): `files`, the spec's as the `Playbook` holds them, and `deleted`,
  true only for R36's call. A 200 is the `PlaybookAnswer`, given once the orchestrator's unit has committed
  ([orchestrator](orchestrator.md) R57). Anything else (no answer within 300 seconds, a refusal, a 404 from an
  orchestrator that doesn't serve the route yet, a 503) is logged with an event on the `Playbook` and fails the
  reconcile (R33); the `Playbook`'s status stays as it was.
- **R35** (D33) From each 200 to a call that isn't R36's, the operator writes the `Playbook`'s status: `version` the
  answer's `playbook_version`, removed when the answer has none; `observedGeneration` the `generation` it read before
  the call; `Ready`, its `observedGeneration` that same `generation`, `True` with the reason `Checked` and an empty
  message when the answer says `ready`, else `False` with the reason `Invalid` and the answer's `message`; a
  condition's `lastTransitionTime` changes only when its status does. Every answer that changes the status's
  `version`, or `Ready`'s status or message, has an event on the `Playbook`: a Warning naming the answer's `message`
  while `Ready` is `False`, else a Normal one naming the version.
- **R36** (D34) A `Playbook` being deleted (its `deletionTimestamp` set): the operator calls as R34 says, with
  `deleted` true, until a call is answered 200; then it removes the finalizer `shibui-runtime.crichter.io/record`, as
  R33 adds it, and Kubernetes deletes the `Playbook`. It writes no status then. A `Playbook` deleted without the
  finalizer gets no call (Not in scope).

### Workspaces (M12)

- **R37** (M12, D37) A `Workspace` has the `status` subresource, the short name `ws` and the printer columns Ready (its
  `Ready` condition's status), Repos (`status.repos`), Context (`status.contextRepos`), MCP (`status.mcpServers`),
  Version (`status.version`) and Age. Its name is the workspace's. Its spec:
  - `repos`, required: an object whose keys are the names of the repos a task may target and whose values are objects
    with `url`, a string, required, `context`, a list of strings, and `mcpServers`, a list of strings;
  - `contextRepos`: an object whose keys are names and whose values are objects with `url`, a string, required;
  - `mcpServers`: an object whose values are objects, each kept whole, which the definition keeps under
    `x-kubernetes-preserve-unknown-fields`;
  - `rules`: a string.

  The definition gives them these JSON types, these required fields and no other rule (D37), and the spec may change
  after the `Workspace`'s creation. Its status, which only the operator writes (R40): `version`, the version of the
  workspace the orchestrator decides with for its name ([orchestrator](orchestrator.md) R66), absent when none;
  `repos`, `contextRepos` and `mcpServers`, the numbers of targets, context repos and catalog entries of that version,
  absent when no version is in use; they stand in the status because a printer column, a JSON path, can't count an
  object's entries; `observedGeneration`, the `generation` of the spec the answer it holds was given for; and
  `conditions`, `Ready`. A `Workspace` has no status before its first answer.
- **R38** (M12, D38) The `Workspace` controller reconciles a `Workspace` at its creation, at each change of its spec (a
  new `generation`), at its deletion, at the operator's start and a Lease's handover, and at least every 10 minutes
  (D38); a write of its own status makes no reconcile. A reconcile, in this order, each step to its end before the
  next:
  1. a `Workspace` being deleted goes to R41; otherwise its finalizer `shibui-runtime.crichter.io/record` is added when
     it has none (D38), with a JSON Patch that replaces the list whole, as a run's (as found);
  2. the call (R39);
  3. the status from the answer (R40).

  A step that fails ends the reconcile, which JOSDK retries with the run controller's retry (R27); nothing of an answer
  is written before the call has answered 200.
- **R39** (M12, D38) The call: `POST <FACTORY_ORCHESTRATOR_URL>/workspaces/<name>/sync` with R17's header and the
  contracts' `WorkspaceObserved` ([contracts](contracts.md) R24): `spec`, the `Workspace`'s spec as it holds it, and
  `deleted`, true only for R41's call. A 200 is the `WorkspaceAnswer`, given once the orchestrator's unit has committed
  ([orchestrator](orchestrator.md) R64). Anything else (no answer within 300 seconds, a refusal, a 404 from an
  orchestrator that doesn't serve the route yet, a 503) is logged with a Warning event `WorkspaceCallFailed` on the
  `Workspace` and fails the reconcile (R38); the `Workspace`'s status stays as it was.
- **R40** (M12, D38) From each 200 to a call that isn't R41's, the operator writes the `Workspace`'s status: `version`
  the answer's `workspace_version`, removed when the answer has none; `repos`, `contextRepos` and `mcpServers` the
  answer's `repos`, `context_repos` and `mcp_servers`, each removed when the answer has none; `observedGeneration` the
  `generation` it read before the call; `Ready`, its `observedGeneration` that same `generation`, `True` with the
  reason `Checked` and an empty message when the answer says `ready`, else `False` with the reason `Invalid` and the
  answer's `message`; a condition's `lastTransitionTime` changes only when its status does. Every answer that changes
  the status's `version`, one of its three counts, or `Ready`'s status or message has an event on the `Workspace`: a
  Warning naming the answer's `message` while `Ready` is `False`, else a Normal one naming the version.
- **R41** (M12, D38) A `Workspace` being deleted (its `deletionTimestamp` set): the operator calls as R39 says, with
  `deleted` true, until a call is answered 200; then it removes the finalizer `shibui-runtime.crichter.io/record`, as
  R38 adds it, and Kubernetes deletes the `Workspace`. It writes no status then. A `Workspace` deleted without the
  finalizer gets no call (Not in scope).
- **R42** (M12, D39) From each 200 of the run call (R27) whose `RunAnswer` names a `workspace`
  ([contracts](contracts.md) R22), once R29 has written the run's status and before its messages' verdicts, the
  operator sets the run's label `shibui-runtime.crichter.io/workspace` to that name when the run has no such label or
  one with another value, by a patch of the run's metadata, as R25 patches a message's, on the `resourceVersion` that
  R29's status write returned (the one the reconcile read when R29 wrote nothing), not on the one read before it; a
  patch that fails fails the reconcile (R26), which JOSDK retries. A run that ends with that answer and gets no later
  call (R26) then keeps no label: accepted, since only k9s and `kubectl get -l` read the label, nothing of the factory.
  Not for R31's calls, of a run being deleted. The orchestrator's check keeps a workspace's name to a label's value (at
  most 63 characters, [orchestrator](orchestrator.md) R65). An answer without a `workspace` (a refused run's, a task
  without a workspace's, or one from an orchestrator before M12's second step, [contracts](contracts.md) D36) changes no
  label, and the operator never removes one: a run keeps the workspace its task was recorded with
  ([orchestrator](orchestrator.md) R71), also once its repo has moved to another. Neither a `FactoryJob` nor a
  `RunMessage` gets the label.

## Not in scope

- `ClaudeAgent`.
- A finalizer on a worker's pod (D23): the message a worker writes at its deadline is lost.
- A `FactoryJob` whose spec is changed after its creation: nothing refuses it, and the operator reads the spec as it
  finds it.
- Two releases at different commits on one cluster: they share the definition ([k8s](k8s.md) D1), and D15's
  compatibility holds only between one release's consecutive deploys.
- A test of D15's compatibility against the previous deploy's `FactoryJob`.
- An end-to-end test on a kind cluster (D17); a definition that Helm upgrades (D15); pools other than `default`
  (M6); a NetworkPolicy for the sync call; rotating the sync call's token without restarting the operator and the
  orchestrator.
- (M8b) A ServiceAccount, Role or admission policy per job that limits a sidecar to its own `JobResult`
  ([k8s](k8s.md) D42); checking a `JobResult`'s text, which the orchestrator does
  ([orchestrator](orchestrator.md) R46); deleting a `JobResult` before its `FactoryJob` (R18).
- (M9) Ending a run that waits for an answer, which stays however old (D36); deleting anything in Postgres or S3 with a
  run; making a run again from the record for a reply that comes after its deletion; labelling the `FactoryJob`s made
  before Dec 20 2026, which go with their runs (D36); files a `kubectl` user names beyond
  references to objects already in the bucket, which the operator passes on as it finds them; a message whose run
  doesn't exist, which waits without a status (R25); a kind per message type, for Kubernetes' RBAC per type (D27).
- (M9) A worker's pod deleted alone, by hand or by a node's drain, in its job's last seconds: its Job's `Failed`
  condition comes only once the pod is gone, and the operator reads the end from a fresh list of pods, so it finds no
  outcome and the job is `lost`, though it finished, then retried or decided as its template says (R15;
  [orchestrator](orchestrator.md) R44; found with [worker](worker.md) O10's run, accepted by Christian, Dec 14 2026).
- (M10) A rule on a `Playbook`'s name, keys or size in the definition (D32); a `Playbook` whose finalizer is removed by
  hand, which the orchestrator never learns is deleted, so its playbook stays in use (D34); a `Playbook` in another
  namespace than the operator's, which it doesn't watch (R1).
- (M12) A rule on a `Workspace`'s name, its keys, its URLs or its size in the definition (D37); a `Workspace` whose
  finalizer is removed by hand, which the orchestrator never learns is deleted, so its repos keep taking tasks (D38); a
  `Workspace` in another namespace than the operator's, which it doesn't watch (R1); the workspace's label on a
  `FactoryJob` or a `RunMessage`, and removing a run's label (R42).

## Open checks

- **O1** Answered: see [k8s](k8s.md) R6.
- **O2** Answered: see R4.
- **O3** Answered: see R19.
- **O4** Answered: see "Kubernetes, JOSDK and fabric8 as found" (the kubelet in a pod with init containers), R5 and
  R12.
- **O5** Answered: see "Kubernetes, JOSDK and fabric8 as found" (the generator's rules and what the API server
  takes), R23 and R24.

## Acceptance

Offline, in CI's job `operator` ([k8s](k8s.md) D37), with fabric8's mock server in CRUD mode:

- **A1** `operator/src/test/`: R4 to R16 (R15a included), D7, D8 and D11, offline.
- **A2** `operator/src/test/`: R17 and R18, with the sync call's server stubbed, offline.
- **A3** `operator/src/test/`: R1, R2 and R3, offline.
- **A4** `./gradlew check`: R22's check of the committed definition and D19's static checks, offline. R20 and R21
  (the wrapper's checksum, Java 25, fixed versions, the image): [k8s](k8s.md) A10.
- **A5** (M8) `operator/src/test/`: R5's `outcome` and `StartReported`, R15's `Hung`, R15b, R17 to R17b and D21 to
  D23, with the sync call's server stubbed, offline.
- **A6** (M8b) `operator/src/test/`: R2's token check, R2a and R3's readiness after it, R7, R8 and R10's `JobResult`,
  R9's image on the sidecar, R17's `result` and R18, D24 and D25, with the sync call's server stubbed, offline.
- **A7** (M9) `operator/src/test/`: R23 to R31, D26 to D30 and D36, R17's held end report, R19's and R20's M9 parts
  (both controllers only in the Lease's holder, the two routes with one token), with the run call's server stubbed, and
  the rules of R23 and R24 in the generated definitions (the mock server doesn't run them), offline.
- **A8** (M10) `operator/src/test/`: R32 to R36 and D32 to D35, R19's and R20's M10 parts (the three controllers only
  in the Lease's holder, the three routes with one token), with the playbook call's server stubbed, offline.
- **A9** (M12) `operator/src/test/`: R37 to R42 and D37 to D39, R19's, R20's and R29's M12 parts (the four controllers
  only in the Lease's holder, the four routes with one token, the run's label between its status and its messages'),
  with the workspace call's and the run call's servers stubbed, and R37's types and required fields in the generated
  definition (the mock server doesn't check them), offline.

Integration runs on a deployment, by hand:

- **I1** A `FactoryJob` made by hand with `kubectl apply` beside the starter (the switch's first step, the
  orchestrator still with `queue` and its token set, [orchestrator](orchestrator.md) D40), its `job` a `job`-playbook
  spec with a made-up job ID: the operator starts its worker, the `FactoryJob` goes `Pending`, `Starting`, `Running`,
  `Succeeded`, and is `Reported`; the orchestrator records the job's messages as `unknown`.
- **I2** M7's first acceptance line: a `software-change` task delegated in Linear runs end to end with every job
  started by the operator: one `FactoryJob` per attempt in the record, each `Reported`; never two runs of one attempt;
  no job with a second `started`, which would show a start not confirmed ([contracts](contracts.md) R15). O1
  measured.
- **I3** M7's second: a worker that fails its configuration check (the template given a `FACTORY_S3_BUCKET` that
  doesn't exist, and the operator restarted, R2) gets a new pod after each 60-second pause, `restarts` counting up,
  each ended Job's log readable; after 10 new pods the `FactoryJob` fails `TooManyRestarts` and its job `setup`; then
  the template put back and the operator restarted.
- **I3a** R12's 5 minutes: for one run, `FACTORY_WORKER_IMAGE` set to a tag missing from the registry (and the
  operator restarted, R1): the `FactoryJob` gets `NotStarted` 5 minutes after its Job's creation and a new pod after
  the 60-second pause, `restarts` counting, never `Failed` with exit 137; then the image put back.
- **I4** Five tasks at once, and never more than the limit `Starting` or `Running` (`kubectl get fj -w`), the oldest
  `Pending` started first.
- **I5** The operator's pod deleted while a worker runs: the worker goes on, the new pod takes the Lease (O3) and
  reports the end; with two replicas, only the Lease's holder reconciles.
- **I6** The deadline: `FACTORY_OPERATOR_DEADLINE_S=60` for one run, on a node that has pulled the image (a node's first
  pull of it took 70 seconds on Nov 11 2026): the
  `FactoryJob` fails `DeadlineExceeded`, and the job ends by its worker's final message or its lease
  ([orchestrator](orchestrator.md) R16, R19); the variable removed afterwards.
- **I7** A `FactoryJob` made by hand whose `job` doesn't validate: `Failed`, `InvalidJobFile`, no new pod.

M8's, after its cleanup ([contracts](contracts.md) D20), when a job's start and end come from the reports alone;
I11 can run after its third step:

- **I8** A `job` task: its `FactoryJob` gets `StartReported`, then `Reported`, with `status.outcome` the worker's
  `JobOutcome`; the job's result in the record is its `result.json`'s `structured_output`, and the orchestrator logs
  no WARNING for its end.
- **I9** A hung worker: in a `job` task whose run waits about 3 minutes in a foreground command, the worker's Python
  stopped with `kill -STOP` through `kubectl exec` during that wait: within about 7 minutes the container is killed, the
  `FactoryJob` `Failed` with `Hung`, and the job `lost`, then retried or decided as its template's `retry` says.
- **I10** The deadline, as I6: the `FactoryJob` fails `DeadlineExceeded`, and the job is `lost` once that is
  reported, without waiting for a lease.
- **I11** A `FactoryJob` deleted by hand while its worker runs: its Job is deleted, it ends `Failed` with `Deleted`,
  is reported, then goes; its job is `failed` with `deleted`.
- **I12** A cancel before the start: a `job` task cancelled while its `FactoryJob` is `Pending` or `Starting`: its
  `FactoryJob` is deleted at once (R30), a `Starting` one's worker stops on the SIGTERM ([worker](worker.md) R41), and
  the job ends `failed` with `cancelled`.
- **I13** After the cleanup: neither `factory.results` nor `factory.results-in` is on the broker once they were
  deleted by hand, a `job` task's job goes `running` at its start report and ends from its outcome, and its pod
  published no `started`.

M8b's ([contracts](contracts.md) D24):

- **I14** After step 1, the definition of `JobResult` applied by hand before it: the operator starts (R2a passes), and
  a `job` task's `FactoryJob` has a `JobResult` of its name (`kubectl get jr`), owned by it and without a `result`; the
  job ends as before.
- **I15** After step 2: a `job` task's `JobResult` holds a text whose SHA-256 is its `FactoryJob`'s
  `status.outcome.result_sha256`, the worker's pod ended `Succeeded` with its sidecar's container `Completed`, and the
  `JobResult` goes with its `FactoryJob`, from Dec 20 2026 with its run (R18, D36). And O4: I3a again.

M9's ([contracts](contracts.md) D28), I16 after its second step, the rest after the switch:

- **I16** O5, with the definitions of `PlaybookRun` and `RunMessage` applied by hand before the first step: a run
  applied with a name that isn't a UUID is refused, and so is a change of a message's spec with `kubectl edit`, and a
  change of a run's `template` is refused or taken as O5 found; a
  `job` run applied with `kubectl apply` gets the finalizer, goes `Running`, then `Done`, its `FactoryJob` owned by
  it.
- **I17** M9's first acceptance line: a `software-change` task delegated in Linear runs end to end as a run: each
  job's `FactoryJob` owned by its run, the approval a `RunMessage` `Accepted`, `kubectl get pbr` showing the run's
  phase and step as the task goes.
- **I18** M9's second: a `test-flow` run made with `kubectl apply`, approved with a `RunMessage` made with `kubectl
  create`: the run goes `Waiting` with the question, then on to `Done`.
- **I19** A cancel while a job runs (a `job` run whose run sleeps for minutes): its `FactoryJob` deleted at once, the
  worker gone within its grace period ([worker](worker.md) R41) with its session in the bucket, the job `failed` with
  `cancelled`, the run `Cancelled`.
- **I20** A cancel while the run's `FactoryJob` is `Pending` (every slot taken): it goes without a pod, and its job
  ends `failed` with `cancelled`. Once more with the orchestrator stopped: the `FactoryJob` is deleted all the same,
  and the task is `cancelled` once the orchestrator is back.
- **I21** A run refused (an unknown playbook): `Refused`, its `message` naming why, an event, no task in `srt tasks`;
  deleted, it goes at once (R31).
- **I22** A run deleted while its task waits: the task `cancelled` in the record, the run and its messages gone.
- **I23** A run deleted, then applied again under the same name: `Refused`, its `message` saying that the task belongs
  to another run ([orchestrator](orchestrator.md) R49).

M10's ([contracts](contracts.md) D31), after its third step:

- **I24** A copy of the example playbook `summarize` (`examples/playbooks/summarize/`), rendered with
  `srt playbook render` ([clients](clients.md) R14) and applied with `kubectl apply`: it gets the finalizer and goes
  `Ready` `True` `Checked`, `kubectl get pb` showing its version, its folder's ([playbooks](playbooks.md) R6), and its
  `observedGeneration` is its `generation`.
- **I25** A broken change to it (a template's `user_field` naming a field its schema doesn't have): `Ready` `False`
  `Invalid`, its message the check's text naming the file, a Warning event, and `version` still the earlier one; the
  change undone, `Ready` `True` again with that version.
- **I26** A `Playbook` named `question`, a built-in playbook's name ([orchestrator](orchestrator.md) D55): `Ready`
  `True` with its `version`, and a new task of `question` uses it; once it is deleted, a new task of `question` is
  refused, until the next upgrade with Helm makes the chart's `Playbook` again (until Dec 18 2026 the next task used
  the image's copy instead).
- **I27** A `Playbook` deleted: its finalizer holds it until its call with `deleted` is answered, then it goes, and a
  new task naming it is refused ([orchestrator](orchestrator.md) R61).
- **I28** The orchestrator stopped (its StatefulSet scaled to 0): a change to a `Playbook` waits, its call retried at
  growing intervals of at most a minute, each failure an event, its status as it was; the orchestrator back, the
  change's answer makes it `Ready` with the new version.

M12's ([contracts](contracts.md) D36), I29 to I31 after its second step, I32 after the switch. The `Workspace` of I29
to I31 targets a repo that no other `Workspace` targets, so no task of the deployment changes its workspace:

- **I29** (M12) A `Workspace` applied with `kubectl apply`, with one target, one context repo, one MCP server and a
  rule: it gets the finalizer and goes `Ready` `True` `Checked`, `kubectl get ws` showing its version and the counts 1,
  1 and 1, and its `observedGeneration` is its `generation`.
- **I30** (M12) A broken change to it (a `context` entry that names no repo of the workspace): `Ready` `False`
  `Invalid`, its message the check's text naming the repo and the entry, a Warning event, and its version and counts
  still the earlier ones; the change undone, `Ready` `True` again with that version.
- **I31** (M12) A second `Workspace` that names the first one's target: `Ready` `False` `Invalid`, its message naming
  the first workspace. The first deleted: its finalizer holds it until its call with `deleted` is answered, then it
  goes, and the second is `Ready` `True` within 10 minutes, without a change to it (D38). Then the second deleted.
- **I32** (M12) After the switch, a task on a repo of the deployment's `Workspace`: its run carries the label
  `shibui-runtime.crichter.io/workspace` with the workspace's name,
  `kubectl get pbr -l shibui-runtime.crichter.io/workspace=<name>` lists it, and k9s's Enter on the `Workspace` lists
  its runs, with [OVERVIEW.md](../OVERVIEW.md)'s `jumps.yaml`.

## Stops

- An operator that would need RabbitMQ, Postgres, S3 or a contract other than the sync call's shapes, from M9 the run
  call's too ([contracts](contracts.md) R22), from M10 the playbook call's ([contracts](contracts.md) R23) and from
  M12 the workspace call's ([contracts](contracts.md) R24), and, from M8, the worker's outcome.
- (M9) A run's or a message's spec written by the operator.
- (M10) A `Playbook`'s spec written by the operator.
- (M12) A `Workspace`'s spec written by the operator.
- (M12) A definition of `Workspace` that fabric8's generator can't write from its Java classes as R37 gives it (an
  object whose values are objects each kept whole under `x-kubernetes-preserve-unknown-fields`, as `mcpServers`'s), or
  that the API server refuses.
- A ServiceAccount token in a worker's pod outside its sidecar ([k8s](k8s.md) D42), or anything that needs job code
  to reach the Kubernetes API.
- A change to the cluster's configuration ([k8s](k8s.md) D1), or a version of the definition other than `v1alpha1`.
