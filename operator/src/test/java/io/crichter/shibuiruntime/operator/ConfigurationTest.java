package io.crichter.shibuiruntime.operator;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertFalse;
import static org.junit.jupiter.api.Assertions.assertThrows;
import static org.junit.jupiter.api.Assertions.assertTrue;

import io.crichter.shibuiruntime.operator.reconciler.MockCluster;
import io.crichter.shibuiruntime.operator.reconciler.Settings;
import io.fabric8.kubernetes.api.model.ConfigMapBuilder;
import io.fabric8.kubernetes.api.model.Container;
import io.fabric8.kubernetes.api.model.ContainerBuilder;
import io.fabric8.kubernetes.api.model.VolumeMount;
import io.fabric8.kubernetes.api.model.VolumeMountBuilder;
import io.fabric8.kubernetes.api.model.VolumeProjectionBuilder;
import io.fabric8.kubernetes.api.model.batch.v1.Job;
import io.fabric8.kubernetes.api.model.batch.v1.JobBuilder;
import io.fabric8.kubernetes.client.utils.KubernetesSerialization;
import java.io.IOException;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.HashMap;
import java.util.HashSet;
import java.util.List;
import java.util.Map;
import java.util.Set;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.io.TempDir;

/** Operator A3: the start's configuration, from R1's variables and R2's template. */
class ConfigurationTest {
    static final String TOKEN = "s3cret-operator-token";
    private static final KubernetesSerialization SERIALIZATION = new KubernetesSerialization();

    @TempDir
    Path directory;

    /** The worker's Job template as k8s R4 renders it, written to a file. */
    static Path templateFile(Path directory, Job template) throws IOException {
        Path file = directory.resolve("worker-job.yaml");
        Files.writeString(file, SERIALIZATION.asYaml(template));
        return file;
    }

    /** R1's four required variables, the template a valid one. */
    static Map<String, String> environment(Path template) {
        Map<String, String> environment = new HashMap<>();
        environment.put(Configuration.WORKER_IMAGE, "ghcr.io/christianrichter/shibui-runtime:0123abcd");
        environment.put(Configuration.JOB_TEMPLATE, template.toString());
        environment.put(Configuration.ORCHESTRATOR_URL, "http://orchestrator:8020");
        environment.put(Configuration.TOKEN, TOKEN);
        return environment;
    }

    private Map<String, String> environment() throws IOException {
        return environment(templateFile(directory, MockCluster.template()));
    }

    private static String failure(Map<String, String> environment) {
        String message = assertThrows(Configuration.Invalid.class, () -> Configuration.read(environment))
                .getMessage();
        assertFalse(message.contains(TOKEN), message);
        return message;
    }

    /** Operator R1, R2: the settings from the variables and the template, the defaults 4 and 16,200. */
    @Test
    void readsTheSettings() throws Exception {
        Map<String, String> environment = environment();
        Settings settings = Configuration.read(environment).settings();
        assertEquals(4, settings.maxRunning());
        assertEquals(16_200, settings.deadlineSeconds());
        assertEquals("ghcr.io/christianrichter/shibui-runtime:0123abcd", settings.workerImage());
        assertEquals(MockCluster.template(), settings.template());

        environment.put(Configuration.MAX_RUNNING, "7");
        environment.put(Configuration.DEADLINE, "60");
        Settings set = Configuration.read(environment).settings();
        assertEquals(7, set.maxRunning());
        assertEquals(60, set.deadlineSeconds());
    }

    /** Operator R1: a required variable missing or empty fails the start, naming it and never the token's value. */
    @Test
    void aRequiredVariableMissingOrEmptyFails() throws Exception {
        for (String name : List.of(
                Configuration.WORKER_IMAGE,
                Configuration.JOB_TEMPLATE,
                Configuration.ORCHESTRATOR_URL,
                Configuration.TOKEN)) {
            Map<String, String> missing = environment();
            missing.remove(name);
            assertEquals(name + " is missing or empty", failure(missing));
            Map<String, String> empty = environment();
            empty.put(name, "");
            assertEquals(name + " is missing or empty", failure(empty));
        }
    }

