package io.crichter.shibuiruntime.operator.reconciler;

import io.crichter.shibuiruntime.operator.resource.FactoryJob;
import io.crichter.shibuiruntime.operator.resource.FactoryJobSpec;
import io.crichter.shibuiruntime.operator.resource.PlaybookRun;
import io.crichter.shibuiruntime.operator.resource.PlaybookRunSpec;
import io.crichter.shibuiruntime.operator.resource.PlaybookRunStatus;
import io.crichter.shibuiruntime.operator.resource.RunMessage;
import io.crichter.shibuiruntime.operator.resource.RunMessageStatus;
import io.crichter.shibuiruntime.operator.resource.RunMessageType;
import io.crichter.shibuiruntime.operator.sync.ObservedFactoryJob;
import io.crichter.shibuiruntime.operator.sync.ObservedMessage;
import io.crichter.shibuiruntime.operator.sync.RunObserved;
import io.crichter.shibuiruntime.operator.sync.RunSpec;
import io.fabric8.kubernetes.api.model.Condition;
import io.fabric8.kubernetes.api.model.ConditionBuilder;
import io.fabric8.kubernetes.api.model.HasMetadata;
import io.fabric8.kubernetes.api.model.ObjectMetaBuilder;
import io.fabric8.kubernetes.api.model.OwnerReference;
import io.fabric8.kubernetes.api.model.OwnerReferenceBuilder;
import io.fabric8.kubernetes.client.KubernetesClient;
import io.fabric8.kubernetes.client.KubernetesClientException;
import io.fabric8.kubernetes.client.dsl.FieldValidateable;
import io.fabric8.kubernetes.client.dsl.base.PatchContext;
import io.fabric8.kubernetes.client.dsl.base.PatchType;
import io.fabric8.kubernetes.client.utils.KubernetesSerialization;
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
import java.net.HttpURLConnection;
import java.time.Clock;
import java.time.Duration;
import java.time.Instant;
import java.time.temporal.ChronoUnit;
import java.util.ArrayList;
import java.util.Comparator;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Locale;
import java.util.Map;
import java.util.Objects;
import java.util.Optional;
import java.util.Set;
import java.util.TreeMap;
import java.util.concurrent.ConcurrentHashMap;
import java.util.stream.Collectors;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;
import tools.jackson.databind.JsonNode;
import tools.jackson.databind.node.ObjectNode;

/**
 * Reconciles a PlaybookRun (operator D26 to D30, D36, R23 to R31): holds it with its finalizer until its deletion is
 * recorded, gives its messages made without them their label and owner reference, deletes a cancelled or deleted run's
 * FactoryJobs at once, sends the run with its messages not yet answered and its FactoryJobs to the orchestrator through
 * the run call, creates the FactoryJobs the answer names, owned by the run and labelled with its name, and writes the
 * run's status, then from M12 its workspace label (D39, R42), then its messages'; it deletes a run 7 days after its end
 * (D36). Each step runs to its end before the next (R26), and nothing of an answer is made real before a 200. The
 * operator passes the run's and the messages' values on without checking them (contracts R22), and never writes their
 * spec. Statuses are written from a fresh read with its resourceVersion, so a write on a stale read fails (409) and the
 * reconcile is retried. Without an event, a run is reconciled again after 10 minutes, an ended or Refused run with
 * nothing to call for when its 7 days are over (R26, R27).
 */
public class PlaybookRunReconciler implements Reconciler<PlaybookRun> {
    /**
     * D30, R31: the finalizer that holds a run until the orchestrator has recorded its deletion; from M10 a Playbook's
     * too, until the orchestrator has answered the call that says it is deleted (D34, R36), and from M12 a Workspace's
     * (D38, R41).
     */
    static final String RECORD = "shibui-runtime.crichter.io/record";
    /** R24, R25, R28: a message's and a FactoryJob's label, its run's name. */
    static final String RUN_LABEL = "shibui-runtime.crichter.io/run";
    /** R42, D39: a run's label, its task's workspace's name, from the run call's answer. */
    static final String WORKSPACE_LABEL = "shibui-runtime.crichter.io/workspace";

