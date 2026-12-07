package io.crichter.shibuiruntime.operator.resource;

/** A FactoryJob's phase (operator R5), named as the status writes it. */
public enum FactoryJobPhase {
    Pending,
    Starting,
    Running,
    Succeeded,
    Failed
}
