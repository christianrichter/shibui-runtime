package io.crichter.shibuiruntime.operator.resource;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertNull;

import io.fabric8.kubernetes.api.model.apiextensions.v1.CustomResourceDefinition;
import io.fabric8.kubernetes.api.model.apiextensions.v1.JSONSchemaProps;
import io.fabric8.kubernetes.client.utils.KubernetesSerialization;
import java.io.IOException;
import java.io.InputStream;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.List;
import org.junit.jupiter.api.Test;
import tools.jackson.databind.JsonNode;

/** Operator A8: a Playbook as the API server returns it (R32), and its committed definition (D32), offline. */
class PlaybookTest {
    private static final KubernetesSerialization SERIALIZATION = new KubernetesSerialization();
    private static final Path DEFINITION =
            Path.of("../charts/factory/crds/playbooks.shibui-runtime.crichter.io-v1.yml");

    // file names and texts no rule of the definition limits (D32): a dot file, dots, a slash, an empty text
    private static final String PLAYBOOK = """
            {"apiVersion": "shibui-runtime.crichter.io/v1alpha1", "kind": "Playbook",
             "metadata": {"name": "summarize", "generation": 2},
             "spec": {"files": {"playbook.md": "---\\nphases: [run]\\n---\\nThe prose.\\n", ".hidden": "",
                                "a.b/c": "x", "job.schema.json": "{\\"type\\": \\"object\\"}"}},
             "status": {"version": "%s", "observedGeneration": 2,
                        "conditions": [{"type": "Ready", "status": "True", "reason": "Checked", "message": "",
                                        "lastTransitionTime": "2026-12-15T10:00:00Z", "observedGeneration": 2}]}}
            """.formatted("a".repeat(64));

    @Test
    void aPlaybookKeepsItsFilesAsAMap() {
        Playbook playbook = SERIALIZATION.unmarshal(PLAYBOOK, Playbook.class);
        assertEquals(
                List.of("playbook.md", ".hidden", "a.b/c", "job.schema.json"),
                List.copyOf(playbook.getSpec().getFiles().keySet()));
        assertEquals("", playbook.getSpec().getFiles().get(".hidden"));
        assertEquals("a".repeat(64), playbook.getStatus().getVersion());
        assertEquals(2L, playbook.getStatus().getObservedGeneration());
        assertEquals("Checked", playbook.getStatus().getConditions().getFirst().getReason());
        assertEquals(
                SERIALIZATION.unmarshal(PLAYBOOK, JsonNode.class),
                SERIALIZATION.unmarshal(SERIALIZATION.asJson(playbook), JsonNode.class));
        assertNull(SERIALIZATION
                .unmarshal("{\"spec\": {\"files\": {}}}", Playbook.class)
                .getStatus());
    }

    /**
     * D32, R32: `spec.files`, required, an object of strings, and no rule on the name, the keys or the size: no
     * `x-kubernetes-validations` anywhere and no other constraint on `files`.
     */
    @Test
    void theDefinitionHoldsNoRule() throws IOException {
        JSONSchemaProps schema;
        try (InputStream in = Files.newInputStream(DEFINITION)) {
            schema = SERIALIZATION
                    .unmarshal(in, CustomResourceDefinition.class)
                    .getSpec()
                    .getVersions()
                    .getFirst()
                    .getSchema()
                    .getOpenAPIV3Schema();
        }
        JSONSchemaProps spec = schema.getProperties().get("spec");
        assertEquals(List.of(), schema.getXKubernetesValidations());
        assertEquals(List.of(), spec.getXKubernetesValidations());
        assertEquals(List.of("files"), spec.getRequired());
        JSONSchemaProps files = spec.getProperties().get("files");
        assertEquals("object", files.getType());
        assertEquals("string", files.getAdditionalProperties().getSchema().getType());
        assertEquals(
                SERIALIZATION.unmarshal(
                        "{\"type\": \"object\", \"additionalProperties\": {\"type\": \"string\"}}", JsonNode.class),
                SERIALIZATION.unmarshal(SERIALIZATION.asJson(files), JsonNode.class));
    }
}
