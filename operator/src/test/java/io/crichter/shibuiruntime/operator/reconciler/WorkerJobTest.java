package io.crichter.shibuiruntime.operator.reconciler;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertNull;
import static org.junit.jupiter.api.Assertions.assertTrue;

import io.crichter.shibuiruntime.operator.resource.FactoryJob;
import io.fabric8.kubernetes.api.model.ConfigMap;
import io.fabric8.kubernetes.api.model.ContainerState;
import io.fabric8.kubernetes.api.model.ContainerStatus;
import io.fabric8.kubernetes.api.model.ContainerStatusBuilder;
import io.fabric8.kubernetes.api.model.EnvVar;
import io.fabric8.kubernetes.api.model.OwnerReference;
import io.fabric8.kubernetes.api.model.Pod;
import io.fabric8.kubernetes.api.model.PodBuilder;
import io.fabric8.kubernetes.api.model.PodSpec;
import io.fabric8.kubernetes.api.model.Volume;
import io.fabric8.kubernetes.api.model.VolumeMount;
import io.fabric8.kubernetes.api.model.batch.v1.Job;
import io.fabric8.kubernetes.client.utils.KubernetesSerialization;
import java.time.Instant;
import java.util.List;
import java.util.Map;
import java.util.Optional;
import org.junit.jupiter.api.Test;
import tools.jackson.databind.JsonNode;

/** Operator R5, R8, R9 and R12: the objects of a FactoryJob's pod, and what its worker container shows. */
class WorkerJobTest {
    private static final KubernetesSerialization SERIALIZATION = new KubernetesSerialization();
    private static final Settings SETTINGS = new Settings(4, 16_200, "registry/runtime:abc", MockCluster.template());
    private static final WorkerJob WORKER_JOB = new WorkerJob(SETTINGS);

    private static FactoryJob factoryJob() {
        FactoryJob factoryJob = MockCluster.factoryJob(1);
        factoryJob.getMetadata().setUid("uid-1");
        return factoryJob;
    }

    /**
     * Operator R9 (decision 6): the template with the name, the labels on the Job and its pod beside the template's,
     * the controlling owner, the image and the job file on the first container, and the deadline; the rest of the
     * template kept, and the template itself unchanged.
     */
    @Test
    void theJobIsTheTemplateWithItsEdits() {
        String before = SERIALIZATION.asJson(SETTINGS.template());
        FactoryJob factoryJob = factoryJob();
        String name = factoryJob.getMetadata().getName();
        Job job = WORKER_JOB.job(factoryJob, 2);

        assertEquals("factory-worker-" + name + "-2", job.getMetadata().getName());
        Map<String, String> labels = Map.of(
                "shibui-runtime.crichter.io/factoryjob",
                name,
                "shibui-runtime.crichter.io/task",
                factoryJob.getSpec().getTaskId(),
                "shibui-runtime.crichter.io/job",
                factoryJob.getSpec().getJobId(),
                "app.kubernetes.io/name",
                "factory-worker",
                "app.kubernetes.io/part-of",
                "factory");
        assertEquals(labels, job.getMetadata().getLabels());
        assertEquals(labels, job.getSpec().getTemplate().getMetadata().getLabels());
        OwnerReference owner = job.getMetadata().getOwnerReferences().get(0);
        assertEquals(
                List.of("shibui-runtime.crichter.io/v1alpha1", "FactoryJob", name, "uid-1", true),
                List.of(
                        owner.getApiVersion(),
                        owner.getKind(),
                        owner.getName(),
                        owner.getUid(),
                        owner.getController()));
        assertEquals(16_200L, job.getSpec().getActiveDeadlineSeconds());

        PodSpec pod = job.getSpec().getTemplate().getSpec();
        assertEquals("registry/runtime:abc", pod.getContainers().get(0).getImage());
        assertEquals(
                List.of(
                        new EnvVar("FACTORY_POOL", "default", null),
                        new EnvVar("FACTORY_JOB_FILE", "/opt/factory/job/job.json", null)),
                pod.getContainers().get(0).getEnv());
        VolumeMount mount = pod.getContainers().get(0).getVolumeMounts().get(1);
        assertEquals(
                List.of("job", "/opt/factory/job", true),
                List.of(mount.getName(), mount.getMountPath(), mount.getReadOnly()));
        Volume volume = pod.getVolumes().get(1);
        assertEquals(
                List.of("job", name),
                List.of(volume.getName(), volume.getConfigMap().getName()));
        assertEquals("conf", pod.getVolumes().get(0).getName());
        assertEquals(false, pod.getAutomountServiceAccountToken());
        assertEquals(0, job.getSpec().getBackoffLimit());
        assertEquals(3600, job.getSpec().getTtlSecondsAfterFinished());

        assertEquals(before, SERIALIZATION.asJson(SETTINGS.template()));
    }

