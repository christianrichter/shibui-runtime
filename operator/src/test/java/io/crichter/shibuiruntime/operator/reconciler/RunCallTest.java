package io.crichter.shibuiruntime.operator.reconciler;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertFalse;
import static org.junit.jupiter.api.Assertions.assertNull;
import static org.junit.jupiter.api.Assertions.assertThrows;
import static org.junit.jupiter.api.Assertions.assertTrue;

import io.crichter.shibuiruntime.operator.reconciler.StubOrchestrator.Answer;
import io.crichter.shibuiruntime.operator.sync.RunObserved;
import io.crichter.shibuiruntime.operator.sync.RunSpec;
import io.fabric8.kubernetes.client.utils.KubernetesSerialization;
import java.io.IOException;
import java.net.InetAddress;
import java.net.ServerSocket;
import java.time.Duration;
import java.util.ArrayList;
import java.util.List;
import org.junit.jupiter.api.Test;
import tools.jackson.databind.JsonNode;

/** Operator A7: the run call's request and what each answer means (R27, R28, R29, D28; contracts R22). */
class RunCallTest {
    private static final KubernetesSerialization SERIALIZATION = new KubernetesSerialization();
    private static final String NAME = "00000000-0000-4000-8000-000000000001";

    // a job with fields the contracts don't know: nested objects, a float, a null, arrays
    static final String JOB = """
            {"version": 1, "kind": "claude", "job_id": "00000000-0000-4000-8000-000000000005",
             "task_id": "00000000-0000-4000-8000-000000000001", "attempt": 2, "repo": "runtime", "pool": "default",
             "prompt": null, "limits": {"timeout_s": 3600, "max_budget_usd": 2.5}, "inputs": [],
             "added_later": {"nested": {"deeper": [1, "two", null, 0.1]}}}
            """;

    static final String ANSWER = """
            {"version": 1, "recorded": true, "state": "waiting", "phase": "review", "question": "Merge it?",
             "cost_usd": 1.25, "deciding": true, "workspace": "example",
             "messages": [{"name": "m1", "verdict": "accepted"},
                          {"name": "m2", "verdict": "refused", "reason": "already cancelled"}],
             "factory_jobs": [{"name": "00000000-0000-4000-8000-000000000005-a2", "job": %s}],
             "added_later": "ignored"}
            """.formatted(JOB);

    private static RunObserved observed() {
        RunSpec spec = new RunSpec();
        spec.setPlaybook("job");
        spec.setRepo("runtime");
        RunObserved observed = new RunObserved();
        observed.setUid("5b0c2a1e-0000-4000-8000-0000000000aa");
        observed.setSpec(spec);
        observed.setDeleted(false);
        return observed;
    }

    private static JsonNode json(String text) {
        return SERIALIZATION.unmarshal(text, JsonNode.class);
    }

    /** R27, R20: the request, with the one token's header and the run as `RunObserved`. */
    @Test
    void sendsTheRunWithTheToken() throws SyncCall.Failed {
        try (StubOrchestrator orchestrator = new StubOrchestrator()) {
            orchestrator.runs(request -> Answer.of(200, "{\"version\": 1, \"recorded\": false}"));
            SyncCall call = new SyncCall(orchestrator.url(), StubOrchestrator.TOKEN);
            call.run(NAME, observed());
            StubOrchestrator.Request request = orchestrator.runCalls().getFirst();
            assertEquals("POST", request.method());
            assertEquals("/runs/" + NAME + "/sync", request.path());
            assertEquals("Bearer " + StubOrchestrator.TOKEN, request.authorization());
            assertEquals("application/json", request.contentType());
            assertEquals(json("""
                    {"version": 1, "uid": "5b0c2a1e-0000-4000-8000-0000000000aa",
                     "spec": {"playbook": "job", "repo": "runtime"}, "deleted": false, "messages": [],
                     "factory_jobs": []}
                    """), json(request.body()));
        }
    }

    /**
     * R28, R29, R42, contracts R22: a 200 read as `RunAnswer`, each `job` to create the JSON tree it came as,
     * unchanged; a field the answer doesn't know is ignored (contracts R9).
     */
    @Test
    void readsTheAnswerWithEachJobWhole() throws SyncCall.Failed {
        try (StubOrchestrator orchestrator = new StubOrchestrator()) {
            orchestrator.runs(request -> Answer.of(200, ANSWER));
            RunReply reply = new SyncCall(orchestrator.url(), StubOrchestrator.TOKEN).run(NAME, observed());
            assertEquals(
                    List.of(true, "waiting", "review", "Merge it?", 1.25, true),
                    List.of(
                            reply.recorded(),
                            reply.state(),
                            reply.phase(),
                            reply.question(),
                            reply.costUsd(),
                            reply.deciding()));
            assertEquals("example", reply.workspace());
            assertNull(reply.refused());
            assertEquals(
                    List.of(
                            new RunReply.Verdict("m1", true, null),
                            new RunReply.Verdict("m2", false, "already cancelled")),
                    reply.verdicts());
            RunReply.ToCreate create = reply.creates().getFirst();
            assertEquals("00000000-0000-4000-8000-000000000005-a2", create.name());
            assertEquals(json(JOB), create.job());
            assertEquals(json(JOB).toString(), create.job().toString());
        }
    }

