package io.crichter.shibuiruntime.operator.reconciler;

import io.crichter.shibuiruntime.operator.resource.Playbook;
import io.crichter.shibuiruntime.operator.resource.PlaybookStatus;
import io.crichter.shibuiruntime.operator.sync.Files;
import io.crichter.shibuiruntime.operator.sync.PlaybookObserved;
import io.fabric8.kubernetes.api.model.Condition;
import io.fabric8.kubernetes.client.KubernetesClient;
import io.fabric8.kubernetes.client.utils.KubernetesSerialization;
import io.javaoperatorsdk.operator.Operator;
import io.javaoperatorsdk.operator.RegisteredController;
import io.javaoperatorsdk.operator.api.reconciler.Context;
import io.javaoperatorsdk.operator.api.reconciler.Reconciler;
import io.javaoperatorsdk.operator.api.reconciler.UpdateControl;
import java.time.Clock;
import java.time.Duration;
import java.util.ArrayList;
import java.util.List;
import java.util.Map;
import java.util.Objects;
import java.util.Optional;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;

/**
 * Reconciles a Playbook (operator D32 to D35, R32 to R36): holds it with its finalizer until the orchestrator has
 * answered the call that says it is deleted, sends its files to the orchestrator through the playbook call, and writes
 * the answer into its status, `version`, `observedGeneration` and the condition `Ready`. Each step runs to its end
 * before the next (R33), and nothing of an answer is written before a 200; a call that fails leaves the status as it
 * was and is retried. The operator sends the files as it finds them, without checking them (contracts R23), and never
 * writes the spec. The status is written from a fresh read with its resourceVersion, so a write on a stale read fails
 * (409) and the reconcile is retried.
 */
public class PlaybookReconciler implements Reconciler<Playbook> {
    /** D35: each Playbook is reconciled, so called for, at least this often. */
    static final Duration MAX_INTERVAL = Duration.ofMinutes(10);

    static final String READY = "Ready";
    static final String CHECKED = "Checked";
    static final String INVALID = "Invalid";
    static final String CALL_FAILED = "PlaybookCallFailed";
    private static final KubernetesSerialization SERIALIZATION = new KubernetesSerialization();
    private static final Logger log = LoggerFactory.getLogger(PlaybookReconciler.class);

    private final SyncCall syncCall;
    private final Clock clock;

    public PlaybookReconciler(SyncCall syncCall) {
        this(syncCall, Clock.systemUTC());
    }

    /** With a clock of its own, which only the tests give. */
    PlaybookReconciler(SyncCall syncCall, Clock clock) {
        this.syncCall = syncCall;
        this.clock = clock;
    }

    /**
     * Registers the reconciler with the operator as the run controller is registered (PlaybookRunReconciler.register):
     * its pod's namespace alone, the FactoryJob controller's retry (R33), called on every event, also while a Playbook
     * is being deleted, so that it manages its finalizer itself (R36), generation-aware, as JOSDK is by default, so
     * that a write of its status makes no reconcile (R33), and with its maximum reconciliation interval of 10 minutes
     * (D35).
     */
    public static RegisteredController<Playbook> register(Operator operator, PlaybookReconciler reconciler) {
        return register(operator, reconciler, MAX_INTERVAL);
    }

    /** With a maximum interval of its own, which only the tests give. */
    static RegisteredController<Playbook> register(
            Operator operator, PlaybookReconciler reconciler, Duration maxInterval) {
        return operator.register(
                reconciler,
                config -> config.watchingOnlyCurrentNamespace()
                        .withTriggerReconcilerOnAllEvents(true)
                        .withRetry(FactoryJobReconciler.retry())
                        .withReconciliationMaxInterval(maxInterval));
    }

