package io.crichter.shibuiruntime.operator.reconciler;

import static io.crichter.shibuiruntime.operator.reconciler.MockCluster.afterARecheck;
import static io.crichter.shibuiruntime.operator.reconciler.MockCluster.running;
import static io.crichter.shibuiruntime.operator.reconciler.MockCluster.terminated;
import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertFalse;
import static org.junit.jupiter.api.Assertions.assertNotNull;
import static org.junit.jupiter.api.Assertions.assertTrue;

import io.crichter.shibuiruntime.operator.reconciler.StubOrchestrator.Answer;
import io.crichter.shibuiruntime.operator.resource.FactoryJob;
import io.crichter.shibuiruntime.operator.resource.FactoryJobPhase;
import io.crichter.shibuiruntime.operator.resource.FactoryJobStatus;
import io.crichter.shibuiruntime.operator.resource.PlaybookRun;
import io.fabric8.kubernetes.api.model.Condition;
import io.fabric8.kubernetes.api.model.ConditionBuilder;
import io.fabric8.kubernetes.api.model.Event;
import io.fabric8.kubernetes.api.model.Pod;
import io.fabric8.kubernetes.api.model.batch.v1.Job;
import io.fabric8.kubernetes.client.utils.KubernetesSerialization;
import io.javaoperatorsdk.operator.processing.retry.RetryExecution;
import java.io.ByteArrayOutputStream;
import java.io.PrintStream;
import java.nio.charset.StandardCharsets;
import java.time.Duration;
import java.time.Instant;
import java.time.temporal.ChronoUnit;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.List;
import java.util.Set;
import org.junit.jupiter.api.Test;
import tools.jackson.databind.JsonNode;
import tools.jackson.databind.node.ObjectNode;

/**
 * Operator A2, A5 and A6: the report of a FactoryJob's start (R17a) and its end (R17), the end with its JobResult's text
 * (D24), and that it stays once reported (R18), the sync call stubbed.
 */
class FactoryJobReportTest {
    private static final KubernetesSerialization SERIALIZATION = new KubernetesSerialization();

    /**
     * A FactoryJob that an earlier operator held (R17b) and ended, which the operator finds when it starts; held, so
     * that adding the finalizer doesn't wake a retry before its time.
     */
    private static String ended(MockCluster cluster, int number) {
        return ended(cluster, number, null);
    }

    /** As above, its status with `outcome`, when it isn't null: R17 reads the JobResult by the outcome alone. */
    private static String ended(MockCluster cluster, int number, String outcome) {
        FactoryJob created = MockCluster.factoryJob(number);
        created.addFinalizer(FactoryJobReconciler.FINALIZER);
        String name = cluster.client.resource(created).create().getMetadata().getName();
        FactoryJob factoryJob = cluster.read(name);
        FactoryJobStatus status = new FactoryJobStatus();
        status.setPhase(FactoryJobPhase.Failed);
        status.setReason("JobGone");
        status.setMessage(FactoryJobReconciler.JOB_GONE_MESSAGE);
        status.setRestarts(3);
        status.setFinishedAt(Instant.now());
        if (outcome != null) {
            status.setOutcome(SERIALIZATION.unmarshal(outcome, ObjectNode.class));
        }
        factoryJob.setStatus(status);
        cluster.client.resource(factoryJob).updateStatus();
        return name;
    }

    /** The GETs of the FactoryJob's JobResult the API server has received. */
    private static long jobResultReads(MockCluster cluster, String name) {
        return cluster.received("GET").stream()
                .filter((MockCluster.JOBRESULTS + "/" + name)::equals)
                .count();
    }

    /** The `result` of each report the orchestrator received, "none" for a report without one, in order. */
    private static List<String> results(MockCluster cluster) {
        return cluster.orchestrator.requests().stream()
                .map(request -> SERIALIZATION.unmarshal(request.body(), JsonNode.class))
                .map(body -> body.has("result") ? body.get("result").asString() : "none")
                .toList();
    }

