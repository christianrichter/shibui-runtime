# Kubernetes Operator Design

This document captures the design for a native Kubernetes operator that replaces the
current `watcher.py`-based Docker container spawning with proper k8s-native scheduling
while preserving RabbitMQ for workflow routing.

## Motivation

The current watcher polls RabbitMQ queue depths and spawns `docker compose run` containers
on the host. A k8s operator gives us:

- Proper pod scheduling with resource requests/limits, node affinity, tolerations
- k8s-native secrets (no more `.env.docker` files)
- Built-in Job retry via `backoffLimit`, timeout via `activeDeadlineSeconds`
- TTL-based cleanup of completed Jobs (`ttlSecondsAfterFinished`)
- Observability via `kubectl logs`, `kubectl describe`, Events
- Leader election for the operator itself
- Visibility of workflows, instances, and stage runs in kubectl and k9s

## Architecture

### Why keep RabbitMQ

RabbitMQ's topic exchange provides dynamic workflow routing for free: adding a new
workflow entry binds new queues automatically. Replicating this with pure k8s primitives
would require significant infrastructure code with no benefit. The operator replaces only
the container-spawning layer; routing stays in RabbitMQ and `pipeline_worker.py`.

### Three-CRD hierarchy

```
PipelineWorkflow          ← workflow definition (replaces hardcoded WORKFLOWS dict)
  └── PipelineTask        ← workflow instance (one per task submission)
        └── Job           ← one k8s Job per stage execution, owned by PipelineTask
```

With owner references, `kubectl get jobs` shows which task a Job belongs to. k9s can
traverse the ownership tree. Jobs carry labels:

```
workflow=plan-implement-review
task-id=abc123
stage=implement
iteration=2
```

### PipelineWorkflow CRD

Replaces the `WORKFLOWS` dict in `envelope.py`. The controller watches these resources
and reconciles RabbitMQ topology (queue/binding declarations) on create/update/delete.

```yaml
apiVersion: shibui.io/v1alpha1
kind: PipelineWorkflow
metadata:
  name: plan-implement-review
spec:
  stages:
    - name: plan
    - name: implement
    - name: review
  maxIterations: 3   # default, overridable per task
```

On create: controller calls the topology declaration logic (currently `topology.py`) for
the new workflow's queues and bindings. RabbitMQ declare is idempotent. On delete: queues
are left in place to avoid dropping in-flight messages.

### PipelineTask CRD

One instance per task submission. Created by `srt pipeline` or `kubectl apply`. Holds
accumulated state — current stage, iteration, session IDs, completed stage results — that
would otherwise only exist in the AMQP envelope in flight.

```yaml
apiVersion: shibui.io/v1alpha1
kind: PipelineTask
metadata:
  name: task-abc123
spec:
  workflow: plan-implement-review
  prompt: "add OAuth support to the API"
  repo: shibuihq
  maxIterations: 3
status:
  phase: Running          # Pending | Running | Complete | Failed
  currentStage: implement
  iteration: 2
  sessionIds:
    plan: "01JXYZ..."
    implement: "01JABC..."
  stageResults:
    plan:
      completedAt: "2026-04-08T10:00:00Z"
      response: "## Plan\n..."
  conditions:
    - type: PlanComplete
      status: "True"
    - type: ImplementRunning
      status: "True"
```

### Jobs (stage executions)

The controller creates one `batch/v1 Job` per stage execution. Each Job:

- Uses the same `shibui-runtime` image as today
- Receives `STAGE={stage}` env var (same as current `docker compose run -e STAGE=...`)
- Gets credentials from a k8s Secret via `envFrom: secretRef` (replaces `.env.docker`)
- Mounts the Claude projects directory via PVC or `hostPath`
- Has `activeDeadlineSeconds: 3600` (current watcher timeout)
- Has `ttlSecondsAfterFinished: 300` for automatic cleanup

## Controller Design

### Two reconcilers

**Workflow reconciler** — watches `PipelineWorkflow` events, ensures RabbitMQ topology
is declared for each workflow. Runs idempotently on every create/update.

**Task reconciler / poll loop** — the current watcher logic, now as an async timer:

```python
async def reconcile():
    for stage, queue_name in stage_queues_from_crds():
        depth = rmq.get_depth(queue_name)
        running = k8s.count_jobs(label=f"stage={stage}", status="running")
        slots = min(depth - running, MAX_CONCURRENT - running)
        for _ in range(max(slots, 0)):
            k8s.create_job(stage)
```

