package io.crichter.shibuiruntime.operator.reconciler;

import static org.junit.jupiter.api.Assertions.fail;

import io.crichter.shibuiruntime.operator.resource.FactoryJob;
import io.crichter.shibuiruntime.operator.resource.FactoryJobPhase;
import io.crichter.shibuiruntime.operator.resource.FactoryJobSpec;
import io.crichter.shibuiruntime.operator.resource.FactoryJobStatus;
import io.crichter.shibuiruntime.operator.resource.JobResult;
import io.crichter.shibuiruntime.operator.resource.JobResultSpec;
import io.crichter.shibuiruntime.operator.resource.Playbook;
import io.crichter.shibuiruntime.operator.resource.PlaybookRun;
import io.crichter.shibuiruntime.operator.resource.PlaybookRunSpec;
import io.crichter.shibuiruntime.operator.resource.PlaybookSpec;
import io.crichter.shibuiruntime.operator.resource.RunMessage;
import io.crichter.shibuiruntime.operator.resource.RunMessageSpec;
import io.crichter.shibuiruntime.operator.resource.RunMessageType;
import io.crichter.shibuiruntime.operator.resource.Workspace;
import io.crichter.shibuiruntime.operator.resource.WorkspaceSpec;
import io.fabric8.kubernetes.api.model.ConfigMap;
import io.fabric8.kubernetes.api.model.ContainerState;
import io.fabric8.kubernetes.api.model.ContainerStateBuilder;
import io.fabric8.kubernetes.api.model.ContainerStatusBuilder;
import io.fabric8.kubernetes.api.model.Event;
import io.fabric8.kubernetes.api.model.ObjectMetaBuilder;
import io.fabric8.kubernetes.api.model.Pod;
import io.fabric8.kubernetes.api.model.PodBuilder;
import io.fabric8.kubernetes.api.model.Status;
import io.fabric8.kubernetes.api.model.StatusBuilder;
import io.fabric8.kubernetes.api.model.authorization.v1.SelfSubjectAccessReview;
import io.fabric8.kubernetes.api.model.authorization.v1.SelfSubjectAccessReviewBuilder;
import io.fabric8.kubernetes.api.model.authorization.v1.SelfSubjectRulesReviewBuilder;
import io.fabric8.kubernetes.api.model.batch.v1.Job;
import io.fabric8.kubernetes.api.model.batch.v1.JobBuilder;
import io.fabric8.kubernetes.api.model.batch.v1.JobConditionBuilder;
import io.fabric8.kubernetes.client.Config;
import io.fabric8.kubernetes.client.ConfigBuilder;
import io.fabric8.kubernetes.client.KubernetesClient;
import io.fabric8.kubernetes.client.KubernetesClientBuilder;
import io.fabric8.kubernetes.client.dsl.base.PatchContext;
import io.fabric8.kubernetes.client.dsl.base.PatchType;
import io.fabric8.kubernetes.client.server.mock.KubernetesMixedDispatcher;
import io.fabric8.kubernetes.client.server.mock.KubernetesMockServer;
import io.fabric8.kubernetes.client.utils.KubernetesSerialization;
import io.fabric8.mockwebserver.Context;
import io.fabric8.mockwebserver.MockWebServer;
import io.fabric8.mockwebserver.ServerRequest;
import io.fabric8.mockwebserver.ServerResponse;
import io.fabric8.mockwebserver.http.Headers;
import io.fabric8.mockwebserver.http.MockResponse;
import io.fabric8.mockwebserver.http.RecordedRequest;
import io.fabric8.mockwebserver.utils.ResponseProvider;
import io.javaoperatorsdk.operator.Operator;
import io.javaoperatorsdk.operator.RegisteredController;
import io.javaoperatorsdk.operator.api.config.ControllerConfiguration;
import java.io.File;
import java.nio.charset.StandardCharsets;
import java.time.Duration;
import java.time.Instant;
import java.util.ArrayList;
import java.util.Collections;
import java.util.HashMap;
import java.util.IdentityHashMap;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.Queue;
import java.util.concurrent.CopyOnWriteArrayList;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.atomic.AtomicInteger;
import java.util.function.Predicate;
import java.util.function.Supplier;
import tools.jackson.databind.node.ObjectNode;

/**
 * Operator A1's, A2's, A5's to A9's cluster: fabric8's mock server in CRUD mode, with the committed definitions of
 * FactoryJob, JobResult, PlaybookRun, RunMessage, Playbook and Workspace applied, so the `status` subresources behave as
 * on a cluster (the definitions' CEL rules and types aren't checked), the operator's access review (R2a) answered, the
 * orchestrator's sync call, run call, playbook call and workspace call stubbed, and the operator on it, the four
 * controllers registered as it runs (FactoryJobReconciler.register, PlaybookRunReconciler.register,
 * PlaybookReconciler.register, WorkspaceReconciler.register, the last three with the maximum intervals a test may set,
 * the run controller with the ended run's lifetime a test may set too), with JOSDK's default concurrency and no leader
 * election. Nothing runs Jobs or pods, and no garbage collector deletes what an owner reference names: the tests play
 * the Job controller and the kubelet.
 */