    /**
     * Operator R17, D24 and contracts D23: a worker whose end carries a `finished` outcome with `result_sha256`: the
     * text its JobResult holds goes in the end report; neither the start nor the start report read it.
     */
    @Test
    void theEndCarriesTheTextItsJobResultHolds() {
        try (MockCluster cluster = MockCluster.started(4)) {
            String name = cluster.create(1).getMetadata().getName();
            Job job = cluster.awaitJob("factory-worker-" + name + "-0");
            Instant startedAt = Instant.now().truncatedTo(ChronoUnit.SECONDS);
            Pod pod = cluster.pod(job, running(startedAt));
            cluster.state(pod, running(startedAt), true);
            MockCluster.await(
                    name + " " + FactoryJobReconciler.START_REPORTED,
                    MockCluster.WAIT,
                    () -> cluster.read(name),
                    fj -> FactoryJobReconciler.trueSince(fj, FactoryJobReconciler.START_REPORTED)
                            .isPresent());
            assertEquals(0, jobResultReads(cluster, name));

            String text = "{\"structured_output\": {\"verdict\": \"done\"}}\n";
            cluster.patchJobResult(name, text);
            long patchReads = jobResultReads(cluster, name);
            cluster.state(pod, terminated(0, "Completed", TerminationMessageTest.FINISHED, startedAt.toString()));
            cluster.condition(job, "Complete", "");
            cluster.awaitReported(name);
            assertEquals(List.of("none", text), results(cluster));
            assertEquals(patchReads + 1, jobResultReads(cluster, name));
        }
    }

    /**
     * Operator R17: the JobResult read from the API server before each try of the report, so a text changed between two
     * tries goes as changed; no list or watch of the JobResults. D24's default: a `Failed` end reads it too.
     */
    @Test
    void theJobResultIsReadAfreshBeforeEachTry() {
        try (MockCluster cluster = MockCluster.stopped(4)) {
            String name = ended(cluster, 1, TerminationMessageTest.FINISHED);
            cluster.createJobResult(name, MockCluster.resultSpec("the first text"));
            cluster.orchestrator.answer(Answer.of(503, UNAVAILABLE));
            cluster.start();
            MockCluster.await(
                    "the first report", MockCluster.WAIT, () -> cluster.orchestrator.requests(), r -> !r.isEmpty());
            // the first try's read, then the patch's own, if it reads
            long firstTry = jobResultReads(cluster, name);
            cluster.patchJobResult(name, "the second text");
            long patchReads = jobResultReads(cluster, name) - firstTry;
            cluster.awaitReported(name);

            assertEquals(List.of("the first text", "the second text"), results(cluster));
            assertEquals(1, firstTry);
            assertEquals(firstTry + patchReads + 1, jobResultReads(cluster, name));
            assertFalse(cluster.received("GET").contains(MockCluster.JOBRESULTS));
        }
    }

    /**
     * Operator R17: a JobResult that is missing (404), one without a spec, one without `result` and one with an empty
     * one: each end reported without `result`.
     */
    @Test
    void nothingToSendSendsNoResult() {
        try (MockCluster cluster = MockCluster.stopped(4)) {
            List<String> names = new ArrayList<>();
            for (int number = 1; number <= 4; number++) {
                names.add(ended(cluster, number, TerminationMessageTest.FINISHED));
            }
            cluster.createJobResult(names.get(1), null);
            cluster.createJobResult(names.get(2), MockCluster.resultSpec(null));
            cluster.createJobResult(names.get(3), MockCluster.resultSpec(""));
            cluster.start();
            for (String name : names) {
                cluster.awaitReported(name);
                assertEquals(1, jobResultReads(cluster, name), name);
            }
            assertEquals(List.of("none", "none", "none", "none"), results(cluster));
        }
    }

