package io.crichter.shibuiruntime.operator.reconciler;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertFalse;
import static org.junit.jupiter.api.Assertions.assertTrue;

import io.fabric8.kubernetes.client.utils.KubernetesSerialization;
import java.util.Optional;
import org.junit.jupiter.api.Test;
import tools.jackson.databind.node.ObjectNode;

/** Operator A5: what a worker container's terminated `message` is (R5, R15, D21). */
class TerminationMessageTest {
    private static final KubernetesSerialization SERIALIZATION = new KubernetesSerialization();
    static final String FAILED = """
            {"version":1,"state":"failed","reason":"claude_error","detail":"exit 1","session_id":null,\
            "cost_usd":null,"own_cost_usd":null,"num_turns":null,"duration_s":null,"artifact_keys":[],"warnings":[],\
            "claude_version":"2.1.3","result_sha256":null}""";
    static final String FINISHED = """
            {"version":1,"state":"finished","reason":null,"detail":null,\
            "session_id":"5f0c1c3e-9a4b-4c1e-8d2f-0a1b2c3d4e5f","cost_usd":0.25,"own_cost_usd":0.25,"num_turns":3,\
            "duration_s":12.5,"artifact_keys":["artifacts/t/j/result.json"],"warnings":[],"claude_version":"2.1.3",\
            "result_sha256":"%s"}""".formatted("a".repeat(64));

    private static ObjectNode json(String text) {
        return SERIALIZATION.unmarshal(text, ObjectNode.class);
    }

    /** Operator D21 and contracts D19: an outcome with its state's fields, kept as the worker wrote it. */
    @Test
    void anOutcomeWithItsStatesFieldsIsOne() {
        assertEquals(Optional.of(json(FAILED)), TerminationMessage.outcome(FAILED));
        assertEquals(Optional.of(json(FINISHED)), TerminationMessage.outcome(FINISHED));
        assertEquals(Optional.of(json(FAILED)), TerminationMessage.outcome(" " + FAILED + "\n"));
    }

    /** Operator D21: a value the schema's other rules refuse is still an outcome; the orchestrator checks them. */
    @Test
    void aReasonTheOperatorDoesNotKnowIsStillAnOutcome() {
        String unknown = FAILED.replace("claude_error", "a_reason_added_later");
        assertEquals(Optional.of(json(unknown)), TerminationMessage.outcome(unknown));
        String negative = FINISHED.replace("\"cost_usd\":0.25", "\"cost_usd\":-1");
        assertEquals(Optional.of(json(negative)), TerminationMessage.outcome(negative));
    }

    /** Operator D21 and R5: anything else is no outcome, and stays the message. */
    @Test
    void anythingElseIsNoOutcome() {
        for (String message : new String[] {
            null,
            "",
            "Traceback (most recent call last):\n  File \"worker.py\", line 1\nRuntimeError: boom",
            "version: 1\nstate: failed\nreason: setup\ndetail: x",
            // the kubelet keeps a message's last 4,096 bytes, so a cut message lost its start
            FAILED.substring(40),
            FAILED.replace("\"detail\":\"exit 1\"", "\"detail\":null"),
            FAILED.replace("\"reason\":\"claude_error\",", ""),
            FINISHED.replace("\"num_turns\":3", "\"num_turns\":null"),
            FINISHED.replace("\"session_id\":\"5f0c1c3e-9a4b-4c1e-8d2f-0a1b2c3d4e5f\",", ""),
            FAILED.replace("\"version\":1", "\"version\":2"),
            FAILED.replace("\"version\":1,", ""),
            FAILED.replace("\"state\":\"failed\",", ""),
            FAILED.replace("\"state\":\"failed\"", "\"state\":\"stopped\""),
            FAILED + " and then a log line",
            "[" + FAILED + "]",
            TerminationMessage.HUNG_MARKER,
        }) {
            assertEquals(Optional.empty(), TerminationMessage.outcome(message), message);
        }
    }

    /** Operator R15 and D21: the liveness probe's marker, surrounding whitespace aside, and nothing else. */
    @Test
    void theMarkerIsHung() {
        assertTrue(TerminationMessage.hung("{\"reason\":\"Hung\"}"));
        assertTrue(TerminationMessage.hung("{\"reason\":\"Hung\"}\n"));
        assertFalse(TerminationMessage.hung("{\"reason\": \"Hung\"}"));
        assertFalse(TerminationMessage.hung("Hung"));
        assertFalse(TerminationMessage.hung(""));
        assertFalse(TerminationMessage.hung(null));
        assertFalse(TerminationMessage.hung(FAILED));
    }
}
