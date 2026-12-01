TARGET_IMAGE_NAME = runtime
PROJECT_SCOPE = stock2market

COMMIT_HASH = $(shell git describe --match=NeVeRmAtCh --always --abbrev=8)
version ?= $(COMMIT_HASH)

registry ?= registry.matheplus.ninja
TARGET_DOCKER_REGISTRY = $(registry)

# the network of the build's RUN steps: Docker's default bridge unless set; CI's build job sets host (docs/RUNTIME.md,
# "CI and releases")
network ?=

# AWS: the environment's AWS_PROFILE when it is set, otherwise AWS's default credentials; CI has the group's
# AWS_ACCESS_KEY_ID and AWS_SECRET_ACCESS_KEY
AWS = aws

ACCOUNT_ID = $(shell $(AWS) sts get-caller-identity --query Account --output text)
ECR_REGISTRY = $(ACCOUNT_ID).dkr.ecr.eu-central-1.amazonaws.com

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

# the docs site (zensical.toml) into site/, and its preview on localhost:8000; the docs group isn't in `make init`
.PHONY: docs
docs:
	uv run --group docs zensical build

.PHONY: docs-serve
docs-serve:
	uv run --group docs zensical serve

# what the CI test job runs. lock-check first: uv sync and uv run rewrite a stale uv.lock, so after them it would pass
.PHONY: check
check: lock-check init lint format-check typecheck test

# shibui-runtime is the local name a shell in the image runs (docs/RUNTIME.md, "Run"); the other two tags are what
# upload and release push
.PHONY: build
build:
	docker build \
	$(if $(network),--network=$(network)) \
	-f Dockerfile \
	-t shibui-runtime \
	-t $(PROJECT_SCOPE)/$(TARGET_IMAGE_NAME):latest \
	-t $(PROJECT_SCOPE)/$(TARGET_IMAGE_NAME):$(COMMIT_HASH) .

.PHONY: login
login:
	$(AWS) ecr get-login-password --region eu-central-1 | docker login --username AWS --password-stdin $(ECR_REGISTRY)

# only ECR needs the login: a push to registry.matheplus.ninja runs no `aws`
.PHONY: upload
upload: $(if $(findstring .dkr.ecr.,$(TARGET_DOCKER_REGISTRY)),login)
	docker tag $(PROJECT_SCOPE)/$(TARGET_IMAGE_NAME):$(COMMIT_HASH) $(TARGET_DOCKER_REGISTRY)/$(PROJECT_SCOPE)/$(TARGET_IMAGE_NAME):$(COMMIT_HASH)
	docker push $(TARGET_DOCKER_REGISTRY)/$(PROJECT_SCOPE)/$(TARGET_IMAGE_NAME):$(COMMIT_HASH)

.PHONY: release
release: login
	docker pull $(TARGET_DOCKER_REGISTRY)/$(PROJECT_SCOPE)/$(TARGET_IMAGE_NAME):$(COMMIT_HASH)
	docker tag $(TARGET_DOCKER_REGISTRY)/$(PROJECT_SCOPE)/$(TARGET_IMAGE_NAME):$(COMMIT_HASH) $(TARGET_DOCKER_REGISTRY)/$(PROJECT_SCOPE)/$(TARGET_IMAGE_NAME):latest
	docker tag $(TARGET_DOCKER_REGISTRY)/$(PROJECT_SCOPE)/$(TARGET_IMAGE_NAME):$(COMMIT_HASH) $(TARGET_DOCKER_REGISTRY)/$(PROJECT_SCOPE)/$(TARGET_IMAGE_NAME):$(version)
	docker push $(TARGET_DOCKER_REGISTRY)/$(PROJECT_SCOPE)/$(TARGET_IMAGE_NAME):latest
	docker push $(TARGET_DOCKER_REGISTRY)/$(PROJECT_SCOPE)/$(TARGET_IMAGE_NAME):$(version)

.PHONY: clean
clean:
	rm -fr dist/ build/ *.egg-info reports/ site/
