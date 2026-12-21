package io.crichter.shibuiruntime.operator.reconciler;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertFalse;
import static org.junit.jupiter.api.Assertions.assertThrows;
import static org.junit.jupiter.api.Assertions.assertTrue;

import io.crichter.shibuiruntime.operator.reconciler.StubOrchestrator.Answer;
import io.crichter.shibuiruntime.operator.resource.FactoryJobPhase;
import io.crichter.shibuiruntime.operator.resource.FactoryJobStatus;
import io.crichter.shibuiruntime.operator.sync.Files;
import io.crichter.shibuiruntime.operator.sync.PlaybookObserved;
import io.crichter.shibuiruntime.operator.sync.RunObserved;
import io.crichter.shibuiruntime.operator.sync.RunSpec;
import io.fabric8.kubernetes.client.utils.KubernetesSerialization;
import java.io.IOException;
import java.net.InetAddress;
import java.net.ServerSocket;
import java.time.Duration;
import java.util.ArrayList;
import java.util.List;
import java.util.Optional;
import org.junit.jupiter.api.Test;
import tools.jackson.databind.JsonNode;

/** Operator A8: the playbook call's request and what each answer means (R34, R35, R20, D33; contracts R23). */
class PlaybookCallTest {
    private static final KubernetesSerialization SERIALIZATION = new KubernetesSerialization();
    private static final String NAME = "summarize";
    private static final String VERSION = "a".repeat(64);

    private static PlaybookObserved observed() {
        Files files = new Files();
        files.setAdditionalProperty("playbook.md", "The prose.\n");
        files.setAdditionalProperty("job.md", "Do it.\n");
        PlaybookObserved observed = new PlaybookObserved();
        observed.setFiles(files);
        observed.setDeleted(false);
        return observed;
    }

    private static JsonNode json(String text) {
        return SERIALIZATION.unmarshal(text, JsonNode.class);
    }

    /** R34, R20: the request, with the one token's header and the files as `PlaybookObserved`. */
    @Test
    void sendsThePlaybookWithTheToken() throws SyncCall.Failed {
        try (StubOrchestrator orchestrator = new StubOrchestrator()) {
            orchestrator.playbooks(request -> Answer.of(200, "{\"version\": 1, \"ready\": true}"));
            new SyncCall(orchestrator.url(), StubOrchestrator.TOKEN).playbook(NAME, observed());
            StubOrchestrator.Request request = orchestrator.playbookCalls().getFirst();
            assertEquals("POST", request.method());
            assertEquals("/playbooks/" + NAME + "/sync", request.path());
            assertEquals("Bearer " + StubOrchestrator.TOKEN, request.authorization());
            assertEquals("application/json", request.contentType());
            assertEquals(json("""
                            {"version": 1, "files": {"playbook.md": "The prose.\\n", "job.md": "Do it.\\n"},
                             "deleted": false}
                            """), json(request.body()));
            assertEquals(List.of(), orchestrator.requests());
            assertEquals(List.of(), orchestrator.runCalls());
        }
    }

    /** R35, contracts R23: a 200 read as `PlaybookAnswer`; a field it doesn't know is ignored (contracts R9). */
    @Test
    void readsTheAnswer() throws SyncCall.Failed {
        try (StubOrchestrator orchestrator = new StubOrchestrator()) {
            List<Answer> answers = new ArrayList<>(List.of(
                    Answer.of(
                            200,
                            "{\"version\": 1, \"ready\": true, \"playbook_version\": \"%s\", \"added_later\": 1}"
                                    .formatted(VERSION)),
                    Answer.of(200, "{\"ready\": false, \"playbook_version\": null, \"message\": \"job.md: broken\"}"),
                    Answer.of(200, "{\"ready\": false}")));
            orchestrator.playbooks(request -> answers.removeFirst());
            SyncCall call = new SyncCall(orchestrator.url(), StubOrchestrator.TOKEN);
            assertEquals(new PlaybookReply(true, VERSION, null), call.playbook(NAME, observed()));
            assertEquals(new PlaybookReply(false, null, "job.md: broken"), call.playbook(NAME, observed()));
            assertEquals(new PlaybookReply(false, null, null), call.playbook(NAME, observed()));
        }
    }