public final class MockCluster implements AutoCloseable {
    public static final String NAMESPACE = "test";
    public static final String CONTAINER = "factory-worker";
    public static final Duration WAIT = Duration.ofSeconds(10);
    private static final Duration QUIET = Duration.ofMillis(300);
    private static final List<String> WRITES = List.of("POST", "PUT", "PATCH", "DELETE");
    static final String TEMPLATE_LABEL = "app.kubernetes.io/name";
    private static final List<File> DEFINITIONS = List.of(
            new File("../charts/factory/crds/factoryjobs.shibui-runtime.crichter.io-v1.yml"),
            new File("../charts/factory/crds/jobresults.shibui-runtime.crichter.io-v1.yml"),
            new File("../charts/factory/crds/playbookruns.shibui-runtime.crichter.io-v1.yml"),
            new File("../charts/factory/crds/runmessages.shibui-runtime.crichter.io-v1.yml"),
            new File("../charts/factory/crds/playbooks.shibui-runtime.crichter.io-v1.yml"),
            new File("../charts/factory/crds/workspaces.shibui-runtime.crichter.io-v1.yml"));
    private static final KubernetesSerialization SERIALIZATION = new KubernetesSerialization();
    public static final String RULES_REVIEWS = "/apis/authorization.k8s.io/v1/selfsubjectrulesreviews";
    public static final String ACCESS_REVIEWS = "/apis/authorization.k8s.io/v1/selfsubjectaccessreviews";

    /** How the cluster answers the operator's access review (R2a). */
    enum Review {
        NOT_ALLOWED,
        ALLOWED,
        REFUSED
    }

    final TestClock clock = new TestClock();
    public final KubernetesClient client;
    final StubOrchestrator orchestrator = new StubOrchestrator();
    private final KubernetesMockServer server;
    private final Settings settings;
    private final AtomicInteger pods = new AtomicInteger();
    private final List<RecordedRequest> received = new ArrayList<>();
    // each request's body as it came, which the CRUD mode's read of it empties
    private final Map<RecordedRequest, String> sent = Collections.synchronizedMap(new IdentityHashMap<>());
    private final List<SelfSubjectAccessReview> accessReviews = new CopyOnWriteArrayList<>();
    private Operator operator;
    private RegisteredController<FactoryJob> registered;
    private RegisteredController<PlaybookRun> runs;
    private RegisteredController<Playbook> playbooks;
    private RegisteredController<Workspace> workspaces;
    private Duration playbookInterval = PlaybookReconciler.MAX_INTERVAL;
    private Duration workspaceInterval = WorkspaceReconciler.MAX_INTERVAL;
    private Duration runInterval = PlaybookRunReconciler.MAX_INTERVAL;
    private Duration runLifetime = PlaybookRunReconciler.LIFETIME;
    private String token = StubOrchestrator.TOKEN;
    private volatile boolean leaseRights = true;
    private volatile Review review = Review.NOT_ALLOWED;

    private MockCluster(int maxRunning) {
        Map<ServerRequest, Queue<ServerResponse>> responses = new HashMap<>();
        server = new KubernetesMockServer(
                new Context(),
                new MockWebServer(),
                responses,
                new KubernetesMixedDispatcher(responses) {
                    @Override
                    public MockResponse dispatch(RecordedRequest request) {
                        if (request.getBody() != null) {
                            sent.put(request, new String(request.getBody().getBytes(), StandardCharsets.UTF_8));
                        }
                        return super.dispatch(request);
                    }
                },
                false);
        server.init();
        // the operator's access review at its start (operator R2a), which a cluster with RBAC on answers `allowed`
        // false, unless a test answers otherwise
        server.expect()
                .post()
                .withPath(ACCESS_REVIEWS)
                .andReply(new AccessReview())
                .always();
        // JOSDK's check of the rights on the Lease at the start of leader election (operator R19, R20), which asks for
        // get, create and update: k8s R2's Role gives `leases` those and patch in the namespace, unless a test takes
        // them away
        server.expect()
                .post()
                .withPath(RULES_REVIEWS)
                .andReply(
                        201,
                        request -> new SelfSubjectRulesReviewBuilder()
                                .withNewStatus()
                                .addNewResourceRule()
                                .withApiGroups("coordination.k8s.io")
                                .withResources("leases")
                                .withVerbs(leaseRights ? List.of("get", "create", "update", "patch") : List.of("get"))
                                .endResourceRule()
                                .withIncomplete(false)
                                .endStatus()
                                .build())
                .always();
        // no retries of the client's own, so that an error answer reaches the reconciler
        client = new KubernetesClientBuilder()
                .withConfig(new ConfigBuilder(Config.empty())
                        .withMasterUrl(server.url("/"))
                        .withNamespace(NAMESPACE)
                        .withHttp2Disable(true)
                        .withRequestRetryBackoffLimit(0)
                        .build())
                .build();
        for (File definition : DEFINITIONS) {
            client.apiextensions()
                    .v1()
                    .customResourceDefinitions()
                    .load(definition)
                    .create();
        }
        settings = new Settings(maxRunning, 16_200, "ghcr.io/christianrichter/shibui-runtime:test", template());
    }