    /**
     * Operator R17 and R16: a get of the JobResult that fails sends no report, with a Warning event; the retry gets it
     * and sends the report with its text.
     */
    @Test
    void aFailedGetSendsNoReportUntilAGetSucceeds() {
        try (MockCluster cluster = MockCluster.stopped(4)) {
            String name = ended(cluster, 1, TerminationMessageTest.FINISHED);
            cluster.createJobResult(name, MockCluster.resultSpec("the text"));
            cluster.answerNextGet(MockCluster.JOBRESULTS + "/" + name, 500, "InternalError");
            cluster.start();
            cluster.awaitReported(name);

            assertEquals(List.of("the text"), results(cluster));
            assertEquals(2, jobResultReads(cluster, name));
            assertEquals(
                    List.of("Warning the end wasn't sent: the JobResult " + name
                            + " could not be read: 500 the test answers 500"),
                    reportsFailed(cluster, name));
        }
    }

    /**
     * Operator R17: an end whose outcome is a `failed`, a `finished` with `result_sha256` null, one without it, and an
     * end without an outcome: no JobResult read, though each holds a text, and no `result` sent.
     */
    @Test
    void anEndWithoutAFinishedResultReadsNoJobResult() {
        String sha256 = ",\"result_sha256\":\"" + "a".repeat(64) + "\"";
        List<String> outcomes = Arrays.asList(
                TerminationMessageTest.FAILED,
                TerminationMessageTest.FINISHED.replace(sha256, ",\"result_sha256\":null"),
                TerminationMessageTest.FINISHED.replace(sha256, ""),
                null);
        try (MockCluster cluster = MockCluster.stopped(4)) {
            List<String> names = new ArrayList<>();
            for (int i = 0; i < outcomes.size(); i++) {
                String name = ended(cluster, i + 1, outcomes.get(i));
                cluster.createJobResult(name, MockCluster.resultSpec("a text"));
                names.add(name);
            }
            cluster.start();
            for (String name : names) {
                cluster.awaitReported(name);
                assertEquals(0, jobResultReads(cluster, name), name);
            }
            assertEquals(List.of("none", "none", "none", "none"), results(cluster));
        }
    }

    private static List<Event> events(MockCluster cluster) {
        return cluster.client
                .v1()
                .events()
                .inNamespace(MockCluster.NAMESPACE)
                .list()
                .getItems();
    }

    private static List<String> reportsFailed(MockCluster cluster, String name) {
        return events(cluster).stream()
                .filter(event ->
                        name.equals(event.getInvolvedObject().getName()) && "ReportFailed".equals(event.getReason()))
                .map(event -> event.getType() + " " + event.getMessage())
                .toList();
    }

    private static Condition reportedCondition(FactoryJob factoryJob) {
        return factoryJob.getStatus().getConditions().stream()
                .filter(condition -> FactoryJobReconciler.REPORTED.equals(condition.getType()))
                .findFirst()
                .orElseThrow();
    }

