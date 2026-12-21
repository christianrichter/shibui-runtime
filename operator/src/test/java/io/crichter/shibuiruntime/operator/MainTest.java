package io.crichter.shibuiruntime.operator;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertFalse;
import static org.junit.jupiter.api.Assertions.assertNotEquals;
import static org.junit.jupiter.api.Assertions.assertNull;
import static org.junit.jupiter.api.Assertions.assertThrows;
import static org.junit.jupiter.api.Assertions.assertTrue;

import io.crichter.shibuiruntime.operator.reconciler.MockCluster;
import io.crichter.shibuiruntime.operator.resource.FactoryJob;
import io.crichter.shibuiruntime.operator.resource.Playbook;
import io.crichter.shibuiruntime.operator.resource.PlaybookRun;
import io.crichter.shibuiruntime.operator.resource.PlaybookRunSpec;
import io.crichter.shibuiruntime.operator.resource.PlaybookSpec;
import io.crichter.shibuiruntime.operator.resource.Workspace;
import io.crichter.shibuiruntime.operator.resource.WorkspaceRepo;
import io.crichter.shibuiruntime.operator.resource.WorkspaceSpec;
import io.fabric8.kubernetes.api.model.ObjectMetaBuilder;
import io.fabric8.kubernetes.api.model.authorization.v1.ResourceAttributes;
import io.fabric8.kubernetes.api.model.batch.v1.Job;
import io.fabric8.kubernetes.api.model.batch.v1.JobBuilder;
import io.fabric8.kubernetes.api.model.coordination.v1.Lease;
import io.fabric8.kubernetes.api.model.coordination.v1.LeaseBuilder;
import io.fabric8.kubernetes.client.Config;
import io.fabric8.kubernetes.client.ConfigBuilder;
import io.fabric8.kubernetes.client.KubernetesClient;
import io.fabric8.kubernetes.client.KubernetesClientBuilder;
import io.javaoperatorsdk.operator.OperatorException;
import io.javaoperatorsdk.operator.api.config.ConfigurationService;
import io.javaoperatorsdk.operator.api.config.LeaderElectionConfiguration;
import io.javaoperatorsdk.operator.api.config.LeaderElectionConfigurationBuilder;
import java.io.IOException;
import java.net.ConnectException;
import java.net.InetAddress;
import java.net.ServerSocket;
import java.net.URI;
import java.net.http.HttpClient;
import java.net.http.HttpRequest;
import java.net.http.HttpResponse;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.time.Duration;
import java.time.ZoneOffset;
import java.time.ZonedDateTime;
import java.util.List;
import java.util.Map;
import java.util.Objects;
import java.util.Optional;
import java.util.Set;
import java.util.concurrent.TimeUnit;
import java.util.stream.Collectors;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.io.TempDir;

/**
 * Operator A3 and A6: the operator's start (R1, R2, R2a), its readiness (R3) and its leader election (R19).
 */
class MainTest {
    private static final String IDENTITY = "factory-operator-test";
    private static final HttpClient HTTP = HttpClient.newHttpClient();

    @TempDir
    Path directory;

    /** The election of Main.election, but for its identity, and without the exit when the Lease is lost. */
    private static LeaderElectionConfiguration election() {
        return LeaderElectionConfigurationBuilder.aLeaderElectionConfiguration(Main.LEASE)
                .withIdentity(IDENTITY)
                .buildForTest(false);
    }

    private static int freePort() throws IOException {
        try (ServerSocket socket = new ServerSocket(0, 1, InetAddress.getLoopbackAddress())) {
            return socket.getLocalPort();
        }
    }

    private static int status(String method, int port, String path) throws IOException, InterruptedException {
        HttpRequest request = HttpRequest.newBuilder(URI.create("http://127.0.0.1:" + port + path))
                .method(method, HttpRequest.BodyPublishers.noBody())
                .build();
        return HTTP.send(request, HttpResponse.BodyHandlers.discarding()).statusCode();
    }

    /** A client of its own for the operator, which closes it when it stops. */
    private static KubernetesClient client(MockCluster cluster) {
        return new KubernetesClientBuilder()
                .withConfig(cluster.client.getConfiguration())
                .build();
    }

