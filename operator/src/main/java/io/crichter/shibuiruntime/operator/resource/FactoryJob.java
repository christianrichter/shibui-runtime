package io.crichter.shibuiruntime.operator.resource;

import io.fabric8.crd.generator.annotation.AdditionalPrinterColumn;
import io.fabric8.kubernetes.api.model.Namespaced;
import io.fabric8.kubernetes.client.CustomResource;
import io.fabric8.kubernetes.model.annotation.Group;
import io.fabric8.kubernetes.model.annotation.ShortNames;
import io.fabric8.kubernetes.model.annotation.Version;

/**
 * A job attempt the operator runs (operator D2, D4, R4, R5). Its definition in charts/factory/crds/ is generated from
 * this class and the classes of its spec and status (R22, `make operator-crd`).
 */
@Group("shibui-runtime.crichter.io")
@Version("v1alpha1")
@ShortNames("fj")
@AdditionalPrinterColumn(name = "Task", jsonPath = ".spec.taskId")
@AdditionalPrinterColumn(name = "Job", jsonPath = ".spec.jobId")
@AdditionalPrinterColumn(name = "Attempt", jsonPath = ".spec.attempt", type = AdditionalPrinterColumn.Type.INTEGER)
@AdditionalPrinterColumn(name = "Repo", jsonPath = ".spec.repo")
@AdditionalPrinterColumn(name = "Phase", jsonPath = ".status.phase")
@AdditionalPrinterColumn(
        name = "Age",
        jsonPath = ".metadata.creationTimestamp",
        type = AdditionalPrinterColumn.Type.DATE)
public class FactoryJob extends CustomResource<FactoryJobSpec, FactoryJobStatus> implements Namespaced {
    private static final long serialVersionUID = 1L;
}
