-- A task's Linear issue (docs/specs/store.md R21; linear R39, D13): the issue a task's MR names, so that Christian's
-- merge closes it, and that the MR guard takes as the task's own (orchestrator R36). Empty for a task without one,
-- which every task before this migration is: no row changes, and a nullable column without a default rewrites none.
-- The API writes it with the task (R13); nothing changes it afterwards. An applied migration never changes (R3).

ALTER TABLE tasks ADD COLUMN linear_issue text;
