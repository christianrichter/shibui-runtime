package io.crichter.shibuiruntime.operator.reconciler;

import static io.crichter.shibuiruntime.operator.reconciler.MockCluster.afterARecheck;
import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertFalse;
import static org.junit.jupiter.api.Assertions.assertNull;
import static org.junit.jupiter.api.Assertions.assertTrue;

import io.crichter.shibuiruntime.operator.reconciler.StubOrchestrator.Answer;
import io.crichter.shibuiruntime.operator.resource.FactoryJob;
import io.crichter.shibuiruntime.operator.resource.FactoryJobPhase;
import io.crichter.shibuiruntime.operator.resource.FactoryJobStatus;
import io.crichter.shibuiruntime.operator.resource.PlaybookRun;
import io.crichter.shibuiruntime.operator.resource.PlaybookRunStatus;
import io.crichter.shibuiruntime.operator.resource.RunFile;
import io.crichter.shibuiruntime.operator.resource.RunMessage;
import io.crichter.shibuiruntime.operator.resource.RunMessageStatus;
import io.crichter.shibuiruntime.operator.resource.RunMessageType;
import io.fabric8.kubernetes.api.model.Condition;
import io.fabric8.kubernetes.api.model.ConditionBuilder;
import io.fabric8.kubernetes.api.model.OwnerReference;
import io.fabric8.kubernetes.client.utils.KubernetesSerialization;
import io.javaoperatorsdk.operator.processing.retry.RetryExecution;
import java.time.Duration;
import java.time.Instant;
import java.time.temporal.ChronoUnit;
import java.util.ArrayList;
import java.util.List;
import java.util.Map;
import java.util.Objects;
import java.util.Optional;
import java.util.function.Function;
import org.junit.jupiter.api.Test;
import tools.jackson.databind.JsonNode;

/**
 * Operator A7: the run controller (R23 to R29, D26 to D28), the run call's server stubbed: a run's finalizer and
 * Pending, its messages' label and owner reference, the call and when it is made, the FactoryJobs the answer names, the
 * statuses, `deciding` and a failed call.
 */
class PlaybookRunReconcilerTest {
    private static final KubernetesSerialization SERIALIZATION = new KubernetesSerialization();

    static JsonNode json(String text) {
        return SERIALIZATION.unmarshal(text, JsonNode.class);
    }

    /** The run calls of the run `name`, in order. */
    static List<StubOrchestrator.Request> calls(MockCluster cluster, String name) {
        return cluster.orchestrator.runCalls().stream()
                .filter(request -> request.path().equals("/runs/" + name + "/sync"))
                .toList();
    }

    static List<StubOrchestrator.Request> awaitCalls(MockCluster cluster, String name, int count) {
        return MockCluster.await(
                count + " calls of " + name, MockCluster.WAIT, () -> calls(cluster, name), c -> c.size() >= count);
    }

    /** The names of the messages a call carried, in order. */
    static List<String> carried(StubOrchestrator.Request call) {
        List<String> names = new ArrayList<>();
        json(call.body())
                .path("messages")
                .forEach(message -> names.add(message.path("name").asString()));
        return names;
    }

    /** A job as the orchestrator stores it, with fields the operator doesn't know: nested, a float, a null. */
    static String job(String run, int number) {
        return """
                {"version": 1, "kind": "claude", "job_id": "%s", "task_id": "%s", "attempt": 1, "repo": "runtime",
                 "pool": "default", "prompt": null, "limits": {"timeout_s": 3600, "max_budget_usd": 2.5},
                 "added_later": {"nested": [1, "two", null]}}
                """.formatted(jobId(number), run);
    }

    static String jobId(int number) {
        return MockCluster.uuid("00000000", number);
    }

    /** R28: the FactoryJob's name, `<job id>-a1`, as MockCluster.factoryJob names it. */
    static String factoryJobName(int number) {
        return jobId(number) + "-a1";
    }

    /** An answer naming the FactoryJob `number` to create, unless the request lists it already (contracts R22). */
    static Function<StubOrchestrator.Request, Answer> naming(String run, int number, String rest) {
        return request -> {
            boolean listed = false;
            for (JsonNode entry : json(request.body()).path("factory_jobs")) {
                listed |= entry.path("name").asString().equals(factoryJobName(number));
            }
            String jobs = listed
                    ? "[]"
                    : "[{\"name\": \"%s\", \"job\": %s}]".formatted(factoryJobName(number), job(run, number));
            return Answer.of(
                    200, "{\"recorded\": true, \"state\": \"running\", \"factory_jobs\": %s%s}".formatted(jobs, rest));
        };
    }

    static Optional<Condition> condition(PlaybookRun run, String type) {
        return Objects.requireNonNullElse(run.getStatus().getConditions(), List.<Condition>of()).stream()
                .filter(condition -> type.equals(condition.getType()))
                .findFirst();
    }

