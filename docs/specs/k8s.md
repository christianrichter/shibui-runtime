# The factory on k8s

- **Milestone:** M5, Linear GAM-206; GAM-281 (the orchestrator's and the starter's readiness, D29); GAM-294 (the factory
  on x500 only, D30).
- **Status:** its row in [README.md](README.md) ("The specs"); what was built when is in [HISTORY.md](../HISTORY.md).
- **Code:** `k8s/` (the manifests, `base/` and the overlay `x500/`, and `k8s/Makefile`, as gamble2sql's `k8s/` was
  until Nov 5 2026), `src/shibui_runtime/factory/k8s_secrets.py` (`make -C k8s secrets`), the `deploy` stage of
  `.gitlab-ci.yml`, `tests/test_factory_k8s.py`. The parts other
  specs hold: the starter's k8s backend ([starter](starter.md) D8, D9, R12 to R17), the API's token ([api](api.md) D16,
  R24) and its clients' ([clients](clients.md) D14, R13; [linear](linear.md) D23, R48), Postgres's password
  ([store](store.md) D9, R23).

## The task

The factory runs on x500's microk8s cluster, and only there (D30): one image, its entrypoints, its environment
variables and its credentials, from the env files on tp2, with x500's own S3 bucket and user. The cluster's
configuration doesn't change. Its network plugin enforces no NetworkPolicy and its authorization allows everything, so
the factory keeps jobs away from what they mustn't use with credentials, not with networks: a token for the API, a
password for Postgres, the broker's accounts as they are, and no ServiceAccount token in any of its pods but the
starter's. The starter starts the workers as Jobs. The Tailscale Kubernetes operator publishes `/hooks/linear` through
Funnel and puts the API on the tailnet, where `srt` and the TUI on tp2 reach it with the token. x500's factory started
on an empty record; nothing moved from tp2. Linear's webhook points at x500.

## The cluster as found

Read-only, Nov 9 2026 (`kubectl --context microk8s`, `ssh x500`); the requirements below rest on these facts, which a
job can't look up. gamble-infra's `X500.md` is x500's runbook (its notes on gamble2sql's k8s deployment predate that
deployment's removal on Nov 5 2026).

- microk8s v1.36.2 with containerd 2.2.3 in three LXD VMs on x500 (AMD 5700G, 8 cores and 16 threads, 64 GB): `master`,
  `worker1`, `worker2`, each 4 vCPUs, 6 GiB (about 5.95 GB allocatable) and a 78 GiB disk, none tainted. In use: master
  1.2 GB (most system pods), the workers about 0.5 GB each; CPU near idle.
- **The network plugin is flannel** (`args/cni-network/flannel.conflist`, the service `microk8s.daemon-flanneld`
  active, the `ha-cluster` add-on disabled). Flannel enforces no NetworkPolicy: the API server stores one, and nothing
  applies it.
- **Authorization allows everything:** the `rbac` add-on is disabled and the API server runs with
  `--authorization-mode=AlwaysAllow`, so any authenticated request may do anything, a pod's ServiceAccount token
  included, and every pod of the add-ons holds such a token. A request without credentials gets 401 (checked from
  x500's host on `/version` and on a list of Secrets). The kubelets run with `--anonymous-auth=false` and
  `--read-only-port=0`; the datastore's port on master, 12379, gave no answer without a client certificate.
- Storage: one StorageClass, `microk8s-hostpath` (default, `WaitForFirstConsumer`, no expansion). A volume is a
  directory on the node where its pod first ran, and stays there.
- Running: only infrastructure. The ingress (ingress-nginx v1.5.1, class `public`, without its admission webhook) on
  MetalLB's one LAN address, 192.168.178.232; cert-manager; external-dns; the dashboard (login by token, no skip);
  metrics-server; CoreDNS; Helm 3 (an add-on); and the registry `registry.matheplus.ninja` (namespace
  `container-registry`, Service `registry:5000`, on worker1, no authentication: anyone on the LAN, or in the cluster,
  can push and delete). No KEDA, no Tailscale operator.
- CI pushes `stock2market/runtime:<commit>` of every branch and of master to that registry, 30 to 40 a day, and pulls
  its own builder image from it by tag (`discoemail/disco-builder:0.0.13`). x500's weekly cleanup keeps each repo's 20
  newest tags and every tag a cluster pod or workload names as `<repo>:<tag>`, and deletes every other manifest by
  digest; an image named by digest alone counts as unused.
- Also on x500: the GitLab runner (Docker executor, 5 jobs at once), gamble's dev stack in Docker (its Postgres
  published on `0.0.0.0:15439`), Tailscale on the host. The VMs reach the LAN on `br0` and the internet through x500's
  NAT.
- Every change on x500 and in its cluster needs Christian's go, each time (`X500.md`).

## Decisions

Christian's, Nov 9 2026, final:

- **D1** The cluster's configuration doesn't change: its network plugin and its authorization stay as they are. "This
  is not an enterprise environment, it's just me on a local LAN for now." Jobs are kept from the factory by tokens,
  users and passwords, not by networks. Installing Helm charts, such as the Tailscale operator, is no such change.
- **D2** (reversed by D30) Compose and k8s both stay, permanently, and as alike as possible. R3's table lists every
  difference.
- **D3** The API is on the tailnet, with a bearer token, which `srt`, the TUI and the Linear adapter send. The adapter
  answers Linear's webhook, whose deliveries carry Linear's signature, and it also calls the API, as `srt` does, to
  start tasks and pass replies, approvals and stops. A call from inside the cluster proves nothing, since a job's pod
  is inside too (D1).
- **D4** Backups of the record by hand for now; gamble-infra takes them over once everything runs.
- **D5** The starter starts the workers on k8s, with a backend for k8s; not KEDA, which DESIGN.md had planned. The
  starter's rules (the limit, the 60 seconds, the pause after an exit with 3, the deadline, the workers' broker
  account) stay, behind the starter's protocol, tested offline, with nothing more to install. KEDA would have been a
  second mechanism with rules of its own: an extra pod now and then for a message another pod is about to take, no
  pause after a broken configuration, the workers' account made elsewhere, and a ScaledJob update that stops running
  Jobs unless its rollout is `gradual`.
- **D6** The Tailscale Kubernetes operator: a Funnel Ingress for `/hooks/linear` only, and a tailnet Ingress for the
  API. Nothing on x500's host and no port on the LAN.
- **D7** A worker's memory: 1 GiB requested, a 2 GiB limit, so that a repo's parallel test suite has room. Measured on
  Nov 9 2026 on GAM-239's task, every 2 seconds: peaks of 654 MiB (implement, with `make check`), 541 (fix), 402
  (review), 243 (report), and about 1.3 cores; every target repo's pytest runs in one process today.

Proposed with this spec:

- **D8** No ServiceAccount token in any pod of the factory but the starter's (`automountServiceAccountToken: false`,
  also on the namespace's `default` ServiceAccount and in the workers' Job template). With `AlwaysAllow` a token is
  the whole cluster, every Secret included, and the image has `kubectl`. The starter's token is its means to start
  workers ([starter](starter.md) D1), and root over everything they run on.
