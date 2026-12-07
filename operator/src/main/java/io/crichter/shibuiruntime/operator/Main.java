package io.crichter.shibuiruntime.operator;

import com.sun.net.httpserver.HttpServer;
import io.crichter.shibuiruntime.operator.reconciler.FactoryJobReconciler;
import io.fabric8.kubernetes.client.KubernetesClient;
import io.fabric8.kubernetes.client.KubernetesClientBuilder;
import io.javaoperatorsdk.operator.Operator;
import io.javaoperatorsdk.operator.api.config.LeaderElectionConfiguration;
import io.javaoperatorsdk.operator.api.config.LeaderElectionConfigurationBuilder;
import java.io.IOException;
import java.net.InetSocketAddress;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;

/**
 * The operator's process (operator R1 to R3, R19): its configuration read (R1, R2), JOSDK's operator started with
 * leader election (R19), and only then its readiness served on port 8080 (R3). A start that fails exits non-zero.
 */
public final class Main {
    static final String LEASE = "factory-operator";
    static final int PORT = 8080;
    /**
     * JOSDK's default, set here because a report may wait 300 seconds for the orchestrator (R17): the reconciles of the
     * few FactoryJobs whose ends wait for it leave the others' threads to admission and watching.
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
     * R19, decision 8 of the operator's third task: the Lease `factory-operator` in the client's namespace, the pod's,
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
     * Starts the operator on the client, its namespace the one it watches (R1), with leader election (R19), and once
     * that has succeeded, the readiness on `port` (R3): a standby is ready too.
     */
    static Running start(
            Configuration configuration, KubernetesClient client, int port, LeaderElectionConfiguration election)
            throws IOException {
        Operator operator = new Operator(o -> o.withKubernetesClient(client)
                .withLeaderElectionConfiguration(election)
                .withConcurrentReconciliationThreads(RECONCILE_THREADS)
                // decision 6 of the operator's third task: nothing reads the cluster-scoped definition
                .checkingCRDAndValidateLocalModel(false));
        FactoryJobReconciler.register(
                operator, new FactoryJobReconciler(configuration.settings(), configuration.syncCall()));
        operator.start();
        try {
            return new Running(operator, ready(port));
        } catch (IOException | RuntimeException e) {
            operator.stop();
            throw e;
        }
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