    /** R2a: the access review answered as the test set it, and recorded. */
    private final class AccessReview implements ResponseProvider<Object> {
        private Headers headers = Headers.builder().build();

        @Override
        public int getStatusCode(RecordedRequest request) {
            return review == Review.REFUSED ? 403 : 201;
        }

        @Override
        public Object getBody(RecordedRequest request) {
            SelfSubjectAccessReview asked =
                    SERIALIZATION.unmarshal(request.getUtf8Body(), SelfSubjectAccessReview.class);
            accessReviews.add(asked);
            if (review == Review.REFUSED) {
                return failure(403, "Forbidden");
            }
            return new SelfSubjectAccessReviewBuilder(asked)
                    .withNewStatus()
                    .withAllowed(review == Review.ALLOWED)
                    .endStatus()
                    .build();
        }

        @Override
        public Headers getHeaders() {
            return headers;
        }

        @Override
        public void setHeaders(Headers headers) {
            this.headers = headers;
        }
    }

    /** R2a: the access review answered `allowed` true, as by a cluster whose authorization allows everything. */
    public void secretsReadable() {
        review = Review.ALLOWED;
    }

    /** R2a: the access review refused. */
    public void refuseTheReview() {
        review = Review.REFUSED;
    }

    /** R2a: the access reviews the cluster was asked, in order. */
    public List<SelfSubjectAccessReview> accessReviews() {
        return List.copyOf(accessReviews);
    }

    /** The cluster with the operator started, `maxRunning` the limit per pool. */
    static MockCluster started(int maxRunning) {
        MockCluster cluster = new MockCluster(maxRunning);
        cluster.start();
        return cluster;
    }

    /** The cluster without the operator, to set up what it finds when it starts, or to start one of its own. */
    public static MockCluster stopped(int maxRunning) {
        return new MockCluster(maxRunning);
    }

    Settings settings() {
        return settings;
    }

    /** A new operator, with new reconcilers: what an operator's restart forgets is forgotten. */
    void start() {
        operator = new Operator(o -> o.withKubernetesClient(client).withCloseClientOnStop(false));
        SyncCall call = new SyncCall(orchestrator.url(), token);
        registered = FactoryJobReconciler.register(operator, new FactoryJobReconciler(settings, call, clock));
        runs = PlaybookRunReconciler.register(
                operator, new PlaybookRunReconciler(call, clock, runLifetime), runInterval);
        playbooks = PlaybookReconciler.register(operator, new PlaybookReconciler(call, clock), playbookInterval);
        workspaces = WorkspaceReconciler.register(operator, new WorkspaceReconciler(call, clock), workspaceInterval);
        operator.start();
    }

    /** The playbook controller's maximum interval (D35) for the operator's next start, shorter in a test of it. */
    void playbookInterval(Duration interval) {
        playbookInterval = interval;
    }

    /** The workspace controller's maximum interval (D38) for the operator's next start, shorter in a test of it. */
    void workspaceInterval(Duration interval) {
        workspaceInterval = interval;
    }

    /**
     * The run controller's maximum interval and an ended or Refused run's lifetime (R26, R27, D36) for the operator's
     * next start, shorter in a test of them.
     */
    void runIntervals(Duration maxInterval, Duration lifetime) {
        runInterval = maxInterval;
        runLifetime = lifetime;
    }

    /** The operator stopped and started again, so that it reconciles every run and FactoryJob at its start. */
    void restart() {
        stop();
        start();
    }

    /** The sync call's token for the operator's next start, one an HTTP header can't hold in a test of R20. */
    void token(String value) {
        token = value;
    }

    void stop() {
        settle();
        operator.stop();
        operator = null;
    }

    /** JOSDK's check of the rights on the Lease finds only `get`, so leader election can't start. */
    public void withoutLeaseRights() {
        leaseRights = false;
    }

    /** The configuration the reconciler was registered with, the last time the operator started. */
    ControllerConfiguration<FactoryJob> configuration() {
        return registered.getConfiguration();
    }

