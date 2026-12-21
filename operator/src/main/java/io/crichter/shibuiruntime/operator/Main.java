package io.crichter.shibuiruntime.operator;

import com.sun.net.httpserver.HttpServer;
import io.crichter.shibuiruntime.operator.reconciler.FactoryJobReconciler;
import io.crichter.shibuiruntime.operator.reconciler.PlaybookReconciler;
import io.crichter.shibuiruntime.operator.reconciler.PlaybookRunReconciler;
import io.crichter.shibuiruntime.operator.reconciler.WorkspaceReconciler;
import io.fabric8.kubernetes.api.model.authorization.v1.SelfSubjectAccessReview;
import io.fabric8.kubernetes.api.model.authorization.v1.SelfSubjectAccessReviewBuilder;
import io.fabric8.kubernetes.client.KubernetesClient;
import io.fabric8.kubernetes.client.KubernetesClientBuilder;
import io.javaoperatorsdk.operator.Operator;
import io.javaoperatorsdk.operator.api.config.LeaderElectionConfiguration;
import io.javaoperatorsdk.operator.api.config.LeaderElectionConfigurationBuilder;
import java.io.IOException;
import java.net.InetSocketAddress;
import java.time.Duration;
import java.util.concurrent.CompletableFuture;
import java.util.concurrent.ExecutionException;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.TimeoutException;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;

/**
 * The operator's process (operator R1 to R3, R19): its configuration read (R1, R2), the cluster's authorization checked
 * (R2a), JOSDK's operator started with leader election (R19) and its four controllers, the FactoryJobs', from M9 the
 * runs' (D26), from M10 the Playbooks' (D33) and from M12 the Workspaces' (D38), and only then its readiness served on
 * port 8080 (R3). A start that fails exits non-zero.
 */
public final class Main {
    static final String LEASE = "factory-operator";
    static final int PORT = 8080;
    /** R2a: how long the start waits for the answer to its access review. */
    static final Duration REVIEW_LIMIT = Duration.ofSeconds(30);
    /**
     * JOSDK's default, set here because a report (R17), from M9 a run's call (R27), from M10 a Playbook's (R34) and from
     * M12 a Workspace's (R39) may wait 300 seconds for the orchestrator, and the four controllers share these threads:
     * the reconciles of the few FactoryJobs whose ends wait for it, and of the runs, Playbooks and Workspaces whose calls
     * do, which wait only while the orchestrator is slow or a decision holds its lock, leave the others' threads to
     * admission and watching.
     */
    static final int RECONCILE_THREADS = 50;

    private static final Logger log = LoggerFactory.getLogger(Main.class);

    private Main() {}

    public static void main(String[] args) {
        try {
            Configuration configuration = Configuration.read(System.getenv());
            start(configuration, new KubernetesClientBuilder().build(), PORT, election());
        } catch (Configuration.Invalid e) {
            log.error("the operator can't start: {}", e.getMessage());
            System.exit(1);
        } catch (IOException | RuntimeException e) {
            log.error("the operator can't start", e);
            System.exit(1);
        }
    }

    /**
     * R19, D13: the Lease `factory-operator` in the client's namespace, the pod's,
     * with JOSDK's timings, the pod's name (`HOSTNAME`) as the identity, and an exit when the Lease is lost.
     */
    static LeaderElectionConfiguration election() {
        return LeaderElectionConfigurationBuilder.aLeaderElectionConfiguration(LEASE)
                .build();
    }

    /** The operator and its readiness, both running. */
    record Running(Operator operator, HttpServer ready) implements AutoCloseable {
        @Override
        public void close() {
            ready.stop(0);
            operator.stop();
        }
    }

    /**
     * Starts the operator on the client, its namespace the one it watches (R1), once the access review has passed
     * (R2a), with leader election (R19), and once that has succeeded, the readiness on `port` (R3): a standby is ready
     * too.
     */
    static Running start(
            Configuration configuration, KubernetesClient client, int port, LeaderElectionConfiguration election)
            throws IOException, Configuration.Invalid {
        return start(configuration, client, port, election, REVIEW_LIMIT);
    }

