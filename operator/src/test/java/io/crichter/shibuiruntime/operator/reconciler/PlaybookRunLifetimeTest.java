package io.crichter.shibuiruntime.operator.reconciler;

import static io.crichter.shibuiruntime.operator.reconciler.MockCluster.afterARecheck;
import static io.crichter.shibuiruntime.operator.reconciler.PlaybookRunReconcilerTest.calls;
import static io.crichter.shibuiruntime.operator.reconciler.PlaybookRunReconcilerTest.carried;
import static io.crichter.shibuiruntime.operator.reconciler.PlaybookRunReconcilerTest.json;
import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertFalse;
import static org.junit.jupiter.api.Assertions.assertNotNull;
import static org.junit.jupiter.api.Assertions.assertNull;
import static org.junit.jupiter.api.Assertions.assertTrue;

import io.crichter.shibuiruntime.operator.reconciler.StubOrchestrator.Answer;
import io.crichter.shibuiruntime.operator.resource.PlaybookRun;
import io.crichter.shibuiruntime.operator.resource.RunMessageType;
import java.time.Duration;
import java.time.Instant;
import java.time.temporal.ChronoUnit;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.Objects;
import org.junit.jupiter.api.Test;

/**
 * Operator A7: a run's lifetime (D36, R26, R29), the run call's server stubbed: the condition Ended, the delete 7 days
 * after a run's last end, and the runs that stay.
 */
class PlaybookRunLifetimeTest {
    private static final Duration A_MINUTE = Duration.ofMinutes(1);
    private static final String DONE = "{\"recorded\": true, \"state\": \"done\"}";

    /** The run a call is for, from its path `/runs/<name>/sync`. */
    private static String runOf(StubOrchestrator.Request request) {
        String path = request.path();
        return path.substring(StubOrchestrator.RUNS.length(), path.lastIndexOf('/'));
    }

    /** Whether a call of the run `name` has said `deleted` (R31). */
    private static boolean deletedCalled(MockCluster cluster, String name) {
        return calls(cluster, name).stream()
                .anyMatch(call -> json(call.body()).path("deleted").asBoolean());
    }

    private static PlaybookRun awaitEnded(MockCluster cluster, String name) {
        return MockCluster.await(
                name + " " + PlaybookRunReconciler.ENDED_CONDITION,
                MockCluster.WAIT,
                () -> cluster.readRun(name),
                run -> run != null && PlaybookRunReconciler.endedSince(run).isPresent());
    }

    private static void awaitGone(MockCluster cluster, String name) {
        MockCluster.await(name + " gone", MockCluster.WAIT, () -> cluster.readRun(name), Objects::isNull);
    }

