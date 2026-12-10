package io.crichter.shibuiruntime.operator.resource;

import io.fabric8.kubernetes.api.model.Namespaced;
import io.fabric8.kubernetes.client.CustomResource;
import io.fabric8.kubernetes.model.annotation.Group;
import io.fabric8.kubernetes.model.annotation.ShortNames;
import io.fabric8.kubernetes.model.annotation.Version;

/**
 * A job's structured result, which the operator creates empty for each FactoryJob and reads at its end (operator D24,
 * R8, R17). Its status is `Void`: no status subresource, and in the definition a `status` object that declares no
 * property; no printer columns. Its definition in charts/factory/crds/ is generated from this class and its spec's
 * (R22, `make operator-crd`).
 */
@Group("shibui-runtime.crichter.io")
@Version("v1alpha1")
@ShortNames("jr")
public class JobResult extends CustomResource<JobResultSpec, Void> implements Namespaced {
    private static final long serialVersionUID = 1L;
}