    /** A run an earlier operator held, with the status `phase` and, for a refused one, `message`. */
    static String found(MockCluster cluster, int number, String phase, String message) {
        PlaybookRun run = MockCluster.run(number);
        run.addFinalizer(PlaybookRunReconciler.RECORD);
        PlaybookRun created = cluster.client.resource(run).create();
        PlaybookRunStatus status = new PlaybookRunStatus();
        status.setPhase(phase);
        status.setMessage(message);
        created.setStatus(status);
        cluster.client.resource(created).updateStatus();
        return created.getMetadata().getName();
    }

    /**
     * Decision 6, R23, R24, R26, D30: a new run gets its finalizer, then Pending with its event, before its first call;
     * it stays Pending while its call isn't answered (404, the orchestrator before M9's second step), and a message has
     * no phase until its verdict.
     */
    @Test
    void aNewRunIsPendingWhileItsCallIsUnanswered() {
        try (MockCluster cluster = MockCluster.started(4)) {
            String run = cluster.createRun(1).getMetadata().getName();
            PlaybookRun pending = cluster.awaitRunPhase(run, PlaybookRunReconciler.PENDING);
            assertTrue(pending.hasFinalizer(PlaybookRunReconciler.RECORD));
            awaitCalls(cluster, run, 1);
            cluster.awaitEvents(run, PlaybookRunReconciler.PENDING, PlaybookRunReconciler.CALL_FAILED);
            assertEquals(PlaybookRunReconciler.PENDING, cluster.runPhase(run));

            String message = MockCluster.messageName(1);
            cluster.orchestrator.runs(request -> new Answer(
                    200,
                    "{\"recorded\": true, \"state\": \"running\", \"messages\": [%s]}"
                            .formatted("{\"name\": \"%s\", \"verdict\": \"accepted\"}".formatted(message)),
                    Duration.ofMillis(1500)));
            cluster.createMessage(1, run, RunMessageType.approval);
            MockCluster.await(
                    "a call carrying " + message,
                    MockCluster.WAIT,
                    () -> cluster.orchestrator.runCalls(),
                    calls -> calls.stream().anyMatch(call -> carried(call).contains(message)));
            assertNull(cluster.messagePhase(message));
            assertEquals(PlaybookRunReconciler.PENDING, cluster.runPhase(run));

            cluster.awaitMessagePhase(message, PlaybookRunReconciler.ACCEPTED);
            cluster.awaitRunPhase(run, "Running");
            cluster.awaitEvents(run, "Running");
        }
    }

    /**
     * R25, k8s R2: a message made without the label and the owner reference gets both, `controller` true and no
     * `blockOwnerDeletion`, its spec untouched; a message whose run doesn't exist gets nothing.
     */
    @Test
    void aMessageGetsItsLabelAndItsOwnerReference() {
        try (MockCluster cluster = MockCluster.started(4)) {
            PlaybookRun created = cluster.createRun(1);
            String run = created.getMetadata().getName();
            cluster.awaitRunPhase(run, PlaybookRunReconciler.PENDING);
            RunMessage made = cluster.createMessage(1, run, RunMessageType.reply);
            String name = made.getMetadata().getName();
            RunMessage adopted = MockCluster.await(
                    name + " labelled and owned",
                    MockCluster.WAIT,
                    () -> cluster.readMessage(name),
                    message -> message.getMetadata().getLabels() != null
                            && run.equals(message.getMetadata().getLabels().get(PlaybookRunReconciler.RUN_LABEL))
                            && !message.getMetadata().getOwnerReferences().isEmpty());
            OwnerReference reference =
                    adopted.getMetadata().getOwnerReferences().getFirst();
            assertEquals(1, adopted.getMetadata().getOwnerReferences().size());
            assertEquals(
                    List.of(
                            "shibui-runtime.crichter.io/v1alpha1",
                            "PlaybookRun",
                            run,
                            created.getMetadata().getUid()),
                    List.of(reference.getApiVersion(), reference.getKind(), reference.getName(), reference.getUid()));
            assertTrue(reference.getController());
            assertNull(reference.getBlockOwnerDeletion());
            assertEquals(SERIALIZATION.asJson(made.getSpec()), SERIALIZATION.asJson(adopted.getSpec()));

            String orphan = cluster.createMessage(2, MockCluster.runName(9), RunMessageType.reply)
                    .getMetadata()
                    .getName();
            afterARecheck();
            RunMessage untouched = cluster.readMessage(orphan);
            assertNull(untouched.getStatus());
            assertEquals(
                    Map.of(), Objects.requireNonNullElse(untouched.getMetadata().getLabels(), Map.of()));
            assertTrue(untouched.getMetadata().getOwnerReferences().isEmpty());
        }
    }

