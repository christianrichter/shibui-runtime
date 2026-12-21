package io.crichter.shibuiruntime.operator.reconciler;

import io.crichter.shibuiruntime.operator.sync.FactoryJobToCreate;
import io.crichter.shibuiruntime.operator.sync.MessageVerdict;
import io.crichter.shibuiruntime.operator.sync.RunAnswer;
import java.util.ArrayList;
import java.util.List;
import java.util.Objects;
import java.util.Optional;
import java.util.Set;
import tools.jackson.core.JacksonException;
import tools.jackson.databind.DeserializationFeature;
import tools.jackson.databind.JsonNode;
import tools.jackson.databind.json.JsonMapper;
import tools.jackson.databind.node.ObjectNode;

/**
 * The orchestrator's answer to the run call (operator R27 to R29; contracts R22), read as the class generated from
 * `RunAnswer`'s schema. jsonschema2pojo types each field that may be null as an untyped object, so the JSON types of
 * those fields are checked here: an answer whose `state` isn't one of the five task states, or whose `refused`,
 * `phase`, `question`, `cost_usd`, `workspace` or a verdict's `reason` has another type, isn't a `RunAnswer`. The typed
 * fields are read as Jackson reads the generated class, its scalar coercions included (a `recorded` of `0` reads as
 * false, a `name` of `5` as "5"). Each `job` to create is taken as the JSON tree it came as (R28), never rebuilt from a
 * Java class.
 *
 * @param recorded R29: the record holds the run's task, or a call saying `deleted` was recorded
 * @param refused a refused run's reason, null otherwise
 * @param state the task's state, null when the answer has none
 * @param verdicts the verdicts on the messages the call brought
 * @param creates the FactoryJobs to create, each with its name and its `job`
 * @param workspace R42: the name of the task's workspace, the run's label, null when the answer has none
 */
record RunReply(
        boolean recorded,
        String refused,
        String state,
        String phase,
        String question,
        Double costUsd,
        boolean deciding,
        List<Verdict> verdicts,
        List<ToCreate> creates,
        String workspace) {

    /** R29: a message's verdict, `accepted` or `refused`, and a refusal's reason. */
    record Verdict(String name, boolean accepted, String reason) {}

    /** R28: a FactoryJob to create, its name and its `job`, the stored `ClaudeJob`. */
    record ToCreate(String name, ObjectNode job) {}

    /** The task's states (contracts `TaskState`). */
    static final Set<String> STATES = Set.of("running", "waiting", "done", "failed", "cancelled");

    // JSON alone: an answer with anything after its first value isn't one
    private static final JsonMapper JSON = JsonMapper.builder()
            .enable(DeserializationFeature.FAIL_ON_TRAILING_TOKENS)
            .build();

    /** The answer, when `body` is a `RunAnswer` of `version` 1; empty otherwise. */
    static Optional<RunReply> read(String body) {
        JsonNode tree;
        RunAnswer answer;
        try {
            tree = JSON.readTree(Objects.requireNonNullElse(body, ""));
            if (tree == null || !tree.isObject()) {
                return Optional.empty();
            }
            answer = JSON.treeToValue(tree, RunAnswer.class);
        } catch (JacksonException | IllegalArgumentException e) {
            return Optional.empty();
        }
        if (answer.getRecorded() == null || !Objects.equals(answer.getVersion(), 1)) {
            return Optional.empty();
        }
        Object state = answer.getState();
        if (state != null && !(state instanceof String text && STATES.contains(text))) {
            return Optional.empty();
        }
        if (!nullOr(answer.getCostUsd(), Number.class)
                || !nullOr(answer.getRefused(), String.class)
                || !nullOr(answer.getPhase(), String.class)
                || !nullOr(answer.getQuestion(), String.class)
                || !nullOr(answer.getWorkspace(), String.class)) {
            return Optional.empty();
        }
        List<Verdict> verdicts = new ArrayList<>();
        for (MessageVerdict verdict : Objects.requireNonNullElse(answer.getMessages(), List.<MessageVerdict>of())) {
            if (verdict == null
                    || verdict.getName() == null
                    || verdict.getVerdict() == null
                    || !nullOr(verdict.getReason(), String.class)) {
                return Optional.empty();
            }
            verdicts.add(
                    new Verdict(verdict.getName(), verdict.getVerdict() == MessageVerdict.Verdict.ACCEPTED, (String)
                            verdict.getReason()));
        }
        List<FactoryJobToCreate> toCreate =
                Objects.requireNonNullElse(answer.getFactoryJobs(), List.<FactoryJobToCreate>of());
        List<ToCreate> creates = new ArrayList<>();
        for (int i = 0; i < toCreate.size(); i++) {
            JsonNode job = tree.path("factory_jobs").path(i).path("job");
            if (toCreate.get(i) == null || toCreate.get(i).getName() == null || !(job instanceof ObjectNode object)) {
                return Optional.empty();
            }
            creates.add(new ToCreate(toCreate.get(i).getName(), object));
        }
        return Optional.of(new RunReply(
                answer.getRecorded(),
                (String) answer.getRefused(),
                (String) state,
                (String) answer.getPhase(),
                (String) answer.getQuestion(),
                answer.getCostUsd() == null ? null : ((Number) answer.getCostUsd()).doubleValue(),
                Boolean.TRUE.equals(answer.getDeciding()),
                List.copyOf(verdicts),
                List.copyOf(creates),
                (String) answer.getWorkspace()));
    }

    private static boolean nullOr(Object value, Class<?> type) {
        return value == null || type.isInstance(value);
    }
}