    private Configuration configuration() throws Exception {
        return Configuration.read(
                ConfigurationTest.environment(ConfigurationTest.templateFile(directory, MockCluster.template())));
    }

    /** Runs Main in a JVM of its own with `environment` alone, and returns its exit code and its output. */
    private static Map.Entry<Integer, String> run(Map<String, String> environment) throws Exception {
        ProcessBuilder builder = new ProcessBuilder(
                        Path.of(System.getProperty("java.home"), "bin", "java").toString(),
                        "-cp",
                        System.getProperty("java.class.path"),
                        Main.class.getName())
                .redirectErrorStream(true);
        builder.environment().clear();
        builder.environment().putAll(environment);
        Process process = builder.start();
        String output = new String(process.getInputStream().readAllBytes(), StandardCharsets.UTF_8);
        assertTrue(process.waitFor(60, TimeUnit.SECONDS), output);
        return Map.entry(process.exitValue(), output);
    }

    /**
     * Operator R1 and R2: a start without a required variable, or with a template that isn't one Job, exits non-zero,
     * naming the variable or the file, never the token's value.
     */
    @Test
    void aStartThatFailsExitsNonZero() throws Exception {
        Map<String, String> environment =
                ConfigurationTest.environment(ConfigurationTest.templateFile(directory, MockCluster.template()));
        environment.remove(Configuration.WORKER_IMAGE);
        Map.Entry<Integer, String> missing = run(environment);
        assertNotEquals(0, missing.getKey());
        assertTrue(missing.getValue().contains("FACTORY_WORKER_IMAGE is missing or empty"), missing.getValue());
        assertFalse(missing.getValue().contains(ConfigurationTest.TOKEN), missing.getValue());

        environment.put(Configuration.WORKER_IMAGE, "ghcr.io/christianrichter/shibui-runtime:0123abcd");
        Path notAJob = directory.resolve("not-a-job.yaml");
        Files.writeString(notAJob, "apiVersion: v1\nkind: ConfigMap\nmetadata:\n  name: x\n");
        environment.put(Configuration.JOB_TEMPLATE, notAJob.toString());
        Map.Entry<Integer, String> template = run(environment);
        assertNotEquals(0, template.getKey());
        assertTrue(template.getValue().contains("FACTORY_K8S_JOB_TEMPLATE: " + notAJob + " isn't one Job"));
        assertFalse(template.getValue().contains(ConfigurationTest.TOKEN), template.getValue());
    }

    /**
     * Operator R3: nothing listens before the start has succeeded, then `GET /ready` answers 200 and anything else a
     * 4xx; R2a: the access review asked before the leader election's; the reconcile threads Main.RECONCILE_THREADS sets
     * for R17, R27, R34 and R39; R20: its CRD check off; D26, D33, D38, R19: the four controllers on the one operator,
     * under its leader election, the playbook controller and the workspace controller each with its maximum interval
     * of 10 minutes (D35, D38).
     */
    @Test
    void itIsReadyOnceStarted() throws Exception {
        int port = freePort();
        try (MockCluster cluster = MockCluster.stopped(4)) {
            Configuration configuration = configuration();
            // a start that fails, here at JOSDK's check of the rights on the Lease, leaves the port closed
            cluster.withoutLeaseRights();
            assertThrows(OperatorException.class, () -> Main.start(configuration, client(cluster), port, election()));
            assertThrows(ConnectException.class, () -> status("GET", port, "/ready"));
        }
        try (MockCluster cluster = MockCluster.stopped(4);
                Main.Running running = Main.start(configuration(), client(cluster), port, election())) {
            assertEquals(200, status("GET", port, "/ready"));
            List<String> posts = cluster.received("POST");
            assertTrue(posts.contains(MockCluster.ACCESS_REVIEWS), posts.toString());
            assertTrue(
                    posts.indexOf(MockCluster.ACCESS_REVIEWS) < posts.indexOf(MockCluster.RULES_REVIEWS),
                    posts.toString());
            ResourceAttributes asked =
                    cluster.accessReviews().getFirst().getSpec().getResourceAttributes();
            assertEquals(
                    List.of("get", "", "secrets", MockCluster.NAMESPACE),
                    List.of(
                            asked.getVerb(),
                            Objects.requireNonNullElse(asked.getGroup(), ""),
                            asked.getResource(),
                            asked.getNamespace()));
            assertEquals(1, cluster.accessReviews().size());
            assertEquals(404, status("GET", port, "/"));
            assertEquals(404, status("GET", port, "/ready/x"));
            assertEquals(404, status("POST", port, "/ready"));
            ConfigurationService service = running.operator().getConfigurationService();
            assertEquals(50, service.concurrentReconciliationThreads());
            assertFalse(service.checkCRDAndValidateLocalModel());
            assertTrue(service.getLeaderElectionConfiguration().isPresent());
            assertEquals(
                    Set.of(FactoryJob.class, PlaybookRun.class, Playbook.class, Workspace.class),
                    running.operator().getRegisteredControllers().stream()
                            .map(controller -> controller.getConfiguration().getResourceClass())
                            .collect(Collectors.toSet()));
            for (Class<?> resource : List.of(Playbook.class, Workspace.class)) {
                assertEquals(
                        List.of(Optional.of(Duration.ofMinutes(10))),
                        running.operator().getRegisteredControllers().stream()
                                .filter(controller ->
                                        controller.getConfiguration().getResourceClass() == resource)
                                .map(controller -> controller.getConfiguration().maxReconciliationInterval())
                                .toList(),
                        resource.getSimpleName());
            }
        }
    }

