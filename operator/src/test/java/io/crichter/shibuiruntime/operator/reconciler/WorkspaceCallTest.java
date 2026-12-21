package io.crichter.shibuiruntime.operator.reconciler;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertFalse;
import static org.junit.jupiter.api.Assertions.assertThrows;
import static org.junit.jupiter.api.Assertions.assertTrue;

import io.crichter.shibuiruntime.operator.reconciler.StubOrchestrator.Answer;
import io.crichter.shibuiruntime.operator.sync.Repos;
import io.crichter.shibuiruntime.operator.sync.WorkspaceObserved;
import io.crichter.shibuiruntime.operator.sync.WorkspaceRepo;
import io.crichter.shibuiruntime.operator.sync.WorkspaceSpec;
import io.fabric8.kubernetes.client.utils.KubernetesSerialization;
import java.io.IOException;
import java.net.InetAddress;
import java.net.ServerSocket;
import java.time.Duration;
import java.util.ArrayList;
import java.util.List;
import org.junit.jupiter.api.Test;
import tools.jackson.databind.JsonNode;

/** Operator A9: the workspace call's request and what each answer means (R39, R40, R20, D38; contracts R24). */
class WorkspaceCallTest {
    private static final KubernetesSerialization SERIALIZATION = new KubernetesSerialization();
    private static final String NAME = "example";
    private static final String VERSION = "a".repeat(64);

    static WorkspaceObserved observed() {
        WorkspaceRepo repo = new WorkspaceRepo();
        repo.setUrl("https://github.com/example-org/web-app.git");
        Repos repos = new Repos();
        repos.setAdditionalProperty("web-app", repo);
        WorkspaceSpec spec = new WorkspaceSpec();
        spec.setRepos(repos);
        WorkspaceObserved observed = new WorkspaceObserved();
        observed.setSpec(spec);
        observed.setDeleted(false);
        return observed;
    }

    private static JsonNode json(String text) {
        return SERIALIZATION.unmarshal(text, JsonNode.class);
    }

    /** R39, R20: the request, with the one token's header and the spec as `WorkspaceObserved`. */
    @Test
    void sendsTheWorkspaceWithTheToken() throws SyncCall.Failed {
        try (StubOrchestrator orchestrator = new StubOrchestrator()) {
            orchestrator.workspaces(request -> Answer.of(200, "{\"version\": 1, \"ready\": true}"));
            new SyncCall(orchestrator.url(), StubOrchestrator.TOKEN).workspace(NAME, observed());
            StubOrchestrator.Request request = orchestrator.workspaceCalls().getFirst();
            assertEquals("POST", request.method());
            assertEquals("/workspaces/" + NAME + "/sync", request.path());
            assertEquals("Bearer " + StubOrchestrator.TOKEN, request.authorization());
            assertEquals("application/json", request.contentType());
            assertEquals(json("""
                            {"version": 1, "deleted": false,
                             "spec": {"repos": {"web-app": {"url": "https://github.com/example-org/web-app.git"}}}}
                            """), json(request.body()));
            assertEquals(List.of(), orchestrator.requests());
            assertEquals(List.of(), orchestrator.runCalls());
            assertEquals(List.of(), orchestrator.playbookCalls());
        }
    }