    /** Operator R17, R17b, R5 and R16: a worker that exits with 1, its Job Failed with BackoffLimitExceeded. */
    @Test
    void anEndIsReportedOnceAndMarkedReported() {
        try (MockCluster cluster = MockCluster.started(4)) {
            String name = cluster.create(1).getMetadata().getName();
            Job job = cluster.awaitJob("factory-worker-" + name + "-0");
            Instant startedAt = Instant.now().truncatedTo(ChronoUnit.SECONDS);
            Pod pod = cluster.pod(job, running(startedAt));
            cluster.awaitPhase(name, FactoryJobPhase.Running);
            Instant before = cluster.clock.instant().truncatedTo(ChronoUnit.SECONDS);
            cluster.state(pod, terminated(1, "Error", "Traceback: boom", startedAt.toString()));
            cluster.condition(job, "Failed", "BackoffLimitExceeded");
            cluster.awaitPhase(name, FactoryJobPhase.Failed);

            FactoryJob reported = cluster.awaitReported(name);
            Instant after = cluster.clock.instant();
            List<StubOrchestrator.Request> requests = cluster.orchestrator.requests();
            assertEquals(1, requests.size());
            StubOrchestrator.Request request = requests.getFirst();
            assertEquals("POST", request.method());
            assertEquals("/jobs/" + name + "/observed", request.path());
            assertEquals("Bearer " + StubOrchestrator.TOKEN, request.authorization());
            assertEquals("application/json", request.contentType());
            assertEquals(
                    SERIALIZATION.unmarshal("""
                            {"version": 1, "phase": "Failed", "exit_code": 1, "reason": "Error",
                             "message": "BackoffLimitExceeded: Traceback: boom", "restarts": 0,
                             "pod": "%s", "started_at": "%s"}
                            """.formatted(pod.getMetadata().getName(), startedAt), JsonNode.class),
                    SERIALIZATION.unmarshal(request.body(), JsonNode.class));
            Condition condition = reportedCondition(reported);
            assertEquals("True", condition.getStatus());
            assertEquals("Recorded", condition.getReason());
            assertEquals("the orchestrator recorded the end", condition.getMessage());
            assertWrittenBetween(before, after, condition);
            assertEquals(reported.getMetadata().getGeneration(), condition.getObservedGeneration());
            assertEquals(FactoryJobPhase.Failed, reported.getStatus().getPhase());

            afterARecheck();
            assertEquals(1, cluster.orchestrator.requests().size());
        }
    }

    private static final String UNAVAILABLE = "{\"detail\": \"database unavailable\"}";

    /** Operator R17, R17a: a condition's `lastTransitionTime`, to the second, between `before` and `after`. */
    private static void assertWrittenBetween(Instant before, Instant after, Condition condition) {
        Instant at = Instant.parse(condition.getLastTransitionTime());
        assertEquals(at.truncatedTo(ChronoUnit.SECONDS), at);
        assertFalse(at.isBefore(before), at + " before " + before);
        assertFalse(at.isAfter(after), at + " after " + after);
    }

    private static Condition startReportedCondition(FactoryJob factoryJob) {
        return factoryJob.getStatus().getConditions().stream()
                .filter(condition -> FactoryJobReconciler.START_REPORTED.equals(condition.getType()))
                .findFirst()
                .orElseThrow();
    }

    /**
     * Operator R17a, D22 and R16: a worker container that starts, is ready later, its first start report not recorded,
     * then ends with 0.
     */
    @Test
    void theStartIsReportedOnceTheContainerIsReady() {
        try (MockCluster cluster = MockCluster.started(4)) {
            String name = cluster.create(1).getMetadata().getName();
            Job job = cluster.awaitJob("factory-worker-" + name + "-0");
            Instant startedAt = Instant.now().truncatedTo(ChronoUnit.SECONDS);
            Pod pod = cluster.pod(job, running(startedAt));
            cluster.awaitPhase(name, FactoryJobPhase.Running);
            afterARecheck();
            assertEquals(List.of(), cluster.orchestrator.requests());

            cluster.orchestrator.answer(Answer.of(503, UNAVAILABLE));
            Instant before = cluster.clock.instant().truncatedTo(ChronoUnit.SECONDS);
            cluster.state(pod, running(startedAt), true);
            FactoryJob started = MockCluster.await(
                    name + " " + FactoryJobReconciler.START_REPORTED,
                    MockCluster.WAIT,
                    () -> cluster.read(name),
                    fj -> FactoryJobReconciler.trueSince(fj, FactoryJobReconciler.START_REPORTED)
                            .isPresent());
            Instant after = cluster.clock.instant();
            List<StubOrchestrator.Request> requests = cluster.orchestrator.requests();
            assertEquals(2, requests.size());
            assertEquals(
                    SERIALIZATION.unmarshal("""
                            {"version": 1, "phase": "Running", "reason": "Started", "message": "", "restarts": 0,
                             "pod": "%s", "started_at": "%s"}
                            """.formatted(pod.getMetadata().getName(), startedAt), JsonNode.class),
                    SERIALIZATION.unmarshal(requests.get(1).body(), JsonNode.class));
            assertEquals(requests.get(0).body(), requests.get(1).body());
            cluster.awaitEvents(name, "StartReportFailed");
            Condition condition = startReportedCondition(started);
            assertEquals("True", condition.getStatus());
            assertEquals("Recorded", condition.getReason());
            assertEquals("the orchestrator recorded the start", condition.getMessage());
            assertWrittenBetween(before, after, condition);
            assertEquals(started.getMetadata().getGeneration(), condition.getObservedGeneration());
            assertTrue(FactoryJobReconciler.reported(started).isEmpty());

            afterARecheck();
            assertEquals(2, cluster.orchestrator.requests().size());
            cluster.state(
                    pod, terminated(0, "Completed", TerminationMessageTest.FINISHED, startedAt.toString()), false);
            cluster.condition(job, "Complete", "");
            cluster.awaitReported(name);
            requests = cluster.orchestrator.requests();
            assertEquals(3, requests.size());
            assertEquals(
                    "Succeeded",
                    SERIALIZATION
                            .unmarshal(requests.get(2).body(), JsonNode.class)
                            .get("phase")
                            .asString());
        }
    }

