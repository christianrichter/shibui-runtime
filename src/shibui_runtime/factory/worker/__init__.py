"""The factory worker (docs/specs/worker.md): one job spec per container, then it exits.

`python3 -m shibui_runtime.factory.worker` reads its job from its job file (`FACTORY_JOB_FILE`), clones the job's repo,
restores the session it continues, runs `claude -p` with the job's result schema, logs the run's live lines (worker
R42), uploads the session and the artifacts to S3, and writes its outcome as its container's termination message
(worker R36).
"""
