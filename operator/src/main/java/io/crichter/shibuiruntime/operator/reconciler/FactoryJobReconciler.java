package io.crichter.shibuiruntime.operator.reconciler;

import io.crichter.shibuiruntime.operator.resource.FactoryJob;
import io.crichter.shibuiruntime.operator.resource.FactoryJobPhase;
import io.crichter.shibuiruntime.operator.resource.FactoryJobStatus;
import io.fabric8.kubernetes.api.model.Condition;
import io.fabric8.kubernetes.api.model.ConditionBuilder;
import io.fabric8.kubernetes.api.model.ContainerStateTerminated;
import io.fabric8.kubernetes.api.model.ContainerStatus;
import io.fabric8.kubernetes.api.model.DeletionPropagation;
import io.fabric8.kubernetes.api.model.Event;
import io.fabric8.kubernetes.api.model.EventBuilder;
import io.fabric8.kubernetes.api.model.HasMetadata;
import io.fabric8.kubernetes.api.model.ObjectReferenceBuilder;
import io.fabric8.kubernetes.api.model.Pod;
import io.fabric8.kubernetes.api.model.batch.v1.Job;
import io.fabric8.kubernetes.api.model.batch.v1.JobCondition;
import io.fabric8.kubernetes.client.KubernetesClient;
import io.fabric8.kubernetes.client.KubernetesClientException;
import io.javaoperatorsdk.operator.Operator;
import io.javaoperatorsdk.operator.RegisteredController;
import io.javaoperatorsdk.operator.api.config.informer.InformerEventSourceConfiguration;
import io.javaoperatorsdk.operator.api.reconciler.Context;
import io.javaoperatorsdk.operator.api.reconciler.EventSourceContext;
import io.javaoperatorsdk.operator.api.reconciler.Reconciler;
import io.javaoperatorsdk.operator.api.reconciler.UpdateControl;
import io.javaoperatorsdk.operator.processing.event.ResourceID;
import io.javaoperatorsdk.operator.processing.event.source.EventSource;
import io.javaoperatorsdk.operator.processing.event.source.informer.InformerEventSource;
import io.javaoperatorsdk.operator.processing.retry.GenericRetry;
import java.net.HttpURLConnection;
import java.time.Clock;
import java.time.Duration;
import java.time.Instant;
import java.time.temporal.ChronoUnit;
import java.util.ArrayList;
import java.util.List;
import java.util.Objects;
import java.util.Optional;
import java.util.Set;
import java.util.concurrent.ThreadLocalRandom;
import java.util.stream.Collectors;
import java.util.stream.Stream;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;

/**
 * Reconciles a FactoryJob (operator R5 to R18, D7, D8, D11): admits it within its pool's limit, starts its worker's Job,
 * follows the Job and its pod, gives a worker that ended before it began a new pod after the pause, writes the status
 * and the events, reports the end to the orchestrator and deletes the FactoryJob a day later. Its status is written
 * from a fresh read with its resourceVersion, so a write on a stale read fails (409) and the reconcile is retried; what
 * follows a write (the pause, an event, a delete) runs only once it has succeeded.
 */
public class FactoryJobReconciler implements Reconciler<FactoryJob> {
    static final Duration RECHECK = Duration.ofSeconds(2);
    // R17 (register): JOSDK's default retry gives up after 5 attempts, about 25 seconds, and its reconcile then waits
    // for the maximum reconciliation interval, 10 hours by default. So a reconcile that keeps failing (an end the
    // orchestrator didn't record, an outage of the API server) is retried at growing intervals of at most a minute,
    // without end, and every FactoryJob is reconciled at least once a minute, which also deletes a reported one within
    // about a minute of its day (R18)
    static final Duration RETRY_FIRST = Duration.ofSeconds(2);
    static final double RETRY_GROWTH = 2;
    static final Duration RETRY_LONGEST = Duration.ofMinutes(1);
    static final Duration MAX_INTERVAL = Duration.ofMinutes(1);
    static final String REPORTED = "Reported";
    static final Duration KEPT = Duration.ofDays(1);
    static final Duration NOT_STARTED_AFTER = Duration.ofMinutes(5);
    static final int MAX_RESTARTS = 10;
    static final String NOT_STARTED = "NotStarted";
    static final String JOB_GONE_MESSAGE = "the Job was deleted before its end was seen";
    static final String COMPONENT = "factory-operator";
    static final String NORMAL = "Normal";
    static final String WARNING = "Warning";
    private static final String JOBS = "jobs";
    private static final String PODS = "pods";
    private static final Set<String> OWN_REASONS = Set.of("Error", "OOMKilled");
    private static final Logger log = LoggerFactory.getLogger(FactoryJobReconciler.class);

