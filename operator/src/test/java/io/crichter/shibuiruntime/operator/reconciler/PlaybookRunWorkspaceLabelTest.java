package io.crichter.shibuiruntime.operator.reconciler;

import static io.crichter.shibuiruntime.operator.reconciler.MockCluster.afterARecheck;
import static io.crichter.shibuiruntime.operator.reconciler.PlaybookRunReconcilerTest.calls;
import static io.crichter.shibuiruntime.operator.reconciler.PlaybookRunReconcilerTest.factoryJobName;
import static io.crichter.shibuiruntime.operator.reconciler.PlaybookRunReconcilerTest.json;
import static io.crichter.shibuiruntime.operator.reconciler.PlaybookRunReconcilerTest.naming;
import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertFalse;
import static org.junit.jupiter.api.Assertions.assertNotEquals;
import static org.junit.jupiter.api.Assertions.assertTrue;

import io.crichter.shibuiruntime.operator.reconciler.StubOrchestrator.Answer;
import io.crichter.shibuiruntime.operator.resource.PlaybookRun;
import io.crichter.shibuiruntime.operator.resource.RunMessageType;
import io.fabric8.kubernetes.api.model.HasMetadata;
import java.util.ArrayList;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.Objects;
import org.junit.jupiter.api.Test;
import tools.jackson.databind.JsonNode;

/** Operator A9: the run's workspace label (R42, D39), the run call's server stubbed. */
class PlaybookRunWorkspaceLabelTest {
    private static final String LABEL = PlaybookRunReconciler.WORKSPACE_LABEL;

    private static String path(String run) {
        return MockCluster.PLAYBOOKRUNS + "/" + run;
    }

    /** The value a patch's body gives the workspace label, null when it sets no labels. */
    private static String labelSet(String body) {
        for (JsonNode operation : json(body)) {
            JsonNode value = operation.path("value").path(LABEL);
            if (operation.path("path").asString().equals("/metadata/labels") && value.isString()) {
                return value.asString();
            }
        }
        return null;
    }

    /** The positions in MockCluster.requests of the patches of the run `run` that set its workspace label. */
    private static List<Integer> labelPatches(MockCluster cluster, List<String> requests, String run) {
        List<String> bodies = cluster.bodies("PATCH", path(run));
        List<Integer> found = new ArrayList<>();
        int patch = 0;
        for (int i = 0; i < requests.size(); i++) {
            if (requests.get(i).equals("PATCH " + path(run))) {
                if (labelSet(bodies.get(patch)) != null) {
                    found.add(i);
                }
                patch++;
            }
        }
        return found;
    }

    /** The body of the request at `index` in `requests`, as MockCluster.requests gave them. */
    private static JsonNode bodyAt(MockCluster cluster, List<String> requests, int index) {
        String[] request = requests.get(index).split(" ", 2);
        int before = (int) requests.subList(0, index).stream()
                .filter(requests.get(index)::equals)
                .count();
        return json(cluster.bodies(request[0], request[1]).get(before));
    }

    /** The value each patch of the run `run` that sets its workspace label gives it, in order. */
    private static List<String> labelValues(MockCluster cluster, String run) {
        return cluster.bodies("PATCH", path(run)).stream()
                .map(PlaybookRunWorkspaceLabelTest::labelSet)
                .filter(Objects::nonNull)
                .toList();
    }

    private static Map<String, String> labels(HasMetadata resource) {
        return Objects.requireNonNullElse(resource.getMetadata().getLabels(), Map.of());
    }

    private static PlaybookRun awaitLabel(MockCluster cluster, String run, String value) {
        return MockCluster.await(
                run + " labelled " + value,
                MockCluster.WAIT,
                () -> cluster.readRun(run),
                found -> found != null && value.equals(labels(found).get(LABEL)));
    }