    /** Operator R17a: a worker container that is ready and then ends with 0, while the orchestrator records nothing. */
    @Test
    void aStartThatIsNotRecordedHoldsUpNoEnd() {
        try (MockCluster cluster = MockCluster.started(4)) {
            for (int i = 0; i < 100; i++) {
                cluster.orchestrator.answer(Answer.of(503, UNAVAILABLE));
            }
            String name = cluster.create(1).getMetadata().getName();
            Job job = cluster.awaitJob("factory-worker-" + name + "-0");
            Instant startedAt = Instant.now().truncatedTo(ChronoUnit.SECONDS);
            Pod pod = cluster.pod(job, running(startedAt));
            cluster.state(pod, running(startedAt), true);
            cluster.awaitEvents(name, "StartReportFailed");

            cluster.state(pod, terminated(0, "Completed", TerminationMessageTest.FINISHED, startedAt.toString()));
            cluster.condition(job, "Complete", "");
            cluster.awaitPhase(name, FactoryJobPhase.Succeeded);
            MockCluster.await(
                    "a ReportFailed event on " + name,
                    MockCluster.WAIT,
                    () -> reportsFailed(cluster, name),
                    seen -> !seen.isEmpty());
            afterARecheck();
            List<String> phases = cluster.orchestrator.requests().stream()
                    .map(request -> SERIALIZATION
                            .unmarshal(request.body(), JsonNode.class)
                            .get("phase")
                            .asString())
                    .toList();
            int firstEnd = phases.indexOf("Succeeded");
            assertTrue(firstEnd > 0, phases.toString());
            assertEquals(
                    List.of("Running"),
                    phases.subList(0, firstEnd).stream().distinct().toList());
            assertEquals(
                    List.of("Succeeded"),
                    phases.subList(firstEnd, phases.size()).stream().distinct().toList());
            assertTrue(FactoryJobReconciler.trueSince(cluster.read(name), FactoryJobReconciler.START_REPORTED)
                    .isEmpty());
        }
    }