    private final Clock clock;
    private final WorkerJob workerJob;
    private final Launches launches;
    private final int maxRunning;
    private final SyncCall syncCall;

    public FactoryJobReconciler(Settings settings, SyncCall syncCall) {
        this(settings, syncCall, Clock.systemUTC());
    }

    /** With a clock of its own, which only the tests give (R7's, R12's and R18's durations). */
    FactoryJobReconciler(Settings settings, SyncCall syncCall, Clock clock) {
        this.clock = clock;
        this.workerJob = new WorkerJob(settings);
        this.launches = new Launches(clock);
        this.maxRunning = settings.maxRunning();
        this.syncCall = syncCall;
    }

    /**
     * Registers the reconciler with the operator: it watches its pod's namespace alone (R1), the client's, and is
     * retried as R17 asks (the comment on RETRY_FIRST).
     */
    public static RegisteredController<FactoryJob> register(Operator operator, FactoryJobReconciler reconciler) {
        return operator.register(
                reconciler,
                config -> config.watchingOnlyCurrentNamespace()
                        .withRetry(GenericRetry.builder()
                                .withInitialInterval(RETRY_FIRST)
                                .withIntervalMultiplier(RETRY_GROWTH)
                                .withMaxInterval(RETRY_LONGEST)
                                .withoutMaxAttempts()
                                .build())
                        .withReconciliationMaxInterval(MAX_INTERVAL));
    }

    /** The Jobs and pods of the FactoryJobs, each mapped to its FactoryJob by the label R9 gives it. */
    @Override
    public List<EventSource<?, FactoryJob>> prepareEventSources(EventSourceContext<FactoryJob> context) {
        return List.of(informer(Job.class, JOBS), informer(Pod.class, PODS));
    }

    private static <R extends HasMetadata> InformerEventSource<R, FactoryJob> informer(Class<R> type, String name) {
        return new InformerEventSource<>(InformerEventSourceConfiguration.from(type, FactoryJob.class)
                .withName(name)
                .withLabelSelector(WorkerJob.FACTORYJOB_LABEL)
                .withSecondaryToPrimaryMapper(resource -> Set.of(new ResourceID(
                        resource.getMetadata().getLabels().get(WorkerJob.FACTORYJOB_LABEL),
                        resource.getMetadata().getNamespace())))
                .build());
    }

    @Override
    public UpdateControl<FactoryJob> reconcile(FactoryJob factoryJob, Context<FactoryJob> context) {
        if (factoryJob.getStatus() == null || factoryJob.getStatus().getPhase() == null) {
            return admit(queue(context.getClient(), factoryJob), context);
        }
        return switch (factoryJob.getStatus().getPhase()) {
            case Pending -> admit(factoryJob, context);
            case Starting, Running -> watch(factoryJob, context);
            // R16: a Job or pod deleted after the end changes nothing
            case Succeeded, Failed -> afterTheEnd(factoryJob, context.getClient());
        };
    }