    /** R29, R42: a refused answer carries nothing but `recorded` false and `refused`. */
    @Test
    void readsARefusedAnswer() {
        RunReply reply = RunReply.read("{\"recorded\": false, \"refused\": \"no playbook named x\"}")
                .orElseThrow();
        assertEquals(List.of(false, "no playbook named x"), List.of(reply.recorded(), reply.refused()));
        assertEquals(List.of(), reply.verdicts());
        assertEquals(List.of(), reply.creates());
        assertFalse(reply.deciding());
        assertNull(reply.state());
        assertNull(reply.workspace());
    }

    /**
     * R27, R20: anything but a 200 that reads as `RunAnswer`, with a task state of the five, fails the call, named in
     * what is raised, which never holds the token.
     */
    @Test
    void anythingButAnAnswerFails() {
        List<String> bodies = List.of(
                "recorded",
                "{\"version\": 1}",
                "{\"recorded\": true, \"state\": \"Running\"}",
                "{\"recorded\": true, \"state\": \"queued\"}",
                "{\"recorded\": true, \"state\": 1}",
                "{\"recorded\": true, \"cost_usd\": \"1.25\"}",
                "{\"recorded\": true, \"question\": {}}",
                "{\"recorded\": true, \"workspace\": 5}",
                "{\"recorded\": true, \"workspace\": {}}",
                "{\"recorded\": true, \"messages\": [{\"name\": \"m\", \"verdict\": \"maybe\"}]}",
                "{\"recorded\": true, \"messages\": [{\"verdict\": \"accepted\"}]}",
                "{\"recorded\": true, \"factory_jobs\": [{\"name\": \"f\"}]}",
                "{\"recorded\": true, \"factory_jobs\": [{\"name\": \"f\", \"job\": [1]}]}",
                "{\"version\": 2, \"recorded\": true}",
                "{\"recorded\": true} {}");
        try (StubOrchestrator orchestrator = new StubOrchestrator()) {
            List<Answer> answers = new ArrayList<>(List.of(
                    Answer.of(401, "{\"detail\": \"not authorized\"}"),
                    Answer.of(422, "{\"detail\": \"invalid\"}"),
                    Answer.of(503, "{\"detail\": \"database unavailable\"}"),
                    StubOrchestrator.NOT_FOUND));
            bodies.forEach(body -> answers.add(Answer.of(200, body)));
            List<Answer> queue = new ArrayList<>(answers);
            orchestrator.runs(request -> queue.removeFirst());
            SyncCall call = new SyncCall(orchestrator.url(), StubOrchestrator.TOKEN);
            List<String> failures = new ArrayList<>();
            for (int i = 0; i < answers.size(); i++) {
                failures.add(assertThrows(SyncCall.Failed.class, () -> call.run(NAME, observed()))
                        .getMessage());
            }
            assertEquals("401: {\"detail\": \"not authorized\"}", failures.get(0));
            assertEquals("422: {\"detail\": \"invalid\"}", failures.get(1));
            assertEquals("503: {\"detail\": \"database unavailable\"}", failures.get(2));
            assertEquals("404: {\"detail\": \"Not Found\"}", failures.get(3));
            for (int i = 0; i < bodies.size(); i++) {
                assertEquals("200 with an answer that isn't a RunAnswer: " + bodies.get(i), failures.get(4 + i));
            }
            for (String failure : failures) {
                assertFalse(failure.contains(StubOrchestrator.TOKEN), failure);
            }
        }
    }

    /** R27, R20: no answer within the call's timeout, 300 seconds (D28), here 1 second. */
    @Test
    void noAnswerWithinTheTimeout() {
        try (StubOrchestrator orchestrator = new StubOrchestrator()) {
            orchestrator.runs(request -> new Answer(200, ANSWER, Duration.ofSeconds(5)));
            SyncCall call = new SyncCall(orchestrator.url(), StubOrchestrator.TOKEN, Duration.ofSeconds(1));
            assertEquals(
                    "no answer within 1 s",
                    assertThrows(SyncCall.Failed.class, () -> call.run(NAME, observed()))
                            .getMessage());
        }
    }

    /** R27, R20: no orchestrator listening. */
    @Test
    void aRefusedConnectionFails() throws IOException {
        int port;
        try (ServerSocket socket = new ServerSocket(0, 1, InetAddress.getLoopbackAddress())) {
            port = socket.getLocalPort();
        }
        SyncCall call = new SyncCall("http://127.0.0.1:" + port, StubOrchestrator.TOKEN);
        String failure = assertThrows(SyncCall.Failed.class, () -> call.run(NAME, observed()))
                .getMessage();
        assertTrue(failure.startsWith("the call failed: java.net.ConnectException"), failure);
        assertFalse(failure.contains(StubOrchestrator.TOKEN), failure);
    }
}