    private static final String REVIEW = "the SelfSubjectAccessReview of get on secrets in the namespace test";

    /** Starts the operator on `client` and returns the message of the start that fails. */
    private String failedStart(KubernetesClient client, int port, Duration reviewLimit) {
        return assertThrows(
                        Configuration.Invalid.class,
                        () -> Main.start(configuration(), client, port, election(), reviewLimit))
                .getMessage();
    }

    /**
     * Operator R2a, D25 and R3: a review answered `allowed` true, one refused, and one without an answer within its
     * limit (30 seconds, here 1) each fail the start before its leader election, and nothing listens on the port.
     */
    @Test
    void aStartFailsUnlessTheReviewKeepsSecretsOutOfReach() throws Exception {
        assertEquals(Duration.ofSeconds(30), Main.REVIEW_LIMIT);
        int port = freePort();
        try (MockCluster cluster = MockCluster.stopped(4);
                KubernetesClient client = client(cluster)) {
            cluster.secretsReadable();
            assertEquals(
                    "the cluster lets the operator read the Secrets of its namespace test, which its Role doesn't"
                            + " grant, so a worker's sidecar token would reach beyond its Role (operator R2a, D25)",
                    failedStart(client, port, Main.REVIEW_LIMIT));
            assertThrows(ConnectException.class, () -> status("GET", port, "/ready"));
            assertFalse(cluster.received("POST").contains(MockCluster.RULES_REVIEWS));
        }
        try (MockCluster cluster = MockCluster.stopped(4);
                KubernetesClient client = client(cluster)) {
            cluster.refuseTheReview();
            String refused = failedStart(client, port, Main.REVIEW_LIMIT);
            assertTrue(refused.startsWith(REVIEW + " failed: "), refused);
            assertTrue(refused.contains("the test answers 403"), refused);
            assertThrows(ConnectException.class, () -> status("GET", port, "/ready"));
            assertFalse(cluster.received("POST").contains(MockCluster.RULES_REVIEWS));
        }
        // an API server that takes the connection and never answers
        try (ServerSocket silent = new ServerSocket(0, 1, InetAddress.getLoopbackAddress());
                KubernetesClient client = new KubernetesClientBuilder()
                        .withConfig(new ConfigBuilder(Config.empty())
                                .withMasterUrl("http://127.0.0.1:" + silent.getLocalPort())
                                .withNamespace(MockCluster.NAMESPACE)
                                .withRequestRetryBackoffLimit(0)
                                .build())
                        .build()) {
            assertEquals(REVIEW + " got no answer within 1 s", failedStart(client, port, Duration.ofSeconds(1)));
            assertThrows(ConnectException.class, () -> status("GET", port, "/ready"));
        }
    }

