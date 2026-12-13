package io.crichter.shibuiruntime.operator.resource;

import io.fabric8.crd.generator.annotation.AdditionalPrinterColumn;
import io.fabric8.generator.annotation.ValidationRule;
import io.fabric8.kubernetes.api.model.Namespaced;
import io.fabric8.kubernetes.client.CustomResource;
import io.fabric8.kubernetes.model.annotation.Group;
import io.fabric8.kubernetes.model.annotation.ShortNames;
import io.fabric8.kubernetes.model.annotation.Version;

/**
 * A reply, an approval or a cancel to a PlaybookRun (operator D27, R24), named after the message's ID, which the run
 * controller sends with its run's call (R27). Its definition in charts/factory/crds/ is generated from this class and
 * the classes of its spec and status (R22, `make operator-crd`), with the rule on its name below (O5) and its spec's.
 */
@Group("shibui-runtime.crichter.io")
@Version("v1alpha1")
@ShortNames("rmsg")
@ValidationRule(value = PlaybookRun.NAME_RULE, message = PlaybookRun.NAME_MESSAGE)
@AdditionalPrinterColumn(name = "Run", jsonPath = ".spec.run")
@AdditionalPrinterColumn(name = "Type", jsonPath = ".spec.type")
@AdditionalPrinterColumn(name = "Phase", jsonPath = ".status.phase")
@AdditionalPrinterColumn(
        name = "Age",
        jsonPath = ".metadata.creationTimestamp",
        type = AdditionalPrinterColumn.Type.DATE)
public class RunMessage extends CustomResource<RunMessageSpec, RunMessageStatus> implements Namespaced {
    private static final long serialVersionUID = 1L;
}