    /** Operator R8: a ConfigMap named after the FactoryJob, owned by it, with `spec.job` as JSON under `job.json`. */
    @Test
    void theConfigMapHoldsTheJobAsJson() {
        FactoryJob factoryJob = factoryJob();
        ConfigMap configMap = WORKER_JOB.configMap(factoryJob);
        assertEquals(factoryJob.getMetadata().getName(), configMap.getMetadata().getName());
        assertEquals(
                "uid-1", configMap.getMetadata().getOwnerReferences().get(0).getUid());
        assertEquals(List.of("job.json"), List.copyOf(configMap.getData().keySet()));
        assertEquals(
                factoryJob.getSpec().getJob(),
                SERIALIZATION.unmarshal(configMap.getData().get("job.json"), JsonNode.class));
    }

    private static ContainerStatus status(ContainerState state) {
        return new ContainerStatusBuilder()
                .withName(MockCluster.CONTAINER)
                .withState(state)
                .build();
    }

    /**
     * Operator R5 (decision 7): a container has started with a startedAt, running or terminated; one that is missing,
     * empty, unreadable or the zero time of 1970 is no start.
     */
    @Test
    void aStartIsAStartedAtAfter1970() {
        Instant start = Instant.parse("2026-12-07T10:00:00Z");
        assertEquals(Optional.of(start), WorkerJob.startedAt(status(MockCluster.running(start))));
        assertEquals(
                Optional.of(start),
                WorkerJob.startedAt(status(MockCluster.terminated(1, "Error", "", "2026-12-07T10:00:00Z"))));
        for (String none : new String[] {null, "", "1970-01-01T00:00:00Z", "yesterday"}) {
            assertEquals(
                    Optional.empty(),
                    WorkerJob.startedAt(status(MockCluster.terminated(137, "ContainerStatusUnknown", "", none))),
                    String.valueOf(none));
        }
        assertEquals(Optional.empty(), WorkerJob.startedAt(status(MockCluster.waiting("ContainerCreating"))));
    }

    private static Pod pod(ContainerState state, String podReason, String scheduledReason) {
        PodBuilder pod = new PodBuilder()
                .withNewMetadata()
                .withName("pod")
                .endMetadata()
                .withNewStatus()
                .withReason(podReason)
                .addNewCondition()
                .withType("PodScheduled")
                .withStatus(scheduledReason == null ? "True" : "False")
                .withReason(scheduledReason)
                .endCondition()
                .endStatus();
        if (state != null) {
            pod.editStatus().addToContainerStatuses(status(state)).endStatus();
        }
        return pod.build();
    }

    /**
     * Operator R12: the message of a worker that never started: the waiting reason, the terminated reason, the pod's
     * reason, the PodScheduled condition's reason while it isn't true, or "no pod".
     */
    @Test
    void theNotStartedMessage() {
        assertEquals(
                "ImagePullBackOff",
                WORKER_JOB.notStartedMessage(
                        Optional.of(pod(MockCluster.waiting("ImagePullBackOff"), "Evicted", null))));
        assertEquals(
                "ContainerStatusUnknown",
                WORKER_JOB.notStartedMessage(Optional.of(
                        pod(MockCluster.terminated(137, "ContainerStatusUnknown", "", null), "Evicted", null))));
        assertEquals("Evicted", WORKER_JOB.notStartedMessage(Optional.of(pod(null, "Evicted", "Unschedulable"))));
        assertEquals("Unschedulable", WORKER_JOB.notStartedMessage(Optional.of(pod(null, null, "Unschedulable"))));
        assertEquals("", WORKER_JOB.notStartedMessage(Optional.of(pod(null, null, null))));
        assertEquals("no pod", WORKER_JOB.notStartedMessage(Optional.empty()));
    }

    /** The newest of a Job's pods, by creation time and then name; another Job's pods don't count. */
    @Test
    void theNewestPodOfTheJob() {
        Pod older = new PodBuilder()
                .withNewMetadata()
                .withName("job-b")
                .withCreationTimestamp("2026-12-07T10:00:00Z")
                .addToLabels(WorkerJob.JOB_NAME_LABEL, "job")
                .endMetadata()
                .build();
        Pod newer = new PodBuilder(older)
                .editMetadata()
                .withName("job-a")
                .withCreationTimestamp("2026-12-07T10:00:01Z")
                .endMetadata()
                .build();
        Pod other = new PodBuilder(older)
                .editMetadata()
                .withName("other-z")
                .withCreationTimestamp("2026-12-07T10:00:02Z")
                .addToLabels(WorkerJob.JOB_NAME_LABEL, "other")
                .endMetadata()
                .build();
        assertEquals(Optional.of(newer), WorkerJob.newest(List.of(older, newer, other), "job"));
        assertTrue(WorkerJob.newest(List.of(other), "job").isEmpty());
        assertNull(WorkerJob.newest(List.of(), "job").orElse(null));
    }
}
