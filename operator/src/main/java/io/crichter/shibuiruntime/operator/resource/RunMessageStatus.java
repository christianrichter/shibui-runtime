package io.crichter.shibuiruntime.operator.resource;

/**
 * A RunMessage's status, which only the operator writes (operator R24, R29): none before its verdict, then `phase`
 * `Accepted` or `Refused`, never changed after, and a refusal's `reason`. `phase` is a plain string in the definition.
 */
public class RunMessageStatus {
    private String phase;
    private String reason;

    public String getPhase() {
        return phase;
    }

    public void setPhase(String phase) {
        this.phase = phase;
    }

    public String getReason() {
        return reason;
    }

    public void setReason(String reason) {
        this.reason = reason;
    }
}
