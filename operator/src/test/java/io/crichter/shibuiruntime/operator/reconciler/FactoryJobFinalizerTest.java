package io.crichter.shibuiruntime.operator.reconciler;

import static io.crichter.shibuiruntime.operator.reconciler.MockCluster.afterARecheck;
import static io.crichter.shibuiruntime.operator.reconciler.MockCluster.running;
import static io.crichter.shibuiruntime.operator.reconciler.MockCluster.terminated;
import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertFalse;
import static org.junit.jupiter.api.Assertions.assertNotNull;
import static org.junit.jupiter.api.Assertions.assertNull;
import static org.junit.jupiter.api.Assertions.assertTrue;

import io.crichter.shibuiruntime.operator.reconciler.StubOrchestrator.Answer;
import io.crichter.shibuiruntime.operator.resource.FactoryJob;
import io.crichter.shibuiruntime.operator.resource.FactoryJobPhase;
import io.crichter.shibuiruntime.operator.resource.FactoryJobStatus;
import io.fabric8.kubernetes.api.model.ConditionBuilder;
import io.fabric8.kubernetes.api.model.Pod;
import io.fabric8.kubernetes.api.model.batch.v1.Job;
import io.fabric8.kubernetes.client.utils.KubernetesSerialization;
import java.time.Instant;
import java.time.temporal.ChronoUnit;
import java.util.List;
import org.junit.jupiter.api.Test;
import tools.jackson.databind.JsonNode;

/**
 * Operator A5: the finalizer that holds a FactoryJob until its end is reported (R17b, D23), and a FactoryJob deleted
 * before its end (R15b), the sync call stubbed.
 */
class FactoryJobFinalizerTest {
    private static final KubernetesSerialization SERIALIZATION = new KubernetesSerialization();
    private static final String OTHER_FINALIZER = "test.shibui-runtime.crichter.io/other";
    private static final String UNAVAILABLE = "{\"detail\": \"database unavailable\"}";

    /** A started worker: the FactoryJob's Job, its pod, the worker container running, the FactoryJob Running. */
    private record Worker(String name, Job job, Pod pod, Instant startedAt) {}

    private static Worker worker(MockCluster cluster, int number) {
        String name = cluster.create(number).getMetadata().getName();
        Job job = cluster.awaitJob("factory-worker-" + name + "-0");
        Instant startedAt = Instant.now().truncatedTo(ChronoUnit.SECONDS);
        Pod pod = cluster.pod(job, running(startedAt));
        cluster.awaitPhase(name, FactoryJobPhase.Running);
        return new Worker(name, job, pod, startedAt);
    }

    /** The bodies of the reports of the FactoryJob `name`, in order. */
    private static List<JsonNode> reports(MockCluster cluster, String name) {
        return cluster.orchestrator.requests().stream()
                .filter(request -> request.path().equals("/jobs/" + name + "/observed"))
                .map(request -> SERIALIZATION.unmarshal(request.body(), JsonNode.class))
                .toList();
    }

    /** The DELETEs of Jobs the API server has received, by path. */
    private static List<String> jobDeletes(MockCluster cluster) {
        return cluster.received("DELETE").stream()
                .filter(path -> path.startsWith(MockCluster.JOBS))
                .toList();
    }

    /** A FactoryJob created with the given finalizers and status, as an earlier operator left it. */
    private static String found(MockCluster cluster, int number, FactoryJobStatus status, String... finalizers) {
        FactoryJob factoryJob = MockCluster.factoryJob(number);
        for (String finalizer : finalizers) {
            factoryJob.addFinalizer(finalizer);
        }
        FactoryJob created = cluster.client.resource(factoryJob).create();
        if (status != null) {
            created.setStatus(status);
            cluster.client.resource(created).updateStatus();
        }
        return created.getMetadata().getName();
    }