    static final String API_VERSION = HasMetadata.getApiVersion(PlaybookRun.class);
    static final String KIND = HasMetadata.getKind(PlaybookRun.class);
    static final String PENDING = "Pending";
    static final String ACCEPTED = "Accepted";
    static final String REFUSED = "Refused";
    /** R26: an ended run, not called for unless it is being deleted or has a message without a verdict. */
    static final Set<String> ENDED = Set.of("Done", "Failed", "Cancelled");
    /** R27: each run is reconciled at least this often without an event. */
    static final Duration MAX_INTERVAL = Duration.ofMinutes(10);
    /** D36, R26: an ended or Refused run is deleted once its condition Ended has been true this long. */
    static final Duration LIFETIME = Duration.ofDays(7);

    static final String RECORDED = "Recorded";
    static final String DECIDING = "Deciding";
    /** D36, R29: true while the run's phase is Done, Failed, Cancelled or Refused. */
    static final String ENDED_CONDITION = "Ended";

    static final String CALL_FAILED = "RunCallFailed";
    private static final String MESSAGES = "runmessages";
    private static final String FACTORY_JOBS = "factoryjobs";
    private static final KubernetesSerialization SERIALIZATION = new KubernetesSerialization();
    private static final Logger log = LoggerFactory.getLogger(PlaybookRunReconciler.class);

    private final SyncCall syncCall;
    private final Clock clock;
    private final Duration lifetime;
    // R28: the creates the cluster refused, by run, each FactoryJob's name with the API server's message, held in
    // memory until a call carrying them has been answered 200, so a restarted operator creates them again
    private final Map<ResourceID, Map<String, String>> refused = new ConcurrentHashMap<>();

    public PlaybookRunReconciler(SyncCall syncCall) {
        this(syncCall, Clock.systemUTC(), LIFETIME);
    }

    /** With a clock and an ended run's lifetime of its own (D36, R26), which only the tests give. */
    PlaybookRunReconciler(SyncCall syncCall, Clock clock, Duration lifetime) {
        this.syncCall = syncCall;
        this.clock = clock;
        this.lifetime = lifetime;
    }

    /**
     * Registers the reconciler with the operator: its pod's namespace alone and the FactoryJob controller's retry (2
     * seconds, doubling up to a minute, without end), as that controller is registered (FactoryJobReconciler.register),
     * its maximum reconciliation interval of 10 minutes (R27), and called on every event, also while a run is being
     * deleted, so that it manages its finalizer itself (R31).
     */
    public static RegisteredController<PlaybookRun> register(Operator operator, PlaybookRunReconciler reconciler) {
        return register(operator, reconciler, MAX_INTERVAL);
    }

    /** With a maximum interval of its own, which only the tests give. */
    static RegisteredController<PlaybookRun> register(
            Operator operator, PlaybookRunReconciler reconciler, Duration maxInterval) {
        return operator.register(
                reconciler,
                config -> config.watchingOnlyCurrentNamespace()
                        .withTriggerReconcilerOnAllEvents(true)
                        .withRetry(FactoryJobReconciler.retry())
                        .withReconciliationMaxInterval(maxInterval));
    }

    /**
     * R25: the RunMessages, each mapped to the run its `spec.run` names, and the FactoryJobs, each mapped to the run
     * that owns it as its controller, so a new message and every change of a run's FactoryJob reconcile the run.
     */
    @Override
    public List<EventSource<?, PlaybookRun>> prepareEventSources(EventSourceContext<PlaybookRun> context) {
        return List.of(
                new InformerEventSource<>(InformerEventSourceConfiguration.from(RunMessage.class, PlaybookRun.class)
                        .withName(MESSAGES)
                        .withSecondaryToPrimaryMapper(message -> runName(message)
                                .map(run -> Set.of(new ResourceID(
                                        run, message.getMetadata().getNamespace())))
                                .orElse(Set.of()))
                        .build()),
                new InformerEventSource<>(InformerEventSourceConfiguration.from(FactoryJob.class, PlaybookRun.class)
                        .withName(FACTORY_JOBS)
                        .withSecondaryToPrimaryMapper(factoryJob -> owner(factoryJob)
                                .map(run -> Set.of(new ResourceID(
                                        run, factoryJob.getMetadata().getNamespace())))
                                .orElse(Set.of()))
                        .build()));
    }

    /** R24, R25: the run a message is to, its `spec.run`. */
    static Optional<String> runName(RunMessage message) {
        return Optional.ofNullable(message.getSpec()).map(spec -> spec.getRun());
    }

