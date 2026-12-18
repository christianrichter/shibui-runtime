package io.crichter.shibuiruntime.operator.reconciler;

import static io.crichter.shibuiruntime.operator.reconciler.MockCluster.afterARecheck;
import static io.crichter.shibuiruntime.operator.reconciler.PlaybookRunReconcilerTest.calls;
import static io.crichter.shibuiruntime.operator.reconciler.PlaybookRunReconcilerTest.carried;
import static io.crichter.shibuiruntime.operator.reconciler.PlaybookRunReconcilerTest.factoryJobName;
import static io.crichter.shibuiruntime.operator.reconciler.PlaybookRunReconcilerTest.json;
import static io.crichter.shibuiruntime.operator.reconciler.PlaybookRunReconcilerTest.naming;
import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertFalse;
import static org.junit.jupiter.api.Assertions.assertNotNull;
import static org.junit.jupiter.api.Assertions.assertNull;
import static org.junit.jupiter.api.Assertions.assertTrue;

import io.crichter.shibuiruntime.operator.reconciler.StubOrchestrator.Answer;
import io.crichter.shibuiruntime.operator.resource.FactoryJob;
import io.crichter.shibuiruntime.operator.resource.FactoryJobPhase;
import io.crichter.shibuiruntime.operator.resource.FactoryJobStatus;
import io.crichter.shibuiruntime.operator.resource.PlaybookRun;
import io.crichter.shibuiruntime.operator.resource.RunMessage;
import io.crichter.shibuiruntime.operator.resource.RunMessageStatus;
import io.crichter.shibuiruntime.operator.resource.RunMessageType;
import java.net.URLDecoder;
import java.nio.charset.StandardCharsets;
import java.time.Instant;
import java.util.List;
import java.util.Map;
import java.util.Objects;
import java.util.concurrent.atomic.AtomicReference;
import java.util.function.Function;
import java.util.stream.Stream;
import org.junit.jupiter.api.Test;

/**
 * Operator A7: a run's cancel and its deletion (R30, R31, D29, D30) and R17's held end report of a run's FactoryJob,
 * the run call's and the sync call's server stubbed; both routes with the one token (R20).
 */
class PlaybookRunCancelTest {
    private static final Answer UNAVAILABLE = Answer.of(503, "{\"detail\": \"database unavailable\"}");

    /** The answers to the run calls, changed as the test goes. */
    private static AtomicReference<Function<StubOrchestrator.Request, Answer>> answers(MockCluster cluster) {
        AtomicReference<Function<StubOrchestrator.Request, Answer>> answer =
                new AtomicReference<>(request -> UNAVAILABLE);
        cluster.orchestrator.runs(request -> answer.get().apply(request));
        return answer;
    }

    private static FactoryJob awaitCreated(MockCluster cluster, String name) {
        return MockCluster.await(name + " created", MockCluster.WAIT, () -> cluster.read(name), Objects::nonNull);
    }

    private static FactoryJob awaitDeleting(MockCluster cluster, String name) {
        return MockCluster.await(
                name + " being deleted",
                MockCluster.WAIT,
                () -> cluster.read(name),
                factoryJob -> factoryJob != null && factoryJob.isMarkedForDeletion());
    }

    /** The end reports (`/jobs/<name>/observed`, not the start's) of the FactoryJob `name`. */
    private static List<StubOrchestrator.Request> endReports(MockCluster cluster, String name) {
        return cluster.orchestrator.requests().stream()
                .filter(request -> request.path().equals("/jobs/" + name + "/observed"))
                .filter(request ->
                        !"Running".equals(json(request.body()).path("phase").asString()))
                .toList();
    }

    /** An answer with the verdict on the message `name`, the task in `state`. */
    private static Answer verdict(String name, String verdict, String state) {
        return Answer.of(
                200,
                "{\"recorded\": true, \"state\": \"%s\", \"messages\": [{\"name\": \"%s\", \"verdict\": \"%s\"}]}"
                        .formatted(state, name, verdict));
    }

