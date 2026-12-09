package io.crichter.shibuiruntime.operator.reconciler;

import static io.crichter.shibuiruntime.operator.reconciler.MockCluster.afterARecheck;
import static io.crichter.shibuiruntime.operator.reconciler.MockCluster.running;
import static io.crichter.shibuiruntime.operator.reconciler.MockCluster.terminated;
import static io.crichter.shibuiruntime.operator.reconciler.MockCluster.waiting;
import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertFalse;
import static org.junit.jupiter.api.Assertions.assertNotNull;
import static org.junit.jupiter.api.Assertions.assertNull;
import static org.junit.jupiter.api.Assertions.assertTrue;

import io.crichter.shibuiruntime.operator.resource.FactoryJob;
import io.crichter.shibuiruntime.operator.resource.FactoryJobPhase;
import io.crichter.shibuiruntime.operator.resource.FactoryJobStatus;
import io.fabric8.kubernetes.api.model.Pod;
import io.fabric8.kubernetes.api.model.batch.v1.Job;
import io.fabric8.kubernetes.client.utils.KubernetesSerialization;
import java.time.Duration;
import java.time.Instant;
import java.time.temporal.ChronoUnit;
import java.util.ArrayList;
import java.util.List;
import org.junit.jupiter.api.Test;
import tools.jackson.databind.JsonNode;
import tools.jackson.databind.node.ObjectNode;

/**
 * Operator A1 and A5: following a FactoryJob's Job and pod to its end (R5, R11 to R16, D7, D8), and the worker's
 * outcome and the liveness probe's marker in its terminated message (D21).
 */
class FactoryJobWatchingTest {
    private static final KubernetesSerialization SERIALIZATION = new KubernetesSerialization();
    private static final String ZERO_TIME = "1970-01-01T00:00:00Z";
    private static final Duration AFTER_THE_PAUSE = Duration.ofSeconds(61);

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

    /** The worker ends with `exitCode`, and its Job's condition `type` is set with `reason`. */
    private static void ends(
            MockCluster cluster, Worker worker, int exitCode, String reason, String message, String type, String why) {
        cluster.state(
                worker.pod(),
                terminated(exitCode, reason, message, worker.startedAt().toString()));
        cluster.condition(worker.job(), type, why);
    }

    /** Operator R5 and R16: a worker container's start. */
    @Test
    void aStartMakesItRunning() {
        try (MockCluster cluster = MockCluster.started(4)) {
            Worker worker = worker(cluster, 1);
            FactoryJobStatus status = cluster.read(worker.name()).getStatus();
            assertEquals(worker.startedAt(), status.getStartedAt());
            assertEquals(worker.pod().getMetadata().getName(), status.getPodName());
            cluster.awaitEvents(worker.name(), "Queued", "JobCreated", "Started");
        }
    }

    /** Operator R5: a container lost after its start was seen (exit 137, `ContainerStatusUnknown`, no startedAt). */
    @Test
    void aContainerLostAfterItsStartIsAnError() {
        try (MockCluster cluster = MockCluster.started(4)) {
            Worker worker = worker(cluster, 1);
            cluster.state(worker.pod(), terminated(137, "ContainerStatusUnknown", "lost", null));
            cluster.condition(worker.job(), "Failed", "BackoffLimitExceeded");
            FactoryJobStatus status =
                    cluster.awaitPhase(worker.name(), FactoryJobPhase.Failed).getStatus();
            assertEquals("Error", status.getReason());
            assertEquals(137, status.getExitCode());
            assertEquals("ContainerStatusUnknown, BackoffLimitExceeded: lost", status.getMessage());
            assertEquals(0, status.getRestarts());
        }
    }

