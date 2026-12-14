-- M9's record (docs/specs/store.md D16, R34, R35; orchestrator D47, D50, R54): `status_events`, each task's status
-- events, one row per event with its `seq`, which the orchestrator writes in the transaction of the change it reports
-- and the API reads; and `tasks.run_uid`, the `metadata.uid` of a task's `PlaybookRun`, empty for a task without a run.
-- It changes no row: the status events before it aren't in the table, and every task before it reads an empty
-- `run_uid`. An applied migration never changes (R3).

CREATE TABLE status_events (
    task_id     uuid NOT NULL REFERENCES tasks (id),
    seq         integer NOT NULL,
    event       jsonb NOT NULL,
    created_at  timestamptz NOT NULL,
    PRIMARY KEY (task_id, seq)
);

ALTER TABLE tasks ADD COLUMN run_uid uuid;