    /**
     * R30, D29: a `cancel` deletes the run's FactoryJobs while the orchestrator doesn't answer; while the cancel has no
     * verdict, no FactoryJob the answer names is created; once the cancel is Refused, the run gets FactoryJobs again.
     */
    @Test
    void aCancelDeletesTheFactoryJobsAndStopsTheCreatesUntilItIsRefused() {
        try (MockCluster cluster = MockCluster.started(4)) {
            var answer = answers(cluster);
            String run = MockCluster.runName(1);
            answer.set(naming(run, 1, ""));
            cluster.createRun(1);
            awaitCreated(cluster, factoryJobName(1));

            answer.set(request -> UNAVAILABLE);
            String cancel = cluster.createMessage(1, run, RunMessageType.cancel)
                    .getMetadata()
                    .getName();
            awaitDeleting(cluster, factoryJobName(1));
            assertNull(cluster.messagePhase(cancel));

            // the orchestrator answers, naming a FactoryJob, without a verdict on the cancel yet
            answer.set(naming(run, 2, ""));
            int before = calls(cluster, run).size();
            cluster.createMessage(2, run, RunMessageType.reply);
            MockCluster.await(
                    "a call answered", MockCluster.WAIT, () -> calls(cluster, run), calls -> calls.size() > before);
            afterARecheck();
            assertNull(cluster.read(factoryJobName(2)));

            // the cancel refused: the run gets the FactoryJob the answers name
            answer.set(request -> carried(request).contains(cancel)
                    ? verdict(cancel, "refused", "running")
                    : naming(run, 2, "").apply(request));
            cluster.createMessage(3, run, RunMessageType.reply);
            cluster.awaitMessagePhase(cancel, PlaybookRunReconciler.REFUSED);
            awaitCreated(cluster, factoryJobName(2));
            // the writes that follow, the new FactoryJob's start and the first one's report, done before the cluster
            // closes: a watch closed while the mock server still sends their events can block its close (10 s)
            cluster.awaitPhase(factoryJobName(2), FactoryJobPhase.Starting);
            cluster.awaitFactoryJobGone(factoryJobName(1));
        }
    }

    /**
     * R17's M9 paragraph, D29, R15b, R20: the end of a cancelled run's FactoryJob, `Deleted`, isn't reported while the
     * cancel has no verdict, and is once the orchestrator has accepted it; both routes carry the one token.
     */
    @Test
    void theEndReportOfACancelledRunsFactoryJobWaitsForTheRecordedCancel() {
        try (MockCluster cluster = MockCluster.started(4)) {
            var answer = answers(cluster);
            String run = MockCluster.runName(1);
            String name = factoryJobName(1);
            answer.set(naming(run, 1, ""));
            cluster.createRun(1);
            awaitCreated(cluster, name);

            answer.set(request -> UNAVAILABLE);
            String cancel = cluster.createMessage(1, run, RunMessageType.cancel)
                    .getMetadata()
                    .getName();
            cluster.awaitPhase(name, FactoryJobPhase.Failed);
            assertEquals(
                    FactoryJobReconciler.DELETED, cluster.read(name).getStatus().getReason());
            afterARecheck();
            afterARecheck();
            assertEquals(List.of(), endReports(cluster, name));
            assertTrue(cluster.read(name).hasFinalizer(FactoryJobReconciler.FINALIZER));

            answer.set(request -> carried(request).contains(cancel)
                    ? verdict(cancel, "accepted", "cancelled")
                    : Answer.of(200, "{\"recorded\": true, \"state\": \"cancelled\"}"));
            cluster.createMessage(2, run, RunMessageType.reply);
            cluster.awaitMessagePhase(cancel, PlaybookRunReconciler.ACCEPTED);
            cluster.awaitFactoryJobGone(name);
            List<StubOrchestrator.Request> reports = endReports(cluster, name);
            assertEquals(1, reports.size());
            assertEquals(
                    "Deleted", json(reports.getFirst().body()).path("reason").asString());
            cluster.awaitRunPhase(run, "Cancelled");

            List<StubOrchestrator.Request> all = cluster.orchestrator.all();
            assertTrue(all.stream().anyMatch(request -> request.path().startsWith("/runs/")));
            assertTrue(all.stream().anyMatch(request -> request.path().startsWith("/jobs/")));
            for (StubOrchestrator.Request request : all) {
                assertEquals("Bearer " + StubOrchestrator.TOKEN, request.authorization(), request.path());
            }
        }
    }

