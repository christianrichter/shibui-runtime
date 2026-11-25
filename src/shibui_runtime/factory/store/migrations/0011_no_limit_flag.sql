-- A question's limit flag goes (docs/specs/store.md R32; orchestrator R8, R41; playbooks D57): every reply of
-- Christian's starts a new stint, so nothing reads `messages.at_limit` any more. Postgres drops a column in its catalog
-- only: it rewrites no row, and its lock lasts a moment. An applied migration never changes (R3).

ALTER TABLE messages DROP COLUMN at_limit;
