package io.crichter.shibuiruntime.operator.resource;

import io.fabric8.kubernetes.api.model.Condition;
import java.util.List;

/**
 * A Playbook's status, which only the operator writes (operator R32, R35); no field is required: `version`, the
 * playbook's version the orchestrator decides with, absent when none; `observedGeneration`, the spec's `generation` the
 * answer was given for; and `conditions`, `Ready`.
 */
public class PlaybookStatus {
    private String version;
    private Long observedGeneration;
    private List<Condition> conditions;

    public String getVersion() {
        return version;
    }

    public void setVersion(String version) {
        this.version = version;
    }

    public Long getObservedGeneration() {
        return observedGeneration;
    }

    public void setObservedGeneration(Long observedGeneration) {
        this.observedGeneration = observedGeneration;
    }

    public List<Condition> getConditions() {
        return conditions;
    }

    public void setConditions(List<Condition> conditions) {
        this.conditions = conditions;
    }
}
