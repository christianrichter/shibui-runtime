# The factory's Secrets on x500's microk8s (docs/specs/k8s.md R9, R11, D31): `make -C k8s secrets env=x500` makes them
# from the env files at the checkout's root (factory/k8s_secrets.py), with the kubectl context K8S_CONTEXT.

SUPPORTED_ENVS = x500

# the kubectl context (R9)
K8S_CONTEXT ?= microk8s

.PHONY: check-env
check-env:
	$(if $(and $(env),$(filter 1,$(words $(env))),$(filter $(env),$(SUPPORTED_ENVS))),,$(error env='$(env)' is not an environment this Makefile knows: env=$(SUPPORTED_ENVS)))

.PHONY: secrets
secrets: check-env
	uv run python -m shibui_runtime.factory.k8s_secrets --env $(env) --root .. --context $(K8S_CONTEXT)
