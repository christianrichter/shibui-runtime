TARGET_IMAGE_NAME = shibui-runtime
PROJECT_SCOPE = shibui

COMMIT_HASH = $(shell git describe --match=NeVeRmAtCh --always --abbrev=8)
version ?= $(COMMIT_HASH)

registry ?= registry.matheplus.ninja
TARGET_DOCKER_REGISTRY = $(registry)

envfile ?= deploy/envs/$(env).env

password = $(PASSWORD)

ACCOUNT_ID = $(shell aws sts get-caller-identity --query Account --output text)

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
	uv sync --extra dev

.PHONY: lint
lint:
	uv run ruff check src tests

.PHONY: format
format:
	uv run ruff format src tests

.PHONY: typecheck
typecheck:
	uv run mypy src

.PHONY: test
test:
	uv run pytest

.PHONY: build
build:
	docker build \
	--network=host \
	--secret id=env,src=.env.docker \
	-f Dockerfile \
	-t $(PROJECT_SCOPE)/$(TARGET_IMAGE_NAME):latest \
	-t $(PROJECT_SCOPE)/$(TARGET_IMAGE_NAME):$(COMMIT_HASH) .

.PHONY: login
login:
	aws ecr get-login-password --region eu-central-1 | docker login --username AWS --password-stdin $(ACCOUNT_ID).dkr.ecr.eu-central-1.amazonaws.com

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
	rm -fr dist/ build/ *.egg-info
