-- The lease's columns go (docs/specs/store.md R33; orchestrator D42; contracts D20, M8's cleanup): a job's end comes
-- from the operator's report, and no job has a lease or heartbeats any more. The index `jobs_running_by_lease` goes
-- with `lease_until`, its column; `jobs.second_worker` stays, the record of the jobs started twice before it. Postgres
-- drops a column in its catalog only: it rewrites no row, and its lock lasts a moment. An applied migration never
-- changes (R3).

ALTER TABLE jobs DROP COLUMN lease_until, DROP COLUMN last_heartbeat_at, DROP COLUMN heartbeat_s;