    /** R25: a message with only one of the label and the owner reference gets the other. */
    @Test
    void aMessageWithOneOfThemGetsTheOther() {
        try (MockCluster cluster = MockCluster.started(4)) {
            PlaybookRun created = cluster.createRun(1);
            String run = created.getMetadata().getName();
            cluster.awaitRunPhase(run, PlaybookRunReconciler.PENDING);
            OwnerReference reference = PlaybookRunReconciler.ownerReference(created);
            RunMessage ownedOnly = MockCluster.message(1, run, RunMessageType.reply);
            ownedOnly.getMetadata().setOwnerReferences(List.of(reference));
            ownedOnly.getMetadata().setLabels(Map.of("app.kubernetes.io/part-of", "factory"));
            String owned =
                    cluster.client.resource(ownedOnly).create().getMetadata().getName();
            RunMessage labelledOnly = MockCluster.message(2, run, RunMessageType.reply);
            labelledOnly.getMetadata().setLabels(Map.of(PlaybookRunReconciler.RUN_LABEL, run));
            String labelled =
                    cluster.client.resource(labelledOnly).create().getMetadata().getName();

            RunMessage labelledNow = MockCluster.await(
                    owned + " labelled",
                    MockCluster.WAIT,
                    () -> cluster.readMessage(owned),
                    message -> message.getMetadata().getLabels() != null
                            && run.equals(message.getMetadata().getLabels().get(PlaybookRunReconciler.RUN_LABEL)));
            assertEquals(
                    Map.of("app.kubernetes.io/part-of", "factory", PlaybookRunReconciler.RUN_LABEL, run),
                    labelledNow.getMetadata().getLabels());
            assertEquals(List.of(reference), labelledNow.getMetadata().getOwnerReferences());
            RunMessage ownedNow = MockCluster.await(
                    labelled + " owned",
                    MockCluster.WAIT,
                    () -> cluster.readMessage(labelled),
                    message -> !message.getMetadata().getOwnerReferences().isEmpty());
            assertEquals(List.of(reference), ownedNow.getMetadata().getOwnerReferences());
            assertEquals(
                    Map.of(PlaybookRunReconciler.RUN_LABEL, run),
                    ownedNow.getMetadata().getLabels());
        }
    }

    /** An ended FactoryJob owned by `run`, Reported, so the FactoryJob controller leaves it as it is. */
    static String ownedReported(MockCluster cluster, PlaybookRun run, int number, FactoryJobPhase phase) {
        FactoryJob factoryJob = MockCluster.factoryJob(number);
        if (run != null) {
            factoryJob.getMetadata().setOwnerReferences(List.of(PlaybookRunReconciler.ownerReference(run)));
        }
        FactoryJob created = cluster.client.resource(factoryJob).create();
        FactoryJobStatus status = new FactoryJobStatus();
        status.setPhase(phase);
        status.setReason(phase == FactoryJobPhase.Succeeded ? "Completed" : "Error");
        status.setRestarts(0);
        status.setFinishedAt(Instant.now());
        status.setConditions(List.of(new ConditionBuilder()
                .withType(FactoryJobReconciler.REPORTED)
                .withStatus("True")
                .withReason("Recorded")
                .withLastTransitionTime(
                        Instant.now().truncatedTo(ChronoUnit.SECONDS).toString())
                .build()));
        created.setStatus(status);
        cluster.client.resource(created).updateStatus();
        return created.getMetadata().getName();
    }

