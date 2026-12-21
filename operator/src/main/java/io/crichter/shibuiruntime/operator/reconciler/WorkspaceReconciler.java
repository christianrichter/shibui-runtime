package io.crichter.shibuiruntime.operator.reconciler;

import io.crichter.shibuiruntime.operator.resource.Workspace;
import io.crichter.shibuiruntime.operator.resource.WorkspaceStatus;
import io.crichter.shibuiruntime.operator.sync.Repos;
import io.crichter.shibuiruntime.operator.sync.WorkspaceObserved;
import io.crichter.shibuiruntime.operator.sync.WorkspaceRepo;
import io.crichter.shibuiruntime.operator.sync.WorkspaceSpec;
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
 * Reconciles a Workspace (operator D37, D38, R37 to R41) as PlaybookReconciler reconciles a Playbook: holds it with its
 * finalizer until the orchestrator has answered the call that says it is deleted, sends its spec to the orchestrator
 * through the workspace call, and writes the answer into its status, `version`, the counts `repos`, `contextRepos` and
 * `mcpServers`, `observedGeneration` and the condition `Ready`. Each step runs to its end before the next (R38), and
 * nothing of an answer is written before a 200; a call that fails leaves the status as it was and is retried. The
 * operator sends the spec as it finds it, without checking it (contracts R24), and never writes the spec. The status is
 * written from a fresh read with its resourceVersion, so a write on a stale read fails (409) and the reconcile is
 * retried.
 */
public class WorkspaceReconciler implements Reconciler<Workspace> {
    /** D38: each Workspace is reconciled, so called for, at least this often. */
    static final Duration MAX_INTERVAL = Duration.ofMinutes(10);

    static final String CALL_FAILED = "WorkspaceCallFailed";
    private static final KubernetesSerialization SERIALIZATION = new KubernetesSerialization();
    private static final Logger log = LoggerFactory.getLogger(WorkspaceReconciler.class);

    private final SyncCall syncCall;
    private final Clock clock;

    public WorkspaceReconciler(SyncCall syncCall) {
        this(syncCall, Clock.systemUTC());
    }

    /** With a clock of its own, which only the tests give. */
    WorkspaceReconciler(SyncCall syncCall, Clock clock) {
        this.syncCall = syncCall;
        this.clock = clock;
    }

    /**
     * Registers the reconciler with the operator as the Playbook controller is registered (PlaybookReconciler.register):
     * its pod's namespace alone, the FactoryJob controller's retry (R38), called on every event, also while a Workspace
     * is being deleted, so that it manages its finalizer itself (R41), generation-aware, as JOSDK is by default, so
     * that a write of its status makes no reconcile (R38), and with its maximum reconciliation interval of 10 minutes
     * (D38).
     */
    public static RegisteredController<Workspace> register(Operator operator, WorkspaceReconciler reconciler) {
        return register(operator, reconciler, MAX_INTERVAL);
    }

    /** With a maximum interval of its own, which only the tests give. */
    static RegisteredController<Workspace> register(
            Operator operator, WorkspaceReconciler reconciler, Duration maxInterval) {
        return operator.register(
                reconciler,
                config -> config.watchingOnlyCurrentNamespace()
                        .withTriggerReconcilerOnAllEvents(true)
                        .withRetry(FactoryJobReconciler.retry())
                        .withReconciliationMaxInterval(maxInterval));
    }

