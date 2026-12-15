package io.crichter.shibuiruntime.operator.reconciler;

import io.crichter.shibuiruntime.operator.sync.PlaybookAnswer;
import java.util.Objects;
import java.util.Optional;
import tools.jackson.core.JacksonException;
import tools.jackson.databind.DeserializationFeature;
import tools.jackson.databind.JsonNode;
import tools.jackson.databind.json.JsonMapper;

/**
 * The orchestrator's answer to the playbook call (operator R34, R35; contracts R23), read as the class generated from
 * `PlaybookAnswer`'s schema. jsonschema2pojo types each field that may be null as an untyped object, so the JSON types
 * of those fields are checked here: an answer whose `playbook_version` or `message` isn't a string or null isn't a
 * `PlaybookAnswer`. `ready` is read as Jackson reads the generated class, its scalar coercions included, as RunReply
 * reads `recorded`.
 *
 * @param ready R35: the files passed the orchestrator's checks
 * @param playbookVersion R35: the version of the playbook the orchestrator decides with for its name, null when none
 * @param message R35: the failed check's text, null when none
 */
record PlaybookReply(boolean ready, String playbookVersion, String message) {
    // JSON alone: an answer with anything after its first value isn't one
    private static final JsonMapper JSON = JsonMapper.builder()
            .enable(DeserializationFeature.FAIL_ON_TRAILING_TOKENS)
            .build();

    /** The answer, when `body` is a `PlaybookAnswer` of `version` 1; empty otherwise. */
    static Optional<PlaybookReply> read(String body) {
        PlaybookAnswer answer;
        try {
            JsonNode tree = JSON.readTree(Objects.requireNonNullElse(body, ""));
            if (tree == null || !tree.isObject()) {
                return Optional.empty();
            }
            answer = JSON.treeToValue(tree, PlaybookAnswer.class);
        } catch (JacksonException | IllegalArgumentException e) {
            return Optional.empty();
        }
        if (answer.getReady() == null || !Objects.equals(answer.getVersion(), 1)) {
            return Optional.empty();
        }
        if (!nullOrString(answer.getPlaybookVersion()) || !nullOrString(answer.getMessage())) {
            return Optional.empty();
        }
        return Optional.of(new PlaybookReply(
                answer.getReady(), (String) answer.getPlaybookVersion(), (String) answer.getMessage()));
    }

    private static boolean nullOrString(Object value) {
        return value == null || value instanceof String;
    }
}
