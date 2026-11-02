-- M2's tables (docs/specs/store.md R6 to R11). An applied migration never changes (R3): a change is a new file.

CREATE TABLE schema_migrations (
    number      integer PRIMARY KEY,
    name        text NOT NULL,
    sha256      text NOT NULL,
    applied_at  timestamptz NOT NULL DEFAULT now()
);

-- R6
CREATE TABLE tasks (
    id          uuid PRIMARY KEY,
    repo        text NOT NULL,
    ref         text NOT NULL,
    template    jsonb NOT NULL,
    state       text NOT NULL CHECK (state IN ('running', 'waiting', 'done', 'failed', 'cancelled')),
    phase       text,
    question    text,
    status_seq  integer NOT NULL DEFAULT 0,
    cost_usd    double precision NOT NULL DEFAULT 0,
    source      text NOT NULL,
    created_at  timestamptz NOT NULL,
    updated_at  timestamptz NOT NULL,
    ended_at    timestamptz
);

-- R7
CREATE TABLE jobs (
    id                  uuid PRIMARY KEY,
    task_id             uuid NOT NULL REFERENCES tasks (id),
    kind                text NOT NULL DEFAULT 'claude',
    template            text,
    state               text NOT NULL CHECK (state IN ('queued', 'running', 'finished', 'failed', 'lost')),
    attempt             integer NOT NULL,
    spec                jsonb NOT NULL,
    session_id          uuid,
    resumes_job_id      uuid REFERENCES jobs (id),
    reported_session_id uuid,
    created_at          timestamptz NOT NULL,
    published_at        timestamptz,
    started_at          timestamptz,
    ended_at            timestamptz,
    lease_until         timestamptz,
    last_heartbeat_at   timestamptz,
    last_message_at     timestamptz,
    worker              text,
    claude_version      text,
    heartbeat_s         integer,
    result              jsonb,
    failure_reason      text,
    failure_detail      text,
    cost_usd            double precision,
    num_turns           integer,
    duration_s          double precision,
    artifact_keys       jsonb NOT NULL DEFAULT '[]',
    warnings            jsonb NOT NULL DEFAULT '[]',
    second_worker       text,
    second_run_ended    boolean NOT NULL DEFAULT false,
    second_final_at     timestamptz
);

-- R8
CREATE TABLE messages (
    id          uuid PRIMARY KEY,
    task_id     uuid NOT NULL REFERENCES tasks (id),
    kind        text NOT NULL CHECK (kind IN ('prompt', 'reply', 'approval', 'cancel', 'question')),
    text        text NOT NULL,
    approved    boolean,
    source      text NOT NULL,
    job_id      uuid REFERENCES jobs (id),
    refused     boolean NOT NULL DEFAULT false,
    created_at  timestamptz NOT NULL
);

-- R9: no foreign keys, since a message can name a task or job that doesn't exist (`unknown`)
CREATE TABLE received (
    id          uuid PRIMARY KEY,
    queue       text NOT NULL,
    type        text NOT NULL,
    task_id     uuid,
    job_id      uuid,
    attempt     integer,
    body        jsonb NOT NULL,
    effect      text NOT NULL
                CHECK (effect IN ('applied', 'stale_attempt', 'after_end', 'unknown', 'refused')),
    received_at timestamptz NOT NULL
);

-- R10
CREATE TABLE outbox (
    command_id   uuid PRIMARY KEY,
    task_id      uuid NOT NULL REFERENCES tasks (id),
    type         text NOT NULL,
    body         jsonb NOT NULL,
    created_at   timestamptz NOT NULL,
    published_at timestamptz
);

-- R11: the queries the specs name
CREATE INDEX tasks_by_creation ON tasks (created_at DESC);
CREATE INDEX jobs_by_task ON jobs (task_id, created_at);
CREATE INDEX jobs_running_by_lease ON jobs (lease_until) WHERE state = 'running';
CREATE INDEX jobs_unpublished ON jobs (created_at) WHERE state = 'queued' AND published_at IS NULL;
CREATE INDEX messages_by_task ON messages (task_id, created_at);
CREATE INDEX outbox_unpublished ON outbox (created_at) WHERE published_at IS NULL;
