"""The factory worker (docs/specs/worker.md): one job spec per container, then it exits.

`python3 -m shibui_runtime.factory.worker` takes one message from `factory.jobs.<pool>`, clones the job's repo,
restores the session it continues, runs `claude -p` with the job's result schema, streams the run to
`factory.events`, uploads the session and the artifacts to S3, and reports the result through `factory.results-in`.
"""
