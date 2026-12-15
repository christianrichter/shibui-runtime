package io.crichter.shibuiruntime.operator.reconciler;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertFalse;
import static org.junit.jupiter.api.Assertions.assertNotEquals;
import static org.junit.jupiter.api.Assertions.assertNotNull;
import static org.junit.jupiter.api.Assertions.assertNull;
import static org.junit.jupiter.api.Assertions.assertTrue;

import io.crichter.shibuiruntime.operator.reconciler.StubOrchestrator.Answer;
import io.crichter.shibuiruntime.operator.resource.Playbook;
import io.fabric8.kubernetes.api.model.Condition;
import io.fabric8.kubernetes.api.model.Event;
import io.fabric8.kubernetes.client.utils.KubernetesSerialization;
import io.javaoperatorsdk.operator.processing.retry.RetryExecution;
import java.time.Duration;
import java.util.ArrayList;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.Optional;
import java.util.concurrent.CopyOnWriteArrayList;
import java.util.concurrent.atomic.AtomicBoolean;
import org.junit.jupiter.api.Test;
import tools.jackson.databind.JsonNode;

/**
 * Operator A8: the playbook controller (R32 to R36, D32 to D35), the playbook call's server stubbed, offline: a
 * Playbook's finalizer, the call and when it is made, its status from the answer and its events, a failed call, and a
 * deleted Playbook.
 */
class PlaybookReconcilerTest {
    private static final KubernetesSerialization SERIALIZATION = new KubernetesSerialization();
    private static final String NAME = "summarize";
    private static final String V1 = "1".repeat(64);
    private static final String V2 = "2".repeat(64);
    private static final Duration QUIET = Duration.ofSeconds(3);

    /** A playbook's folder as its files, with a dot file and an empty text, which the operator passes on unchanged. */
    private static final Map<String, String> FILES = files("The prose.\n");

    private static Map<String, String> files(String prose) {
        Map<String, String> files = new LinkedHashMap<>();
        files.put("playbook.md", "---\nphases: [run]\n---\n" + prose);
        files.put("job.md", "Do it.\n");
        files.put("job.schema.json", "{\"type\": \"object\"}\n");
        files.put(".hidden", "");
        return files;
    }

    static JsonNode json(String text) {
        return SERIALIZATION.unmarshal(text, JsonNode.class);
    }

    static Answer ready(String version) {
        return Answer.of(200, "{\"version\": 1, \"ready\": true, \"playbook_version\": \"%s\"}".formatted(version));
    }

    static Answer invalid(String version, String message) {
        return Answer.of(
                200,
                "{\"version\": 1, \"ready\": false, \"playbook_version\": %s, \"message\": \"%s\"}"
                        .formatted(version == null ? "null" : "\"" + version + "\"", message));
    }

    /** The playbook calls of the Playbook `name`, in order. */
    static List<StubOrchestrator.Request> calls(MockCluster cluster, String name) {
        return cluster.orchestrator.playbookCalls().stream()
                .filter(request -> request.path().equals("/playbooks/" + name + "/sync"))
                .toList();
    }

    static List<StubOrchestrator.Request> awaitCalls(MockCluster cluster, String name, int count) {
        return MockCluster.await(
                count + " calls of " + name, MockCluster.WAIT, () -> calls(cluster, name), c -> c.size() >= count);
    }

    static Optional<Condition> readyOf(Playbook playbook) {
        return PlaybookReconciler.ready(playbook.getStatus());
    }

    /** The Playbook once its status holds `generation` as its `observedGeneration` and `Ready` is `status`. */
    static Playbook awaitAnswered(MockCluster cluster, String name, long generation, String status) {
        return cluster.awaitPlaybook(
                name,
                "Ready " + status + " for generation " + generation,
                playbook -> playbook != null
                        && playbook.getStatus() != null
                        && Long.valueOf(generation).equals(playbook.getStatus().getObservedGeneration())
                        && readyOf(playbook)
                                .map(Condition::getStatus)
                                .filter(status::equals)
                                .isPresent());
    }

    /** The events on the Playbook `name` with `reason`, in no order. */
    static List<Event> events(MockCluster cluster, String name, String reason) {
        return cluster.eventsOn(name).stream()
                .filter(event -> reason.equals(event.getReason()))
                .toList();
    }