    /** R25, R28: the PlaybookRun that owns a resource as its controller, by its owner reference. */
    static Optional<String> owner(HasMetadata resource) {
        return Objects.requireNonNullElse(resource.getMetadata().getOwnerReferences(), List.<OwnerReference>of())
                .stream()
                .filter(reference -> Boolean.TRUE.equals(reference.getController())
                        && KIND.equals(reference.getKind())
                        && API_VERSION.equals(reference.getApiVersion()))
                .map(OwnerReference::getName)
                .findFirst();
    }

    @Override
    public UpdateControl<PlaybookRun> reconcile(PlaybookRun cached, Context<PlaybookRun> context) {
        ResourceID id = ResourceID.fromResource(cached);
        KubernetesClient client = context.getClient();
        // gone, once its finalizer was removed (R31) or by a delete before the operator held it
        PlaybookRun run = context.isPrimaryResourceDeleted()
                ? null
                : client.resource(cached).get();
        if (run == null) {
            refused.remove(id);
            return UpdateControl.noUpdate();
        }
        String name = run.getMetadata().getName();
        boolean deleted = run.isMarkedForDeletion();
        // R26's first step: a run being deleted goes to R31, once only while it carries the finalizer
        if (deleted && !run.hasFinalizer(RECORD)) {
            return UpdateControl.noUpdate();
        }
        if (!deleted && !run.hasFinalizer(RECORD)) {
            run = finalizers(client, run, plus(run.getMetadata().getFinalizers(), RECORD));
            log.info("{}: the finalizer {} added", name, RECORD);
        }
        // R23: Pending at the first reconcile, after the finalizer and before the first call
        if (!deleted && phase(run) == null) {
            run = pending(client, run);
        }
        // R25: its messages, those whose `spec.run` is its name, and its FactoryJobs, those it owns as their
        // controller, from the informers' caches through the index the mappers build (prepareEventSources), which only
        // the lookup by class alone uses
        List<RunMessage> messages =
                context.getSecondaryResourcesAsStream(RunMessage.class).toList();
        adopt(client, run, messages);
        List<FactoryJob> factoryJobs = context.getSecondaryResourcesAsStream(FactoryJob.class)
                .sorted(Comparator.comparing(
                        factoryJob -> factoryJob.getMetadata().getName()))
                .toList();
        // R30, R31: a cancel that isn't Refused, or the run's delete, deletes its FactoryJobs before the call, also
        // when the orchestrator doesn't answer, and stops their creates
        boolean cancelled = messages.stream().anyMatch(PlaybookRunReconciler::openCancel);
        if (deleted || cancelled) {
            delete(client, name, factoryJobs, deleted ? "the run is being deleted" : "the run has a cancel");
        }
        List<RunMessage> open = messages.stream()
                .filter(message -> !hasVerdict(message))
                .sorted(Comparator.comparing((RunMessage message) ->
                                Instant.parse(message.getMetadata().getCreationTimestamp()))
                        .thenComparing(message -> message.getMetadata().getName()))
                .toList();
        if (!deleted) {
            // R26, R29: a Refused run is never called; its messages without a phase take its refusal
            if (REFUSED.equals(phase(run))) {
                refuse(client, open, run.getStatus().getMessage());
                return afterTheEnd(client, run);
            }
            // R26: nothing is left for the orchestrator to record
            if (ENDED.contains(phase(run)) && open.isEmpty()) {
                return afterTheEnd(client, run);
            }
        }
        Map<String, String> held = Map.copyOf(refused.getOrDefault(id, Map.of()));
        RunReply reply;
        try {
            reply = syncCall.run(name, observed(run, deleted, open, factoryJobs, held));
        } catch (SyncCall.Failed e) {
            String message = "the orchestrator didn't answer the run call: " + e.getMessage();
            Events.write(client, clock.instant(), run, Events.WARNING, CALL_FAILED, message);
            // the reconcile fails, and JOSDK's retry (register) calls again; no status changes
            throw new IllegalStateException(name + ": " + message, e);
        }
        // R28: a refused create is dropped once a call carrying it has been answered 200
        drop(id, held.keySet());
        if (!deleted && !cancelled) {
            create(client, run, id, reply.creates(), factoryJobs);
        }
        // R29: the run's status, then (M12, R42) its workspace label, then its messages'
        PlaybookRun current = written(client, run, reply);
        if (!deleted && current != null && reply.workspace() != null) {
            workspace(client, current, reply.workspace());
        }
        if (reply.refused() != null) {
            refuse(client, open, reply.refused());
        } else {
            verdicts(client, open, reply.verdicts());
        }
        // R31: the finalizer removed once an answer to a call saying `deleted` says `recorded` or carries `refused`;
        // until then the run is called again as any other
        if (deleted && (reply.recorded() || reply.refused() != null)) {
            PlaybookRun now = client.resource(run).get();
            if (now != null && now.hasFinalizer(RECORD)) {
                finalizers(client, now, minus(now.getMetadata().getFinalizers(), RECORD));
                log.info("{}: the finalizer {} removed: the orchestrator recorded the deletion", name, RECORD);
            }
            return UpdateControl.noUpdate();
        }
        // D28, R26: again after 2 seconds while a decision is due or a refused create waits for the next call
        if (reply.deciding() || refused.containsKey(id)) {
            return UpdateControl.<PlaybookRun>noUpdate().rescheduleAfter(FactoryJobReconciler.RECHECK);
        }
        return UpdateControl.noUpdate();
    }

