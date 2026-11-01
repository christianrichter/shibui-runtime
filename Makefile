TARGET_IMAGE_NAME = runtime
PROJECT_SCOPE = stock2market

COMMIT_HASH = $(shell git describe --match=NeVeRmAtCh --always --abbrev=8)
version ?= $(COMMIT_HASH)

registry ?= registry.matheplus.ninja
TARGET_DOCKER_REGISTRY = $(registry)

envfile ?= deploy/envs/$(env).env

# the image build's secret: GITHUB_TOKEN and GITLAB_TOKEN for the clones (Docker section of CLAUDE.md). A worktree has
# none, so pass the main checkout's: make build build_env=/home/richter/work/shibui/runtime/.env.docker
build_env ?= .env.docker

password = $(PASSWORD)

# AWS: locally the profile richter; CI has the group's AWS_ACCESS_KEY_ID and AWS_SECRET_ACCESS_KEY
ifdef CI
AWS = aws
else
AWS = aws --profile richter
endif

ACCOUNT_ID = $(shell $(AWS) sts get-caller-identity --query Account --output text)
ECR_REGISTRY = $(ACCOUNT_ID).dkr.ecr.eu-central-1.amazonaws.com

# Available environments
SUPPORTED_ENVS = dev prod

.PHONY: check-env
check-env:
ifeq ($(filter $(env),$(SUPPORTED_ENVS)),)
	@echo ""
	@echo "=> Wrong or missing value for: env (allowed values: $(SUPPORTED_ENVS))"
	@echo ""
	@exit 1
endif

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

# what the CI test job runs. lock-check first: uv sync and uv run rewrite a stale uv.lock, so after them it would pass
.PHONY: check
check: lock-check init lint format-check typecheck test

# shibui-runtime is the name compose and the watcher run; the other two tags are what upload and release push
.PHONY: build
build:
	docker build \
	--secret id=env,src=$(build_env) \
	-f Dockerfile \
	-t shibui-runtime \
	-t $(PROJECT_SCOPE)/$(TARGET_IMAGE_NAME):latest \
	-t $(PROJECT_SCOPE)/$(TARGET_IMAGE_NAME):$(COMMIT_HASH) .

# the CI build job. CI has no .env.docker: write the build secret from the masked GITHUB_TOKEN and GITLAB_TOKEN project
# variables to a file outside the build context, and remove it after the build
CI_BUILD_ENV = /tmp/runtime-build.env

.PHONY: ci-build
ci-build:
	@test -n "$$GITHUB_TOKEN" && test -n "$$GITLAB_TOKEN" || { echo 'ci-build: the CI variables GITHUB_TOKEN and GITLAB_TOKEN are required' >&2; exit 1; }
	@umask 077 && printf 'GITHUB_TOKEN=%s\nGITLAB_TOKEN=%s\n' "$$GITHUB_TOKEN" "$$GITLAB_TOKEN" > $(CI_BUILD_ENV)
	$(MAKE) build build_env=$(CI_BUILD_ENV); status=$$?; rm -f $(CI_BUILD_ENV); exit $$status

.PHONY: login
login:
	$(AWS) ecr get-login-password --region eu-central-1 | docker login --username AWS --password-stdin $(ECR_REGISTRY)

.PHONY: upload
upload: login
	docker tag $(PROJECT_SCOPE)/$(TARGET_IMAGE_NAME):$(COMMIT_HASH) $(TARGET_DOCKER_REGISTRY)/$(PROJECT_SCOPE)/$(TARGET_IMAGE_NAME):$(COMMIT_HASH)
	docker push $(TARGET_DOCKER_REGISTRY)/$(PROJECT_SCOPE)/$(TARGET_IMAGE_NAME):$(COMMIT_HASH)

.PHONY: release
release: login
	docker pull $(TARGET_DOCKER_REGISTRY)/$(PROJECT_SCOPE)/$(TARGET_IMAGE_NAME):$(COMMIT_HASH)
	docker tag $(TARGET_DOCKER_REGISTRY)/$(PROJECT_SCOPE)/$(TARGET_IMAGE_NAME):$(COMMIT_HASH) $(TARGET_DOCKER_REGISTRY)/$(PROJECT_SCOPE)/$(TARGET_IMAGE_NAME):latest
	docker tag $(TARGET_DOCKER_REGISTRY)/$(PROJECT_SCOPE)/$(TARGET_IMAGE_NAME):$(COMMIT_HASH) $(TARGET_DOCKER_REGISTRY)/$(PROJECT_SCOPE)/$(TARGET_IMAGE_NAME):$(version)
	docker push $(TARGET_DOCKER_REGISTRY)/$(PROJECT_SCOPE)/$(TARGET_IMAGE_NAME):latest
	docker push $(TARGET_DOCKER_REGISTRY)/$(PROJECT_SCOPE)/$(TARGET_IMAGE_NAME):$(version)

# The workers on the workstation run the local image shibui-runtime (compose, the watcher): fetch a release from ECR
# and tag it so. tag=latest is the newest release; tag=<version> (e.g. 0.1.0) pins one
tag ?= latest

.PHONY: pull
pull: login
	docker pull $(ECR_REGISTRY)/$(PROJECT_SCOPE)/$(TARGET_IMAGE_NAME):$(tag)
	docker tag $(ECR_REGISTRY)/$(PROJECT_SCOPE)/$(TARGET_IMAGE_NAME):$(tag) shibui-runtime


ifdef keyfile
SSH = ssh -oStrictHostKeyChecking=no -i $(keyfile)
SCP = scp -oStrictHostKeyChecking=no -i $(keyfile)
else
SSH = ssh -oStrictHostKeyChecking=no
SCP = scp -oStrictHostKeyChecking=no
endif

ifeq ($(env), prod)
HOST = ubuntu@prod-host.example.com
endif

ifeq ($(env), dev)
HOST = richter@x500
endif

.PHONY: deploy
deploy: check-env
	$(SSH) $(HOST) "mkdir -p shibui-runtime"
	$(SSH) $(HOST) "aws ecr get-login-password --region eu-central-1 | docker login --username AWS --password-stdin 123456789012.dkr.ecr.eu-central-1.amazonaws.com"
	$(SCP) $(envfile) $(HOST):shibui-runtime/.env
	$(SCP) docker/docker-compose.yml $(HOST):shibui-runtime/
	$(SSH) $(HOST) "cd shibui-runtime && docker compose pull && docker compose up -d"

.PHONY: all
all: build upload release

.PHONY: clean
clean:
	rm -fr dist/ build/ *.egg-info reports/
