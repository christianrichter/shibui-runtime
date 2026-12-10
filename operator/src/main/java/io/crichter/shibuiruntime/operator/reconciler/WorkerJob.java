package io.crichter.shibuiruntime.operator.reconciler;

import io.crichter.shibuiruntime.operator.resource.FactoryJob;
import io.crichter.shibuiruntime.operator.resource.JobResult;
import io.crichter.shibuiruntime.operator.resource.JobResultSpec;
import io.fabric8.kubernetes.api.model.ConfigMap;
import io.fabric8.kubernetes.api.model.ConfigMapBuilder;
import io.fabric8.kubernetes.api.model.Container;
import io.fabric8.kubernetes.api.model.ContainerState;
import io.fabric8.kubernetes.api.model.ContainerStateTerminated;
import io.fabric8.kubernetes.api.model.ContainerStateWaiting;
import io.fabric8.kubernetes.api.model.ContainerStatus;
import io.fabric8.kubernetes.api.model.ObjectMetaBuilder;
import io.fabric8.kubernetes.api.model.OwnerReference;
import io.fabric8.kubernetes.api.model.OwnerReferenceBuilder;
import io.fabric8.kubernetes.api.model.Pod;
import io.fabric8.kubernetes.api.model.PodCondition;
import io.fabric8.kubernetes.api.model.PodStatus;
import io.fabric8.kubernetes.api.model.batch.v1.Job;
import io.fabric8.kubernetes.api.model.batch.v1.JobBuilder;
import io.fabric8.kubernetes.client.utils.KubernetesSerialization;
import java.time.Instant;
import java.time.ZoneOffset;
import java.time.format.DateTimeParseException;
import java.util.Collection;
import java.util.Comparator;
import java.util.List;
import java.util.Map;
import java.util.Objects;
import java.util.Optional;
import java.util.stream.Stream;

/**
 * What a FactoryJob's pod is made of, its ConfigMap and its JobResult (operator R8, D24) and its Job (R9), and what the
 * worker container shows in its pod (R5, R12). The worker container is the template's first container (decision 6 of
 * the operator's second task).
 */
final class WorkerJob {
    static final String FACTORYJOB_LABEL = "shibui-runtime.crichter.io/factoryjob";
    static final String TASK_LABEL = "shibui-runtime.crichter.io/task";
    static final String JOB_LABEL = "shibui-runtime.crichter.io/job";
    // the label Kubernetes gives a Job's pods
    static final String JOB_NAME_LABEL = "batch.kubernetes.io/job-name";
    static final String JOB_FILE_KEY = "job.json";
    static final String VOLUME = "job";
    static final String MOUNT_PATH = "/opt/factory/job";
    static final String JOB_FILE = MOUNT_PATH + "/" + JOB_FILE_KEY;
    static final String NO_POD = "no pod";
    private static final KubernetesSerialization SERIALIZATION = new KubernetesSerialization();

    private final Settings settings;
    private final String container;

    WorkerJob(Settings settings) {
        this.settings = settings;
        this.container = settings.template()
                .getSpec()
                .getTemplate()
                .getSpec()
                .getContainers()
                .get(0)
                .getName();
    }

    /** R9: the name of a FactoryJob's Job for its pod made again `restarts` times. */
    static String jobName(FactoryJob factoryJob, int restarts) {
        return "factory-worker-" + factoryJob.getMetadata().getName() + "-" + restarts;
    }

    /** R8: named after the FactoryJob, owned by it, with `spec.job` as JSON under `job.json`. */
    ConfigMap configMap(FactoryJob factoryJob) {
        return new ConfigMapBuilder()
                .withNewMetadata()
                .withName(factoryJob.getMetadata().getName())
                .withNamespace(factoryJob.getMetadata().getNamespace())
                .withOwnerReferences(owner(factoryJob))
                .endMetadata()
                .addToData(
                        JOB_FILE_KEY, SERIALIZATION.asJson(factoryJob.getSpec().getJob()))
                .build();
    }

    /** R8, D24: named after the FactoryJob, owned by it, without a `result`. */
    JobResult jobResult(FactoryJob factoryJob) {
        JobResult jobResult = new JobResult();
        jobResult.setMetadata(new ObjectMetaBuilder()
                .withName(factoryJob.getMetadata().getName())
                .withNamespace(factoryJob.getMetadata().getNamespace())
                .withOwnerReferences(owner(factoryJob))
                .build());
        jobResult.setSpec(new JobResultSpec());
        return jobResult;
    }

    /**
     * R9: the template with the name, the labels, the owner, the image (on the worker's container and every init
     * container), the job file and the deadline.
     */
    Job job(FactoryJob factoryJob, int restarts) {
        Map<String, String> labels = Map.of(
                FACTORYJOB_LABEL,
                factoryJob.getMetadata().getName(),
                TASK_LABEL,
                factoryJob.getSpec().getTaskId(),
                JOB_LABEL,
                factoryJob.getSpec().getJobId());
        Job job = new JobBuilder(SERIALIZATION.clone(settings.template()))
                .editOrNewMetadata()
                .withName(jobName(factoryJob, restarts))
                .withGenerateName(null)
                .withNamespace(factoryJob.getMetadata().getNamespace())
                .addToLabels(labels)
                .withOwnerReferences(owner(factoryJob))
                .endMetadata()
                .editSpec()
                .editTemplate()
                .editOrNewMetadata()
                .addToLabels(labels)
                .endMetadata()
                .editSpec()
                .editFirstContainer()
                .withImage(settings.workerImage())
                .addNewEnv()
                .withName("FACTORY_JOB_FILE")
                .withValue(JOB_FILE)
                .endEnv()
                .addNewVolumeMount()
                .withName(VOLUME)
                .withMountPath(MOUNT_PATH)
                .withReadOnly(true)
                .endVolumeMount()
                .endContainer()
                .addNewVolume()
                .withName(VOLUME)
                .withNewConfigMap()
                .withName(factoryJob.getMetadata().getName())
                .endConfigMap()
                .endVolume()
                .endSpec()
                .endTemplate()
                .withActiveDeadlineSeconds(settings.deadlineSeconds())
                .endSpec()
                .build();
        // R9: the sidecar (k8s R4) runs the workers' image too
        for (Container init : Objects.requireNonNullElse(
                job.getSpec().getTemplate().getSpec().getInitContainers(), List.<Container>of())) {
            init.setImage(settings.workerImage());
        }
        return job;
    }

