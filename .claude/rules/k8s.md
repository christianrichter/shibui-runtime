---
paths:
  - "k8s/**"
---

# k8s

The factory on x500's cluster ([docs/specs/k8s.md](../../docs/specs/k8s.md)): `k8s/base/` (the manifests,
`worker-job.yaml` the workers' Job template), `k8s/x500/` (the overlay: namespace, image tag), and `k8s/Makefile`. CI
deploys every merge to master; `apply` by hand from tp2 is for a redeploy or going back. Deploying and operating:
[docs/RUNTIME.md](../../docs/RUNTIME.md) ("The factory on x500").

```bash
make -C k8s test env=x500       # the manifests built (kustomize build), offline
make -C k8s dry-run env=x500    # the tag checked, applied with --dry-run=client (K8S_CONTEXT, default microk8s)
make -C k8s apply env=x500      # deploy this checkout's commit to x500 (version=<tag> names another), wait for the rollout
make -C k8s secrets env=x500    # x500's Secrets from .env.docker, .env.x500, .env.linear, docker/.env (k8s R9)
kubectl --context microk8s -n factory get pods    # x500's workloads and its running workers
```

The targets need `kustomize`, and `apply` and `dry-run` `curl` too. `make -C k8s secrets` reads `.env.docker`,
`.env.linear`, `.env.x500` and `docker/.env` at the checkout's root (k8s R9); a worktree Claude creates gets copies of
them through `.worktreeinclude`.