    /**
     * R42, R29: an answer's `workspace` is the run's label, set after the run's status and before its messages'
     * verdicts, on the resourceVersion the status write returned; neither the FactoryJob the answer names nor the
     * message gets the label.
     */
    @Test
    void anAnswersWorkspaceLabelsTheRunBetweenItsStatusAndItsMessages() {
        try (MockCluster cluster = MockCluster.stopped(4)) {
            String run = cluster.createRun(1).getMetadata().getName();
            String message = cluster.createMessage(1, run, RunMessageType.reply)
                    .getMetadata()
                    .getName();
            cluster.orchestrator.runs(naming(
                    run,
                    1,
                    ", \"workspace\": \"example\", \"messages\": [{\"name\": \"%s\", \"verdict\": \"accepted\"}]"
                            .formatted(message)));
            cluster.start();
            cluster.awaitMessagePhase(message, PlaybookRunReconciler.ACCEPTED);
            PlaybookRun labelled = awaitLabel(cluster, run, "example");
            assertEquals("Running", labelled.getStatus().getPhase());

            List<String> requests = cluster.requests();
            List<Integer> patches = labelPatches(cluster, requests, run);
            assertEquals(1, patches.size(), requests.toString());
            int patch = patches.getFirst();
            int status = requests.subList(0, patch).lastIndexOf("PUT " + path(run) + "/status");
            int verdict = requests.indexOf("PUT " + MockCluster.RUNMESSAGES + "/" + message + "/status");
            assertTrue(status >= 0 && status < patch && patch < verdict, requests.toString());

            // not on the resourceVersion the status write was sent with, which that write replaced
            String sentWith = bodyAt(cluster, requests, status)
                    .path("metadata")
                    .path("resourceVersion")
                    .asString();
            JsonNode version = bodyAt(cluster, requests, patch).get(0);
            assertEquals("/metadata/resourceVersion", version.path("path").asString());
            assertNotEquals(sentWith, version.path("value").asString());

            assertFalse(labels(cluster.read(factoryJobName(1))).containsKey(LABEL));
            assertFalse(labels(cluster.readMessage(message)).containsKey(LABEL));
        }
    }

    /**
     * R42: a run that has the label with the answer's value isn't patched; another value replaces it, the run's other
     * labels kept.
     */
    @Test
    void theSameValuePatchesNothingAndAnotherReplacesIt() {
        try (MockCluster cluster = MockCluster.stopped(4)) {
            PlaybookRun given = MockCluster.run(1);
            given.getMetadata().setLabels(new LinkedHashMap<>(Map.of("team", "a", LABEL, "example")));
            String run = cluster.client.resource(given).create().getMetadata().getName();
            List<Answer> answers = new ArrayList<>(List.of(Answer.of(
                    200,
                    "{\"recorded\": true, \"state\": \"running\", \"deciding\": true,"
                            + " \"workspace\": \"example\"}")));
            cluster.orchestrator.runs(request -> answers.isEmpty()
                    ? Answer.of(200, "{\"recorded\": true, \"state\": \"running\", \"workspace\": \"other\"}")
                    : answers.removeFirst());
            cluster.start();
            PlaybookRun labelled = awaitLabel(cluster, run, "other");
            assertEquals(Map.of("team", "a", LABEL, "other"), labels(labelled));
            assertTrue(calls(cluster, run).size() >= 2);
            assertEquals(List.of("other"), labelValues(cluster, run));
        }
    }

