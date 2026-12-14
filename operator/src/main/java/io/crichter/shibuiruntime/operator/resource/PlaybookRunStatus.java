package io.crichter.shibuiruntime.operator.resource;

import io.fabric8.kubernetes.api.model.Condition;
import java.util.List;

/**
 * A PlaybookRun's status, which only the operator writes (operator R23, R29); no field is required. Its `phase` is a
 * plain string in the definition, without an enum, so a phase added later needs no definition applied by hand (D15).
 */
public class PlaybookRunStatus {
    private String phase;
    private String playbookPhase;
    private String question;
    private Double costUsd;
    private String reason;
    private String message;
    private Long observedGeneration;
    private List<Condition> conditions;

    public String getPhase() {
        return phase;
    }

    public void setPhase(String phase) {
        this.phase = phase;
    }

    public String getPlaybookPhase() {
        return playbookPhase;
    }

    public void setPlaybookPhase(String playbookPhase) {
        this.playbookPhase = playbookPhase;
    }

    public String getQuestion() {
        return question;
    }

    public void setQuestion(String question) {
        this.question = question;
    }

    public Double getCostUsd() {
        return costUsd;
    }

    public void setCostUsd(Double costUsd) {
        this.costUsd = costUsd;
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
