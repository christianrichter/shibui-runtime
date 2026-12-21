package io.crichter.shibuiruntime.operator.resource;

import io.fabric8.crd.generator.annotation.AdditionalPrinterColumn;
import io.fabric8.generator.annotation.Required;
import io.fabric8.kubernetes.api.model.Namespaced;
import io.fabric8.kubernetes.client.CustomResource;
import io.fabric8.kubernetes.model.annotation.Group;
import io.fabric8.kubernetes.model.annotation.ShortNames;
import io.fabric8.kubernetes.model.annotation.Version;

/**
 * A deployment's workspace (operator D37, R37), named like the workspace: its target repos, its context repos, its MCP
 * catalog and its rules, which the workspace controller sends to the orchestrator and whose status it writes from the
 * answer (D38, R38 to R41). Its definition in charts/factory/crds/ is generated from this class and the classes of its
 * spec and status (R22, `make operator-crd`), with its required fields and no other rule (D37).
 */
@Group("shibui-runtime.crichter.io")
@Version("v1alpha1")
@ShortNames("ws")
@AdditionalPrinterColumn(name = "Ready", jsonPath = ".status.conditions[?(@.type==\"Ready\")].status")
@AdditionalPrinterColumn(name = "Repos", jsonPath = ".status.repos", type = AdditionalPrinterColumn.Type.INTEGER)
@AdditionalPrinterColumn(
        name = "Context",
        jsonPath = ".status.contextRepos",
        type = AdditionalPrinterColumn.Type.INTEGER)
@AdditionalPrinterColumn(name = "MCP", jsonPath = ".status.mcpServers", type = AdditionalPrinterColumn.Type.INTEGER)
@AdditionalPrinterColumn(name = "Version", jsonPath = ".status.version")
@AdditionalPrinterColumn(
        name = "Age",
        jsonPath = ".metadata.creationTimestamp",
        type = AdditionalPrinterColumn.Type.DATE)
public class Workspace extends CustomResource<WorkspaceSpec, WorkspaceStatus> implements Namespaced {
    private static final long serialVersionUID = 1L;

    /** R37, contracts R24: required, so that a Workspace the API server took always has its `repos`. */
    @Override
    @Required
    public WorkspaceSpec getSpec() {
        return super.getSpec();
    }
}
