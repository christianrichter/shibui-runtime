package io.crichter.shibuiruntime.operator.resource;

import io.fabric8.kubernetes.api.model.Condition;
import java.util.List;

/**
 * A Workspace's status, which only the operator writes (operator R37, R40); no field is required: `version`, the
 * workspace's version the orchestrator decides with, absent when none; `repos`, `contextRepos` and `mcpServers`, that
 * version's counts, integers, absent when no version is in use; `observedGeneration`, the spec's `generation` the
 * answer was given for; and `conditions`, `Ready`.
 */
public class WorkspaceStatus {
    private String version;
    private Integer repos;
    private Integer contextRepos;
    private Integer mcpServers;
    private Long observedGeneration;
    private List<Condition> conditions;

    public String getVersion() {
        return version;
    }

    public void setVersion(String version) {
        this.version = version;
    }

    public Integer getRepos() {
        return repos;
    }

    public void setRepos(Integer repos) {
        this.repos = repos;
    }

    public Integer getContextRepos() {
        return contextRepos;
    }

    public void setContextRepos(Integer contextRepos) {
        this.contextRepos = contextRepos;
    }

    public Integer getMcpServers() {
        return mcpServers;
    }

    public void setMcpServers(Integer mcpServers) {
        this.mcpServers = mcpServers;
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