    /**
     * Operator R1, R20: a token with a character an HTTP header can't hold fails the start, naming the variable and
     * never the token; visible ASCII passes.
     */
    @Test
    void aTokenAnHttpHeaderCantHoldFails() throws Exception {
        for (String token : List.of(
                TOKEN + "\n",
                TOKEN + "\r",
                "s3cret\r\noperator-token",
                TOKEN + "é",
                TOKEN + "\t",
                " " + TOKEN,
                TOKEN + (char) 0x7f)) {
            Map<String, String> environment = environment();
            environment.put(Configuration.TOKEN, token);
            assertEquals(
                    Configuration.TOKEN + " holds a character an HTTP header can't hold: only visible ASCII, U+0021 to"
                            + " U+007E, is allowed",
                    failure(environment));
        }
        Map<String, String> environment = environment();
        environment.put(Configuration.TOKEN, "!" + TOKEN + "~");
        Configuration.read(environment);
    }

    /** Operator R1: a limit or a deadline that isn't a positive integer fails the start, naming it. */
    @Test
    void aNumberThatIsntPositiveFails() throws Exception {
        for (String name : List.of(Configuration.MAX_RUNNING, Configuration.DEADLINE)) {
            for (String value : List.of("0", "-3", "four", "", "2.5")) {
                Map<String, String> environment = environment();
                environment.put(name, value);
                assertEquals(name + " is not a positive integer: '" + value + "'", failure(environment));
            }
        }
    }

    /** Operator R2: a template that is missing, isn't one Job or lets its pod mount a token fails, naming the file. */
    @Test
    void aTemplateThatIsntOneJobWithoutATokenFails() throws Exception {
        Map<String, String> environment = environment();
        Path file = directory.resolve("worker-job.yaml");
        String named = Configuration.JOB_TEMPLATE + ": " + file;

        environment.put(
                Configuration.JOB_TEMPLATE, directory.resolve("missing.yaml").toString());
        assertTrue(failure(environment)
                .startsWith(Configuration.JOB_TEMPLATE + ": " + directory.resolve("missing.yaml") + " can't be read"));
        environment.put(Configuration.JOB_TEMPLATE, file.toString());

        String job = SERIALIZATION.asYaml(MockCluster.template());
        Files.writeString(file, job + "---\n" + job);
        assertEquals(named + " isn't one Job", failure(environment));

        Files.writeString(
                file,
                SERIALIZATION.asYaml(new ConfigMapBuilder()
                        .withNewMetadata()
                        .withName("worker-job")
                        .endMetadata()
                        .build()));
        assertEquals(named + " isn't one Job", failure(environment));

        Files.writeString(file, "");
        assertEquals(named + " isn't one Job", failure(environment));

        String noToken = named + " doesn't set automountServiceAccountToken: false in its pod's spec";
        for (Boolean automount : new Boolean[] {null, true}) {
            templateFile(
                    directory,
                    new JobBuilder(MockCluster.template())
                            .editSpec()
                            .editTemplate()
                            .editSpec()
                            .withAutomountServiceAccountToken(automount)
                            .endSpec()
                            .endTemplate()
                            .endSpec()
                            .build());
            assertEquals(noToken, failure(environment));
        }
    }

    private static final VolumeMount TOKEN_MOUNT = new VolumeMountBuilder()
            .withName("token")
            .withMountPath("/var/run/secrets/kubernetes.io/serviceaccount")
            .withReadOnly(true)
            .build();

    private static Container mounting(String name) {
        return new ContainerBuilder()
                .withName(name)
                .withVolumeMounts(TOKEN_MOUNT)
                .build();
    }