    @Override
    public UpdateControl<Playbook> reconcile(Playbook cached, Context<Playbook> context) {
        KubernetesClient client = context.getClient();
        // gone, once its finalizer was removed (R36) or by a delete before the operator held it
        Playbook playbook = context.isPrimaryResourceDeleted()
                ? null
                : client.resource(cached).get();
        if (playbook == null) {
            return UpdateControl.noUpdate();
        }
        String name = playbook.getMetadata().getName();
        boolean deleted = playbook.isMarkedForDeletion();
        // R33's first step: a Playbook being deleted goes to R36, which calls only while it carries the finalizer
        if (!playbook.hasFinalizer(PlaybookRunReconciler.RECORD)) {
            if (deleted) {
                return UpdateControl.noUpdate();
            }
            playbook = finalizers(
                    client,
                    playbook,
                    PlaybookRunReconciler.plus(playbook.getMetadata().getFinalizers(), PlaybookRunReconciler.RECORD));
            log.info("{}: the finalizer {} added", name, PlaybookRunReconciler.RECORD);
        }
        // R35: the generation the answer is given for, read before the call
        Long generation = playbook.getMetadata().getGeneration();
        PlaybookReply reply;
        try {
            reply = syncCall.playbook(name, observed(playbook, deleted));
        } catch (SyncCall.Failed e) {
            String message = "the orchestrator didn't answer the playbook call: " + e.getMessage();
            Events.write(client, clock.instant(), playbook, Events.WARNING, CALL_FAILED, message);
            // the reconcile fails, and JOSDK's retry (register) calls again; the status stays as it was
            throw new IllegalStateException(name + ": " + message, e);
        }
        if (deleted) {
            // R36: any 200 to the call that says `deleted` ends the hold, and no status is written
            Playbook now = client.resource(playbook).get();
            if (now != null && now.hasFinalizer(PlaybookRunReconciler.RECORD)) {
                finalizers(
                        client,
                        now,
                        PlaybookRunReconciler.minus(now.getMetadata().getFinalizers(), PlaybookRunReconciler.RECORD));
                log.info(
                        "{}: the finalizer {} removed: the orchestrator answered its deletion",
                        name,
                        PlaybookRunReconciler.RECORD);
            }
            return UpdateControl.noUpdate();
        }
        written(client, playbook, generation, reply);
        return UpdateControl.noUpdate();
    }

    /** R33, R36: the Playbook's finalizers written by the run controller's JSON Patch, never its spec. */
    private static Playbook finalizers(KubernetesClient client, Playbook playbook, List<String> finalizers) {
        return PlaybookRunReconciler.metadata(client, Playbook.class, playbook, Map.of("finalizers", finalizers));
    }

    /** R34, contracts R23: the spec's `files` as the Playbook holds them, in their order, and `deleted`. */
    static PlaybookObserved observed(Playbook playbook, boolean deleted) {
        Files files = new Files();
        if (playbook.getSpec() != null && playbook.getSpec().getFiles() != null) {
            playbook.getSpec().getFiles().forEach(files::setAdditionalProperty);
        }
        PlaybookObserved observed = new PlaybookObserved();
        observed.setFiles(files);
        observed.setDeleted(deleted);
        return observed;
    }

    /** R35: the Playbook's condition `Ready`, when its status has one. */
    static Optional<Condition> ready(PlaybookStatus status) {
        return status == null
                ? Optional.empty()
                : Objects.requireNonNullElse(status.getConditions(), List.<Condition>of()).stream()
                        .filter(condition -> READY.equals(condition.getType()))
                        .findFirst();
    }

    /**
     * R35: the status from the answer, on a fresh read: `version` the answer's `playbook_version`, removed when it has
     * none; `observedGeneration` the generation read before the call; `Ready` True with `Checked` and an empty message,
     * or False with `Invalid` and the answer's message. An unchanged status isn't written again; an answer that changes
     * `version`, or `Ready`'s status or message, has its event, as has the first.
     */
    private void written(KubernetesClient client, Playbook read, Long generation, PlaybookReply reply) {
        Playbook playbook = client.resource(read).get();
        if (playbook == null) {
            return;
        }
        PlaybookStatus before = playbook.getStatus();
        PlaybookStatus status = before == null ? new PlaybookStatus() : SERIALIZATION.clone(before);
        status.setVersion(reply.playbookVersion());
        status.setObservedGeneration(generation);
        String message = reply.ready() ? "" : Objects.requireNonNullElse(reply.message(), "");
        List<Condition> conditions =
                new ArrayList<>(Objects.requireNonNullElse(status.getConditions(), List.<Condition>of()));
        PlaybookRunReconciler.condition(
                conditions,
                READY,
                reply.ready(),
                reply.ready() ? CHECKED : INVALID,
                message,
                generation,
                clock.instant());
        status.setConditions(conditions);
        if (before != null && SERIALIZATION.asJson(before).equals(SERIALIZATION.asJson(status))) {
            return;
        }
        playbook.setStatus(status);
        Playbook written = client.resource(playbook).updateStatus();
        Optional<Condition> was = ready(before);
        Condition now = ready(status).orElseThrow();
        boolean changed = before == null
                || !Objects.equals(before.getVersion(), status.getVersion())
                || was.isEmpty()
                || !Objects.equals(was.get().getStatus(), now.getStatus())
                || !Objects.equals(was.get().getMessage(), now.getMessage());
        if (!changed) {
            return;
        }
        if (reply.ready()) {
            Events.write(
                    client,
                    clock.instant(),
                    written,
                    Events.NORMAL,
                    CHECKED,
                    "the orchestrator checked the files: "
                            + (status.getVersion() == null ? "no version" : "version " + status.getVersion()));
        } else {
            Events.write(
                    client,
                    clock.instant(),
                    written,
                    Events.WARNING,
                    INVALID,
                    message.isEmpty() ? "the orchestrator gave no message" : message);
        }
    }
}
