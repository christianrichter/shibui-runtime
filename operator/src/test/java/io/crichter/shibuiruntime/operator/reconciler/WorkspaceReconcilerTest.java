package io.crichter.shibuiruntime.operator.reconciler;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertFalse;
import static org.junit.jupiter.api.Assertions.assertNotEquals;
import static org.junit.jupiter.api.Assertions.assertNotNull;
import static org.junit.jupiter.api.Assertions.assertNull;
import static org.junit.jupiter.api.Assertions.assertTrue;

import io.crichter.shibuiruntime.operator.reconciler.StubOrchestrator.Answer;
import io.crichter.shibuiruntime.operator.resource.Workspace;
import io.fabric8.kubernetes.api.model.Condition;
import io.fabric8.kubernetes.api.model.Event;
import io.fabric8.kubernetes.client.utils.KubernetesSerialization;
import io.javaoperatorsdk.operator.processing.retry.RetryExecution;
import java.time.Duration;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.List;
import java.util.Optional;
import java.util.concurrent.CopyOnWriteArrayList;
import java.util.concurrent.atomic.AtomicBoolean;
import org.junit.jupiter.api.Test;
import tools.jackson.databind.JsonNode;

/**
 * Operator A9: the workspace controller (R37 to R41, D37, D38), the workspace call's server stubbed, offline: a
 * Workspace's finalizer, the call and when it is made, its status from the answer and its events, a failed call, and a
 * deleted Workspace.
 */
class WorkspaceReconcilerTest {
    private static final KubernetesSerialization SERIALIZATION = new KubernetesSerialization();
    private static final String NAME = "example";
    private static final String V1 = "1".repeat(64);
    private static final String V2 = "2".repeat(64);
    private static final Duration QUIET = Duration.ofSeconds(3);

    /**
     * A workspace's spec with two targets, one with `context` and one with `mcpServers`, a context repo, a catalog
     * entry with fields of its own (nested, a list, a float, a bool, a null) and rules, which the operator passes on
     * unchanged.
     */
    static String spec(String rules) {
        return """
                {"repos": {"web-app": {"url": "https://github.com/example-org/web-app.git",
                                       "context": ["shared-lib", "style-guide"]},
                           "shared-lib": {"url": "https://gitlab.com/example-org/shared-lib.git",
                                          "mcpServers": ["docs-search"]}},
                 "contextRepos": {"style-guide": {"url": "https://github.com/example-org/style-guide.git"}},
                 "mcpServers": {"docs-search": {"type": "stdio", "command": "npx", "args": ["-y", "x"],
                                                "env": {"TOKEN": "${DOCS_TOKEN}"}, "timeout": 2.5, "enabled": true,
                                                "note": null, "nested": {"deeper": [1, {"x": "y"}]}}},
                 "rules": "%s"}
                """.formatted(rules);
    }

    private static final String SPEC = spec("- **Run the checks.**\\n");

    static JsonNode json(String text) {
        return SERIALIZATION.unmarshal(text, JsonNode.class);
    }

    private static String text(Object value) {
        return value == null ? "null" : value instanceof String string ? "\"" + string + "\"" : value.toString();
    }

    /** A `WorkspaceAnswer`, its fields null where given null (contracts R24). */
    static Answer answer(boolean ready, String version, Integer repos, Integer context, Integer mcp, String message) {
        return Answer.of(
                200, """
                {"version": 1, "ready": %s, "workspace_version": %s, "message": %s, "repos": %s, "context_repos": %s,
                 "mcp_servers": %s}
                """.formatted(ready, text(version), text(message), text(repos), text(context), text(mcp)));
    }

    static Answer ready(String version) {
        return answer(true, version, 2, 1, 1, null);
    }

    static Answer invalid(String version, String message) {
        return version == null
                ? answer(false, null, null, null, null, message)
                : answer(false, version, 2, 1, 1, message);
    }

    /** The workspace calls of the Workspace `name`, in order. */
    static List<StubOrchestrator.Request> calls(MockCluster cluster, String name) {
        return cluster.orchestrator.workspaceCalls().stream()
                .filter(request -> request.path().equals("/workspaces/" + name + "/sync"))
                .toList();
    }

    static List<StubOrchestrator.Request> awaitCalls(MockCluster cluster, String name, int count) {
        return MockCluster.await(
                count + " calls of " + name, MockCluster.WAIT, () -> calls(cluster, name), c -> c.size() >= count);
    }