    /**
     * R17, R18: an ended FactoryJob is reported until the orchestrator has recorded its end, and a day after that it is
     * deleted, its ConfigMap and remaining Jobs with it by their owner references. One not yet reported stays; one the
     * API server shows reported, though the cache doesn't yet, isn't reported again.
     */
    UpdateControl<FactoryJob> afterTheEnd(FactoryJob cached, KubernetesClient client) {
        String name = cached.getMetadata().getName();
        Optional<Instant> reported = reported(cached);
        if (reported.isPresent()) {
            if (!clock.instant().isBefore(reported.get().plus(KEPT))) {
                client.resource(cached).delete();
                log.info("{}: deleted, a day after its end was reported", name);
            }
            return UpdateControl.noUpdate();
        }
        FactoryJob factoryJob = client.resource(cached).get();
        if (factoryJob == null || reported(factoryJob).isPresent()) {
            return UpdateControl.noUpdate();
        }
        Optional<String> failure = syncCall.report(name, factoryJob.getStatus());
        if (failure.isPresent()) {
            String message = "the orchestrator didn't record the end: " + failure.get();
            event(client, factoryJob, WARNING, "ReportFailed", message);
            // the reconcile fails, and JOSDK's retry (register) sends it again
            throw new IllegalStateException(name + ": " + message);
        }
        markReported(factoryJob);
        write(client, factoryJob);
        log.info("{}: {}: the orchestrator recorded the end", name, REPORTED);
        return UpdateControl.noUpdate();
    }

    /** R17: when the condition `Reported` became true, if it is. */
    static Optional<Instant> reported(FactoryJob factoryJob) {
        if (factoryJob.getStatus() == null || factoryJob.getStatus().getConditions() == null) {
            return Optional.empty();
        }
        return factoryJob.getStatus().getConditions().stream()
                .filter(condition -> REPORTED.equals(condition.getType()) && "True".equals(condition.getStatus()))
                .findFirst()
                .map(condition -> Instant.parse(condition.getLastTransitionTime()));
    }

    // R17: the condition Reported, true from now, in place of any earlier one
    private void markReported(FactoryJob factoryJob) {
        FactoryJobStatus status = factoryJob.getStatus();
        List<Condition> conditions = new ArrayList<>(Objects.requireNonNullElse(status.getConditions(), List.of()));
        conditions.removeIf(condition -> REPORTED.equals(condition.getType()));
        conditions.add(new ConditionBuilder()
                .withType(REPORTED)
                .withStatus("True")
                .withReason("Recorded")
                .withMessage("the orchestrator recorded the end")
                .withLastTransitionTime(
                        clock.instant().truncatedTo(ChronoUnit.SECONDS).toString())
                .withObservedGeneration(factoryJob.getMetadata().getGeneration())
                .build());
        status.setConditions(conditions);
    }

    private static UpdateControl<FactoryJob> recheck(Duration delay) {
        return UpdateControl.<FactoryJob>noUpdate().rescheduleAfter(delay.compareTo(RECHECK) < 0 ? delay : RECHECK);
    }

    // R5, R16: a new FactoryJob is Pending, no pod made again
    private FactoryJob queue(KubernetesClient client, FactoryJob factoryJob) {
        FactoryJobStatus status = new FactoryJobStatus();
        status.setPhase(FactoryJobPhase.Pending);
        status.setRestarts(0);
        factoryJob.setStatus(status);
        FactoryJob written = write(client, factoryJob);
        event(client, written, NORMAL, "Queued", "waits for a slot of the pool " + pool(written));
        return written;
    }

    /**
     * R6, R7, D10, D11: a Pending FactoryJob that the cache shows among its pool's oldest is checked again under the
     * lock, against the FactoryJobs read from the API server, and started there, so the next start counts it.
     */
    private UpdateControl<FactoryJob> admit(FactoryJob cached, Context<FactoryJob> context) {
        Duration paused = launches.pauseLeft();
        String namespace = cached.getMetadata().getNamespace();
        if (!paused.isZero()) {
            return recheck(paused);
        }
        if (!Launches.admits(cached, context.getPrimaryCache().list(namespace).toList(), maxRunning)) {
            return recheck(RECHECK);
        }
        KubernetesClient client = context.getClient();
        return launches.locked(() -> {
            Duration left = launches.pauseLeft();
            if (!left.isZero()) {
                return recheck(left);
            }
            List<FactoryJob> all = client.resources(FactoryJob.class)
                    .inNamespace(namespace)
                    .list()
                    .getItems();
            Optional<FactoryJob> fresh = all.stream()
                    .filter(other -> other.getMetadata()
                            .getName()
                            .equals(cached.getMetadata().getName()))
                    .findFirst();
            if (fresh.isEmpty()) {
                return UpdateControl.noUpdate();
            }
            if (Launches.phase(fresh.get()) == FactoryJobPhase.Pending
                    && Launches.admits(fresh.get(), all, maxRunning)) {
                start(client, fresh.get());
            }
            return recheck(RECHECK);
        });
    }