- **D9** The image is CI's build of a master commit, `registry.matheplus.ninja/stock2market/runtime:<commit hash>`,
  deployed by that tag, as gamble and gamble2sql deploy on x500, and CI deploys every merge to master (Christian, Nov
  10 2026):
  - CI pushes the image only from master: branches build it, to show it builds, and push nothing, so the registry holds
    only merged commits, the versions that are deployed;
  - a `deploy-k8s` job runs `make -C k8s apply env=x500` after each master pipeline's `upload`, always, a merge that
    brings a migration included: the services apply it at their start ([store](store.md) R4), with no dump taken first.
    The pipeline's structure is gamble's and gamble2sql's, with a `deploy` stage and the `.common` template that writes
    the kubeconfig, as gamble2sql's `deploy-k8s` had it. `K8S_CONFIG` was set before M5, as the GitLab group's
    variable (R5), so every master pipeline has deployed since the job was added (Nov 11 2026), before the first deploy
    (Christian, Nov 11 2026: the variable stays, and so does the deploy of every merge). Those deploys applied the
    manifests, and the pods wait for the Secrets, which R14 makes only once tp2's factory is stopped: so no pipeline
    starts x500's factory beside tp2's, and each master pipeline's `deploy-k8s` fails at its rollout wait until the
    first deploy is done. One deploy runs at a time, and an older pipeline's never follows a newer one's by itself
    (R5). A deploy that fails, or whose pods don't become ready, fails its job, and so its pipeline, which is how it
    shows (R11);
  - the same `make -C k8s apply` by hand, from tp2, serves the first deploy's step 4 (R14), a redeploy, and going back
    to an earlier commit; a retry of an earlier pipeline's `deploy-k8s`, which GitLab runs as a rollback (R5), goes back
    too (found in I9, with the project's setting "Allow job retries for rollback deployments" already on, and kept:
    Christian, Nov 11 2026); neither crosses a migration: a component refuses to start when the record holds a migration
    its code doesn't know ([store](store.md) R3), and no dump was taken before it, so past a migration the way is
    forward, a new merge.

  The control plane restarts on every merge, and running jobs finish on their image (R12). A merge that changes the
  pinned Claude Code version deploys too: a running task whose next job resumes a session the earlier version wrote may
  fail to resume it (DESIGN.md, "Running Claude Code"), which the task shows as a failed job. A job can still push to a
  tag, since the registry has no login: accepted with D25, which gives a job the same reach through CI (R17).
- **D10** The workers run the starter's own image: the starter reads its pod's image at start and puts it into every Job
  it creates, so a deploy moves the control plane and the workers together.