    /** Operator R11, D7, D8, R7 and R16: an exit with 3. */
    @Test
    void aConfigurationCheckGetsANewPodAfterThePause() {
        try (MockCluster cluster = MockCluster.started(4)) {
            Worker worker = worker(cluster, 1);
            ends(cluster, worker, 3, "Error", "FACTORY_S3_BUCKET: no such bucket", "Failed", "BackoffLimitExceeded");
            FactoryJob pending = cluster.awaitPhase(worker.name(), FactoryJobPhase.Pending);
            FactoryJobStatus status = pending.getStatus();
            assertEquals(1, status.getRestarts());
            assertEquals("ConfigurationCheck", status.getReason());
            assertEquals("FACTORY_S3_BUCKET: no such bucket", status.getMessage());
            assertEquals(3, status.getExitCode());
            cluster.awaitEvents(worker.name(), "Restarting", "Paused");

            afterARecheck();
            assertNotNull(cluster.job(worker.job().getMetadata().getName()));
            assertEquals(1, cluster.jobs().size());
            cluster.clock.advance(AFTER_THE_PAUSE);
            cluster.awaitJob("factory-worker-" + worker.name() + "-1");
            FactoryJobStatus restarted =
                    cluster.awaitPhase(worker.name(), FactoryJobPhase.Starting).getStatus();
            assertNull(restarted.getReason());
            assertNull(restarted.getExitCode());
            assertNull(restarted.getStartedAt());
        }
    }

    /** Operator R11, R15 and D7: an exit with 4 is no pre-start end since M8's cleanup, but an error, no new pod. */
    @Test
    void anExitWith4IsAnError() {
        try (MockCluster cluster = MockCluster.started(4)) {
            Worker worker = worker(cluster, 1);
            ends(cluster, worker, 4, "Error", "an old worker's exit", "Failed", "BackoffLimitExceeded");
            FactoryJobStatus status =
                    cluster.awaitPhase(worker.name(), FactoryJobPhase.Failed).getStatus();
            assertEquals("Error", status.getReason());
            assertEquals(4, status.getExitCode());
            assertEquals(0, status.getRestarts());
            afterARecheck();
            assertEquals(1, cluster.jobs().size());
        }
    }

    /** Operator R12 and R5: a Failed Job whose worker container was stopped before it started. */
    @Test
    void aJobThatEndedBeforeItsWorkerStartedIsNotStarted() {
        try (MockCluster cluster = MockCluster.started(4)) {
            String name = cluster.create(1).getMetadata().getName();
            Job job = cluster.awaitJob("factory-worker-" + name + "-0");
            cluster.pod(job, terminated(137, "ContainerStatusUnknown", "", ZERO_TIME));
            afterARecheck();
            assertEquals(
                    FactoryJobPhase.Starting, cluster.read(name).getStatus().getPhase());
            cluster.condition(job, "Failed", "BackoffLimitExceeded");
            FactoryJobStatus status =
                    cluster.awaitPhase(name, FactoryJobPhase.Pending).getStatus();
            assertEquals(1, status.getRestarts());
            assertEquals(FactoryJobReconciler.NOT_STARTED, status.getReason());
            assertEquals("ContainerStatusUnknown", status.getMessage());
            assertNull(status.getStartedAt());
            cluster.awaitEvents(name, "Restarting", "Paused");
        }
    }

    /** Operator R12: a Failed Job without a pod. */
    @Test
    void aJobThatEndedWithoutAPodIsNotStarted() {
        try (MockCluster cluster = MockCluster.started(4)) {
            String name = cluster.create(1).getMetadata().getName();
            Job job = cluster.awaitJob("factory-worker-" + name + "-0");
            cluster.awaitPhase(name, FactoryJobPhase.Starting);
            cluster.condition(job, "Failed", "PodFailurePolicy");
            FactoryJobStatus status =
                    cluster.awaitPhase(name, FactoryJobPhase.Pending).getStatus();
            assertEquals(FactoryJobReconciler.NOT_STARTED, status.getReason());
            assertEquals("no pod", status.getMessage());
        }
    }

