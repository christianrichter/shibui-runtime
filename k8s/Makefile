# The factory on x500's microk8s (docs/specs/k8s.md R11), as gamble2sql's k8s/Makefile was: from tp2 by hand, or from
# CI's deploy-k8s job (R5, D9). `make -C k8s <target> env=x500`:
#   apply    checks that the registry has the image of `version`, applies the build with that tag in place of `unset`,
#            and waits for every workload's rollout (5 minutes in all); the checkout is left untouched (D32)
#   dry-run  the same without the rollout, applied with --dry-run=client
#   test     kustomize build alone
#   secrets  the Secrets from the checkout's env files (R9, D31; factory/k8s_secrets.py)
# It prunes nothing: an object a commit removes is deleted by hand (docs/RUNTIME.md, "The factory on x500").

SHELL = /bin/bash
.SHELLFLAGS = -o pipefail -c

SUPPORTED_ENVS = x500
IMAGE = registry.matheplus.ninja/stock2market/runtime
MANIFESTS = https://registry.matheplus.ninja/v2/stock2market/runtime/manifests
MANIFEST_TYPES = application/vnd.docker.distribution.manifest.v2+json, application/vnd.docker.distribution.manifest.list.v2+json, application/vnd.oci.image.manifest.v1+json, application/vnd.oci.image.index.v1+json
NAMESPACE = factory
WORKLOADS = deployment/api statefulset/rabbitmq statefulset/postgres statefulset/orchestrator statefulset/linear statefulset/starter
ROLLOUT_S = 300

# the tag CI's upload pushed from this commit: the top Makefile's COMMIT_HASH (R5). A full clone can give 9 digits where
# CI's shallow one gave 8: then pass the pipeline's tag as version=<tag>
version ?= $(shell git describe --match=NeVeRmAtCh --always --abbrev=8)

# CI writes /kubeconfig from K8S_CONFIG (.gitlab-ci.yml's .common); on tp2 the context
K8S_CONTEXT ?= microk8s
ifdef CI
KUBECTL = kubectl --kubeconfig=/kubeconfig
else
KUBECTL = kubectl --context $(K8S_CONTEXT)
endif

.PHONY: check-env
check-env:
	$(if $(and $(env),$(filter 1,$(words $(env))),$(filter $(env),$(SUPPORTED_ENVS))),,$(error env='$(env)' is not an environment this Makefile knows: env=$(SUPPORTED_ENVS)))

# a HEAD of the image's manifest, any of the kinds a push makes
.PHONY: check-tag
check-tag:
	@curl -fsSI -o /dev/null -H 'Accept: $(MANIFEST_TYPES)' $(MANIFESTS)/$(version) || { echo "refusing: the registry has no stock2market/runtime:$(version). Pass the tag the pipeline's upload pushed as version=<tag>" >&2; exit 1; }

# the build's tag `unset`, the committed overlay's (R5), replaced by `version` on its way to kubectl (D32); with pipefail
# a failing kustomize, sed or kubectl fails the target
.PHONY: apply
apply: check-env check-tag
	kustomize build $(env) | sed 's|$(IMAGE):unset|$(IMAGE):$(version)|' | $(KUBECTL) apply -f -
	deadline=$$(( $$(date +%s) + $(ROLLOUT_S) )); for workload in $(WORKLOADS); do left=$$(( deadline - $$(date +%s) )); [ $$left -gt 0 ] || { echo "the rollout did not finish within $(ROLLOUT_S) s: $$workload" >&2; exit 1; }; $(KUBECTL) -n $(NAMESPACE) rollout status $$workload --timeout=$${left}s || exit 1; done

.PHONY: dry-run
dry-run: check-env check-tag
	kustomize build $(env) | sed 's|$(IMAGE):unset|$(IMAGE):$(version)|' | $(KUBECTL) apply --dry-run=client -f -

.PHONY: test
test: check-env
	kustomize build $(env)

.PHONY: secrets
secrets: check-env
	uv run python -m shibui_runtime.factory.k8s_secrets --env $(env) --root .. --context $(K8S_CONTEXT)
