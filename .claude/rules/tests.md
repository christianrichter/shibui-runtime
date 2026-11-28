---
paths:
  - "tests/**"
---

# The tests

- The helpers: the package's `shibui_runtime.factory.testing` (playbooks R19: `Story`, the task's, job's and
  message's rows, the clock, a prompt's steps, a template's allow and deny rules, the prose's sections, `RESTATED`),
  `factory_fakes.py` (stub claude, broker, S3, git), `factory_rows.py` (the received, outbox and decision rows,
  `later`), `factory_router.py` (the router's stub claude), `factory_world.py` (the orchestrator's world),
  `factory_http.py` and `factory_api_server.py` (the API served), `factory_client_api.py` (the clients' fake API,
  `FakeApi`, used by the `srt` and TUI suites), `factory_samples.py` (software-change's results), `factory_prompts.py`
  (every built-in playbook's rendered case), `blog_post_support.py` (blog-post's cases and results, from the package
  and the standard library only), `factory_linear.py` and `factory_linear_server.py` (a fake Linear, the service
  served), `factory_pg.py` (the record suites' Postgres), `factory_starter.py` (the starter's stub kubectl and
  harness), `fixtures/factory/`.
- `test_factory_k8s.py` renders `k8s/base` through its overlay `fixtures/factory/k8s-overlay/` (k8s D33's list)
  with `kubectl kustomize`, so the suite needs `kubectl` on PATH.
- The Postgres side by hand, against x500's Postgres: `kubectl --context microk8s -n factory port-forward svc/postgres
  5433:5432`, then, with the URL built from `docker/.env` by the shell (store I2):
  `(. docker/.env; FACTORY_TEST_DATABASE_URL=postgresql://factory:$FACTORY_POSTGRES_PASSWORD@127.0.0.1:5433/factory_test uv run pytest …)`.
  The suites refuse every database but `factory_test`.
- A factory job has no Postgres, so without a URL the Postgres side skips there and runs in CI. A job can still run it:
  install `pgserver` (PyPI, a Postgres bundled in the wheel) into a venv under `local_state/`, start it, and point
  `FACTORY_TEST_DATABASE_URL` at a `factory_test` database on it (jobs did so on Nov 15 2026, 0 tests skipped).
