-- One typed trigger, and no second-run tracking (docs/specs/store.md D15, R29; orchestrator R13, R30). The runner
-- applies this file in one transaction (R1). An applied migration never changes (R3).

-- 1. A decision's trigger names its kind as the orchestrator's `Trigger` does: `reply`, `approval`, `rejection`,
-- `result` or `lost`. A stored `message` is a reply, and a stored `approval` whose message has `approved` false is a
-- rejection; the other keys stay.
UPDATE decisions SET trigger = jsonb_set(trigger, '{kind}', '"reply"') WHERE trigger->>'kind' = 'message';
UPDATE decisions d SET trigger = jsonb_set(d.trigger, '{kind}', '"rejection"')
WHERE d.trigger->>'kind' = 'approval'
  AND EXISTS (SELECT 1 FROM messages m WHERE m.id::text = d.trigger->>'message_id' AND m.approved = false);
UPDATE tasks SET decision_trigger = jsonb_set(decision_trigger, '{kind}', '"reply"')
WHERE decision_trigger->>'kind' = 'message';
UPDATE tasks t SET decision_trigger = jsonb_set(t.decision_trigger, '{kind}', '"rejection"')
WHERE t.decision_trigger->>'kind' = 'approval'
  AND EXISTS (SELECT 1 FROM messages m WHERE m.id::text = t.decision_trigger->>'message_id' AND m.approved = false);

-- 2. A second run's end is no longer tracked (orchestrator R13 to R17): its columns go. Postgres drops a column in its
-- catalog only: no row is rewritten, and its lock lasts a moment.
ALTER TABLE jobs DROP COLUMN second_run_ended;
ALTER TABLE jobs DROP COLUMN second_final_at;
ALTER TABLE jobs DROP COLUMN last_message_at;
