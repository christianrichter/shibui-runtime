package io.crichter.shibuiruntime.operator.resource;

import io.fabric8.crd.generator.annotation.AdditionalPrinterColumn;
import io.fabric8.generator.annotation.Required;
import io.fabric8.generator.annotation.ValidationRule;
import io.fabric8.kubernetes.api.model.Namespaced;
import io.fabric8.kubernetes.client.CustomResource;
import io.fabric8.kubernetes.model.annotation.Group;
import io.fabric8.kubernetes.model.annotation.ShortNames;
import io.fabric8.kubernetes.model.annotation.Version;

/**
 * A task (operator D27, R23), named after the task's ID, which the run controller sends to the orchestrator and whose
 * FactoryJobs it creates (D26, R25 to R31). Its definition in charts/factory/crds/ is generated from this class and the
 * classes of its spec and status (R22, `make operator-crd`), with the rule on its name below (O5) and its spec's.
 */
@Group("shibui-runtime.crichter.io")
@Version("v1alpha1")
@ShortNames("pbr")
@ValidationRule(value = PlaybookRun.NAME_RULE, message = PlaybookRun.NAME_MESSAGE)
@AdditionalPrinterColumn(name = "Playbook", jsonPath = ".spec.playbook")
@AdditionalPrinterColumn(name = "Repo", jsonPath = ".spec.repo")
@AdditionalPrinterColumn(name = "Phase", jsonPath = ".status.phase")
@AdditionalPrinterColumn(name = "Step", jsonPath = ".status.playbookPhase")
@AdditionalPrinterColumn(name = "Cost", jsonPath = ".status.costUsd", type = AdditionalPrinterColumn.Type.NUMBER)
@AdditionalPrinterColumn(
        name = "Age",
        jsonPath = ".metadata.creationTimestamp",
        type = AdditionalPrinterColumn.Type.DATE)
public class PlaybookRun extends CustomResource<PlaybookRunSpec, PlaybookRunStatus> implements Namespaced {
    /** D27, R23, R24: a run's and a message's name, a UUID in its lower-case form. */
    public static final String NAME_RULE =
            "self.metadata.name.matches('^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$')";

    public static final String NAME_MESSAGE = "the name must be a UUID in its lower-case form";
    /** D27: the spec can't change after the resource's creation. */
    public static final String SPEC_RULE = "self == oldSelf";

    public static final String SPEC_MESSAGE = "the spec can't change after the creation";
    private static final long serialVersionUID = 1L;

    /** R23, contracts R22: required, so that a run the API server took always has its `playbook`. */
    @Override
    @Required
    public PlaybookRunSpec getSpec() {
        return super.getSpec();
    }
}
