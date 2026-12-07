package io.crichter.shibuiruntime.operator.sync;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertTrue;

import io.fabric8.kubernetes.client.utils.KubernetesSerialization;
import org.junit.jupiter.api.Test;
import tools.jackson.databind.JsonNode;

/** Operator R22 and contracts R19: the sync call's classes, generated from the contracts' JSON Schemas. */
class SyncCallTest {
    private static final KubernetesSerialization SERIALIZATION = new KubernetesSerialization();

    @Test
    void writesAReportAsTheContractNamesItsFields() {
        JobObserved report = new JobObserved();
        report.setPhase(JobObserved.Phase.FAILED);
        report.setExitCode(137);
        report.setReason(JobObserved.Reason.OOM_KILLED);
        report.setMessage("OOMKilled");
        report.setRestarts(0);
        String expected = """
                {"version": 1, "phase": "Failed", "exit_code": 137, "reason": "OOMKilled", "message": "OOMKilled",
                 "restarts": 0}
                """;
        assertEquals(
                SERIALIZATION.unmarshal(expected, JsonNode.class), SERIALIZATION.convertValue(report, JsonNode.class));
    }

    @Test
    void readsTheAnswer() {
        JobObservedAnswer answer =
                SERIALIZATION.unmarshal("{\"version\": 1, \"recorded\": true}", JobObservedAnswer.class);
        assertTrue(answer.getRecorded());
        assertEquals(1, answer.getVersion());
    }
}
