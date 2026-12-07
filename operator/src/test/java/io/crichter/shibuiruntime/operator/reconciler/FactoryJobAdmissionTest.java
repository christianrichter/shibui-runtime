package io.crichter.shibuiruntime.operator.reconciler;

import static io.crichter.shibuiruntime.operator.reconciler.MockCluster.afterARecheck;
import static io.crichter.shibuiruntime.operator.reconciler.MockCluster.running;
import static io.crichter.shibuiruntime.operator.reconciler.MockCluster.terminated;
import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertFalse;
import static org.junit.jupiter.api.Assertions.assertNull;
import static org.junit.jupiter.api.Assertions.assertTrue;

import io.crichter.shibuiruntime.operator.resource.FactoryJob;
import io.crichter.shibuiruntime.operator.resource.FactoryJobPhase;
import io.fabric8.kubernetes.api.model.ConfigMap;
import io.fabric8.kubernetes.api.model.ConfigMapBuilder;
import io.fabric8.kubernetes.api.model.Pod;
import io.fabric8.kubernetes.api.model.batch.v1.Job;
import io.fabric8.kubernetes.api.model.batch.v1.JobBuilder;
import io.fabric8.kubernetes.client.informers.ResourceEventHandler;
import io.fabric8.kubernetes.client.informers.SharedIndexInformer;
import io.fabric8.kubernetes.client.utils.KubernetesSerialization;
import java.time.Duration;
import java.time.Instant;
import java.util.List;
import java.util.Map;
import java.util.concurrent.ConcurrentHashMap;
import java.util.concurrent.atomic.AtomicLong;
import java.util.stream.IntStream;
import org.junit.jupiter.api.Test;
import tools.jackson.databind.JsonNode;

/** Operator A1: admitting and starting a FactoryJob (R6 to R10, R16, D10, D11). */
class FactoryJobAdmissionTest {
    private static final Duration FIVE_SECONDS = Duration.ofSeconds(5);
    private static final KubernetesSerialization SERIALIZATION = new KubernetesSerialization();

    /** Operator R6, R5 and R16: a new FactoryJob gets Pending and its event, then finds a slot and starts within 5 s. */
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

    /**
     * Operator R6 and D10: with a limit of 1, the slot a FactoryJob frees is taken within 5 s by the oldest Pending
     * one, by creation time before name.
     */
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

    /**
     * Operator D11 and R6: eight FactoryJobs created at once with a limit of 2; their pool never has more than 2
     * Starting or Running, as a watch on them sees each change, and only 2 Jobs are made.
     */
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

    /** Operator R8: the ConfigMap holds `spec.job` as `job.json`, owned by the FactoryJob. */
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

    /** Operator R8: a ConfigMap that exists already (409) is used as it is. */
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

    /**
     * Operator R9 and R16: the Job created, and the status Starting with its name and the cleared fields; a Job of
     * that name that exists already (409) is taken as this pod's, and no second Job is made.
     */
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

    /**
     * Operator R10 and R7: a refused create of the ConfigMap leaves the FactoryJob Pending with an event naming the
     * refusal and the pause; no Job is created for any FactoryJob for 60 seconds, and after them its Job is.
     */
    @Test
    void aRefusedConfigMapLeavesItPendingAndPauses() {
        try (MockCluster cluster = MockCluster.started(4)) {
            cluster.answerNextCreate(MockCluster.CONFIGMAPS, 403, "Forbidden");
            String name = cluster.create(1).getMetadata().getName();
            cluster.awaitEvents(name, "Refused", "Paused");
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
            cluster.awaitJob(WorkerJob.jobName(cluster.read(name), 0), FIVE_SECONDS);
            cluster.awaitJob(WorkerJob.jobName(cluster.read(other), 0), FIVE_SECONDS);
            assertFalse(cluster.events(other).contains("Refused"));
        }
    }

    /** Operator R10 and R7: a refused create of the Job leaves the FactoryJob Pending, with the events and the pause. */
    @Test
    void aRefusedJobLeavesItPendingAndPauses() {
        try (MockCluster cluster = MockCluster.started(4)) {
            cluster.answerNextCreate(MockCluster.JOBS, 422, "Invalid");
            String name = cluster.create(1).getMetadata().getName();
            cluster.awaitEvents(name, "Refused", "Paused");
            afterARecheck();
            assertEquals(FactoryJobPhase.Pending, cluster.read(name).getStatus().getPhase());
            assertTrue(cluster.jobs().isEmpty());

            cluster.clock.advance(Duration.ofSeconds(61));
            cluster.awaitJob(WorkerJob.jobName(cluster.read(name), 0), FIVE_SECONDS);
        }
    }

    /** Operator R10: a 429 and a 503 to the Job's create are no refusal: retried, without the pause or an event. */
    @Test
    void aTooManyRequestsOrAServerErrorIsRetried() {
        try (MockCluster cluster = MockCluster.started(4)) {
            int number = 0;
            for (int code : List.of(429, 503)) {
                cluster.answerNextCreate(
                        MockCluster.JOBS, code, code == 429 ? "TooManyRequests" : "ServiceUnavailable");
                String name = cluster.create(++number).getMetadata().getName();
                cluster.awaitJob(WorkerJob.jobName(cluster.read(name), 0));
                cluster.awaitPhase(name, FactoryJobPhase.Starting);
                List<String> events = cluster.events(name);
                assertFalse(events.contains("Refused"), events.toString());
                assertFalse(events.contains("Paused"), events.toString());
            }
        }
    }
}