    /**
     * R31, D30, R17's M9 paragraph: a deleted run's FactoryJobs are deleted and none is created; it is called with
     * `deleted` true, and its finalizer stays through a failed call and an answer that doesn't say `recorded`, going
     * once one does; its FactoryJob's end is reported only after that.
     */
    @Test
    void aDeletedRunsFinalizerGoesOnlyOnceItsDeletionIsRecorded() {
        try (MockCluster cluster = MockCluster.started(4)) {
            var answer = answers(cluster);
            String run = MockCluster.runName(1);
            String name = factoryJobName(1);
            answer.set(naming(run, 1, ""));
            cluster.createRun(1);
            awaitCreated(cluster, name);

            // deleted while the operator is stopped, so that every call from its start on comes after the delete
            cluster.stop();
            answer.set(request -> UNAVAILABLE);
            cluster.deleteRun(run);
            int before = calls(cluster, run).size();
            cluster.start();
            cluster.awaitPhase(name, FactoryJobPhase.Failed);
            afterARecheck();
            int failed = calls(cluster, run).size();
            assertTrue(failed > before, "no call while the orchestrator didn't answer");
            assertEquals(List.of(), endReports(cluster, name));
            assertTrue(cluster.readRun(run).hasFinalizer(PlaybookRunReconciler.RECORD));

            // an answer that doesn't say `recorded`, naming a FactoryJob to create
            answer.set(request -> Answer.of(
                    200,
                    "{\"recorded\": false, \"factory_jobs\": [{\"name\": \"%s\", \"job\": %s}]}"
                            .formatted(factoryJobName(2), PlaybookRunReconcilerTest.job(run, 2))));
            cluster.createMessage(1, run, RunMessageType.reply);
            MockCluster.await(
                    "a call answered", MockCluster.WAIT, () -> calls(cluster, run), calls -> calls.size() > failed);
            afterARecheck();
            assertNotNull(cluster.readRun(run));
            assertNull(cluster.read(factoryJobName(2)));
            assertEquals(List.of(), endReports(cluster, name));

            answer.set(request -> Answer.of(200, "{\"recorded\": true, \"state\": \"cancelled\"}"));
            cluster.createMessage(2, run, RunMessageType.reply);
            MockCluster.await("the run gone", MockCluster.WAIT, () -> cluster.readRun(run), Objects::isNull);
            cluster.awaitFactoryJobGone(name);
            Instant recorded = calls(cluster, run).getLast().at();
            assertTrue(endReports(cluster, name).getFirst().at().isAfter(recorded));
            List<StubOrchestrator.Request> calls = calls(cluster, run);
            for (StubOrchestrator.Request call : calls.subList(before, calls.size())) {
                assertTrue(json(call.body()).path("deleted").asBoolean(), call.body());
            }
        }
    }

    /** R31, R29: a Refused run is called once it is being deleted, and goes once that call is answered `refused`. */
    @Test
    void aRefusedRunGoesOnceItsDeletionIsAnsweredRefused() {
        try (MockCluster cluster = MockCluster.stopped(4)) {
            String run =
                    PlaybookRunReconcilerTest.found(cluster, 1, PlaybookRunReconciler.REFUSED, "no playbook named x");
            cluster.orchestrator.runs(
                    request -> Answer.of(200, "{\"recorded\": false, \"refused\": \"no playbook named x\"}"));
            cluster.start();
            afterARecheck();
            assertEquals(List.of(), calls(cluster, run));
            cluster.deleteRun(run);
            MockCluster.await("the run gone", MockCluster.WAIT, () -> cluster.readRun(run), Objects::isNull);
            assertTrue(
                    json(calls(cluster, run).getFirst().body()).path("deleted").asBoolean());
        }
    }

    /** A message created as given, with the label naming `labelled` when it isn't null. */
    private static RunMessage created(MockCluster cluster, int number, String run, String labelled) {
        RunMessage message = MockCluster.message(number, run, RunMessageType.cancel);
        if (labelled != null) {
            message.getMetadata().setLabels(Map.of(PlaybookRunReconciler.RUN_LABEL, labelled));
        }
        return cluster.client.resource(message).create();
    }

    /** R29: the message's verdict, as the run controller writes it. */
    private static void verdict(MockCluster cluster, RunMessage message, String phase) {
        RunMessage read = cluster.readMessage(message.getMetadata().getName());
        RunMessageStatus status = new RunMessageStatus();
        status.setPhase(phase);
        read.setStatus(status);
        cluster.client.resource(read).updateStatus();
    }