    static Optional<Condition> readyOf(Workspace workspace) {
        return WorkspaceReconciler.ready(workspace.getStatus());
    }

    /** The Workspace once its status holds `generation` as its `observedGeneration` and `Ready` is `status`. */
    static Workspace awaitAnswered(MockCluster cluster, String name, long generation, String status) {
        return cluster.awaitWorkspace(
                name,
                "Ready " + status + " for generation " + generation,
                workspace -> workspace != null
                        && workspace.getStatus() != null
                        && Long.valueOf(generation).equals(workspace.getStatus().getObservedGeneration())
                        && readyOf(workspace)
                                .map(Condition::getStatus)
                                .filter(status::equals)
                                .isPresent());
    }

    /** The events on the Workspace `name` with `reason`, in no order. */
    static List<Event> events(MockCluster cluster, String name, String reason) {
        return cluster.eventsOn(name).stream()
                .filter(event -> reason.equals(event.getReason()))
                .toList();
    }

    /** The status writes the API server took for the Workspace `name`. */
    static long statusWrites(MockCluster cluster, String name) {
        String path = MockCluster.WORKSPACES + "/" + name + "/status";
        return cluster.received("PUT").stream().filter(path::equals).count()
                + cluster.received("PATCH").stream().filter(path::equals).count();
    }

    /** The counts of the status, `repos`, `contextRepos` and `mcpServers`, nulls included. */
    static List<Integer> counts(Workspace workspace) {
        List<Integer> counts = new ArrayList<>();
        counts.add(workspace.getStatus().getRepos());
        counts.add(workspace.getStatus().getContextRepos());
        counts.add(workspace.getStatus().getMcpServers());
        return counts;
    }

    static void sleep(Duration duration) {
        try {
            Thread.sleep(duration);
        } catch (InterruptedException e) {
            Thread.currentThread().interrupt();
            throw new IllegalStateException(e);
        }
    }

    /**
     * R38, R39, D38: a new Workspace gets its finalizer before its first call, which carries the spec as the Workspace
     * holds it and `deleted` false with the one token; while the calls are answered 404 (the orchestrator before M12's
     * second step), it has no status, each failure a Warning event, and is called again.
     */
    @Test
    void aNewWorkspaceGetsItsFinalizerBeforeItsFirstCallAndNoStatusUnanswered() {
        try (MockCluster cluster = MockCluster.started(4)) {
            List<Boolean> held = new CopyOnWriteArrayList<>();
            cluster.orchestrator.workspaces(request -> {
                held.add(cluster.readWorkspace(NAME).hasFinalizer(PlaybookRunReconciler.RECORD));
                return StubOrchestrator.NOT_FOUND;
            });
            Workspace created = cluster.createWorkspace(NAME, SPEC);
            assertEquals(1L, created.getMetadata().getGeneration());
            List<StubOrchestrator.Request> calls = awaitCalls(cluster, NAME, 2);
            MockCluster.await(
                    "two failed calls' events",
                    MockCluster.WAIT,
                    () -> events(cluster, NAME, WorkspaceReconciler.CALL_FAILED),
                    seen -> seen.size() >= 2);
            assertFalse(held.contains(false), held.toString());
            StubOrchestrator.Request first = calls.getFirst();
            assertEquals("POST", first.method());
            assertEquals("Bearer " + StubOrchestrator.TOKEN, first.authorization());
            assertEquals(
                    json("{\"version\": 1, \"spec\": %s, \"deleted\": false}".formatted(SPEC)), json(first.body()));
            List<String> names = new ArrayList<>();
            json(first.body()).path("spec").path("repos").propertyNames().forEach(names::add);
            assertEquals(List.of("web-app", "shared-lib"), names);
            Event failed =
                    events(cluster, NAME, WorkspaceReconciler.CALL_FAILED).getFirst();
            assertEquals("Warning", failed.getType());
            assertEquals(
                    "the orchestrator didn't answer the workspace call: 404: {\"detail\": \"Not Found\"}",
                    failed.getMessage());
            Workspace unanswered = cluster.readWorkspace(NAME);
            assertNull(unanswered.getStatus());
            assertEquals(json(SPEC), json(SERIALIZATION.asJson(unanswered.getSpec())));
            assertEquals(0, statusWrites(cluster, NAME));
        }
    }

