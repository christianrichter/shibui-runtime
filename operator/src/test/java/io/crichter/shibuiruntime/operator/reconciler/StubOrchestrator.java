package io.crichter.shibuiruntime.operator.reconciler;

import com.sun.net.httpserver.HttpExchange;
import com.sun.net.httpserver.HttpServer;
import java.io.IOException;
import java.io.OutputStream;
import java.io.UncheckedIOException;
import java.net.InetAddress;
import java.net.InetSocketAddress;
import java.nio.charset.StandardCharsets;
import java.time.Duration;
import java.time.Instant;
import java.util.List;
import java.util.Objects;
import java.util.Queue;
import java.util.concurrent.ConcurrentLinkedQueue;
import java.util.concurrent.CopyOnWriteArrayList;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;
import java.util.function.Function;

/**
 * The orchestrator's side of the small sync call (orchestrator R43), from M9 of the run call (R47), from M10 of the
 * playbook call (R57) and from M12 of the workspace call (R64), stubbed in-process for operator A2 and A7 to A9: it
 * records every request; it answers a report (`/jobs/…`) with the next answer a test queued, or else that it recorded
 * the report, a run's call (`/runs/…`) with what the test's function gives, by default 404, as the orchestrator before
 * M9's second step answers, a playbook's call (`/playbooks/…`) with what the test's function for those gives, by
 * default 404, as the orchestrator before M10's second step answers, and a workspace's call (`/workspaces/…`) likewise,
 * by default 404, as the orchestrator before M12's second step answers.
 */
final class StubOrchestrator implements AutoCloseable {
    static final String TOKEN = "test-sync-token-7f3a9c";
    static final Answer RECORDED = new Answer(200, "{\"version\": 1, \"recorded\": true}", Duration.ZERO);
    static final Answer NOT_FOUND = Answer.of(404, "{\"detail\": \"Not Found\"}");
    static final String RUNS = "/runs/";
    static final String PLAYBOOKS = "/playbooks/";
    static final String WORKSPACES = "/workspaces/";

    /** A request as the stub received it. */
    record Request(String method, String path, String authorization, String contentType, String body, Instant at) {}

    /** An answer, sent after `delay`. */
    record Answer(int status, String body, Duration delay) {
        static Answer of(int status, String body) {
            return new Answer(status, body, Duration.ZERO);
        }
    }

    private final HttpServer server;
    private final ExecutorService executor = Executors.newCachedThreadPool();
    private final List<Request> requests = new CopyOnWriteArrayList<>();
    private final Queue<Answer> answers = new ConcurrentLinkedQueue<>();
    private volatile Function<Request, Answer> runs = request -> NOT_FOUND;
    private volatile Function<Request, Answer> playbooks = request -> NOT_FOUND;
    private volatile Function<Request, Answer> workspaces = request -> NOT_FOUND;

    StubOrchestrator() {
        try {
            server = HttpServer.create(new InetSocketAddress(InetAddress.getLoopbackAddress(), 0), 0);
        } catch (IOException e) {
            throw new UncheckedIOException(e);
        }
        server.createContext("/", this::handle);
        server.setExecutor(executor);
        server.start();
    }

    /** The sync call's base, as `FACTORY_ORCHESTRATOR_URL` gives it. */
    String url() {
        return "http://" + server.getAddress().getHostString() + ":"
                + server.getAddress().getPort();
    }

    /** The answers to the next requests, in order; once they are used up, the stub answers {@link #RECORDED}. */
    void answer(Answer... next) {
        answers.addAll(List.of(next));
    }

    /** The answers to the run calls from now on: `answer` applied to each request (R27). */
    void runs(Function<Request, Answer> answer) {
        runs = answer;
    }

    /** The answers to the playbook calls from now on: `answer` applied to each request (R34). */
    void playbooks(Function<Request, Answer> answer) {
        playbooks = answer;
    }

    /** The answers to the workspace calls from now on: `answer` applied to each request (R39). */
    void workspaces(Function<Request, Answer> answer) {
        workspaces = answer;
    }

    /** Every request, every route, in order. */
    List<Request> all() {
        return List.copyOf(requests);
    }

    /** The reports' requests (`/jobs/…`), in order. */
    List<Request> requests() {
        return requests.stream()
                .filter(request -> !request.path().startsWith(RUNS)
                        && !request.path().startsWith(PLAYBOOKS)
                        && !request.path().startsWith(WORKSPACES))
                .toList();
    }

    /** The run calls' requests (`/runs/…`), in order. */
    List<Request> runCalls() {
        return requests.stream()
                .filter(request -> request.path().startsWith(RUNS))
                .toList();
    }

    /** The playbook calls' requests (`/playbooks/…`), in order. */
    List<Request> playbookCalls() {
        return requests.stream()
                .filter(request -> request.path().startsWith(PLAYBOOKS))
                .toList();
    }

    /** The workspace calls' requests (`/workspaces/…`), in order. */
    List<Request> workspaceCalls() {
        return requests.stream()
                .filter(request -> request.path().startsWith(WORKSPACES))
                .toList();
    }

    private void handle(HttpExchange exchange) throws IOException {
        String body = new String(exchange.getRequestBody().readAllBytes(), StandardCharsets.UTF_8);
        Request request = new Request(
                exchange.getRequestMethod(),
                exchange.getRequestURI().getPath(),
                exchange.getRequestHeaders().getFirst("Authorization"),
                exchange.getRequestHeaders().getFirst("Content-Type"),
                body,
                Instant.now());
        requests.add(request);
        Answer answer;
        if (request.path().startsWith(RUNS)) {
            answer = runs.apply(request);
        } else if (request.path().startsWith(PLAYBOOKS)) {
            answer = playbooks.apply(request);
        } else if (request.path().startsWith(WORKSPACES)) {
            answer = workspaces.apply(request);
        } else {
            answer = Objects.requireNonNullElse(answers.poll(), RECORDED);
        }
        try {
            Thread.sleep(answer.delay());
        } catch (InterruptedException e) {
            Thread.currentThread().interrupt();
            return;
        }
        byte[] bytes = answer.body().getBytes(StandardCharsets.UTF_8);
        exchange.getResponseHeaders().set("Content-Type", "application/json");
        exchange.sendResponseHeaders(answer.status(), bytes.length);
        try (OutputStream out = exchange.getResponseBody()) {
            out.write(bytes);
        }
    }

    @Override
    public void close() {
        server.stop(0);
        executor.shutdownNow();
    }
}