    /**
     * R34, R20: anything but a 200 that reads as `PlaybookAnswer` fails the call, named in what is raised, which never
     * holds the token.
     */
    @Test
    void anythingButAnAnswerFails() {
        List<String> bodies = List.of(
                "ready",
                "{}",
                "{\"version\": 1}",
                "{\"ready\": null}",
                "{\"ready\": \"yes\"}",
                "{\"ready\": true, \"playbook_version\": 5}",
                "{\"ready\": false, \"message\": {}}",
                "{\"version\": 2, \"ready\": true}",
                "{\"ready\": true} {}",
                "[{\"ready\": true}]");
        try (StubOrchestrator orchestrator = new StubOrchestrator()) {
            List<Answer> answers = new ArrayList<>(List.of(
                    Answer.of(401, "{\"detail\": \"not authorized\"}"),
                    Answer.of(422, "{\"detail\": \"invalid\"}"),
                    Answer.of(503, "{\"detail\": \"database unavailable\"}"),
                    StubOrchestrator.NOT_FOUND));
            bodies.forEach(body -> answers.add(Answer.of(200, body)));
            List<Answer> queue = new ArrayList<>(answers);
            orchestrator.playbooks(request -> queue.removeFirst());
            SyncCall call = new SyncCall(orchestrator.url(), StubOrchestrator.TOKEN);
            List<String> failures = new ArrayList<>();
            for (int i = 0; i < answers.size(); i++) {
                failures.add(assertThrows(SyncCall.Failed.class, () -> call.playbook(NAME, observed()))
                        .getMessage());
            }
            assertEquals("401: {\"detail\": \"not authorized\"}", failures.get(0));
            assertEquals("422: {\"detail\": \"invalid\"}", failures.get(1));
            assertEquals("503: {\"detail\": \"database unavailable\"}", failures.get(2));
            assertEquals("404: {\"detail\": \"Not Found\"}", failures.get(3));
            for (int i = 0; i < bodies.size(); i++) {
                assertEquals("200 with an answer that isn't a PlaybookAnswer: " + bodies.get(i), failures.get(4 + i));
            }
            for (String failure : failures) {
                assertFalse(failure.contains(StubOrchestrator.TOKEN), failure);
            }
        }
    }

    /** R34, R20: no answer within the call's timeout, 300 seconds (SyncCall.TIMEOUT), here 1 second. */
    @Test
    void noAnswerWithinTheTimeout() {
        assertEquals(Duration.ofMinutes(5), SyncCall.TIMEOUT);
        try (StubOrchestrator orchestrator = new StubOrchestrator()) {
            orchestrator.playbooks(request -> new Answer(200, "{\"ready\": true}", Duration.ofSeconds(5)));
            SyncCall call = new SyncCall(orchestrator.url(), StubOrchestrator.TOKEN, Duration.ofSeconds(1));
            assertEquals(
                    "no answer within 1 s",
                    assertThrows(SyncCall.Failed.class, () -> call.playbook(NAME, observed()))
                            .getMessage());
        }
    }

    /** R34, R20: no orchestrator listening. */
    @Test
    void aRefusedConnectionFails() throws IOException {
        int port;
        try (ServerSocket socket = new ServerSocket(0, 1, InetAddress.getLoopbackAddress())) {
            port = socket.getLocalPort();
        }
        SyncCall call = new SyncCall("http://127.0.0.1:" + port, StubOrchestrator.TOKEN);
        String failure = assertThrows(SyncCall.Failed.class, () -> call.playbook(NAME, observed()))
                .getMessage();
        assertTrue(failure.startsWith("the call failed: java.net.ConnectException"), failure);
        assertFalse(failure.contains(StubOrchestrator.TOKEN), failure);
    }

    /**
     * R20, A8, A9: the four routes, the report's, the run call's, the playbook call's and the workspace call's, carry
     * the one token.
     */
    @Test
    void theFourRoutesCarryTheOneToken() throws SyncCall.Failed {
        try (StubOrchestrator orchestrator = new StubOrchestrator()) {
            orchestrator.runs(request -> Answer.of(200, "{\"recorded\": true}"));
            orchestrator.playbooks(request -> Answer.of(200, "{\"ready\": true}"));
            orchestrator.workspaces(request -> Answer.of(200, "{\"ready\": true}"));
            SyncCall call = new SyncCall(orchestrator.url(), StubOrchestrator.TOKEN);
            FactoryJobStatus status = new FactoryJobStatus();
            status.setPhase(FactoryJobPhase.Failed);
            status.setExitCode(1);
            status.setReason("Error");
            status.setRestarts(0);
            assertEquals(Optional.empty(), call.report("00000000-0000-4000-8000-000000000001-a1", status));
            RunSpec spec = new RunSpec();
            spec.setPlaybook("job");
            RunObserved run = new RunObserved();
            run.setUid("u");
            run.setSpec(spec);
            run.setDeleted(false);
            call.run("5b0c2a1e-0000-4000-8000-000000000001", run);
            call.playbook(NAME, observed());
            call.workspace("example", WorkspaceCallTest.observed());
            List<StubOrchestrator.Request> all = orchestrator.all();
            assertEquals(
                    List.of("/jobs/", "/runs/", "/playbooks/", "/workspaces/"),
                    all.stream()
                            .map(request ->
                                    request.path().substring(0, request.path().indexOf('/', 1) + 1))
                            .toList());
            for (StubOrchestrator.Request request : all) {
                assertEquals("Bearer " + StubOrchestrator.TOKEN, request.authorization(), request.path());
            }
        }
    }
}