    /**
     * R40: an answer with `ready` true writes `Ready` `True` with `Checked` and an empty message, also when the answer
     * carries a message, its `observedGeneration` the generation, `version` the answer's `workspace_version`, the three
     * counts and `observedGeneration`, with a Normal event naming the version.
     */
    @Test
    void aReadyAnswerWritesCheckedTheVersionTheCountsAndTheGeneration() {
        try (MockCluster cluster = MockCluster.started(4)) {
            cluster.orchestrator.workspaces(request -> answer(true, V1, 2, 1, 3, "a message of a ready answer"));
            cluster.createWorkspace(NAME, SPEC);
            Workspace answered = awaitAnswered(cluster, NAME, 1, "True");
            assertEquals(V1, answered.getStatus().getVersion());
            assertEquals(List.of(2, 1, 3), counts(answered));
            assertEquals(
                    answered.getMetadata().getGeneration(), answered.getStatus().getObservedGeneration());
            Condition ready = readyOf(answered).orElseThrow();
            assertEquals(
                    List.of("True", PlaybookReconciler.CHECKED, ""),
                    List.of(ready.getStatus(), ready.getReason(), ready.getMessage()));
            assertEquals(1L, ready.getObservedGeneration());
            assertNotNull(ready.getLastTransitionTime());
            Event checked = MockCluster.await(
                            "the Checked event",
                            MockCluster.WAIT,
                            () -> events(cluster, NAME, PlaybookReconciler.CHECKED),
                            seen -> !seen.isEmpty())
                    .getFirst();
            assertEquals("Normal", checked.getType());
            assertEquals("the orchestrator checked the workspace: version " + V1, checked.getMessage());
        }
    }

    /**
     * R40: an answer with `ready` false writes `Ready` `False` with `Invalid` and its message, keeps `version` and the
     * counts while the answer has them and removes them when it has none; `lastTransitionTime` changes only with
     * `Ready`'s status; a change of the message alone and a change of the version and the counts alone each have a
     * Warning event naming the message.
     */
    @Test
    void aNotReadyAnswerWritesInvalidAndKeepsOrRemovesTheVersionAndTheCounts() {
        try (MockCluster cluster = MockCluster.started(4)) {
            List<Answer> answers = new CopyOnWriteArrayList<>(List.of(
                    ready(V1),
                    invalid(V1, "web-app: broken"),
                    invalid(V1, "web-app: still broken"),
                    invalid(null, "web-app: still broken")));
            cluster.orchestrator.workspaces(request -> answers.size() > 1 ? answers.removeFirst() : answers.getFirst());
            cluster.createWorkspace(NAME, SPEC);
            String checkedAt = readyOf(awaitAnswered(cluster, NAME, 1, "True"))
                    .orElseThrow()
                    .getLastTransitionTime();

            cluster.clock.advance(Duration.ofMinutes(1));
            cluster.changeWorkspace(NAME, spec("broken"));
            Workspace broken = awaitAnswered(cluster, NAME, 2, "False");
            Condition invalid = readyOf(broken).orElseThrow();
            assertEquals(
                    List.of(PlaybookReconciler.INVALID, "web-app: broken"),
                    List.of(invalid.getReason(), invalid.getMessage()));
            assertEquals(V1, broken.getStatus().getVersion());
            assertEquals(List.of(2, 1, 1), counts(broken));
            String invalidAt = invalid.getLastTransitionTime();
            assertNotEquals(checkedAt, invalidAt);

            // the message alone changes, the version and the counts stay
            cluster.clock.advance(Duration.ofMinutes(1));
            cluster.changeWorkspace(NAME, spec("still broken"));
            Workspace still = awaitAnswered(cluster, NAME, 3, "False");
            Condition stillInvalid = readyOf(still).orElseThrow();
            assertEquals("web-app: still broken", stillInvalid.getMessage());
            assertEquals(invalidAt, stillInvalid.getLastTransitionTime());
            assertEquals(V1, still.getStatus().getVersion());
            MockCluster.await(
                    "the event of the message's change",
                    MockCluster.WAIT,
                    () -> events(cluster, NAME, PlaybookReconciler.INVALID),
                    seen -> seen.size() >= 2);

            // the version and the counts alone change: the answer has none
            cluster.changeWorkspace(NAME, spec("broken again"));
            Workspace unversioned = awaitAnswered(cluster, NAME, 4, "False");
            assertNull(unversioned.getStatus().getVersion());
            assertEquals(Arrays.asList(null, null, null), counts(unversioned));
            assertEquals(invalidAt, readyOf(unversioned).orElseThrow().getLastTransitionTime());

            List<Event> warnings = MockCluster.await(
                    "three Invalid events",
                    MockCluster.WAIT,
                    () -> events(cluster, NAME, PlaybookReconciler.INVALID),
                    seen -> seen.size() >= 3);
            assertEquals(
                    List.of(
                            "Warning web-app: broken",
                            "Warning web-app: still broken",
                            "Warning web-app: still broken"),
                    warnings.stream()
                            .map(event -> event.getType() + " " + event.getMessage())
                            .sorted()
                            .toList());
            assertEquals(1, events(cluster, NAME, PlaybookReconciler.CHECKED).size());
        }
    }

