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

GitLab CI (`.gitlab-ci.yml`), test → build → upload → release → deploy, every job but `version` one make target in the
builder image `disco-builder` (the `default: image`, with uv, a Python 3.12, Docker, the AWS CLI, kubectl and
kustomize):

- **`test`**, on every pipeline: `make check`, which runs `uv lock --check` first (`uv sync` and `uv run` would rewrite
  a stale lock), with a `postgres:16` service, so the Postgres side runs, and fails instead of skipping without its URL
  (store I2). Its JUnit and coverage reports show in the pipeline and the MR. A failing `test` stops the pipeline, and
  the project merges an MR only on a green pipeline.
- **`build`** (`make build`, on x500, every pipeline: a branch builds and pushes nothing) and **`upload`** (master
  only: `:<commit>` to registry.matheplus.ninja); **`version`** (manual, master) tags the next semver with go-semrel
  (the squash template's `fix:` gives a patch), and the tag's pipeline pushes to ECR. The registries:
  [docs/RUNTIME.md](../../docs/RUNTIME.md) ("CI and releases").
- **`deploy-k8s`** (master only, with the GitLab group's `K8S_CONFIG`, which `.common` writes to `/kubeconfig`;
  RUNTIME.md's "K8S_CONFIG"): `make -C k8s apply env=x500` after `upload`, so every merge deploys to x500, one at a time
  (`resource_group: x500`); a failed apply or rollout fails the pipeline (k8s D9, R5, R11).

`make upload` and `make release` are CI's. All AWS calls use the profile `richter` locally (`AWS` in the Makefile); CI
has the group's AWS keys.

uv's version is set in three places, moved together: the builder image (`disco-builder`'s Dockerfile, then the
`default: image` here), the `Dockerfile`'s `COPY --from=ghcr.io/astral-sh/uv:<version>`, and
`[tool.uv] required-version` in `pyproject.toml` (a floor).

## The image

The image's entrypoint is the factory worker; it holds no clone of a target repo and no plugin (worker D26). Push it
nowhere but CI's registries ([docs/RUNTIME.md](../../docs/RUNTIME.md), which also has `.env.docker`'s variables,
`docker/.env`, and a shell in the image, "Run"). `.dockerignore` is an allowlist and the Dockerfile copies named files,
not `.`, so `.env.docker`, `.git` and `.venv` stay out of the layers. A new file the build reads goes into both.
