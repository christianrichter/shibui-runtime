package io.crichter.shibuiruntime.operator.reconciler;

import static io.crichter.shibuiruntime.operator.reconciler.MockCluster.afterARecheck;
import static io.crichter.shibuiruntime.operator.reconciler.MockCluster.running;
import static io.crichter.shibuiruntime.operator.reconciler.MockCluster.terminated;
import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertFalse;
import static org.junit.jupiter.api.Assertions.assertNotNull;
import static org.junit.jupiter.api.Assertions.assertNull;
import static org.junit.jupiter.api.Assertions.assertTrue;

import io.crichter.shibuiruntime.operator.resource.FactoryJob;
import io.crichter.shibuiruntime.operator.resource.FactoryJobPhase;
import io.crichter.shibuiruntime.operator.resource.FactoryJobStatus;
import io.crichter.shibuiruntime.operator.resource.JobResult;
import io.fabric8.kubernetes.api.model.ConfigMap;
import io.fabric8.kubernetes.api.model.ConfigMapBuilder;
import io.fabric8.kubernetes.api.model.OwnerReference;
import io.fabric8.kubernetes.api.model.Pod;
import io.fabric8.kubernetes.api.model.StatusBuilder;
import io.fabric8.kubernetes.api.model.batch.v1.Job;
import io.fabric8.kubernetes.api.model.batch.v1.JobBuilder;
import io.fabric8.kubernetes.client.KubernetesClientException;
import io.fabric8.kubernetes.client.informers.ResourceEventHandler;
import io.fabric8.kubernetes.client.informers.SharedIndexInformer;
import io.fabric8.kubernetes.client.utils.KubernetesSerialization;
import java.time.Duration;
import java.time.Instant;
import java.util.Arrays;
import java.util.List;
import java.util.Map;
import java.util.concurrent.ConcurrentHashMap;
import java.util.concurrent.atomic.AtomicLong;
import java.util.stream.IntStream;
import org.junit.jupiter.api.Test;
import tools.jackson.databind.JsonNode;

/** Operator A1 and A6: admitting and starting a FactoryJob (R6 to R10, R16, R18's owner, D10, D11, D24). */
class FactoryJobAdmissionTest {
    private static final Duration FIVE_SECONDS = Duration.ofSeconds(5);
    private static final KubernetesSerialization SERIALIZATION = new KubernetesSerialization();

    /** Operator R6, R5 and R16: a new FactoryJob with a slot free. */
    @Test
    void aNewFactoryJobWithASlotFreeStartsWithinFiveSeconds() {
        try (MockCluster cluster = MockCluster.started(4)) {
            String name = cluster.create(1).getMetadata().getName();
            cluster.awaitJob(WorkerJob.jobName(cluster.read(name), 0), FIVE_SECONDS);
            FactoryJob started = cluster.awaitPhase(name, FactoryJobPhase.Starting);
            assertEquals(0, started.getStatus().getRestarts());
            assertEquals(
                    started.getMetadata().getGeneration(), started.getStatus().getObservedGeneration());
            cluster.awaitEvents(name, "Queued", "JobCreated");
        }
    }

    /** Operator R6 and D10: a slot freed, with a limit of 1 and two Pending FactoryJobs created a second apart. */
    @Test
    void aFreedSlotGoesToTheOldestPendingWithinFiveSeconds() throws InterruptedException {
        try (MockCluster cluster = MockCluster.started(1)) {
            String first = cluster.create(1).getMetadata().getName();
            Job job = cluster.awaitJob(WorkerJob.jobName(cluster.read(first), 0));
            String older = cluster.create(9).getMetadata().getName();
            Thread.sleep(1_100); // creation time has one-second resolution
            String newer = cluster.create(2).getMetadata().getName();
            cluster.awaitPhase(newer, FactoryJobPhase.Pending);
            cluster.awaitPhase(older, FactoryJobPhase.Pending);

            Pod pod = cluster.pod(job, running(Instant.now()));
            cluster.state(pod, terminated(0, "Completed", "", Instant.now().toString()));
            cluster.condition(job, "Complete", "");
            cluster.awaitPhase(first, FactoryJobPhase.Succeeded);
            cluster.awaitJob(WorkerJob.jobName(cluster.read(older), 0), FIVE_SECONDS);
            assertEquals(
                    FactoryJobPhase.Pending, cluster.read(newer).getStatus().getPhase());
        }
    }

