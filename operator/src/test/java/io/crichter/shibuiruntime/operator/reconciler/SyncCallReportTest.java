package io.crichter.shibuiruntime.operator.reconciler;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertFalse;
import static org.junit.jupiter.api.Assertions.assertTrue;

import io.crichter.shibuiruntime.operator.reconciler.StubOrchestrator.Answer;
import io.crichter.shibuiruntime.operator.resource.FactoryJobPhase;
import io.crichter.shibuiruntime.operator.resource.FactoryJobStatus;
import io.fabric8.kubernetes.client.utils.KubernetesSerialization;
import java.io.IOException;
import java.net.InetAddress;
import java.net.ServerSocket;
import java.time.Duration;
import java.time.Instant;
import java.util.ArrayList;
import java.util.List;
import java.util.Optional;
import org.junit.jupiter.api.Test;
import tools.jackson.databind.JsonNode;
import tools.jackson.databind.node.ObjectNode;

/** Operator A2 and A5: the sync call's request and what each answer means (R17, R17a, D14). */
class SyncCallReportTest {
    private static final KubernetesSerialization SERIALIZATION = new KubernetesSerialization();
    private static final String NAME = "00000000-0000-4000-8000-000000000001-a1";

    private static FactoryJobStatus status(
            FactoryJobPhase phase, Integer exitCode, String reason, String message, Integer restarts) {
        FactoryJobStatus status = new FactoryJobStatus();
        status.setPhase(phase);
        status.setExitCode(exitCode);
        status.setReason(reason);
        status.setMessage(message);
        status.setRestarts(restarts);
        return status;
    }

    private static FactoryJobStatus failed() {
        return status(FactoryJobPhase.Failed, 137, "OOMKilled", "the worker ran out of memory", 2);
    }

    private static void assertJson(String expected, String actual) {
        assertEquals(
                SERIALIZATION.unmarshal(expected, JsonNode.class), SERIALIZATION.unmarshal(actual, JsonNode.class));
    }

    /** Operator R17 and contracts R19: the request, with the token's header and the end as `JobObserved`. */
    @Test
    void sendsTheEndWithTheToken() {
        try (StubOrchestrator orchestrator = new StubOrchestrator()) {
            SyncCall call = new SyncCall(orchestrator.url(), StubOrchestrator.TOKEN);
            assertEquals(Optional.empty(), call.report(NAME, failed()));
            StubOrchestrator.Request request = orchestrator.requests().getFirst();
            assertEquals("POST", request.method());
            assertEquals("/jobs/" + NAME + "/observed", request.path());
            assertEquals("Bearer " + StubOrchestrator.TOKEN, request.authorization());
            assertEquals("application/json", request.contentType());
            assertJson("""
                    {"version": 1, "phase": "Failed", "exit_code": 137, "reason": "OOMKilled",
                     "message": "the worker ran out of memory", "restarts": 2}
                    """, request.body());
        }
    }

    /** Operator R17 and contracts R19: no exit code, and an empty `message` when the status has none. */
    @Test
    void sendsAnEndWithoutExitCodeOrMessage() {
        try (StubOrchestrator orchestrator = new StubOrchestrator()) {
            SyncCall call = new SyncCall(orchestrator.url(), StubOrchestrator.TOKEN);
            assertEquals(
                    Optional.empty(), call.report(NAME, status(FactoryJobPhase.Failed, null, "JobGone", null, null)));
            assertJson("""
                    {"version": 1, "phase": "Failed", "reason": "JobGone", "message": "", "restarts": 0}
                    """, orchestrator.requests().getFirst().body());
        }
    }

    /** Operator R17, D21 and contracts R19: a Failed status with an outcome, a pod and a start. */
    @Test
    void sendsTheEndWithItsOutcomePodAndStart() {
        try (StubOrchestrator orchestrator = new StubOrchestrator()) {
            FactoryJobStatus status = status(FactoryJobPhase.Failed, 1, "Error", "BackoffLimitExceeded", 0);
            status.setPodName("factory-worker-" + NAME + "-0-abcde");
            status.setStartedAt(Instant.parse("2026-12-09T10:00:00Z"));
            status.setOutcome(SERIALIZATION.unmarshal(TerminationMessageTest.FAILED, ObjectNode.class));
            SyncCall call = new SyncCall(orchestrator.url(), StubOrchestrator.TOKEN);
            assertEquals(Optional.empty(), call.report(NAME, status));
            assertJson(
                    """
                    {"version": 1, "phase": "Failed", "exit_code": 1, "reason": "Error",
                     "message": "BackoffLimitExceeded", "restarts": 0, "pod": "factory-worker-%s-0-abcde",
                     "started_at": "2026-12-09T10:00:00Z", "outcome": %s}
                    """.formatted(NAME, TerminationMessageTest.FAILED),
                    orchestrator.requests().getFirst().body());
        }
    }