- **D11** A worker's Job carries no task or job ID. The starter creates it before its worker takes a message, and
  labelling it afterwards needs the k8s API, which D8 keeps from jobs. The record's `worker`, which is the pod's name
  ([worker](worker.md) R1's `FACTORY_WORKER_NAME`, the host name), says which pod ran which job (`srt show`). This
  changes DESIGN.md's "Deployment", which had planned the labels.
- **D12** The names: the namespace `factory`; the Services `rabbitmq`, `postgres`, `api` and `linear`, the names every
  URL in the environment uses (`amqp://…@rabbitmq/`, `http://api:8000`).
- **D13** Postgres and RabbitMQ on hostpath volumes, both on `worker2` by a node selector. A hostpath volume can't move,
  so its node is named rather than left to the first scheduling; worker1 holds the registry, master most system pods.
- **D14** x500 has its own S3 bucket and IAM user, as [worker](worker.md) R27 and R28 ask of every environment:
  `shibui-factory-x500` and `shibui-factory-worker-x500`, with R27's settings and R28's policy on that bucket only, as
  one inline policy, `factory-s3`, as the development user has it (checked Nov 10 2026) (Christian, Nov 10 2026).
  Christian makes both by hand ([worker](worker.md) D17, R29), from the commands that made the development ones, which
  the host keeps in `local_state/factory-design/AWS_SETUP.md` and the repo doesn't. A user and not a role: a role needs
  something to assume it with, and x500 has no instance profile or federation; reaching one would take a stored key
  anyway (a user's, or IAM Roles Anywhere's certificate), which a job can read as it reads the worker's environment
  ([worker](worker.md) D18). `srt session pull` reaches x500's sessions with `--bucket shibui-factory-x500` and the
  host's profile.
- **D15** The Secrets come from the env files on tp2 (`.env.docker`, `.env.linear`, `docker/.env`) by `make -C k8s
  secrets env=x500`, and none is committed. Each variable keeps its name and its file, but for the three that D14 makes
  differ from `.env.docker`'s development ones, `FACTORY_S3_BUCKET`, `AWS_ACCESS_KEY_ID` and `AWS_SECRET_ACCESS_KEY`,
  which a file of their own, `.env.x500`, holds (R9).
- **D16** One factory (Christian, Nov 10 2026; since D30 there is no other): one Linear adapter answers the app's
  webhook, and no second one can run, so none is kept off by hand.
- **D17** Every pod requests CPU and memory and has a memory limit (R6), and at most 4 workers run at once on x500
  (`FACTORY_STARTER_MAX_CONTAINERS=4`, one more than tp2's 3), spread over the nodes. The requests fit on every node.
  The limits don't: worker2, with Postgres and RabbitMQ at their limits and two workers at theirs, would need about 6.5
  GiB of its 5.95. Accepted: Postgres and RabbitMQ use about 50 MB each, and a worker reaches 2 GiB only with a
  parallel suite; a worker the kernel kills is a lost job, which its lease finds.
- **D18** The long-running containers `linear`, `orchestrator` and `starter`, and the workers, run `tini --` first (the
  image's `tini` package): the orchestrator as PID 1 ignored SIGTERM ([orchestrator](orchestrator.md) D19), and a
  `claude` can outlive its parent (DESIGN.md "Running Claude Code").
- **D19** No third-party queue UI: an unpinned third-party image would hold the admin password. RabbitMQ's own UI
  through `kubectl port-forward` serves instead.
- **D20** Shared cluster infrastructure lives in gamble-infra, the factory's own objects in runtime (Christian, Nov 10
  2026): the Tailscale operator is a component of gamble-infra (R13), with what it needs of the tailnet (the OAuth
  client, the tailnet policy's tags, Funnel and access rule), and `docs/RUNTIME.md` holds the factory's setup on x500
  (the bucket's variables, the Secrets, `K8S_CONFIG`, the first deploy, Linear's webhook) and points to that component;
  gamble-infra's `X500.md` points to both. The cluster itself, its VMs and add-ons, stays as it was set up from
  k8sdev, the private repository `christianrichter/k8sdev` that made x500's cluster (D1). The
  MRs that build this spec bring CLAUDE.md, RUNTIME.md and OVERVIEW.md up to date; the drawing
  (`docs/factory-architecture.excalidraw` and its SVG, which still say KEDA) is changed by hand.
- **D21** Linear's webhook is pointed at x500 only once x500 answers on R7's name, after tp2's factory has stopped
  (R14); nobody writes in Linear's agent sessions in between, so no delivery is due, none fails, and Linear has no
  failing webhook to disable. That settles the setup order left from M4, and whether Linear can save a webhook disabled
  no longer matters.
- **D22** GAM-208 (M6): gamble's dev data (the EDGAR database, the parsed Parquet) stays outside the VMs, on x500's own
  NVMe (its Docker Postgres or a successor) or on 5950x, and jobs reach it over the network (DESIGN.md "Deployment":
  "a network service or an S3 object, never a mounted directory"), as a job's pod reaches x500's host already (R17).
  Its heavy steps (30 GB peaks) don't fit a 6 GiB VM: they run as M6's command jobs on a pool of their own. So the VMs'
  sizes and hostpath storage set no limit for M6.
- **D23** The singletons (`orchestrator`, `linear`, `starter`) are StatefulSets of one replica, not Deployments: a
  Deployment's ReplicaSet starts a replacement as soon as a pod is deleted or evicted, while the old one is still
  stopping, whatever its strategy, and two orchestrators, adapters or starters must never run at once
  ([orchestrator](orchestrator.md) D1, [linear](linear.md) D18, [starter](starter.md) R3's count). A StatefulSet starts
  the replacement once the old pod is gone. They use `podManagementPolicy: Parallel`: with the default, `OrderedReady`,
  a rollout waits for the old pod to be ready before replacing it, so a deploy that leaves a singleton crashing can't be
  mended by deploying the fix (Kubernetes documents this "forced rollback" for `OrderedReady`); one replica still means
  one pod, by its name. On 1.36 with `Parallel`, k8s replaces a crashing singleton's pod by itself once an apply mends
  its template, within seconds (O8), so nothing is deleted by hand (R11). The API, of which two for a moment do no harm
  (its outbox's double publish is taken once, [api](api.md) D4), stays a Deployment, its strategy D28's.
- **D24** Readiness means the port listens, not `/health`: k8s takes a pod that isn't ready out of its Service, and
  `/health` answers 503 while the broker or Postgres is away ([api](api.md) R3, [linear](linear.md) R3), when the API
  still serves reads from Postgres and the adapter still has to answer Linear. RabbitMQ and Postgres are ready when
  their own checks pass, with R3's timings.

Christian's, Nov 10 2026, after the spec checks:

- **D25** The CI runner's risk (R17's first accepted item) is accepted for now: every branch a job pushes runs CI on
  x500 with the host's Docker socket. Closing it is a later task for x500, not M5's.
- **D26** Nothing moves from tp2 (Christian, Nov 10 2026: "there is nothing to migrate"): x500 starts on an empty
  record, and tp2's factory doesn't run while x500's stack is deployed (D16). No drain, dump, restore or way back to
  tp2.
- **D27** The factory's manifests are Kustomize, as gamble2sql's were, and not a Helm chart (Christian, Nov 10 2026):
  one environment, and one value that changes per deploy, the image's tag. A chart can come when a second environment
  does (a factory for tp2 on a Linear app of its own), or when deleting by hand the objects a commit removes (R11)
  gets tedious; Helm then takes the existing objects over by its labels and annotations, the volumes kept. Third-party
  parts, such as the Tailscale operator, are installed from their own Helm charts (R13).

Christian's, Nov 13 2026:

- **D28** The API's Deployment rolls out with `RollingUpdate`, `maxSurge: 1` and `maxUnavailable: 0`, its readiness
  D24's (Christian, Nov 13 2026): a deploy, or a `kubectl rollout restart deployment/api`, starts the new pod beside the
  old one and stops the old one once the new one is ready, so neither leaves a time without an API; until then a
  rollout stopped the old pod first, and left a few seconds without one. The API listens only once its start has
  succeeded ([api](api.md) R2), so a new API that fails its start never becomes ready and never replaces a running
  one: the old one keeps serving, and the deploy fails at R11's rollout wait. Two APIs for that moment do no harm
  (D23): each has its own events queue ([api](api.md) D6), and a command both outboxes publish is taken once
  ([api](api.md) D4). The API migrates before it reads its playbooks and reaches the broker, so the old API serves on
  a schema newer than its code from a deploy's migrations until it stops: for seconds at a deploy that brings a
  migration, and until the fix is deployed when the new one fails after its migrations. Accepted, as the singletons
  run old code on a just-migrated schema for seconds at such a deploy too ([store](store.md) R4); a migration that
  drops or renames what the API reads is the case to reconsider.

Christian's, Nov 15 2026 (GAM-281):

- **D29** The orchestrator and the starter, which listen on no port, are ready once `/tmp/ready` exists: each writes
  that empty file once its start has succeeded ([orchestrator](orchestrator.md) R42, [starter](starter.md) R19), and
  each has an exec readiness probe, `test -f /tmp/ready`, with k8s's default timing, and no liveness or startup
  probe. Until then neither had a probe, so `deploy-k8s` passed while a new orchestrator or starter crash-looped at its
  start; now its rollout wait fails (R11). On k8s a restarted container starts from a fresh writable layer, and
  neither pod mounts anything at `/tmp`, so the file of a previous run is never there. The probe catches a failure
  during the start, not a crash minutes later: neither process removes the file, and that is accepted. Not chosen:
  an HTTP `/health` endpoint in each, which adds a server to two processes that serve nothing; a check of the pods'
  restarts after the rollout in `k8s/Makefile`, which needs a wait of its own after every deploy.

Christian's, Nov 15 2026 (GAM-294):

- **D30** Compose goes: the factory runs on x500's cluster only, and D2 is reversed. Compose on tp2 couldn't be a way
  back (D26), nor run beside x500 (D16), so it couldn't test a branch either, and every new service or variable had to
  be built twice. Gone with it: the starter's Docker backend and its choice (`FACTORY_STARTER_BACKEND`), the compose
  file with rabbitscout, the image's Docker CLI and compose plugin, and `make pull`. Nothing will need that backend
  again: M6's 5950x has no Docker. tp2's volumes and Funnel are Christian's to delete by hand.

## Requirements

### The manifests

- **R1** `k8s/` holds plain manifests in `k8s/base/` and one overlay, `k8s/x500/` (the namespace `factory`, the image's
  tag), each with a `kustomization.yaml`, built with `kustomize build` and applied with `kubectl apply -f -` by
  `k8s/Makefile` (R11), as gamble2sql's `k8s/` was. They hold the namespace `factory`, and no Secret (R9). Every object
  carries the label `app.kubernetes.io/part-of: factory` and the label `app.kubernetes.io/name`: on the objects of a
  workload (R3) and on what only it uses (its Services, ConfigMap, ServiceAccount, Role and binding, and the Ingress
  whose backend it is), the workload's name (`factory-worker` for R4's Jobs); on the namespace and its `default`
  ServiceAccount, `factory`.
- **R2** Every pod of the factory sets `automountServiceAccountToken: false` (but the starter's, which mounts its token,
  D8), `enableServiceLinks: false`, the seccomp profile `RuntimeDefault` (a pod runs without one unless it asks, and the
  kubelets don't set one by default) and `terminationGracePeriodSeconds: 10` (which [api](api.md) R20 is timed
  against; k8s's default is 30). The namespace's `default` ServiceAccount sets `automountServiceAccountToken: false`
  too. The starter's pod runs as the ServiceAccount `factory-starter`, with a Role in `factory` for Jobs (create, get,
  list, delete) and pods and their logs (get, list), bound to it: it binds nothing while RBAC is off, and says what the
  starter needs. `enableServiceLinks: false` keeps k8s from adding a variable per Service (`RABBITMQ_PORT=tcp://…`,
  `POSTGRES_PORT=…`) to every container, which RabbitMQ's image could read as its own setting.
- **R3** The workloads, one replica each, each its component's deployment ([api](api.md) R21, [store](store.md) R16,
  [orchestrator](orchestrator.md) R23, [linear](linear.md) R45, [starter](starter.md) R10): its entrypoint (through
  `tini --` where D18 says) and the environment variables its component reads, a password or the token taken from a
  Secret by key (R10).

  | Name | Kind | Ports (a ClusterIP Service of the name) | Ready when |
  |---|---|---|---|
  | `rabbitmq` | StatefulSet, a 5 Gi claim at `/var/lib/rabbitmq`, on worker2 (D13) | 5672, 15672 | `rabbitmq-diagnostics -q ping` succeeds, every 10 s, 10 s timeout, 6 failures, after 30 s |
  | `postgres` | StatefulSet, a 5 Gi claim at `/var/lib/postgresql/data`, on worker2 | 5432 | `pg_isready -U factory -d factory` succeeds, every 5 s, 5 s timeout, 12 failures |
  | `api` | Deployment, `RollingUpdate` (D28) | 8000 | port 8000 listens |
  | `orchestrator` | StatefulSet, `Parallel` (D23) | none | `/tmp/ready` exists (D29) |
  | `linear` | StatefulSet, `Parallel` (D23) | 8010 | port 8010 listens |
  | `starter` | StatefulSet, `Parallel` (D23) | none | `/tmp/ready` exists (D29) |

  Each StatefulSet also has a headless Service, `<name>-pods`, as the one it is governed by. The checks are readiness
  probes; nothing has a liveness or startup probe. A worker's pod reaches every pod and Service (D1, R17). k8s adds the
  `KUBERNETES_*` variables to every container, which `enableServiceLinks: false` doesn't remove (the starter's kubectl
  uses them). RabbitMQ's node is `rabbit@rabbitmq-0`, the StatefulSet's pod's name. There is no start order: a service
  that can't reach Postgres or the broker at its start exits non-zero ([store](store.md) R4, [api](api.md) R2,
  [orchestrator](orchestrator.md) R1) and k8s restarts it, or it waits and asks again (the starter,
  [starter](starter.md) R2). A worker's name in the record is its pod's name, `factory-worker-<8 hex>-<5 characters>`
  (D11). A worker's Job has an `activeDeadlineSeconds` 5 minutes after the starter's deadline, which holds while the
  starter is down ([starter](starter.md) D8). The workers take a new image with the starter's own, at a deploy (D10).