    /** Operator D11 and R6: eight FactoryJobs created at once, with a limit of 2. */
    @Test
    void theLimitHoldsWhenMoreThanItAllowsAreCreatedAtOnce() throws InterruptedException {
        try (MockCluster cluster = MockCluster.started(2)) {
            Map<String, FactoryJobPhase> phases = new ConcurrentHashMap<>();
            AtomicLong most = new AtomicLong();
            ResourceEventHandler<FactoryJob> handler = new ResourceEventHandler<>() {
                @Override
                public void onAdd(FactoryJob factoryJob) {
                    seen(factoryJob);
                }

                @Override
                public void onUpdate(FactoryJob before, FactoryJob factoryJob) {
                    seen(factoryJob);
                }

                @Override
                public void onDelete(FactoryJob factoryJob, boolean finalStateUnknown) {}

                private void seen(FactoryJob factoryJob) {
                    phases.put(factoryJob.getMetadata().getName(), Launches.phase(factoryJob));
                    long active = phases.values().stream()
                            .filter(phase -> phase == FactoryJobPhase.Starting || phase == FactoryJobPhase.Running)
                            .count();
                    most.accumulateAndGet(active, Math::max);
                }
            };
            try (SharedIndexInformer<FactoryJob> watch = cluster.client
                    .resources(FactoryJob.class)
                    .inNamespace(MockCluster.NAMESPACE)
                    .inform(handler)) {
                IntStream.rangeClosed(1, 8).parallel().forEach(cluster::create);
                MockCluster.await(
                        "2 Starting",
                        MockCluster.WAIT,
                        () -> phases.values().stream()
                                .filter(phase -> phase == FactoryJobPhase.Starting)
                                .count(),
                        count -> count == 2);
                afterARecheck();
                assertEquals(8, watch.getStore().list().size());
                assertEquals(2, most.get());
                assertEquals(2, cluster.jobs().size());
            }
        }
    }

    /** Operator R8: a FactoryJob's ConfigMap. */
    @Test
    void theConfigMapHoldsTheJob() {
        try (MockCluster cluster = MockCluster.started(4)) {
            FactoryJob created = cluster.create(1);
            String name = created.getMetadata().getName();
            cluster.awaitPhase(name, FactoryJobPhase.Starting);
            ConfigMap configMap = cluster.client
                    .configMaps()
                    .inNamespace(MockCluster.NAMESPACE)
                    .withName(name)
                    .get();
            assertEquals(
                    created.getSpec().getJob(),
                    SERIALIZATION.unmarshal(configMap.getData().get("job.json"), JsonNode.class));
            assertEquals(
                    created.getMetadata().getUid(),
                    configMap.getMetadata().getOwnerReferences().get(0).getUid());
        }
    }

    /** Operator R8: a ConfigMap of the FactoryJob's name that exists already (409). */
    @Test
    void anExistingConfigMapIsUsedAsItIs() {
        try (MockCluster cluster = MockCluster.started(4)) {
            String name = MockCluster.factoryJob(1).getMetadata().getName();
            cluster.client
                    .resource(new ConfigMapBuilder()
                            .withNewMetadata()
                            .withName(name)
                            .endMetadata()
                            .addToData("job.json", "{\"made\": \"earlier\"}")
                            .build())
                    .create();
            cluster.create(1);
            cluster.awaitPhase(name, FactoryJobPhase.Starting);
            assertEquals(
                    Map.of("job.json", "{\"made\": \"earlier\"}"),
                    cluster.client
                            .configMaps()
                            .inNamespace(MockCluster.NAMESPACE)
                            .withName(name)
                            .get()
                            .getData());
        }
    }

    private static final List<String> CREATES =
            List.of(MockCluster.CONFIGMAPS, MockCluster.JOBRESULTS, MockCluster.JOBS);

