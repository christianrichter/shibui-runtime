package io.crichter.shibuiruntime.operator.reconciler;

import io.crichter.shibuiruntime.operator.resource.FactoryJob;
import io.crichter.shibuiruntime.operator.resource.FactoryJobPhase;
import io.crichter.shibuiruntime.operator.resource.FactoryJobStatus;
import io.crichter.shibuiruntime.operator.resource.JobResult;
import io.crichter.shibuiruntime.operator.resource.PlaybookRun;
import io.crichter.shibuiruntime.operator.resource.RunMessage;
import io.crichter.shibuiruntime.operator.resource.RunMessageType;
import io.fabric8.kubernetes.api.model.Condition;
import io.fabric8.kubernetes.api.model.ConditionBuilder;
import io.fabric8.kubernetes.api.model.ContainerStateTerminated;
import io.fabric8.kubernetes.api.model.ContainerStatus;
import io.fabric8.kubernetes.api.model.DeletionPropagation;
import io.fabric8.kubernetes.api.model.HasMetadata;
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
import java.util.stream.Collectors;
import java.util.stream.Stream;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;
import tools.jackson.databind.node.ObjectNode;

/**
 * Reconciles a FactoryJob (operator R5 to R18, D7, D8, D11, D21 to D24): holds it with its finalizer until its end is
 * reported, admits it within its pool's limit, starts its worker's Job after its ConfigMap and its JobResult, follows
 * the Job and its pod, gives a worker that ended before it began a new pod after the pause, writes the status and the
 * events, reports the worker's start and its end, the end with the worker's outcome and its JobResult's text, to the
 * orchestrator, from M9 the end of a run's FactoryJob once its run's cancel or deletion is recorded, ends one deleted
 * before its end as `Deleted`, and deletes the FactoryJob a day after its end was reported. Its status is written from
 * a fresh read with its resourceVersion, so a write on a stale read fails (409) and the reconcile is retried; what
 * follows a write (the pause, an event, a delete, the finalizer's removal) runs only once it has succeeded.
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
    static final String START_REPORTED = "StartReported";
    static final String FINALIZER = "shibui-runtime.crichter.io/report";
    static final Duration KEPT = Duration.ofDays(1);
    static final Duration NOT_STARTED_AFTER = Duration.ofMinutes(5);
    static final int MAX_RESTARTS = 10;
    static final String NOT_STARTED = "NotStarted";
    /** R10: a Pending FactoryJob's reason after a refused start, never reported. */
    static final String REFUSED = "Refused";

    static final String JOB_GONE_MESSAGE = "the Job was deleted before its end was seen";
    static final String DELETED = "Deleted";
    static final String DELETED_MESSAGE = "the FactoryJob was deleted before its end";
    static final String NORMAL = Events.NORMAL;
    static final String WARNING = Events.WARNING;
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
     * Registers the reconciler with the operator: it watches its pod's namespace alone (R1), is retried as R17 asks (the
     * comment on RETRY_FIRST), and is called on every event of a FactoryJob, also while it is being deleted and once it
     * is gone, so that it manages its finalizer itself (R15b, R17b, D23): JOSDK otherwise sends a FactoryJob being
     * deleted only to a Cleaner, whose finalizer it adds to every FactoryJob, a Reported one too, and removes only at
     * the delete.
     */
    public static RegisteredController<FactoryJob> register(Operator operator, FactoryJobReconciler reconciler) {
        return operator.register(
                reconciler,
                config -> config.watchingOnlyCurrentNamespace()
                        .withTriggerReconcilerOnAllEvents(true)
                        .withRetry(retry())
                        .withReconciliationMaxInterval(MAX_INTERVAL));
    }

    /**
     * R17's retry (the comment on RETRY_FIRST), from M9 the run controller's too (R27) and from M10 the playbook
     * controller's (R33).
     */
    static GenericRetry retry() {
        return GenericRetry.builder()
                .withInitialInterval(RETRY_FIRST)
                .withIntervalMultiplier(RETRY_GROWTH)
                .withMaxInterval(RETRY_LONGEST)
                .withoutMaxAttempts()
                .build();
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
    public UpdateControl<FactoryJob> reconcile(FactoryJob cached, Context<FactoryJob> context) {
        // gone, once its finalizer was removed (R17b) or by a delete before the operator held it: nothing is left to do
        if (context.isPrimaryResourceDeleted()) {
            return UpdateControl.noUpdate();
        }
        KubernetesClient client = context.getClient();
        FactoryJob factoryJob = needsHold(cached) ? hold(client, cached) : cached;
        if (factoryJob.isMarkedForDeletion() && Launches.phase(factoryJob) == FactoryJobPhase.Pending) {
            return deletedBeforeItsStart(client, factoryJob);
        }
        if (factoryJob.getStatus() == null || factoryJob.getStatus().getPhase() == null) {
            return admit(queue(client, factoryJob), context);
        }
        return switch (factoryJob.getStatus().getPhase()) {
            case Pending -> admit(factoryJob, context);
            case Starting, Running -> watch(factoryJob, context);
            // R16: a Job or pod deleted after the end changes nothing; R15b: a FactoryJob deleted after it keeps it
            case Succeeded, Failed -> afterTheEnd(factoryJob, client);
        };
    }

    // R17b: the finalizer goes to every FactoryJob that lacks it, isn't Reported and isn't being deleted, which the API
    // server refuses
    private static boolean needsHold(FactoryJob factoryJob) {
        return !factoryJob.hasFinalizer(FINALIZER)
                && !factoryJob.isMarkedForDeletion()
                && reported(factoryJob).isEmpty();
    }

    /**
     * R17b, D23: the finalizer added before anything else, so before the ConfigMap of a new FactoryJob (R8), on the
     * resourceVersion read, so a write on a stale read fails (409) and the reconcile is retried.
     */
    private static FactoryJob hold(KubernetesClient client, FactoryJob factoryJob) {
        factoryJob.addFinalizer(FINALIZER);
        FactoryJob written = client.resource(factoryJob).update();
        log.info("{}: the finalizer {} added", factoryJob.getMetadata().getName(), FINALIZER);
        return written;
    }

    // R17b: only the report's finalizer removed, on the resourceVersion read; any other is left as it is
    private static void release(KubernetesClient client, FactoryJob factoryJob) {
        factoryJob.removeFinalizer(FINALIZER);
        client.resource(factoryJob).update();
        log.info("{}: the finalizer {} removed", factoryJob.getMetadata().getName(), FINALIZER);
    }

    /**
     * R17, R17b, R18: an ended FactoryJob is reported until the orchestrator has recorded its end, each try with its
     * JobResult's text read afresh when its outcome is a `finished` with `result_sha256`, then its finalizer is removed,
     * and a day after that it is deleted, its ConfigMap, its JobResult and remaining Jobs with it by their owner
     * references. One not yet reported stays; one the API server shows reported, though the cache doesn't yet, isn't
     * reported again. From M9 the report of a run's FactoryJob waits while its run's cancel or deletion isn't recorded
     * (held).
     */
    UpdateControl<FactoryJob> afterTheEnd(FactoryJob cached, KubernetesClient client) {
        String name = cached.getMetadata().getName();
        Optional<Instant> reported = reported(cached);
        if (reported.isPresent()) {
            // R17b: a Reported FactoryJob found with the finalizer, which an earlier reconcile didn't remove
            if (cached.hasFinalizer(FINALIZER)) {
                release(client, cached);
            }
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
        // R17 (M9): the end of a run's FactoryJob waits for its run's cancel or deletion to be recorded; meanwhile its
        // finalizer holds it
        if (held(client, factoryJob)) {
            return recheck(RECHECK);
        }
        String result;
        try {
            result = result(client, factoryJob);
        } catch (KubernetesClientException e) {
            String message = "the end wasn't sent: the JobResult " + name + " could not be read: "
                    + (e.getCode() > 0 ? e.getCode() + " " : "") + why(e);
            event(client, factoryJob, WARNING, "ReportFailed", message);
            // the reconcile fails, and JOSDK's retry (register) reads it again
            throw new IllegalStateException(name + ": " + message, e);
        }
        Optional<String> failure = syncCall.report(name, factoryJob.getStatus(), result);
        if (failure.isPresent()) {
            String message = "the orchestrator didn't record the end: " + failure.get();
            event(client, factoryJob, WARNING, "ReportFailed", message);
            // the reconcile fails, and JOSDK's retry (register) sends it again
            throw new IllegalStateException(name + ": " + message);
        }
        mark(factoryJob, REPORTED, "the orchestrator recorded the end");
        FactoryJob written = write(client, factoryJob);
        log.info("{}: {}: the orchestrator recorded the end", name, REPORTED);
        // R15b, R17b: the end reported, then the finalizer removed
        release(client, written);
        return UpdateControl.noUpdate();
    }

    /**
     * R17's M9 paragraph (D29, D30): whether the end report of a FactoryJob whose controller owner is a PlaybookRun
     * waits: while that run is being deleted and still carries the finalizer `record`, which the run controller removes
     * only after an answer to a call saying `deleted` says `recorded` or carries `refused` (R31), or while it has a
     * `cancel` without a verdict (R30). The run and its messages are read from the API server, not a cache, so the wait
     * never misses a cancel the run controller has acted on: the messages without the run label first, those made with
     * `kubectl` that the run's reconcile hasn't labelled yet (R25), then those labelled with the run; a cancel labelled
     * with another run waits for its run's reconcile to label it. A run that is gone holds nothing.
     */
    static boolean held(KubernetesClient client, FactoryJob factoryJob) {
        Optional<String> owner = PlaybookRunReconciler.owner(factoryJob);
        if (owner.isEmpty()) {
            return false;
        }
        String namespace = factoryJob.getMetadata().getNamespace();
        PlaybookRun run = client.resources(PlaybookRun.class)
                .inNamespace(namespace)
                .withName(owner.get())
                .get();
        if (run == null) {
            return false;
        }
        if (run.isMarkedForDeletion() && run.hasFinalizer(PlaybookRunReconciler.RECORD)) {
            return true;
        }
        // the unlabelled first: the run's reconcile never removes the label, it only sets it to the run (R25), so a
        // message it labels between the two reads is in one of the lists; one labelled with another run is in neither
        // until it sets it (R17)
        List<RunMessage> unlabelled = client.resources(RunMessage.class)
                .inNamespace(namespace)
                .withoutLabel(PlaybookRunReconciler.RUN_LABEL)
                .list()
                .getItems();
        List<RunMessage> labelled = client.resources(RunMessage.class)
                .inNamespace(namespace)
                .withLabel(PlaybookRunReconciler.RUN_LABEL, owner.get())
                .list()
                .getItems();
        return Stream.concat(unlabelled.stream(), labelled.stream())
                .anyMatch(message -> PlaybookRunReconciler.runName(message)
                                .filter(owner.get()::equals)
                                .isPresent()
                        && message.getSpec().getType() == RunMessageType.cancel
                        && !PlaybookRunReconciler.hasVerdict(message));
    }

    /**
     * R17, D24: for an end whose outcome is a `finished` with `result_sha256`, the text of the FactoryJob's JobResult,
     * read from the API server by its name, never from a cache, and sent as it is, unchecked (orchestrator R46); null
     * for any other end, and for a JobResult that is missing (404), without a spec, or whose `result` is missing or
     * empty. Any other failure of the get is raised.
     */
    private static String result(KubernetesClient client, FactoryJob factoryJob) {
        if (!finishedWithResult(factoryJob.getStatus().getOutcome())) {
            return null;
        }
        JobResult jobResult = client.resources(JobResult.class)
                .inNamespace(factoryJob.getMetadata().getNamespace())
                .withName(factoryJob.getMetadata().getName())
                .get();
        String text = jobResult == null || jobResult.getSpec() == null
                ? null
                : jobResult.getSpec().getResult();
        return text == null || text.isEmpty() ? null : text;
    }

    /** R17: an outcome that is a `finished` with a `result_sha256` present and not null, whatever its value (D21). */
    private static boolean finishedWithResult(ObjectNode outcome) {
        return outcome != null
                && outcome.path("state").isString()
                && "finished".equals(outcome.path("state").asString())
                && outcome.hasNonNull("result_sha256");
    }

    /** R17: when the condition `Reported` became true, if it is. */
    static Optional<Instant> reported(FactoryJob factoryJob) {
        return trueSince(factoryJob, REPORTED);
    }

    /** R17, R17a: when the FactoryJob's condition `type` became true, if it is. */
    static Optional<Instant> trueSince(FactoryJob factoryJob, String type) {
        if (factoryJob.getStatus() == null || factoryJob.getStatus().getConditions() == null) {
            return Optional.empty();
        }
        return factoryJob.getStatus().getConditions().stream()
                .filter(condition -> type.equals(condition.getType()) && "True".equals(condition.getStatus()))
                .findFirst()
                .map(condition -> Instant.parse(condition.getLastTransitionTime()));
    }

    // R17, R17a: the condition `type`, true from now, in place of any earlier one
    private void mark(FactoryJob factoryJob, String type, String message) {
        FactoryJobStatus status = factoryJob.getStatus();
        List<Condition> conditions = new ArrayList<>(Objects.requireNonNullElse(status.getConditions(), List.of()));
        conditions.removeIf(condition -> type.equals(condition.getType()));
        conditions.add(new ConditionBuilder()
                .withType(type)
                .withStatus("True")
                .withReason("Recorded")
                .withMessage(message)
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
     * R15b, D23: a FactoryJob deleted before its start, read afresh, is never started (R6) and ends `Deleted` at once,
     * without an exit code, a pause or a new pod. A Job kept for its log after a pre-start end (D8) goes with the
     * FactoryJob, by its owner reference.
     */
    private UpdateControl<FactoryJob> deletedBeforeItsStart(KubernetesClient client, FactoryJob cached) {
        FactoryJob factoryJob = client.resource(cached).get();
        if (factoryJob == null) {
            return UpdateControl.noUpdate();
        }
        // started or ended since the cache was read: reconciled again, from the cache then
        if (Launches.phase(factoryJob) != FactoryJobPhase.Pending) {
            return recheck(RECHECK);
        }
        if (factoryJob.getStatus() == null) {
            FactoryJobStatus status = new FactoryJobStatus();
            status.setRestarts(0);
            factoryJob.setStatus(status);
        }
        return ended(client, factoryJob, End.deleted(null, null), Optional.empty(), Optional.empty());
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

    // R8, R9, R10: the ConfigMap, then the JobResult (D24), then the Job, then Starting; under the launches' lock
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
        try {
            client.resource(workerJob.jobResult(factoryJob)).create();
        } catch (KubernetesClientException e) {
            // R8: a JobResult that exists already is used as it is, whatever it holds
            if (e.getCode() != HttpURLConnection.HTTP_CONFLICT) {
                refused(client, factoryJob, "the JobResult " + name, e);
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
        status.setOutcome(null);
        status.setRestarts(restarts);
        factoryJob.setStatus(status);
        FactoryJob written = write(client, factoryJob);
        event(client, written, NORMAL, "JobCreated", "created the Job " + jobName + ", restarts " + restarts);
    }

    /**
     * R10, D7: a 4xx answer other than 409 and 429 is a refusal, a pre-start end (ended) with `reason` `Refused` and as
     * `message` what was refused and why, under the launches' lock the start holds already; a FactoryJob without a
     * status gets one first, so that it counts from 0. Anything else is raised, and the reconcile is retried.
     */
    void refused(KubernetesClient client, FactoryJob factoryJob, String what, KubernetesClientException e) {
        int code = e.getCode();
        if (code < 400 || code >= 500 || code == 429) {
            throw e;
        }
        if (factoryJob.getStatus() == null) {
            FactoryJobStatus status = new FactoryJobStatus();
            status.setRestarts(0);
            factoryJob.setStatus(status);
        }
        String message = "the cluster refused to create " + what + ": " + code + " " + why(e);
        ended(client, factoryJob, End.preStart(REFUSED, message, null, null), Optional.empty(), Optional.empty());
    }

    // R10, R17, R28: the API server's message for an answer it refused, else the client's
    static String why(KubernetesClientException e) {
        return e.getStatus() != null && e.getStatus().getMessage() != null
                ? e.getStatus().getMessage()
                : e.getMessage();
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
     * R5, R11 to R17a, D7, D8, D22, D23: a Starting or Running FactoryJob, read afresh: its start, its Job's end, R12's
     * 5 minutes, R15a's Job gone, R15b's delete of its Job while the FactoryJob is being deleted, and the start report.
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
        // R15b: a FactoryJob being deleted is set aside from R12's own delete and R15a: its Job's delete is its own
        boolean deleting = factoryJob.isMarkedForDeletion();
        // R12's mark, which R9 clears for every new Job: its own delete, ended as R12 says unless the worker started
        boolean marked =
                !deleting && status.getPhase() == FactoryJobPhase.Starting && NOT_STARTED.equals(status.getReason());
        if (job.isEmpty()) {
            End end;
            if (deleting) {
                end = End.deleted(null, null);
            } else if (marked) {
                end = End.preStart(NOT_STARTED, status.getMessage(), null, null);
            } else {
                end = End.failed("JobGone", JOB_GONE_MESSAGE, null, null);
            }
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
                End end = classify(job.get(), status, fresh, freshContainer);
                // R15b: while the FactoryJob is being deleted, only an end with the worker's outcome is taken as R13 to
                // R15 say; any other, a pre-start end included, is Deleted
                if (deleting && (end.preStart() || end.outcome() == null)) {
                    end = End.deleted(end.exitCode(), end.outcome());
                }
                return ended(client, factoryJob, end, fresh, freshContainer);
            }
        }
        if (deleting) {
            // R15b: its Job deleted in the foreground; its end is taken once the Job shows one, or is gone
            if (job.get().getMetadata().getDeletionTimestamp() == null) {
                delete(client, job.get());
                log.info(
                        "{}: being deleted: its Job {} deleted in the foreground",
                        factoryJob.getMetadata().getName(),
                        jobName);
            }
        } else if (status.getPhase() == FactoryJobPhase.Starting) {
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
        reportStart(client, factoryJob, container);
        return deleting ? recheck(RECHECK) : UpdateControl.noUpdate();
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
     * R17a, D22: the start, reported once the worker container of a Running FactoryJob is ready, which the template's
     * readiness probe gives (k8s R4), and once only; never after the end, which each reconcile checks for first.
     */
    private void reportStart(KubernetesClient client, FactoryJob factoryJob, Optional<ContainerStatus> container) {
        FactoryJobStatus status = factoryJob.getStatus();
        if (status.getPhase() != FactoryJobPhase.Running
                || trueSince(factoryJob, START_REPORTED).isPresent()
                || !container.map(ContainerStatus::getReady).orElse(false)) {
            return;
        }
        String name = factoryJob.getMetadata().getName();
        Optional<String> failure = syncCall.report(name, status);
        if (failure.isPresent()) {
            String message = "the orchestrator didn't record the start: " + failure.get();
            event(client, factoryJob, WARNING, "StartReportFailed", message);
            // the reconcile fails, and JOSDK's retry (register) sends it again
            throw new IllegalStateException(name + ": " + message);
        }
        mark(factoryJob, START_REPORTED, "the orchestrator recorded the start");
        write(client, factoryJob);
        log.info("{}: {}: the orchestrator recorded the start", name, START_REPORTED);
    }

    /**
     * Decision 8: a Job has ended once its Complete or Failed condition is true; a Job being deleted without either,
     * once its worker container shows terminated (R15a, R15b).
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

    /**
     * R11 to R15, D21: what an end is, from the worker container's exit code, its terminated message, its start and
     * the Job's conditions. A message that is the worker's outcome is the end's outcome, and not its message (R5).
     */
    private End classify(Job job, FactoryJobStatus status, Optional<Pod> pod, Optional<ContainerStatus> container) {
        Optional<ContainerStateTerminated> terminated = container.flatMap(WorkerJob::terminated);
        Integer exitCode = terminated.map(ContainerStateTerminated::getExitCode).orElse(null);
        int code = exitCode == null ? -1 : exitCode;
        String text = terminated.map(ContainerStateTerminated::getMessage).orElse("");
        ObjectNode outcome = TerminationMessage.outcome(text).orElse(null);
        String message = outcome == null ? text : "";
        boolean started = status.getStartedAt() != null
                || container.flatMap(WorkerJob::startedAt).isPresent();
        String failed = condition(job, "Failed").map(JobCondition::getReason).orElse("");
        boolean complete = condition(job, "Complete").isPresent();
        if (code == 3) {
            return End.preStart("ConfigurationCheck", message, exitCode, outcome);
        }
        // R12: a Job that ended, its Failed condition set (or, being deleted, its container terminated, R15a),
        // without a start; a Complete Job's worker exited with 0
        if (!started && !complete) {
            return End.preStart(NOT_STARTED, workerJob.notStartedMessage(pod), exitCode, outcome);
        }
        if (code == 2) {
            return End.failed("InvalidJobFile", message, exitCode, outcome);
        }
        if ("DeadlineExceeded".equals(failed)) {
            return End.failed("DeadlineExceeded", message, exitCode, outcome);
        }
        if (code == 0 || (exitCode == null && complete)) {
            return new End(false, FactoryJobPhase.Succeeded, "Completed", message, exitCode, outcome);
        }
        // R15, D21: the liveness probe's kill, which its marker tells
        if (TerminationMessage.hung(text)) {
            return End.failed("Hung", "", exitCode, null);
        }
        String reason = terminated.map(ContainerStateTerminated::getReason).orElse("");
        // R15: a reason Kubernetes gives other than these goes first into the message
        String others = Stream.of(reason, failed)
                .filter(other -> other != null && !other.isEmpty() && !OWN_REASONS.contains(other))
                .collect(Collectors.joining(", "));
        return End.failed(
                "OOMKilled".equals(reason) ? "OOMKilled" : "Error", joined(others, message), exitCode, outcome);
    }

    private static String joined(String first, String then) {
        if (first == null || first.isEmpty()) {
            return then == null ? "" : then;
        }
        return then == null || then.isEmpty() ? first : first + ": " + then;
    }

    /**
     * R10 to R15b: an end written. A pre-start end, from R10 a refused start too, puts the FactoryJob back to Pending
     * with `restarts` one up, or fails it once `restarts` is 10 (R13), and pauses the launches (R7); the ended Job
     * stays for its log (D8). A FactoryJob back to Pending, or ended, is reconciled again (to start it, or to report
     * its end, R17), since its status write wakes nothing.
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
        status.setOutcome(end.outcome());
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
        // R10: a refused start made no pod, so it has its Refused event in place of Restarting
        boolean refusal = REFUSED.equals(end.reason());
        // operator R7: the end's status write is inside the launches' lock, with the pause, so that no start lands
        // between the end's write and the pause
        launches.locked(() -> {
            FactoryJob recorded = write(client, factoryJob);
            Instant until = launches.pause();
            if (refusal) {
                event(client, recorded, WARNING, REFUSED, end.message());
            }
            if (recorded.getStatus().getPhase() == FactoryJobPhase.Failed) {
                event(client, recorded, WARNING, "Failed", "TooManyRestarts after " + end.reason() + exit);
            } else if (!refusal) {
                event(
                        client,
                        recorded,
                        WARNING,
                        "Restarting",
                        end.reason() + exit + ": a new pod after the pause, restarts " + (restarts + 1));
            }
            paused(
                    client,
                    recorded,
                    until,
                    refusal ? end.message() : "the end " + end.reason() + " of " + jobName(recorded));
            return recorded;
        });
        return recheck(RECHECK);
    }

    private static String jobName(FactoryJob factoryJob) {
        return Objects.requireNonNullElse(factoryJob.getStatus().getJobName(), "");
    }

    // R12, R15b: a Job deleted in the foreground, one whose worker never started or one of a FactoryJob being deleted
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

    /** R16: an event on the FactoryJob (Events). */
    private void event(KubernetesClient client, FactoryJob factoryJob, String type, String reason, String message) {
        Events.write(client, clock.instant(), factoryJob, type, reason, message);
    }

    /**
     * An end (R10 to R15b): a pre-start one, a refused start's too (R10), gives a new start (R11, R12), any other is
     * the FactoryJob's; `outcome` is the worker's, when its terminated message is one (D21).
     */
    private record End(
            boolean preStart,
            FactoryJobPhase phase,
            String reason,
            String message,
            Integer exitCode,
            ObjectNode outcome) {
        static End preStart(String reason, String message, Integer exitCode, ObjectNode outcome) {
            return new End(true, FactoryJobPhase.Pending, reason, message, exitCode, outcome);
        }

        static End failed(String reason, String message, Integer exitCode, ObjectNode outcome) {
            return new End(false, FactoryJobPhase.Failed, reason, message, exitCode, outcome);
        }

        // R15b: the end of a FactoryJob deleted before it ended
        static End deleted(Integer exitCode, ObjectNode outcome) {
            return failed(DELETED, DELETED_MESSAGE, exitCode, outcome);
        }
    }
}