    /**
     * R27, R20, contracts R22: the call carries the bearer token, the run's uid and spec as the resource holds them, its
     * messages without a verdict by creation time then name, each with its creation time, and the FactoryJobs it owns
     * with their phases; not a message with a verdict, another run's message or a FactoryJob it doesn't own.
     */
    @Test
    void theCallCarriesTheRunItsMessagesAndItsFactoryJobs() throws InterruptedException {
        try (MockCluster cluster = MockCluster.stopped(4)) {
            PlaybookRun given = MockCluster.run(1);
            given.getSpec().setLinearIssue("ABC-1");
            given.getSpec().setSource("kubectl");
            RunFile file = new RunFile();
            file.setName("notes.md");
            file.setKey("inputs/a/b/notes.md");
            file.setSha256("a".repeat(64));
            file.setBytes(12L);
            given.getSpec().setFiles(List.of(file));
            PlaybookRun created = cluster.client.resource(given).create();
            String run = created.getMetadata().getName();
            // two messages in one second, the later name first, then a third in a later second with the first name
            String second = cluster.createMessage(3, run, RunMessageType.reply)
                    .getMetadata()
                    .getName();
            String first = cluster.createMessage(2, run, RunMessageType.approval)
                    .getMetadata()
                    .getName();
            RunMessage answered = cluster.createMessage(4, run, RunMessageType.reply);
            RunMessageStatus accepted = new RunMessageStatus();
            accepted.setPhase(PlaybookRunReconciler.ACCEPTED);
            answered.setStatus(accepted);
            cluster.client.resource(answered).updateStatus();
            cluster.createMessage(5, MockCluster.runName(2), RunMessageType.reply);
            MockCluster.await(
                    "a later second",
                    Duration.ofSeconds(3),
                    Instant::now,
                    now -> now.truncatedTo(ChronoUnit.SECONDS)
                            .isAfter(Instant.parse(
                                    cluster.readMessage(first).getMetadata().getCreationTimestamp())));
            String third = cluster.createMessage(1, run, RunMessageType.cancel)
                    .getMetadata()
                    .getName();
            String succeeded = ownedReported(cluster, created, 7, FactoryJobPhase.Succeeded);
            String failed = ownedReported(cluster, created, 6, FactoryJobPhase.Failed);
            ownedReported(cluster, null, 8, FactoryJobPhase.Failed);
            cluster.start();

            StubOrchestrator.Request call = awaitCalls(cluster, run, 1).getFirst();
            assertEquals("Bearer " + StubOrchestrator.TOKEN, call.authorization());
            List<String> sameSecond = Instant.parse(
                                    cluster.readMessage(first).getMetadata().getCreationTimestamp())
                            .equals(Instant.parse(
                                    cluster.readMessage(second).getMetadata().getCreationTimestamp()))
                    ? List.of(first, second)
                    : List.of(second, first);
            JsonNode body = json(call.body());
            assertEquals(created.getMetadata().getUid(), body.path("uid").asString());
            assertFalse(body.path("deleted").asBoolean());
            assertEquals(json("""
                            {"playbook": "job", "repo": "runtime", "ref": "master", "prompt": "Say hello.",
                             "template": {"limits": {"timeout_s": 600, "max_budget_usd": 2.5}, "model": null},
                             "linearIssue": "ABC-1", "source": "kubectl",
                             "files": [{"name": "notes.md", "key": "inputs/a/b/notes.md", "sha256": "%s", "bytes": 12}]}
                            """.formatted("a".repeat(64))), body.path("spec"));
            List<String> order = new ArrayList<>(sameSecond);
            order.add(third);
            assertEquals(order, carried(call));
            JsonNode approval = body.path("messages").get(order.indexOf(first));
            assertEquals("approval", approval.path("type").asString());
            assertTrue(approval.path("approved").asBoolean());
            assertEquals("go on", approval.path("text").asString());
            assertEquals(
                    cluster.readMessage(first).getMetadata().getCreationTimestamp(),
                    approval.path("created_at").asString());
            assertEquals(
                    json("[{\"name\": \"%s\", \"phase\": \"Failed\"}, {\"name\": \"%s\", \"phase\": \"Succeeded\"}]"
                            .formatted(failed, succeeded)),
                    body.path("factory_jobs"));
        }
    }

    /**
     * R25, R27: two runs in one namespace, each with its messages and a FactoryJob it owns: each run's call carries its
     * own and none of the other's.
     */
    @Test
    void aRunSeesItsOwnMessagesAndFactoryJobsOnly() {
        try (MockCluster cluster = MockCluster.stopped(4)) {
            PlaybookRun first = cluster.createRun(1);
            PlaybookRun second = cluster.createRun(2);
            String one = first.getMetadata().getName();
            String two = second.getMetadata().getName();
            String older = cluster.createMessage(1, one, RunMessageType.reply)
                    .getMetadata()
                    .getName();
            String newer = cluster.createMessage(2, one, RunMessageType.approval)
                    .getMetadata()
                    .getName();
            String others = cluster.createMessage(3, two, RunMessageType.reply)
                    .getMetadata()
                    .getName();
            String firstJob = ownedReported(cluster, first, 1, FactoryJobPhase.Succeeded);
            String secondJob = ownedReported(cluster, second, 2, FactoryJobPhase.Failed);
            cluster.start();

            StubOrchestrator.Request call = awaitCalls(cluster, one, 1).getFirst();
            assertEquals(List.of(older, newer), carried(call));
            assertEquals(
                    json("[{\"name\": \"%s\", \"phase\": \"Succeeded\"}]".formatted(firstJob)),
                    json(call.body()).path("factory_jobs"));
            StubOrchestrator.Request otherCall = awaitCalls(cluster, two, 1).getFirst();
            assertEquals(List.of(others), carried(otherCall));
            assertEquals(
                    json("[{\"name\": \"%s\", \"phase\": \"Failed\"}]".formatted(secondJob)),
                    json(otherCall.body()).path("factory_jobs"));
        }
    }

    /** The reads of the run `name` from the API server, a reconcile's first step (R26). */
    static long reads(MockCluster cluster, String name) {
        return cluster.received("GET").stream()
                .filter((MockCluster.PLAYBOOKRUNS + "/" + name)::equals)
                .count();
    }

    static void awaitReads(MockCluster cluster, String name, long count) {
        MockCluster.await(
                count + " reads of " + name, MockCluster.WAIT, () -> reads(cluster, name), seen -> seen >= count);
    }