    // R8, R9, R10: the ConfigMap, then the Job, then Starting; under the launches' lock
    private void start(KubernetesClient client, FactoryJob factoryJob) {
        String name = factoryJob.getMetadata().getName();
        try {
            client.resource(workerJob.configMap(factoryJob)).create();
        } catch (KubernetesClientException e) {
            // R8: a ConfigMap that exists already is used as it is
            if (e.getCode() != HttpURLConnection.HTTP_CONFLICT) {
                refused(client, factoryJob, "the ConfigMap " + name, e);
                return;
            }
        }
        int restarts = restarts(factoryJob);
        Job job = workerJob.job(factoryJob, restarts);
        String jobName = job.getMetadata().getName();
        try {
            client.resource(job).create();
        } catch (KubernetesClientException e) {
            // R9: a create the operator repeats gets "already exists", and that Job is this pod's
            if (e.getCode() != HttpURLConnection.HTTP_CONFLICT) {
                refused(client, factoryJob, "the Job " + jobName, e);
                return;
            }
        }
        FactoryJobStatus status = Objects.requireNonNullElseGet(factoryJob.getStatus(), FactoryJobStatus::new);
        status.setPhase(FactoryJobPhase.Starting);
        status.setJobName(jobName);
        status.setPodName(null);
        status.setStartedAt(null);
        status.setReason(null);
        status.setMessage(null);
        status.setExitCode(null);
        status.setRestarts(restarts);
        factoryJob.setStatus(status);
        FactoryJob written = write(client, factoryJob);
        event(client, written, NORMAL, "JobCreated", "created the Job " + jobName + ", restarts " + restarts);
    }

    /**
     * R10: a 4xx answer other than 409 and 429 is a refusal, which leaves the FactoryJob Pending and pauses the launches
     * (R7); anything else is raised, and the reconcile is retried.
     */
    private void refused(KubernetesClient client, FactoryJob factoryJob, String what, KubernetesClientException e) {
        int code = e.getCode();
        if (code < 400 || code >= 500 || code == 429) {
            throw e;
        }
        Instant until = launches.pause();
        String why = e.getStatus() != null && e.getStatus().getMessage() != null
                ? e.getStatus().getMessage()
                : e.getMessage();
        event(
                client,
                factoryJob,
                WARNING,
                "Refused",
                "the cluster refused to create " + what + ": " + code + " " + why);
        paused(client, factoryJob, until, "the refused create of " + what);
    }

    // R7: the pause's event, on the FactoryJob whose end or refused start caused it
    private void paused(KubernetesClient client, FactoryJob factoryJob, Instant until, String cause) {
        event(
                client,
                factoryJob,
                WARNING,
                "Paused",
                "no Job is created for any FactoryJob until " + until.truncatedTo(ChronoUnit.SECONDS) + ", after "
                        + cause);
    }