    /**
     * Operator R17: an answer other than `recorded`, logged with a Warning event naming it, and the call tried again at
     * growing intervals until it is recorded; neither the token nor its header in a log line or an event.
     */
    @Test
    void anUnrecordedEndIsTriedAgainAtGrowingIntervals() {
        PrintStream original = System.err;
        ByteArrayOutputStream captured = new ByteArrayOutputStream();
        System.setErr(new PrintStream(captured, true, StandardCharsets.UTF_8));
        try (MockCluster cluster = MockCluster.stopped(4)) {
            String name = ended(cluster, 1);
            cluster.orchestrator.answer(
                    Answer.of(503, "{\"detail\": \"database unavailable\"}"),
                    Answer.of(401, "{\"detail\": \"not authorized\"}"),
                    Answer.of(200, "{\"version\": 1, \"recorded\": false}"));
            cluster.start();
            MockCluster.await(
                    name + " Reported",
                    Duration.ofSeconds(30),
                    () -> cluster.read(name),
                    fj -> FactoryJobReconciler.reported(fj).isPresent());

            List<StubOrchestrator.Request> requests = cluster.orchestrator.requests();
            assertEquals(4, requests.size());
            List<Duration> gaps = new ArrayList<>();
            for (int i = 1; i < requests.size(); i++) {
                gaps.add(Duration.between(
                        requests.get(i - 1).at(), requests.get(i).at()));
            }
            // JOSDK's retry: 2 s, 2 s, then twice the last, at most a minute
            for (Duration gap : gaps) {
                assertTrue(gap.compareTo(Duration.ofMillis(1_500)) > 0, gaps.toString());
            }
            assertTrue(gaps.get(2).compareTo(gaps.get(0).plusMillis(1_000)) > 0, gaps.toString());

            List<String> failures = MockCluster.await(
                    "the ReportFailed events of " + name,
                    MockCluster.WAIT,
                    () -> reportsFailed(cluster, name),
                    seen -> seen.size() == 3);
            String prefix = "Warning the orchestrator didn't record the end: ";
            assertEquals(
                    Set.of(
                            prefix + "503: {\"detail\": \"database unavailable\"}",
                            prefix + "401: {\"detail\": \"not authorized\"}",
                            prefix + "200 with recorded false"),
                    Set.copyOf(failures));

            String log = captured.toString(StandardCharsets.UTF_8);
            assertTrue(log.contains(name + ": ReportFailed: the orchestrator didn't record the end: 503"), log);
            for (String secret : List.of(StubOrchestrator.TOKEN, "Bearer", "Authorization")) {
                assertFalse(log.contains(secret), secret);
                for (Event event : events(cluster)) {
                    assertFalse(event.getMessage().contains(secret), event.getMessage());
                }
            }
        } finally {
            System.setErr(original);
        }
    }

    /** Operator R17 and k8s R12: a report pending at a restart, sent once. */
    @Test
    void aRestartedOperatorSendsAPendingReportOnce() {
        try (MockCluster cluster = MockCluster.stopped(4)) {
            String name = ended(cluster, 1);
            cluster.start();
            FactoryJob reported = cluster.awaitReported(name);
            assertEquals(1, cluster.orchestrator.requests().size());
            assertTrue(cluster.orchestrator.requests().getFirst().body().contains("\"reason\":\"JobGone\""));

            // R17: a FactoryJob that is Reported is never reported again
            cluster.stop();
            cluster.start();
            afterARecheck();
            assertEquals(1, cluster.orchestrator.requests().size());
            assertEquals(
                    reported.getMetadata().getResourceVersion(),
                    cluster.read(name).getMetadata().getResourceVersion());
        }
    }