    /** The status writes the API server took for the Playbook `name`. */
    static long statusWrites(MockCluster cluster, String name) {
        String path = MockCluster.PLAYBOOKS + "/" + name + "/status";
        return cluster.received("PUT").stream().filter(path::equals).count()
                + cluster.received("PATCH").stream().filter(path::equals).count();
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
     * R33, R34, D34: a new Playbook gets its finalizer before its first call, which carries the spec's `files`
     * unchanged and `deleted` false with the one token; while the calls are answered 404 (the orchestrator before
     * M10's second step), it has no status, each failure an event, and is called again.
     */
    @Test
    void aNewPlaybookGetsItsFinalizerBeforeItsFirstCallAndNoStatusUnanswered() {
        try (MockCluster cluster = MockCluster.started(4)) {
            List<Boolean> held = new CopyOnWriteArrayList<>();
            cluster.orchestrator.playbooks(request -> {
                held.add(cluster.readPlaybook(NAME).hasFinalizer(PlaybookRunReconciler.RECORD));
                return StubOrchestrator.NOT_FOUND;
            });
            Playbook created = cluster.createPlaybook(NAME, FILES);
            assertEquals(1L, created.getMetadata().getGeneration());
            List<StubOrchestrator.Request> calls = awaitCalls(cluster, NAME, 2);
            MockCluster.await(
                    "two failed calls' events",
                    MockCluster.WAIT,
                    () -> events(cluster, NAME, PlaybookReconciler.CALL_FAILED),
                    seen -> seen.size() >= 2);
            assertFalse(held.contains(false), held.toString());
            StubOrchestrator.Request first = calls.getFirst();
            assertEquals("POST", first.method());
            assertEquals("Bearer " + StubOrchestrator.TOKEN, first.authorization());
            assertEquals(
                    json("{\"version\": 1, \"files\": %s, \"deleted\": false}".formatted(SERIALIZATION.asJson(FILES))),
                    json(first.body()));
            List<String> names = new ArrayList<>();
            json(first.body()).path("files").propertyNames().forEach(names::add);
            assertEquals(List.copyOf(FILES.keySet()), names);
            Event failed = events(cluster, NAME, PlaybookReconciler.CALL_FAILED).getFirst();
            assertEquals("Warning", failed.getType());
            assertEquals(
                    "the orchestrator didn't answer the playbook call: 404: {\"detail\": \"Not Found\"}",
                    failed.getMessage());
            Playbook unanswered = cluster.readPlaybook(NAME);
            assertNull(unanswered.getStatus());
            assertEquals(FILES, unanswered.getSpec().getFiles());
            assertEquals(0, statusWrites(cluster, NAME));
        }
    }

    /**
     * R35: an answer with `ready` true writes `Ready` `True` with `Checked` and an empty message, `version` the
     * answer's `playbook_version` and `observedGeneration` the generation, with a Normal event naming the version.
     */
    @Test
    void aReadyAnswerWritesCheckedTheVersionAndTheGeneration() {
        try (MockCluster cluster = MockCluster.started(4)) {
            cluster.orchestrator.playbooks(request -> ready(V1));
            cluster.createPlaybook(NAME, FILES);
            Playbook answered = awaitAnswered(cluster, NAME, 1, "True");
            assertEquals(V1, answered.getStatus().getVersion());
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
            assertEquals("the orchestrator checked the files: version " + V1, checked.getMessage());
        }
    }

    /**
     * R35: an answer with `ready` false writes `Ready` `False` with `Invalid` and its message, keeps `version` while
     * the answer has one and removes it when it has none; `lastTransitionTime` changes only with `Ready`'s status; a
     * change of the message alone, under the same version, and a change of the version alone each have a Warning event
     * naming the message.
     */
    @Test
    void aNotReadyAnswerWritesInvalidAndKeepsOrRemovesTheVersion() {
        try (MockCluster cluster = MockCluster.started(4)) {
            List<Answer> answers = new CopyOnWriteArrayList<>(List.of(
                    ready(V1),
                    invalid(V1, "job.md: broken"),
                    invalid(V1, "job.md: still broken"),
                    invalid(null, "job.md: still broken")));
            cluster.orchestrator.playbooks(request -> answers.size() > 1 ? answers.removeFirst() : answers.getFirst());
            cluster.createPlaybook(NAME, FILES);
            String checkedAt = readyOf(awaitAnswered(cluster, NAME, 1, "True"))
                    .orElseThrow()
                    .getLastTransitionTime();

            cluster.clock.advance(Duration.ofMinutes(1));
            cluster.changePlaybook(NAME, files("A broken prose.\n"));
            Playbook broken = awaitAnswered(cluster, NAME, 2, "False");
            Condition invalid = readyOf(broken).orElseThrow();
            assertEquals(
                    List.of(PlaybookReconciler.INVALID, "job.md: broken"),
                    List.of(invalid.getReason(), invalid.getMessage()));
            assertEquals(V1, broken.getStatus().getVersion());
            String invalidAt = invalid.getLastTransitionTime();
            assertNotEquals(checkedAt, invalidAt);

            // the message alone changes, the version stays V1
            cluster.clock.advance(Duration.ofMinutes(1));
            cluster.changePlaybook(NAME, files("Still a broken prose.\n"));
            Playbook still = awaitAnswered(cluster, NAME, 3, "False");
            Condition stillInvalid = readyOf(still).orElseThrow();
            assertEquals("job.md: still broken", stillInvalid.getMessage());
            assertEquals(invalidAt, stillInvalid.getLastTransitionTime());
            assertEquals(V1, still.getStatus().getVersion());
            MockCluster.await(
                    "the event of the message's change",
                    MockCluster.WAIT,
                    () -> events(cluster, NAME, PlaybookReconciler.INVALID),
                    seen -> seen.size() >= 2);

            // the version alone changes: the answer has none
            cluster.changePlaybook(NAME, files("Broken again.\n"));
            Playbook unversioned = awaitAnswered(cluster, NAME, 4, "False");
            assertNull(unversioned.getStatus().getVersion());
            assertEquals(invalidAt, readyOf(unversioned).orElseThrow().getLastTransitionTime());

            List<Event> warnings = MockCluster.await(
                    "three Invalid events",
                    MockCluster.WAIT,
                    () -> events(cluster, NAME, PlaybookReconciler.INVALID),
                    seen -> seen.size() >= 3);
            assertEquals(
                    List.of("Warning job.md: broken", "Warning job.md: still broken", "Warning job.md: still broken"),
                    warnings.stream()
                            .map(event -> event.getType() + " " + event.getMessage())
                            .sorted()
                            .toList());
            assertEquals(1, events(cluster, NAME, PlaybookReconciler.CHECKED).size());
        }
    }

    /**
     * R34, D33: a call answered 503, then with a 200 that isn't a `PlaybookAnswer`, leaves the status as it was, each
     * with its event, and is retried until an answer comes.
     */
    @Test
    void aFailedCallLeavesTheStatusAndIsRetried() {
        try (MockCluster cluster = MockCluster.started(4)) {
            List<Answer> answers = new CopyOnWriteArrayList<>(List.of(
                    ready(V1),
                    Answer.of(503, "{\"detail\": \"database unavailable\"}"),
                    Answer.of(200, "{\"version\": 1}"),
                    ready(V2)));
            cluster.orchestrator.playbooks(request -> answers.size() > 1 ? answers.removeFirst() : answers.getFirst());
            cluster.createPlaybook(NAME, FILES);
            Playbook answered = awaitAnswered(cluster, NAME, 1, "True");

            cluster.changePlaybook(NAME, files("Another prose.\n"));
            List<Event> failures = MockCluster.await(
                    "two failed calls' events",
                    MockCluster.WAIT,
                    () -> events(cluster, NAME, PlaybookReconciler.CALL_FAILED),
                    seen -> seen.size() >= 2);
            // read before the next try, which JOSDK's retry (FactoryJobReconciler.retry) makes seconds after the
            // second failure
            Playbook waiting = cluster.readPlaybook(NAME);
            assertEquals(SERIALIZATION.asJson(answered.getStatus()), SERIALIZATION.asJson(waiting.getStatus()));
            assertEquals(
                    List.of(
                            "the orchestrator didn't answer the playbook call: 200 with an answer that isn't a"
                                    + " PlaybookAnswer: {\"version\": 1}",
                            "the orchestrator didn't answer the playbook call: 503: {\"detail\": \"database"
                                    + " unavailable\"}"),
                    failures.stream().map(Event::getMessage).sorted().toList());

            Playbook retried = awaitAnswered(cluster, NAME, 2, "True");
            assertEquals(V2, retried.getStatus().getVersion());
            List<StubOrchestrator.Request> calls = calls(cluster, NAME);
            assertEquals(4, calls.size());
            long apart = Duration.between(calls.get(1).at(), calls.get(2).at()).toMillis();
            assertTrue(apart >= 1_500, apart + " ms");
        }
    }

    /**
     * R33, D32: a write of the status makes no call, and neither does the finalizer's; a change of the spec makes a
     * new call with the new files, whose answer has `observedGeneration` the new generation. The operator writes the
     * Playbook only through its status and its finalizers' patch, never with a PUT of the whole Playbook.
     */
    @Test
    void aSpecChangeMakesANewCallAndAStatusWriteNone() {
        try (MockCluster cluster = MockCluster.started(4)) {
            cluster.orchestrator.playbooks(request -> ready(V1));
            cluster.createPlaybook(NAME, FILES);
            awaitAnswered(cluster, NAME, 1, "True");
            sleep(QUIET);
            assertEquals(1, calls(cluster, NAME).size());
            assertEquals(1, statusWrites(cluster, NAME));
            assertFalse(cluster.received("PUT").contains(MockCluster.PLAYBOOKS + "/" + NAME));
            assertEquals(1L, cluster.readPlaybook(NAME).getMetadata().getGeneration());

            Map<String, String> changed = files("A new prose.\n");
            changed.put("review.md", "Review it.\n");
            Playbook updated = cluster.changePlaybook(NAME, changed);
            assertEquals(2L, updated.getMetadata().getGeneration());
            StubOrchestrator.Request second = awaitCalls(cluster, NAME, 2).get(1);
            assertEquals(
                    json(SERIALIZATION.asJson(changed)), json(second.body()).path("files"));
            Playbook answered = awaitAnswered(cluster, NAME, 2, "True");
            assertEquals(2L, readyOf(answered).orElseThrow().getObservedGeneration());
            sleep(QUIET);
            assertEquals(2, calls(cluster, NAME).size());
            // an answer that changes neither the version nor Ready: no event but the first
            assertEquals(1, events(cluster, NAME, PlaybookReconciler.CHECKED).size());
        }
    }

    /**
     * R35: `observedGeneration` is the generation read before the call, also when the spec changes while the call
     * waits for its answer. Every call after the first, the change's own and its retries, is answered 404, so no later
     * 200 rewrites the status.
     */
    @Test
    void theStatusNamesTheGenerationReadBeforeTheCall() {
        try (MockCluster cluster = MockCluster.started(4)) {
            Map<String, String> changed = files("Changed during the call.\n");
            AtomicBoolean first = new AtomicBoolean(true);
            cluster.orchestrator.playbooks(request -> {
                if (!first.compareAndSet(true, false)) {
                    return StubOrchestrator.NOT_FOUND;
                }
                cluster.changePlaybook(NAME, changed);
                return ready(V1);
            });
            cluster.createPlaybook(NAME, FILES);
            List<StubOrchestrator.Request> calls = awaitCalls(cluster, NAME, 2);
            assertEquals(
                    json(SERIALIZATION.asJson(FILES)), json(calls.get(0).body()).path("files"));
            assertEquals(
                    json(SERIALIZATION.asJson(changed)),
                    json(calls.get(1).body()).path("files"));
            Playbook answered = cluster.awaitPlaybook(
                    NAME, "with a status", playbook -> playbook != null && playbook.getStatus() != null);
            assertEquals(2L, answered.getMetadata().getGeneration());
            assertEquals(1L, answered.getStatus().getObservedGeneration());
            assertEquals(1L, readyOf(answered).orElseThrow().getObservedGeneration());
            assertEquals(V1, answered.getStatus().getVersion());
        }
    }

    /**
     * D35: a Playbook without a change is called for again once its maximum interval has passed (here 2 seconds), and
     * an answer that changes nothing writes nothing: no status write, no new `lastTransitionTime`, no event.
     */
    @Test
    void withoutAChangeItIsCalledAgainAfterItsMaximumInterval() {
        try (MockCluster cluster = MockCluster.stopped(4)) {
            cluster.playbookInterval(Duration.ofSeconds(2));
            cluster.start();
            cluster.orchestrator.playbooks(request -> ready(V1));
            cluster.createPlaybook(NAME, FILES);
            Playbook answered = awaitAnswered(cluster, NAME, 1, "True");
            List<StubOrchestrator.Request> calls = awaitCalls(cluster, NAME, 3);
            assertEquals(
                    1,
                    calls.stream()
                            .map(StubOrchestrator.Request::body)
                            .distinct()
                            .count());
            Playbook again = cluster.readPlaybook(NAME);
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
     * D35, R33: the production registration: a maximum interval of 10 minutes, the FactoryJob controller's retry and
     * namespace, every event, generation-aware, so that a write of the status makes no reconcile.
     */
    @Test
    void itIsRegisteredAsTheSpecSays() {
        assertEquals(Duration.ofMinutes(10), PlaybookReconciler.MAX_INTERVAL);
        try (MockCluster cluster = MockCluster.started(4)) {
            RetryExecution playbooks =
                    cluster.playbookConfiguration().getRetry().initExecution();
            RetryExecution jobs = cluster.configuration().getRetry().initExecution();
            for (int i = 0; i < 20; i++) {
                assertEquals(jobs.nextDelay(), playbooks.nextDelay());
            }
            assertEquals(
                    Optional.of(PlaybookReconciler.MAX_INTERVAL),
                    cluster.playbookConfiguration().maxReconciliationInterval());
            assertEquals(
                    cluster.configuration().getEffectiveNamespaces(),
                    cluster.playbookConfiguration().getEffectiveNamespaces());
            assertTrue(cluster.playbookConfiguration().triggerReconcilerOnAllEvents());
            assertTrue(cluster.playbookConfiguration().isGenerationAware());
        }
    }

    /**
     * R36, D34: a deleted Playbook is called for with `deleted` true and its files, keeps its finalizer and its status
     * through a failed call, gets no status write, and goes once a call is answered 200, whatever its `ready` says.
     */
    @Test
    void aDeletedPlaybookIsCalledWithDeletedUntilAnswered() {
        try (MockCluster cluster = MockCluster.started(4)) {
            List<Answer> deletes = new CopyOnWriteArrayList<>(
                    List.of(Answer.of(503, "{\"detail\": \"database unavailable\"}"), invalid(null, "")));
            cluster.orchestrator.playbooks(
                    request -> json(request.body()).path("deleted").asBoolean()
                            ? (deletes.size() > 1 ? deletes.removeFirst() : deletes.getFirst())
                            : ready(V1));
            cluster.createPlaybook(NAME, FILES);
            Playbook answered = awaitAnswered(cluster, NAME, 1, "True");
            long writes = statusWrites(cluster, NAME);

            cluster.deletePlaybook(NAME);
            MockCluster.await(
                    "the failed delete's event",
                    MockCluster.WAIT,
                    () -> events(cluster, NAME, PlaybookReconciler.CALL_FAILED),
                    seen -> !seen.isEmpty());
            Playbook held = cluster.readPlaybook(NAME);
            assertTrue(held.isMarkedForDeletion());
            assertTrue(held.hasFinalizer(PlaybookRunReconciler.RECORD));
            assertEquals(SERIALIZATION.asJson(answered.getStatus()), SERIALIZATION.asJson(held.getStatus()));

            cluster.awaitPlaybook(NAME, "gone", playbook -> playbook == null);
            List<JsonNode> deleted = calls(cluster, NAME).stream()
                    .map(call -> json(call.body()))
                    .filter(body -> body.path("deleted").asBoolean())
                    .toList();
            assertEquals(2, deleted.size());
            for (JsonNode body : deleted) {
                assertEquals(json(SERIALIZATION.asJson(FILES)), body.path("files"));
            }
            assertEquals(writes, statusWrites(cluster, NAME));
        }
    }

    /** R36: a Playbook deleted without the finalizer, here one held by a finalizer of another's, gets no call. */
    @Test
    void aPlaybookDeletedWithoutTheFinalizerGetsNoCall() {
        try (MockCluster cluster = MockCluster.stopped(4)) {
            Playbook playbook = MockCluster.playbook(NAME, FILES);
            playbook.addFinalizer("test.shibui-runtime.crichter.io/hold");
            cluster.client.resource(playbook).create();
            cluster.deletePlaybook(NAME);
            cluster.start();
            sleep(QUIET);
            assertEquals(List.of(), calls(cluster, NAME));
            Playbook held = cluster.readPlaybook(NAME);
            assertTrue(held.isMarkedForDeletion());
            assertFalse(held.hasFinalizer(PlaybookRunReconciler.RECORD));
            assertNull(held.getStatus());
        }
    }
}