    /** The label selectors of the RunMessages' lists the API server received, decoded, in order. */
    private static List<String> selectors(MockCluster cluster) {
        return cluster.receivedWithQuery("GET").stream()
                .filter(path -> path.split("\\?", 2)[0].equals(MockCluster.RUNMESSAGES))
                .map(path -> {
                    String query = path.contains("?") ? path.split("\\?", 2)[1] : "";
                    return Stream.of(query.split("&"))
                            .filter(parameter -> parameter.startsWith("labelSelector="))
                            .map(parameter -> URLDecoder.decode(
                                    parameter.substring("labelSelector=".length()), StandardCharsets.UTF_8))
                            .findFirst()
                            .orElse("none: " + path);
                })
                .toList();
    }

    /**
     * R17's M9 paragraph, R25, decision 9: the end report waits for its own run's cancel without a verdict, one made
     * with `kubectl` before the run's reconcile has labelled it and after, and one made with the label; not for another
     * run's cancel, labelled or not; and, as accepted, not for one to its run labelled with another run. The messages
     * are read from the API server by two label selectors, the unlabelled ones first.
     */
    @Test
    void theEndReportWaitsForItsOwnRunsCancelOnly() {
        try (MockCluster cluster = MockCluster.stopped(4)) {
            PlaybookRun run = cluster.createRun(1);
            String name = run.getMetadata().getName();
            String other = cluster.createRun(2).getMetadata().getName();
            FactoryJob factoryJob = MockCluster.factoryJob(1);
            factoryJob.getMetadata().setOwnerReferences(List.of(PlaybookRunReconciler.ownerReference(run)));
            assertFalse(FactoryJobReconciler.held(cluster.client, factoryJob));

            created(cluster, 1, other, null);
            created(cluster, 2, other, other);
            assertFalse(FactoryJobReconciler.held(cluster.client, factoryJob));

            RunMessage byKubectl = created(cluster, 3, name, null);
            assertTrue(FactoryJobReconciler.held(cluster.client, factoryJob));
            // labelled and owned as the run's reconcile patches it (R25)
            PlaybookRunReconciler.metadata(
                    cluster.client,
                    RunMessage.class,
                    byKubectl,
                    Map.of(
                            "labels",
                            Map.of(PlaybookRunReconciler.RUN_LABEL, name),
                            "ownerReferences",
                            List.of(PlaybookRunReconciler.ownerReference(run))));
            assertTrue(FactoryJobReconciler.held(cluster.client, factoryJob));
            verdict(cluster, byKubectl, PlaybookRunReconciler.ACCEPTED);
            assertFalse(FactoryJobReconciler.held(cluster.client, factoryJob));

            RunMessage byTheApi = created(cluster, 4, name, name);
            assertTrue(FactoryJobReconciler.held(cluster.client, factoryJob));
            verdict(cluster, byTheApi, PlaybookRunReconciler.REFUSED);
            assertFalse(FactoryJobReconciler.held(cluster.client, factoryJob));

            created(cluster, 5, name, other);
            assertFalse(FactoryJobReconciler.held(cluster.client, factoryJob));

            List<String> selectors = selectors(cluster);
            // eight waits, each two lists
            assertEquals(16, selectors.size(), selectors.toString());
            for (int i = 0; i < selectors.size(); i += 2) {
                assertEquals(
                        List.of("!" + PlaybookRunReconciler.RUN_LABEL, PlaybookRunReconciler.RUN_LABEL + "=" + name),
                        selectors.subList(i, i + 2));
            }
        }
    }

    /** R17's M9 paragraph: a FactoryJob whose run is gone (404) is reported as before. */
    @Test
    void aFactoryJobWhoseRunIsGoneIsReportedAsBefore() {
        try (MockCluster cluster = MockCluster.stopped(4)) {
            PlaybookRun gone = MockCluster.run(9);
            gone.getMetadata().setUid("5b0c2a1e-dead-4000-8000-000000000009");
            FactoryJob orphan = MockCluster.factoryJob(1);
            orphan.addFinalizer(FactoryJobReconciler.FINALIZER);
            orphan.getMetadata().setOwnerReferences(List.of(PlaybookRunReconciler.ownerReference(gone)));
            FactoryJob created = cluster.client.resource(orphan).create();
            FactoryJobStatus status = new FactoryJobStatus();
            status.setPhase(FactoryJobPhase.Failed);
            status.setReason(FactoryJobReconciler.DELETED);
            status.setMessage(FactoryJobReconciler.DELETED_MESSAGE);
            status.setRestarts(0);
            status.setFinishedAt(Instant.now());
            created.setStatus(status);
            cluster.client.resource(created).updateStatus();
            cluster.start();
            cluster.awaitReported(created.getMetadata().getName());
        }
    }
}
