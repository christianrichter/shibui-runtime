# The tests

- The helpers: the package's `shibui_runtime.factory.testing` (playbooks R19: `Story`, the task's, job's and
  message's rows, the clock, a prompt's steps, a template's allow and deny rules, the prose's sections, `RESTATED`),
  `factory_fakes.py` (stub claude, S3, git; the result sidecar's stand-in, `stand_in_sidecar`; a real SIGTERM to a
  worker in the test's process, `sigterm`; a job's part of its workspace, `job_workspace`), `factory_workspaces.py` (a
  `Workspace`'s spec and manifest, and orchestrator R65's cases, for `test_factory_workspaces.py`, `srt conf
  check`'s suite, the orchestrator's and the playbooks'; the fixture workspace, read from
  `fixtures/factory/conf/workspaces/fixture.yaml`, which `World` holds, `test_factory_api.py`'s `Api` records, each
  `Story` takes and `job_spec` carries for its targets),
  `test_factory_api.py`'s `FakeCluster` (the API's Kubernetes client, api A12), `factory_rows.py` (the decision rows,
  `later`), `factory_router.py` (the router's stub claude), `factory_world.py` (the orchestrator's world: each task a
  run and each input a `RunMessage` through the run call, each playbook a `Playbook` through the playbook call
  (`World.playbook()`), each workspace a `Workspace` through the workspace call (`World.workspace()`), the status
  events from the record; the in-memory store, or the `store` a test gives, a
  `PgStore` for the scenarios `ON_BOTH_STORES` runs on Postgres too),
  `factory_http.py` and `factory_api_server.py` (the API served), `factory_client_api.py` (the clients' fake API,
  `FakeApi`, used by the `srt` suites), `factory_samples.py` (software-change's results, which small-change's
  templates share), `factory_prompts.py` (every built-in playbook's rendered case), `factory_linear.py` and
  `factory_linear_server.py` (a fake Linear, the service served), `factory_pg.py` (the record suites' Postgres),
  `factory_sidecar_child.py` (the result sidecar in a child process, for its SIGTERM cases), `conftest.py` (the
  fixtures the suites share, `fake_api` and `live_lines`), `fixtures/factory/`.
- `test_factory_k8s.py` renders the chart `charts/factory/` with `helm template`, and runs CI's step "Build the image",
  which reads the event's payload with `jq`, so the suite needs `helm` and `jq` on PATH.
- The Postgres side by hand, against a deployment's Postgres: `kubectl -n <namespace> port-forward svc/postgres
  5433:5432`, then, with the URL built from `docker/.env` by the shell (store I2):
  `(. docker/.env; FACTORY_TEST_DATABASE_URL=postgresql://factory:$FACTORY_POSTGRES_PASSWORD@127.0.0.1:5433/factory_test uv run pytest …)`.
  The suites refuse every database but `factory_test`.
- A factory job has no Postgres, so without a URL the Postgres side skips there and runs in CI. A job runs it on a
  Postgres of its own, `pgserver` (PyPI, a Postgres bundled in the wheel), everything under `local_state/`, from the
  clone's root:

  ```bash
  uv venv local_state/pgvenv
  uv pip install --python local_state/pgvenv/bin/python pgserver
  # the server's data and socket in local_state/pg, its lock file in local_state/run; it outlives the command
  XDG_RUNTIME_DIR="$PWD/local_state/run" uv run --no-project --python local_state/pgvenv/bin/python python -c "import pgserver; pgserver.get_server('$PWD/local_state/pg', cleanup_mode=None).psql('CREATE DATABASE factory_test;')"
  # CI runs the deselected test: it reaches Postgres over TCP, and this server has only a Unix socket
  FACTORY_TEST_DATABASE_URL="postgresql://postgres@/factory_test?host=$PWD/local_state/pg" uv run pytest -vv --deselect tests/test_factory_store.py::test_a_statement_without_an_answer_fails_and_the_next_transaction_gets_a_new_connection
  local_state/pgvenv/lib/python3*/site-packages/pgserver/pginstall/bin/pg_ctl -D local_state/pg stop -m fast
  ```

  The run ends with `1 deselected` and no test skipped; the last line stops the server.