    private static FactoryJobStatus ended(boolean reported) {
        FactoryJobStatus status = new FactoryJobStatus();
        status.setPhase(FactoryJobPhase.Failed);
        status.setReason("JobGone");
        status.setMessage(FactoryJobReconciler.JOB_GONE_MESSAGE);
        status.setRestarts(0);
        status.setFinishedAt(Instant.now());
        if (reported) {
            status.setConditions(List.of(new ConditionBuilder()
                    .withType(FactoryJobReconciler.REPORTED)
                    .withStatus("True")
                    .withReason("Recorded")
                    .withLastTransitionTime(
                            Instant.now().truncatedTo(ChronoUnit.SECONDS).toString())
                    .build()));
        }
        return status;
    }

    /** Operator R17b and R8: a new FactoryJob that waits for the one slot. */
    @Test
    void theFinalizerIsOnAWaitingFactoryJobBeforeItsConfigMap() {
        try (MockCluster cluster = MockCluster.started(1)) {
            String first = cluster.create(1).getMetadata().getName();
            cluster.awaitJob("factory-worker-" + first + "-0");
            assertTrue(cluster.read(first).hasFinalizer(FactoryJobReconciler.FINALIZER));
            String waiting = cluster.create(2).getMetadata().getName();
            FactoryJob pending = cluster.awaitPhase(waiting, FactoryJobPhase.Pending);
            assertTrue(pending.hasFinalizer(FactoryJobReconciler.FINALIZER));
            afterARecheck();
            assertNull(cluster.configMap(waiting));
            assertNotNull(cluster.configMap(first));
        }
    }

    /**
     * Operator R17b: FactoryJobs an earlier operator left: one without a status, one ended and not Reported, one
     * Reported with the finalizer and another one, and one Reported without it.
     */
    @Test
    void theFinalizerIsAddedToOneFoundWithoutItAndRemovedFromOneReported() {
        try (MockCluster cluster = MockCluster.stopped(4)) {
            String fresh = found(cluster, 1, null);
            String endedNotReported = found(cluster, 2, ended(false));
            String reportedHeld = found(cluster, 3, ended(true), FactoryJobReconciler.FINALIZER, OTHER_FINALIZER);
            String reportedFree = found(cluster, 4, ended(true));
            FactoryJob free = cluster.read(reportedFree);
            cluster.orchestrator.answer(Answer.of(503, UNAVAILABLE));
            cluster.start();

            MockCluster.await(
                    fresh + " held",
                    MockCluster.WAIT,
                    () -> cluster.read(fresh),
                    fj -> fj.hasFinalizer(FactoryJobReconciler.FINALIZER));
            MockCluster.await(
                    endedNotReported + " held, not Reported",
                    MockCluster.WAIT,
                    () -> cluster.read(endedNotReported),
                    fj -> fj.hasFinalizer(FactoryJobReconciler.FINALIZER)
                            && FactoryJobReconciler.reported(fj).isEmpty());
            cluster.awaitReported(endedNotReported);
            MockCluster.await(
                    reportedHeld + " without the report's finalizer",
                    MockCluster.WAIT,
                    () -> cluster.read(reportedHeld),
                    fj -> fj.getMetadata().getFinalizers().equals(List.of(OTHER_FINALIZER)));

            afterARecheck();
            FactoryJob after = cluster.read(reportedFree);
            assertFalse(after.hasFinalizer(FactoryJobReconciler.FINALIZER));
            assertEquals(
                    free.getMetadata().getResourceVersion(), after.getMetadata().getResourceVersion());
            assertEquals(List.of(), reports(cluster, reportedFree));
            assertEquals(List.of(), reports(cluster, reportedHeld));
        }
    }

