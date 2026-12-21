---
paths:
  - ".github/workflows/ci.yml"
  - ".github/workflows/docs.yml"
  - ".github/workflows/cleanup.yml"
  - "Makefile"
  - "Dockerfile"
  - ".dockerignore"
  - "docker/**"
  - "pyproject.toml"
---

# The image, the build and CI

## CI

The GitHub Actions workflow `.github/workflows/ci.yml` (k8s D37, R5), on a push to master and on every pull request, a
fork's included (nothing else runs it), its jobs on `ubuntu-24.04`:

- **`test`**: `make check`, which runs `uv lock --check` first (`uv sync` and `uv run` would rewrite a stale lock),
  with a `postgres:16` service and its CI-only login, so the Postgres side runs, and fails instead of skipping without
  its URL (GitHub sets `CI`; store I2). uv and helm come from their release tarballs, each checked against its SHA256.
  A failing `test` stops the run, and a PR is merged only on green checks.
- **`operator`**, beside `test`: `make operator-check` (`./gradlew check` in `operator/`: the operator's tests,
  Spotless, javac's lint, Error Prone and the check of the committed definitions, operator D19). Its JDK comes from
  Temurin's release tarball at the workflow's `JDK_VERSION`, checked against `JDK_SHA256`, and the step fails unless
  `java -version` names that Temurin; no setup-java, Gradle action or cache.
- **`build`**, after `test` and `operator`: `make build` and `make operator-build` (the operator's image, from
  `operator/Dockerfile`), on every run, without `network=host` (why a host might need it:
  [docs/RUNTIME.md](../../docs/RUNTIME.md), "CI and releases"). The step "Build the image" reads the previous master
  commit from the event's payload with `jq` (`before` on a push, `pull_request.base.sha` on a pull request) and passes
  `make build` `cache_from=ghcr.io/christianrichter/shibui-runtime:<its first 8 hex digits>`, whose inline cache the
  build reads without a login; only on a push to master in `christianrichter/shibui-runtime` it also passes
  `inline_cache=1`, which writes the cache into the image the run pushes. Without that commit, its image or its cache
  the build is a full one, never a failed one (k8s D56). Only on a push to master in
  `christianrichter/shibui-runtime` it then pushes the image (`make upload`,
  `ghcr.io/christianrichter/shibui-runtime:<commit>`), then the operator's (`make operator-upload`,
  `ghcr.io/christianrichter/shibui-runtime-operator:<commit>`), in one step with one login, each push tried up to
  three times, with pauses of 10 and 30 seconds and a warning per failed try (k8s D37), and publishes the chart
  (`oci://ghcr.io/christianrichter/charts/shibui-runtime`, once per `Chart.yaml` `version`, with `make commit-hash` as
  its `appVersion`; only the registry's "not found" publishes, any other answer fails the run), its push tried up to
  three times as the images' are, each try asking the registry first. It is the only job with `packages: write`; its
  logins take the workflow's own token on stdin.
- **`deploy`**, after `build`, on the same master push only: a `POST` to the trigger URL in the secret
  `DEPLOY_TRIGGER_URL`, with `DEPLOY_TRIGGER_TOKEN` and `ref=master`, skipped without either secret; it doesn't wait for
  the deploy (k8s D9).

The workflow's `permissions` are `contents: read`, but for `build`'s `packages: write`; its only action is
`actions/checkout`, pinned by its commit SHA with its version in a comment, and its only secrets are the trigger's two.
`tests/test_factory_k8s.py` checks all of this (k8s A4, A10).

The docs site has a workflow of its own, `.github/workflows/docs.yml` (k8s D38), so that a failed site build never
holds up `ci.yml`. Only a push to master runs it, never a pull request. Its job `build`, on `ubuntu-24.04`, checks out
as `ci.yml` does, installs uv as `test` does, runs `make docs` and uploads `site/` with `actions/upload-pages-artifact`;
then `publish`, in the environment `github-pages`, deploys it with `actions/deploy-pages`, only in
`christianrichter/shibui-runtime`, so a fork's run only builds. Its `permissions` are `contents: read`, but for
`publish`'s exactly `pages: write` and `id-token: write`; its only actions are `ci.yml`'s checkout and the two Pages
actions, each pinned by its commit SHA with its version in a comment; one `concurrency` group never cancels a started
run; it has no secret. `tests/test_factory_k8s.py` checks all of this (k8s A4: D38).

The registry's cleanup has a workflow of its own too, `.github/workflows/cleanup.yml` (k8s D55), so that a failed
cleanup never holds up `ci.yml`. It runs on the schedule `0 4 * * 1` and by hand (`workflow_dispatch`, its boolean input
`dry_run`, default true: a run by hand deletes only with `dry_run` false, a scheduled one always), its one job
`cleanup`, on `ubuntu-24.04`, only in `christianrichter/shibui-runtime`. Its one step installs nothing: it lists the
versions of the two images and of the chart with `gh api` (every page), reads the `appVersion` of the chart's 5 highest
versions from the registry with `curl` (an anonymous pull token, then each version's manifest and config blob), and,
after every read, deletes each version of the two images that D55 doesn't keep, never one of the chart's. A failed read
deletes nothing and fails the run; a refused delete fails it after the rest were tried. Its `permissions` are
`contents: read`, but for its job's exactly `packages: write`; it has no checkout, no action and no secret, and its only
expressions are the job's `if:` and the step's `env:` (the token, the event's name, `inputs.dry_run`).
`tests/test_factory_k8s.py` checks the file and runs the step with a stub `gh` and a stub `curl` on made-up listings
(k8s A4: D55).

`make upload`, `make operator-upload` and `make commit-hash` are CI's. `make upload` pushes
`<registry>/<scope>/<name>:<commit>` and `make operator-upload` `<registry>/<scope>/shibui-runtime-operator:<commit>`,
by default the published images; neither has a login of its own: the caller logs in.

uv's version is set in four places, moved together: `ci.yml` and `docs.yml` (each `UV_VERSION` and `UV_SHA256`, the
release tarball's; a test checks that the two workflows' are equal), the `Dockerfile`'s
`COPY --from=ghcr.io/astral-sh/uv:<version>`, and `[tool.uv] required-version` in `pyproject.toml` (a floor).

helm's version is set in two places, moved together: the workflow's `HELM_VERSION` and `HELM_SHA256` and the
`Dockerfile`'s `HELM_VERSION` and `HELM_SHA256`, so that CI and a job render the chart with the same helm.

The JDK's version is set in three places, moved together: the `Dockerfile`'s `JDK_VERSION` and `JDK_SHA256`; the
workflow's, which CI's job `operator` uses (a test checks that they are equal); and `operator/Dockerfile`'s
`TEMURIN_VERSION`, the same version with its `+` written `_`, the tag of the Temurin images the operator's image builds
on (`test_the_operators_image` checks it).

## The image

The image's entrypoint is the factory worker; it holds no clone of a target repo and no plugin (worker D26). It is
pushed nowhere but by the workflow, to ghcr.io ([docs/RUNTIME.md](../../docs/RUNTIME.md), which also has
`.env.docker`'s variables, `docker/.env`, and a shell in the image, "Run"). `.dockerignore` is an allowlist and the
Dockerfile copies named files, not `.`, so `.env.docker`, `.git` and `.venv` stay out of the layers. A new file the
build reads goes into both.

The operator's image, `operator/Dockerfile`, has an allowlist of its own, `operator/Dockerfile.dockerignore`
(BuildKit's ignore file of that Dockerfile): `operator/` without `build/` and `.gradle/`, and `docs/specs/schemas/`. A
new file its build reads goes there. It runs as `USER 10001:10001`.
