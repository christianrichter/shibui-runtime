package io.crichter.shibuiruntime.operator.resource;

import io.fabric8.generator.annotation.Required;

/** A repo only read in a Workspace (operator D37, R37): `url`, required, an object as a target is (D37). */
public class ContextRepo {
    @Required
    private String url;

    public String getUrl() {
        return url;
    }

    public void setUrl(String url) {
        this.url = url;
    }
}
