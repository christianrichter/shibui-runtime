package io.crichter.shibuiruntime.operator.resource;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertNull;

import io.fabric8.kubernetes.api.model.apiextensions.v1.CustomResourceDefinition;
import io.fabric8.kubernetes.api.model.apiextensions.v1.JSONSchemaProps;
import io.fabric8.kubernetes.api.model.apiextensions.v1.ValidationRule;
import io.fabric8.kubernetes.client.utils.KubernetesSerialization;
import java.io.IOException;
import java.io.InputStream;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.List;
import org.junit.jupiter.api.Test;
import tools.jackson.databind.JsonNode;

/**
 * Operator A7: a PlaybookRun and a RunMessage as the API server returns them (R23, R24), and the rules of their
 * committed definitions (D27, O5), which the mock server doesn't run.
 */
class PlaybookRunTest {
    private static final KubernetesSerialization SERIALIZATION = new KubernetesSerialization();
    private static final Path CRDS = Path.of("../charts/factory/crds");

    // a template with fields the operator doesn't know: nested objects, a float, a null, arrays
    private static final String TEMPLATE = """
            {"limits": {"timeout_s": 600, "max_budget_usd": 2.5}, "model": null,
             "tools": {"allowed_tools": ["Read", "Grep"]}, "added_later": {"nested": [1, "two", null]}}
            """;

    private static final String FILES = """
            [{"name": "notes.md", "key": "inputs/a/b/notes.md", "sha256": "%s", "bytes": 3000000000}]
            """.formatted("a".repeat(64));

    private static final String RUN = """
            {"apiVersion": "shibui-runtime.crichter.io/v1alpha1", "kind": "PlaybookRun",
             "metadata": {"name": "00000000-0000-4000-8000-000000000001"},
             "spec": {"playbook": "job", "repo": "runtime", "ref": "master", "prompt": "Say hello.", "template": %s,
                      "linearIssue": "ABC-1", "source": "kubectl", "files": %s},
             "status": {"phase": "Waiting", "playbookPhase": "review", "question": "Merge it?", "costUsd": 1.25,
                        "observedGeneration": 1}}
            """.formatted(TEMPLATE, FILES);

    private static final String MESSAGE = """
            {"apiVersion": "shibui-runtime.crichter.io/v1alpha1", "kind": "RunMessage",
             "metadata": {"name": "00000000-0000-4000-8000-000000000002"},
             "spec": {"run": "00000000-0000-4000-8000-000000000001", "type": "cancel", "text": "stop",
                      "approved": false, "files": %s, "source": "kubectl"},
             "status": {"phase": "Refused", "reason": "already cancelled"}}
            """.formatted(FILES);

    @Test
    void aRunKeepsItsTemplateWholeAndItsFiles() {
        PlaybookRun run = SERIALIZATION.unmarshal(RUN, PlaybookRun.class);
        PlaybookRunSpec spec = run.getSpec();
        assertEquals(
                List.of("job", "runtime", "master", "Say hello.", "ABC-1", "kubectl"),
                List.of(
                        spec.getPlaybook(),
                        spec.getRepo(),
                        spec.getRef(),
                        spec.getPrompt(),
                        spec.getLinearIssue(),
                        spec.getSource()));
        assertEquals(SERIALIZATION.unmarshal(TEMPLATE, JsonNode.class), spec.getTemplate());
        assertEquals(3_000_000_000L, spec.getFiles().getFirst().getBytes());
        assertEquals(1.25, run.getStatus().getCostUsd());
        assertEquals("Waiting", run.getStatus().getPhase());

        // written as it was read, read again as JSON, so that a number's node type (int or long) doesn't count
        JsonNode written = SERIALIZATION.unmarshal(SERIALIZATION.asJson(run), JsonNode.class);
        assertEquals(SERIALIZATION.unmarshal(RUN, JsonNode.class), written);
    }

    @Test
    void aMessageHasItsTypeAndItsVerdict() {
        RunMessage message = SERIALIZATION.unmarshal(MESSAGE, RunMessage.class);
        assertEquals(RunMessageType.cancel, message.getSpec().getType());
        assertEquals("00000000-0000-4000-8000-000000000001", message.getSpec().getRun());
        assertEquals(false, message.getSpec().getApproved());
        assertEquals("Refused", message.getStatus().getPhase());
        assertEquals(
                SERIALIZATION.unmarshal(MESSAGE, JsonNode.class),
                SERIALIZATION.unmarshal(SERIALIZATION.asJson(message), JsonNode.class));

        RunMessage reply =
                SERIALIZATION.unmarshal("{\"spec\": {\"run\": \"r\", \"type\": \"reply\"}}", RunMessage.class);
        assertEquals(RunMessageType.reply, reply.getSpec().getType());
        assertNull(reply.getStatus());
    }

    private static JSONSchemaProps schema(String file) throws IOException {
        try (InputStream in = Files.newInputStream(CRDS.resolve(file))) {
            CustomResourceDefinition definition = SERIALIZATION.unmarshal(in, CustomResourceDefinition.class);
            return definition.getSpec().getVersions().getFirst().getSchema().getOpenAPIV3Schema();
        }
    }

    private static List<String> rules(List<ValidationRule> validations) {
        return validations.stream().map(ValidationRule::getRule).toList();
    }

    /**
     * D27, R23, R24, O5: both definitions carry the spec's `self == oldSelf` on `spec`, and the name rule at the root of
     * the schema, where fabric8's generator writes a rule on the resource's class ("as found").
     */
    @Test
    void bothDefinitionsHoldTheSpecsRuleAndTheNameRule() throws IOException {
        for (String file : List.of(
                "playbookruns.shibui-runtime.crichter.io-v1.yml", "runmessages.shibui-runtime.crichter.io-v1.yml")) {
            JSONSchemaProps schema = schema(file);
            assertEquals(List.of(PlaybookRun.NAME_RULE), rules(schema.getXKubernetesValidations()), file);
            assertEquals(
                    List.of(PlaybookRun.SPEC_RULE),
                    rules(schema.getProperties().get("spec").getXKubernetesValidations()),
                    file);
            // decision 7: no enum on a status phase
            assertEquals(
                    List.of(),
                    schema.getProperties()
                            .get("status")
                            .getProperties()
                            .get("phase")
                            .getEnum(),
                    file);
        }
    }

    /** D27: the name rule's pattern takes a lower-case UUID alone. */
    @Test
    void theNameRuleTakesALowerCaseUuidAlone() {
        String pattern = PlaybookRun.NAME_RULE.substring(
                PlaybookRun.NAME_RULE.indexOf('\'') + 1, PlaybookRun.NAME_RULE.lastIndexOf('\''));
        assertEquals(true, "5b0c2a1e-0d4f-4a7b-9c3e-0123456789ab".matches(pattern));
        for (String name :
                List.of("5B0C2A1E-0D4F-4A7B-9C3E-0123456789AB", "my-run", "5b0c2a1e0d4f4a7b9c3e0123456789ab", "")) {
            assertEquals(false, name.matches(pattern), name);
        }
    }
}
