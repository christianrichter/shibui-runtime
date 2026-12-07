package io.crichter.shibuiruntime.operator.reconciler;

import io.fabric8.kubernetes.api.model.batch.v1.Job;

/**
 * The reconciler's settings, given by its caller (operator R1, R2 read them in a later task): the limit per pool (D10),
 * the workers' deadline in seconds (D9), their image (D12) and the worker's Job template (k8s R4), whose first
 * container is the worker's.
 */
public record Settings(int maxRunning, long deadlineSeconds, String workerImage, Job template) {}
