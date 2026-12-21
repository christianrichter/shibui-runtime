package io.crichter.shibuiruntime.operator.resource;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertFalse;
import static org.junit.jupiter.api.Assertions.assertNull;
import static org.junit.jupiter.api.Assertions.assertTrue;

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

/** Operator A9: a Workspace as the API server returns it (R37), and its committed definition (D37, R22), offline. */
class WorkspaceTest {
    private static final KubernetesSerialization SERIALIZATION = new KubernetesSerialization();
    private static final Path DEFINITION =
            Path.of("../charts/factory/crds/workspaces.shibui-runtime.crichter.io-v1.yml");

    // names, URLs and catalog entries no rule of the definition limits (D37): an entry with nested fields, a list, a
    // float, a bool and a null, kept whole
    private static final String WORKSPACE = """
            {"apiVersion": "shibui-runtime.crichter.io/v1alpha1", "kind": "Workspace",
             "metadata": {"name": "example", "generation": 2},
             "spec": {"repos": {"web-app": {"url": "https://github.com/example-org/web-app.git",
                                            "context": ["shared-lib", "style-guide"]},
                                "Not A Name!": {"url": "", "mcpServers": ["docs-search"]}},
                      "contextRepos": {"style-guide": {"url": "not a url"}},
                      "mcpServers": {"docs-search": {"type": "stdio", "command": "npx", "args": ["-y", "x"],
                                                     "env": {"TOKEN": "${DOCS_TOKEN}"}, "timeout": 2.5,
                                                     "enabled": true, "note": null,
                                                     "nested": {"deeper": [1, {"x": "y"}]}},
                                     "empty": {}},
                      "rules": "- **Run the checks.**\\n"},
             "status": {"version": "%s", "repos": 2, "contextRepos": 1, "mcpServers": 2, "observedGeneration": 2,
                        "conditions": [{"type": "Ready", "status": "True", "reason": "Checked", "message": "",
                                        "lastTransitionTime": "2026-12-21T10:00:00Z", "observedGeneration": 2}]}}
            """.formatted("a".repeat(64));

    @Test
    void aWorkspaceKeepsItsCatalogWhole() {
        Workspace workspace = SERIALIZATION.unmarshal(WORKSPACE, Workspace.class);
        assertEquals(
                List.of("web-app", "Not A Name!"),
                List.copyOf(workspace.getSpec().getRepos().keySet()));
        assertEquals(
                List.of("shared-lib", "style-guide"),
                workspace.getSpec().getRepos().get("web-app").getContext());
        assertNull(workspace.getSpec().getRepos().get("web-app").getMcpServers());
        assertEquals(
                "not a url",
                workspace.getSpec().getContextRepos().get("style-guide").getUrl());
        assertEquals(
                SERIALIZATION.unmarshal(WORKSPACE, JsonNode.class).path("spec").path("mcpServers"),
                SERIALIZATION.unmarshal(SERIALIZATION.asJson(workspace.getSpec().getMcpServers()), JsonNode.class));
        assertEquals(
                List.of(2, 1, 2),
                List.of(
                        workspace.getStatus().getRepos(),
                        workspace.getStatus().getContextRepos(),
                        workspace.getStatus().getMcpServers()));
        assertEquals(
                SERIALIZATION.unmarshal(WORKSPACE, JsonNode.class),
                SERIALIZATION.unmarshal(SERIALIZATION.asJson(workspace), JsonNode.class));
        assertNull(SERIALIZATION
                .unmarshal("{\"spec\": {\"repos\": {}}}", Workspace.class)
                .getStatus());
    }

    /**
     * D37, R37: the spec's fields with their JSON types and required fields, `mcpServers`'s values each an object kept
     * whole under x-kubernetes-preserve-unknown-fields, and no other rule: no x-kubernetes-validations, pattern,
     * minimum, maximum, length or enum anywhere.
     */
    @Test
    void theDefinitionHoldsR37sFieldsAndNoRule() throws IOException {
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
        assertEquals(List.of("spec"), schema.getRequired());
        JSONSchemaProps spec = schema.getProperties().get("spec");
        assertEquals(List.of("repos"), spec.getRequired());
        assertEquals(json("""
                        {"type": "object", "additionalProperties": {"type": "object", "required": ["url"],
                          "properties": {"url": {"type": "string"},
                                         "context": {"type": "array", "items": {"type": "string"}},
                                         "mcpServers": {"type": "array", "items": {"type": "string"}}}}}
                        """), json(SERIALIZATION.asJson(spec.getProperties().get("repos"))));
        assertEquals(json("""
                        {"type": "object", "additionalProperties": {"type": "object", "required": ["url"],
                          "properties": {"url": {"type": "string"}}}}
                        """), json(SERIALIZATION.asJson(spec.getProperties().get("contextRepos"))));
        JSONSchemaProps catalog = spec.getProperties().get("mcpServers");
        assertEquals(json("""
                        {"type": "object", "additionalProperties": {"type": "object",
                                                                     "x-kubernetes-preserve-unknown-fields": true}}
                        """), json(SERIALIZATION.asJson(catalog)));
        assertNull(catalog.getXKubernetesPreserveUnknownFields());
        assertEquals("string", spec.getProperties().get("rules").getType());
        assertEquals(
                List.of("contextRepos", "mcpServers", "repos", "rules"),
                List.copyOf(spec.getProperties().keySet()));
        String text = Files.readString(DEFINITION);
        for (String rule : List.of(
                "x-kubernetes-validations",
                "pattern",
                "minimum",
                "maximum",
                "minLength",
                "maxLength",
                "minItems",
                "maxItems",
                "minProperties",
                "maxProperties",
                "enum")) {
            assertFalse(text.contains(rule), rule);
        }
        assertTrue(text.contains("x-kubernetes-preserve-unknown-fields: true"));
    }

    private static JsonNode json(String text) {
        return SERIALIZATION.unmarshal(text, JsonNode.class);
    }
}