    /** The configuration the run controller was registered with, the last time the operator started. */
    ControllerConfiguration<PlaybookRun> runConfiguration() {
        return runs.getConfiguration();
    }

    /** The configuration the playbook controller was registered with, the last time the operator started. */
    ControllerConfiguration<Playbook> playbookConfiguration() {
        return playbooks.getConfiguration();
    }

    /** The configuration the workspace controller was registered with, the last time the operator started. */
    ControllerConfiguration<Workspace> workspaceConfiguration() {
        return workspaces.getConfiguration();
    }

    // workspaces (M12)

    /** A Workspace as `kubectl apply` makes it (R37), named `name`, its spec the JSON `spec`. */
    static Workspace workspace(String name, String spec) {
        Workspace workspace = new Workspace();
        workspace.setMetadata(
                new ObjectMetaBuilder().withName(name).withNamespace(NAMESPACE).build());
        workspace.setSpec(SERIALIZATION.unmarshal(spec, WorkspaceSpec.class));
        return workspace;
    }

    Workspace createWorkspace(String name, String spec) {
        return client.resource(workspace(name, spec)).create();
    }

    Workspace readWorkspace(String name) {
        return client.resources(Workspace.class)
                .inNamespace(NAMESPACE)
                .withName(name)
                .get();
    }

    void deleteWorkspace(String name) {
        client.resources(Workspace.class).inNamespace(NAMESPACE).withName(name).delete();
    }

    /** A change of the Workspace's spec, as `kubectl apply` makes it: its spec replaced whole by the JSON `spec`. */
    Workspace changeWorkspace(String name, String spec) {
        Workspace workspace = readWorkspace(name);
        workspace.setSpec(SERIALIZATION.unmarshal(spec, WorkspaceSpec.class));
        return client.resource(workspace).update();
    }

    /** The Workspace `name` once `done` holds for it (null once it is gone), `what` naming the wait. */
    Workspace awaitWorkspace(String name, String what, Predicate<Workspace> done) {
        return await(name + " " + what, WAIT, () -> readWorkspace(name), done);
    }

    // playbooks (M10)

    /** A Playbook as `kubectl apply` makes it (R32), named `name`, with `files`. */
    static Playbook playbook(String name, Map<String, String> files) {
        PlaybookSpec spec = new PlaybookSpec();
        spec.setFiles(new LinkedHashMap<>(files));
        Playbook playbook = new Playbook();
        playbook.setMetadata(
                new ObjectMetaBuilder().withName(name).withNamespace(NAMESPACE).build());
        playbook.setSpec(spec);
        return playbook;
    }

    Playbook createPlaybook(String name, Map<String, String> files) {
        return client.resource(playbook(name, files)).create();
    }

    Playbook readPlaybook(String name) {
        return client.resources(Playbook.class)
                .inNamespace(NAMESPACE)
                .withName(name)
                .get();
    }

    void deletePlaybook(String name) {
        client.resources(Playbook.class).inNamespace(NAMESPACE).withName(name).delete();
    }

    /** A change of the Playbook's spec, as `kubectl apply` makes it: its `files` replaced whole. */
    Playbook changePlaybook(String name, Map<String, String> files) {
        Playbook playbook = readPlaybook(name);
        playbook.getSpec().setFiles(new LinkedHashMap<>(files));
        return client.resource(playbook).update();
    }

    /** The Playbook `name` once `done` holds for it (null once it is gone), `what` naming the wait. */
    Playbook awaitPlaybook(String name, String what, Predicate<Playbook> done) {
        return await(name + " " + what, WAIT, () -> readPlaybook(name), done);
    }

    // runs and messages (M9)

    /** A run's or a message's name, a lower-case UUID (operator D27). */
    static String uuid(String prefix, int number) {
        return String.format("%s-0000-4000-8000-%012d", prefix, number);
    }

    static String runName(int number) {
        return uuid("5b0c2a1e", number);
    }

    static String messageName(int number) {
        return uuid("3e5d7c90", number);
    }

    /** A `job` run as `kubectl apply` makes it (R23), its template with nested values. */
    static PlaybookRun run(int number) {
        PlaybookRunSpec spec = new PlaybookRunSpec();
        spec.setPlaybook("job");
        spec.setRepo("runtime");
        spec.setRef("master");
        spec.setPrompt("Say hello.");
        spec.setTemplate(SERIALIZATION.unmarshal(
                "{\"limits\": {\"timeout_s\": 600, \"max_budget_usd\": 2.5}, \"model\": null}", ObjectNode.class));
        PlaybookRun run = new PlaybookRun();
        run.setMetadata(new ObjectMetaBuilder()
                .withName(runName(number))
                .withNamespace(NAMESPACE)
                .build());
        run.setSpec(spec);
        return run;
    }