    /**
     * Operator R8, D24 and R18: the JobResult, created after the ConfigMap and before the Job, named after the
     * FactoryJob, owned by it, without a `result`.
     */
    @Test
    void theJobResultComesBetweenTheConfigMapAndTheJob() {
        try (MockCluster cluster = MockCluster.started(4)) {
            FactoryJob created = cluster.create(1);
            String name = created.getMetadata().getName();
            cluster.awaitPhase(name, FactoryJobPhase.Starting);
            assertEquals(
                    CREATES,
                    cluster.received("POST").stream().filter(CREATES::contains).toList());
            JobResult jobResult = cluster.jobResult(name);
            OwnerReference owner = jobResult.getMetadata().getOwnerReferences().getFirst();
            assertEquals(
                    List.of(
                            "shibui-runtime.crichter.io/v1alpha1",
                            "FactoryJob",
                            name,
                            created.getMetadata().getUid()),
                    List.of(owner.getApiVersion(), owner.getKind(), owner.getName(), owner.getUid()));
            assertEquals(true, owner.getController());
            assertEquals(1, jobResult.getMetadata().getOwnerReferences().size());
            assertNull(jobResult.getSpec() == null ? null : jobResult.getSpec().getResult());
        }
    }

    /** Operator R8: a JobResult of the FactoryJob's name that exists already (409), with a `result`. */
    @Test
    void anExistingJobResultIsUsedAsItIs() {
        try (MockCluster cluster = MockCluster.started(4)) {
            String name = MockCluster.factoryJob(1).getMetadata().getName();
            String version = cluster.createJobResult(name, MockCluster.resultSpec("{\"made\": \"earlier\"}"))
                    .getMetadata()
                    .getResourceVersion();
            cluster.create(1);
            cluster.awaitPhase(name, FactoryJobPhase.Starting);
            String path = MockCluster.JOBRESULTS + "/" + name;
            for (String method : List.of("GET", "PUT", "PATCH")) {
                assertFalse(cluster.received(method).contains(path), method);
            }
            JobResult kept = cluster.jobResult(name);
            assertEquals("{\"made\": \"earlier\"}", kept.getSpec().getResult());
            assertEquals(version, kept.getMetadata().getResourceVersion());
            assertEquals(1, cluster.jobs().size());
        }
    }

    /**
     * Operator R10, R7, R16: once refused, the FactoryJob is Pending, `restarts` 1, `reason` Refused, `message` what
     * was refused and why, without an exit code or an outcome, with the events Refused and Paused, and no Restarting.
     */
    private static void assertRefused(MockCluster cluster, String name, String message) {
        cluster.awaitEvents(name, "Refused", "Paused");
        FactoryJobStatus status = cluster.read(name).getStatus();
        assertEquals(
                Arrays.asList(FactoryJobPhase.Pending, 1, FactoryJobReconciler.REFUSED, message, null, null),
                Arrays.asList(
                        status.getPhase(),
                        status.getRestarts(),
                        status.getReason(),
                        status.getMessage(),
                        status.getExitCode(),
                        status.getOutcome()));
        List<String> events = cluster.eventsOn(name).stream()
                .filter(event -> !"Queued".equals(event.getReason()))
                .map(event -> event.getType() + " " + event.getReason() + " " + event.getMessage())
                .sorted()
                .toList();
        assertEquals(2, events.size(), events.toString());
        assertTrue(
                events.get(0).startsWith("Warning Paused no Job is created for any FactoryJob until ")
                        && events.get(0).endsWith(", after " + message),
                events.toString());
        assertEquals("Warning Refused " + message, events.get(1));
    }

    /** Operator R10, R7 and R16: the JobResult's create answered 403. */
    @Test
    void aRefusedJobResultLeavesItPendingAndPauses() {
        try (MockCluster cluster = MockCluster.started(4)) {
            cluster.answerNextCreate(MockCluster.JOBRESULTS, 403, "Forbidden");
            String name = cluster.create(1).getMetadata().getName();
            assertRefused(
                    cluster,
                    name,
                    "the cluster refused to create the JobResult " + name + ": 403 the test answers 403");
            afterARecheck();
            assertEquals(FactoryJobPhase.Pending, cluster.read(name).getStatus().getPhase());
            assertTrue(cluster.jobs().isEmpty());
            assertNull(cluster.jobResult(name));

            cluster.clock.advance(Duration.ofSeconds(61));
            cluster.awaitJob(WorkerJob.jobName(cluster.read(name), 1), FIVE_SECONDS);
            assertNotNull(cluster.jobResult(name));
        }
    }