    /** Operator R12 and R15: a Complete Job without a pod, whose worker's start the operator never saw. */
    @Test
    void aCompleteJobWithoutASeenStartSucceeds() {
        try (MockCluster cluster = MockCluster.started(4)) {
            String name = cluster.create(1).getMetadata().getName();
            Job job = cluster.awaitJob("factory-worker-" + name + "-0");
            cluster.awaitPhase(name, FactoryJobPhase.Starting);
            cluster.condition(job, "Complete", "");
            FactoryJobStatus status = MockCluster.await(
                            "the end of " + name,
                            MockCluster.WAIT,
                            () -> cluster.read(name),
                            fj -> fj.getStatus().getPhase() != FactoryJobPhase.Starting)
                    .getStatus();
            assertEquals(FactoryJobPhase.Succeeded, status.getPhase());
            assertEquals("Completed", status.getReason());
            assertNull(status.getExitCode());
            assertEquals(0, status.getRestarts());
        }
    }

    /**
     * Operator R15a and R12: a Starting FactoryJob without a pod, its Job deleted by hand while the operator is stopped
     * and held past 5 minutes after its creation.
     */
    @Test
    void aJobDeletedByHandGetsNoMark() {
        try (MockCluster cluster = MockCluster.started(4)) {
            String name = cluster.create(1).getMetadata().getName();
            Job job = cluster.awaitJob("factory-worker-" + name + "-0");
            cluster.awaitPhase(name, FactoryJobPhase.Starting);
            // deleted while the operator is stopped: a running operator's Job cache can lag the delete, and its
            // 5-minute recheck could then write R12's mark; a started one reconciles only once its informers have
            // listed the Job, being deleted
            cluster.stop();
            cluster.holdJob(job);
            cluster.deleteJob(job.getMetadata().getName());
            cluster.start();
            cluster.clock.advance(Duration.ofMinutes(5));
            afterARecheck();
            FactoryJobStatus starting = cluster.read(name).getStatus();
            assertEquals(FactoryJobPhase.Starting, starting.getPhase());
            assertNull(starting.getReason());
            cluster.releaseJob(job.getMetadata().getName());
            FactoryJobStatus status =
                    cluster.awaitPhase(name, FactoryJobPhase.Failed).getStatus();
            assertEquals("JobGone", status.getReason());
            assertEquals(0, status.getRestarts());
        }
    }

    /** Operator R12: an operator restarted between R12's mark and its delete. */
    @Test
    void anOperatorRestartedBeforeTheDeleteDeletesTheJob() {
        try (MockCluster cluster = MockCluster.started(4)) {
            String name = cluster.create(1).getMetadata().getName();
            Job job = cluster.awaitJob("factory-worker-" + name + "-0");
            cluster.awaitPhase(name, FactoryJobPhase.Starting);
            cluster.stop();
            // the mark as the operator writes it before its delete
            FactoryJob marked = cluster.read(name);
            marked.getStatus().setReason(FactoryJobReconciler.NOT_STARTED);
            marked.getStatus().setMessage("no pod");
            cluster.client.resource(marked).updateStatus();
            cluster.start();
            cluster.awaitGone(job.getMetadata().getName());
            FactoryJobStatus status =
                    cluster.awaitPhase(name, FactoryJobPhase.Pending).getStatus();
            assertEquals(1, status.getRestarts());
            assertEquals(FactoryJobReconciler.NOT_STARTED, status.getReason());
            assertEquals("no pod", status.getMessage());
        }
    }

    /** Operator R12, D8 and R7: a worker container still waiting 5 minutes after its Job's creation. */
    @Test
    void aWorkerNotStartedAfterFiveMinutesIsDeleted() {
        try (MockCluster cluster = MockCluster.started(4)) {
            String name = cluster.create(1).getMetadata().getName();
            Job job = cluster.awaitJob("factory-worker-" + name + "-0");
            cluster.pod(job, waiting("ImagePullBackOff"));
            podSeen(cluster, name);
            cluster.clock.advance(Duration.ofMinutes(4));
            afterARecheck();
            assertEquals(
                    FactoryJobPhase.Starting, cluster.read(name).getStatus().getPhase());
            cluster.clock.advance(Duration.ofMinutes(1));
            cluster.awaitGone(job.getMetadata().getName());
            FactoryJobStatus status =
                    cluster.awaitPhase(name, FactoryJobPhase.Pending).getStatus();
            assertEquals(1, status.getRestarts());
            assertEquals(FactoryJobReconciler.NOT_STARTED, status.getReason());
            assertEquals("ImagePullBackOff", status.getMessage());
            cluster.awaitEvents(name, "Restarting", "Paused");
        }
    }