    PlaybookRun createRun(int number) {
        return client.resource(run(number)).create();
    }

    PlaybookRun readRun(String name) {
        return client.resources(PlaybookRun.class)
                .inNamespace(NAMESPACE)
                .withName(name)
                .get();
    }

    void deleteRun(String name) {
        client.resources(PlaybookRun.class)
                .inNamespace(NAMESPACE)
                .withName(name)
                .delete();
    }

    /** A message as `kubectl create` makes it (R24): without the label and the owner reference. */
    static RunMessage message(int number, String run, RunMessageType type) {
        RunMessageSpec spec = new RunMessageSpec();
        spec.setRun(run);
        spec.setType(type);
        spec.setText(type == RunMessageType.cancel ? "stop" : "go on");
        if (type == RunMessageType.approval) {
            spec.setApproved(true);
        }
        RunMessage message = new RunMessage();
        message.setMetadata(new ObjectMetaBuilder()
                .withName(messageName(number))
                .withNamespace(NAMESPACE)
                .build());
        message.setSpec(spec);
        return message;
    }

    RunMessage createMessage(int number, String run, RunMessageType type) {
        return client.resource(message(number, run, type)).create();
    }

    RunMessage readMessage(String name) {
        return client.resources(RunMessage.class)
                .inNamespace(NAMESPACE)
                .withName(name)
                .get();
    }

    /** R24, R29: the message's phase, null while it has none. */
    String messagePhase(String name) {
        RunMessage message = readMessage(name);
        return message == null || message.getStatus() == null
                ? null
                : message.getStatus().getPhase();
    }

    /** R23: the run's phase, null while it has none. */
    String runPhase(String name) {
        PlaybookRun run = readRun(name);
        return run == null || run.getStatus() == null ? null : run.getStatus().getPhase();
    }

    PlaybookRun awaitRunPhase(String name, String phase) {
        return await(
                name + " " + phase,
                WAIT,
                () -> readRun(name),
                run -> run != null
                        && run.getStatus() != null
                        && phase.equals(run.getStatus().getPhase()));
    }

    String awaitMessagePhase(String name, String phase) {
        return await(name + " " + phase, WAIT, () -> messagePhase(name), phase::equals);
    }

    @Override
    public void close() {
        if (operator != null) {
            stop();
        }
        client.close();
        server.destroy();
        orchestrator.close();
    }

    /**
     * Waits, at most WAIT, until the API server has taken no write for QUIET, so that the operator's stop closes its
     * watches only once their events are sent: fabric8's mock server holds its event loop while it closes a watch that
     * still has an event to send (WatchEventsListener.onClosed waits for the sender, which waits for that loop), and
     * its own close then fails after 10 seconds.
     */
    private void settle() {
        Instant end = Instant.now().plus(WAIT);
        int writes = writes();
        Instant last = Instant.now();
        while (Instant.now().isBefore(end) && Instant.now().isBefore(last.plus(QUIET))) {
            try {
                Thread.sleep(50);
            } catch (InterruptedException e) {
                Thread.currentThread().interrupt();
                return;
            }
            int now = writes();
            if (now != writes) {
                writes = now;
                last = Instant.now();
            }
        }
    }

    private int writes() {
        return WRITES.stream().mapToInt(method -> received(method).size()).sum();
    }

    /** The worker's Job template as k8s R4 has it, in short: its first container is the worker's. */
    public static Job template() {
        return new JobBuilder()
                .withNewMetadata()
                .addToLabels(TEMPLATE_LABEL, "factory-worker")
                .addToLabels("app.kubernetes.io/part-of", "factory")
                .endMetadata()
                .withNewSpec()
                .withBackoffLimit(0)
                .withTtlSecondsAfterFinished(3600)
                .withNewTemplate()
                .withNewMetadata()
                .addToLabels(TEMPLATE_LABEL, "factory-worker")
                .addToLabels("app.kubernetes.io/part-of", "factory")
                .endMetadata()
                .withNewSpec()
                .withRestartPolicy("Never")
                .withAutomountServiceAccountToken(false)
                .addNewContainer()
                .withName(CONTAINER)
                .withCommand("tini", "--", "python3", "-m", "shibui_runtime.factory.worker")
                .withTerminationMessagePolicy("FallbackToLogsOnError")
                .addNewEnv()
                .withName("FACTORY_POOL")
                .withValue("default")
                .endEnv()
                .addNewVolumeMount()
                .withName("conf")
                .withMountPath("/opt/factory/conf/repos.toml")
                .withSubPath("repos.toml")
                .withReadOnly(true)
                .endVolumeMount()
                .endContainer()
                .addNewVolume()
                .withName("conf")
                .withNewConfigMap()
                .withName("factory-conf")
                .endConfigMap()
                .endVolume()
                .endSpec()
                .endTemplate()
                .endSpec()
                .build();
    }