    /**
     * R5, R11 to R16, D7, D8: a Starting or Running FactoryJob, read afresh: its start, its Job's end, R12's 5 minutes
     * and R15a's Job gone.
     */
    private UpdateControl<FactoryJob> watch(FactoryJob cached, Context<FactoryJob> context) {
        KubernetesClient client = context.getClient();
        FactoryJob factoryJob = client.resource(cached).get();
        if (factoryJob == null) {
            return UpdateControl.noUpdate();
        }
        FactoryJobPhase phase = Launches.phase(factoryJob);
        // ended, or back to Pending, since the cache was read: reconciled again, from the cache then (R17)
        if (phase != FactoryJobPhase.Starting && phase != FactoryJobPhase.Running) {
            return recheck(RECHECK);
        }
        String namespace = factoryJob.getMetadata().getNamespace();
        String jobName = factoryJob.getStatus().getJobName();
        // R15a: gone means the API server answers 404, not that the cache has no entry yet
        Optional<Job> job = context.<Job>getSecondaryResource(Job.class, JOBS, jobName)
                .or(() -> Optional.ofNullable(client.batch()
                        .v1()
                        .jobs()
                        .inNamespace(namespace)
                        .withName(jobName)
                        .get()));
        Optional<Pod> pod = WorkerJob.newest(
                context.getSecondaryResourcesAsStream(Pod.class, PODS).toList(), jobName);
        Optional<ContainerStatus> container = pod.flatMap(workerJob::status);

        factoryJob = seen(client, factoryJob, pod, container);
        FactoryJobStatus status = factoryJob.getStatus();
        // R12's mark, which R9 clears for every new Job: its own delete, ended as R12 says unless the worker started
        boolean marked = status.getPhase() == FactoryJobPhase.Starting && NOT_STARTED.equals(status.getReason());
        if (job.isEmpty()) {
            End end = marked
                    ? End.preStart(NOT_STARTED, status.getMessage(), null)
                    : End.failed("JobGone", JOB_GONE_MESSAGE, null);
            return ended(client, factoryJob, end, Optional.empty(), Optional.empty());
        }
        if (marked) {
            if (job.get().getMetadata().getDeletionTimestamp() == null) {
                delete(client, job.get());
            }
            return recheck(RECHECK);
        }
        if (hasEnded(job.get(), container)) {
            // the end's exit code and message from the pods as the API server has them now, not as the cache does
            Optional<Pod> fresh = WorkerJob.newest(
                    client.pods()
                            .inNamespace(namespace)
                            .withLabel(WorkerJob.JOB_NAME_LABEL, jobName)
                            .list()
                            .getItems(),
                    jobName);
            Optional<ContainerStatus> freshContainer = fresh.flatMap(workerJob::status);
            if (hasEnded(job.get(), freshContainer)) {
                return ended(
                        client, factoryJob, classify(job.get(), status, fresh, freshContainer), fresh, freshContainer);
            }
        }
        if (status.getPhase() == FactoryJobPhase.Starting) {
            Instant created = Instant.parse(job.get().getMetadata().getCreationTimestamp());
            // a Job someone else is deleting gets no mark: its end is R15a's, not R12's own delete
            if (job.get().getMetadata().getDeletionTimestamp() == null
                    && !clock.instant().isBefore(created.plus(NOT_STARTED_AFTER))) {
                // R12: not started 5 minutes after the Job's creation: the mark first, then the delete
                status.setReason(NOT_STARTED);
                status.setMessage(workerJob.notStartedMessage(pod));
                write(client, factoryJob);
                delete(client, job.get());
            }
            return recheck(RECHECK);
        }
        return UpdateControl.noUpdate();
    }

    // R5: the worker container's start, recorded the first time it is seen, and the newest pod
    private FactoryJob seen(
            KubernetesClient client, FactoryJob factoryJob, Optional<Pod> pod, Optional<ContainerStatus> container) {
        FactoryJobStatus status = factoryJob.getStatus();
        Optional<Instant> start = container.flatMap(WorkerJob::startedAt);
        boolean started = status.getStartedAt() == null && start.isPresent();
        String podName = pod.map(p -> p.getMetadata().getName()).orElse(status.getPodName());
        if (!started && Objects.equals(podName, status.getPodName())) {
            return factoryJob;
        }
        status.setPodName(podName);
        if (started) {
            status.setStartedAt(start.get());
            status.setPhase(FactoryJobPhase.Running);
        }
        FactoryJob written = write(client, factoryJob);
        if (started) {
            event(client, written, NORMAL, "Started", "the worker container of the pod " + podName + " started");
        }
        return written;
    }

    /**
     * Decision 8: a Job has ended once its Complete or Failed condition is true; a Job being deleted without either,
     * once its worker container shows terminated (R15a).
     */
    private static boolean hasEnded(Job job, Optional<ContainerStatus> container) {
        return condition(job, "Complete").isPresent()
                || condition(job, "Failed").isPresent()
                || (job.getMetadata().getDeletionTimestamp() != null
                        && container.flatMap(WorkerJob::terminated).isPresent());
    }

    private static Optional<JobCondition> condition(Job job, String type) {
        if (job.getStatus() == null || job.getStatus().getConditions() == null) {
            return Optional.empty();
        }
        return job.getStatus().getConditions().stream()
                .filter(condition -> type.equals(condition.getType()) && "True".equals(condition.getStatus()))
                .findFirst();
    }