- **R4** The worker's Job template, `k8s/base/worker-job.yaml`, in a ConfigMap mounted into the starter's pod as the
  directory `/home/richter/factory/k8s/`, with `FACTORY_K8S_JOB_TEMPLATE=/home/richter/factory/k8s/worker-job.yaml`, and
  never applied as an object itself: a Job with `backoffLimit: 0` and `restartPolicy: Never` ([worker](worker.md) R22:
  k8s never retries it); R2's pod settings, `automountServiceAccountToken: false` among them (the starter refuses a
  template without it, [starter](starter.md) R12); no image (the starter sets it, D10); the command `tini -- python3 -m
  shibui_runtime.factory.worker`; `envFrom` the Secret `factory-env-docker` and nothing else of R9's, plus
  [worker](worker.md) R24's `AMQP_URL=amqp://factory-worker:factory-worker@rabbitmq/`, `FACTORY_POOL=default` and
  `AWS_REGION=eu-central-1`; no `DATABASE_URL`; the capability `NET_RAW` dropped ([worker](worker.md) D25: pods on a
  node share a bridge too); D7's memory and R6's CPU, and no `ephemeral-storage` (R6); a topology spread over the nodes
  (`maxSkew: 1`, `whenUnsatisfiable: ScheduleAnyway`); R1's labels, `app.kubernetes.io/name: factory-worker` and
  `app.kubernetes.io/part-of: factory`, on the Job and its pod.
- **R5** Every container of the runtime image runs `registry.matheplus.ninja/stock2market/runtime:<commit hash>` (D9),
  with `imagePullPolicy: IfNotPresent`; the base names the image without a tag, and the overlay's `images:` sets it
  (R11).
  The tag is the one CI's `upload` pushes, the Makefile's `COMMIT_HASH` (`git describe --match=NeVeRmAtCh --always
  --abbrev=8`, the commit's first 8 or more hex digits: more when 8 are ambiguous among the objects of the clone that
  makes it). RabbitMQ and Postgres run `rabbitmq:4-management` and `postgres:16`. The image installs `tini`
  (D18), and its kubectl comes from the Kubernetes apt repository of v1.36, the cluster's minor version (kubectl
  supports one minor version of skew). CI (D9):
  - the stages `test`, `build`, `upload`, `release`, `deploy`, as gamble's and gamble2sql's;
  - `upload` runs on master's pipelines only; `build` still runs on every branch;
  - the template `.common` writes `/kubeconfig` from the variable `K8S_CONFIG` (base64), as gamble2sql's did;
  - the job `deploy-k8s` extends `.common`, in the stage `deploy`, with `environment: x500` and `resource_group: x500`
    (one deploy at a time), only on master and only when `K8S_CONFIG` is set (`rules:` on the branch and the variable),
    and runs `make -C k8s apply env=x500`, leaving `version` to `k8s/Makefile` (R11). The project's setting "Prevent
    outdated deployment jobs" is on, so that GitLab skips an older pipeline's deploy after a newer one's. Its "Allow job
    retries for rollback deployments" is on too, so a retry of an older pipeline's `deploy-k8s`, by hand, runs and
    deploys that commit: a way back (D9, R11);
  - `K8S_CONFIG` is a kubeconfig that can do anything in the cluster. It is the GitLab group `stock2market`'s
    variable, set for gamble2sql's k8s deploy (removed Nov 5 2026), neither protected nor masked, so every pipeline of
    the group's projects has it, a branch's that a job pushed included (R17) (Christian, Nov 11 2026: it stays).
    Christian manages it in GitLab's settings by hand, outside any Claude Code session, never through `glab` or a
    command whose output a session would hold.