    /**
     * Operator R2: the template is read once, at the start, and a change to its file takes effect only at the next
     * start; R1: the operator watches its own namespace alone.
     */
    @Test
    void theTemplateIsReadOnceAndItsNamespaceAloneWatched() throws Exception {
        try (MockCluster cluster = MockCluster.stopped(4)) {
            Main.Running running = Main.start(configuration(), client(cluster), freePort(), election());
            ConfigurationTest.templateFile(
                    directory,
                    new JobBuilder(MockCluster.template())
                            .editMetadata()
                            .addToLabels("changed", "after the start")
                            .endMetadata()
                            .build());
            FactoryJob elsewhere = MockCluster.factoryJob(2);
            elsewhere.getMetadata().setNamespace("elsewhere");
            cluster.client.resource(elsewhere).create();

            String name = cluster.create(1).getMetadata().getName();
            Job job = cluster.awaitJob("factory-worker-" + name + "-0");
            assertFalse(job.getMetadata().getLabels().containsKey("changed"));

            FactoryJob untouched = cluster.client
                    .resources(FactoryJob.class)
                    .inNamespace("elsewhere")
                    .withName(elsewhere.getMetadata().getName())
                    .get();
            assertNull(untouched.getStatus());
            running.close();
        }
    }

    /**
     * Operator R19, R3 and D13: while another pod holds the Lease, the operator is a standby, ready, that reconciles
     * nothing, neither a FactoryJob nor, from M9, a run (D26) nor, from M10, a Playbook (D33) nor, from M12, a Workspace
     * (D38); once the holder stops renewing it, the operator takes the Lease in its namespace and reconciles all four.
     */
    @Test
    void aStandbyReconcilesNothingUntilItHoldsTheLease() throws Exception {
        int port = freePort();
        try (MockCluster cluster = MockCluster.stopped(4)) {
            ZonedDateTime now = ZonedDateTime.now(ZoneOffset.UTC);
            cluster.client
                    .resource(new LeaseBuilder()
                            .withNewMetadata()
                            .withName(Main.LEASE)
                            .withNamespace(MockCluster.NAMESPACE)
                            .endMetadata()
                            .withNewSpec()
                            .withHolderIdentity("the-other-pod")
                            .withLeaseDurationSeconds(3600)
                            .withAcquireTime(now)
                            .withRenewTime(now)
                            .withLeaseTransitions(0)
                            .endSpec()
                            .build())
                    .create();
            Main.Running running = Main.start(configuration(), client(cluster), port, election());
            try {
                assertEquals(200, status("GET", port, "/ready"));
                String name = cluster.create(1).getMetadata().getName();
                PlaybookRun run = cluster.client.resource(runOf(1)).create();
                cluster.client.resource(playbookOf("summarize")).create();
                cluster.client.resource(workspaceOf("example")).create();
                Thread.sleep(3_000);
                assertNull(cluster.read(name).getStatus());
                PlaybookRun standing = readRun(cluster, run);
                assertNull(standing.getStatus());
                assertTrue(standing.getMetadata().getFinalizers().isEmpty());
                assertTrue(readPlaybook(cluster, "summarize")
                        .getMetadata()
                        .getFinalizers()
                        .isEmpty());
                assertTrue(readWorkspace(cluster, "example")
                        .getMetadata()
                        .getFinalizers()
                        .isEmpty());

                cluster.client
                        .resources(Lease.class)
                        .inNamespace(MockCluster.NAMESPACE)
                        .withName(Main.LEASE)
                        .edit(lease -> new LeaseBuilder(lease)
                                .editSpec()
                                .withRenewTime(now.minusHours(2))
                                .endSpec()
                                .build());
                cluster.awaitJob("factory-worker-" + name + "-0");
                MockCluster.await(
                        "the run Pending",
                        MockCluster.WAIT,
                        () -> readRun(cluster, run),
                        held -> held.getStatus() != null
                                && "Pending".equals(held.getStatus().getPhase())
                                && held.getMetadata().getFinalizers().contains("shibui-runtime.crichter.io/record"));
                MockCluster.await(
                        "the Playbook held",
                        MockCluster.WAIT,
                        () -> readPlaybook(cluster, "summarize"),
                        held -> held.getMetadata().getFinalizers().contains("shibui-runtime.crichter.io/record"));
                MockCluster.await(
                        "the Workspace held",
                        MockCluster.WAIT,
                        () -> readWorkspace(cluster, "example"),
                        held -> held.getMetadata().getFinalizers().contains("shibui-runtime.crichter.io/record"));
                Lease lease = cluster.client
                        .resources(Lease.class)
                        .inNamespace(MockCluster.NAMESPACE)
                        .withName(Main.LEASE)
                        .get();
                assertEquals(IDENTITY, lease.getSpec().getHolderIdentity());
            } finally {
                running.close();
            }
        }
    }

