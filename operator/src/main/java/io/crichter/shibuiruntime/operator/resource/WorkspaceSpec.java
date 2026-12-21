package io.crichter.shibuiruntime.operator.resource;

import io.fabric8.generator.annotation.Required;
import java.util.Map;
import tools.jackson.databind.node.ObjectNode;

/**
 * A Workspace's spec (operator D37, R37), with its JSON types and required fields and no other rule (the orchestrator's
 * check); it may change after the creation: `repos`, required, each target's name to its repo; `contextRepos`, the
 * repos only read here; `mcpServers`, the catalog, each entry an object of any fields, kept whole under
 * x-kubernetes-preserve-unknown-fields; and `rules`.
 */
public class WorkspaceSpec {
    @Required
    private Map<String, WorkspaceRepo> repos;

    private Map<String, ContextRepo> contextRepos;
    private Map<String, ObjectNode> mcpServers;
    private String rules;

    public Map<String, WorkspaceRepo> getRepos() {
        return repos;
    }

    public void setRepos(Map<String, WorkspaceRepo> repos) {
        this.repos = repos;
    }

    public Map<String, ContextRepo> getContextRepos() {
        return contextRepos;
    }

    public void setContextRepos(Map<String, ContextRepo> contextRepos) {
        this.contextRepos = contextRepos;
    }

    public Map<String, ObjectNode> getMcpServers() {
        return mcpServers;
    }

    public void setMcpServers(Map<String, ObjectNode> mcpServers) {
        this.mcpServers = mcpServers;
    }

    public String getRules() {
        return rules;
    }

    public void setRules(String rules) {
        this.rules = rules;
    }
}
