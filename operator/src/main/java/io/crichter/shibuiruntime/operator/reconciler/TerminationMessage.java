package io.crichter.shibuiruntime.operator.reconciler;

import io.crichter.shibuiruntime.operator.sync.JobOutcome;
import java.math.BigDecimal;
import java.util.Optional;
import tools.jackson.core.JacksonException;
import tools.jackson.databind.DeserializationFeature;
import tools.jackson.databind.JsonNode;
import tools.jackson.databind.json.JsonMapper;
import tools.jackson.databind.node.ObjectNode;

/**
 * What the worker container's terminated `message` holds (operator R5, R15, D21): the worker's outcome, the liveness
 * probe's marker, or else text, the end of its log.
 */
final class TerminationMessage {
    /** R15, D21: what the chart's liveness probe writes when it kills a hung worker (k8s R4). */
    static final String HUNG_MARKER = "{\"reason\":\"Hung\"}";

    // JSON alone: a message with anything after its first value is no outcome
    private static final JsonMapper JSON = JsonMapper.builder()
            .enable(DeserializationFeature.FAIL_ON_TRAILING_TOKENS)
            .build();

    private TerminationMessage() {}

    /**
     * D21: the message as the worker wrote it, when it is an outcome: a JSON object that reads as the generated
     * `JobOutcome`, with `version` 1, a `state`, and its state's fields (contracts D19). The schema's other rules, such
     * as a `reason` the operator doesn't know, are the orchestrator's to check (orchestrator R44).
     */
    static Optional<ObjectNode> outcome(String message) {
        if (message == null || message.isBlank()) {
            return Optional.empty();
        }
        JobOutcome outcome;
        JsonNode tree;
        try {
            tree = JSON.readTree(message);
            if (tree == null || !tree.isObject()) {
                return Optional.empty();
            }
            outcome = JSON.treeToValue(tree, JobOutcome.class);
        } catch (JacksonException | IllegalArgumentException e) {
            return Optional.empty();
        }
        if (!isOne(tree.get("version")) || outcome.getState() == null || !hasStateFields(outcome)) {
            return Optional.empty();
        }
        return Optional.of((ObjectNode) tree);
    }

    // D21: `version` 1 as the message has it, a JSON number equal to 1 (1, 1.0, 1e0), which the orchestrator's model
    // takes too; that model also takes `true`, which this refuses. The generated class's Integer would take 1.7 or "1"
    // for 1, which that model refuses
    private static boolean isOne(JsonNode version) {
        return version != null && version.isNumber() && version.decimalValue().compareTo(BigDecimal.ONE) == 0;
    }

    // contracts D19: `reason` and `detail` for a `failed`, `session_id`, `num_turns` and `duration_s` for a `finished`
    private static boolean hasStateFields(JobOutcome outcome) {
        return switch (outcome.getState()) {
            case FAILED -> outcome.getReason() != null && outcome.getDetail() != null;
            case FINISHED ->
                outcome.getSessionId() != null && outcome.getNumTurns() != null && outcome.getDurationS() != null;
        };
    }

    /** R15, D21: whether the message is the liveness probe's marker, surrounding whitespace aside. */
    static boolean hung(String message) {
        return message != null && HUNG_MARKER.equals(message.strip());
    }
}