    /** R40: an answer that changes only one of the three counts, under the same version, has its event, for each. */
    @Test
    void anAnswerThatChangesOnlyACountHasAnEvent() {
        try (MockCluster cluster = MockCluster.started(4)) {
            List<Answer> answers = new CopyOnWriteArrayList<>(List.of(
                    answer(true, V1, 2, 1, 1, null),
                    answer(true, V1, 3, 1, 1, null),
                    answer(true, V1, 3, 2, 1, null),
                    answer(true, V1, 3, 2, 2, null)));
            cluster.orchestrator.workspaces(request -> answers.size() > 1 ? answers.removeFirst() : answers.getFirst());
            cluster.createWorkspace(NAME, SPEC);
            awaitAnswered(cluster, NAME, 1, "True");
            List<List<Integer>> changed = List.of(List.of(3, 1, 1), List.of(3, 2, 1), List.of(3, 2, 2));
            for (int i = 0; i < changed.size(); i++) {
                int events = i + 2;
                cluster.changeWorkspace(NAME, spec("change " + events));
                Workspace counted = awaitAnswered(cluster, NAME, events, "True");
                assertEquals(changed.get(i), counts(counted));
                assertEquals(V1, counted.getStatus().getVersion());
                MockCluster.await(
                        events + " Checked events",
                        MockCluster.WAIT,
                        () -> events(cluster, NAME, PlaybookReconciler.CHECKED),
                        seen -> seen.size() >= events);
            }
        }
    }

    /**
     * R39, D38: a call answered 503, then with a 200 whose fields have other types than a `WorkspaceAnswer`'s, leaves
     * the status as it was, each with its Warning event, and is retried until an answer comes.
     */
    @Test
    void aFailedCallLeavesTheStatusAndIsRetried() {
        try (MockCluster cluster = MockCluster.started(4)) {
            List<Answer> answers = new CopyOnWriteArrayList<>(List.of(
                    ready(V1),
                    Answer.of(503, "{\"detail\": \"database unavailable\"}"),
                    Answer.of(200, "{\"version\": 1, \"ready\": true, \"repos\": \"2\"}"),
                    ready(V2)));
            cluster.orchestrator.workspaces(request -> answers.size() > 1 ? answers.removeFirst() : answers.getFirst());
            cluster.createWorkspace(NAME, SPEC);
            Workspace answered = awaitAnswered(cluster, NAME, 1, "True");

            cluster.changeWorkspace(NAME, spec("Another rule."));
            List<Event> failures = MockCluster.await(
                    "two failed calls' events",
                    MockCluster.WAIT,
                    () -> events(cluster, NAME, WorkspaceReconciler.CALL_FAILED),
                    seen -> seen.size() >= 2);
            // read before the next try, which JOSDK's retry (FactoryJobReconciler.retry) makes seconds after the
            // second failure
            Workspace waiting = cluster.readWorkspace(NAME);
            assertEquals(SERIALIZATION.asJson(answered.getStatus()), SERIALIZATION.asJson(waiting.getStatus()));
            assertEquals(
                    List.of(
                            "the orchestrator didn't answer the workspace call: 200 with an answer that isn't a"
                                    + " WorkspaceAnswer: {\"version\": 1, \"ready\": true, \"repos\": \"2\"}",
                            "the orchestrator didn't answer the workspace call: 503: {\"detail\": \"database"
                                    + " unavailable\"}"),
                    failures.stream().map(Event::getMessage).sorted().toList());
            assertTrue(failures.stream().allMatch(event -> "Warning".equals(event.getType())));

            Workspace retried = awaitAnswered(cluster, NAME, 2, "True");
            assertEquals(V2, retried.getStatus().getVersion());
            List<StubOrchestrator.Request> calls = calls(cluster, NAME);
            assertEquals(4, calls.size());
            long apart = Duration.between(calls.get(1).at(), calls.get(2).at()).toMillis();
            assertTrue(apart >= 1_500, apart + " ms");
        }
    }

