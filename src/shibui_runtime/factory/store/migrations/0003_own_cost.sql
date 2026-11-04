-- A job's own cost (docs/specs/store.md D8; orchestrator R18, D30). A job's final message reports Claude Code's
-- `total_cost_usd`, which for a resumed or forked session is the session's running total. `jobs.cost_usd` becomes the
-- job's own cost, the reported total moves to `jobs.session_cost_usd`, and the jobs and tasks recorded so far are
-- computed again. The runner applies this file in one transaction (R1): a refusal below leaves everything as it was.
-- An applied migration never changes (R3).

-- 1. The column: the running total the job's final message reported (R7)
ALTER TABLE jobs ADD COLUMN session_cost_usd double precision;

-- 2. The data the decisions don't cover is refused, naming the job (and in 3b)
DO $$
DECLARE
    bad uuid;
BEGIN
    -- a row started twice whose final messages aren't in `received`
    SELECT j.id INTO bad FROM jobs j
    WHERE j.second_final_at IS NOT NULL
      AND NOT EXISTS (
        SELECT 1 FROM received r
        WHERE r.job_id = j.id AND r.attempt = j.attempt AND r.effect = 'applied' AND r.type IN ('finished', 'failed'))
    LIMIT 1;
    IF bad IS NOT NULL THEN
        RAISE EXCEPTION '0003: job % was started twice and has no final message in received', bad;
    END IF;
    -- more than one final message of an attempt that isn't recorded as started twice (a third `started`, D11)
    SELECT j.id INTO bad FROM jobs j
    WHERE j.second_final_at IS NULL
      AND (SELECT count(*) FROM received r
           WHERE r.job_id = j.id AND r.attempt = j.attempt AND r.effect = 'applied'
             AND r.type IN ('finished', 'failed')) > 1
    LIMIT 1;
    IF bad IS NOT NULL THEN
        RAISE EXCEPTION '0003: job % has more than one final message and no second one recorded', bad;
    END IF;
END
$$;

-- 3. The reported total: a job's `cost_usd` so far; for a row started twice, whose `cost_usd` is both runs' totals
-- added, its first final message with a cost, by arrival (orchestrator R17)
UPDATE jobs SET session_cost_usd = cost_usd WHERE second_final_at IS NULL;
UPDATE jobs j SET session_cost_usd = (
    SELECT (r.body->>'cost_usd')::double precision FROM received r
    WHERE r.job_id = j.id AND r.attempt = j.attempt AND r.effect = 'applied' AND r.type IN ('finished', 'failed')
      AND r.body->>'cost_usd' IS NOT NULL
    ORDER BY r.received_at, r.id
    LIMIT 1)
WHERE j.second_final_at IS NOT NULL;

-- 3b. A job with a total whose session its spec doesn't explain is refused, naming the job: a session the
-- orchestrator's `SessionSpec` wouldn't read (its mode rules, and both IDs in a form it reads), a session ID step 4's
-- cast wouldn't read, or a reported session other than the one the job writes to. Only a job with a total counts: a
-- job without one keeps its cost and is never a base, whatever its sessions; of the job a retried fork names
-- (`resumes_job_id`), step 4 reads only the session it reported, the one the fork continued.
DO $$
DECLARE
    bad uuid;
    val text;
