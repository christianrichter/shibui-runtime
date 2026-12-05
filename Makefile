COMMIT_HASH = $(shell git describe --match=NeVeRmAtCh --always --abbrev=8)

# the image `upload` pushes, <registry>/<scope>/<name>:<COMMIT_HASH>, by default the published one (docs/specs/k8s.md
# D37); a command line can set each
registry ?= ghcr.io
scope ?= christianrichter
name ?= shibui-runtime

# the network of the build's RUN steps: Docker's default bridge unless set; host for a host whose bridge can't reach
# Launchpad's PPA (docs/RUNTIME.md, "CI and releases")
network ?=

.PHONY: init
init:
	uv sync

.PHONY: lint
lint:
	uv run ruff check src tests

.PHONY: format
format:
	uv run ruff format src tests

.PHONY: format-check
format-check:
	uv run ruff format --check src tests

.PHONY: typecheck
typecheck:
	uv run mypy src

# the reports are for GitLab (the test job's artifacts: the MR's test summary and coverage of the changed lines)
.PHONY: test
test:
	uv run pytest --junitxml=reports/junit.xml --cov-report=xml:reports/coverage.xml

.PHONY: lock-check
lock-check:
	uv lock --check

# the factory's contract schemas (docs/specs/schemas/), generated from factory/contracts.py; a test fails when stale
.PHONY: schemas
schemas:
	uv run python -m shibui_runtime.factory.schemas docs/specs/schemas

# the docs site (zensical.toml) into site/, and its preview on localhost:8000; the docs group isn't in `make init`, and
# the docs workflow (.github/workflows/docs.yml, docs/specs/k8s.md D38) builds the site on master
.PHONY: docs
docs:
	uv run --group docs zensical build

.PHONY: docs-serve
docs-serve:
	uv run --group docs zensical serve

# what the CI test job runs. lock-check first: uv sync and uv run rewrite a stale uv.lock, so after them it would pass
.PHONY: check
check: lock-check init lint format-check typecheck test

# shibui-runtime is the local name a shell in the image runs (docs/RUNTIME.md, "Run"); the other tag is what upload
# pushes
.PHONY: build
build:
	docker build \
	$(if $(network),--network=$(network)) \
	-f Dockerfile \
	-t shibui-runtime \
	-t $(scope)/$(name):$(COMMIT_HASH) .

# the registry's login is the caller's (CI's)
.PHONY: upload
upload:
	docker tag $(scope)/$(name):$(COMMIT_HASH) $(registry)/$(scope)/$(name):$(COMMIT_HASH)
	docker push $(registry)/$(scope)/$(name):$(COMMIT_HASH)

# the commit's tag, the published chart's appVersion (docs/specs/k8s.md D37)
.PHONY: commit-hash
commit-hash:
	@echo $(COMMIT_HASH)

.PHONY: clean
clean:
	rm -fr dist/ build/ *.egg-info reports/ site/