    @Override
    public UpdateControl<Workspace> reconcile(Workspace cached, Context<Workspace> context) {
        KubernetesClient client = context.getClient();
        // gone, once its finalizer was removed (R41) or by a delete before the operator held it
        Workspace workspace = context.isPrimaryResourceDeleted()
                ? null
                : client.resource(cached).get();
        if (workspace == null) {
            return UpdateControl.noUpdate();
        }
        String name = workspace.getMetadata().getName();
        boolean deleted = workspace.isMarkedForDeletion();
        // R38's first step: a Workspace being deleted goes to R41, which calls only while it carries the finalizer
        if (!workspace.hasFinalizer(PlaybookRunReconciler.RECORD)) {
            if (deleted) {
                return UpdateControl.noUpdate();
            }
            workspace = finalizers(
                    client,
                    workspace,
                    PlaybookRunReconciler.plus(workspace.getMetadata().getFinalizers(), PlaybookRunReconciler.RECORD));
            log.info("{}: the finalizer {} added", name, PlaybookRunReconciler.RECORD);
        }
        // R40: the generation the answer is given for, read before the call
        Long generation = workspace.getMetadata().getGeneration();
        WorkspaceReply reply;
        try {
            reply = syncCall.workspace(name, observed(workspace, deleted));
        } catch (SyncCall.Failed e) {
            String message = "the orchestrator didn't answer the workspace call: " + e.getMessage();
            Events.write(client, clock.instant(), workspace, Events.WARNING, CALL_FAILED, message);
            // the reconcile fails, and JOSDK's retry (register) calls again; the status stays as it was
            throw new IllegalStateException(name + ": " + message, e);
        }
        if (deleted) {
            // R41: any 200 to the call that says `deleted` ends the hold, and no status is written
            Workspace now = client.resource(workspace).get();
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
        written(client, workspace, generation, reply);
        return UpdateControl.noUpdate();
    }

    /** R38, R41: the Workspace's finalizers written by the run controller's JSON Patch, never its spec. */
    private static Workspace finalizers(KubernetesClient client, Workspace workspace, List<String> finalizers) {
        return PlaybookRunReconciler.metadata(client, Workspace.class, workspace, Map.of("finalizers", finalizers));
    }

    /**
     * R39, contracts R24: the spec as the Workspace holds it, each repo with its `url`, `context` and `mcpServers`,
     * `contextRepos`, each catalog entry the object the resource holds, unchanged, and `rules`; and `deleted`.
     */
    static WorkspaceObserved observed(Workspace workspace, boolean deleted) {
        // the resource's classes share their simple names with the generated ones, so its spec is read through `var`
        // and the lambda's inferred types, and only the generated classes are imported
        WorkspaceSpec spec = new WorkspaceSpec();
        Repos repos = new Repos();
        var given = workspace.getSpec();
        if (given != null) {
            if (given.getRepos() != null) {
                given.getRepos().forEach((target, repo) -> {
                    WorkspaceRepo entry = new WorkspaceRepo();
                    if (repo != null) {
                        entry.setUrl(repo.getUrl());
                        entry.setContext(repo.getContext());
                        entry.setMcpServers(repo.getMcpServers());
                    }
                    repos.setAdditionalProperty(target, entry);
                });
            }
            spec.setContextRepos(given.getContextRepos());
            spec.setMcpServers(given.getMcpServers());
            spec.setRules(given.getRules());
        }
        spec.setRepos(repos);
        WorkspaceObserved observed = new WorkspaceObserved();
        observed.setSpec(spec);
        observed.setDeleted(deleted);
        return observed;
    }

    /** R40: the Workspace's condition `Ready`, when its status has one. */
    static Optional<Condition> ready(WorkspaceStatus status) {
        return status == null
                ? Optional.empty()
                : Objects.requireNonNullElse(status.getConditions(), List.<Condition>of()).stream()
                        .filter(condition -> PlaybookReconciler.READY.equals(condition.getType()))
                        .findFirst();
    }

    /**
     * R40: the status from the answer, on a fresh read: `version` the answer's `workspace_version` and the three
     * counts the answer's, each removed when it has none; `observedGeneration` the generation read before the call;
     * `Ready` True with `Checked` and an empty message, or False with `Invalid` and the answer's message, its
     * `observedGeneration` that generation. An unchanged status isn't written again; an answer that changes `version`,
     * a count, or `Ready`'s status or message, has its event, as has the first.
     */
    private void written(KubernetesClient client, Workspace read, Long generation, WorkspaceReply reply) {
        Workspace workspace = client.resource(read).get();
        if (workspace == null) {
            return;
        }
        WorkspaceStatus before = workspace.getStatus();
        WorkspaceStatus status = before == null ? new WorkspaceStatus() : SERIALIZATION.clone(before);
        status.setVersion(reply.workspaceVersion());
        status.setRepos(reply.repos());
        status.setContextRepos(reply.contextRepos());
        status.setMcpServers(reply.mcpServers());
        status.setObservedGeneration(generation);
        String message = reply.ready() ? "" : Objects.requireNonNullElse(reply.message(), "");
        List<Condition> conditions =
                new ArrayList<>(Objects.requireNonNullElse(status.getConditions(), List.<Condition>of()));
        PlaybookRunReconciler.condition(
                conditions,
                PlaybookReconciler.READY,
                reply.ready(),
                reply.ready() ? PlaybookReconciler.CHECKED : PlaybookReconciler.INVALID,
                message,
                generation,
                clock.instant());
        status.setConditions(conditions);
        if (before != null && SERIALIZATION.asJson(before).equals(SERIALIZATION.asJson(status))) {
            return;
        }
        workspace.setStatus(status);
        Workspace written = client.resource(workspace).updateStatus();
        Optional<Condition> was = ready(before);
        Condition now = ready(status).orElseThrow();
        boolean changed = before == null
                || !Objects.equals(before.getVersion(), status.getVersion())
                || !Objects.equals(before.getRepos(), status.getRepos())
                || !Objects.equals(before.getContextRepos(), status.getContextRepos())
                || !Objects.equals(before.getMcpServers(), status.getMcpServers())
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
                    PlaybookReconciler.CHECKED,
                    "the orchestrator checked the workspace: "
                            + (status.getVersion() == null ? "no version" : "version " + status.getVersion()));
        } else {
            Events.write(
                    client,
                    clock.instant(),
                    written,
                    Events.WARNING,
                    PlaybookReconciler.INVALID,
                    message.isEmpty() ? "the orchestrator gave no message" : message);
        }
    }
}
