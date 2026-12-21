package io.crichter.shibuiruntime.operator.reconciler;

import io.crichter.shibuiruntime.operator.resource.FactoryJobPhase;
import io.crichter.shibuiruntime.operator.resource.FactoryJobStatus;
import io.crichter.shibuiruntime.operator.sync.JobObserved;
import io.crichter.shibuiruntime.operator.sync.JobObservedAnswer;
import io.crichter.shibuiruntime.operator.sync.PlaybookObserved;
import io.crichter.shibuiruntime.operator.sync.RunObserved;
import io.crichter.shibuiruntime.operator.sync.WorkspaceObserved;
import io.fabric8.kubernetes.client.utils.KubernetesSerialization;
import java.io.IOException;
import java.net.URI;
import java.net.http.HttpClient;
import java.net.http.HttpRequest;
import java.net.http.HttpResponse;
import java.net.http.HttpTimeoutException;
import java.time.Duration;
import java.util.Objects;
import java.util.Optional;

/**
 * The small sync call (operator R17, R17a, D14; orchestrator R43): a FactoryJob's start or end, sent to the orchestrator
 * as the contracts' `JobObserved` with the sync call's token; from M9 the run call (R27, D28; orchestrator R47): a
 * PlaybookRun sent as `RunObserved`, its answer read as `RunAnswer`; from M10 the playbook call (R34, D33; orchestrator
 * R57): a Playbook's files sent as `PlaybookObserved`, its answer read as `PlaybookAnswer`; and from M12 the workspace
 * call (R39, D38; orchestrator R64): a Workspace's spec sent as `WorkspaceObserved`, its answer read as
 * `WorkspaceAnswer`; each with the same token (R20). The token is only ever in the request's header, never in what a
 * call returns, which the reconcilers log and put into an event.
 */
public final class SyncCall {
    /**
     * D14, D28, R34, R39: each call may wait for the orchestrator's lock, which a decision holds for about two minutes
     * at most.
     */
    static final Duration TIMEOUT = Duration.ofMinutes(5);

    private static final int SHOWN = 200;
    private static final KubernetesSerialization SERIALIZATION = new KubernetesSerialization();

    private final String orchestratorUrl;
    private final String token;
    private final Duration timeout;
    private final HttpClient http;

    /** R1: `FACTORY_ORCHESTRATOR_URL`, the sync call's base, and `FACTORY_OPERATOR_TOKEN`. */
    public SyncCall(String orchestratorUrl, String token) {
        this(orchestratorUrl, token, TIMEOUT);
    }

    /** With a timeout of its own, which only the tests give. */
    SyncCall(String orchestratorUrl, String token, Duration timeout) {
        this.orchestratorUrl = orchestratorUrl;
        this.token = token;
        this.timeout = timeout;
        // HTTP/1.1, so that no request asks the orchestrator's server for an upgrade to HTTP/2
        this.http = HttpClient.newBuilder()
                .version(HttpClient.Version.HTTP_1_1)
                .connectTimeout(timeout)
                .build();
    }

    /** R17a: the start, or an end without a `result` (R17). */
    Optional<String> report(String name, FactoryJobStatus status) {
        return report(name, status, null);
    }

    /**
     * R17, R17a: sends the end of the FactoryJob `name`, or its start while it is `Running`, its status as
     * `JobObserved`, an end with `result`, the text of its JobResult, unless that is null (contracts D23). Empty once
     * the orchestrator has recorded it (a 200 whose `JobObservedAnswer` says `recorded`), otherwise what came back
     * instead.
     */
    Optional<String> report(String name, FactoryJobStatus status, String result) {
        HttpResponse<String> response;
        try {
            response = post("/jobs/" + name + "/observed", observed(status, result));
        } catch (Failed e) {
            return Optional.of(e.getMessage());
        }
        String body = shown(response.body());
        if (response.statusCode() != 200) {
            return Optional.of(response.statusCode() + ": " + body);
        }
        JobObservedAnswer answer;
        try {
            answer = SERIALIZATION.unmarshal(response.body(), JobObservedAnswer.class);
        } catch (RuntimeException e) {
            answer = null;
        }
        if (answer == null) {
            return Optional.of("200 with an answer that isn't a JobObservedAnswer: " + body);
        }
        if (!Boolean.TRUE.equals(answer.getRecorded())) {
            return Optional.of("200 with recorded " + answer.getRecorded());
        }
        return Optional.empty();
    }

    /**
     * R27, D28: sends the run `name` as `RunObserved` to `POST /runs/<name>/sync` and reads the answer, a 200, as
     * `RunAnswer`. Anything else, no answer within the timeout, another status or a 200 that isn't a `RunAnswer`, is
     * raised with what came back instead.
     */
    RunReply run(String name, RunObserved observed) throws Failed {
        HttpResponse<String> response = post("/runs/" + name + "/sync", observed);
        String body = shown(response.body());
        if (response.statusCode() != 200) {
            throw new Failed(response.statusCode() + ": " + body);
        }
        return RunReply.read(response.body())
                .orElseThrow(() -> new Failed("200 with an answer that isn't a RunAnswer: " + body));
    }