    /**
     * D36, R26: an ended or Refused run that isn't being deleted and has no message without a verdict. Found without
     * the condition Ended true, it gets it, with this reconcile's time (R29); once Ended has been true for its lifetime
     * it is deleted, the delete naming the resourceVersion read, so that a run changed since stays, and its deletion
     * goes on as R31 says; until then it is reconciled again when its lifetime is over, or at its next event.
     */
    private UpdateControl<PlaybookRun> afterTheEnd(KubernetesClient client, PlaybookRun read) {
        PlaybookRun run = read;
        if (endedSince(run).isEmpty()) {
            List<Condition> conditions =
                    new ArrayList<>(Objects.requireNonNullElse(run.getStatus().getConditions(), List.<Condition>of()));
            ended(conditions, phase(run), run.getMetadata().getGeneration());
            run.getStatus().setConditions(conditions);
            run = client.resource(run).updateStatus();
        }
        Instant since = endedSince(run).orElseThrow();
        Duration left = Duration.between(clock.instant(), since.plus(lifetime));
        if (left.isPositive()) {
            return UpdateControl.<PlaybookRun>noUpdate().rescheduleAfter(left);
        }
        client.resource(run)
                .lockResourceVersion(run.getMetadata().getResourceVersion())
                .delete();
        log.info("{}: deleted: {} since {}", run.getMetadata().getName(), ENDED_CONDITION, since);
        return UpdateControl.noUpdate();
    }

    /** D36, R29: a run's phase that is an end, Done, Failed, Cancelled or Refused. */
    private static boolean isEnd(String phase) {
        return phase != null && (ENDED.contains(phase) || REFUSED.equals(phase));
    }

    /** D36, R29: when the run's condition Ended became true, if it is. */
    static Optional<Instant> endedSince(PlaybookRun run) {
        if (run.getStatus() == null || run.getStatus().getConditions() == null) {
            return Optional.empty();
        }
        return run.getStatus().getConditions().stream()
                .filter(condition ->
                        ENDED_CONDITION.equals(condition.getType()) && "True".equals(condition.getStatus()))
                .findFirst()
                .map(condition -> Instant.parse(condition.getLastTransitionTime()));
    }

    /** D36, R29: the condition Ended set in `conditions` from `phase`, as `condition` sets one. */
    private void ended(List<Condition> conditions, String phase, Long generation) {
        boolean ended = isEnd(phase);
        condition(
                conditions,
                ENDED_CONDITION,
                ended,
                ended ? ENDED_CONDITION : "NotEnded",
                ended ? "the run has ended" : "the run hasn't ended",
                generation,
                clock.instant());
    }

    static String phase(PlaybookRun run) {
        return run.getStatus() == null ? null : run.getStatus().getPhase();
    }

    static String phase(RunMessage message) {
        return message.getStatus() == null ? null : message.getStatus().getPhase();
    }

    /** R27, R29: a message whose status is `Accepted` or `Refused` has its verdict, which never changes. */
    static boolean hasVerdict(RunMessage message) {
        return ACCEPTED.equals(phase(message)) || REFUSED.equals(phase(message));
    }

    /** R30, R17: a `cancel` that isn't `Refused`, one without a phase included. */
    static boolean openCancel(RunMessage message) {
        return message.getSpec() != null
                && message.getSpec().getType() == RunMessageType.cancel
                && !REFUSED.equals(phase(message));
    }

    static List<String> plus(List<String> finalizers, String finalizer) {
        List<String> all = new ArrayList<>(Objects.requireNonNullElse(finalizers, List.of()));
        all.add(finalizer);
        return all;
    }

