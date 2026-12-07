package io.crichter.shibuiruntime.operator.resource;

import io.fabric8.crd.generator.annotation.PreserveUnknownFields;
import io.fabric8.generator.annotation.Required;
import tools.jackson.databind.node.ObjectNode;

/** A FactoryJob's spec (operator R4): the job kept whole (D5), and beside it the fields the operator needs. */
public class FactoryJobSpec {
    // the definition keeps it as an object of any fields, x-kubernetes-preserve-unknown-fields (operator R4, D5)
    @Required
    @PreserveUnknownFields
    private ObjectNode job;

    @Required
    private String taskId;

    @Required
    private String jobId;

    @Required
    private Integer attempt;

    @Required
    private String repo;

    @Required
    private String pool;

    public ObjectNode getJob() {
        return job;
    }

    public void setJob(ObjectNode job) {
        this.job = job;
    }

    public String getTaskId() {
        return taskId;
    }

    public void setTaskId(String taskId) {
        this.taskId = taskId;
    }

    public String getJobId() {
        return jobId;
    }

    public void setJobId(String jobId) {
        this.jobId = jobId;
    }

    public Integer getAttempt() {
        return attempt;
    }

    public void setAttempt(Integer attempt) {
        this.attempt = attempt;
    }

    public String getRepo() {
        return repo;
    }

    public void setRepo(String repo) {
        this.repo = repo;
    }

    public String getPool() {
        return pool;
    }

    public void setPool(String pool) {
        this.pool = pool;
    }
}