    /** Operator R12 and R15a: an operator restarted during R12's delete. */
    @Test
    void anOperatorRestartedDuringTheDeleteFinishesIt() {
        try (MockCluster cluster = MockCluster.started(4)) {
            String name = cluster.create(1).getMetadata().getName();
            Job job = marked(cluster, name);
            cluster.stop();
            cluster.start();
            afterARecheck();
            assertEquals(
                    FactoryJobPhase.Starting, cluster.read(name).getStatus().getPhase());
            cluster.releaseJob(job.getMetadata().getName());
            FactoryJobStatus status =
                    cluster.awaitPhase(name, FactoryJobPhase.Pending).getStatus();
            assertEquals(1, status.getRestarts());
            assertEquals(FactoryJobReconciler.NOT_STARTED, status.getReason());
            assertEquals("ErrImagePull", status.getMessage());
        }
    }

    /** Operator R12, R15a and R5: a worker container that starts during R12's delete, then exits with 1. */
    @Test
    void aWorkerStartedDuringTheDeleteEndsAsAnyOther() {
        try (MockCluster cluster = MockCluster.started(4)) {
            String name = cluster.create(1).getMetadata().getName();
            Job job = marked(cluster, name);
            cluster.stop();
            cluster.start();
            Pod pod = cluster.client
                    .pods()
                    .inNamespace(MockCluster.NAMESPACE)
                    .withLabel(WorkerJob.JOB_NAME_LABEL, job.getMetadata().getName())
                    .list()
                    .getItems()
                    .get(0);
            Instant startedAt = Instant.now().truncatedTo(ChronoUnit.SECONDS);
            cluster.state(pod, running(startedAt));
            cluster.awaitPhase(name, FactoryJobPhase.Running);
            cluster.state(pod, terminated(1, "Error", "killed", startedAt.toString()));
            FactoryJobStatus status =
                    cluster.awaitPhase(name, FactoryJobPhase.Failed).getStatus();
            assertEquals("Error", status.getReason());
            assertEquals(1, status.getExitCode());
            assertEquals("killed", status.getMessage());
            assertEquals(startedAt, status.getStartedAt());
        }
    }

    /** Operator R5 (decision 11): the operator has seen the pod, which a Starting FactoryJob's status names. */
    private static void podSeen(MockCluster cluster, String name) {
        MockCluster.await(
                "the pod of " + name,
                MockCluster.WAIT,
                () -> cluster.read(name).getStatus().getPodName(),
                podName -> podName != null);
    }

    /** R12's mark on a Job that a finalizer of the test holds being deleted. */
    private static Job marked(MockCluster cluster, String name) {
        Job job = cluster.awaitJob("factory-worker-" + name + "-0");
        cluster.holdJob(job);
        cluster.pod(job, waiting("ErrImagePull"));
        podSeen(cluster, name);
        cluster.clock.advance(Duration.ofMinutes(5));
        MockCluster.await(
                "the Job being deleted",
                MockCluster.WAIT,
                () -> cluster.job(job.getMetadata().getName()),
                j -> j.getMetadata().getDeletionTimestamp() != null);
        FactoryJobStatus status = cluster.read(name).getStatus();
        assertEquals(FactoryJobPhase.Starting, status.getPhase());
        assertEquals(FactoryJobReconciler.NOT_STARTED, status.getReason());
        assertEquals("ErrImagePull", status.getMessage());
        return job;
    }

