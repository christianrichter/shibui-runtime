package io.crichter.shibuiruntime.operator.resource;

import io.fabric8.generator.annotation.Required;
import java.util.List;

/**
 * A target of a Workspace (operator R37): `url`, required; `context`, the names of the repos a job there reads beside
 * its clone; `mcpServers`, the names of the catalog's servers every job there gets.
 */
public class WorkspaceRepo {
    @Required
    private String url;

    private List<String> context;
    private List<String> mcpServers;

    public String getUrl() {
        return url;
    }

    public void setUrl(String url) {
        this.url = url;
    }

    public List<String> getContext() {
        return context;
    }

    public void setContext(List<String> context) {
        this.context = context;
    }

    public List<String> getMcpServers() {
        return mcpServers;
    }

    public void setMcpServers(List<String> mcpServers) {
        this.mcpServers = mcpServers;
    }
}
