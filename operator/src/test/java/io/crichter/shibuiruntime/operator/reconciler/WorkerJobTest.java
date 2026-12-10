package io.crichter.shibuiruntime.operator.reconciler;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertNull;
import static org.junit.jupiter.api.Assertions.assertTrue;

import io.crichter.shibuiruntime.operator.resource.FactoryJob;
import io.crichter.shibuiruntime.operator.resource.JobResult;
import io.fabric8.kubernetes.api.model.ConfigMap;
import io.fabric8.kubernetes.api.model.Container;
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
import io.fabric8.kubernetes.api.model.batch.v1.JobBuilder;
import io.fabric8.kubernetes.client.utils.KubernetesSerialization;
import java.time.Instant;
import java.util.List;
import java.util.Map;
import java.util.Optional;
import org.junit.jupiter.api.Test;
import tools.jackson.databind.JsonNode;

/** Operator R5, R8, R9, R12 and D24: the objects of a FactoryJob's pod, and what its worker container shows. */
class WorkerJobTest {
    private static final KubernetesSerialization SERIALIZATION = new KubernetesSerialization();
    private static final Settings SETTINGS = new Settings(4, 16_200, "registry/runtime:abc", MockCluster.template());
    private static final WorkerJob WORKER_JOB = new WorkerJob(SETTINGS);

    private static FactoryJob factoryJob() {
        FactoryJob factoryJob = MockCluster.factoryJob(1);
        factoryJob.getMetadata().setUid("uid-1");
        return factoryJob;
    }

    /** Operator R9 (decision 6): the Job made from the template. */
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

    /** Operator R9: the image on the worker's container and on every init container of the template (k8s R4). */
    @Test
    void theImageGoesOnEveryInitContainer() {
        Job template = new JobBuilder(MockCluster.template())
                .editSpec()
                .editTemplate()
                .editSpec()
                .addNewInitContainer()
                .withName("result-sidecar")
                .withImage("registry/other:old")
                .endInitContainer()
                .addNewInitContainer()
                .withName("setup")
                .endInitContainer()
                .endSpec()
                .endTemplate()
                .endSpec()
                .build();
        String before = SERIALIZATION.asJson(template);
        WorkerJob workerJob = new WorkerJob(new Settings(4, 16_200, "registry/runtime:abc", template));
        PodSpec pod = workerJob.job(factoryJob(), 0).getSpec().getTemplate().getSpec();
        assertEquals("registry/runtime:abc", pod.getContainers().get(0).getImage());
        assertEquals(
                List.of("registry/runtime:abc", "registry/runtime:abc"),
                pod.getInitContainers().stream().map(Container::getImage).toList());
        assertEquals(before, SERIALIZATION.asJson(template));
    }

    /** Operator R8 and D24: the JobResult made for a FactoryJob. */
    @Test
    void theJobResultIsNamedAndOwnedWithoutAResult() {
        FactoryJob factoryJob = factoryJob();
        JobResult jobResult = WORKER_JOB.jobResult(factoryJob);
        String name = factoryJob.getMetadata().getName();
        assertEquals(
                List.of(name, MockCluster.NAMESPACE),
                List.of(
                        jobResult.getMetadata().getName(),
                        jobResult.getMetadata().getNamespace()));
        OwnerReference owner = jobResult.getMetadata().getOwnerReferences().get(0);
        assertEquals(
                List.of("shibui-runtime.crichter.io/v1alpha1", "FactoryJob", name, "uid-1", true),
                List.of(
                        owner.getApiVersion(),
                        owner.getKind(),
                        owner.getName(),
                        owner.getUid(),
                        owner.getController()));
        assertNull(jobResult.getSpec().getResult());
        assertEquals("shibui-runtime.crichter.io/v1alpha1", jobResult.getApiVersion());
        assertEquals("JobResult", jobResult.getKind());
    }

    /** Operator R8: the ConfigMap made for a FactoryJob. */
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

    /** Operator R5 (decision 7): container states with and without a startedAt, the zero time of 1970 among them. */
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

    private static ContainerStatus initStatus(String name, ContainerState state) {
        return new ContainerStatusBuilder().withName(name).withState(state).build();
    }

    /** A pod whose worker container waits with `reason` beside init containers with these statuses, in this order. */
    private static Pod besideInitContainers(String reason, ContainerStatus... initContainers) {
        return new PodBuilder(pod(MockCluster.waiting(reason), null, null))
                .editStatus()
                .addToInitContainerStatuses(initContainers)
                .endStatus()
                .build();
    }

    /** Operator R12: a worker that never started, in each of its pod's states, and without a pod. */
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
        ContainerStatus sidecar = initStatus("result-sidecar", MockCluster.waiting("ImagePullBackOff"));
        assertEquals(
                "result-sidecar: ImagePullBackOff",
                WORKER_JOB.notStartedMessage(Optional.of(besideInitContainers("PodInitializing", sidecar))));
        assertEquals(
                "PodInitializing",
                WORKER_JOB.notStartedMessage(Optional.of(besideInitContainers(
                        "PodInitializing",
                        initStatus("result-sidecar", MockCluster.running(Instant.parse("2026-12-10T10:00:00Z")))))));
        assertEquals(
                "PodInitializing",
                WORKER_JOB.notStartedMessage(Optional.of(pod(MockCluster.waiting("PodInitializing"), null, null))));
        assertEquals(
                "ErrImagePull",
                WORKER_JOB.notStartedMessage(Optional.of(besideInitContainers("ErrImagePull", sidecar))));
        assertEquals(
                "result-sidecar: ImagePullBackOff",
                WORKER_JOB.notStartedMessage(Optional.of(besideInitContainers(
                        "PodInitializing", initStatus("setup", MockCluster.waiting("")), sidecar))));
        assertEquals(
                "result-sidecar: ImagePullBackOff",
                WORKER_JOB.notStartedMessage(Optional.of(besideInitContainers(
                        "PodInitializing", sidecar, initStatus("setup", MockCluster.waiting("ErrImagePull"))))));
        assertEquals(
                "result-sidecar: ImagePullBackOff",
                WORKER_JOB.notStartedMessage(Optional.of(besideInitContainers(
                        "PodInitializing", initStatus("setup", MockCluster.waiting(null)), sidecar))));
    }

    /** Operator R5: the pods of two Jobs. */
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