    /** Operator R13, D7 and R7: the 10th and 11th pre-start ends, a second FactoryJob waiting for the one slot. */
    @Test
    void theEleventhPreStartEndFails() {
        try (MockCluster cluster = MockCluster.stopped(1)) {
            String name = cluster.create(1).getMetadata().getName();
            cluster.seed(name, FactoryJobPhase.Pending, 9);
            String waiting = cluster.create(2).getMetadata().getName();
            cluster.start();
            for (int restarts = 9; restarts <= 10; restarts++) {
                Job job = cluster.awaitJob("factory-worker-" + name + "-" + restarts);
                Instant startedAt = Instant.now().truncatedTo(ChronoUnit.SECONDS);
                Pod pod = cluster.pod(job, running(startedAt));
                cluster.awaitPhase(name, FactoryJobPhase.Running);
                cluster.state(pod, terminated(3, "Error", "no bucket", startedAt.toString()));
                cluster.condition(job, "Failed", "BackoffLimitExceeded");
                if (restarts == 9) {
                    assertEquals(
                            10,
                            cluster.awaitPhase(name, FactoryJobPhase.Pending)
                                    .getStatus()
                                    .getRestarts());
                    cluster.clock.advance(AFTER_THE_PAUSE);
                }
            }
            FactoryJobStatus status =
                    cluster.awaitPhase(name, FactoryJobPhase.Failed).getStatus();
            assertEquals("TooManyRestarts", status.getReason());
            assertEquals("ConfigurationCheck: no bucket", status.getMessage());
            assertEquals(10, status.getRestarts());
            assertNotNull(status.getFinishedAt());
            afterARecheck();
            assertEquals(
                    FactoryJobPhase.Pending, cluster.read(waiting).getStatus().getPhase());
            assertNull(cluster.job("factory-worker-" + waiting + "-0"));
            cluster.clock.advance(AFTER_THE_PAUSE);
            cluster.awaitJob("factory-worker-" + waiting + "-0");
            assertNull(cluster.job("factory-worker-" + name + "-11"));
        }
    }

    /** Operator R14: an exit with 2. */
    @Test
    void anInvalidJobFileFails() {
        try (MockCluster cluster = MockCluster.started(4)) {
            Worker worker = worker(cluster, 1);
            ends(cluster, worker, 2, "Error", "job.json: prompt: field required", "Failed", "BackoffLimitExceeded");
            FactoryJobStatus status =
                    cluster.awaitPhase(worker.name(), FactoryJobPhase.Failed).getStatus();
            assertEquals("InvalidJobFile", status.getReason());
            assertEquals("job.json: prompt: field required", status.getMessage());
            assertEquals(2, status.getExitCode());
            cluster.clock.advance(AFTER_THE_PAUSE);
            afterARecheck();
            assertEquals(1, cluster.jobs().size());
        }
    }

    /** Operator R15 and R16: an exit with 0, the Job Complete. */
    @Test
    void anExitWithZeroSucceeds() {
        try (MockCluster cluster = MockCluster.started(4)) {
            Worker worker = worker(cluster, 1);
            ends(cluster, worker, 0, "Completed", "", "Complete", "");
            FactoryJobStatus status =
                    cluster.awaitPhase(worker.name(), FactoryJobPhase.Succeeded).getStatus();
            assertEquals("Completed", status.getReason());
            assertEquals(0, status.getExitCode());
            assertNotNull(status.getFinishedAt());
            assertEquals(worker.pod().getMetadata().getName(), status.getPodName());
            cluster.awaitEvents(worker.name(), "Succeeded");
        }
    }

    /** The body of the end report of the FactoryJob `name` (R17), once it is recorded. */
    private static JsonNode endReport(MockCluster cluster, String name) {
        cluster.awaitReported(name);
        StubOrchestrator.Request request = cluster.orchestrator.requests().stream()
                .filter(each -> each.path().equals("/jobs/" + name + "/observed"))
                .reduce((first, second) -> second)
                .orElseThrow();
        return SERIALIZATION.unmarshal(request.body(), JsonNode.class);
    }