    /**
     * D36, R26, R29, R31: for each end, `Done`, `Failed`, `Cancelled` and `Refused`, the run gets Ended true, stays a
     * minute before its 7 days are over and is deleted after them, by a delete that names the resourceVersion read, then
     * through a call that says `deleted`.
     */
    @Test
    void anEndedRunIsDeletedSevenDaysAfterItsEnd() {
        Map<String, String> phases = new LinkedHashMap<>();
        Map<String, String> answers = Map.of(
                "Done",
                DONE,
                "Failed",
                "{\"recorded\": true, \"state\": \"failed\"}",
                "Cancelled",
                "{\"recorded\": true, \"state\": \"cancelled\"}",
                PlaybookRunReconciler.REFUSED,
                "{\"recorded\": false, \"refused\": \"no playbook named x\"}");
        List<String> ends = List.of("Done", "Failed", "Cancelled", PlaybookRunReconciler.REFUSED);
        for (int i = 0; i < ends.size(); i++) {
            phases.put(MockCluster.runName(i + 1), ends.get(i));
        }
        try (MockCluster cluster = MockCluster.started(4)) {
            cluster.orchestrator.runs(request -> Answer.of(200, answers.get(phases.get(runOf(request)))));
            for (int i = 0; i < ends.size(); i++) {
                cluster.createRun(i + 1);
            }
            Map<String, String> versions = new LinkedHashMap<>();
            for (Map.Entry<String, String> run : phases.entrySet()) {
                cluster.awaitRunPhase(run.getKey(), run.getValue());
                PlaybookRun ended = awaitEnded(cluster, run.getKey());
                assertEquals(
                        "True",
                        PlaybookRunReconcilerTest.condition(ended, PlaybookRunReconciler.ENDED_CONDITION)
                                .orElseThrow()
                                .getStatus());
            }

            cluster.clock.advance(PlaybookRunReconciler.LIFETIME.minus(A_MINUTE));
            cluster.restart();
            afterARecheck();
            for (String run : phases.keySet()) {
                assertNotNull(cluster.readRun(run), run);
                assertFalse(deletedCalled(cluster, run), run);
                versions.put(run, cluster.readRun(run).getMetadata().getResourceVersion());
            }

            cluster.clock.advance(A_MINUTE.multipliedBy(2));
            cluster.restart();
            for (String run : phases.keySet()) {
                awaitGone(cluster, run);
                assertTrue(deletedCalled(cluster, run), run);
                List<String> deletes = cluster.bodies("DELETE", MockCluster.PLAYBOOKRUNS + "/" + run);
                assertEquals(1, deletes.size(), run);
                assertEquals(
                        versions.get(run),
                        json(deletes.getFirst())
                                .path("preconditions")
                                .path("resourceVersion")
                                .asString(),
                        run);
            }
        }
    }

    /**
     * D36, R29: a run that a reply set going again has Ended false, then true again at its next end, and is deleted 7
     * days after that second end, not its first.
     */
    @Test
    void aRunSetGoingAgainIsDeletedSevenDaysAfterItsSecondEnd() {
        try (MockCluster cluster = MockCluster.started(4)) {
            String run = MockCluster.runName(1);
            String reply = MockCluster.messageName(1);
            cluster.orchestrator.runs(request ->
                    carried(request).contains(reply) ? Answer.of(200, """
                            {"recorded": true, "state": "running", "deciding": true,
                             "messages": [{"name": "%s", "verdict": "accepted"}]}
                            """.formatted(reply)) : Answer.of(200, DONE));
            cluster.createRun(1);
            Instant first =
                    PlaybookRunReconciler.endedSince(awaitEnded(cluster, run)).orElseThrow();

            cluster.clock.advance(Duration.ofDays(5));
            cluster.createMessage(1, run, RunMessageType.reply);
            cluster.awaitMessagePhase(reply, PlaybookRunReconciler.ACCEPTED);
            PlaybookRun again = MockCluster.await(
                    run + " ended a second time",
                    MockCluster.WAIT,
                    () -> cluster.readRun(run),
                    read -> PlaybookRunReconciler.endedSince(read)
                            .filter(since -> since.isAfter(first.plus(Duration.ofDays(4))))
                            .isPresent());
            assertEquals("Done", again.getStatus().getPhase());

            cluster.clock.advance(Duration.ofDays(3));
            cluster.restart();
            afterARecheck();
            assertNotNull(cluster.readRun(run));
            assertFalse(deletedCalled(cluster, run));

            cluster.clock.advance(Duration.ofDays(5));
            cluster.restart();
            awaitGone(cluster, run);
            assertTrue(deletedCalled(cluster, run));
        }
    }

    /**
     * R26, D36: an ended run reconciled shortly before its 7 days are over, here at the operator's start, with the clock
     * moved to 5 seconds before their end, is reconciled again when the rest of them is over, without another event, and
     * deleted. That it isn't deleted before, the other tests check, a minute before the end: here the clock runs on, and
     * on a slow machine the 5 seconds may be over at that start.
     */
    @Test
    void anEndedRunReadEarlyIsReconciledAgainWhenTheRestIsOver() {
        try (MockCluster cluster = MockCluster.started(4)) {
            String run = MockCluster.runName(1);
            cluster.orchestrator.runs(request -> Answer.of(200, DONE));
            cluster.createRun(1);
            awaitEnded(cluster, run);

            cluster.clock.advance(PlaybookRunReconciler.LIFETIME.minusSeconds(5));
            cluster.restart();
            awaitGone(cluster, run);
            assertTrue(deletedCalled(cluster, run));
        }
    }