    /**
     * Operator R15b, R17, R17b and D23: a FactoryJob deleted while its worker runs, its Job held being deleted for
     * longer than a recheck, whose container then exits with 143 and no outcome; its first report isn't recorded.
     */
    @Test
    void aFactoryJobDeletedWhileItsWorkerRunsEndsDeleted() {
        try (MockCluster cluster = MockCluster.started(4)) {
            Worker worker = worker(cluster, 1);
            String jobName = worker.job().getMetadata().getName();
            cluster.holdJob(worker.job());
            cluster.orchestrator.answer(Answer.of(503, UNAVAILABLE));
            cluster.deleteFactoryJob(worker.name());
            MockCluster.await(
                    "the Job " + jobName + " being deleted",
                    MockCluster.WAIT,
                    () -> cluster.job(jobName),
                    job -> job.getMetadata().getDeletionTimestamp() != null);
            afterARecheck();
            assertEquals(
                    FactoryJobPhase.Running,
                    cluster.read(worker.name()).getStatus().getPhase());
            // a Job already being deleted isn't deleted again: once the operator's cache can show the delete, a recheck
            // sends no other
            List<String> deleted = jobDeletes(cluster);
            assertFalse(deleted.isEmpty());
            afterARecheck();
            assertEquals(deleted, jobDeletes(cluster));

            // the delete stops the worker with SIGTERM
            cluster.state(
                    worker.pod(),
                    terminated(143, "Error", "", worker.startedAt().toString()));
            FactoryJob failed = cluster.awaitPhase(worker.name(), FactoryJobPhase.Failed);
            assertTrue(failed.hasFinalizer(FactoryJobReconciler.FINALIZER));
            assertNotNull(failed.getMetadata().getDeletionTimestamp());
            FactoryJobStatus status = failed.getStatus();
            assertEquals(FactoryJobReconciler.DELETED, status.getReason());
            assertEquals(FactoryJobReconciler.DELETED_MESSAGE, status.getMessage());
            assertEquals(143, status.getExitCode());
            assertNull(status.getOutcome());
            assertEquals(0, status.getRestarts());

            cluster.awaitFactoryJobGone(worker.name());
            List<JsonNode> reports = reports(cluster, worker.name());
            assertEquals(2, reports.size());
            assertEquals(
                    SERIALIZATION.unmarshal(
                            """
                            {"version": 1, "phase": "Failed", "exit_code": 143, "reason": "Deleted",
                             "message": "the FactoryJob was deleted before its end", "restarts": 0,
                             "pod": "%s", "started_at": "%s"}
                            """.formatted(worker.pod().getMetadata().getName(), worker.startedAt()), JsonNode.class),
                    reports.getLast());
            assertNull(cluster.job("factory-worker-" + worker.name() + "-1"));
            assertTrue(cluster.events(worker.name()).contains("Failed"));
        }
    }

    /** Operator R15b and D21: a FactoryJob deleted while its worker runs, whose container leaves an outcome. */
    @Test
    void aFactoryJobDeletedWhileItsWorkerRunsKeepsItsOutcomesEnd() {
        try (MockCluster cluster = MockCluster.started(4)) {
            Worker worker = worker(cluster, 1);
            String jobName = worker.job().getMetadata().getName();
            cluster.holdJob(worker.job());
            cluster.deleteFactoryJob(worker.name());
            MockCluster.await(
                    "the Job " + jobName + " being deleted",
                    MockCluster.WAIT,
                    () -> cluster.job(jobName),
                    job -> job.getMetadata().getDeletionTimestamp() != null);
            cluster.state(
                    worker.pod(),
                    terminated(
                            1,
                            "Error",
                            TerminationMessageTest.FAILED,
                            worker.startedAt().toString()));

            cluster.awaitFactoryJobGone(worker.name());
            JsonNode report = reports(cluster, worker.name()).getLast();
            assertEquals("Failed", report.get("phase").asString());
            assertEquals("Error", report.get("reason").asString());
            assertEquals(1, report.get("exit_code").asInt());
            assertEquals("", report.get("message").asString());
            assertEquals(SERIALIZATION.unmarshal(TerminationMessageTest.FAILED, JsonNode.class), report.get("outcome"));
        }
    }

