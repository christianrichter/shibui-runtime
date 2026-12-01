---
paths:
  - "charts/**"
---

# k8s

The factory's Helm chart `charts/factory/` ([docs/specs/k8s.md](../../docs/specs/k8s.md); `templates/_worker-job.tpl`
the workers' Job template), which holds no Secret and no namespace: a deployment makes them
([docs/RUNTIME.md](../../docs/RUNTIME.md), "The Secrets"). x500's values, its deploy and its Secrets (`make secrets
env=x500`) are `stock2market/shibui-factory`'s; how a deploy starts: [docs/RUNTIME.md](../../docs/RUNTIME.md) ("The
factory on x500", "Deploying").

```bash
kubectl --context microk8s -n factory get pods    # x500's workloads and its running workers
```