    /** D36: a `Running` and a `Waiting` run stay, however old, with Ended false. */
    @Test
    void aRunningAndAWaitingRunStay() {
        try (MockCluster cluster = MockCluster.started(4)) {
            String running = MockCluster.runName(1);
            String waiting = MockCluster.runName(2);
            cluster.orchestrator.runs(request -> Answer.of(
                    200,
                    "{\"recorded\": true, \"state\": \"%s\"}"
                            .formatted(runOf(request).equals(running) ? "running" : "waiting")));
            cluster.createRun(1);
            cluster.createRun(2);
            cluster.awaitRunPhase(running, "Running");
            cluster.awaitRunPhase(waiting, "Waiting");

            cluster.clock.advance(Duration.ofDays(365));
            cluster.restart();
            afterARecheck();
            for (String run : List.of(running, waiting)) {
                PlaybookRun kept = cluster.readRun(run);
                assertNotNull(kept, run);
                assertEquals(
                        "False",
                        PlaybookRunReconcilerTest.condition(kept, PlaybookRunReconciler.ENDED_CONDITION)
                                .orElseThrow()
                                .getStatus(),
                        run);
                assertFalse(deletedCalled(cluster, run), run);
            }
        }
    }

    /**
     * D36, R26: a run found ended without the condition Ended, as one that ended before it, gets it with the time of
     * that reconcile, without a call, and goes 7 days later.
     */
    @Test
    void aRunFoundEndedWithoutEndedGetsItAndGoesSevenDaysLater() {
        try (MockCluster cluster = MockCluster.stopped(4)) {
            String run = PlaybookRunReconcilerTest.found(cluster, 1, "Done", null);
            cluster.orchestrator.runs(request -> Answer.of(200, DONE));
            cluster.clock.advance(Duration.ofDays(30));
            Instant before = cluster.clock.instant().truncatedTo(ChronoUnit.SECONDS);
            cluster.start();
            Instant since =
                    PlaybookRunReconciler.endedSince(awaitEnded(cluster, run)).orElseThrow();
            assertFalse(since.isBefore(before), since + " before " + before);
            assertFalse(since.isAfter(cluster.clock.instant()), since.toString());
            assertEquals(List.of(), calls(cluster, run));

            cluster.clock.advance(PlaybookRunReconciler.LIFETIME.minus(A_MINUTE));
            cluster.restart();
            afterARecheck();
            assertNotNull(cluster.readRun(run));

            cluster.clock.advance(A_MINUTE.multipliedBy(2));
            cluster.restart();
            awaitGone(cluster, run);
            assertTrue(deletedCalled(cluster, run));
        }
    }

    /**
     * D36, R26: an ended run whose message has no verdict yet stays while the orchestrator doesn't answer, also after
     * its 7 days.
     */
    @Test
    void anEndedRunWithAMessageWithoutAVerdictStays() {
        try (MockCluster cluster = MockCluster.started(4)) {
            String run = MockCluster.runName(1);
            cluster.orchestrator.runs(request -> Answer.of(200, DONE));
            cluster.createRun(1);
            awaitEnded(cluster, run);

            cluster.stop();
            cluster.orchestrator.runs(request -> Answer.of(503, "{\"detail\": \"database unavailable\"}"));
            String reply = cluster.createMessage(1, run, RunMessageType.reply)
                    .getMetadata()
                    .getName();
            cluster.clock.advance(PlaybookRunReconciler.LIFETIME.plusDays(1));
            cluster.start();
            cluster.awaitEvents(run, PlaybookRunReconciler.CALL_FAILED);
            afterARecheck();
            assertNotNull(cluster.readRun(run));
            assertNull(cluster.messagePhase(reply));
            assertFalse(deletedCalled(cluster, run));
            assertTrue(
                    calls(cluster, run).stream().anyMatch(call -> carried(call).contains(reply)));
        }
    }
}