    /** Operator R9 and R16: a Job of the FactoryJob's first Job name that exists already (409). */
    @Test
    void anExistingJobOfTheNameIsTaken() {
        try (MockCluster cluster = MockCluster.started(4)) {
            String name = MockCluster.factoryJob(1).getMetadata().getName();
            String jobName = "factory-worker-" + name + "-0";
            cluster.client
                    .resource(new JobBuilder(MockCluster.template())
                            .editMetadata()
                            .withName(jobName)
                            .addToLabels("made", "earlier")
                            .endMetadata()
                            .build())
                    .create();
            cluster.create(1);
            FactoryJob started = cluster.awaitPhase(name, FactoryJobPhase.Starting);
            assertEquals(jobName, started.getStatus().getJobName());
            assertNull(started.getStatus().getPodName());
            assertNull(started.getStatus().getStartedAt());
            assertNull(started.getStatus().getReason());
            assertNull(started.getStatus().getExitCode());
            assertEquals(
                    "earlier", cluster.job(jobName).getMetadata().getLabels().get("made"));
            assertEquals(1, cluster.jobs().size());
            cluster.awaitEvents(name, "JobCreated");
        }
    }

    /** Operator R10 and R7: the ConfigMap's create answered 403, and a second FactoryJob after it. */
    @Test
    void aRefusedConfigMapLeavesItPendingAndPauses() {
        try (MockCluster cluster = MockCluster.started(4)) {
            cluster.answerNextCreate(MockCluster.CONFIGMAPS, 403, "Forbidden");
            String name = cluster.create(1).getMetadata().getName();
            assertRefused(
                    cluster,
                    name,
                    "the cluster refused to create the ConfigMap " + name + ": 403 the test answers 403");
            String other = cluster.create(2).getMetadata().getName();
            cluster.awaitPhase(other, FactoryJobPhase.Pending);
            // 55 s on the clock and the recheck's wait stay within the pause
            cluster.clock.advance(Duration.ofSeconds(55));
            afterARecheck();
            assertEquals(FactoryJobPhase.Pending, cluster.read(name).getStatus().getPhase());
            assertEquals(
                    FactoryJobPhase.Pending, cluster.read(other).getStatus().getPhase());
            assertTrue(cluster.jobs().isEmpty());

            cluster.clock.advance(Duration.ofSeconds(6));
            cluster.awaitJob(WorkerJob.jobName(cluster.read(name), 1), FIVE_SECONDS);
            cluster.awaitJob(WorkerJob.jobName(cluster.read(other), 0), FIVE_SECONDS);
            assertFalse(cluster.events(other).contains("Refused"));
        }
    }

    /** Operator R10 and R7: the Job's create answered 422; the next start makes the Job of `restarts` 1 (R9). */
    @Test
    void aRefusedJobLeavesItPendingAndPauses() {
        try (MockCluster cluster = MockCluster.started(4)) {
            cluster.answerNextCreate(MockCluster.JOBS, 422, "Invalid");
            String name = cluster.create(1).getMetadata().getName();
            assertRefused(
                    cluster,
                    name,
                    "the cluster refused to create the Job " + WorkerJob.jobName(cluster.read(name), 0)
                            + ": 422 the test answers 422");
            afterARecheck();
            assertEquals(FactoryJobPhase.Pending, cluster.read(name).getStatus().getPhase());
            assertTrue(cluster.jobs().isEmpty());

            cluster.clock.advance(Duration.ofSeconds(61));
            cluster.awaitJob(WorkerJob.jobName(cluster.read(name), 1), FIVE_SECONDS);
            FactoryJob started = cluster.awaitPhase(name, FactoryJobPhase.Starting);
            assertEquals(1, started.getStatus().getRestarts());
            assertNull(started.getStatus().getReason());
            assertEquals(1, cluster.jobs().size());
        }
    }