    private static OwnerReference owner(FactoryJob factoryJob) {
        return new OwnerReferenceBuilder()
                .withApiVersion(factoryJob.getApiVersion())
                .withKind(factoryJob.getKind())
                .withName(factoryJob.getMetadata().getName())
                .withUid(factoryJob.getMetadata().getUid())
                .withController(true)
                .build();
    }

    /** The newest of a Job's pods, by creation time and then by name. */
    static Optional<Pod> newest(Collection<Pod> pods, String jobName) {
        return pods.stream()
                .filter(pod -> jobName.equals(
                        Objects.requireNonNullElse(pod.getMetadata().getLabels(), Map.<String, String>of())
                                .get(JOB_NAME_LABEL)))
                .max(Comparator.comparing((Pod pod) ->
                                Objects.requireNonNullElse(pod.getMetadata().getCreationTimestamp(), ""))
                        .thenComparing(pod -> pod.getMetadata().getName()));
    }

    /** The worker container's status in its pod, found by its name. */
    Optional<ContainerStatus> status(Pod pod) {
        if (pod.getStatus() == null || pod.getStatus().getContainerStatuses() == null) {
            return Optional.empty();
        }
        return pod.getStatus().getContainerStatuses().stream()
                .filter(status -> container.equals(status.getName()))
                .findFirst();
    }

    /**
     * R5: when the worker container started, running or terminated after a start. A `startedAt` that is missing, empty
     * or the zero time of 1970, which Kubernetes gives a container that terminated without starting, is no start
     * (decision 7).
     */
    static Optional<Instant> startedAt(ContainerStatus status) {
        ContainerState state = status.getState();
        if (state == null) {
            return Optional.empty();
        }
        if (state.getRunning() != null) {
            return time(state.getRunning().getStartedAt());
        }
        return terminated(status).flatMap(terminated -> time(terminated.getStartedAt()));
    }

    static Optional<ContainerStateTerminated> terminated(ContainerStatus status) {
        return Optional.ofNullable(status.getState()).map(ContainerState::getTerminated);
    }

    private static Optional<Instant> time(String value) {
        if (value == null || value.isEmpty()) {
            return Optional.empty();
        }
        try {
            Instant time = Instant.parse(value);
            return time.atOffset(ZoneOffset.UTC).getYear() > 1970 ? Optional.of(time) : Optional.empty();
        } catch (DateTimeParseException e) {
            return Optional.empty();
        }
    }

    /**
     * R12's message for a worker container that never started: its waiting reason, its terminated reason, the pod's
     * reason, the reason of the pod's `PodScheduled` condition while it isn't true, or "no pod". A waiting reason
     * `PodInitializing`, which the worker container has until its pod's init containers have started, gives way to the
     * first init container in the pod's `initContainerStatuses` that waits with a reason, as its name, a colon and its
     * reason, such as `result-sidecar: ImagePullBackOff`.
     */
    String notStartedMessage(Optional<Pod> pod) {
        if (pod.isEmpty()) {
            return NO_POD;
        }
        Optional<ContainerState> state = status(pod.get()).map(ContainerStatus::getState);
        Stream<String> podScheduled =
                Optional.ofNullable(pod.get().getStatus()).map(PodStatus::getConditions).orElse(List.of()).stream()
                        .filter(condition ->
                                "PodScheduled".equals(condition.getType()) && !"True".equals(condition.getStatus()))
                        .map(PodCondition::getReason);
        return Stream.concat(
                        Stream.of(
                                state.map(ContainerState::getWaiting)
                                        .map(ContainerStateWaiting::getReason)
                                        .map(reason -> "PodInitializing".equals(reason)
                                                ? initContainerWaiting(pod.get())
                                                        .orElse(reason)
                                                : reason)
                                        .orElse(null),
                                state.map(ContainerState::getTerminated)
                                        .map(ContainerStateTerminated::getReason)
                                        .orElse(null),
                                Optional.ofNullable(pod.get().getStatus())
                                        .map(PodStatus::getReason)
                                        .orElse(null)),
                        podScheduled)
                .filter(reason -> reason != null && !reason.isEmpty())
                .findFirst()
                .orElse("");
    }

    /** R12: the first init container, in list order, that waits with a reason, as `name: reason`. */
    private static Optional<String> initContainerWaiting(Pod pod) {
        return Optional.ofNullable(pod.getStatus()).map(PodStatus::getInitContainerStatuses).orElse(List.of()).stream()
                .flatMap(status -> Optional.ofNullable(status.getState())
                        .map(ContainerState::getWaiting)
                        .map(ContainerStateWaiting::getReason)
                        .filter(reason -> !reason.isEmpty())
                        .map(reason -> status.getName() + ": " + reason)
                        .stream())
                .findFirst();
    }
}
