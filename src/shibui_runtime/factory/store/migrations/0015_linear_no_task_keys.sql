-- The Linear adapter's three foreign keys to `tasks` go (docs/specs/store.md D18, R41; linear D31, R38): the adapter
-- links a task at the API's 201, before the orchestrator records it (api D26), so `linear_tasks.task_id`,
-- `linear_prompts.task_id` and `linear_posts.task_id` name a task `tasks` may not hold yet, or ever (a refused run).
-- 0005 created the keys without names of their own, so they have Postgres's defaults. The key from
-- `linear_tasks.session_id` to `linear_sessions` stays. It changes no row, and no column, row or constraint of `tasks`;
-- dropping a key also drops Postgres's internal triggers on `tasks`. An applied migration never changes (R3).

ALTER TABLE linear_tasks DROP CONSTRAINT linear_tasks_task_id_fkey;
ALTER TABLE linear_prompts DROP CONSTRAINT linear_prompts_task_id_fkey;
ALTER TABLE linear_posts DROP CONSTRAINT linear_posts_task_id_fkey;