    /**
     * R26: no call for an ended run without a message without a verdict, nor for a Refused run: each is read once, and
     * not again within the run controller's maximum interval (here 1 second) while its 7 days (D36) aren't over; a new
     * message to the ended run is called for at once; the Refused run's new message becomes Refused with the run's
     * message, with its event, and no call.
     */
    @Test
    void anEndedRunIsCalledOnlyForANewMessageAndARefusedRunNever() throws InterruptedException {
        assertEquals(Duration.ofDays(7), PlaybookRunReconciler.LIFETIME);
        try (MockCluster cluster = MockCluster.stopped(4)) {
            cluster.runIntervals(Duration.ofSeconds(1), PlaybookRunReconciler.LIFETIME);
            String done = found(cluster, 1, "Done", null);
            String refused = found(cluster, 2, PlaybookRunReconciler.REFUSED, "no playbook named x");
            cluster.start();
            awaitReads(cluster, done, 1);
            awaitReads(cluster, refused, 1);
            Thread.sleep(3_000);
            assertEquals(List.of(1L, 1L), List.of(reads(cluster, done), reads(cluster, refused)));
            assertEquals(List.of(), cluster.orchestrator.runCalls());

            String reply = cluster.createMessage(1, done, RunMessageType.reply)
                    .getMetadata()
                    .getName();
            assertEquals(List.of(reply), carried(awaitCalls(cluster, done, 1).getFirst()));

            String late = cluster.createMessage(2, refused, RunMessageType.reply)
                    .getMetadata()
                    .getName();
            cluster.awaitMessagePhase(late, PlaybookRunReconciler.REFUSED);
            assertEquals(
                    "no playbook named x", cluster.readMessage(late).getStatus().getReason());
            cluster.awaitEvents(late, PlaybookRunReconciler.REFUSED);
            afterARecheck();
            assertEquals(List.of(), calls(cluster, refused));
            assertEquals(PlaybookRunReconciler.REFUSED, cluster.runPhase(refused));
        }
    }

    /**
     * R26, D36: an ended run and a Refused run, never called, are reconciled again once their 7 days (here 5 seconds)
     * are over, and then deleted, through a call that says `deleted`.
     */
    @Test
    void anEndedRunIsReconciledAgainWhenItsLifetimeIsOver() throws InterruptedException {
        try (MockCluster cluster = MockCluster.stopped(4)) {
            cluster.runIntervals(Duration.ofSeconds(1), Duration.ofSeconds(5));
            String done = found(cluster, 1, "Done", null);
            String refused = found(cluster, 2, PlaybookRunReconciler.REFUSED, "no playbook named x");
            cluster.orchestrator.runs(request -> request.path().contains(done)
                    ? Answer.of(200, "{\"recorded\": true, \"state\": \"done\"}")
                    : Answer.of(200, "{\"recorded\": false, \"refused\": \"no playbook named x\"}"));
            cluster.start();
            awaitReads(cluster, done, 1);
            awaitReads(cluster, refused, 1);
            Thread.sleep(2_500);
            assertEquals(List.of(1L, 1L), List.of(reads(cluster, done), reads(cluster, refused)));
            assertEquals(List.of(), cluster.orchestrator.runCalls());
            for (String run : List.of(done, refused)) {
                MockCluster.await(run + " gone", MockCluster.WAIT, () -> cluster.readRun(run), Objects::isNull);
                assertTrue(json(calls(cluster, run).getFirst().body())
                        .path("deleted")
                        .asBoolean());
            }
        }
    }

    /**
     * R27: a run without a change, whose answer says no decision is due, isn't called again before the run
     * controller's maximum interval (10 minutes, here 4 seconds) is over, and is once it is.
     */
    @Test
    void anOpenRunIsCalledAgainOnlyAfterItsInterval() throws InterruptedException {
        try (MockCluster cluster = MockCluster.stopped(4)) {
            cluster.runIntervals(Duration.ofSeconds(4), PlaybookRunReconciler.LIFETIME);
            cluster.orchestrator.runs(request -> Answer.of(200, "{\"recorded\": true, \"state\": \"running\"}"));
            cluster.start();
            String run = cluster.createRun(1).getMetadata().getName();
            awaitCalls(cluster, run, 1);
            Thread.sleep(2_500);
            assertEquals(1, calls(cluster, run).size());
            List<StubOrchestrator.Request> calls = awaitCalls(cluster, run, 2);
            long apart = Duration.between(calls.get(0).at(), calls.get(1).at()).toMillis();
            assertTrue(apart >= 3_500, apart + " ms");
        }
    }