    /** With a limit of its own for the access review, which only the tests give. */
    static Running start(
            Configuration configuration,
            KubernetesClient client,
            int port,
            LeaderElectionConfiguration election,
            Duration reviewLimit)
            throws IOException, Configuration.Invalid {
        secretsOutOfReach(client, reviewLimit);
        Operator operator = new Operator(o -> o.withKubernetesClient(client)
                .withLeaderElectionConfiguration(election)
                .withConcurrentReconciliationThreads(RECONCILE_THREADS)
                // R20: nothing reads the cluster-scoped definition, which k8s R2's Role doesn't allow
                .checkingCRDAndValidateLocalModel(false));
        FactoryJobReconciler.register(
                operator, new FactoryJobReconciler(configuration.settings(), configuration.syncCall()));
        // D26, R19, R20: the run controller on the same operator, so only the Lease's holder runs it, with the one
        // token, the sync call's
        PlaybookRunReconciler.register(operator, new PlaybookRunReconciler(configuration.syncCall()));
        // D33, R19, R20: the playbook controller likewise, with the same token
        PlaybookReconciler.register(operator, new PlaybookReconciler(configuration.syncCall()));
        // D38, R19, R20: the workspace controller likewise, with the same token
        WorkspaceReconciler.register(operator, new WorkspaceReconciler(configuration.syncCall()));
        operator.start();
        try {
            return new Running(operator, ready(port));
        } catch (IOException | RuntimeException e) {
            operator.stop();
            throw e;
        }
    }

    /**
     * R2a, D25: a SelfSubjectAccessReview of `get` on `secrets` in the client's namespace, the one the operator watches
     * (R1). The start goes on only when the answer comes within `limit` and says it isn't allowed; R20: no rule of the
     * Role, `system:basic-user` allows it.
     */
    private static void secretsOutOfReach(KubernetesClient client, Duration limit) throws Configuration.Invalid {
        String namespace = client.getNamespace();
        SelfSubjectAccessReview review = new SelfSubjectAccessReviewBuilder()
                .withNewSpec()
                .withNewResourceAttributes()
                .withVerb("get")
                .withGroup("")
                .withResource("secrets")
                .withNamespace(namespace)
                .endResourceAttributes()
                .endSpec()
                .build();
        String what = "the SelfSubjectAccessReview of get on secrets in the namespace " + namespace;
        CompletableFuture<SelfSubjectAccessReview> call =
                CompletableFuture.supplyAsync(() -> client.resource(review).create());
        SelfSubjectAccessReview answer;
        try {
            answer = call.get(limit.toMillis(), TimeUnit.MILLISECONDS);
        } catch (TimeoutException e) {
            call.cancel(true);
            throw new Configuration.Invalid(what + " got no answer within " + limit.toSeconds() + " s");
        } catch (ExecutionException e) {
            throw new Configuration.Invalid(what + " failed: " + e.getCause());
        } catch (InterruptedException e) {
            Thread.currentThread().interrupt();
            throw new Configuration.Invalid(what + " was interrupted");
        }
        Boolean allowed = answer.getStatus() == null ? null : answer.getStatus().getAllowed();
        if (Boolean.TRUE.equals(allowed)) {
            throw new Configuration.Invalid("the cluster lets the operator read the Secrets of its namespace "
                    + namespace + ", which its Role doesn't grant, so a worker's sidecar token would reach beyond its"
                    + " Role (operator R2a, D25)");
        }
        if (allowed == null) {
            throw new Configuration.Invalid(what + " answered without `allowed`");
        }
        log.info("{}: not allowed, as the Role says", what);
    }

    // R3: `GET /ready` answers 200, any other path or method 404
    private static HttpServer ready(int port) throws IOException {
        HttpServer server = HttpServer.create(new InetSocketAddress(port), 0);
        server.createContext("/", exchange -> {
            boolean ready = "GET".equals(exchange.getRequestMethod())
                    && "/ready".equals(exchange.getRequestURI().getPath());
            exchange.sendResponseHeaders(ready ? 200 : 404, -1);
            exchange.close();
        });
        server.start();
        return server;
    }
}
