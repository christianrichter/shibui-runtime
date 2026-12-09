package io.crichter.shibuiruntime.operator.resource;

import static org.junit.jupiter.api.Assertions.assertEquals;

import io.fabric8.kubernetes.client.utils.KubernetesSerialization;
import java.time.Instant;
import org.junit.jupiter.api.Test;
import tools.jackson.databind.JsonNode;

/** Operator R4, R5, D5 and D21: a FactoryJob as the API server returns it. */
class FactoryJobTest {
    private static final KubernetesSerialization SERIALIZATION = new KubernetesSerialization();

    // a job with fields the operator doesn't know: nested objects, a float, a null, arrays
    private static final String JOB = """
            {"version": 1, "kind": "claude", "attempt": 2, "prompt": null, "inputs": [],
             "limits": {"timeout_s": 3600, "max_budget_usd": 2.5},
             "tools": {"allowed_tools": ["Read", "Grep"], "credentials": false},
             "added_later": {"nested": {"deeper": [1, "two", null]}}}
            """;

    // an outcome with nulls, an empty array and a field the operator doesn't know
    private static final String OUTCOME = """
            {"version": 1, "state": "failed", "reason": "setup", "detail": "no bucket", "session_id": null,
             "cost_usd": 0.5, "warnings": [], "added_later": {"nested": [1, null]}}
            """;

    private static final String RESOURCE = """
            {"apiVersion": "shibui-runtime.crichter.io/v1alpha1", "kind": "FactoryJob",
             "metadata": {"name": "00000000-0000-4000-8000-000000000002-a2"},
             "spec": {"job": %s, "taskId": "00000000-0000-4000-8000-000000000001",
                      "jobId": "00000000-0000-4000-8000-000000000002", "attempt": 2, "repo": "runtime",
                      "pool": "default"},
             "status": {"phase": "Running", "startedAt": "2026-12-07T10:00:00Z", "restarts": 1, "outcome": %s}}
            """.formatted(JOB, OUTCOME);

    @Test
    void keepsTheJobWholeAndTheFieldsBesideIt() {
        FactoryJob read = SERIALIZATION.unmarshal(RESOURCE, FactoryJob.class);
        FactoryJobSpec spec = read.getSpec();
        assertEquals(SERIALIZATION.unmarshal(JOB, JsonNode.class), spec.getJob());
        assertEquals("00000000-0000-4000-8000-000000000001", spec.getTaskId());
        assertEquals("00000000-0000-4000-8000-000000000002", spec.getJobId());
        assertEquals(2, spec.getAttempt());
        assertEquals("runtime", spec.getRepo());
        assertEquals("default", spec.getPool());

        FactoryJob back = SERIALIZATION.unmarshal(SERIALIZATION.asJson(read), FactoryJob.class);
        assertEquals(spec.getJob(), back.getSpec().getJob());
    }

    @Test
    void writesItsStatusAsTheDefinitionDeclaresIt() {
        FactoryJob read = SERIALIZATION.unmarshal(RESOURCE, FactoryJob.class);
        FactoryJobStatus status = read.getStatus();
        assertEquals(FactoryJobPhase.Running, status.getPhase());
        assertEquals(Instant.parse("2026-12-07T10:00:00Z"), status.getStartedAt());
        assertEquals(1, status.getRestarts());

        // R5, D21: the outcome kept whole, nulls and unknown fields included
        assertEquals(SERIALIZATION.unmarshal(OUTCOME, JsonNode.class), status.getOutcome());

        JsonNode written = SERIALIZATION.convertValue(status, JsonNode.class);
        assertEquals("Running", written.get("phase").asString());
        assertEquals("2026-12-07T10:00:00Z", written.get("startedAt").asString());
        assertEquals(SERIALIZATION.unmarshal(OUTCOME, JsonNode.class), written.get("outcome"));
    }
}