    /**
     * R28: a FactoryJob the answer names is created once, with `fieldValidation=Strict`, owned by the run (`controller`
     * true, no `blockOwnerDeletion`), with the report's finalizer and the label with the run's name, its `spec.job` the
     * answer's `job` unchanged and the fields beside it from the job; the next call lists it with its phase.
     */
    @Test
    void aFactoryJobTheAnswerNamesIsCreatedOnce() {
        try (MockCluster cluster = MockCluster.started(4)) {
            PlaybookRun created = cluster.createRun(1);
            String run = created.getMetadata().getName();
            cluster.orchestrator.runs(naming(run, 1, ""));
            String name = factoryJobName(1);
            FactoryJob factoryJob =
                    MockCluster.await(name + " created", MockCluster.WAIT, () -> cluster.read(name), Objects::nonNull);
            MockCluster.await(
                    "a call listing " + name,
                    MockCluster.WAIT,
                    () -> calls(cluster, run),
                    calls -> calls.stream()
                            .anyMatch(call -> json(call.body())
                                    .path("factory_jobs")
                                    .toString()
                                    .contains(name)));
            afterARecheck();
            assertEquals(
                    List.of(MockCluster.FACTORYJOBS + "?fieldValidation=Strict"),
                    cluster.receivedWithQuery("POST").stream()
                            .filter(path -> path.startsWith(MockCluster.FACTORYJOBS))
                            .toList());
            OwnerReference reference =
                    factoryJob.getMetadata().getOwnerReferences().getFirst();
            assertEquals(1, factoryJob.getMetadata().getOwnerReferences().size());
            assertEquals(
                    List.of("PlaybookRun", run, created.getMetadata().getUid()),
                    List.of(reference.getKind(), reference.getName(), reference.getUid()));
            assertTrue(reference.getController());
            assertNull(reference.getBlockOwnerDeletion());
            assertTrue(factoryJob.hasFinalizer(FactoryJobReconciler.FINALIZER));
            assertEquals(
                    Map.of(PlaybookRunReconciler.RUN_LABEL, run),
                    factoryJob.getMetadata().getLabels());
            assertEquals(
                    json(job(run, 1)),
                    json(SERIALIZATION.asJson(factoryJob.getSpec().getJob())));
            assertEquals(
                    List.of(run, jobId(1), 1, "runtime", "default"),
                    List.of(
                            factoryJob.getSpec().getTaskId(),
                            factoryJob.getSpec().getJobId(),
                            factoryJob.getSpec().getAttempt(),
                            factoryJob.getSpec().getRepo(),
                            factoryJob.getSpec().getPool()));
        }
    }

    /**
     * R28: a create the cluster refuses with 422 is sent as `refused`, the API server's message, with the next call,
     * about 2 seconds later, and dropped once that call has been answered 200.
     */
    @Test
    void aRefusedCreateIsSentWithTheNextCall() {
        try (MockCluster cluster = MockCluster.started(4)) {
            cluster.answerNextCreate(MockCluster.FACTORYJOBS + "?fieldValidation=Strict", 422, "Invalid");
            String run = MockCluster.runName(1);
            List<Answer> answers = new ArrayList<>(List.of(Answer.of(
                    200,
                    "{\"recorded\": true, \"state\": \"running\", \"factory_jobs\": [{\"name\": \"%s\", \"job\": %s}]}"
                            .formatted(factoryJobName(1), job(run, 1)))));
            cluster.orchestrator.runs(request -> answers.isEmpty()
                    ? Answer.of(200, "{\"recorded\": true, \"state\": \"running\"}")
                    : answers.removeFirst());
            cluster.createRun(1);
            List<StubOrchestrator.Request> calls = awaitCalls(cluster, run, 2);
            assertEquals(json("[]"), json(calls.get(0).body()).path("factory_jobs"));
            assertEquals(
                    json("[{\"name\": \"%s\", \"refused\": \"the test answers 422\"}]".formatted(factoryJobName(1))),
                    json(calls.get(1).body()).path("factory_jobs"));
            long apart = Duration.between(calls.get(0).at(), calls.get(1).at()).toMillis();
            assertTrue(apart >= 1_500 && apart <= 5_000, apart + " ms");
            assertNull(cluster.read(factoryJobName(1)));

            cluster.createMessage(1, run, RunMessageType.reply);
            StubOrchestrator.Request third = awaitCalls(cluster, run, 3).get(2);
            assertEquals(json("[]"), json(third.body()).path("factory_jobs"));
        }
    }

    /** R28: a FactoryJob that exists already counts as created: no `refused`, no failed call. */
    @Test
    void aFactoryJobThatExistsCountsAsCreated() {
        try (MockCluster cluster = MockCluster.started(4)) {
            FactoryJob existing =
                    cluster.client.resource(MockCluster.factoryJob(1)).create();
            String run = MockCluster.runName(1);
            cluster.orchestrator.runs(naming(run, 1, ", \"deciding\": true"));
            cluster.createRun(1);
            List<StubOrchestrator.Request> calls = awaitCalls(cluster, run, 2);
            cluster.awaitRunPhase(run, "Running");
            for (StubOrchestrator.Request call : calls) {
                assertFalse(call.body().contains("refused"), call.body());
            }
            assertFalse(cluster.events(run).contains(PlaybookRunReconciler.CALL_FAILED));
            assertEquals(
                    existing.getMetadata().getOwnerReferences(),
                    cluster.read(existing.getMetadata().getName()).getMetadata().getOwnerReferences());
        }
    }