    /**
     * Operator R5, R15, R17 and D21: three workers whose message is an outcome: a `failed` one with exit 1, a `finished`
     * one with exit 0, and a `failed` one with exit 1 whose `reason` the operator doesn't know.
     */
    @Test
    void anOutcomeIsKeptAndTheContainersMessageIsNotTheMessage() {
        String unknown = TerminationMessageTest.FAILED.replace("claude_error", "a_reason_added_later");
        try (MockCluster cluster = MockCluster.started(4)) {
            Worker failed = worker(cluster, 1);
            Worker finished = worker(cluster, 2);
            Worker later = worker(cluster, 3);
            ends(cluster, failed, 1, "Error", TerminationMessageTest.FAILED, "Failed", "BackoffLimitExceeded");
            ends(cluster, finished, 0, "Completed", TerminationMessageTest.FINISHED, "Complete", "");
            ends(cluster, later, 1, "Error", unknown, "Failed", "BackoffLimitExceeded");

            FactoryJobStatus status =
                    cluster.awaitPhase(failed.name(), FactoryJobPhase.Failed).getStatus();
            assertEquals("Error", status.getReason());
            assertEquals(1, status.getExitCode());
            assertEquals("BackoffLimitExceeded", status.getMessage());
            assertEquals(json(TerminationMessageTest.FAILED), status.getOutcome());

            status = cluster.awaitPhase(finished.name(), FactoryJobPhase.Succeeded)
                    .getStatus();
            assertEquals("Completed", status.getReason());
            assertEquals("", status.getMessage());
            assertEquals(json(TerminationMessageTest.FINISHED), status.getOutcome());

            status = cluster.awaitPhase(later.name(), FactoryJobPhase.Failed).getStatus();
            assertEquals("Error", status.getReason());
            assertEquals(json(unknown), status.getOutcome());

            for (Worker worker : List.of(failed, finished, later)) {
                JsonNode report = endReport(cluster, worker.name());
                assertEquals(
                        cluster.read(worker.name()).getStatus().getOutcome(), report.get("outcome"), worker.name());
                assertEquals(
                        worker.pod().getMetadata().getName(), report.get("pod").asString());
                assertEquals(
                        worker.startedAt(),
                        Instant.parse(report.get("started_at").asString()));
            }
            assertEquals(
                    "BackoffLimitExceeded",
                    endReport(cluster, failed.name()).get("message").asString());
        }
    }

    /**
     * Operator R5 and D21: four workers that exit with 1, their messages a log's end, a `failed` outcome without
     * `detail`, one with `version` 2 and one without a `state`.
     */
    @Test
    void aMessageThatIsNoOutcomeStaysTheMessage() {
        String failed = TerminationMessageTest.FAILED;
        List<String> messages = List.of(
                "Traceback (most recent call last):\nRuntimeError: boom",
                failed.replace("\"detail\":\"exit 1\"", "\"detail\":null"),
                failed.replace("\"version\":1", "\"version\":2"),
                failed.replace("\"state\":\"failed\",", ""));
        try (MockCluster cluster = MockCluster.started(4)) {
            List<Worker> workers = new ArrayList<>();
            for (int i = 0; i < messages.size(); i++) {
                workers.add(worker(cluster, i + 1));
            }
            for (int i = 0; i < messages.size(); i++) {
                ends(cluster, workers.get(i), 1, "Error", messages.get(i), "Failed", "BackoffLimitExceeded");
            }
            for (int i = 0; i < messages.size(); i++) {
                String name = workers.get(i).name();
                FactoryJobStatus status =
                        cluster.awaitPhase(name, FactoryJobPhase.Failed).getStatus();
                assertEquals("Error", status.getReason(), name);
                assertEquals("BackoffLimitExceeded: " + messages.get(i), status.getMessage(), name);
                assertNull(status.getOutcome(), name);
                assertFalse(endReport(cluster, name).has("outcome"), name);
            }
        }
    }