    /** R11 to R15: what an end is, from the worker container's exit code, its start and the Job's conditions. */
    private End classify(Job job, FactoryJobStatus status, Optional<Pod> pod, Optional<ContainerStatus> container) {
        Optional<ContainerStateTerminated> terminated = container.flatMap(WorkerJob::terminated);
        Integer exitCode = terminated.map(ContainerStateTerminated::getExitCode).orElse(null);
        int code = exitCode == null ? -1 : exitCode;
        String message = terminated.map(ContainerStateTerminated::getMessage).orElse("");
        boolean started = status.getStartedAt() != null
                || container.flatMap(WorkerJob::startedAt).isPresent();
        String failed = condition(job, "Failed").map(JobCondition::getReason).orElse("");
        boolean complete = condition(job, "Complete").isPresent();
        if (code == 3) {
            return End.preStart("ConfigurationCheck", message, exitCode);
        }
        if (code == 4) {
            return End.preStart("StartNotConfirmed", message, exitCode);
        }
        // R12: a Job that ended, its Failed condition set (or, being deleted, its container terminated, R15a),
        // without a start; a Complete Job's worker exited with 0
        if (!started && !complete) {
            return End.preStart(NOT_STARTED, workerJob.notStartedMessage(pod), exitCode);
        }
        if (code == 2) {
            return End.failed("InvalidJobFile", message, exitCode);
        }
        if ("DeadlineExceeded".equals(failed)) {
            return End.failed("DeadlineExceeded", message, exitCode);
        }
        if (code == 0 || (exitCode == null && complete)) {
            return new End(false, FactoryJobPhase.Succeeded, "Completed", message, exitCode);
        }
        String reason = terminated.map(ContainerStateTerminated::getReason).orElse("");
        // R15: a reason Kubernetes gives other than these goes first into the message
        String others = Stream.of(reason, failed)
                .filter(other -> other != null && !other.isEmpty() && !OWN_REASONS.contains(other))
                .collect(Collectors.joining(", "));
        return End.failed("OOMKilled".equals(reason) ? "OOMKilled" : "Error", joined(others, message), exitCode);
    }

    private static String joined(String first, String then) {
        if (first == null || first.isEmpty()) {
            return then == null ? "" : then;
        }
        return then == null || then.isEmpty() ? first : first + ": " + then;
    }

    /**
     * R11 to R15a: an end written. A pre-start end puts the FactoryJob back to Pending with `restarts` one up, or
     * fails it once `restarts` is 10 (R13), and pauses the launches (R7); the ended Job stays for its log (D8). A
     * FactoryJob back to Pending, or ended, is reconciled again (to start it, or to report its end, R17), since its
     * status write wakes nothing.
     */
    private UpdateControl<FactoryJob> ended(
            KubernetesClient client,
            FactoryJob factoryJob,
            End end,
            Optional<Pod> pod,
            Optional<ContainerStatus> container) {
        FactoryJobStatus status = factoryJob.getStatus();
        pod.ifPresent(p -> status.setPodName(p.getMetadata().getName()));
        if (status.getStartedAt() == null) {
            container.flatMap(WorkerJob::startedAt).ifPresent(status::setStartedAt);
        }
        status.setExitCode(end.exitCode());
        status.setReason(end.reason());
        status.setMessage(end.message());
        String exit = end.exitCode() == null ? "" : ", exit " + end.exitCode();
        if (!end.preStart()) {
            status.setPhase(end.phase());
            status.setFinishedAt(clock.instant());
            FactoryJob written = write(client, factoryJob);
            event(
                    client,
                    written,
                    end.phase() == FactoryJobPhase.Succeeded ? NORMAL : WARNING,
                    end.phase().name(),
                    end.reason() + exit);
            return recheck(RECHECK);
        }
        int restarts = restarts(factoryJob);
        if (restarts >= MAX_RESTARTS) {
            status.setPhase(FactoryJobPhase.Failed);
            status.setReason("TooManyRestarts");
            status.setMessage(joined(end.reason(), end.message()));
            status.setFinishedAt(clock.instant());
        } else {
            status.setPhase(FactoryJobPhase.Pending);
            status.setRestarts(restarts + 1);
        }
        // operator R7: the end's status write is inside the launches' lock, with the pause, so that no start lands
        // between the end's write and the pause
        launches.locked(() -> {
            FactoryJob recorded = write(client, factoryJob);
            Instant until = launches.pause();
            if (recorded.getStatus().getPhase() == FactoryJobPhase.Failed) {
                event(client, recorded, WARNING, "Failed", "TooManyRestarts after " + end.reason() + exit);
            } else {
                event(
                        client,
                        recorded,
                        WARNING,
                        "Restarting",
                        end.reason() + exit + ": a new pod after the pause, restarts " + (restarts + 1));
            }
            paused(client, recorded, until, "the end " + end.reason() + " of " + jobName(recorded));
            return recorded;
        });
        return recheck(RECHECK);
    }

