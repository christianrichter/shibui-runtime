-- A task no longer pins shibuihq's workspace rules (docs/specs/store.md R30; orchestrator R39, worker R31): the worker
-- writes the factory's own workspace file for every job, and `tasks.workspace` has nothing left to hold. Postgres drops
-- a column in its catalog only: it rewrites no row, and its lock lasts a moment. An applied migration never changes
-- (R3).

ALTER TABLE tasks DROP COLUMN workspace;
