package io.crichter.shibuiruntime.operator.reconciler;

import io.crichter.shibuiruntime.operator.sync.WorkspaceAnswer;
import java.util.Objects;
import java.util.Optional;
import tools.jackson.core.JacksonException;
import tools.jackson.databind.DeserializationFeature;
import tools.jackson.databind.JsonNode;
import tools.jackson.databind.json.JsonMapper;

/**
 * The orchestrator's answer to the workspace call (operator R39, R40; contracts R24), read as the class generated from
 * `WorkspaceAnswer`'s schema. jsonschema2pojo types each field that may be null as an untyped object, so the JSON types
 * of those fields are checked here: an answer whose `workspace_version` or `message` isn't a string or null, or whose
 * `repos`, `context_repos` or `mcp_servers` isn't a JSON integer that fits an int or null, isn't a `WorkspaceAnswer`.
 * `ready` is read as Jackson reads the generated class, as PlaybookReply reads it.
 *
 * @param ready R40: the spec passed the orchestrator's check
 * @param workspaceVersion R40: the version of the workspace the orchestrator decides with for its name, null when none
 * @param message R40: the check's text, null when none
 * @param repos R40: the number of that version's targets, null when no version is in use
 * @param contextRepos R40: the number of that version's context repos, null when no version is in use
 * @param mcpServers R40: the number of that version's catalog entries, null when no version is in use
 */
record WorkspaceReply(
        boolean ready,
        String workspaceVersion,
        String message,
        Integer repos,
        Integer contextRepos,
        Integer mcpServers) {
    // JSON alone: an answer with anything after its first value isn't one
    private static final JsonMapper JSON = JsonMapper.builder()
            .enable(DeserializationFeature.FAIL_ON_TRAILING_TOKENS)
            .build();

    /** The answer, when `body` is a `WorkspaceAnswer` of `version` 1; empty otherwise. */
    static Optional<WorkspaceReply> read(String body) {
        WorkspaceAnswer answer;
        try {
            JsonNode tree = JSON.readTree(Objects.requireNonNullElse(body, ""));
            if (tree == null || !tree.isObject()) {
                return Optional.empty();
            }
            answer = JSON.treeToValue(tree, WorkspaceAnswer.class);
        } catch (JacksonException | IllegalArgumentException e) {
            return Optional.empty();
        }
        if (answer.getReady() == null || !Objects.equals(answer.getVersion(), 1)) {
            return Optional.empty();
        }
        if (!nullOr(answer.getWorkspaceVersion(), String.class)
                || !nullOr(answer.getMessage(), String.class)
                || !nullOr(answer.getRepos(), Integer.class)
                || !nullOr(answer.getContextRepos(), Integer.class)
                || !nullOr(answer.getMcpServers(), Integer.class)) {
            return Optional.empty();
        }
        return Optional.of(new WorkspaceReply(
                answer.getReady(),
                (String) answer.getWorkspaceVersion(),
                (String) answer.getMessage(),
                (Integer) answer.getRepos(),
                (Integer) answer.getContextRepos(),
                (Integer) answer.getMcpServers()));
    }

    private static boolean nullOr(Object value, Class<?> type) {
        return value == null || type.isInstance(value);
    }
}