    static List<String> minus(List<String> finalizers, String finalizer) {
        List<String> all = new ArrayList<>(Objects.requireNonNullElse(finalizers, List.of()));
        all.remove(finalizer);
        return all;
    }

    /** D30: the run's finalizers written by a patch of its metadata (metadata). */
    private static PlaybookRun finalizers(KubernetesClient client, PlaybookRun run, List<String> finalizers) {
        return metadata(client, PlaybookRun.class, run, Map.of("finalizers", finalizers));
    }

    /**
     * R25, D30: fields of a run's or a message's metadata, from M10 a Playbook's finalizers (R33, R36), from M12 a
     * Workspace's (R38, R41) and a run's workspace label (R42), written by a JSON Patch on the resourceVersion read,
     * each replaced whole, so the spec is never sent (D27's rule, operator Stops) and a write on a stale read fails
     * (409).
     */
    static <R extends HasMetadata> R metadata(
            KubernetesClient client, Class<R> type, HasMetadata read, Map<String, Object> fields) {
        List<Map<String, Object>> operations = new ArrayList<>();
        operations.add(Map.of(
                "op",
                "replace",
                "path",
                "/metadata/resourceVersion",
                "value",
                read.getMetadata().getResourceVersion()));
        new TreeMap<>(fields)
                .forEach((field, value) ->
                        operations.add(Map.of("op", "add", "path", "/metadata/" + field, "value", value)));
        return client.resources(type)
                .inNamespace(read.getMetadata().getNamespace())
                .withName(read.getMetadata().getName())
                .patch(PatchContext.of(PatchType.JSON), SERIALIZATION.asJson(operations));
    }

    // R23, R29: a new run is Pending, with its event
    private PlaybookRun pending(KubernetesClient client, PlaybookRun run) {
        PlaybookRunStatus status = Objects.requireNonNullElseGet(run.getStatus(), PlaybookRunStatus::new);
        status.setPhase(PENDING);
        status.setObservedGeneration(run.getMetadata().getGeneration());
        run.setStatus(status);
        PlaybookRun written = client.resource(run).updateStatus();
        Events.write(
                client,
                clock.instant(),
                written,
                Events.NORMAL,
                PENDING,
                "waits for the orchestrator to record the run");
        return written;
    }

    /** R28: an owner reference to the run, `controller` true, without `blockOwnerDeletion` (k8s R2). */
    static OwnerReference ownerReference(PlaybookRun run) {
        return new OwnerReferenceBuilder()
                .withApiVersion(API_VERSION)
                .withKind(KIND)
                .withName(run.getMetadata().getName())
                .withUid(run.getMetadata().getUid())
                .withController(true)
                .build();
    }

    /**
     * R25: a message without the label or without an owner reference to its run, one made with `kubectl`, gets both by
     * a patch of its metadata on the resourceVersion the cache holds, its other labels and references kept; a refused
     * patch fails the reconcile.
     */
    private static void adopt(KubernetesClient client, PlaybookRun run, List<RunMessage> messages) {
        String name = run.getMetadata().getName();
        for (RunMessage message : messages) {
            List<OwnerReference> references = new ArrayList<>(
                    Objects.requireNonNullElse(message.getMetadata().getOwnerReferences(), List.of()));
            boolean owned = references.stream()
                    .anyMatch(reference -> Objects.equals(run.getMetadata().getUid(), reference.getUid()));
            Map<String, String> labels =
                    Objects.requireNonNullElse(message.getMetadata().getLabels(), Map.of());
            if (owned && name.equals(labels.get(RUN_LABEL))) {
                continue;
            }
            if (!owned) {
                references.add(ownerReference(run));
            }
            Map<String, String> labelled = new LinkedHashMap<>(labels);
            labelled.put(RUN_LABEL, name);
            metadata(client, RunMessage.class, message, Map.of("labels", labelled, "ownerReferences", references));
            log.info(
                    "{}: the message {} given its label and owner reference",
                    name,
                    message.getMetadata().getName());
        }
    }

    // R30, R31: each FactoryJob of the run that isn't being deleted, deleted; each ends and is reported as R15b says
    private static void delete(KubernetesClient client, String run, List<FactoryJob> factoryJobs, String why) {
        for (FactoryJob factoryJob : factoryJobs) {
            if (factoryJob.isMarkedForDeletion()) {
                continue;
            }
            client.resources(FactoryJob.class)
                    .inNamespace(factoryJob.getMetadata().getNamespace())
                    .withName(factoryJob.getMetadata().getName())
                    .delete();
            log.info(
                    "{}: the FactoryJob {} deleted: {}",
                    run,
                    factoryJob.getMetadata().getName(),
                    why);
        }
    }

