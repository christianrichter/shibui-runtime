package io.crichter.shibuiruntime.operator.resource;

import io.fabric8.crd.generator.annotation.AdditionalPrinterColumn;
import io.fabric8.generator.annotation.Required;
import io.fabric8.kubernetes.api.model.Namespaced;
import io.fabric8.kubernetes.client.CustomResource;
import io.fabric8.kubernetes.model.annotation.Group;
import io.fabric8.kubernetes.model.annotation.ShortNames;
import io.fabric8.kubernetes.model.annotation.Version;

/**
 * A workspace's playbook (operator D32, R32), named like the playbook, which the playbook controller sends to the
 * orchestrator and whose status it writes from the answer (D33 to D35, R33 to R36). Its definition in
 * charts/factory/crds/ is generated from this class and the classes of its spec and status (R22, `make operator-crd`),
 * with no rule on its name, its keys or its size (D32).
 */
@Group("shibui-runtime.crichter.io")
@Version("v1alpha1")
@ShortNames("pb")
@AdditionalPrinterColumn(name = "Ready", jsonPath = ".status.conditions[?(@.type==\"Ready\")].status")
@AdditionalPrinterColumn(name = "Version", jsonPath = ".status.version")
@AdditionalPrinterColumn(
        name = "Age",
        jsonPath = ".metadata.creationTimestamp",
        type = AdditionalPrinterColumn.Type.DATE)
public class Playbook extends CustomResource<PlaybookSpec, PlaybookStatus> implements Namespaced {
    private static final long serialVersionUID = 1L;

    /** R32, contracts R23: required, so that a Playbook the API server took always has its `files`. */
    @Override
    @Required
    public PlaybookSpec getSpec() {
        return super.getSpec();
    }
}
