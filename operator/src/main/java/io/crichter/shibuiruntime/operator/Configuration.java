package io.crichter.shibuiruntime.operator;

import io.crichter.shibuiruntime.operator.reconciler.Settings;
import io.crichter.shibuiruntime.operator.reconciler.SyncCall;
import io.fabric8.kubernetes.api.model.PodSpec;
import io.fabric8.kubernetes.api.model.PodTemplateSpec;
import io.fabric8.kubernetes.api.model.batch.v1.Job;
import io.fabric8.kubernetes.api.model.batch.v1.JobSpec;
import io.fabric8.kubernetes.client.utils.KubernetesSerialization;
import java.io.IOException;
import java.io.InputStream;
import java.nio.file.Files;
import java.nio.file.InvalidPathException;
import java.nio.file.Path;
import java.util.List;
import java.util.Map;
import java.util.Optional;

/**
 * What the operator starts with (operator R1, R2): the reconciler's settings, from R1's variables and the worker's Job
 * template read once from its file, and the sync call, which alone gets the orchestrator's URL and the token.
 */
record Configuration(Settings settings, SyncCall syncCall) {
    static final String WORKER_IMAGE = "FACTORY_WORKER_IMAGE";
    static final String JOB_TEMPLATE = "FACTORY_K8S_JOB_TEMPLATE";
    static final String ORCHESTRATOR_URL = "FACTORY_ORCHESTRATOR_URL";
    static final String TOKEN = "FACTORY_OPERATOR_TOKEN";
    static final String MAX_RUNNING = "FACTORY_OPERATOR_MAX_RUNNING";
    static final String DEADLINE = "FACTORY_OPERATOR_DEADLINE_S";
    /** R1, R20: the only variables the operator reads, beside what fabric8 and JOSDK read for the client. */
    static final List<String> VARIABLES =
            List.of(WORKER_IMAGE, JOB_TEMPLATE, ORCHESTRATOR_URL, TOKEN, MAX_RUNNING, DEADLINE);

    static final int DEFAULT_MAX_RUNNING = 4;
    static final int DEFAULT_DEADLINE_S = 16_200;
    private static final KubernetesSerialization SERIALIZATION = new KubernetesSerialization();

    /** A start that can't go on (R1, R2): its message names the variable or the file, never the token's value. */
    static final class Invalid extends Exception {
        private static final long serialVersionUID = 1L;

        Invalid(String message) {
            super(message);
        }
    }

    /** R1, R2: the configuration from an environment, the process's or a test's. */
    static Configuration read(Map<String, String> environment) throws Invalid {
        String workerImage = required(environment, WORKER_IMAGE);
        String templatePath = required(environment, JOB_TEMPLATE);
        String orchestratorUrl = required(environment, ORCHESTRATOR_URL);
        String token = required(environment, TOKEN);
        int maxRunning = positive(environment, MAX_RUNNING, DEFAULT_MAX_RUNNING);
        int deadlineSeconds = positive(environment, DEADLINE, DEFAULT_DEADLINE_S);
        Job template = template(templatePath);
        return new Configuration(
                new Settings(maxRunning, deadlineSeconds, workerImage, template), new SyncCall(orchestratorUrl, token));
    }

    private static String required(Map<String, String> environment, String name) throws Invalid {
        String value = environment.get(name);
        if (value == null || value.isEmpty()) {
            throw new Invalid(name + " is missing or empty");
        }
        return value;
    }

    // a value that isn't a positive integer is named: no secret is read through here
    private static int positive(Map<String, String> environment, String name, int byDefault) throws Invalid {
        String value = environment.get(name);
        if (value == null) {
            return byDefault;
        }
        try {
            int number = Integer.parseInt(value);
            if (number > 0) {
                return number;
            }
        } catch (NumberFormatException e) {
            // named below
        }
        throw new Invalid(name + " is not a positive integer: '" + value + "'");
    }

    /**
     * R2, k8s D8: the worker's Job template, read once: exactly one Job, whose pod's spec sets
     * `automountServiceAccountToken: false`.
     */
    static Job template(String path) throws Invalid {
        String file = JOB_TEMPLATE + ": " + path;
        Object parsed;
        try (InputStream in = Files.newInputStream(Path.of(path))) {
            parsed = SERIALIZATION.unmarshal(in);
        } catch (IOException | InvalidPathException e) {
            throw new Invalid(file + " can't be read: " + e);
        } catch (RuntimeException e) {
            throw new Invalid(file + " isn't one Job: " + e.getMessage());
        }
        if (!(parsed instanceof Job job)) {
            throw new Invalid(file + " isn't one Job");
        }
        Optional<Boolean> automount = Optional.ofNullable(job.getSpec())
                .map(JobSpec::getTemplate)
                .map(PodTemplateSpec::getSpec)
                .map(PodSpec::getAutomountServiceAccountToken);
        if (!automount.equals(Optional.of(false))) {
            throw new Invalid(file + " doesn't set automountServiceAccountToken: false in its pod's spec");
        }
        return job;
    }
}