    /** A `job` run as `kubectl apply` makes it (R23). */
    private static PlaybookRun runOf(int number) {
        PlaybookRunSpec spec = new PlaybookRunSpec();
        spec.setPlaybook("job");
        spec.setRepo("runtime");
        spec.setPrompt("Say hello.");
        PlaybookRun run = new PlaybookRun();
        run.setMetadata(new ObjectMetaBuilder()
                .withName(String.format("5b0c2a1e-0000-4000-8000-%012d", number))
                .withNamespace(MockCluster.NAMESPACE)
                .build());
        run.setSpec(spec);
        return run;
    }

    /** A Playbook as `kubectl apply` makes it (R32). */
    private static Playbook playbookOf(String name) {
        PlaybookSpec spec = new PlaybookSpec();
        spec.setFiles(Map.of("playbook.md", "The prose.\n"));
        Playbook playbook = new Playbook();
        playbook.setMetadata(new ObjectMetaBuilder()
                .withName(name)
                .withNamespace(MockCluster.NAMESPACE)
                .build());
        playbook.setSpec(spec);
        return playbook;
    }

    /** A Workspace as `kubectl apply` makes it (R37). */
    private static Workspace workspaceOf(String name) {
        WorkspaceRepo repo = new WorkspaceRepo();
        repo.setUrl("https://github.com/example-org/web-app.git");
        WorkspaceSpec spec = new WorkspaceSpec();
        spec.setRepos(Map.of("web-app", repo));
        Workspace workspace = new Workspace();
        workspace.setMetadata(new ObjectMetaBuilder()
                .withName(name)
                .withNamespace(MockCluster.NAMESPACE)
                .build());
        workspace.setSpec(spec);
        return workspace;
    }

    private static Workspace readWorkspace(MockCluster cluster, String name) {
        return cluster.client
                .resources(Workspace.class)
                .inNamespace(MockCluster.NAMESPACE)
                .withName(name)
                .get();
    }

    private static Playbook readPlaybook(MockCluster cluster, String name) {
        return cluster.client
                .resources(Playbook.class)
                .inNamespace(MockCluster.NAMESPACE)
                .withName(name)
                .get();
    }

    private static PlaybookRun readRun(MockCluster cluster, PlaybookRun run) {
        return cluster.client
                .resources(PlaybookRun.class)
                .inNamespace(MockCluster.NAMESPACE)
                .withName(run.getMetadata().getName())
                .get();
    }

    /**
     * Operator R19 and D13: the Lease `factory-operator`, in the client's namespace, JOSDK's timings, the pod's name as
     * the identity, and an exit when the Lease is lost.
     */
    @Test
    void theElectionIsJosdksOnTheLeaseFactoryOperator() {
        LeaderElectionConfiguration election = Main.election();
        assertEquals("factory-operator", election.getLeaseName());
        assertTrue(election.getLeaseNamespace().isEmpty());
        assertTrue(election.getIdentity().isEmpty());
        assertEquals(
                List.of(
                        LeaderElectionConfiguration.LEASE_DURATION_DEFAULT_VALUE,
                        LeaderElectionConfiguration.RENEW_DEADLINE_DEFAULT_VALUE,
                        LeaderElectionConfiguration.RETRY_PERIOD_DEFAULT_VALUE),
                List.of(election.getLeaseDuration(), election.getRenewDeadline(), election.getRetryPeriod()));
        assertTrue(election.isExitOnStopLeading());
    }
}