    /**
     * R29: the run's status from the answer, written before its messages' statuses; a message that has a phase keeps
     * it, whatever a later answer says; the conditions Recorded and Deciding.
     */
    @Test
    void theRunsStatusComesFirstAndAMessageKeepsItsVerdict() {
        try (MockCluster cluster = MockCluster.stopped(4)) {
            String run = cluster.createRun(1).getMetadata().getName();
            String first = cluster.createMessage(1, run, RunMessageType.reply)
                    .getMetadata()
                    .getName();
            String second = cluster.createMessage(2, run, RunMessageType.reply)
                    .getMetadata()
                    .getName();
            cluster.orchestrator.runs(request -> {
                // an earlier answer's verdict, which this answer contradicts
                RunMessage message = cluster.readMessage(second);
                if (message.getStatus() == null) {
                    RunMessageStatus status = new RunMessageStatus();
                    status.setPhase(PlaybookRunReconciler.ACCEPTED);
                    message.setStatus(status);
                    cluster.client.resource(message).updateStatus();
                }
                return Answer.of(200, """
                        {"recorded": true, "state": "waiting", "phase": "review", "question": "Merge it?",
                         "cost_usd": 1.5, "messages": [{"name": "%s", "verdict": "accepted"},
                                                       {"name": "%s", "verdict": "refused", "reason": "late"}]}
                        """.formatted(first, second));
            });
            cluster.start();
            cluster.awaitMessagePhase(first, PlaybookRunReconciler.ACCEPTED);
            PlaybookRun waiting = cluster.awaitRunPhase(run, "Waiting");
            assertEquals(
                    List.of("review", "Merge it?", 1.5),
                    List.of(
                            waiting.getStatus().getPlaybookPhase(),
                            waiting.getStatus().getQuestion(),
                            waiting.getStatus().getCostUsd()));
            assertEquals(
                    "True",
                    condition(waiting, PlaybookRunReconciler.RECORDED)
                            .orElseThrow()
                            .getStatus());
            assertEquals(
                    "False",
                    condition(waiting, PlaybookRunReconciler.DECIDING)
                            .orElseThrow()
                            .getStatus());
            assertEquals(PlaybookRunReconciler.ACCEPTED, cluster.messagePhase(second));
            assertNull(cluster.readMessage(second).getStatus().getReason());

            List<String> puts = cluster.received("PUT");
            int runStatus = puts.lastIndexOf(MockCluster.PLAYBOOKRUNS + "/" + run + "/status");
            int messageStatus = puts.indexOf(MockCluster.RUNMESSAGES + "/" + first + "/status");
            assertTrue(runStatus >= 0 && runStatus < messageStatus, puts.toString());
            assertEquals(
                    2,
                    puts.stream()
                            .filter((MockCluster.PLAYBOOKRUNS + "/" + run + "/status")::equals)
                            .count());
        }
    }

    /**
     * D28, R26: while the answer says `deciding`, the run is called again after about 2 seconds; R29's conditions'
     * `lastTransitionTime`.
     */
    @Test
    void decidingBringsASecondCallAfterAbout2Seconds() {
        try (MockCluster cluster = MockCluster.started(4)) {
            String run = MockCluster.runName(1);
            List<Answer> answers = new ArrayList<>(List.of(
                    Answer.of(200, "{\"recorded\": true, \"state\": \"running\", \"deciding\": true}"),
                    Answer.of(200, "{\"recorded\": true, \"state\": \"waiting\", \"deciding\": false}")));
            cluster.orchestrator.runs(request -> {
                if (answers.size() == 1) {
                    // the second answer five minutes later by the operator's clock
                    cluster.clock.advance(Duration.ofMinutes(5));
                }
                return answers.isEmpty()
                        ? Answer.of(200, "{\"recorded\": true, \"state\": \"waiting\"}")
                        : answers.removeFirst();
            });
            cluster.createRun(1);
            PlaybookRun running = cluster.awaitRunPhase(run, "Running");
            assertEquals(
                    "True",
                    condition(running, PlaybookRunReconciler.DECIDING)
                            .orElseThrow()
                            .getStatus());
            PlaybookRun waiting = cluster.awaitRunPhase(run, "Waiting");
            assertEquals(
                    "False",
                    condition(waiting, PlaybookRunReconciler.DECIDING)
                            .orElseThrow()
                            .getStatus());
            Instant first = Instant.parse(condition(running, PlaybookRunReconciler.RECORDED)
                    .orElseThrow()
                    .getLastTransitionTime());
            assertEquals(
                    first,
                    Instant.parse(condition(waiting, PlaybookRunReconciler.RECORDED)
                            .orElseThrow()
                            .getLastTransitionTime()));
            assertTrue(Instant.parse(condition(waiting, PlaybookRunReconciler.DECIDING)
                            .orElseThrow()
                            .getLastTransitionTime())
                    .isAfter(first.plus(Duration.ofMinutes(4))));
            List<StubOrchestrator.Request> calls = calls(cluster, run);
            long apart = Duration.between(calls.get(0).at(), calls.get(1).at()).toMillis();
            assertTrue(apart >= 1_500 && apart <= 5_000, apart + " ms");
            afterARecheck();
            assertEquals(2, calls(cluster, run).size());
        }
    }

