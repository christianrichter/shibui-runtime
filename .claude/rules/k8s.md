---
paths:
  - "charts/**"
  - "k8s/**"
---

# k8s

The factory on x500's cluster ([docs/specs/k8s.md](../../docs/specs/k8s.md)): the chart `charts/factory/` (the
manifests, `templates/_worker-job.tpl` the workers' Job template) and `k8s/Makefile` (the Secrets). x500's values and
its deploy are `shibui-factory`'s; how a deploy starts: [docs/RUNTIME.md](../../docs/RUNTIME.md) ("The factory on
x500", "Deploying").

```bash
make -C k8s secrets env=x500    # x500's Secrets from .env.docker, .env.x500, .env.linear, docker/.env (k8s R9)
kubectl --context microk8s -n factory get pods    # x500's workloads and its running workers
```

`make -C k8s secrets` reads `.env.docker`, `.env.linear`, `.env.x500` and `docker/.env` at the checkout's root (k8s
R9); a worktree Claude creates gets copies of them through `.worktreeinclude`.