    /** Operator R15 and D21: the liveness probe's marker, a kill with SIGTERM. */
    @Test
    void theLivenessProbesMarkerIsHung() {
        try (MockCluster cluster = MockCluster.started(4)) {
            Worker worker = worker(cluster, 1);
            ends(cluster, worker, 143, "Error", "{\"reason\":\"Hung\"}", "Failed", "BackoffLimitExceeded");
            FactoryJobStatus status =
                    cluster.awaitPhase(worker.name(), FactoryJobPhase.Failed).getStatus();
            assertEquals("Hung", status.getReason());
            assertEquals(143, status.getExitCode());
            assertEquals("", status.getMessage());
            assertNull(status.getOutcome());
            JsonNode report = endReport(cluster, worker.name());
            assertEquals("Hung", report.get("reason").asString());
            assertEquals(143, report.get("exit_code").asInt());
            cluster.awaitEvents(worker.name(), "Failed");
        }
    }

    /** Operator R9: an exit with 3 whose message is an outcome, then the next pod's Job. */
    @Test
    void aNewPodsStatusHasNoEarlierOutcome() {
        try (MockCluster cluster = MockCluster.started(4)) {
            Worker worker = worker(cluster, 1);
            ends(cluster, worker, 3, "Error", TerminationMessageTest.FAILED, "Failed", "BackoffLimitExceeded");
            FactoryJobStatus pending =
                    cluster.awaitPhase(worker.name(), FactoryJobPhase.Pending).getStatus();
            assertEquals("ConfigurationCheck", pending.getReason());
            assertEquals(json(TerminationMessageTest.FAILED), pending.getOutcome());
            cluster.clock.advance(AFTER_THE_PAUSE);
            cluster.awaitJob("factory-worker-" + worker.name() + "-1");
            FactoryJobStatus starting =
                    cluster.awaitPhase(worker.name(), FactoryJobPhase.Starting).getStatus();
            assertNull(starting.getOutcome());
            assertNull(starting.getReason());
        }
    }

    private static ObjectNode json(String text) {
        return SERIALIZATION.unmarshal(text, ObjectNode.class);
    }

    /** Operator R15: a kill, the Job Failed with DeadlineExceeded. */
    @Test
    void theDeadlineFails() {
        try (MockCluster cluster = MockCluster.started(4)) {
            Worker worker = worker(cluster, 1);
            ends(cluster, worker, 137, "Error", "", "Failed", "DeadlineExceeded");
            FactoryJobStatus status =
                    cluster.awaitPhase(worker.name(), FactoryJobPhase.Failed).getStatus();
            assertEquals("DeadlineExceeded", status.getReason());
            assertEquals(137, status.getExitCode());
        }
    }

    /** Operator R15: a container OOMKilled, the Job Failed with BackoffLimitExceeded. */
    @Test
    void anOutOfMemoryKillFails() {
        try (MockCluster cluster = MockCluster.started(4)) {
            Worker worker = worker(cluster, 1);
            ends(cluster, worker, 137, "OOMKilled", "", "Failed", "BackoffLimitExceeded");
            FactoryJobStatus status =
                    cluster.awaitPhase(worker.name(), FactoryJobPhase.Failed).getStatus();
            assertEquals("OOMKilled", status.getReason());
            assertEquals(137, status.getExitCode());
            assertEquals("BackoffLimitExceeded", status.getMessage());
            cluster.awaitEvents(worker.name(), "Failed");
        }
    }

    /** Operator R15: an exit with 1, the Job Failed with BackoffLimitExceeded. */
    @Test
    void anyOtherExitIsAnError() {
        try (MockCluster cluster = MockCluster.started(4)) {
            Worker worker = worker(cluster, 1);
            ends(cluster, worker, 1, "Error", "Traceback: boom", "Failed", "BackoffLimitExceeded");
            FactoryJobStatus status =
                    cluster.awaitPhase(worker.name(), FactoryJobPhase.Failed).getStatus();
            assertEquals("Error", status.getReason());
            assertEquals(1, status.getExitCode());
            assertEquals("BackoffLimitExceeded: Traceback: boom", status.getMessage());
        }
    }