    /**
     * Operator R17: a reconcile whose cache doesn't yet show `Reported`, which the API server already has, sends no
     * report.
     */
    @Test
    void aFactoryJobReportedIsNotReportedAgainFromAStaleCache() {
        try (MockCluster cluster = MockCluster.stopped(4)) {
            String name = ended(cluster, 1);
            FactoryJob stale = cluster.read(name);
            FactoryJob fresh = cluster.read(name);
            fresh.getStatus()
                    .setConditions(List.of(new ConditionBuilder()
                            .withType(FactoryJobReconciler.REPORTED)
                            .withStatus("True")
                            .withReason("Recorded")
                            .withLastTransitionTime(Instant.now()
                                    .truncatedTo(ChronoUnit.SECONDS)
                                    .toString())
                            .build()));
            FactoryJob reported = cluster.client.resource(fresh).updateStatus();
            FactoryJobReconciler reconciler = new FactoryJobReconciler(
                    cluster.settings(),
                    new SyncCall(cluster.orchestrator.url(), StubOrchestrator.TOKEN),
                    cluster.clock);

            reconciler.afterTheEnd(stale, cluster.client);
            assertEquals(List.of(), cluster.orchestrator.requests());
            assertEquals(
                    reported.getMetadata().getResourceVersion(),
                    cluster.read(name).getMetadata().getResourceVersion());
        }
    }

    /** Operator R18 and D36: a Reported FactoryJob of a run stays after the run's 7 days while its run exists. */
    @Test
    void aReportedFactoryJobStaysWhileItsRunExists() {
        try (MockCluster cluster = MockCluster.stopped(4)) {
            PlaybookRun run = cluster.createRun(1);
            String name = PlaybookRunReconcilerTest.ownedReported(cluster, run, 1, FactoryJobPhase.Succeeded);
            cluster.orchestrator.runs(request -> Answer.of(200, "{\"recorded\": true, \"state\": \"running\"}"));
            cluster.start();
            cluster.awaitRunPhase(run.getMetadata().getName(), "Running");

            cluster.clock.advance(PlaybookRunReconciler.LIFETIME.plusDays(1));
            cluster.restart();
            afterARecheck();
            assertNotNull(cluster.read(name));
            assertNotNull(cluster.readRun(run.getMetadata().getName()));
        }
    }

    /** Operator R18: a FactoryJob whose end the orchestrator hasn't recorded stays, also after 7 days. */
    @Test
    void oneNotReportedStays() {
        try (MockCluster cluster = MockCluster.stopped(4)) {
            String name = ended(cluster, 1);
            for (int i = 0; i < 100; i++) {
                cluster.orchestrator.answer(Answer.of(503, "{\"detail\": \"database unavailable\"}"));
            }
            cluster.start();
            MockCluster.await(
                    "a ReportFailed event on " + name,
                    MockCluster.WAIT,
                    () -> reportsFailed(cluster, name),
                    seen -> !seen.isEmpty());

            cluster.clock.advance(PlaybookRunReconciler.LIFETIME.plusHours(1));
            cluster.stop();
            cluster.start();
            afterARecheck();
            FactoryJob kept = cluster.read(name);
            assertNotNull(kept);
            assertTrue(FactoryJobReconciler.reported(kept).isEmpty());
        }
    }

    /**
     * Operator R17 and R1: the reconciler is registered with a retry whose intervals grow to at most a minute and never
     * run out, a maximum reconciliation interval of a minute, and its pod's namespace alone.
     */
    @Test
    void theReconcilerIsRetriedWithoutEndAtMostAMinuteApart() {
        try (MockCluster cluster = MockCluster.started(4)) {
            RetryExecution retry = cluster.configuration().getRetry().initExecution();
            List<Long> delays = new ArrayList<>();
            for (int i = 0; i < 100; i++) {
                delays.add(retry.nextDelay().orElseThrow());
            }
            assertEquals(2_000L, delays.getFirst());
            assertEquals(60_000L, delays.getLast());
            for (int i = 1; i < delays.size(); i++) {
                assertTrue(delays.get(i) >= delays.get(i - 1), delays.toString());
                assertTrue(delays.get(i) <= 60_000L, delays.toString());
            }
            assertFalse(retry.isLastAttempt());
            assertEquals(
                    Duration.ofMinutes(1),
                    cluster.configuration().maxReconciliationInterval().orElseThrow());
            assertEquals(Set.of(MockCluster.NAMESPACE), cluster.configuration().getEffectiveNamespaces());
        }
    }
}