    private static String jobName(FactoryJob factoryJob) {
        return Objects.requireNonNullElse(factoryJob.getStatus().getJobName(), "");
    }

    // R12: a Job whose worker never started, deleted in the foreground
    private static void delete(KubernetesClient client, Job job) {
        client.batch()
                .v1()
                .jobs()
                .inNamespace(job.getMetadata().getNamespace())
                .withName(job.getMetadata().getName())
                .withPropagationPolicy(DeletionPropagation.FOREGROUND)
                .delete();
    }

    private static int restarts(FactoryJob factoryJob) {
        if (factoryJob.getStatus() == null || factoryJob.getStatus().getRestarts() == null) {
            return 0;
        }
        return factoryJob.getStatus().getRestarts();
    }

    private static String pool(FactoryJob factoryJob) {
        return factoryJob.getSpec().getPool();
    }

    // R5: only the operator writes the status, on the resourceVersion it read
    private static FactoryJob write(KubernetesClient client, FactoryJob factoryJob) {
        factoryJob.getStatus().setObservedGeneration(factoryJob.getMetadata().getGeneration());
        return client.resource(factoryJob).updateStatus();
    }

    /**
     * R16: an event on the FactoryJob, in the core group, created under a name of its own, and logged. An event that
     * can't be written is logged and doesn't fail the reconcile, whose status write has happened.
     */
    private void event(KubernetesClient client, FactoryJob factoryJob, String type, String reason, String message) {
        String name = factoryJob.getMetadata().getName();
        if (WARNING.equals(type)) {
            log.warn("{}: {}: {}", name, reason, message);
        } else {
            log.info("{}: {}: {}", name, reason, message);
        }
        String now = clock.instant().truncatedTo(ChronoUnit.SECONDS).toString();
        Event event = new EventBuilder()
                .withNewMetadata()
                .withName(name + "."
                        + Long.toHexString(ThreadLocalRandom.current().nextLong()))
                .withNamespace(factoryJob.getMetadata().getNamespace())
                .endMetadata()
                .withInvolvedObject(new ObjectReferenceBuilder()
                        .withApiVersion(factoryJob.getApiVersion())
                        .withKind(factoryJob.getKind())
                        .withName(name)
                        .withNamespace(factoryJob.getMetadata().getNamespace())
                        .withUid(factoryJob.getMetadata().getUid())
                        .build())
                .withType(type)
                .withReason(reason)
                .withMessage(message)
                .withFirstTimestamp(now)
                .withLastTimestamp(now)
                .withCount(1)
                .withNewSource()
                .withComponent(COMPONENT)
                .endSource()
                .withReportingComponent(COMPONENT)
                .build();
        try {
            client.resource(event).create();
        } catch (KubernetesClientException e) {
            log.warn("{}: the event {} could not be written: {}", name, reason, e.getMessage());
        }
    }

    /** An end (R11 to R15a): a pre-start one gives a new pod (R11, R12), any other is the FactoryJob's. */
    private record End(boolean preStart, FactoryJobPhase phase, String reason, String message, Integer exitCode) {
        static End preStart(String reason, String message, Integer exitCode) {
            return new End(true, FactoryJobPhase.Pending, reason, message, exitCode);
        }

        static End failed(String reason, String message, Integer exitCode) {
            return new End(false, FactoryJobPhase.Failed, reason, message, exitCode);
        }
    }
}