    /** A FactoryJob as the orchestrator creates it (operator R4), its name `<job id>-a1`. */
    public static FactoryJob factoryJob(int number) {
        String jobId = String.format("00000000-0000-4000-8000-%012d", number);
        FactoryJobSpec spec = new FactoryJobSpec();
        spec.setJob(SERIALIZATION.unmarshal(
                "{\"version\": 1, \"job_id\": \"%s\", \"prompt\": \"do it\", \"limits\": {\"timeout_s\": 3600}}"
                        .formatted(jobId),
                ObjectNode.class));
        spec.setTaskId("00000000-0000-4000-8000-000000000000");
        spec.setJobId(jobId);
        spec.setAttempt(1);
        spec.setRepo("runtime");
        spec.setPool("default");
        FactoryJob factoryJob = new FactoryJob();
        factoryJob.setMetadata(new ObjectMetaBuilder()
                .withName(jobId + "-a1")
                .withNamespace(NAMESPACE)
                .build());
        factoryJob.setSpec(spec);
        return factoryJob;
    }

    /** A FactoryJob created with the report's finalizer, as the operator creates a run's (R28, R17b). */
    public FactoryJob create(int number) {
        FactoryJob factoryJob = factoryJob(number);
        factoryJob.addFinalizer(FactoryJobReconciler.FINALIZER);
        return client.resource(factoryJob).create();
    }

    /** A status the operator finds when it starts, as an earlier operator left it. */
    FactoryJob seed(String name, FactoryJobPhase phase, int restarts) {
        FactoryJob factoryJob = read(name);
        FactoryJobStatus status = new FactoryJobStatus();
        status.setPhase(phase);
        status.setRestarts(restarts);
        factoryJob.setStatus(status);
        return client.resource(factoryJob).updateStatus();
    }

    public FactoryJob read(String name) {
        return client.resources(FactoryJob.class)
                .inNamespace(NAMESPACE)
                .withName(name)
                .get();
    }

    FactoryJob awaitPhase(String name, FactoryJobPhase phase) {
        return await(
                name + " " + phase,
                WAIT,
                () -> read(name),
                fj -> fj != null && fj.getStatus() != null && fj.getStatus().getPhase() == phase);
    }

    /** R17, R17b: the FactoryJob once its condition `Reported` is true and its finalizer is removed. */
    FactoryJob awaitReported(String name) {
        return await(
                name + " " + FactoryJobReconciler.REPORTED + " without the finalizer",
                WAIT,
                () -> read(name),
                fj -> fj != null
                        && FactoryJobReconciler.reported(fj).isPresent()
                        && !fj.hasFinalizer(FactoryJobReconciler.FINALIZER));
    }

    /** R15b: the FactoryJob deleted, as by hand. */
    void deleteFactoryJob(String name) {
        client.resources(FactoryJob.class).inNamespace(NAMESPACE).withName(name).delete();
    }

    void awaitFactoryJobGone(String name) {
        await(name + " gone", WAIT, () -> read(name), fj -> fj == null);
    }

    /** R8: the FactoryJob's ConfigMap, null before it exists. */
    ConfigMap configMap(String name) {
        return client.configMaps().inNamespace(NAMESPACE).withName(name).get();
    }

    /** R8, D24: the FactoryJob's JobResult, null before it exists. */
    JobResult jobResult(String name) {
        return client.resources(JobResult.class)
                .inNamespace(NAMESPACE)
                .withName(name)
                .get();
    }

    /** A JobResult made by hand, before the operator makes one, with `spec`, which may be null; nothing read first. */
    JobResult createJobResult(String name, JobResultSpec spec) {
        JobResult jobResult = new JobResult();
        jobResult.setMetadata(
                new ObjectMetaBuilder().withName(name).withNamespace(NAMESPACE).build());
        jobResult.setSpec(spec);
        return client.resource(jobResult).create();
    }

    static JobResultSpec resultSpec(String result) {
        JobResultSpec spec = new JobResultSpec();
        spec.setResult(result);
        return spec;
    }

    /** `result` written into a JobResult with a merge patch, as the sidecar writes it (D24); nothing read first. */
    void patchJobResult(String name, String result) {
        Map<String, Object> spec = new HashMap<>();
        spec.put("result", result);
        client.resources(JobResult.class)
                .inNamespace(NAMESPACE)
                .withName(name)
                .patch(PatchContext.of(PatchType.JSON_MERGE), SERIALIZATION.asJson(Map.of("spec", spec)));
    }

    public Job job(String name) {
        return client.batch().v1().jobs().inNamespace(NAMESPACE).withName(name).get();
    }