    /**
     * Operator R15b, R11 and R7: a FactoryJob deleted while its worker runs, whose container then exits with 3, its
     * message an outcome.
     */
    @Test
    void aFactoryJobDeletedWhoseWorkerExitsWith3EndsDeleted() {
        try (MockCluster cluster = MockCluster.started(4)) {
            Worker worker = worker(cluster, 1);
            String jobName = worker.job().getMetadata().getName();
            cluster.holdJob(worker.job());
            cluster.deleteFactoryJob(worker.name());
            MockCluster.await(
                    "the Job " + jobName + " being deleted",
                    MockCluster.WAIT,
                    () -> cluster.job(jobName),
                    job -> job.getMetadata().getDeletionTimestamp() != null);
            cluster.state(
                    worker.pod(),
                    terminated(
                            3,
                            "Error",
                            TerminationMessageTest.FAILED,
                            worker.startedAt().toString()));

            cluster.awaitFactoryJobGone(worker.name());
            assertEquals(
                    SERIALIZATION.unmarshal(
                            """
                            {"version": 1, "phase": "Failed", "exit_code": 3, "reason": "Deleted",
                             "message": "the FactoryJob was deleted before its end", "restarts": 0,
                             "pod": "%s", "started_at": "%s", "outcome": %s}
                            """.formatted(
                                            worker.pod().getMetadata().getName(),
                                            worker.startedAt(),
                                            TerminationMessageTest.FAILED),
                            JsonNode.class),
                    reports(cluster, worker.name()).getLast());
            List<String> events = cluster.events(worker.name());
            assertFalse(events.contains("Restarting"), events.toString());
            assertFalse(events.contains("Paused"), events.toString());
            assertNull(cluster.job("factory-worker-" + worker.name() + "-1"));
        }
    }

    /** Operator R15b: a FactoryJob deleted while its worker runs, whose Job goes before it shows an end. */
    @Test
    void aFactoryJobDeletedWhoseJobGoesBeforeAnEndEndsDeleted() {
        try (MockCluster cluster = MockCluster.started(4)) {
            Worker worker = worker(cluster, 1);
            cluster.deleteFactoryJob(worker.name());
            cluster.awaitFactoryJobGone(worker.name());
            assertNull(cluster.job(worker.job().getMetadata().getName()));
            assertEquals(
                    SERIALIZATION.unmarshal(
                            """
                            {"version": 1, "phase": "Failed", "reason": "Deleted",
                             "message": "the FactoryJob was deleted before its end", "restarts": 0,
                             "pod": "%s", "started_at": "%s"}
                            """.formatted(worker.pod().getMetadata().getName(), worker.startedAt()), JsonNode.class),
                    reports(cluster, worker.name()).getLast());
        }
    }

    /** Operator R15b and R6: a Pending FactoryJob, waiting for the one slot, deleted. */
    @Test
    void aFactoryJobDeletedBeforeItsStartIsNeverStarted() {
        try (MockCluster cluster = MockCluster.started(1)) {
            String first = cluster.create(1).getMetadata().getName();
            cluster.awaitJob("factory-worker-" + first + "-0");
            String waiting = cluster.create(2).getMetadata().getName();
            cluster.awaitPhase(waiting, FactoryJobPhase.Pending);
            cluster.deleteFactoryJob(waiting);
            cluster.awaitFactoryJobGone(waiting);
            assertEquals(List.of(SERIALIZATION.unmarshal("""
                            {"version": 1, "phase": "Failed", "reason": "Deleted",
                             "message": "the FactoryJob was deleted before its end", "restarts": 0}
                            """, JsonNode.class)), reports(cluster, waiting));
            assertNull(cluster.job("factory-worker-" + waiting + "-0"));
            assertNull(cluster.configMap(waiting));
            assertTrue(cluster.events(waiting).contains("Failed"));
        }
    }

    /** Operator R15b: a Succeeded FactoryJob deleted before its end is recorded. */
    @Test
    void aFactoryJobDeletedAfterItsEndKeepsIt() {
        try (MockCluster cluster = MockCluster.started(4)) {
            cluster.orchestrator.answer(Answer.of(503, UNAVAILABLE), Answer.of(503, UNAVAILABLE));
            Worker worker = worker(cluster, 1);
            cluster.state(
                    worker.pod(),
                    terminated(
                            0,
                            "Completed",
                            TerminationMessageTest.FINISHED,
                            worker.startedAt().toString()));
            cluster.condition(worker.job(), "Complete", "");
            cluster.awaitPhase(worker.name(), FactoryJobPhase.Succeeded);
            cluster.deleteFactoryJob(worker.name());
            cluster.awaitFactoryJobGone(worker.name());
            List<JsonNode> reports = reports(cluster, worker.name());
            assertEquals(3, reports.size());
            for (JsonNode report : reports) {
                assertEquals("Succeeded", report.get("phase").asString());
                assertEquals("Completed", report.get("reason").asString());
            }
        }
    }
}
