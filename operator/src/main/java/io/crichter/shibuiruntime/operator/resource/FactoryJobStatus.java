package io.crichter.shibuiruntime.operator.resource;

import io.fabric8.crd.generator.annotation.PreserveUnknownFields;
import io.fabric8.kubernetes.api.model.Condition;
import java.time.Instant;
import java.util.List;
import tools.jackson.databind.node.ObjectNode;

/** A FactoryJob's status, which only the operator writes (operator R5); no field is required. */
public class FactoryJobStatus {
    private FactoryJobPhase phase;
    private String jobName;
    private String podName;
    private Instant startedAt;
    private Instant finishedAt;
    private Integer exitCode;
    private String reason;
    private String message;
    // the worker's JobOutcome as its termination message held it (R5, D21), which the definition keeps as an object of
    // any fields, x-kubernetes-preserve-unknown-fields: its shape's one home is contracts.py
    @PreserveUnknownFields
    private ObjectNode outcome;

    private Integer restarts;
    private Long observedGeneration;
    private List<Condition> conditions;

    public FactoryJobPhase getPhase() {
        return phase;
    }

    public void setPhase(FactoryJobPhase phase) {
        this.phase = phase;
    }

    public String getJobName() {
        return jobName;
    }

    public void setJobName(String jobName) {
        this.jobName = jobName;
    }

    public String getPodName() {
        return podName;
    }

    public void setPodName(String podName) {
        this.podName = podName;
    }

    public Instant getStartedAt() {
        return startedAt;
    }

    public void setStartedAt(Instant startedAt) {
        this.startedAt = startedAt;
    }

    public Instant getFinishedAt() {
        return finishedAt;
    }

    public void setFinishedAt(Instant finishedAt) {
        this.finishedAt = finishedAt;
    }

    public Integer getExitCode() {
        return exitCode;
    }

    public void setExitCode(Integer exitCode) {
        this.exitCode = exitCode;
    }

    public String getReason() {
        return reason;
    }

    public void setReason(String reason) {
        this.reason = reason;
    }

    public String getMessage() {
        return message;
    }

    public void setMessage(String message) {
        this.message = message;
    }

    public ObjectNode getOutcome() {
        return outcome;
    }

    public void setOutcome(ObjectNode outcome) {
        this.outcome = outcome;
    }

    public Integer getRestarts() {
        return restarts;
    }

    public void setRestarts(Integer restarts) {
        this.restarts = restarts;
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
