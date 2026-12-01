---
paths:
  - "charts/**"
---

# k8s

The factory's Helm chart `charts/factory/` ([docs/specs/k8s.md](../../docs/specs/k8s.md); `templates/_worker-job.tpl`
the workers' Job template), which holds no Secret and no namespace: a deployment makes them
([docs/RUNTIME.md](../../docs/RUNTIME.md), "The Secrets"), and its values and its deploy are its own (k8s D35).

```bash
kubectl -n <namespace> get pods    # a deployment's workloads and its running workers
```