    /**
     * R42: an answer without a `workspace` changes no label: a run keeps the one it has, and a refused run gets
     * none.
     */
    @Test
    void anAnswerWithoutWorkspaceChangesNoLabel() {
        try (MockCluster cluster = MockCluster.stopped(4)) {
            PlaybookRun given = MockCluster.run(1);
            given.getMetadata().setLabels(Map.of(LABEL, "example"));
            String kept = cluster.client.resource(given).create().getMetadata().getName();
            String refused = cluster.createRun(2).getMetadata().getName();
            cluster.orchestrator.runs(request -> request.path().contains(refused)
                    ? Answer.of(200, "{\"recorded\": false, \"refused\": \"no playbook named x\"}")
                    : Answer.of(200, "{\"recorded\": true, \"state\": \"running\"}"));
            cluster.start();
            cluster.awaitRunPhase(kept, "Running");
            cluster.awaitRunPhase(refused, PlaybookRunReconciler.REFUSED);
            afterARecheck();
            assertEquals(Map.of(LABEL, "example"), labels(cluster.readRun(kept)));
            assertFalse(labels(cluster.readRun(refused)).containsKey(LABEL));
            assertEquals(List.of(), labelValues(cluster, kept));
            assertEquals(List.of(), labelValues(cluster, refused));
        }
    }

    /**
     * R42, R26: a label patch that fails fails the reconcile, before the messages' verdicts, and JOSDK's retry
     * patches again.
     */
    @Test
    void aFailedPatchFailsTheReconcileWhichIsRetried() {
        try (MockCluster cluster = MockCluster.stopped(4)) {
            // a run with the finalizer and a phase, so that the label's patch is the run's first
            String run = PlaybookRunReconcilerTest.found(cluster, 1, "Running", null);
            String message = cluster.createMessage(1, run, RunMessageType.reply)
                    .getMetadata()
                    .getName();
            cluster.orchestrator.runs(request -> Answer.of(
                    200,
                    "{\"recorded\": true, \"state\": \"running\", \"workspace\": \"example\", \"messages\": [%s]}"
                            .formatted("{\"name\": \"%s\", \"verdict\": \"accepted\"}".formatted(message))));
            cluster.answerNextPatch(path(run), 503, "ServiceUnavailable");
            cluster.start();
            cluster.awaitMessagePhase(message, PlaybookRunReconciler.ACCEPTED);
            awaitLabel(cluster, run, "example");

            List<String> requests = cluster.requests();
            List<Integer> patches = labelPatches(cluster, requests, run);
            assertEquals(2, patches.size(), requests.toString());
            int verdict = requests.indexOf("PUT " + MockCluster.RUNMESSAGES + "/" + message + "/status");
            assertTrue(patches.getLast() < verdict, requests.toString());
            assertEquals(
                    1,
                    requests.stream()
                            .filter(("PUT " + MockCluster.RUNMESSAGES + "/" + message + "/status")::equals)
                            .count());
            assertTrue(calls(cluster, run).size() >= 2);
        }
    }

    /** R42, R31: a run being deleted gets no label from its calls. */
    @Test
    void aRunBeingDeletedGetsNoLabel() {
        try (MockCluster cluster = MockCluster.stopped(4)) {
            String run = PlaybookRunReconcilerTest.found(cluster, 1, "Running", null);
            cluster.deleteRun(run);
            cluster.orchestrator.runs(request ->
                    Answer.of(200, "{\"recorded\": true, \"state\": \"cancelled\", \"workspace\": \"example\"}"));
            cluster.start();
            MockCluster.await("the run gone", MockCluster.WAIT, () -> cluster.readRun(run), Objects::isNull);
            assertTrue(
                    json(calls(cluster, run).getFirst().body()).path("deleted").asBoolean());
            assertEquals(List.of(), labelValues(cluster, run));
        }
    }

    /** R42, R26: the label's patch, a change of the run's metadata alone, brings no further reconcile and call. */
    @Test
    void theLabelPatchAloneMakesNoFurtherCall() {
        try (MockCluster cluster = MockCluster.started(4)) {
            cluster.orchestrator.runs(request ->
                    Answer.of(200, "{\"recorded\": true, \"state\": \"running\", \"workspace\": \"example\"}"));
            String run = cluster.createRun(1).getMetadata().getName();
            awaitLabel(cluster, run, "example");
            afterARecheck();
            assertEquals(1, calls(cluster, run).size());
        }
    }
}
