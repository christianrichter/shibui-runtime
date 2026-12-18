package io.crichter.shibuiruntime.operator.reconciler;

import static org.junit.jupiter.api.Assertions.assertAll;
import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertFalse;
import static org.junit.jupiter.api.Assertions.assertTrue;

import io.fabric8.kubernetes.client.utils.KubernetesSerialization;
import java.util.Optional;
import java.util.stream.Stream;
import org.junit.jupiter.api.Test;
import tools.jackson.databind.node.ObjectNode;

/** Operator A5: what a worker container's terminated `message` is (R5, R15, D21). */
class TerminationMessageTest {
    private static final KubernetesSerialization SERIALIZATION = new KubernetesSerialization();
    static final String FAILED = """
            {"version":1,"state":"failed","reason":"claude_error","detail":"exit 1","session_id":null,\
            "cost_usd":null,"own_cost_usd":null,"num_turns":null,"duration_s":null,"warnings":[],\
            "claude_version":"2.1.3","result_sha256":null}""";
    static final String FINISHED = """
            {"version":1,"state":"finished","reason":null,"detail":null,\
            "session_id":"5f0c1c3e-9a4b-4c1e-8d2f-0a1b2c3d4e5f","cost_usd":0.25,"own_cost_usd":0.25,"num_turns":3,\
            "duration_s":12.5,"warnings":[],"claude_version":"2.1.3","result_sha256":"%s"}""".formatted("a".repeat(64));

    private static ObjectNode json(String text) {
        return SERIALIZATION.unmarshal(text, ObjectNode.class);
    }

    /** Operator D21 and contracts D19: a `failed` and a `finished` outcome as the worker writes them, and padded. */
    @Test
    void anOutcomeWithItsStatesFieldsIsOne() {
        assertEquals(Optional.of(json(FAILED)), TerminationMessage.outcome(FAILED));
        assertEquals(Optional.of(json(FINISHED)), TerminationMessage.outcome(FINISHED));
        assertEquals(Optional.of(json(FAILED)), TerminationMessage.outcome(" " + FAILED + "\n"));
    }

    /**
     * Operator D21, contracts D19 and R9: the outcome of a worker from before `artifact_keys` went, which still holds
     * them, is one, as the worker wrote it.
     */
    @Test
    void anOlderWorkersOutcomeWithArtifactKeysIsOne() {
        String older = FINISHED.replace(
                "\"warnings\":[]", "\"artifact_keys\":[\"artifacts/t/j/result.json\"],\"warnings\":[]");
        assertTrue(older.contains("artifact_keys"));
        assertEquals(Optional.of(json(older)), TerminationMessage.outcome(older));
    }

    /** Operator D21: an outcome whose `reason` the operator doesn't know, and one whose cost is negative. */
    @Test
    void aReasonTheOperatorDoesNotKnowIsStillAnOutcome() {
        String unknown = FAILED.replace("claude_error", "a_reason_added_later");
        assertEquals(Optional.of(json(unknown)), TerminationMessage.outcome(unknown));
        String negative = FINISHED.replace("\"cost_usd\":0.25", "\"cost_usd\":-1");
        assertEquals(Optional.of(json(negative)), TerminationMessage.outcome(negative));
    }

    /**
     * Operator D21 and R5: a log's end, YAML, a cut message, outcomes without a state's field, other versions, no state
     * or another, trailing text, an array, and the marker.
     */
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
            FINISHED.replace("\"duration_s\":12.5", "\"duration_s\":null"),
            FINISHED.replace("\"duration_s\":12.5,", ""),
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

    /** Operator D21: `version` as 1.0, and as values the generated class would read as 1 (1.7, "1"), true and [1]. */
    @Test
    void aVersionThatIsNotTheNumber1IsNoOutcome() {
        String asFloat = FAILED.replace("\"version\":1", "\"version\":1.0");
        assertEquals(Optional.of(json(asFloat)), TerminationMessage.outcome(asFloat));
        assertAll(Stream.of("1.7", "\"1\"", "true", "[1]")
                .map(version -> FAILED.replace("\"version\":1", "\"version\":" + version))
                .map(message -> () -> assertEquals(Optional.empty(), TerminationMessage.outcome(message), message)));
    }

    /** Operator R15 and D21: the marker, with a newline after it, with a space inside, and other messages. */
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
