package io.crichter.shibuiruntime.operator.reconciler;

import io.crichter.shibuiruntime.operator.resource.FactoryJobPhase;
import io.crichter.shibuiruntime.operator.resource.FactoryJobStatus;
import io.crichter.shibuiruntime.operator.sync.JobObserved;
import io.crichter.shibuiruntime.operator.sync.JobObservedAnswer;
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
 * as the contracts' `JobObserved` with the sync call's token. The token is only ever in the request's header, never in
 * what a call returns, which the reconciler logs and puts into an event.
 */
public final class SyncCall {
    /** D14: the call may wait for the orchestrator's lock, which a decision holds for about two minutes at most. */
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
            HttpRequest request = HttpRequest.newBuilder(URI.create(orchestratorUrl + "/jobs/" + name + "/observed"))
                    .timeout(timeout)
                    .header("Authorization", "Bearer " + token)
                    .header("Content-Type", "application/json")
                    .POST(HttpRequest.BodyPublishers.ofString(SERIALIZATION.asJson(observed(status, result))))
                    .build();
            response = http.send(request, HttpResponse.BodyHandlers.ofString());
        } catch (HttpTimeoutException e) {
            return Optional.of("no answer within " + timeout.toSeconds() + " s");
        } catch (IOException | IllegalArgumentException e) {
            return Optional.of("the call failed: " + e);
        } catch (InterruptedException e) {
            Thread.currentThread().interrupt();
            return Optional.of("the call was interrupted");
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