    /**
     * R27, contracts R22: the run's uid and spec as the resource holds them, `deleted`, its messages without a verdict
     * in the order given, each with its creation time, its FactoryJobs with their phases, then the refused creates.
     */
    static RunObserved observed(
            PlaybookRun run,
            boolean deleted,
            List<RunMessage> messages,
            List<FactoryJob> factoryJobs,
            Map<String, String> refused) {
        PlaybookRunSpec given = run.getSpec();
        RunSpec spec = new RunSpec();
        spec.setPlaybook(given.getPlaybook());
        spec.setRepo(given.getRepo());
        spec.setRef(given.getRef());
        spec.setPrompt(given.getPrompt());
        spec.setTemplate(given.getTemplate());
        spec.setLinearIssue(given.getLinearIssue());
        spec.setSource(given.getSource());
        spec.setFiles(given.getFiles());
        RunObserved observed = new RunObserved();
        observed.setUid(run.getMetadata().getUid());
        observed.setSpec(spec);
        observed.setDeleted(deleted);
        observed.setMessages(
                messages.stream().map(PlaybookRunReconciler::observed).toList());
        List<ObservedFactoryJob> listed = new ArrayList<>();
        for (FactoryJob factoryJob : factoryJobs) {
            ObservedFactoryJob entry = new ObservedFactoryJob();
            entry.setName(factoryJob.getMetadata().getName());
            if (factoryJob.getStatus() != null && factoryJob.getStatus().getPhase() != null) {
                entry.setPhase(factoryJob.getStatus().getPhase().name());
            }
            listed.add(entry);
        }
        new TreeMap<>(refused).forEach((name, message) -> {
            ObservedFactoryJob entry = new ObservedFactoryJob();
            entry.setName(name);
            entry.setRefused(message);
            listed.add(entry);
        });
        observed.setFactoryJobs(listed);
        return observed;
    }

    private static ObservedMessage observed(RunMessage message) {
        ObservedMessage observed = new ObservedMessage();
        observed.setName(message.getMetadata().getName());
        observed.setCreatedAt(message.getMetadata().getCreationTimestamp());
        if (message.getSpec() != null) {
            observed.setType(
                    message.getSpec().getType() == null
                            ? null
                            : message.getSpec().getType().name());
            observed.setText(message.getSpec().getText());
            observed.setApproved(message.getSpec().getApproved());
            observed.setFiles(message.getSpec().getFiles());
            observed.setSource(message.getSpec().getSource());
        }
        return observed;
    }

    /**
     * R28: each FactoryJob the answer names that the run doesn't own yet, created with `fieldValidation=Strict`.
     * "Already exists" counts as created; a 400 or 422 is held for the next call; any other failure fails the
     * reconcile.
     */
    private void create(
            KubernetesClient client,
            PlaybookRun run,
            ResourceID id,
            List<RunReply.ToCreate> creates,
            List<FactoryJob> factoryJobs) {
        Set<String> owned = factoryJobs.stream()
                .map(factoryJob -> factoryJob.getMetadata().getName())
                .collect(Collectors.toSet());
        String name = run.getMetadata().getName();
        for (RunReply.ToCreate create : creates) {
            if (owned.contains(create.name())) {
                continue;
            }
            try {
                client.resource(factoryJob(run, create))
                        .fieldValidation(FieldValidateable.Validation.STRICT)
                        .create();
                log.info("{}: the FactoryJob {} created", name, create.name());
            } catch (KubernetesClientException e) {
                if (e.getCode() == HttpURLConnection.HTTP_CONFLICT) {
                    log.info("{}: the FactoryJob {} exists already", name, create.name());
                } else if (e.getCode() == HttpURLConnection.HTTP_BAD_REQUEST || e.getCode() == 422) {
                    String why = FactoryJobReconciler.why(e);
                    hold(id, create.name(), why);
                    log.warn(
                            "{}: the cluster refused to create the FactoryJob {}: {} {}; sent with the next call",
                            name,
                            create.name(),
                            e.getCode(),
                            why);
                } else {
                    throw e;
                }
            }
        }
    }