    /**
     * R38, D37: a write of the status makes no call, and neither does the finalizer's; a change of the spec makes a new
     * call with the new spec, whose answer has `observedGeneration` the new generation. The operator writes the
     * Workspace only through its status and its finalizers' patch, never with a PUT of the whole Workspace.
     */
    @Test
    void aSpecChangeMakesANewCallAndAStatusWriteNone() {
        try (MockCluster cluster = MockCluster.started(4)) {
            cluster.orchestrator.workspaces(request -> ready(V1));
            cluster.createWorkspace(NAME, SPEC);
            awaitAnswered(cluster, NAME, 1, "True");
            sleep(QUIET);
            assertEquals(1, calls(cluster, NAME).size());
            assertEquals(1, statusWrites(cluster, NAME));
            assertFalse(cluster.received("PUT").contains(MockCluster.WORKSPACES + "/" + NAME));
            assertEquals(1L, cluster.readWorkspace(NAME).getMetadata().getGeneration());

            String changed = spec("A new rule.");
            Workspace updated = cluster.changeWorkspace(NAME, changed);
            assertEquals(2L, updated.getMetadata().getGeneration());
            StubOrchestrator.Request second = awaitCalls(cluster, NAME, 2).get(1);
            assertEquals(json(changed), json(second.body()).path("spec"));
            Workspace answered = awaitAnswered(cluster, NAME, 2, "True");
            assertEquals(2L, readyOf(answered).orElseThrow().getObservedGeneration());
            sleep(QUIET);
            assertEquals(2, calls(cluster, NAME).size());
            // an answer that changes neither the version, the counts nor Ready: no event but the first
            assertEquals(1, events(cluster, NAME, PlaybookReconciler.CHECKED).size());
        }
    }

    /**
     * R40: `observedGeneration`, the status's and `Ready`'s, is the generation read before the call, also
     * when the spec changes while the call waits for its answer. Every call after the first is answered 404, a failed
     * call (R39), so no later 200 rewrites the status.
     */
    @Test
    void theStatusNamesTheGenerationReadBeforeTheCall() {
        try (MockCluster cluster = MockCluster.started(4)) {
            String changed = spec("Changed during the call.");
            AtomicBoolean first = new AtomicBoolean(true);
            cluster.orchestrator.workspaces(request -> {
                if (!first.compareAndSet(true, false)) {
                    return StubOrchestrator.NOT_FOUND;
                }
                cluster.changeWorkspace(NAME, changed);
                return ready(V1);
            });
            cluster.createWorkspace(NAME, SPEC);
            List<StubOrchestrator.Request> calls = awaitCalls(cluster, NAME, 2);
            assertEquals(json(SPEC), json(calls.get(0).body()).path("spec"));
            assertEquals(json(changed), json(calls.get(1).body()).path("spec"));
            Workspace answered = cluster.awaitWorkspace(
                    NAME, "with a status", workspace -> workspace != null && workspace.getStatus() != null);
            assertEquals(2L, answered.getMetadata().getGeneration());
            assertEquals(1L, answered.getStatus().getObservedGeneration());
            assertEquals(1L, readyOf(answered).orElseThrow().getObservedGeneration());
            assertEquals(V1, answered.getStatus().getVersion());
        }
    }

    /**
     * D38: a Workspace without a change is called for again once its maximum interval has passed (here 2 seconds), and
     * an answer that changes nothing writes nothing: no status write, no new `lastTransitionTime`, no event.
     */
    @Test
    void withoutAChangeItIsCalledAgainAfterItsMaximumInterval() {
        try (MockCluster cluster = MockCluster.stopped(4)) {
            cluster.workspaceInterval(Duration.ofSeconds(2));
            cluster.start();
            cluster.orchestrator.workspaces(request -> ready(V1));
            cluster.createWorkspace(NAME, SPEC);
            Workspace answered = awaitAnswered(cluster, NAME, 1, "True");
            List<StubOrchestrator.Request> calls = awaitCalls(cluster, NAME, 3);
            assertEquals(
                    1,
                    calls.stream()
                            .map(StubOrchestrator.Request::body)
                            .distinct()
                            .count());
            Workspace again = cluster.readWorkspace(NAME);
            assertEquals(
                    answered.getMetadata().getResourceVersion(),
                    again.getMetadata().getResourceVersion());
            assertEquals(
                    readyOf(answered).orElseThrow().getLastTransitionTime(),
                    readyOf(again).orElseThrow().getLastTransitionTime());
            assertEquals(1, statusWrites(cluster, NAME));
            assertEquals(1, events(cluster, NAME, PlaybookReconciler.CHECKED).size());
        }
    }

