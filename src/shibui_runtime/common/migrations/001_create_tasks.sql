CREATE TABLE IF NOT EXISTS tasks (
    correlation_id  TEXT PRIMARY KEY,
    workflow        TEXT NOT NULL,
    stage           TEXT NOT NULL,
    status          TEXT NOT NULL DEFAULT 'pending',
    iteration       INTEGER NOT NULL DEFAULT 1,
    max_iterations  INTEGER NOT NULL DEFAULT 3,
    original_prompt TEXT NOT NULL,
    repo            TEXT,
    session_id      TEXT,
    awaiting_input  BOOLEAN NOT NULL DEFAULT FALSE,
    envelope_json   JSONB NOT NULL,
    chat_history    JSONB NOT NULL DEFAULT '[]'::jsonb,
    error           TEXT,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    completed_at    TIMESTAMPTZ
);

CREATE INDEX IF NOT EXISTS idx_tasks_status ON tasks (status);
CREATE INDEX IF NOT EXISTS idx_tasks_created_at ON tasks (created_at DESC);
