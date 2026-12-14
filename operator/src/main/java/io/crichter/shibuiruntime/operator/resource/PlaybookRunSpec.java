package io.crichter.shibuiruntime.operator.resource;

import io.fabric8.crd.generator.annotation.PreserveUnknownFields;
import io.fabric8.generator.annotation.Required;
import io.fabric8.generator.annotation.ValidationRule;
import java.util.List;
import tools.jackson.databind.node.ObjectNode;

/**
 * A PlaybookRun's spec (operator R23): the fields of api R4's `POST /tasks`, each with its JSON type and no constraint
 * on its value, which the operator passes on without reading them (contracts R22); unchangeable after the run's
 * creation.
 */
@ValidationRule(value = PlaybookRun.SPEC_RULE, message = PlaybookRun.SPEC_MESSAGE)
public class PlaybookRunSpec {
    @Required
    private String playbook;

    private String repo;
    private String ref;
    private String prompt;
    // a playbook with `task_template`'s template, kept as an object of any fields, x-kubernetes-preserve-unknown-fields
    @PreserveUnknownFields
    private ObjectNode template;

    private String linearIssue;
    private String source;
    private List<RunFile> files;

    public String getPlaybook() {
        return playbook;
    }

    public void setPlaybook(String playbook) {
        this.playbook = playbook;
    }

    public String getRepo() {
        return repo;
    }

    public void setRepo(String repo) {
        this.repo = repo;
    }

    public String getRef() {
        return ref;
    }

    public void setRef(String ref) {
        this.ref = ref;
    }

    public String getPrompt() {
        return prompt;
    }

    public void setPrompt(String prompt) {
        this.prompt = prompt;
    }

    public ObjectNode getTemplate() {
        return template;
    }

    public void setTemplate(ObjectNode template) {
        this.template = template;
    }

    public String getLinearIssue() {
        return linearIssue;
    }

    public void setLinearIssue(String linearIssue) {
        this.linearIssue = linearIssue;
    }

    public String getSource() {
        return source;
    }

    public void setSource(String source) {
        this.source = source;
    }

    public List<RunFile> getFiles() {
        return files;
    }

    public void setFiles(List<RunFile> files) {
        this.files = files;
    }
}