    /**
     * The template with a projected volume `token`, whose sources include a service-account token when `token`, mounted
     * in the worker's container when `inWorker`, and with the containers and init containers given added.
     */
    private static Job withTokenVolume(
            boolean token, boolean inWorker, List<Container> containers, List<Container> initContainers) {
        VolumeProjectionBuilder source = new VolumeProjectionBuilder();
        if (token) {
            source.withNewServiceAccountToken().withPath("token").endServiceAccountToken();
        } else {
            source.withNewConfigMap().withName("factory-conf").endConfigMap();
        }
        return new JobBuilder(MockCluster.template())
                .editSpec()
                .editTemplate()
                .editSpec()
                .addNewVolume()
                .withName("token")
                .withNewProjected()
                .withSources(source.build())
                .endProjected()
                .endVolume()
                .editFirstContainer()
                .addAllToVolumeMounts(inWorker ? List.of(TOKEN_MOUNT) : List.of())
                .endContainer()
                .addAllToContainers(containers)
                .addAllToInitContainers(initContainers)
                .endSpec()
                .endTemplate()
                .endSpec()
                .build();
    }

    /**
     * Operator R2 and k8s D42: a token volume mounted in a container other than the init container `result-sidecar`
     * fails the start, naming the file; mounted in that init container alone it passes, as a template without one does.
     */
    @Test
    void aTokenMountedOutsideTheSidecarFails() throws Exception {
        Map<String, String> environment = environment();
        String named = Configuration.JOB_TEMPLATE + ": " + directory.resolve("worker-job.yaml")
                + " mounts a service-account token (the volume token) in the ";
        String only = ": only the init container result-sidecar may";

        templateFile(directory, withTokenVolume(true, true, List.of(), List.of()));
        assertEquals(named + "container " + MockCluster.CONTAINER + only, failure(environment));

        templateFile(directory, withTokenVolume(true, false, List.of(mounting("other")), List.of()));
        assertEquals(named + "container other" + only, failure(environment));

        templateFile(directory, withTokenVolume(true, false, List.of(), List.of(mounting("setup"))));
        assertEquals(named + "init container setup" + only, failure(environment));

        // a regular container named result-sidecar gets no exception
        templateFile(
                directory, withTokenVolume(true, false, List.of(mounting(Configuration.RESULT_SIDECAR)), List.of()));
        assertEquals(named + "container result-sidecar" + only, failure(environment));

        // the init container result-sidecar alone mounts it
        templateFile(
                directory, withTokenVolume(true, false, List.of(), List.of(mounting(Configuration.RESULT_SIDECAR))));
        assertEquals(
                Configuration.RESULT_SIDECAR,
                Configuration.read(environment)
                        .settings()
                        .template()
                        .getSpec()
                        .getTemplate()
                        .getSpec()
                        .getInitContainers()
                        .get(0)
                        .getName());

        // a projected volume without a token, mounted in the worker's container
        templateFile(directory, withTokenVolume(false, true, List.of(), List.of()));
        Configuration.read(environment);
    }

    /** Operator R20 and R1: the start reads R1's six variables and no other. */
    @Test
    void readsNoVariableButRsOnes() throws Exception {
        Set<Object> asked = new HashSet<>();
        Map<String, String> environment = new HashMap<>(environment()) {
            private static final long serialVersionUID = 1L;

            @Override
            public String get(Object key) {
                asked.add(key);
                return super.get(key);
            }
        };
        environment.put("AMQP_URL", "amqp://rabbitmq");
        Configuration.read(environment);
        assertEquals(
                Set.of(
                        "FACTORY_WORKER_IMAGE",
                        "FACTORY_K8S_JOB_TEMPLATE",
                        "FACTORY_ORCHESTRATOR_URL",
                        "FACTORY_OPERATOR_TOKEN",
                        "FACTORY_OPERATOR_MAX_RUNNING",
                        "FACTORY_OPERATOR_DEADLINE_S"),
                asked);
        assertEquals(Set.copyOf(Configuration.VARIABLES), asked);
    }
}