    /**
     * R34, D33: sends the Playbook `name` as `PlaybookObserved` to `POST /playbooks/<name>/sync` and reads the answer,
     * a 200, as `PlaybookAnswer`. Anything else, no answer within the timeout, another status (a 404 from an
     * orchestrator that doesn't serve the route yet) or a 200 that isn't a `PlaybookAnswer`, is raised with what came
     * back instead.
     */
    PlaybookReply playbook(String name, PlaybookObserved observed) throws Failed {
        HttpResponse<String> response = post("/playbooks/" + name + "/sync", observed);
        String body = shown(response.body());
        if (response.statusCode() != 200) {
            throw new Failed(response.statusCode() + ": " + body);
        }
        return PlaybookReply.read(response.body())
                .orElseThrow(() -> new Failed("200 with an answer that isn't a PlaybookAnswer: " + body));
    }

    /**
     * R39, D38: sends the Workspace `name` as `WorkspaceObserved` to `POST /workspaces/<name>/sync` and reads the
     * answer, a 200, as `WorkspaceAnswer`. Anything else, no answer within the timeout, another status (a 404 from an
     * orchestrator that doesn't serve the route yet) or a 200 that isn't a `WorkspaceAnswer`, is raised with what came
     * back instead.
     */
    WorkspaceReply workspace(String name, WorkspaceObserved observed) throws Failed {
        HttpResponse<String> response = post("/workspaces/" + name + "/sync", observed);
        String body = shown(response.body());
        if (response.statusCode() != 200) {
            throw new Failed(response.statusCode() + ": " + body);
        }
        return WorkspaceReply.read(response.body())
                .orElseThrow(() -> new Failed("200 with an answer that isn't a WorkspaceAnswer: " + body));
    }

    /**
     * A call that got no answer, or not the one it asks for: what came back instead, never the token (R20): an
     * exception raised while the request is built or sent by its class alone, an answer by its status and the start of
     * its body.
     */
    static final class Failed extends Exception {
        private static final long serialVersionUID = 1L;

        Failed(String message) {
            super(message);
        }
    }

    // R17, R27, R34, R39: a POST of `body` as JSON under the orchestrator's URL, with the token's header, over
    // HTTP/1.1,
    // within the timeout
    private HttpResponse<String> post(String path, Object body) throws Failed {
        try {
            HttpRequest request = HttpRequest.newBuilder(URI.create(orchestratorUrl + path))
                    .timeout(timeout)
                    .header("Authorization", "Bearer " + token)
                    .header("Content-Type", "application/json")
                    .POST(HttpRequest.BodyPublishers.ofString(SERIALIZATION.asJson(body)))
                    .build();
            return http.send(request, HttpResponse.BodyHandlers.ofString());
        } catch (HttpTimeoutException e) {
            throw new Failed("no answer within " + timeout.toSeconds() + " s");
        } catch (IOException | IllegalArgumentException e) {
            // R20: the class alone, never the message, which may quote a header's value, the token's
            throw new Failed("the call failed: " + e.getClass().getName());
        } catch (InterruptedException e) {
            Thread.currentThread().interrupt();
            throw new Failed("the call was interrupted");
        }
    }

    /**
     * Contracts R19: the end as the status holds it (R5, R17), `message` empty when there is none, with `result` when
     * it isn't null (D23), or for a `Running` FactoryJob its start (R17a), without an exit code, an outcome or a
     * result; each with its pod and its worker container's start when the status has them.
     */
    static JobObserved observed(FactoryJobStatus status, String result) {
        JobObserved observed = new JobObserved();
        observed.setPhase(JobObserved.Phase.fromValue(status.getPhase().name()));
        observed.setRestarts(Objects.requireNonNullElse(status.getRestarts(), 0));
        observed.setPod(status.getPodName());
        observed.setStartedAt(
                status.getStartedAt() == null ? null : status.getStartedAt().toString());
        if (status.getPhase() == FactoryJobPhase.Running) {
            observed.setReason(JobObserved.Reason.STARTED);
            observed.setMessage("");
            return observed;
        }
        observed.setExitCode(status.getExitCode());
        observed.setReason(JobObserved.Reason.fromValue(status.getReason()));
        observed.setMessage(Objects.requireNonNullElse(status.getMessage(), ""));
        observed.setOutcome(status.getOutcome());
        observed.setResult(result);
        return observed;
    }

    private static String shown(String body) {
        String text = Objects.requireNonNullElse(body, "").strip();
        return text.length() > SHOWN ? text.substring(0, SHOWN) + "…" : text;
    }
}