    /**
     * Operator R10: a refusal of a FactoryJob without a status, on the reconciler itself, since its reconcile gives
     * every FactoryJob a status before its start.
     */
    @Test
    void aRefusalOfAFactoryJobWithoutAStatusCountsFromZero() {
        try (MockCluster cluster = MockCluster.stopped(4)) {
            String name = cluster.create(1).getMetadata().getName();
            FactoryJob bare = cluster.read(name);
            assertNull(bare.getStatus());
            FactoryJobReconciler reconciler = new FactoryJobReconciler(
                    cluster.settings(),
                    new SyncCall(cluster.orchestrator.url(), StubOrchestrator.TOKEN),
                    cluster.clock);
            reconciler.refused(
                    cluster.client,
                    bare,
                    "the ConfigMap " + name,
                    new KubernetesClientException(new StatusBuilder()
                            .withCode(403)
                            .withMessage("the test answers 403")
                            .build()));
            assertRefused(
                    cluster,
                    name,
                    "the cluster refused to create the ConfigMap " + name + ": 403 the test answers 403");
        }
    }

    /**
     * Operator R10, R13, D7, R16, R17: a refusal with 10 restarts behind it fails the FactoryJob, `TooManyRestarts`,
     * its `message` the refusal's `reason` and `message`, with the API server's; its end is reported.
     */
    @Test
    void theEleventhRefusalFails() {
        try (MockCluster cluster = MockCluster.stopped(4)) {
            String name = cluster.create(1).getMetadata().getName();
            cluster.seed(name, FactoryJobPhase.Pending, 10);
            cluster.answerNextCreate(MockCluster.JOBS, 422, "Invalid");
            cluster.start();
            FactoryJobStatus status =
                    cluster.awaitPhase(name, FactoryJobPhase.Failed).getStatus();
            String message =
                    "the cluster refused to create the Job factory-worker-" + name + "-10: 422 the test answers 422";
            assertEquals(
                    List.of("TooManyRestarts", "Refused: " + message, 10),
                    List.of(status.getReason(), status.getMessage(), status.getRestarts()));
            assertNotNull(status.getFinishedAt());
            cluster.awaitEvents(name, "Refused", "Failed", "Paused");
            assertTrue(
                    cluster.eventsOn(name).stream()
                            .anyMatch(event -> "Failed".equals(event.getReason())
                                    && "TooManyRestarts after Refused".equals(event.getMessage())),
                    cluster.events(name).toString());
            assertFalse(cluster.events(name).contains("Restarting"));
            cluster.awaitReported(name);
            List<StubOrchestrator.Request> reports = cluster.orchestrator.requests();
            assertEquals(1, reports.size());
            JsonNode report = SERIALIZATION.unmarshal(reports.getFirst().body(), JsonNode.class);
            assertEquals(
                    List.of("Failed", "TooManyRestarts", "Refused: " + message, 10),
                    List.of(
                            report.path("phase").asString(),
                            report.path("reason").asString(),
                            report.path("message").asString(),
                            report.path("restarts").asInt()));
            assertTrue(cluster.jobs().isEmpty());
        }
    }

    /** Operator R10: the JobResult's create and the Job's, each answered 429, and then 503. */
    @Test
    void aTooManyRequestsOrAServerErrorIsRetried() {
        try (MockCluster cluster = MockCluster.started(4)) {
            int number = 0;
            for (String path : List.of(MockCluster.JOBRESULTS, MockCluster.JOBS)) {
                for (int code : List.of(429, 503)) {
                    cluster.answerNextCreate(path, code, code == 429 ? "TooManyRequests" : "ServiceUnavailable");
                    String name = cluster.create(++number).getMetadata().getName();
                    cluster.awaitJob(WorkerJob.jobName(cluster.read(name), 0));
                    cluster.awaitPhase(name, FactoryJobPhase.Starting);
                    assertNotNull(cluster.jobResult(name));
                    List<String> events = cluster.events(name);
                    assertFalse(events.contains("Refused"), events.toString());
                    assertFalse(events.contains("Paused"), events.toString());
                }
            }
        }
    }
}
