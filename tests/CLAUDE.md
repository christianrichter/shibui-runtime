# The tests

- The helpers: the package's `shibui_runtime.factory.testing` (playbooks R19: `Story`, the task's, job's and
  message's rows, the clock, a prompt's steps, a template's allow and deny rules, the prose's sections, `RESTATED`),
  `factory_fakes.py` (stub claude, S3, git),
  `test_factory_api.py`'s `FakeCluster` (the API's Kubernetes client, api A12), `factory_rows.py` (the decision rows,
  `later`), `factory_router.py` (the router's stub claude), `factory_world.py` (the orchestrator's world: each task a
  run and each input a `RunMessage` through the run call, the status events from the record; the in-memory store, or
  the `store` a test gives, a `PgStore` for the scenarios `ON_BOTH_STORES` runs on Postgres too),
  `factory_http.py` and `factory_api_server.py` (the API served), `factory_client_api.py` (the clients' fake API,
  `FakeApi`, used by the `srt` suites), `factory_samples.py` (software-change's results), `factory_prompts.py`
  (every built-in playbook's rendered case), `factory_linear.py` and `factory_linear_server.py` (a fake Linear, the service
  served), `factory_pg.py` (the record suites' Postgres), `factory_sidecar_child.py` (the result sidecar in a child
  process, for its SIGTERM cases), `fixtures/factory/`.
- `test_factory_k8s.py` renders the chart `charts/factory/` with `helm template`, so the suite needs `helm` on PATH.
- The Postgres side by hand, against a deployment's Postgres: `kubectl -n <namespace> port-forward svc/postgres
  5433:5432`, then, with the URL built from `docker/.env` by the shell (store I2):
  `(. docker/.env; FACTORY_TEST_DATABASE_URL=postgresql://factory:$FACTORY_POSTGRES_PASSWORD@127.0.0.1:5433/factory_test uv run pytest …)`.
  The suites refuse every database but `factory_test`.
- A factory job has no Postgres, so without a URL the Postgres side skips there and runs in CI. A job can still run it:
  install `pgserver` (PyPI, a Postgres bundled in the wheel) into a venv under `local_state/`, start it, and point
  `FACTORY_TEST_DATABASE_URL` at a `factory_test` database on it (jobs did so on Nov 15 2026, 0 tests skipped).
