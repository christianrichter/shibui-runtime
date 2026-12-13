package io.crichter.shibuiruntime.operator.resource;

import io.fabric8.generator.annotation.Required;
import io.fabric8.generator.annotation.ValidationRule;
import java.util.List;

/**
 * A RunMessage's spec (operator R24): its run's name and its type, both required, and the rest with its JSON type and
 * no constraint on its value (contracts R22); unchangeable after the message's creation.
 */
@ValidationRule(value = PlaybookRun.SPEC_RULE, message = PlaybookRun.SPEC_MESSAGE)
public class RunMessageSpec {
    @Required
    private String run;

    @Required
    private RunMessageType type;

    private String text;
    private Boolean approved;
    private List<RunFile> files;
    private String source;

    public String getRun() {
        return run;
    }

    public void setRun(String run) {
        this.run = run;
    }

    public RunMessageType getType() {
        return type;
    }

    public void setType(RunMessageType type) {
        this.type = type;
    }

    public String getText() {
        return text;
    }

    public void setText(String text) {
        this.text = text;
    }

    public Boolean getApproved() {
        return approved;
    }

    public void setApproved(Boolean approved) {
        this.approved = approved;
    }

    public List<RunFile> getFiles() {
        return files;
    }

    public void setFiles(List<RunFile> files) {
        this.files = files;
    }

    public String getSource() {
        return source;
    }

    public void setSource(String source) {
        this.source = source;
    }
}
