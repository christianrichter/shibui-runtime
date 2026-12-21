COMMIT_HASH = $(shell git describe --match=NeVeRmAtCh --always --abbrev=8)

# the image `upload` pushes, <registry>/<scope>/<name>:<COMMIT_HASH>, by default the published one (docs/specs/k8s.md
# D37); a command line can set each
registry ?= ghcr.io
scope ?= christianrichter
name ?= shibui-runtime

# the network of the build's RUN steps: Docker's default bridge unless set; host for a host whose bridge can't reach
# Launchpad's PPA (docs/RUNTIME.md, "CI and releases")
network ?=

# CI's build cache (docs/specs/k8s.md D56), both unset by default, so a host's build reads and writes none:
# cache_from=<image> reads that image's inline cache, read only (--cache-from); inline_cache=1 writes the inline cache
# into the built image (--build-arg BUILDKIT_INLINE_CACHE=1)
cache_from ?=
inline_cache ?=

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

# the test results as JUnit XML and the coverage as XML, into reports/, for a tool that reads them; CI reads neither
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

# the operator's checks (docs/specs/operator.md R21, R22, D19): `./gradlew check` in operator/, its tests, Spotless,
# javac's lint and Error Prone, and the check of the committed definitions; CI's job `operator`, not part of `check`
# (operator D16)
.PHONY: operator-check
operator-check:
	cd operator && ./gradlew check

# formats the operator's Java with Spotless (palantir-java-format), which `operator-check` checks
.PHONY: operator-format
operator-format:
	cd operator && ./gradlew spotlessApply

# the definitions of FactoryJob, JobResult, PlaybookRun, RunMessage, Playbook and Workspace
# (charts/factory/crds/<plural>.shibui-runtime.crichter.io-v1.yml), generated from the operator's Java classes;
# `make operator-check` fails when one is stale (operator R22)
.PHONY: operator-crd
operator-crd:
	cd operator && ./gradlew writeCrd

# the operator's image (operator/Dockerfile, operator R21), from the repository's root as `build` builds the runtime
# image: shibui-runtime-operator is the local name, the other tag what `operator-upload` pushes
.PHONY: operator-build
operator-build:
	docker build \
	$(if $(network),--network=$(network)) \
	-f operator/Dockerfile \
	-t shibui-runtime-operator \
	-t $(scope)/shibui-runtime-operator:$(COMMIT_HASH) .

# pushes it as <registry>/<scope>/shibui-runtime-operator:<COMMIT_HASH>, beside the runtime image (k8s R5, D37); the
# registry's login is the caller's (CI's)
.PHONY: operator-upload
operator-upload:
	docker tag $(scope)/shibui-runtime-operator:$(COMMIT_HASH) $(registry)/$(scope)/shibui-runtime-operator:$(COMMIT_HASH)
	docker push $(registry)/$(scope)/shibui-runtime-operator:$(COMMIT_HASH)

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
# pushes; cache_from and inline_cache are CI's (k8s D56)
.PHONY: build
build:
	docker build$(if $(cache_from), --cache-from=$(cache_from))$(if $(inline_cache), --build-arg BUILDKIT_INLINE_CACHE=1) \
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