    /**
     * D38, R38: the production registration: a maximum interval of 10 minutes, the FactoryJob controller's retry and
     * namespace, every event, generation-aware, so that a write of the status makes no reconcile.
     */
    @Test
    void itIsRegisteredAsTheSpecSays() {
        assertEquals(Duration.ofMinutes(10), WorkspaceReconciler.MAX_INTERVAL);
        try (MockCluster cluster = MockCluster.started(4)) {
            RetryExecution workspaces =
                    cluster.workspaceConfiguration().getRetry().initExecution();
            RetryExecution jobs = cluster.configuration().getRetry().initExecution();
            for (int i = 0; i < 20; i++) {
                assertEquals(jobs.nextDelay(), workspaces.nextDelay());
            }
            assertEquals(
                    Optional.of(WorkspaceReconciler.MAX_INTERVAL),
                    cluster.workspaceConfiguration().maxReconciliationInterval());
            assertEquals(
                    cluster.configuration().getEffectiveNamespaces(),
                    cluster.workspaceConfiguration().getEffectiveNamespaces());
            assertTrue(cluster.workspaceConfiguration().triggerReconcilerOnAllEvents());
            assertTrue(cluster.workspaceConfiguration().isGenerationAware());
        }
    }

    /**
     * R41, D38: a deleted Workspace is called for with `deleted` true and its spec, keeps its finalizer and its status
     * through a failed call, gets no status write, and goes once a call is answered 200, whatever its `ready` says.
     */
    @Test
    void aDeletedWorkspaceIsCalledWithDeletedUntilAnswered() {
        try (MockCluster cluster = MockCluster.started(4)) {
            List<Answer> deletes = new CopyOnWriteArrayList<>(
                    List.of(Answer.of(503, "{\"detail\": \"database unavailable\"}"), invalid(null, "")));
            cluster.orchestrator.workspaces(
                    request -> json(request.body()).path("deleted").asBoolean()
                            ? (deletes.size() > 1 ? deletes.removeFirst() : deletes.getFirst())
                            : ready(V1));
            cluster.createWorkspace(NAME, SPEC);
            Workspace answered = awaitAnswered(cluster, NAME, 1, "True");
            long writes = statusWrites(cluster, NAME);

            cluster.deleteWorkspace(NAME);
            MockCluster.await(
                    "the failed delete's event",
                    MockCluster.WAIT,
                    () -> events(cluster, NAME, WorkspaceReconciler.CALL_FAILED),
                    seen -> !seen.isEmpty());
            Workspace held = cluster.readWorkspace(NAME);
            assertTrue(held.isMarkedForDeletion());
            assertTrue(held.hasFinalizer(PlaybookRunReconciler.RECORD));
            assertEquals(SERIALIZATION.asJson(answered.getStatus()), SERIALIZATION.asJson(held.getStatus()));

            cluster.awaitWorkspace(NAME, "gone", workspace -> workspace == null);
            List<JsonNode> deleted = calls(cluster, NAME).stream()
                    .map(call -> json(call.body()))
                    .filter(body -> body.path("deleted").asBoolean())
                    .toList();
            assertEquals(2, deleted.size());
            for (JsonNode body : deleted) {
                assertEquals(json(SPEC), body.path("spec"));
            }
            assertEquals(writes, statusWrites(cluster, NAME));
        }
    }

    /** R41: a Workspace deleted without the finalizer, here one held by a finalizer of another's, gets no call. */
    @Test
    void aWorkspaceDeletedWithoutTheFinalizerGetsNoCall() {
        try (MockCluster cluster = MockCluster.stopped(4)) {
            Workspace workspace = MockCluster.workspace(NAME, SPEC);
            workspace.addFinalizer("test.shibui-runtime.crichter.io/hold");
            cluster.client.resource(workspace).create();
            cluster.deleteWorkspace(NAME);
            cluster.start();
            sleep(QUIET);
            assertEquals(List.of(), calls(cluster, NAME));
            Workspace held = cluster.readWorkspace(NAME);
            assertTrue(held.isMarkedForDeletion());
            assertFalse(held.hasFinalizer(PlaybookRunReconciler.RECORD));
            assertNull(held.getStatus());
        }
    }
}