Also consumes `pipeline.progress` events from RabbitMQ to update `PipelineTask` CR
status as stages complete.

### Framework: Kotlin + JOSDK + Quarkus

The operator is written in Kotlin using the Java Operator SDK (JOSDK) with Quarkus runtime.
This deliberately differs from the Python worker — the language boundary enforces clean
separation between operator and worker, preventing accidental coupling through shared imports.

Why JOSDK over kopf (Python) or Go operator-sdk:
- Existing Kotlin/Java experience; no Go learning curve
- Build infrastructure already in place (microk8s, GitLab CI, docker registry, etc.)
- JOSDK is production-proven (Keycloak operator, Red Hat ecosystem)
- Dependent resources pattern maps directly to PipelineTask → Job ownership
- Quarkus provides dev mode with live reload and native image compilation
- kopf's single-maintainer risk avoided; Go operator-sdk rejected due to language unfamiliarity

### Component Boundaries

The Kotlin/Python split forces three explicit, language-agnostic interfaces between
operator and worker. Neither side can import shared modules, so contracts stay clean.
If either component is ever swapped, only the implementation behind these interfaces changes.

**Env vars (operator → worker):** The operator injects queue names and task metadata
into the Job as environment variables: `CONSUME_QUEUE`, `PUBLISH_EXCHANGE`, `STAGE`,
`TASK_ID`, etc. The worker has zero routing knowledge — it reads where to consume
and publish from its environment. `topology.py` logic moves entirely to the operator;
the Python side no longer declares RabbitMQ topology.

**Envelope JSON (wire format):** The operator creates the initial envelope and models
only the fields it needs: `correlation_id`, `workflow`, `stage`, `iteration`,
`max_iterations`, `original_prompt`, `repo`. The worker owns the full envelope model
including `session_id`, `results` (stage outputs), and verdict routing. The operator
passes through fields it doesn't understand.

**Progress events (worker → operator):** The worker publishes `ProgressEvent` messages
to `pipeline.progress` with `stage_started`/`stage_completed` event types. The operator
consumes these to update `PipelineTask` CR status (phase, current stage, iteration).

### Prompt templates (open question)

Currently baked into the container image under `src/shibui_runtime/server/prompts/`. For
truly self-service workflow registration (new workflow without a new image build), prompts
would need to live in ConfigMaps — one per workflow/stage — referenced by the
`PipelineWorkflow` spec. This is deferred from the initial implementation; new workflows
require a new image build until this is addressed.

## Mount Strategy

| Environment | Approach |
|---|---|
| Single-node / local | `hostPath` volume — identical to current mount |
| Multi-node cluster | `ReadWriteMany` PVC (NFS, EFS, etc.) |

`SYS_ADMIN` capability and `/dev/fuse` mount are already present in `k8s/pod.yaml` and
carry over to the Job pod spec.

## k9s Visibility

| Resource | Columns |
|---|---|
| `pipelineworkflows` | NAME, STAGES, AGE |
| `pipelinetasks` | NAME, WORKFLOW, PHASE, STAGE, ITERATION, AGE |
| `jobs` (filtered: `app=shibui`) | NAME, TASK-ID, STAGE, STATUS, DURATION |

Drill path in k9s: `pipelinetasks` → `jobs` (owner ref) → pod → logs.

## Concurrency

Current watcher: global limit of 3 concurrent containers. Operator approach:

- Per-stage: count running Jobs with `stage={stage}` label selector
- Global: sum across all stages, cap at configurable `MAX_CONCURRENT`
- Future: expose as `spec.maxConcurrent` on `PipelineWorkflow` for per-workflow limits

## Migration Path

1. **Phase 1** — Thin operator: replace `watcher.py` poll loop with JOSDK controller
   that creates Jobs instead of `docker compose run`. No CRDs yet. RabbitMQ unchanged.
   `srt pipeline` CLI unchanged.

2. **Phase 2** — Add `PipelineTask` CRD: controller creates CRs for visibility;
   `srt pipeline` creates a CR + puts message in RabbitMQ. `kubectl get pipelinetasks`
   works.

3. **Phase 3** — Add `PipelineWorkflow` CRD: topology reconciler, WORKFLOWS dict
   replaced by CRs. `kubectl apply -f workflow.yaml` registers a new workflow.

4. **Phase 4** (optional) — ConfigMap-backed prompt templates for fully self-service
   workflow registration without image rebuilds.