- **R6** Resources (D7, D17):

  | Pod | CPU request | CPU limit | Memory request | Memory limit |
  |---|---|---|---|---|
  | a worker | 500m | 2 | 1 Gi | 2 Gi |
  | `rabbitmq` | 100m | | 256 Mi | 1 Gi |
  | `postgres` | 100m | | 256 Mi | 1 Gi |
  | `api` | 100m | | 128 Mi | 512 Mi |
  | `orchestrator` | 100m | | 256 Mi | 1 Gi (the router's `claude -p` takes about 300 MB for seconds) |
  | `linear` | 50m | | 128 Mi | 512 Mi |
  | `starter` | 50m | | 128 Mi | 512 Mi (a `kubectl logs -f` per worker it follows, and its poll's two listings every 2 seconds, [starter](starter.md) R14, R15) |

  No pod requests or limits `ephemeral-storage`: a worker on gamble, the largest clone, writes far less than a node's
  free disk (O3).

- **R7** Two Ingresses of the class `tailscale` (D6), both TLS on the tailnet's names:
  - `factory-hooks`: the annotation `tailscale.com/funnel: "true"`, `tls.hosts: [factory-hooks]`, one rule with one
    path, `/hooks/linear`, of type `Prefix`, to `linear:8010`, and no default backend. Its URL:
    `https://factory-hooks.tail464dff.ts.net/hooks/linear`.
  - `factory-api`: no Funnel annotation, `tls.hosts: [factory-api]`, the default backend `api:8000`. Its URL, the
    clients' `FACTORY_API_URL`: `https://factory-api.tail464dff.ts.net`.

  The operator's proxy passes `/hooks/linear` and every path below it to the adapter whole, and answers every other
  path itself with a plain-text 404 (O1): so a 401 from the hook's name is the adapter's.
- **R8** No Service of the factory is a NodePort or a LoadBalancer, and the factory has no other Ingress: it answers
  nothing on the LAN, and on the tailnet only through R7.

### The Secrets

- **R9** `make -C k8s secrets env=x500` reads its files at the checkout's root (the directory above `k8s/`), and
  creates the namespace `factory` when it is missing, then creates or replaces in it, with the context `K8S_CONTEXT`
  (default `microk8s`):
  - `factory-env-docker`, from `.env.docker` with `.env.x500`'s variables in place of its own (D14, D15), a key per
    variable, for the workers' `envFrom`. `.env.x500` (ignored by git's `.env*`, mode 600) holds exactly
    `FACTORY_S3_BUCKET`, `AWS_ACCESS_KEY_ID` and `AWS_SECRET_ACCESS_KEY`; a missing file, another variable in it, or one
    of the three missing is refused;
  - `factory-env-docker-file`, from the same merged content, as one file under one key, for the orchestrator's mount
    ([orchestrator](orchestrator.md) R40 reads a file);
  - `factory-env-linear`, from `.env.linear`, a key per variable;
  - `factory-env`, from three of `docker/.env`'s variables and no others: `FACTORY_RABBITMQ_PASSWORD`,
    `FACTORY_POSTGRES_PASSWORD` ([store](store.md) R23) and `FACTORY_API_TOKEN` ([api](api.md) R24). Any other
    variable of `docker/.env` is no secret and changes no pod. One of the three missing is refused, naming it.

  The target reads each value as written, as `kubectl create secret --from-env-file` would, and that is what the pods'
  environment gets; `envfile.parse_env`, which reads the orchestrator's mounted `.env.docker`
  ([orchestrator](orchestrator.md) R40) and `srt`'s `docker/.env` ([clients](clients.md) D14, R12), takes quotes,
  `export`, white space at either end and a comment after the value (a `#` after white space) away, and a shell that
  sources `docker/.env` (`docs/RUNTIME.md`'s commands) expands a `$`. So that a line means the same to each, the target
  first checks that each file holds only `NAME=value` lines, blank lines and whole-line comments, with no quote around a
  value, no `export`, no `#` (any `#`, the simpler rule, though one that follows no white space is read alike), no `$`
  and no white space at either end of a value, and refuses otherwise, naming the file and the line's number, never its
  text. It applies each Secret with `kubectl apply --server-side` (a client-side apply would copy the values into the
  annotation `last-applied-configuration`), writes nothing to disk and prints no value. Each Secret carries an
  annotation with the SHA-256 of its source's content; the target reads that annotation (not the values) before it
  applies, and so knows which Secrets change; for `factory-env` the hash is of its three variables, not of the whole
  file. A pod reads a changed Secret only when it is recreated, so the target ends by naming the `kubectl rollout
  restart` each changed Secret needs. A new `FACTORY_RABBITMQ_PASSWORD` or `FACTORY_POSTGRES_PASSWORD` takes effect in
  the broker or the database only on an empty volume (`RABBITMQ_DEFAULT_PASS`, `POSTGRES_PASSWORD`), so it is set in the
  running one first (`rabbitmqctl change_password`, `ALTER USER`, through `kubectl exec`, the value from `docker/.env`
  by the shell, never typed or printed), then `make -C k8s secrets env=x500`, then the restarts; the target says so when
  `factory-env` changes, and `docs/RUNTIME.md` holds the commands. Neither the target nor `docs/RUNTIME.md` reads a
  Secret's values back (`kubectl get secret` with `-o yaml`, `-o json` or a `jsonpath`): they would reach the session's
  transcript. `kubectl describe secret` shows only the keys and their sizes, and is the check to use.

  A `kubectl` call that fails stops the target. `kubectl` can echo an object it was given or read, in any encoding, so
  only a call that neither sends nor reads a Secret shows its message. The first call, after the files' check, is a
  probe, `kubectl --context <K8S_CONTEXT> get namespace factory`: on NotFound the namespace is created; on any other
  failure the target prints the call, its exit code and its stderr in full, and makes no other call. A failed `create
  namespace` prints the same. A failed hash read prints only the call without its `-o` and its exit code; its stderr is
  read for a NotFound, which counts as changed, and never printed. A failed apply prints the Secret's name and its exit
  code, or that it did not end within its timeout, and nothing of `kubectl`'s output; then that running the target
  again is safe and reports what changed; then, under a heading, the restart each Secret the run found changed needs,
  in apply order up to and including the failed one ("none" when none changed), since the next run finds those already
  stored unchanged. These lines are the target's own text, and it doesn't read the hash again.
- **R10** Which pod gets which Secret, and nothing else of them:

  | Pod | Secrets |
  |---|---|
  | `rabbitmq` | `factory-env`: `FACTORY_RABBITMQ_PASSWORD` (also the Erlang cookie, [contracts](contracts.md) R5a) |
  | `postgres` | `factory-env`: `FACTORY_POSTGRES_PASSWORD` |
  | `api` | `factory-env`: all three |
  | `orchestrator` | `factory-env`: the broker's and Postgres's passwords; `factory-env-docker-file`, mounted |
  | `linear` | `factory-env`: Postgres's password and the API's token; `factory-env-linear` |
  | `starter` | `factory-env`: the broker's password |
  | a worker | `factory-env-docker` only |

  A pod takes `factory-env`'s variables by key (`secretKeyRef`), only those named; a worker takes all of
  `factory-env-docker` (`envFrom`), and `linear` all of `factory-env-linear`. A URL that holds a password is built in
  the pod's environment from the Secret's variable (`amqp://admin:$(FACTORY_RABBITMQ_PASSWORD)@rabbitmq/`), so no
  Secret holds a URL. k8s expands `$(X)` only from a
  variable defined earlier in the same container (in its `env` above, or by its `envFrom`), and leaves any other
  `$(X)` as it is, without an error: so each variable a value refers to comes before that value. A misordered
  `RABBITMQ_SERVER_ADDITIONAL_ERL_ARGS` would set the Erlang cookie to the public text `$(FACTORY_RABBITMQ_PASSWORD)`
  and still pass every check (A2).

### Deploying

- **R11** `k8s/Makefile`, as gamble2sql's was: `env` must be `x500` (the overlays it knows); `version` defaults to the
  commit's tag as the top Makefile makes it (`git describe --match=NeVeRmAtCh --always --abbrev=8`), which is what CI's
  `upload` pushed from the same commit (R5). Its targets:
  - `apply`: checks that the registry has `stock2market/runtime:<version>` (a `HEAD` of its manifest), refusing
    otherwise and naming the tag (by hand in a full clone, `git describe` can give 9 digits where CI's shallow clone
    gave 8: `version=` then takes the tag the pipeline's `upload` pushed); then `kustomize edit set image
    registry.matheplus.ninja/stock2market/runtime=…:<version>` in the overlay, `kustomize build <env> | kubectl apply -f
    -` (with `--kubeconfig=/kubeconfig` in CI and the context `K8S_CONTEXT`, default `microk8s`, on tp2), and the
    overlay's file put back as committed, so a by-hand apply leaves the checkout as it was; then `kubectl rollout
    status` of every Deployment and StatefulSet, at most 5 minutes, and a rollout that doesn't finish fails it;
  - `dry-run`: the same without the rollout, with `--dry-run=client`; `test`: `kustomize build <env>` alone;
    `secrets`: R9.

  The committed overlay names the tag `unset`, which no image has, so the manifests applied without `apply` (a `kubectl
  apply -k` by hand) can't start an image by chance. Applied client-side, a field the manifests set and that was changed
  by hand (`kubectl set env`, `kubectl edit`) goes back to the manifest's at the next apply; a field they don't set,
  such as an environment variable added by hand, stays until it is removed by hand (`kubectl set env … NAME-`). It
  prunes nothing: an object a later commit removes is deleted by hand, as the MR that removes it says. By hand, `apply`
  deploys the checkout it runs in, its manifests and the image of its commit; going back to an earlier commit is `apply`
  in a worktree of that commit, or a retry of that commit's pipeline's `deploy-k8s` (R5), neither across a migration
  (D9); a commit whose image the weekly cleanup removed is built and pushed again by retrying its pipeline's `build` and
  `upload` jobs. A deploy whose new API never becomes ready leaves the old one serving and fails at the rollout wait
  (D28); the fix is deployed as usual, and nothing is deleted by hand. k8s replaces a singleton crashing at its start
  by itself once an apply mends its template (O8, D23): nothing is deleted by hand. A singleton that runs but is still
  unready when the rollout wait fails, which `linear`, `orchestrator` and `starter` can, having a readiness probe
  (D24, D29), wasn't tried: its pod is deleted by hand (`kubectl delete pod linear-0`, `orchestrator-0` or
  `starter-0`), so that it starts again on the current template.
  `secrets` runs `python -m shibui_runtime.factory.k8s_secrets`, so that its logic is tested offline (A8). `kustomize`
  is CI's builder's (5.4.1, as gamble2sql's job used it) and tp2's own for a by-hand apply.
- **R12** A deploy while jobs run is safe: a worker's Job doesn't depend on the starter's pod, and a restarted starter
  takes over the running workers ([starter](starter.md) R8). Running workers keep their image to the end; the next ones
  take the new starter's (D10). A restarted orchestrator gives every running job a fresh lease
  ([orchestrator](orchestrator.md) R1).

### The Tailscale operator

- **R13** Installed by Christian with Helm (the chart `tailscale/tailscale-operator` at a pinned version), in its own
  namespace `tailscale`, with an OAuth client of the tailnet with the scopes the pinned version's documentation names
  (Devices Core and Auth Keys, write, at least; recent versions also ask for Services, write) and the tag
  `tag:k8s-operator`. The tailnet policy gets `tagOwners` for `tag:k8s-operator` and `tag:k8s`, `nodeAttrs` with
  `funnel` for `tag:k8s`, and, if its access rules don't already let Christian's devices reach every node, a rule from
  them to `tag:k8s` on port 443. MagicDNS and HTTPS are on already (tp2's Funnel uses them). The install is a component
  of gamble-infra (D20), `gamble-infra/k8s/tailscale-operator/` (gamble-infra !32): a Makefile that runs `helm upgrade
  --install` with the pinned chart version and a committed values file, the OAuth client's ID and secret read from a
  local file and never committed. That component is made in a session there, and its README holds the OAuth client's
  and the tailnet policy's steps (D20).

### The first deploy

- **R14** By hand, in this order, as `docs/RUNTIME.md` writes it (D21, D26). CI's deploys have applied the manifests
  before it (D9): the workloads exist, on empty volumes, and wait for the Secrets.
  1. Before: R13; x500's bucket and IAM user made (D14), their three variables in `.env.x500`;
     `FACTORY_POSTGRES_PASSWORD` and `FACTORY_API_TOKEN` in `docker/.env` (`docs/RUNTIME.md`); the image of master's
     head in the registry (R5). No Secrets yet.
  2. On Nov 11 2026, tp2's factory was stopped and its Funnel turned off for `/hooks/linear`. From here to step 6's
     mention, nobody writes in Linear's agent sessions (D21).
  3. `make -C k8s secrets env=x500`, only now: the Secrets start the applied workloads on their empty volumes, `linear`
     among them, which mustn't run beside tp2's. The migrations make the tables ([store](store.md) R4), and the
     adapter records its first start ([linear](linear.md) R37), so no prompt written before it counts
     ([linear](linear.md) R11).
  4. `make -C k8s apply env=x500` from a checkout of master's head, which replaces no pod when CI's last deploy was
     that commit. The rollout finishes.
  5. `srt` on tp2 with `FACTORY_API_URL` at R7's API name (it reads the token from `docker/.env`,
     [clients](clients.md) D14): `srt tasks` answers, with no task. Then the probe of R7's hook name: an unsigned
     delivery from outside, repeated until it gets 401 (M4's `deliver.py`), so that the name answers with its
     certificate before any delivery of Linear's (O5).
  6. In Linear: the Factory app's webhook URL changed to R7's, and saved. If saving gave it a new signing secret: into
     `.env.linear`, `make -C k8s secrets env=x500`, `kubectl rollout restart statefulset/linear`. Then a mention on a
     test issue arrives as a prompt `came_by` `webhook` and starts a task on x500.
- **R15** By hand, the test suites' Postgres side ([store](store.md) I2, [linear](linear.md) I1) runs against a
  database `factory_test` on x500's Postgres, reached through `kubectl port-forward svc/postgres 5433:5432`, with its
  URL built from `docker/.env` by the shell; CI runs the suites against its own service ([store](store.md) I2). The
  suites refuse every other database, so the factory's own is never touched.

### Backups (D4)

- **R16** By hand, when Christian wants one: `kubectl exec postgres-0 -- pg_dump -U factory -d factory` into
  `local_state/backups/` on tp2. A deploy doesn't wait for one (D9).

### What a job reaches

- **R17** Accepted (D1), and written in DESIGN.md's "Security" and `docs/RUNTIME.md`: a job's pod reaches every pod and
  Service of the cluster, the LAN, x500's host and its open ports (gamble's dev database on 15439, whose login is in
  gamble's README, as on tp2: [worker](worker.md) D25), the tailnet through x500's NAT (every device and port the
  tailnet policy lets x500 reach, O4), and the internet. It holds no ServiceAccount token (R2, R4), so the k8s API
  answers it 401. What keeps it from the factory:
  - the API: the token ([api](api.md) R24), which no job gets;
  - Postgres: its password ([store](store.md) R23), which no job gets;
  - RabbitMQ: the workers' account and its permissions ([contracts](contracts.md) R5a); the admin password is in no
    job's environment;
  - `linear`: Linear's signature on every delivery ([linear](linear.md) R4);
  - the operator's proxies: their tailnet keys are in Secrets of the namespace `tailscale`, which nothing in a job can
    read without a token.

  Accepted as well (the first by Christian, D25; the others proposed with this spec):
  - CI: every branch a job pushes (implement and fix push as their work) runs that branch's `.gitlab-ci.yml` on x500's
    group runner, which builds through x500's Docker socket. So a job can run code as root on x500, and from there
    reach the cluster as its admin (`lxc exec master -- microk8s kubectl`), read every Secret, or retag the image
    master's `upload` is about to push. That pipeline also has `K8S_CONFIG` (R5), unmasked: a branch whose CI prints
    it puts the cluster's admin kubeconfig into a job log, which the job reads with its GitLab token, and from its own
    pod it then reaches the k8s API as its admin; the same reach by a shorter way. This held before M5 for x500; M5
    puts the factory's secrets there. Closing the socket's way takes a change to the runner (no socket for branch
    pipelines, or a runner for protected branches only), which is x500's configuration, not this spec's (D1);
  - every other pod of the cluster holds a token that can do anything (the add-ons, the operator and its proxies), so
    a job that runs code in one of them holds the cluster, the factory's Secrets included. What stands in the way is
    each add-on's own surface: the ingress runs without its admission webhook, the dashboard asks for a token, the
    datastore for a client certificate; no other workload pulls an image by tag from the open registry today;
  - the registry (D9, with D25): a job can push and delete there, the factory's tag included. A pod that pulls the
    deployed tag after a job replaced it (a node that hadn't pulled it yet) runs the job's image, with that pod's
    Secrets, and the starter's token too if it is the starter's. A deleted tag stops new workers on nodes without the
    image ([starter](starter.md) D9), which shows; R11's retry of the commit's `build` and `upload` mends it;
  - RabbitMQ's metrics on 15692 ([contracts](contracts.md) R5a); another running job's open ports.

## Not in scope

- NetworkPolicies, another network plugin, RBAC, an upgrade of the add-ons (D1); KEDA (D5).
- Scheduled backups (D4).
- High availability: one replica of each; a node that fails takes what runs on it along until it is back, Postgres and
  RabbitMQ included (D13).
- Terraform for the AWS resources ([worker](worker.md) D17).
- The API's own S3 identity: `srt session pull` keeps the host's profile ([api](api.md) D5).
- Pools other than `default`, `command` jobs, the 5950x, gamble's dev data (M6, D22).
- TLS between the factory's pods.
- `.env.docker`'s X API keys and email password, which reach every job ([worker](worker.md) D22): Christian may
  remove them from the file, since nothing in the factory reads them.
- Temporary S3 credentials per job (deferred by Christian, Nov 10 2026): the starter, not the workers, would hold the
  long-lived key of D14's user and give each Job credentials from an `AssumeRole` of a role with the same policy, valid
  until the Job's deadline. A job that reads its credentials ([worker](worker.md) D18) would then hold hours of access
  to the bucket, not access until the key is rotated. It needs code in the starter.

## Open checks

All answered on Nov 11 2026, in the integration runs on x500, which the description of the MR that marks M5 built
records.

- **O1** Whether a request to R7's `/hooks/linear` reaches the adapter as `/hooks/linear`: an unsigned delivery gets
  the adapter's 401, not its 404. And what `/`, `/health` and `/hooks` answer from outside, and whether `tls.hosts`
  gives the names R7 says. **Answered (I1, I5):** the names are R7's, with no suffix. From outside through Funnel, an
  unsigned and a forged delivery get the adapter's 401, `GET /hooks/linear` its 405 and `/hooks/linear/x` its 404;
  the proxy itself answers "404 page not found" to `/`, `/hooks`, `/hooks/`, `/hooks/linearx`, `/health`, `/tasks`,
  `/docs` and `/hooks/linear/../health`, which never reach the adapter (`Prefix` matches whole path segments). R7 says
  so.
- **O7** Whether CI's pushes are a single manifest, Docker v2 or OCI (Docker 29 on x500), or an index: x500's cleanup
  keeps only the manifest a kept tag points to, so an index's untagged children would be deleted and pulls would fail.
  **Answered (I1):** a single Docker v2 manifest (`application/vnd.docker.distribution.manifest.v2+json`). R5
  stands.
- **O8** Whether a deploy that mends a crashing singleton replaces its pod by itself (`Parallel`, k8s 1.36, D23), or
  the pod has to be deleted (R11). **Answered (I12):** by itself. The starter, crashing at each start (exit 1,
  `CrashLoopBackOff`), had its pod replaced 2 seconds after `make -C k8s apply` set its template back, none deleted
  by hand. R11, D23 and `docs/RUNTIME.md` say so.
- **O2** Server-sent events through R7's tailnet Ingress: whether `srt follow` gets each event as it comes (no
  buffering), and whether an idle stream stays open past the API's 15-second comments. Also [api](api.md) O1, which
  waits for a client off the API's host: when tp2's network goes while it follows a task, whether the API's binding
  goes. **Answered (I8):** each event comes as it happens, and a stream stayed open through 71 seconds without an event.
  With tp2's tailnet down for about 70 seconds, the API kept the proxy's connection, since it never sees tp2; the
  client's connection survived too, and its held events came in one burst about 40 seconds after the tailnet was back,
  none lost or doubled, with no reconnect. [api](api.md) R18 and [api](api.md) D18 say what a vanished client host
  leaves. A much longer cut wasn't tried. I8 ran before [clients](clients.md) D15, by which `srt follow` and the TUI
  count 45 seconds without a line as a drop, and no cut was run since. By D15 a cut like I8's would end the client's
  connection instead of keeping it, and the clients would open the stream again after the tailnet is back; how long
  after wasn't measured. They get a new `state`, not the events held during the cut, which a new stream doesn't replay
  ([api](api.md) R16).
- **O3** A worker's disk: the largest clone with its `make init` (gamble's) in the pod's writable layer, on a 78 GiB
  node disk that also holds the 2.7 GB image. **Answered (I6, I3):** gamble's clone with its `.venv` takes 739 MiB,
  runtime's 133 MiB, by `du` in the pod; `make init` adds little to the uv cache (`~/.cache/uv` 985 MiB in gamble's job,
  all of `~/.cache`, mostly uv's, about 980 MiB in runtime's); worker1's disk had 55 GiB free. About 0.8 GiB per gamble
  job, an estimate (the writable layer itself wasn't read), 3.2 GiB for four: R6 sets no `ephemeral-storage`. Since Nov
  13 2026 ([worker](worker.md) D28) the image has no uv cache, and a job's `make init` fills its own `~/.cache/uv` in
  the pod's writable layer, so a job's disk grows by its download (gamble's 710 MB, measured on tp2); not measured in a
  pod.
- **O4** Whether a pod reaches the tailnet's addresses (100.64.0.0/10) through x500's NAT. **Answered (I6):** it
  does: a job connected to the API proxy's tailnet address on 443, and tp2's tailnet address refused its port 22, so
  the packets got there. R17 says so.
- **O5** The operator may provision a name's certificate on its first connection, which can be slow or time out
  (Tailscale's limitations for the operator): how long R14 step 5's first probe takes to get its 401, before Linear's
  first delivery. **Answered (I1):** the hook's name answered its first connection quickly, its certificate likely
  fetched when its proxy started, and the probe got its 401 at its first try; only the API's name waited for its
  certificate. The times are in `docs/RUNTIME.md`; no requirement changes.
- **O6** How long a worker's pod takes from the Job's creation to its container's start on a node without the image
  (from the LAN registry), against [starter](starter.md) R17's 5 minutes. **Answered (I7):** 70 seconds on master, all
  of it the image's pull ("Image size: 993884734 bytes", as the kubelet reported it, against the 2.7 GB the image takes
  unpacked). [starter](starter.md) R17's 5 minutes stand, and R11 pulls nothing ahead.

## Acceptance

Offline, in CI and in a factory job alike. `tests/test_factory_k8s.py` reads what `kubectl kustomize k8s/x500`
renders (kubectl's own kustomize: the factory's image has kubectl and no `kustomize`):

- **A1** R2: every pod but the starter's sets `automountServiceAccountToken: false`, and every pod
  `enableServiceLinks: false`, `RuntimeDefault` and a 10-second grace period; the namespace's `default` ServiceAccount
  sets it too; the starter's runs as `factory-starter`, with its Role and binding.
- **A2** R3, R1, R6, R10, read from the rendered objects alone, with no value copied but those named here:
  - the workloads are exactly R3's six (no third-party queue UI, D19), each with one replica and one container of its
    name, of R3's kind: the API a Deployment with D28's `RollingUpdate` (`maxSurge: 1`, `maxUnavailable: 0`), the
    singletons StatefulSets with D23's `Parallel`, `rabbitmq` and `postgres` StatefulSets with the default policy;
  - `linear`, `orchestrator` and `starter` run `tini --` first (D18), then `python3 -m
    shibui_runtime.factory.<name>`; `api` runs `python3 -m shibui_runtime.factory.api`; `rabbitmq` and `postgres` run
    their image's own command; no container has `args`;
  - the readiness probes: `api`'s and `linear`'s a `tcpSocket` probe on a port of their own Service (D24), the
    orchestrator's and the starter's exactly `test -f /tmp/ready`, the path their processes write (D29), `rabbitmq`'s
    and `postgres`'s an exec probe; no liveness or startup probe anywhere;
  - `rabbitmq` and `postgres` each have one claim (D13's 5 Gi, `ReadWriteOnce`), their container's one mount, at the
    path R3's table names, and worker2's node selector; the others have neither;
  - the orchestrator's Secret `factory-env-docker-file` mounted read-only by `subPath` at its `FACTORY_ENV_FILE`; the
    starter's ConfigMap mounted read-only, with `FACTORY_K8S_JOB_TEMPLATE` naming the template's key inside it (R4);
    no mount in `api` and `linear`;
  - a ClusterIP Service of the name for `rabbitmq`, `postgres`, `api` and `linear`, its `targetPort` equal to its
    `port`, each port named when there are more, and none for the others; the headless `<name>-pods` of each
    StatefulSet, its `serviceName`; no `hostname`, `subdomain`, `hostNetwork` or `hostPort`;
  - R6's requests and limits on every pod; R1's labels on every object; no Job among the rendered objects (R4);
  - by name, the variables a requirement makes load-bearing: `rabbitmq`'s `RABBITMQ_SERVER_ADDITIONAL_ERL_ARGS` and
    `RABBITMQ_CTL_ERL_ARGS` start with `-setcookie $(FACTORY_RABBITMQ_PASSWORD)` ([contracts](contracts.md) R5a); the
    starter's `FACTORY_WORKER_AMQP_URL` equals the worker template's `AMQP_URL` ([contracts](contracts.md) R5a,
    [starter](starter.md) R9a), its `FACTORY_STARTER_MAX_CONTAINERS` is 4 (D17), and it has no
    `FACTORY_STARTER_BACKEND`; the orchestrator's `FACTORY_WORKSPACE_RULES` is `WORKSPACE_SHARED.md`
    ([orchestrator](orchestrator.md) R23, R39); `linear` has no broker URL ([linear](linear.md) R45). The other
    variables' values aren't checked;
  - every `$(X)` in a value names a variable defined earlier in the same container, by its `env` (R10).
- **A3** R4: the worker template has `backoffLimit: 0`, `restartPolicy: Never`, R2's pod settings, no image, `tini --`
  before the worker, `envFrom` only `factory-env-docker`, the three variables of [worker](worker.md) R24, no
  `DATABASE_URL`, no reference to `factory-env` or `factory-env-linear`, `NET_RAW` dropped, R6's resources, the spread,
  both labels.
- **A4** R5: every runtime container's image is `registry.matheplus.ninja/stock2market/runtime`, untagged in the
  base and tagged `unset` by the committed overlay's `images:`, with `imagePullPolicy: IfNotPresent`, and `rabbitmq` and
  `postgres` run R5's images; the
  Dockerfile installs `tini` and takes kubectl from v1.36's repository; in `.gitlab-ci.yml` (a test reads it): the
  five stages, `upload` only on master, `build` on every branch, `.common` writing `/kubeconfig` from `K8S_CONFIG`, and
  `deploy-k8s` extending it, in `deploy`, with `environment: x500` and `resource_group: x500`, only on master and only
  with `K8S_CONFIG`, running `make -C k8s apply env=x500` without a `version`.
- **A5** R7, R8: both Ingresses have `ingressClassName: tailscale` and R7's `tls.hosts`; `factory-hooks` has exactly one
  path, `/hooks/linear`, `Prefix`, to `linear:8010`, no default backend, and is the only one with the Funnel annotation;
  `factory-api` has the default backend `api:8000` and no rule; each backend's port is a port of its Service; no
  NodePort, no LoadBalancer, no other Ingress.
- **A6** R9, R10: no Secret in `k8s/`; each pod references only the Secrets and keys R10 gives it; `.dockerignore`
  keeps `docker/.env*` out of the image ([contracts](contracts.md) R5a).
- **A7** R1, R11: `kubectl kustomize k8s/x500` renders (offline); `k8s/Makefile`'s default `version` is the top
  Makefile's `COMMIT_HASH` command, an `env` other than `x500` is refused, and `apply` checks the tag, puts the
  overlay's file back and waits for the rollout (its recipe, read as text).
- **A8** R9, with a fake `kubectl`: the namespace made when missing; `.env.x500`'s three
  variables in place of `.env.docker`'s in both of R9's Secrets made from it, and a missing file, an extra variable or
  a missing one refused; `factory-env` with exactly the three keys, one missing refused, and a change of another
  variable of `docker/.env` leaving its hash and the restart hints as they were; the env files' check,
  each refused form refused with the file and the line's number and no value in the output; server-side apply; the
  hash annotation, and the restart hints only for the Secrets whose hash changed, with the password step when
  `factory-env` does; a failing probe with its call, its exit code and its stderr in full (a multi-line one too, and one
  with a blank first line, indented lines and spaces at its end, all kept; only its trailing newlines are dropped) and
  no other call, and a failing `create namespace` with its stderr; a failing hash read, its stderr holding values,
  with only the call and the exit code; a failing apply of each Secret, whose `kubectl` writes every value, the Secret
  it was given and its stdin to stdout and stderr, as they are, in base64 and JSON-escaped, with only the Secret's
  name, the exit code, the rerun line and the restarts of the Secrets changed up to and including it (the password
  step with `factory-env`, "none" when none changed); an apply that doesn't end, with its timeout in place of the exit
  code and the same lines; the run after a failed one, with the Secrets not yet stored changed and their restarts; no
  value in any output, as it is, in base64 or JSON-escaped, and no file written.

Integration runs on x500, by Christian and a session, recorded in the description of the MR that marks M5 built:

- **I1** The first deploy (R14): every step; x500's record empty and migrated at its first start; every
  pod ready, and none restarted in the 5 minutes after all were (restarts while they wait for each other at the start,
  R3's start order, don't count); O1's names; O5; O7.
- **I2** The token ([api](api.md) R24): R7's API name answers 401 without the token and with a wrong one, `/health`
  200, and `srt tasks` works with it.
- **I3** GAM-206's first line: a `software-change` task on runtime, delegated in Linear, goes from shape to its MR, its
  review loop and its report. One Job per job run (the starter's log of its launches against the
  record's jobs; the starter removes finished Jobs, so `kubectl get jobs` shows only the running ones), never two runs
  of one attempt (no job with a second `started`); the workers' account in `rabbitmqctl list_users` after the first
  launch ([starter](starter.md) R9a); O3 measured on its implement job.
- **I4** GAM-206's second line: a worker's pod deleted in the middle of a `review` job (`kubectl delete pod --force
  --grace-period=0`): the job is lost when its lease runs out, retried `fresh` as review's template says, and the task
  goes on.
- **I5** GAM-206's third line: from the internet only `/hooks/linear` answers (M4's `deliver.py` from outside, through
  Funnel's public relays): unsigned and forged deliveries 401, a stale one 400; `/`, `/health` and `/hooks` don't reach
  the adapter (O1); R7's API name has no public answer; the MetalLB address and the LAN serve nothing of the factory
  (R8).
- **I6** What a job reaches (R17): a `job` task whose job tries each and reports: no token under
  `/var/run/secrets/kubernetes.io/`, and the k8s API's 401; the API's 401 without the token; Postgres refusing
  `factory:factory`; the management API refusing `factory-worker`; its environment without `FACTORY_RABBITMQ_PASSWORD`,
  `FACTORY_POSTGRES_PASSWORD` and `FACTORY_API_TOKEN`, and without variables for the factory's Services (only the
  `KUBERNETES_*` ones k8s always adds); the nodes' ports it can reach answering nothing that helps it: the API server
  (16443) 401, the kubelet (10250) 401, the datastore (12379) nothing without a client certificate, and microk8s's
  cluster agent (25000) nothing without its token; and O4.
- **I7** The starter on k8s ([starter](starter.md) I5): five tasks at once and never more than 4 workers (`kubectl get
  pods` every 2 seconds); the starter's pod deleted while a worker runs, the worker going on, the new starter starting
  only once the old one is gone (D23) and counting the worker; the deadline with `FACTORY_STARTER_DEADLINE_S=60` for
  one run (`kubectl set env statefulset/starter`), the starter's stop logged before k8s's backstop, and the variable
  removed afterwards (`kubectl set env statefulset/starter FACTORY_STARTER_DEADLINE_S-`), since the manifests don't
  set it and a deploy wouldn't (R11); an exit with 3 (the ConfigMap's template given a
  `FACTORY_S3_BUCKET` that doesn't exist, and the starter restarted, [starter](starter.md) R12) pausing launches for 60
  seconds, the job still queued; then the template put back and the starter restarted again.
- **I8** O2: `srt follow` through R7's name during a job, and tp2's network cut while it follows.
- **I9** R12 and D9: a merge to master while a job runs; CI's `deploy-k8s` deploys it, that job ends on its image, and
  the next job's pod runs the new tag; a branch's pipeline pushes no image and has no `deploy-k8s`; two merges in quick
  succession deploy one at a time, never the older over the newer; a deploy whose pods don't become ready fails its job;
  O6 measured on a node that hadn't pulled the image (see O6).
- **I10** x500 rebooted (Christian, with `x500-check`): the factory comes back by itself, a task that waited before can
  be approved from Linear after it, and the adapter's sweep brings any prompt whose delivery failed meanwhile.
- **I11** R16: a dump from x500 restored into a scratch database on x500's own Postgres (`factory_restore_check`,
  made and filled through `kubectl exec`), with the same number of tasks; the scratch database dropped afterwards.
- **I12** O8: the starter made to crash at its start (`kubectl set env statefulset/starter
  FACTORY_STARTER_BACKEND=none`, an unknown backend, [starter](starter.md) R12), then `make -C k8s apply env=x500` of
  the deployed commit, which sets it back: whether the starter's pod is replaced by itself within a minute, or only once
  it is deleted; R11 and `docs/RUNTIME.md` say what it showed.
- **I13** D14, before I1, as [worker](worker.md) I11 for the development ones: with `.env.x500`'s keys, `head-bucket`
  answers on `shibui-factory-x500`, and a `put-object` into `shibui-factory-dev` is refused;
  `get-public-access-block`, `get-bucket-encryption` and `get-bucket-lifecycle-configuration` show R27's settings.

## Stops

- A change to the cluster's configuration: its network plugin, its authorization, its add-ons or their settings (D1).
- Anything that needs a job to reach the cluster: jobs have no kubectl context and no token.
- A contract change.