    /**
     * R40, contracts R24: a 200 read as `WorkspaceAnswer`, its counts any JSON integer that fits an int; a field it
     * doesn't know is ignored (contracts R9).
     */
    @Test
    void readsTheAnswer() throws SyncCall.Failed {
        try (StubOrchestrator orchestrator = new StubOrchestrator()) {
            List<Answer> answers = new ArrayList<>(List.of(
                    Answer.of(200, """
                            {"version": 1, "ready": true, "workspace_version": "%s", "message": null, "repos": 2,
                             "context_repos": 1, "mcp_servers": 0, "added_later": 1}
                            """.formatted(VERSION)),
                    Answer.of(200, """
                            {"ready": false, "workspace_version": null, "message": "web-app: broken",
                             "repos": null, "context_repos": null, "mcp_servers": null}
                            """),
                    Answer.of(200, "{\"ready\": false, \"repos\": -1, \"mcp_servers\": 2147483647}")));
            orchestrator.workspaces(request -> answers.removeFirst());
            SyncCall call = new SyncCall(orchestrator.url(), StubOrchestrator.TOKEN);
            assertEquals(new WorkspaceReply(true, VERSION, null, 2, 1, 0), call.workspace(NAME, observed()));
            assertEquals(
                    new WorkspaceReply(false, null, "web-app: broken", null, null, null),
                    call.workspace(NAME, observed()));
            assertEquals(
                    new WorkspaceReply(false, null, null, -1, null, Integer.MAX_VALUE),
                    call.workspace(NAME, observed()));
        }
    }

    /**
     * R39, R20: anything but a 200 that reads as `WorkspaceAnswer` fails the call, named in what is raised, which never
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
                "{\"ready\": true, \"workspace_version\": 5}",
                "{\"ready\": false, \"message\": {}}",
                "{\"ready\": true, \"repos\": 1.5}",
                "{\"ready\": true, \"repos\": \"3\"}",
                "{\"ready\": true, \"context_repos\": true}",
                "{\"ready\": true, \"mcp_servers\": 2147483648}",
                "{\"ready\": true, \"mcp_servers\": {}}",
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
            orchestrator.workspaces(request -> queue.removeFirst());
            SyncCall call = new SyncCall(orchestrator.url(), StubOrchestrator.TOKEN);
            List<String> failures = new ArrayList<>();
            for (int i = 0; i < answers.size(); i++) {
                failures.add(assertThrows(SyncCall.Failed.class, () -> call.workspace(NAME, observed()))
                        .getMessage());
            }
            assertEquals("401: {\"detail\": \"not authorized\"}", failures.get(0));
            assertEquals("422: {\"detail\": \"invalid\"}", failures.get(1));
            assertEquals("503: {\"detail\": \"database unavailable\"}", failures.get(2));
            assertEquals("404: {\"detail\": \"Not Found\"}", failures.get(3));
            for (int i = 0; i < bodies.size(); i++) {
                assertEquals("200 with an answer that isn't a WorkspaceAnswer: " + bodies.get(i), failures.get(4 + i));
            }
            for (String failure : failures) {
                assertFalse(failure.contains(StubOrchestrator.TOKEN), failure);
            }
        }
    }

    /** R39, R20: no answer within the call's timeout, 300 seconds (SyncCall.TIMEOUT), here 1 second. */
    @Test
    void noAnswerWithinTheTimeout() {
        assertEquals(Duration.ofMinutes(5), SyncCall.TIMEOUT);
        try (StubOrchestrator orchestrator = new StubOrchestrator()) {
            orchestrator.workspaces(request -> new Answer(200, "{\"ready\": true}", Duration.ofSeconds(5)));
            SyncCall call = new SyncCall(orchestrator.url(), StubOrchestrator.TOKEN, Duration.ofSeconds(1));
            assertEquals(
                    "no answer within 1 s",
                    assertThrows(SyncCall.Failed.class, () -> call.workspace(NAME, observed()))
                            .getMessage());
        }
    }

    /** R39, R20: no orchestrator listening. */
    @Test
    void aRefusedConnectionFails() throws IOException {
        int port;
        try (ServerSocket socket = new ServerSocket(0, 1, InetAddress.getLoopbackAddress())) {
            port = socket.getLocalPort();
        }
        SyncCall call = new SyncCall("http://127.0.0.1:" + port, StubOrchestrator.TOKEN);
        String failure = assertThrows(SyncCall.Failed.class, () -> call.workspace(NAME, observed()))
                .getMessage();
        assertTrue(failure.startsWith("the call failed: java.net.ConnectException"), failure);
        assertFalse(failure.contains(StubOrchestrator.TOKEN), failure);
    }
}