    Job awaitJob(String name, Duration within) {
        return await("the Job " + name, within, () -> job(name), job -> job != null);
    }

    public Job awaitJob(String name) {
        return awaitJob(name, WAIT);
    }

    void awaitGone(String jobName) {
        await("the Job " + jobName + " gone", WAIT, () -> job(jobName), job -> job == null);
    }

    List<Job> jobs() {
        return client.batch().v1().jobs().inNamespace(NAMESPACE).list().getItems();
    }

    /** The events on a resource (R16, R27, R29), in no order. */
    List<Event> eventsOn(String name) {
        return client.v1().events().inNamespace(NAMESPACE).list().getItems().stream()
                .filter(event -> name.equals(event.getInvolvedObject().getName()))
                .toList();
    }

    /** The reasons of the events on a resource (R16, R27, R29), in no order. */
    List<String> events(String name) {
        return eventsOn(name).stream().map(Event::getReason).toList();
    }

    List<String> awaitEvents(String name, String... reasons) {
        return await(
                "the events " + List.of(reasons) + " on " + name,
                WAIT,
                () -> events(name),
                seen -> seen.containsAll(List.of(reasons)));
    }

    // the Job controller and the kubelet

    /** A pod of the Job, as the Job controller makes it, with the worker container in the given state. */
    Pod pod(Job job, ContainerState state) {
        String jobName = job.getMetadata().getName();
        Pod pod = new PodBuilder()
                .withNewMetadata()
                .withName(jobName + "-" + String.format("p%04d", pods.incrementAndGet()))
                .withNamespace(NAMESPACE)
                .withLabels(
                        new HashMap<>(job.getSpec().getTemplate().getMetadata().getLabels()))
                .addToLabels(WorkerJob.JOB_NAME_LABEL, jobName)
                .endMetadata()
                .withSpec(job.getSpec().getTemplate().getSpec())
                .withNewStatus()
                .withPhase("Pending")
                .addToContainerStatuses(new ContainerStatusBuilder()
                        .withName(CONTAINER)
                        .withState(state)
                        .build())
                .endStatus()
                .build();
        return client.resource(pod).create();
    }

    /** The worker container's state, as the kubelet reports it, not ready. */
    void state(Pod pod, ContainerState state) {
        state(pod, state, false);
    }

    /** The worker container's state and its `ready`, which the readiness probe gives (k8s R4). */
    void state(Pod pod, ContainerState state, boolean ready) {
        client.pods()
                .inNamespace(NAMESPACE)
                .withName(pod.getMetadata().getName())
                .editStatus(p -> new PodBuilder(p)
                        .editStatus()
                        .withContainerStatuses(new ContainerStatusBuilder()
                                .withName(CONTAINER)
                                .withState(state)
                                .withReady(ready)
                                .build())
                        .endStatus()
                        .build());
    }

    /** A condition of the Job set true, as the Job controller sets `Complete` or `Failed`. */
    void condition(Job job, String type, String reason) {
        client.batch()
                .v1()
                .jobs()
                .inNamespace(NAMESPACE)
                .withName(job.getMetadata().getName())
                .editStatus(j -> new JobBuilder(j)
                        .editOrNewStatus()
                        .addToConditions(new JobConditionBuilder()
                                .withType(type)
                                .withStatus("True")
                                .withReason(reason)
                                .build())
                        .endStatus()
                        .build());
    }

    /** A finalizer of the test's on the Job, so that a delete leaves it being deleted until it is removed. */
    void holdJob(Job job) {
        client.batch()
                .v1()
                .jobs()
                .inNamespace(NAMESPACE)
                .withName(job.getMetadata().getName())
                .edit(j -> new JobBuilder(j)
                        .editMetadata()
                        .addToFinalizers("test.shibui-runtime.crichter.io/hold")
                        .endMetadata()
                        .build());
    }

    void releaseJob(String jobName) {
        client.batch()
                .v1()
                .jobs()
                .inNamespace(NAMESPACE)
                .withName(jobName)
                .edit(j -> new JobBuilder(j)
                        .editMetadata()
                        .withFinalizers(List.of())
                        .endMetadata()
                        .build());
    }

    void deleteJob(String jobName) {
        client.batch().v1().jobs().inNamespace(NAMESPACE).withName(jobName).delete();
    }

    static ContainerState waiting(String reason) {
        return new ContainerStateBuilder()
                .withNewWaiting()
                .withReason(reason)
                .endWaiting()
                .build();
    }

    static ContainerState running(Instant startedAt) {
        return new ContainerStateBuilder()
                .withNewRunning()
                .withStartedAt(startedAt.toString())
                .endRunning()
                .build();
    }