    /**
     * R28: the name; `spec.job` the answer's `job` as the JSON tree it came as, and beside it its `task_id`, `job_id`,
     * `attempt`, `repo` and `pool`; the report's finalizer (R17b); the owner reference to the run; the label with the
     * run's name.
     */
    static FactoryJob factoryJob(PlaybookRun run, RunReply.ToCreate create) {
        ObjectNode job = create.job();
        FactoryJobSpec spec = new FactoryJobSpec();
        spec.setJob(job);
        spec.setTaskId(text(job, "task_id"));
        spec.setJobId(text(job, "job_id"));
        spec.setAttempt(job.path("attempt").isInt() ? job.path("attempt").asInt() : null);
        spec.setRepo(text(job, "repo"));
        spec.setPool(text(job, "pool"));
        FactoryJob factoryJob = new FactoryJob();
        factoryJob.setMetadata(new ObjectMetaBuilder()
                .withName(create.name())
                .withNamespace(run.getMetadata().getNamespace())
                .withFinalizers(FactoryJobReconciler.FINALIZER)
                .withOwnerReferences(ownerReference(run))
                .withLabels(Map.of(RUN_LABEL, run.getMetadata().getName()))
                .build());
        factoryJob.setSpec(spec);
        return factoryJob;
    }

    private static String text(ObjectNode job, String field) {
        JsonNode value = job.path(field);
        return value.isString() ? value.asString() : null;
    }

    private void hold(ResourceID id, String name, String message) {
        refused.merge(id, Map.of(name, message), (held, added) -> {
            Map<String, String> all = new LinkedHashMap<>(held);
            all.putAll(added);
            return Map.copyOf(all);
        });
    }

    private void drop(ResourceID id, Set<String> names) {
        refused.computeIfPresent(id, (key, held) -> {
            Map<String, String> left = new LinkedHashMap<>(held);
            left.keySet().removeAll(names);
            return left.isEmpty() ? null : Map.copyOf(left);
        });
    }

    /**
     * R29: the run's status from the answer, on a fresh read: its phase from `state` (`running` gives `Running`), or
     * `Refused` with the answer's `refused`; `playbookPhase`, `question` and `costUsd`; `Recorded` once an answer says
     * `recorded`; `Deciding` as `deciding` says; `Ended` from the phase (D36). An unchanged status isn't written again;
     * a changed phase has its event. Returns the run the status write returned, or the fresh read when nothing was
     * written, whose resourceVersion R42's label patch names; null when the run is gone.
     */
    private PlaybookRun written(KubernetesClient client, PlaybookRun read, RunReply reply) {
        PlaybookRun run = client.resource(read).get();
        if (run == null) {
            return null;
        }
        PlaybookRunStatus before = Objects.requireNonNullElseGet(run.getStatus(), PlaybookRunStatus::new);
        PlaybookRunStatus status = SERIALIZATION.clone(before);
        if (reply.refused() != null) {
            status.setPhase(REFUSED);
            status.setReason(REFUSED);
            status.setMessage(reply.refused());
        } else if (reply.state() != null) {
            status.setPhase(reply.state().substring(0, 1).toUpperCase(Locale.ROOT)
                    + reply.state().substring(1));
        }
        status.setPlaybookPhase(reply.phase());
        status.setQuestion(reply.question());
        status.setCostUsd(reply.costUsd());
        Long generation = run.getMetadata().getGeneration();
        List<Condition> conditions =
                new ArrayList<>(Objects.requireNonNullElse(before.getConditions(), List.<Condition>of()));
        if (reply.recorded()) {
            condition(
                    conditions,
                    RECORDED,
                    true,
                    RECORDED,
                    "the orchestrator recorded the run",
                    generation,
                    clock.instant());
        }
        condition(
                conditions,
                DECIDING,
                reply.deciding(),
                reply.deciding() ? "DecisionDue" : "NoDecisionDue",
                reply.deciding() ? "the orchestrator has a decision due" : "no decision due",
                generation,
                clock.instant());
        ended(conditions, status.getPhase(), generation);
        status.setConditions(conditions);
        status.setObservedGeneration(generation);
        if (SERIALIZATION.asJson(before).equals(SERIALIZATION.asJson(status))) {
            return run;
        }
        run.setStatus(status);
        PlaybookRun written = client.resource(run).updateStatus();
        String phase = status.getPhase();
        if (!Objects.equals(before.getPhase(), phase)) {
            if (REFUSED.equals(phase)) {
                Events.write(client, clock.instant(), written, Events.WARNING, REFUSED, status.getMessage());
            } else {
                Events.write(
                        client,
                        clock.instant(),
                        written,
                        "Failed".equals(phase) ? Events.WARNING : Events.NORMAL,
                        phase,
                        "the task is " + reply.state());
            }
        }
        return written;
    }

