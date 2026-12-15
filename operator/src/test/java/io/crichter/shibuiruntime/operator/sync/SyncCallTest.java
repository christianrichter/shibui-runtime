package io.crichter.shibuiruntime.operator.sync;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertTrue;

import io.fabric8.kubernetes.client.utils.KubernetesSerialization;
import java.util.ArrayList;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import org.junit.jupiter.api.Test;
import tools.jackson.databind.JsonNode;

/**
 * Operator R22 and contracts R19, R22, R23: the sync call's, the run call's and the playbook call's classes, generated
 * from the contracts' JSON Schemas.
 */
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

    /** Contracts R22: the run call's request with the contract's field names, `linearIssue` and `created_at`. */
    @Test
    void writesARunAsTheContractNamesItsFields() {
        RunSpec spec = new RunSpec();
        spec.setPlaybook("job");
        spec.setLinearIssue("ABC-1");
        ObservedMessage message = new ObservedMessage();
        message.setName("m");
        message.setType("reply");
        message.setCreatedAt("2026-12-13T10:00:00Z");
        ObservedFactoryJob factoryJob = new ObservedFactoryJob();
        factoryJob.setName("f");
        factoryJob.setRefused("spec.job: Required value");
        RunObserved run = new RunObserved();
        run.setUid("u");
        run.setSpec(spec);
        run.setDeleted(true);
        run.setMessages(List.of(message));
        run.setFactoryJobs(List.of(factoryJob));
        String expected = """
                {"version": 1, "uid": "u", "spec": {"playbook": "job", "linearIssue": "ABC-1"}, "deleted": true,
                 "messages": [{"name": "m", "type": "reply", "created_at": "2026-12-13T10:00:00Z"}],
                 "factory_jobs": [{"name": "f", "refused": "spec.job: Required value"}]}
                """;
        assertEquals(
                SERIALIZATION.unmarshal(expected, JsonNode.class),
                SERIALIZATION.unmarshal(SERIALIZATION.asJson(run), JsonNode.class));
    }

    /**
     * Contracts R22: `RunAnswer`'s `job`, an object without fields in its schema, read whole by the generated class
     * (the generator's `--enable-additional-properties`): nested objects, a float, a null, fields no schema names.
     */
    @Test
    void readsARunAnswerWithItsJobWhole() {
        String job = """
                {"version": 1, "job_id": "j", "limits": {"timeout_s": 3600, "max_budget_usd": 2.5}, "prompt": null,
                 "added_later": {"nested": [1, "two", null]}}
                """;
        RunAnswer answer = SERIALIZATION.unmarshal(
                "{\"recorded\": true, \"factory_jobs\": [{\"name\": \"f\", \"job\": %s}]}".formatted(job),
                RunAnswer.class);
        assertTrue(answer.getRecorded());
        Job read = answer.getFactoryJobs().getFirst().getJob();
        assertEquals(
                SERIALIZATION.unmarshal(job, JsonNode.class),
                SERIALIZATION.unmarshal(SERIALIZATION.asJson(read.getAdditionalProperties()), JsonNode.class));
    }

    /**
     * Contracts R23: `PlaybookObserved`'s `files` carried by the generated class as a map of file name to text, in the
     * order given, whatever the names and the texts; with `version` 1 and `deleted`.
     */
    @Test
    void writesAPlaybookWithItsFilesAsAMap() {
        Map<String, String> given = new LinkedHashMap<>();
        given.put("playbook.md", "---\nphases: [run]\n---\nThe prose.\n");
        given.put("job.schema.json", "{\"type\": \"object\"}");
        given.put(".hidden", "");
        given.put("a.b.c", "dots");
        given.put("prüfung.md", "ü");
        Files files = new Files();
        given.forEach(files::setAdditionalProperty);
        PlaybookObserved observed = new PlaybookObserved();
        observed.setFiles(files);
        observed.setDeleted(false);
        JsonNode written = SERIALIZATION.unmarshal(SERIALIZATION.asJson(observed), JsonNode.class);
        assertEquals(
                SERIALIZATION.unmarshal(
                        "{\"version\": 1, \"files\": %s, \"deleted\": false}".formatted(SERIALIZATION.asJson(given)),
                        JsonNode.class),
                written);
        List<String> names = new ArrayList<>();
        written.path("files").propertyNames().forEach(names::add);
        assertEquals(List.copyOf(given.keySet()), names);
    }

    /**
     * Contracts R23: `files` is an object, which may be empty in a call that says `deleted`, and the schema requires it
     * (playbook-observed.schema.json): an empty one is written as `{}`, not left out.
     */
    @Test
    void writesAnEmptyFilesObject() {
        PlaybookObserved observed = new PlaybookObserved();
        observed.setFiles(new Files());
        observed.setDeleted(true);
        assertEquals(
                SERIALIZATION.unmarshal("{\"version\": 1, \"files\": {}, \"deleted\": true}", JsonNode.class),
                SERIALIZATION.unmarshal(SERIALIZATION.asJson(observed), JsonNode.class));
    }

    /** Contracts R23: the playbook's version is `playbook_version`, the contract's `version` 1. */
    @Test
    void readsAPlaybookAnswer() {
        PlaybookAnswer answer = SERIALIZATION.unmarshal(
                "{\"version\": 1, \"ready\": false, \"playbook_version\": \"abc\", \"message\": \"job.md: broken\"}",
                PlaybookAnswer.class);
        assertEquals(
                List.of(1, false, "abc", "job.md: broken"),
                List.of(answer.getVersion(), answer.getReady(), answer.getPlaybookVersion(), answer.getMessage()));
    }

    @Test
    void readsTheAnswer() {
        JobObservedAnswer answer =
                SERIALIZATION.unmarshal("{\"version\": 1, \"recorded\": true}", JobObservedAnswer.class);
        assertTrue(answer.getRecorded());
    }
}
