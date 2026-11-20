-- The files attached to a task (docs/specs/store.md R31; inputs R8, D5): one row per file, written by the API in its
-- message's transaction, never updated or deleted (store R12). A name is taken once per task. It creates a table only,
-- and changes no row of an existing table. An applied migration never changes (R3).

CREATE TABLE inputs (
    task_id     uuid NOT NULL REFERENCES tasks (id),
    message_id  uuid NOT NULL REFERENCES messages (id),
    name        text NOT NULL,
    key         text NOT NULL,
    sha256      text NOT NULL,
    bytes       integer NOT NULL,
    created_at  timestamptz NOT NULL,
    PRIMARY KEY (task_id, name)
);
