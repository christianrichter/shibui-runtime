-- The Linear adapter's record (docs/specs/store.md R22; linear R38, D14): which session holds which task, which prompts
-- were handled, what was posted, and the adapter's first start and sweep. Only the adapter reads or writes these
-- tables, and it touches no other: the one exception to store D4, R13 and R14. Linear's IDs are text. No row is
-- deleted (store R12). It creates tables and indexes only, and changes no row of an existing table. An applied
-- migration never changes (R3).

-- a Linear agent session, recorded with its first prompt; the issue and the URL empty for one without an issue (R12)
CREATE TABLE linear_sessions (
    id                text PRIMARY KEY,
    issue_id          text,
    issue_identifier  text,
    url               text,
    creator_id        text NOT NULL,
    waits_for_repo    boolean NOT NULL DEFAULT false,
    request           text,
    recorded_at       timestamptz NOT NULL
);

-- the link: one row per task; a session has any number, an issue's are found by its ID; seen_seq -1 when linked (R30)
CREATE TABLE linear_tasks (
    task_id     uuid PRIMARY KEY REFERENCES tasks (id),
    session_id  text NOT NULL REFERENCES linear_sessions (id),
    issue_id    text NOT NULL,
    seen_seq    integer NOT NULL DEFAULT -1,
    linked_at   timestamptz NOT NULL
);

-- a prompt, keyed by its activity's ID (R6, R35); no foreign key to linear_sessions: the webhook stores a prompt
-- before its session is recorded (R6, R11)
CREATE TABLE linear_prompts (
    id                  text PRIMARY KEY,
    created_at          timestamptz NOT NULL,
    user_id             text NOT NULL,
    signal              text,
    body                text NOT NULL,
    session_id          text NOT NULL,
    session_url         text,
    session_creator_id  text NOT NULL,
    issue_id            text,
    issue_identifier    text,
    came_by             text NOT NULL CHECK (came_by IN ('webhook', 'sweep')),
    arrived_at          timestamptz NOT NULL,
    sending             jsonb,
    handled_at          timestamptz,
    outcome             text CHECK (outcome IN ('started', 'forwarded', 'noted', 'refused', 'ignored')),
    task_id             uuid REFERENCES tasks (id)
);

-- a post with a key (R25): the ID Linear holds it under, none for a post without one (agentSessionUpdate)
CREATE TABLE linear_posts (
    key         text PRIMARY KEY,
    session_id  text NOT NULL,
    task_id     uuid REFERENCES tasks (id),
    linear_id   text,
    posted_at   timestamptz NOT NULL
);

-- the first start and the time the next sweep reads from (R36, R37): one row
CREATE TABLE linear_state (
    first_start  timestamptz NOT NULL,
    sweep_from   timestamptz NOT NULL
);

CREATE UNIQUE INDEX linear_state_one_row ON linear_state ((true));
CREATE INDEX linear_tasks_by_session ON linear_tasks (session_id);
CREATE INDEX linear_tasks_by_issue ON linear_tasks (issue_id);
CREATE INDEX linear_prompts_unhandled ON linear_prompts (created_at, id) WHERE handled_at IS NULL;