    /** Operator R15 (decision 8): a terminated container on a Job without a condition, then DeadlineExceeded. */
    @Test
    void aTerminatedContainerIsNoEndBeforeTheJobsCondition() throws InterruptedException {
        try (MockCluster cluster = MockCluster.started(4)) {
            Worker worker = worker(cluster, 1);
            cluster.state(
                    worker.pod(),
                    terminated(137, "Error", "", worker.startedAt().toString()));
            Thread.sleep(1_000);
            assertEquals(
                    FactoryJobPhase.Running,
                    cluster.read(worker.name()).getStatus().getPhase());
            cluster.condition(worker.job(), "Failed", "DeadlineExceeded");
            FactoryJobStatus status =
                    cluster.awaitPhase(worker.name(), FactoryJobPhase.Failed).getStatus();
            assertEquals("DeadlineExceeded", status.getReason());
            assertEquals(137, status.getExitCode());
        }
    }

    /** Operator R15a: a Running FactoryJob's Job deleted. */
    @Test
    void aJobDeletedBeforeItsEndIsGone() {
        try (MockCluster cluster = MockCluster.started(4)) {
            Worker worker = worker(cluster, 1);
            cluster.deleteJob(worker.job().getMetadata().getName());
            FactoryJobStatus status =
                    cluster.awaitPhase(worker.name(), FactoryJobPhase.Failed).getStatus();
            assertEquals("JobGone", status.getReason());
            assertEquals(FactoryJobReconciler.JOB_GONE_MESSAGE, status.getMessage());
            cluster.clock.advance(AFTER_THE_PAUSE);
            afterARecheck();
            assertTrue(cluster.jobs().isEmpty());
        }
    }

    /** Operator R15a and R11: a Job being deleted whose container shows an exit with 3. */
    @Test
    void anEndAJobBeingDeletedShowsIsTaken() {
        try (MockCluster cluster = MockCluster.started(4)) {
            Worker worker = worker(cluster, 1);
            cluster.holdJob(worker.job());
            cluster.deleteJob(worker.job().getMetadata().getName());
            cluster.state(
                    worker.pod(),
                    terminated(3, "Error", "no bucket", worker.startedAt().toString()));
            FactoryJobStatus status =
                    cluster.awaitPhase(worker.name(), FactoryJobPhase.Pending).getStatus();
            assertEquals("ConfigurationCheck", status.getReason());
            assertEquals(1, status.getRestarts());
        }
    }

    /** Operator R15a: a Job being deleted without an end, until it is gone. */
    @Test
    void aJobBeingDeletedWithoutAnEndIsGoneOnceItIs() throws InterruptedException {
        try (MockCluster cluster = MockCluster.started(4)) {
            Worker worker = worker(cluster, 1);
            String jobName = worker.job().getMetadata().getName();
            cluster.holdJob(worker.job());
            cluster.deleteJob(jobName);
            Thread.sleep(1_000);
            assertEquals(
                    FactoryJobPhase.Running,
                    cluster.read(worker.name()).getStatus().getPhase());
            cluster.releaseJob(jobName);
            FactoryJobStatus status =
                    cluster.awaitPhase(worker.name(), FactoryJobPhase.Failed).getStatus();
            assertEquals("JobGone", status.getReason());
        }
    }

    /** Operator R16: a Job and its pod deleted after the FactoryJob's end. */
    @Test
    void aJobDeletedAfterTheEndChangesNothing() throws InterruptedException {
        try (MockCluster cluster = MockCluster.started(4)) {
            Worker worker = worker(cluster, 1);
            ends(cluster, worker, 0, "Completed", "", "Complete", "");
            cluster.awaitPhase(worker.name(), FactoryJobPhase.Succeeded);
            FactoryJob ended = cluster.awaitReported(worker.name()); // R17's write, after the end's
            List<String> events = cluster.awaitEvents(worker.name(), "Succeeded");
            cluster.deleteJob(worker.job().getMetadata().getName());
            cluster.client.resource(worker.pod()).delete();
            Thread.sleep(1_000);
            FactoryJob after = cluster.read(worker.name());
            assertEquals(
                    ended.getMetadata().getResourceVersion(),
                    after.getMetadata().getResourceVersion());
            assertEquals(events.size(), cluster.events(worker.name()).size());
        }
    }
}