    /** The events on `name` as `<type> <reason>`. */
    private static List<String> typed(MockCluster cluster, String name) {
        return cluster.eventsOn(name).stream()
                .map(event -> event.getType() + " " + event.getReason())
                .toList();
    }

    /** R29: a run's phase events and their types. */
    @Test
    void aFailedRunsEventIsAWarning() {
        try (MockCluster cluster = MockCluster.started(4)) {
            String run = MockCluster.runName(1);
            List<Answer> answers = new ArrayList<>(
                    List.of(Answer.of(200, "{\"recorded\": true, \"state\": \"running\", \"deciding\": true}")));
            cluster.orchestrator.runs(request -> answers.isEmpty()
                    ? Answer.of(200, "{\"recorded\": true, \"state\": \"failed\"}")
                    : answers.removeFirst());
            cluster.createRun(1);
            cluster.awaitRunPhase(run, "Failed");
            MockCluster.await(
                    "the phase events of " + run,
                    MockCluster.WAIT,
                    () -> typed(cluster, run),
                    seen -> seen.containsAll(List.of("Normal Pending", "Normal Running", "Warning Failed")));
            assertFalse(typed(cluster, run).contains("Normal Failed"));
        }
    }

    /** R29: a refused run's and a refused message's events and their types. */
    @Test
    void aRefusedRunsAndMessagesEventsAreWarnings() {
        try (MockCluster cluster = MockCluster.stopped(4)) {
            String run = cluster.createRun(1).getMetadata().getName();
            String message = cluster.createMessage(1, run, RunMessageType.reply)
                    .getMetadata()
                    .getName();
            cluster.orchestrator.runs(
                    request -> Answer.of(200, "{\"recorded\": false, \"refused\": \"no playbook named x\"}"));
            cluster.start();
            cluster.awaitRunPhase(run, PlaybookRunReconciler.REFUSED);
            cluster.awaitMessagePhase(message, PlaybookRunReconciler.REFUSED);
            for (String name : List.of(run, message)) {
                MockCluster.await(
                        "the refusal's event on " + name,
                        MockCluster.WAIT,
                        () -> typed(cluster, name),
                        seen -> seen.contains("Warning " + PlaybookRunReconciler.REFUSED));
                assertFalse(typed(cluster, name).contains("Normal " + PlaybookRunReconciler.REFUSED), name);
            }
        }
    }

    /**
     * R27: a failed call (503) changes no status, gets a Warning event on the run, and is retried, here after about 2
     * seconds, JOSDK's first retry.
     */
    @Test
    void aFailedCallChangesNoStatusAndIsRetried() throws InterruptedException {
        try (MockCluster cluster = MockCluster.started(4)) {
            String run = MockCluster.runName(1);
            List<Answer> answers = new ArrayList<>(List.of(Answer.of(503, "{\"detail\": \"database unavailable\"}")));
            cluster.orchestrator.runs(request -> answers.isEmpty()
                    ? Answer.of(200, "{\"recorded\": true, \"state\": \"running\"}")
                    : answers.removeFirst());
            cluster.createRun(1);
            awaitCalls(cluster, run, 1);
            cluster.awaitEvents(run, PlaybookRunReconciler.CALL_FAILED);
            PlaybookRun pending = cluster.readRun(run);
            assertEquals(PlaybookRunReconciler.PENDING, pending.getStatus().getPhase());
            assertNull(pending.getStatus().getConditions());
            cluster.awaitRunPhase(run, "Running");
            List<StubOrchestrator.Request> calls = calls(cluster, run);
            long apart = Duration.between(calls.get(0).at(), calls.get(1).at()).toMillis();
            assertTrue(apart >= 1_500, apart + " ms");
        }
    }

    /**
     * R27: the run controller's retry and namespace are the FactoryJob controller's, its maximum interval 10 minutes.
     */
    @Test
    void itIsRetriedAsTheFactoryJobController() {
        assertEquals(Duration.ofMinutes(10), PlaybookRunReconciler.MAX_INTERVAL);
        try (MockCluster cluster = MockCluster.started(4)) {
            RetryExecution runs = cluster.runConfiguration().getRetry().initExecution();
            RetryExecution jobs = cluster.configuration().getRetry().initExecution();
            for (int i = 0; i < 20; i++) {
                assertEquals(jobs.nextDelay(), runs.nextDelay());
            }
            assertEquals(Optional.of(60_000L), runs.nextDelay());
            assertEquals(
                    Optional.of(Duration.ofMinutes(10)),
                    cluster.runConfiguration().maxReconciliationInterval());
            assertEquals(
                    cluster.configuration().getEffectiveNamespaces(),
                    cluster.runConfiguration().getEffectiveNamespaces());
        }
    }
}
