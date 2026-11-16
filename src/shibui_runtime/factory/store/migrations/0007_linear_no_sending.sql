-- The Linear adapter's record no longer keeps what a prompt was about to send (docs/specs/store.md R28; linear R38,
-- R10, D25): each write to the API carries an ID the API takes once, so a write whose answer was lost is sent again,
-- and `linear_prompts.sending` has nothing left to hold. Postgres drops a column in its catalog only: it rewrites no
-- row, and its lock lasts a moment. An applied migration never changes (R3).

ALTER TABLE linear_prompts DROP COLUMN sending;
