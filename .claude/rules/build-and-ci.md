---
paths:
  - ".gitlab-ci.yml"
  - "Makefile"
  - "Dockerfile"
  - ".dockerignore"
  - "docker/**"
  - "pyproject.toml"
---

# The image, the build and CI

## CI

GitLab CI (`.gitlab-ci.yml`), test → build → upload → release → deploy, every job but `version` and `deploy-k8s` one
make target in the builder image `disco-builder` (the `default: image`, with uv, a Python 3.12, Docker, the AWS
CLI, kubectl, kustomize, which no job here runs since `deploy-k8s` is a trigger, and helm):

- **`test`**, on every pipeline: `make check`, which runs `uv lock --check` first (`uv sync` and `uv run` would rewrite
  a stale lock), with a `postgres:16` service, so the Postgres side runs, and fails instead of skipping without its URL
  (store I2). Its JUnit and coverage reports show in the pipeline and the MR. A failing `test` stops the pipeline, and
  the project merges an MR only on a green pipeline.
- **`build`** (`make build network=host`, on x500, every pipeline: a branch builds and pushes nothing; why the host's
  network: [docs/RUNTIME.md](../../docs/RUNTIME.md), "CI and releases") and **`upload`** (master
  only: `:<commit>` to registry.matheplus.ninja); **`version`** (manual, master) tags the next semver with go-semrel
  (the squash template's `fix:` gives a patch), and the tag's pipeline pushes to ECR. The registries:
  [docs/RUNTIME.md](../../docs/RUNTIME.md) ("CI and releases").
- **`deploy-k8s`** (master only, after `upload` by stage order): a trigger of `stock2market/shibui-factory`'s pipeline
  on its master (`strategy: depend`), which deploys runtime's master head to x500; it passes no variable and takes that
  pipeline's result, so a failed deploy fails the pipeline (k8s D9, D33, R5).

`make upload` and `make release` are CI's. Locally, `AWS` in the Makefile uses the environment's `AWS_PROFILE`, or
AWS's default credentials without one; CI has the group's AWS keys.

uv's version is set in three places, moved together: the builder image (`disco-builder`'s Dockerfile, then the
`default: image` here), the `Dockerfile`'s `COPY --from=ghcr.io/astral-sh/uv:<version>`, and
`[tool.uv] required-version` in `pyproject.toml` (a floor).

helm's version is set in two places, moved together: the builder image (`disco-builder`'s `HELM_VERSION` and
`HELM_SHA256`, then the `default: image` here) and the `Dockerfile`'s `HELM_VERSION` and `HELM_SHA256`, so that CI and
a job render the chart with the same helm.

## The image

The image's entrypoint is the factory worker; it holds no clone of a target repo and no plugin (worker D26). Push it
nowhere but CI's registries ([docs/RUNTIME.md](../../docs/RUNTIME.md), which also has `.env.docker`'s variables,
`docker/.env`, and a shell in the image, "Run"). `.dockerignore` is an allowlist and the Dockerfile copies named files,
not `.`, so `.env.docker`, `.git` and `.venv` stay out of the layers. A new file the build reads goes into both.
