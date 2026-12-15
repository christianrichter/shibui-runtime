package io.crichter.shibuiruntime.operator.resource;

import io.fabric8.generator.annotation.Required;
import java.util.Map;

/**
 * A Playbook's spec (operator D32, R32): `files`, required, each file name of the playbook's folder with its text, with
 * no rule on the names, the texts or their number (the orchestrator's checks); it may change after the creation.
 */
public class PlaybookSpec {
    @Required
    private Map<String, String> files;

    public Map<String, String> getFiles() {
        return files;
    }

    public void setFiles(Map<String, String> files) {
        this.files = files;
    }
}