    /** Operator R17 and contracts R19, D23: an end with its JobResult's text, sent as it is; a start never with one. */
    @Test
    void sendsTheEndWithItsResultAsItIs() {
        String text = "{\"structured_output\": {\"summary\": \"Grüße, \\\"quoted\\\"\\n\"}}\n";
        try (StubOrchestrator orchestrator = new StubOrchestrator()) {
            SyncCall call = new SyncCall(orchestrator.url(), StubOrchestrator.TOKEN);
            assertEquals(
                    Optional.empty(),
                    call.report(NAME, status(FactoryJobPhase.Succeeded, 0, "Completed", null, 0), text));
            assertJson(
                    """
                    {"version": 1, "phase": "Succeeded", "exit_code": 0, "reason": "Completed", "message": "",
                     "restarts": 0, "result": %s}
                    """.formatted(SERIALIZATION.asJson(text)),
                    orchestrator.requests().getFirst().body());
            assertEquals(
                    text,
                    SERIALIZATION
                            .unmarshal(orchestrator.requests().getFirst().body(), JsonNode.class)
                            .get("result")
                            .asString());

            assertEquals(
                    Optional.empty(), call.report(NAME, status(FactoryJobPhase.Running, null, null, null, 0), text));
            assertFalse(SERIALIZATION
                    .unmarshal(orchestrator.requests().get(1).body(), JsonNode.class)
                    .has("result"));
        }
    }

    /**
     * Operator R17a and contracts R19: a Running status that still holds R12's mark, its worker started during R12's
     * delete.
     */
    @Test
    void sendsTheStartAsRunningStarted() {
        try (StubOrchestrator orchestrator = new StubOrchestrator()) {
            FactoryJobStatus status = status(FactoryJobPhase.Running, null, "NotStarted", "ErrImagePull", 1);
            status.setPodName("factory-worker-" + NAME + "-1-abcde");
            status.setStartedAt(Instant.parse("2026-12-09T10:00:00Z"));
            SyncCall call = new SyncCall(orchestrator.url(), StubOrchestrator.TOKEN);
            assertEquals(Optional.empty(), call.report(NAME, status));
            assertJson("""
                    {"version": 1, "phase": "Running", "reason": "Started", "message": "", "restarts": 1,
                     "pod": "factory-worker-%s-1-abcde", "started_at": "2026-12-09T10:00:00Z"}
                    """.formatted(NAME), orchestrator.requests().getFirst().body());
        }
    }

    /**
     * Operator R17, R20: only a 200 whose answer says `recorded` records the end; anything else is named in what comes
     * back, which never holds the token.
     */
    @Test
    void anythingButRecordedIsNamed() {
        try (StubOrchestrator orchestrator = new StubOrchestrator()) {
            orchestrator.answer(
                    Answer.of(401, "{\"detail\": \"not authorized\"}"),
                    Answer.of(422, "{\"detail\": \"invalid\"}"),
                    Answer.of(503, "{\"detail\": \"database unavailable\"}"),
                    Answer.of(200, "{\"version\": 1, \"recorded\": false}"),
                    Answer.of(200, "recorded"));
            SyncCall call = new SyncCall(orchestrator.url(), StubOrchestrator.TOKEN);
            List<String> answers = new ArrayList<>();
            for (int i = 0; i < 5; i++) {
                answers.add(call.report(NAME, failed()).orElseThrow());
            }
            assertEquals(
                    List.of(
                            "401: {\"detail\": \"not authorized\"}",
                            "422: {\"detail\": \"invalid\"}",
                            "503: {\"detail\": \"database unavailable\"}",
                            "200 with recorded false",
                            "200 with an answer that isn't a JobObservedAnswer: recorded"),
                    answers);
            assertEquals(Optional.empty(), call.report(NAME, failed()));
            for (String answer : answers) {
                assertFalse(answer.contains(StubOrchestrator.TOKEN), answer);
            }
        }
    }

    /** Operator R17, R20: no answer within the call's timeout, 300 seconds (D14), here 1 second. */
    @Test
    void noAnswerWithinTheTimeout() {
        assertEquals(300, SyncCall.TIMEOUT.toSeconds());
        try (StubOrchestrator orchestrator = new StubOrchestrator()) {
            orchestrator.answer(new Answer(200, StubOrchestrator.RECORDED.body(), Duration.ofSeconds(5)));
            SyncCall call = new SyncCall(orchestrator.url(), StubOrchestrator.TOKEN, Duration.ofSeconds(1));
            assertEquals(Optional.of("no answer within 1 s"), call.report(NAME, failed()));
        }
    }

    /** Operator R17, R20: no orchestrator listening. */
    @Test
    void aRefusedConnectionIsNamed() throws IOException {
        int port;
        try (ServerSocket socket = new ServerSocket(0, 1, InetAddress.getLoopbackAddress())) {
            port = socket.getLocalPort();
        }
        SyncCall call = new SyncCall("http://127.0.0.1:" + port, StubOrchestrator.TOKEN);
        String answer = call.report(NAME, failed()).orElseThrow();
        assertTrue(answer.startsWith("the call failed: java.net.ConnectException"), answer);
        assertFalse(answer.contains(StubOrchestrator.TOKEN), answer);
    }
}