BEGIN
    -- SessionSpec's mode rules that read no ID: a known mode; `new` with its own ID and no source; a source otherwise
    SELECT j.id INTO bad FROM jobs j
    WHERE j.session_cost_usd IS NOT NULL
      AND (COALESCE(j.spec->'session'->>'mode', '') NOT IN ('new', 'resume', 'fork')
           OR (j.spec->'session'->>'mode' = 'new'
               AND (j.spec->'session'->>'session_id' IS NULL OR j.spec->'session'->>'source_session_id' IS NOT NULL))
           OR (j.spec->'session'->>'mode' IN ('resume', 'fork') AND j.spec->'session'->>'source_session_id' IS NULL)
           OR (j.reported_session_id IS NOT NULL AND j.reported_session_id IS DISTINCT FROM j.session_id))
    ORDER BY j.created_at, j.id
    LIMIT 1;
    IF bad IS NOT NULL THEN
        RAISE EXCEPTION '0003: job % has a total and a session its spec does not explain', bad;
    END IF;
    -- both IDs in a form step 4's cast and SessionSpec read: 32 hex digits, or 8-4-4-4-12 with or without braces, in
    -- either case. The cast also takes hyphens after any four digits and braces around 32 digits, SessionSpec also
    -- `urn:uuid:`; the orchestrator itself writes 8-4-4-4-12 in lower case.
    SELECT j.id, f.value INTO bad, val
    FROM jobs j
    CROSS JOIN LATERAL (VALUES (j.spec->'session'->>'session_id'), (j.spec->'session'->>'source_session_id')) AS f (value)
    WHERE j.session_cost_usd IS NOT NULL
      AND f.value !~* '^([0-9a-f]{32}|[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}|\{[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}\})$'
    ORDER BY j.created_at, j.id
    LIMIT 1;
    IF bad IS NOT NULL THEN
        RAISE EXCEPTION '0003: job % has a total and a session ID, %, that the cast or the orchestrator can''t read',
            bad, val;
    END IF;
    -- SessionSpec's rules on the IDs, now that every one of a job with a total casts: a resume writes its source, a
    -- fork never does (CASE, so that no cast runs on a job without a total)
    SELECT j.id INTO bad FROM jobs j
    WHERE CASE
        WHEN j.session_cost_usd IS NULL OR j.spec->'session'->>'session_id' IS NULL THEN false
        WHEN j.spec->'session'->>'mode' = 'resume'
            THEN (j.spec->'session'->>'session_id')::uuid <> (j.spec->'session'->>'source_session_id')::uuid
        WHEN j.spec->'session'->>'mode' = 'fork'
            THEN (j.spec->'session'->>'session_id')::uuid = (j.spec->'session'->>'source_session_id')::uuid
        ELSE false
    END
    ORDER BY j.created_at, j.id
    LIMIT 1;
    IF bad IS NOT NULL THEN
        RAISE EXCEPTION '0003: job % has a total and a session its spec does not explain', bad;
    END IF;
END
$$;

-- 4. Each job's base (orchestrator R18): 0 for a new session; for a resume or a fork, the reported total of the newest
-- job of the task before it whose reported session is the spec's source and that reported a total; failing that, the
-- same for the session the `resumes_job_id` job reported (R29's resume retry of a fork); failing that, 0. The bases
-- read only the totals of step 3. The own cost is the total less the base, at least 0; for a row started twice, the
-- sum of each run's own cost against the same base. A row without a total keeps its cost.
WITH sessions AS (
    SELECT j.id, j.task_id, j.created_at, j.attempt, j.resumes_job_id, j.second_final_at, j.session_cost_usd,
           j.spec->'session'->>'mode' AS mode,
           (j.spec->'session'->>'source_session_id')::uuid AS source
    FROM jobs j
    WHERE j.session_cost_usd IS NOT NULL
),
bases AS (
    SELECT s.*,
           CASE WHEN s.mode = 'new' THEN 0::double precision
           ELSE COALESCE(
               (SELECT k.session_cost_usd FROM jobs k
                WHERE k.task_id = s.task_id AND k.id <> s.id AND (k.created_at, k.id) < (s.created_at, s.id)
                  AND k.reported_session_id = s.source AND k.session_cost_usd IS NOT NULL
                ORDER BY k.created_at DESC, k.id DESC
                LIMIT 1),
               (SELECT k.session_cost_usd FROM jobs k, jobs resumed
                WHERE resumed.id = s.resumes_job_id
                  AND k.task_id = s.task_id AND k.id <> s.id AND (k.created_at, k.id) < (s.created_at, s.id)
                  AND k.reported_session_id = resumed.reported_session_id AND k.session_cost_usd IS NOT NULL
                ORDER BY k.created_at DESC, k.id DESC
                LIMIT 1),
               0::double precision)
           END AS base
    FROM sessions s
),
own AS (
    SELECT b.id,
           CASE WHEN b.second_final_at IS NULL THEN GREATEST(b.session_cost_usd - b.base, 0)
           ELSE (SELECT sum(GREATEST((r.body->>'cost_usd')::double precision - b.base, 0)) FROM received r
                 WHERE r.job_id = b.id AND r.attempt = b.attempt AND r.effect = 'applied'
                   AND r.type IN ('finished', 'failed') AND r.body->>'cost_usd' IS NOT NULL)
           END AS cost
    FROM bases b
)
UPDATE jobs j SET cost_usd = own.cost FROM own WHERE j.id = own.id;

-- 5. Each task's cost: its jobs' own costs and its router calls' (R6)
UPDATE tasks t SET cost_usd =
    COALESCE((SELECT sum(j.cost_usd) FROM jobs j WHERE j.task_id = t.id), 0)
    + COALESCE((SELECT sum(d.cost_usd) FROM decisions d WHERE d.task_id = t.id), 0);
