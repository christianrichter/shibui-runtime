-- A task's stint (docs/specs/store.md R24, D10; orchestrator R41, D32): the limits of a task's playbook count per
-- stint, from the task's start or from Christian's reply that starts a new one. `stint_started_at` is when the current
-- stint started, empty for the first, which counts from the task's start; `stint_base_cost_usd` the task's cost then,
-- so the stint's cost is `cost_usd - stint_base_cost_usd`. `messages.at_limit` marks a question the router asked at a
-- limit (orchestrator R34). It changes no row: every task is in its first stint with base 0, every question unflagged.
-- An applied migration never changes (R3).

ALTER TABLE tasks ADD COLUMN stint_started_at timestamptz;
ALTER TABLE tasks ADD COLUMN stint_base_cost_usd double precision NOT NULL DEFAULT 0;
ALTER TABLE messages ADD COLUMN at_limit boolean NOT NULL DEFAULT false;
