-- M12's record (docs/specs/store.md D20, R42 to R44; orchestrator D56 to D60, R64, R66 to R71): `workspace_versions`,
-- every version of a workspace the orchestrator took, with its spec (as its check read it, the object its version was
-- taken of), inserted once and never changed; `workspaces`, each `Workspace`'s current version, NULL once its
-- `Workspace` was deleted, which the foreign key doesn't check (a NULL in it passes); and `tasks.workspace`,
-- `tasks.workspace_version`, `jobs.workspace` and `jobs.workspace_version`, the workspace that had a task's repo as a
-- target when the task was recorded and the one a job's spec holds, each with its version, without a foreign key, NULL
-- for every row before it and for a repo from the mounted files. It changes no row. An applied migration never changes
-- (R3).

CREATE TABLE workspace_versions (
    name         text NOT NULL,
    version      text NOT NULL,
    spec         jsonb NOT NULL,
    recorded_at  timestamptz NOT NULL,
    PRIMARY KEY (name, version)
);

CREATE TABLE workspaces (
    name        text PRIMARY KEY,
    version     text,
    changed_at  timestamptz NOT NULL,
    FOREIGN KEY (name, version) REFERENCES workspace_versions (name, version)
);

ALTER TABLE tasks ADD COLUMN workspace text;
ALTER TABLE tasks ADD COLUMN workspace_version text;
ALTER TABLE jobs ADD COLUMN workspace text;
ALTER TABLE jobs ADD COLUMN workspace_version text;
