-- M10's record (docs/specs/store.md D17, R37 to R39; orchestrator D51 to D53, R59, R61 to R63): `playbook_versions`,
-- every version of a playbook the orchestrator loaded, with its files (each name with its text, the dot entries left
-- out), inserted once and never changed; `playbooks`, each workspace playbook's current version, NULL once its
-- `Playbook` was deleted, which the foreign key doesn't check (a NULL in it passes); and `tasks.playbook_version` and
-- `jobs.playbook_version`, the version a task's playbook had when it was recorded and the one a job's spec was rendered
-- from, without a foreign key, NULL for every row before it. It changes no row. An applied migration never changes
-- (R3).

CREATE TABLE playbook_versions (
    name         text NOT NULL,
    version      text NOT NULL,
    files        jsonb NOT NULL,
    recorded_at  timestamptz NOT NULL,
    PRIMARY KEY (name, version)
);

CREATE TABLE playbooks (
    name        text PRIMARY KEY,
    version     text,
    changed_at  timestamptz NOT NULL,
    FOREIGN KEY (name, version) REFERENCES playbook_versions (name, version)
);

ALTER TABLE tasks ADD COLUMN playbook_version text;
ALTER TABLE jobs ADD COLUMN playbook_version text;