    /** A terminated state; `startedAt` null for a container stopped before it started. */
    static ContainerState terminated(int exitCode, String reason, String message, String startedAt) {
        return new ContainerStateBuilder()
                .withNewTerminated()
                .withExitCode(exitCode)
                .withReason(reason)
                .withMessage(message)
                .withStartedAt(startedAt)
                .withFinishedAt(Instant.now().toString())
                .endTerminated()
                .build();
    }

    /** The paths, without their query, of the requests with `method` that the API server has received, in order. */
    public List<String> received(String method) {
        return receivedWithQuery(method).stream()
                .map(path -> path.split("\\?", 2)[0])
                .toList();
    }

    /** The bodies of the requests with `method` to `path`, without its query, that the API server has received. */
    public synchronized List<String> bodies(String method, String path) {
        receivedWithQuery(method);
        return received.stream()
                .filter(request -> method.equals(request.getMethod())
                        && path.equals(request.getPath().split("\\?", 2)[0]))
                .map(request -> sent.getOrDefault(request, ""))
                .toList();
    }

    /** The requests the API server has received, each as `<method> <path>` without its query, in order. */
    public synchronized List<String> requests() {
        receivedWithQuery("GET");
        return received.stream()
                .map(request -> request.getMethod() + " " + request.getPath().split("\\?", 2)[0])
                .toList();
    }

    /** The paths with their query of the requests with `method` that the API server has received, in order. */
    public synchronized List<String> receivedWithQuery(String method) {
        try {
            for (RecordedRequest next = server.takeRequest(0, TimeUnit.MILLISECONDS);
                    next != null;
                    next = server.takeRequest(0, TimeUnit.MILLISECONDS)) {
                received.add(next);
            }
        } catch (InterruptedException e) {
            Thread.currentThread().interrupt();
            throw new IllegalStateException(e);
        }
        return received.stream()
                .filter(request -> method.equals(request.getMethod()))
                .map(RecordedRequest::getPath)
                .toList();
    }

    // error answers to a create, a patch or a get, before the CRUD mode takes the request

    /** The next create under `path` answered with `code`, as the API server answers one it refuses or can't take. */
    void answerNextCreate(String path, int code, String reason) {
        server.expect()
                .post()
                .withPath(path)
                .andReturn(code, failure(code, reason))
                .once();
    }

    /** The next patch of `path` answered with `code`, as the API server answers one it refuses. */
    void answerNextPatch(String path, int code, String reason) {
        server.expect()
                .patch()
                .withPath(path)
                .andReturn(code, failure(code, reason))
                .once();
    }

    /** The next get of `path` answered with `code`, as the API server answers one it refuses or can't take. */
    void answerNextGet(String path, int code, String reason) {
        server.expect()
                .get()
                .withPath(path)
                .andReturn(code, failure(code, reason))
                .once();
    }

    private static Status failure(int code, String reason) {
        return new StatusBuilder()
                .withStatus("Failure")
                .withCode(code)
                .withReason(reason)
                .withMessage("the test answers " + code)
                .build();
    }

    static final String GROUP_PATH = "/apis/shibui-runtime.crichter.io/v1alpha1/namespaces/" + NAMESPACE;
    static final String FACTORYJOBS = GROUP_PATH + "/factoryjobs";
    static final String PLAYBOOKRUNS = GROUP_PATH + "/playbookruns";
    static final String RUNMESSAGES = GROUP_PATH + "/runmessages";
    static final String PLAYBOOKS = GROUP_PATH + "/playbooks";
    static final String WORKSPACES = GROUP_PATH + "/workspaces";
    static final String CONFIGMAPS = "/api/v1/namespaces/" + NAMESPACE + "/configmaps";
    static final String JOBRESULTS =
            "/apis/shibui-runtime.crichter.io/v1alpha1/namespaces/" + NAMESPACE + "/jobresults";
    static final String JOBS = "/apis/batch/v1/namespaces/" + NAMESPACE + "/jobs";

    public static <T> T await(String what, Duration within, Supplier<T> read, Predicate<T> done) {
        Instant end = Instant.now().plus(within);
        T value = read.get();
        while (!done.test(value)) {
            if (Instant.now().isAfter(end)) {
                fail("not within " + within.toSeconds() + " s: " + what + "; last seen: " + value);
            }
            try {
                Thread.sleep(50);
            } catch (InterruptedException e) {
                Thread.currentThread().interrupt();
                throw new IllegalStateException(e);
            }
            value = read.get();
        }
        return value;
    }

    /** Waits longer than the reconciler's recheck, so that a Pending FactoryJob has been reconciled since. */
    static void afterARecheck() {
        try {
            Thread.sleep(FactoryJobReconciler.RECHECK.plusMillis(700));
        } catch (InterruptedException e) {
            Thread.currentThread().interrupt();
            throw new IllegalStateException(e);
        }
    }
}
