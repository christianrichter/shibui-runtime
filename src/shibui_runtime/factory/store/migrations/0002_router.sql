-- M3's migration (docs/specs/store.md D7, R17 to R20): the router's decisions and what a task's playbook needs. None of
-- it is specific to a workflow (DESIGN.md principle 7). An applied migration never changes (R3).

-- R18: a task's playbook; the rows M2 wrote carry a job template, which the playbook `job` runs, and their jobs get its
-- template's name, so a reply to an M2 task resumes its session (playbooks R9, R12)
ALTER TABLE tasks ADD COLUMN playbook text;
UPDATE tasks SET playbook = 'job';
ALTER TABLE tasks ALTER COLUMN playbook SET NOT NULL;
ALTER TABLE tasks ALTER COLUMN template DROP NOT NULL;
ALTER TABLE tasks ADD COLUMN spec text;
ALTER TABLE tasks ADD COLUMN workspace jsonb;
ALTER TABLE tasks ADD COLUMN decision_due_at timestamptz;
ALTER TABLE tasks ADD COLUMN decision_trigger jsonb;
UPDATE jobs SET template = 'job' WHERE template IS NULL;

-- R19
ALTER TABLE jobs ADD COLUMN params jsonb NOT NULL DEFAULT '{}';
ALTER TABLE messages ADD COLUMN taken_at timestamptz;
ALTER TABLE messages ADD COLUMN approves_job_id uuid REFERENCES jobs (id);

-- R17: every router call (orchestrator R26), never deleted (R20)
CREATE TABLE decisions (
    id                uuid PRIMARY KEY,
    task_id           uuid NOT NULL REFERENCES tasks (id),
    trigger           jsonb NOT NULL,
    call              integer NOT NULL CHECK (call IN (1, 2)),
    input             jsonb NOT NULL,
    playbook          text NOT NULL,
    playbook_version  text NOT NULL,
    frame_version     text NOT NULL,
    model             text NOT NULL,
    claude_version    text NOT NULL,
    output            jsonb,
    failure           text,
    action            text,
    reason            text,
    verdict           text NOT NULL,
    job_id            uuid REFERENCES jobs (id),
    message_id        uuid REFERENCES messages (id),
    cost_usd          double precision,
    duration_s        double precision,
    created_at        timestamptz NOT NULL
);

CREATE INDEX decisions_by_task ON decisions (task_id, created_at);
CREATE INDEX tasks_decision_due ON tasks (decision_due_at) WHERE decision_due_at IS NOT NULL;