    /**
     * R42, D39: the run's label `shibui-runtime.crichter.io/workspace` set to the answer's `workspace`, any string as it
     * comes, when the run has no such label or one with another value, by a patch of its metadata (metadata) on the
     * resourceVersion of `current`, the run R29's status write returned or its fresh read found, its other labels kept.
     * The label is never removed; a patch that fails fails the reconcile, which is retried.
     */
    private static void workspace(KubernetesClient client, PlaybookRun current, String workspace) {
        Map<String, String> labels =
                Objects.requireNonNullElse(current.getMetadata().getLabels(), Map.of());
        if (workspace.equals(labels.get(WORKSPACE_LABEL))) {
            return;
        }
        Map<String, String> labelled = new LinkedHashMap<>(labels);
        labelled.put(WORKSPACE_LABEL, workspace);
        metadata(client, PlaybookRun.class, current, Map.of("labels", labelled));
        log.info("{}: the label {} set to {}", current.getMetadata().getName(), WORKSPACE_LABEL, workspace);
    }

    /**
     * The condition `type` set to `value` in `conditions`, in its place; its `lastTransitionTime` is `now` for a new
     * condition and changes, to `now`, only when its status does (R29; from M10 a Playbook's `Ready`, R35, and from M12
     * a Workspace's, R40; a FactoryJob's `Reported` and `StartReported`, R17, R17a).
     */
    static void condition(
            List<Condition> conditions,
            String type,
            boolean value,
            String reason,
            String message,
            Long generation,
            Instant now) {
        String status = value ? "True" : "False";
        int at = -1;
        for (int i = 0; i < conditions.size(); i++) {
            if (type.equals(conditions.get(i).getType())) {
                at = i;
            }
        }
        String since = at >= 0 && status.equals(conditions.get(at).getStatus())
                ? conditions.get(at).getLastTransitionTime()
                : now.truncatedTo(ChronoUnit.SECONDS).toString();
        Condition condition = new ConditionBuilder()
                .withType(type)
                .withStatus(status)
                .withReason(reason)
                .withMessage(message)
                .withLastTransitionTime(since)
                .withObservedGeneration(generation)
                .build();
        if (at >= 0) {
            conditions.set(at, condition);
        } else {
            conditions.add(condition);
        }
    }

    // R29: each message the call brought and the answer names gets its verdict
    private void verdicts(KubernetesClient client, List<RunMessage> brought, List<RunReply.Verdict> verdicts) {
        Map<String, RunMessage> byName = new LinkedHashMap<>();
        brought.forEach(message -> byName.put(message.getMetadata().getName(), message));
        for (RunReply.Verdict verdict : verdicts) {
            RunMessage message = byName.get(verdict.name());
            if (message != null) {
                verdict(client, message, verdict.accepted() ? ACCEPTED : REFUSED, verdict.reason());
            }
        }
    }

    // R26, R29: for a refused run, each of its messages without a verdict becomes Refused with the run's refusal
    private void refuse(KubernetesClient client, List<RunMessage> messages, String reason) {
        for (RunMessage message : messages) {
            verdict(client, message, REFUSED, reason);
        }
    }

    /**
     * R29: a message's verdict, written on a fresh read only while it has no phase, so a message keeps its first one; a
     * refused message has its event.
     */
    private void verdict(KubernetesClient client, RunMessage cached, String phase, String reason) {
        RunMessage message = client.resource(cached).get();
        if (message == null || phase(message) != null) {
            return;
        }
        RunMessageStatus status = new RunMessageStatus();
        status.setPhase(phase);
        status.setReason(reason);
        message.setStatus(status);
        RunMessage written = client.resource(message).updateStatus();
        String name = message.getMetadata().getName();
        if (REFUSED.equals(phase)) {
            Events.write(
                    client,
                    clock.instant(),
                    written,
                    Events.WARNING,
                    REFUSED,
                    Objects.requireNonNullElse(reason, "refused by the orchestrator"));
        } else {
            log.info("{}: {} by the orchestrator", name, phase);
        }
    }
}
