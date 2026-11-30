# The factory on k8s

- **Milestone:** M5, Linear GAM-206.
- **Status:** its row in [README.md](README.md) ("The specs").
- **Code:** `k8s/` (the manifests, `k8s/base/`, and `k8s/Makefile`'s `secrets`), the chart `charts/factory/` and its
  example values `examples/values.yaml` (D35), `src/shibui_runtime/factory/k8s_secrets.py` (`make -C k8s secrets`), the
  `deploy` stage of `.gitlab-ci.yml` (the trigger of x500's deploy, D33), `tests/test_factory_k8s.py`, its overlay
  `tests/fixtures/factory/k8s-overlay/` and the chart's test values `tests/fixtures/factory/chart-values.yaml`.
  The parts other specs hold: the starter's k8s backend ([starter](starter.md) D8, D9, R12 to R17), the API's token
  ([api](api.md) D16, R24) and its clients' ([clients](clients.md) D14, R13; [linear](linear.md) D23, R48), Postgres's
  password ([store](store.md) D9, R23).

## The task

The factory runs on x500's microk8s cluster, and only there (D30): one image, its entrypoints, its environment
variables and its credentials, from the env files on tp2, with x500's own S3 bucket and user. The cluster's
configuration doesn't change. Its network plugin enforces no NetworkPolicy and its authorization allows everything, so
the factory keeps jobs away from what they mustn't use with credentials, not with networks: a token for the API, a
password for Postgres, the broker's accounts as they are, and no ServiceAccount token in any of its pods but the
starter's. The starter starts the workers as Jobs. The Tailscale Kubernetes operator publishes `/hooks/linear` through
Funnel and puts the API on the tailnet, where `srt` and the TUI on tp2 reach it with the token. Linear's webhook points
at x500.

## The cluster as found

x500's cluster as it was read on Nov 9 and 11 2026 (read-only, `kubectl --context microk8s`, `ssh x500`): the facts
the requirements below rest on, which a job can't look up. gamble-infra's `X500.md` is x500's runbook.

- microk8s v1.36 with containerd in three LXD VMs on x500 (AMD 5700G, 8 cores and 16 threads, 64 GB): `master`,
  `worker1` and `worker2`, each with 4 vCPUs, 6 GiB (about 5.95 GB allocatable) and a 78 GiB disk, none tainted. In
  use before the factory: master 1.2 GB (most system pods), the workers about 0.5 GB each.
- **The network plugin is flannel,** which enforces no NetworkPolicy: the API server stores one, and nothing applies it.
- **Authorization allows everything:** the `rbac` add-on is disabled and the API server runs with
  `--authorization-mode=AlwaysAllow`, so any authenticated request may do anything, a pod's ServiceAccount token
  included, and every pod of the add-ons holds such a token. A request without credentials gets 401; the kubelets
  refuse anonymous requests and have no read-only port.
- Storage: one StorageClass, `microk8s-hostpath` (default, `WaitForFirstConsumer`, no expansion). A volume is a
  directory on the node where its pod first ran, and stays there.
- The registry `registry.matheplus.ninja` (the registry add-on, on worker1) has no authentication: anyone on the LAN,
  or in the cluster, can push and delete. x500's weekly cleanup keeps each repo's 20 newest tags and every tag a
  cluster pod or workload names as `<repo>:<tag>`, and deletes every other manifest by digest: an image named by
  digest alone counts as unused. CI pulls its builder image from it by tag. CI's pushes are a single Docker v2 manifest
  (`application/vnd.docker.distribution.manifest.v2+json`), not an index whose untagged children the cleanup would
  delete (O7).
- The ingress (ingress-nginx, class `public`) is on MetalLB's one LAN address; cert-manager and external-dns run
  beside it.
- Also on x500: the GitLab runner (Docker executor, 5 jobs at once), gamble's dev stack in Docker (its Postgres
  published on `0.0.0.0:15439`), Tailscale on the host. The VMs reach the LAN on `br0` and the internet through x500's
  NAT.
- Every change on x500 and in its cluster needs Christian's go, each time (`X500.md`).

## Decisions

Christian's, Nov 9 2026, final:

- **D1** The cluster's configuration doesn't change: its network plugin and its authorization stay as they are. "This
  is not an enterprise environment, it's just me on a local LAN for now." Jobs are kept from the factory by tokens,
  users and passwords, not by networks. Installing Helm charts, such as the Tailscale operator, is no such change.
- **D2** Replaced by D30 (Nov 15 2026).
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
- **D7** A worker's memory: 1 GiB requested, a 2 GiB limit, so that a repo's parallel test suite has room: a worker
  peaked at 654 MiB (implement with `make check`; fix 541, review 402) and about 1.3 cores, with every target repo's
  pytest in one process (Nov 9 2026).

Proposed with this spec:

- **D8** No ServiceAccount token in any pod of the factory but the starter's (`automountServiceAccountToken: false`,
  also on the namespace's `default` ServiceAccount and in the workers' Job template). With `AlwaysAllow` a token is
  the whole cluster, every Secret included, and the image has `kubectl`. The starter's token is its means to start
  workers ([starter](starter.md) D1), and root over everything they run on.
- **D9** The image is CI's build of a master commit, `registry.matheplus.ninja/stock2market/runtime:<commit hash>`,
  deployed by that tag, as gamble and gamble2sql deploy on x500, and CI deploys every merge to master (Christian, Nov 10
  2026; the deploy of every merge kept, Nov 11 2026; through `shibui-factory` since Nov 27 2026, D33):
  - CI pushes the image only from master: branches build it, to show it builds, and push nothing, so the registry holds
    only merged commits, the versions that are deployed;
  - a master pipeline's `deploy-k8s`, after its `upload`, starts `shibui-factory`'s deploy pipeline (R5), always, a
    merge that brings a migration included: the services apply it at their start ([store](store.md) R4), with no dump
    taken first. That pipeline deploys runtime's master head at its run, one run at a time, so an older commit never
    follows a newer one by itself. A deploy that fails, or whose pods don't become ready, fails that run, and so
    `deploy-k8s` and its pipeline, which is how it shows (R5, R11);
  - a run of `shibui-factory`'s pipeline by hand serves the first deploy's step 4 (R14) and a redeploy, and goes back
    when it names an earlier commit; never across a migration: a component refuses to start when the record holds a
    migration its code doesn't know ([store](store.md) R3), and no dump was taken before it, so past a migration the way
    is forward, a new merge;
  - accepted: a run that finds master at a later merge whose image isn't uploaded yet fails, and so does the earlier
    merge's pipeline (R5); the later merge's own run then deploys it.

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
- **D13** Postgres and RabbitMQ on hostpath volumes, both on `worker2` by a node selector, x500's overlay's (D33); the
  base names no node. A hostpath volume can't move, so its node is named rather than left to the first scheduling;
  worker1 holds the registry, master most system pods.
- **D14** x500 has its own S3 bucket and IAM user, as every environment has ([RUNTIME.md](../RUNTIME.md), "The S3 bucket
  and the workers' identity"): `shibui-factory-x500` and `shibui-factory-worker-x500`, with that section's settings for
  the bucket and the policy of [worker](worker.md) R28 on that bucket only, as one inline policy, `factory-s3`, as the
  development user has it (Christian, Nov 10 2026). Christian makes both by hand ([worker](worker.md) D17). A user and
  not a role: a role needs something to assume it with, and x500 has no instance profile or federation; reaching one
  would take a stored key anyway, which a job can read as it reads the worker's environment ([worker](worker.md) D18).
  `srt session pull` reaches x500's sessions with `--bucket shibui-factory-x500` and the host's profile.
- **D15** The Secrets come from the env files on tp2 (`.env.docker`, `.env.linear`, `docker/.env`) by `make -C k8s
  secrets env=x500`, and none is committed. Each variable keeps its name and its file, but for the three that D14 makes
  differ from `.env.docker`'s development ones, `FACTORY_S3_BUCKET`, `AWS_ACCESS_KEY_ID` and `AWS_SECRET_ACCESS_KEY`,
  which a file of their own, `.env.x500`, holds (R9).
- **D16** One factory (Christian, Nov 10 2026; since D30 there is no other): one Linear adapter answers the app's
  webhook, and no second one can run, so none is kept off by hand.
- **D17** Every pod requests CPU and memory and has a memory limit (R6), and at most 4 workers run at once on x500
  (`FACTORY_STARTER_MAX_CONTAINERS=4`), spread over the nodes. The requests fit on every node. The limits don't:
  worker2, with Postgres and RabbitMQ at their limits and two workers at theirs, would need about 6.5 GiB of its 5.95.
  Accepted: Postgres and RabbitMQ use about 50 MB each, and a worker reaches 2 GiB only with a parallel suite; a worker
  the kernel kills is a lost job, which its lease finds.
- **D18** The long-running containers `linear`, `orchestrator` and `starter`, and the workers, run `tini --` first (the
  image's `tini` package): the orchestrator as PID 1 ignored SIGTERM ([orchestrator](orchestrator.md) D19), and a
  `claude` can outlive its parent (DESIGN.md "Running Claude Code").
- **D19** No third-party queue UI: an unpinned third-party image would hold the admin password. RabbitMQ's own UI
  through `kubectl port-forward` serves instead.
- **D20** Shared cluster infrastructure lives in gamble-infra, the factory's own objects in runtime (Christian, Nov 10
  2026): the Tailscale operator is a component of gamble-infra (R13), with what it needs of the tailnet (the OAuth
  client, the tailnet policy's tags, Funnel and access rule), and `docs/RUNTIME.md` holds the factory's setup on x500
  (the bucket's variables, the Secrets, the first deploy, Linear's webhook) and points to that component;
  gamble-infra's `X500.md` points to both. x500's overlay and its deploy are `shibui-factory`'s (D33). The cluster
  itself, its VMs and add-ons, stays as it was set up from k8sdev, the private repository `christianrichter/k8sdev`
  that made x500's cluster (D1). The drawing (`docs/factory-architecture.excalidraw` and its SVG, which label the
  starter "KEDA / Docker Compose starter") is changed by hand.
- **D21** Linear's webhook is pointed at x500 only once x500 answers on R7's name (R14); nobody writes in Linear's agent
  sessions while the first deploy runs (R14's steps 2 to 6), so no delivery is due, none fails, and Linear has no
  failing webhook to disable.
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
  one pod, by its name. On 1.36 with `Parallel`, k8s replaces a crashing singleton's pod by itself once a deploy mends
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
- **D27** Replaced by D35 (Nov 30 2026).

Christian's, Nov 13 2026:

- **D28** The API's Deployment rolls out with `RollingUpdate`, `maxSurge: 1` and `maxUnavailable: 0`, its readiness
  D24's (Christian, Nov 13 2026): a deploy, or a `kubectl rollout restart deployment/api`, starts the new pod beside the
  old one and stops the old one once the new one is ready, so neither leaves a time without an API; until then a rollout
  stopped the old pod first, and left a few seconds without one. The API listens only once its start has succeeded
  ([api](api.md) R2), so a new API that fails its start never becomes ready and never replaces a running one: the old
  one keeps serving, and the deploy fails at R11's rollout wait. Two APIs for that moment do no harm (D23). The API
  migrates before it reads its playbooks and reaches the broker, so the old API serves on a schema newer than its code
  from a deploy's migrations until it stops: for seconds at a deploy that brings a migration, and until the fix is
  deployed when the new one fails after its migrations. Accepted, as the singletons run old code on a just-migrated
  schema for seconds at such a deploy too ([store](store.md) R4); a migration that drops or renames what the API reads
  is the case to reconsider.

Christian's, Nov 15 2026 (GAM-281):

- **D29** The orchestrator and the starter, which listen on no port, are ready once `/tmp/ready` exists: each writes
  that empty file once its start has succeeded ([orchestrator](orchestrator.md) R42, [starter](starter.md) R19), and
  each has an exec readiness probe, `test -f /tmp/ready`, with k8s's default timing, and no liveness or startup probe.
  Until then neither had a probe, so a deploy passed while a new orchestrator or starter crash-looped at its start;
  now its rollout wait fails (R11). On k8s a restarted container starts from a fresh writable layer, and neither pod
  mounts anything at `/tmp`, so the file of a previous run is never there. The probe catches a failure during the start,
  not a crash minutes later: neither process removes the file, and that is accepted.

Christian's, Nov 15 2026 (GAM-294):

- **D30** Compose goes: the factory runs on x500's cluster only, and D2 is reversed. Compose on tp2 couldn't be a way
  back (D26), nor run beside x500 (D16), so it couldn't test a branch either, and every new service or variable had to
  be built twice. Gone with it: the starter's Docker backend and its choice (`FACTORY_STARTER_BACKEND`), the compose
  file with rabbitscout, the image's Docker CLI and compose plugin, and `make pull`. Nothing will need that backend
  again: M6's 5950x has no Docker. tp2's volumes and Funnel are Christian's to delete by hand.

Christian's, Nov 15 2026 (GAM-289):

- **D31** `make -C k8s secrets` applies the four Secrets server-side and, on success, ends with one fixed line naming
  the restarts (R9). It keeps no hash of a Secret's content, so it names no restart per Secret, reports nothing of
  what changed, and after a failed apply names no restarts so far: these cost more code than they were worth, and
  restarts that weren't needed are accepted. The line check and the `.env.x500` merge (D15) stay.
- **D32** Moved to `stock2market/shibui-factory` (Nov 27 2026, D33).

Christian's, Nov 26 and 27 2026:

- **D33** x500's overlay, its apply commands and its deploy pipeline live in the private GitLab project
  `stock2market/shibui-factory`, whose pipeline runtime's `deploy-k8s` starts (R5, D9), not ArgoCD or Flux;
  `K8S_CONFIG` stays the GitLab group's (R5). Why: runtime is to become open source. The overlay names runtime's
  `k8s/base` by its sibling path, runtime cloned next to `shibui-factory`, and supplies exactly this, the contract the
  base builds against (R1; the ConfigMaps and the playbooks' mounts since D34) until `shibui-factory` deploys the
  chart, whose contract is its values (D35):
  - the namespace `factory`;
  - `images:` with `name: registry.matheplus.ninja/stock2market/runtime` and `newTag: unset`;
  - on the StatefulSets `postgres` and `rabbitmq`, the pod template's `nodeSelector` `kubernetes.io/hostname: worker2`
    (D13);
  - the ConfigMap `factory-workspace`, with kustomize's hash suffix, of one key, the workspace's `repos.toml`;
    required (D34);
  - the ConfigMap `factory-conf`, under that fixed name, without a hash suffix (`disableNameSuffixHash: true`), of three
    keys, the workspace's `repos.toml`, `mcp-servers.json` and `workspace.md`; required (D34);
  - optionally, a ConfigMap per workspace playbook, which the overlay mounts read-only as a directory at
    `/opt/factory/conf/playbooks/<name>/` in the container of `api` and of `orchestrator` ([playbooks](playbooks.md)
    R1); the base names none.

Christian's, Nov 25 and 28 2026 (GAM-380):

- **D34** The base declares the mounts of the workspace's files, and a deployment's overlay generates D33's two
  ConfigMaps from its own workspace: runtime is to become open source, and Shibui's workspace moves to
  `shibui-factory`. Each file is a `volumeMount` of its own, read-only, its `subPath` the file's key, at
  `/opt/factory/conf/<key>`, where the code reads it with `FACTORY_CONF_DIR` unset ([worker](worker.md) D29), and each
  pod has one `configMap` volume of its ConfigMap: `api`, `orchestrator` and `linear` mount `factory-workspace`'s
  `repos.toml`, and the workers' Job template (R4) mounts `factory-conf`'s `repos.toml`, `mcp-servers.json` and
  `workspace.md`. No pod mounts a directory at `/opt/factory/conf/` or `/opt/factory/conf/playbooks/`, which would
  hide an overlay's playbooks mounted below them (D33). `factory-workspace`'s hash suffix rolls the three workloads
  when its content changes; `factory-conf`'s name is fixed, since the template reaches the starter as the data of the
  ConfigMap `factory-worker-job`, inside which kustomize rewrites no name, and a worker's pod is new for every job, so
  it reads the current content. Neither volume is `optional`: without `factory-workspace` the three pods don't start
  and the deploy's rollout wait fails (R11); without `factory-conf` a worker's pod doesn't start, and its Job runs into
  its deadline (R3). The image holds no workspace ([worker](worker.md) R23), so `/opt/factory/conf/` in a pod holds
  only what is mounted, and a workspace's playbooks in `api` and `orchestrator` are exactly those the overlay mounts
  ([playbooks](playbooks.md) R1). The chart mounts the same files at the same paths, all from its `factory-conf`, and
  restarts the three by a checksum instead of a hash suffix (D35).

Christian's, Nov 30 2026 (GAM-382):

- **D35** A Helm chart in runtime, `charts/factory/`, replaces D27's Kustomize as the form a deployment installs:
  `helm upgrade --install -n <namespace>` with a values file, and nothing else. Why: runtime is to become open source,
  and a chart is the form another deployment can install. Third-party parts, such as the Tailscale operator, are
  installed from their own charts (R13).
  - The values, each commented in `charts/factory/values.yaml`, and `examples/values.yaml` a deployment's example:
    the image (`image.repository`, `image.tag`, both required), the workspace (`workspace`), `awsRegion` (the
    `AWS_REGION` of `api` and of the workers, default `eu-central-1`), the Secrets' names (`secrets`, their keys fixed,
    R10), the Ingresses (`ingress.hooks`, `ingress.api`, R7), `postgres`'s and `rabbitmq`'s `nodeSelector` (D13), each
    workload's and the workers' `resources` (R6's by default), `orchestrator.linearKeys` (its `FACTORY_LINEAR_KEYS`,
    left out when empty, so the code's default applies) and `starter.maxContainers` (`FACTORY_STARTER_MAX_CONTAINERS`,
    default 4, D17). What R2 to R6 fix besides is no value. The render fails with a message naming the value without
    `workspace.repos` (or with it empty), `image.repository` or `image.tag`, and for an enabled Ingress without its
    `className` or `host`.
  - The workspace's three files are YAML values: `workspace.repos` is rendered into `repos.toml` as its `repos` table
    (Helm's `toToml`, which orders the repos by name), `workspace.mcpServers` into `mcp-servers.json` as its
    `mcpServers` object, `{}` when absent, and `workspace.rules` into `workspace.md`, empty when absent (the worker
    fails a job only when the file is missing, [worker](worker.md) R31). They are the chart's ConfigMap `factory-conf`,
    under that fixed name. `srt conf check --values` checks them as the chart renders them ([clients](clients.md) R2).
  - The playbooks aren't values: a deployment makes one ConfigMap per playbook from its folder, outside the chart,
    `factory-playbook-<name>`, one key per file, and names them in `workspace.playbooks`; the chart mounts each one
    read-only as the directory `/opt/factory/conf/playbooks/<name>/` in the container of `api` and of `orchestrator`
    ([playbooks](playbooks.md) R1). No ConfigMap volume is `optional` (D34's reasons): a missing playbook's ConfigMap
    keeps both from starting, and the release's rollout fails.
  - A workspace change restarts what reads it by checksum annotations on the pod templates, so the chart's ConfigMaps
    keep fixed names: `api`, `orchestrator` and `linear` carry `checksum/repos.toml`, of the rendered `repos.toml`; the
    starter `checksum/worker-job.yaml`, of the rendered workers' template, which it reads once, at its start
    ([starter](starter.md) R12); `api` and `orchestrator` also `checksum/playbooks`, the value
    `workspace.playbooksChecksum`, a checksum of the playbooks' files that the deployment passes, since Helm doesn't see
    their ConfigMaps. The workers need none: every job's pod is new.
  - Every object keeps the name, R1's labels, the selector (only `app.kubernetes.io/name`) and, for the StatefulSets,
    the `serviceName` and the `volumeClaimTemplates` that `k8s/base` renders: Kubernetes lets neither a selector nor a
    StatefulSet's claim templates change, and a later switch takes x500's running objects over in place, their volumes
    kept. Names aren't prefixed with the release's, so one release goes into one namespace. The chart's templates set
    R1's two labels and no other; Helm adds `app.kubernetes.io/managed-by: Helm` and its `meta.helm.sh/*` annotations
    when it installs, never into a selector.
  - The chart holds neither the namespace nor its `default` ServiceAccount: Helm 3 refuses to install an object that
    exists without its release's labels and annotations, k8s makes `default` with every namespace, and `helm
    uninstall` would delete the namespace with Postgres's and RabbitMQ's volumes. A release goes into the namespace
    given to the install, which its objects and the starter's RoleBinding's subject name; `make -C k8s secrets` makes
    `factory` when it is missing and sets its `default` ServiceAccount on every run (R9), so D8 holds.
  - `k8s/base` stays, unchanged, with its kustomization, until `shibui-factory` deploys the chart: x500's deploy still
    builds `shibui-factory`'s overlay over runtime master's `k8s/base` (D33), and fails without it. Until then D33's
    list is the base's contract, and the chart's contract is its values; the requirements hold for both, each saying
    where the chart differs.

## Requirements

### The manifests

- **R1** `k8s/` holds plain manifests in `k8s/base/`, with a `kustomization.yaml`, and no overlay; they hold the
  namespace `factory`, and no Secret (R9). An overlay supplies D33's list and nothing else, and x500's is
  `shibui-factory`'s (D33). Every object of the base carries the label `app.kubernetes.io/part-of: factory` and the
  label `app.kubernetes.io/name`: on the objects of a workload (R3) and on what only it uses (its Services, ConfigMap,
  ServiceAccount, Role and binding, and the Ingress whose backend it is), the workload's name (`factory-worker` for R4's
  Jobs); on the namespace and its `default` ServiceAccount, `factory`. The ConfigMaps an overlay supplies (D33) are
  asked no labels. The chart `charts/factory/` (D35) renders the base's objects but the namespace and its `default`
  ServiceAccount, with these two labels on every object, pod template and claim template, and no other; its
  `factory-conf` carries `app.kubernetes.io/name: factory`. The playbooks' ConfigMaps a deployment makes for the chart
  are asked no labels.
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

  Each StatefulSet also has a headless Service, `<name>-pods`, as the one it is governed by. Each workload has one
  container, of its name, and no container has `args`; `rabbitmq` and `postgres` run their image's own command, as
  StatefulSets with the default pod management policy, and their claims are `ReadWriteOnce`. A Service's `targetPort`
  equals its `port`, each port is named when there are more, and each Service selects its workload's name label. No pod
  sets `hostname`, `subdomain`, `hostNetwork` or `hostPort`. The base mounts into `api` and `linear` only
  `factory-workspace`'s `repos.toml` (D34), and into `orchestrator` that file beside its `.env.docker` (R10); an overlay
  may add its playbooks to `api` and `orchestrator` (D33). The chart mounts `factory-conf`'s `repos.toml` in its place,
  and the playbooks `workspace.playbooks` names into `api` and `orchestrator` (D35). No pod mounts a directory at
  `/opt/factory/conf/` or `/opt/factory/conf/playbooks/` (D34). The checks are
  readiness probes; nothing has a liveness or startup probe. A worker's pod reaches every pod and Service (D1, R17). k8s
  adds the `KUBERNETES_*` variables to every container, which `enableServiceLinks: false` doesn't remove (the starter's
  kubectl uses them). RabbitMQ's node is `rabbit@rabbitmq-0`, the StatefulSet's pod's name. There is no start order: a
  service that can't reach Postgres or the broker at its start exits non-zero ([store](store.md) R4, [api](api.md) R2,
  [orchestrator](orchestrator.md) R1) and k8s restarts it, or it waits and asks again (the starter,
  [starter](starter.md) R2). A worker's name in the record is its pod's name, `factory-worker-<8 hex>-<5 characters>`
  (D11). A worker's Job has an `activeDeadlineSeconds` 5 minutes after the starter's deadline, which holds while the
  starter is down ([starter](starter.md) D8). The workers take a new image with the starter's own, at a deploy (D10).

- **R4** The worker's Job template, `k8s/base/worker-job.yaml` (the chart renders it from its values `awsRegion`,
  `worker.resources` and `secrets.envDocker`, in place of the region, the resources and the Secret's name below, D35),
  in the ConfigMap `factory-worker-job` mounted read-only into the starter's pod as the directory `/opt/factory/k8s/`,
  with `FACTORY_K8S_JOB_TEMPLATE=/opt/factory/k8s/worker-job.yaml`, and never applied as an object itself: a Job with
  `backoffLimit: 0` and `restartPolicy: Never` ([worker](worker.md) R22: k8s never retries it);
  `ttlSecondsAfterFinished: 3600`, so that k8s deletes a finished Job, with its pod and its log, an hour after it ended
  ([starter](starter.md) D5); R2's pod settings, `automountServiceAccountToken: false` among them (the starter refuses
  a template without it, [starter](starter.md) R12); no image (the starter sets it, D10); the command `tini -- python3
  -m shibui_runtime.factory.worker`; `envFrom` the Secret `factory-env-docker` and nothing else of R9's, plus
  [worker](worker.md) R24's `AMQP_URL=amqp://factory-worker:factory-worker@rabbitmq/`, `FACTORY_POOL=default` and
  `AWS_REGION=eu-central-1`; no `DATABASE_URL`; `factory-conf`'s three files, `repos.toml`, `mcp-servers.json` and
  `workspace.md`, each mounted read-only by `subPath` at `/opt/factory/conf/<key>`
  from one `configMap` volume of `factory-conf`, and no other volume (D34); the capability `NET_RAW` dropped
  ([worker](worker.md) D25: pods on a node share a bridge too); D7's memory and R6's CPU, and no `ephemeral-storage`
  (R6); a topology spread over the nodes (`maxSkew: 1`, `whenUnsatisfiable: ScheduleAnyway`); R1's labels,
  `app.kubernetes.io/name: factory-worker` and `app.kubernetes.io/part-of: factory`, on the Job and its pod.
- **R5** Every container of the runtime image runs `registry.matheplus.ninja/stock2market/runtime:<commit hash>` (D9),
  with `imagePullPolicy: IfNotPresent`; the base names the image without a tag, and an overlay's `images:` sets it
  (R1, D33); the chart runs `<image.repository>:<image.tag>`, both required values (D35). The tag is the one CI's
  `upload` pushes, the Makefile's `COMMIT_HASH` (`git describe --match=NeVeRmAtCh --always --abbrev=8`, the commit's
  first 8 or more hex digits: more when 8 are ambiguous among the objects of the clone that makes it). RabbitMQ and
  Postgres run `rabbitmq:4-management` and `postgres:16`. The image installs `tini` (D18), and its kubectl comes from
  the Kubernetes apt repository of v1.36, the cluster's minor version (kubectl supports one minor version of skew). CI
  (D9):
  - the stages `test`, `build`, `upload`, `release`, `deploy`, as gamble's and gamble2sql's;
  - `upload` runs on master's pipelines only; `build` still runs on every branch;
  - the job `deploy-k8s`, the only one of the stage `deploy`, so it runs after `upload`, only on master (`rules:` on the
    branch alone), starts `stock2market/shibui-factory`'s pipeline on its master with GitLab's own trigger, without a
    token and passing no variable, and takes that pipeline's result (`strategy: depend`): a failed deploy fails the
    job, and so its pipeline (D9, D33). It has no `environment`, `resource_group`, `extends` or `script`;
  - `K8S_CONFIG` is a kubeconfig that can do anything in the cluster; runtime's CI doesn't name it (D33). It is the
    GitLab group `stock2market`'s variable, set for gamble2sql's k8s deploy (removed Nov 5 2026), neither protected nor
    masked, so every pipeline of the group's projects has it, a branch's of runtime that a job pushed included (R17)
    (Christian, Nov 11 2026: it stays). Christian manages it in GitLab's settings by hand, outside any Claude Code
    session, never through `glab` or a command whose output a session would hold.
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
  free disk (O3: gamble's clone with its `.venv` took 739 MiB and a gamble job about 0.8 GiB, an estimate, against
  55 GiB free on worker1, Nov 11 2026; since worker D28 a job's `make init` also downloads its packages, gamble's
  710 MB on tp2).

- **R7** Two Ingresses of the class `tailscale` (D6), both TLS on the tailnet's names:
  - `factory-hooks`: the annotation `tailscale.com/funnel: "true"`, `tls.hosts: [factory-hooks]`, one rule with one
    path, `/hooks/linear`, of type `Prefix`, to `linear:8010`, and no default backend. Its URL:
    `https://factory-hooks.tail464dff.ts.net/hooks/linear`.
  - `factory-api`: no Funnel annotation, `tls.hosts: [factory-api]`, the default backend `api:8000`. Its URL, the
    clients' `FACTORY_API_URL`: `https://factory-api.tail464dff.ts.net`.

  The operator's proxy passes `/hooks/linear` and every path below it to the adapter whole, and answers every other
  path itself with a plain-text 404 (O1): so a 401 from the hook's name is the adapter's. Each backend's port is a
  port of its Service.

  The chart renders each Ingress only when its value enables it, `ingress.hooks` or `ingress.api` (both off by
  default), in these shapes, with the value's class (`className`), annotations and host (`tls.hosts`) in place of the
  constants above; an enabled one without its class or its host fails the render, naming the value. With x500's
  settings (the class `tailscale`, the hosts `factory-hooks` and `factory-api`, the Funnel annotation on
  `factory-hooks`) both are the ones above (D35).
- **R8** No Service of the factory is a NodePort or a LoadBalancer, and the factory has no other Ingress: it answers
  nothing on the LAN, and on the tailnet only through R7.

### The Secrets

- **R9** `make -C k8s secrets env=x500` reads its files at the checkout's root (the directory above `k8s/`), and creates
  the namespace `factory` when it is missing, then, on every run, applies in it the ServiceAccount `default` holding
  only `automountServiceAccountToken: false` (D8; the chart holds none, D35), then creates or replaces in it, with the
  context `K8S_CONTEXT` (default `microk8s`):
  - `factory-env-docker`, from `.env.docker` with `.env.x500`'s variables in place of its own, or appended when it lacks
    one (D14, D15), a key per variable, for the workers' `envFrom`, and three of its keys for `api` ([inputs](inputs.md)
    R2). `.env.x500` (ignored by git's `.env*`, mode 600) holds exactly `FACTORY_S3_BUCKET`, `AWS_ACCESS_KEY_ID` and
    `AWS_SECRET_ACCESS_KEY`; a missing file, another variable in it, or one of the three missing is refused;
  - `factory-env-docker-file`, from the same merged content, as one file under one key, for the orchestrator's mount
    ([orchestrator](orchestrator.md) R40 reads a file);
  - `factory-env-linear`, from `.env.linear`, a key per variable;
  - `factory-env`, from three of `docker/.env`'s variables and no others: `FACTORY_RABBITMQ_PASSWORD`,
    `FACTORY_POSTGRES_PASSWORD` ([store](store.md) R23) and `FACTORY_API_TOKEN` ([api](api.md) R24). Any other variable
    of `docker/.env` is no secret and changes no pod. One of the three missing is refused, naming it.

  A line can mean one thing as written, which is what `kubectl create secret --from-env-file` would read, and another to
  `envfile.parse_env`, which reads the orchestrator's mounted `.env.docker` ([orchestrator](orchestrator.md) R40) and
  `srt`'s `docker/.env` ([clients](clients.md) D14, R12): it takes quotes, `export`, white space at either end and a
  comment after the value (a `#` after white space) away, and splits a line at every line break `str.splitlines()`
  knows; and a shell that sources `docker/.env` (`docs/RUNTIME.md`'s commands) expands a `$`. So that a line means the
  same to each, the target first checks every line of the four files: each file is UTF-8, and holds only `NAME=value`
  lines, blank lines and whole-line comments, with no quote in a value, no `export`, no `#` (any `#`, the simpler rule,
  though one that follows no white space is read alike), no `$`, no white space at either end of a value, and in no line
  a line break other than `\n` (`\r`, `\x0b`, `\x0c`, `\x1c` to `\x1e`, `\x85`, U+2028, U+2029). It refuses otherwise,
  naming the file and the line's number (the file alone when it isn't UTF-8), never its text. Once every line of every
  file passes, the values come from `envfile.parse_env`, the one reader, which reads each as written; a name given twice
  keeps its first place and its last value. The target applies each Secret with `kubectl apply --server-side` (a
  client-side apply would copy the values into the annotation `last-applied-configuration`), writes nothing to disk and
  prints no value. A Secret carries no annotation: the `source-sha256` annotation an earlier version of the target set
  is dropped by its next apply, with the same field manager.

  A pod reads a Secret only when it is recreated, so a run that succeeds ends, after `made the namespace factory` when
  it made it, with this line, `<context>` the one given (D31):

  `restart what reads the Secrets: kubectl --context <context> -n factory rollout restart deployment/api
  statefulset/orchestrator statefulset/linear statefulset/starter; after a new FACTORY_RABBITMQ_PASSWORD or
  FACTORY_POSTGRES_PASSWORD, set first in the running broker and database, statefulset/rabbitmq statefulset/postgres too
  (docs/RUNTIME.md, "The Secrets")`

  The workers need no restart: the next ones take the Secret, and running ones keep theirs. `rabbitmq` and `postgres`
  are left out of the plain restart, which would cost the broker and the database for a moment. A new
  `FACTORY_RABBITMQ_PASSWORD` or `FACTORY_POSTGRES_PASSWORD` takes effect in the broker or the database only on an empty
  volume (`RABBITMQ_DEFAULT_PASS`, `POSTGRES_PASSWORD`), so it is set in the running one first (`rabbitmqctl
  change_password`, `ALTER USER`, through `kubectl exec`, the value from `docker/.env` by the shell, never typed or
  printed), then `make -C k8s secrets env=x500`, then the restarts, these two included; `docs/RUNTIME.md` holds the
  commands. Running the target again is safe. Neither the target nor `docs/RUNTIME.md` reads a Secret back (`kubectl get
  secret`, which with `-o yaml`, `-o json` or a `jsonpath` shows the values): they would reach the session's transcript.
  `kubectl describe secret` shows only the keys and their sizes, and is the check to use.

  A `kubectl` call that fails stops the target. `kubectl` can echo an object it was given or read, in any encoding, so
  only a call that neither sends nor reads a Secret shows its message. The first call, after the files' check, is a
  probe, `kubectl --context <K8S_CONTEXT> get namespace factory`: on NotFound the namespace is created; on any other
  failure the target prints the call, its exit code and its stderr in full, only its trailing newlines dropped, and
  makes no other call. A failed `create namespace` prints the same. Then, before the Secrets, the `default`
  ServiceAccount is applied with `kubectl apply --server-side` and the target's field manager, which also creates it
  when k8s's controller hasn't yet; that call neither sends nor reads a Secret either, so its failure prints `the
  ServiceAccount default: its apply exited <code>` and its stderr in full, and the target stops; the run's output
  lines don't change. A failed apply of a Secret prints only the Secret's name and its exit code, or that it did not
  end within its timeout, and nothing of `kubectl`'s output, and the target stops. Without `kubectl` on `PATH` it
  stops, naming it.
- **R10** Which pod gets which Secret, and nothing else of them:

  | Pod | Secrets |
  |---|---|
  | `rabbitmq` | `factory-env`: `FACTORY_RABBITMQ_PASSWORD` (also the Erlang cookie, [contracts](contracts.md) R5a) |
  | `postgres` | `factory-env`: `FACTORY_POSTGRES_PASSWORD` |
  | `api` | `factory-env`: all three; `factory-env-docker`: `FACTORY_S3_BUCKET`, `AWS_ACCESS_KEY_ID`, `AWS_SECRET_ACCESS_KEY` ([inputs](inputs.md) R2) |
  | `orchestrator` | `factory-env`: the broker's and Postgres's passwords; `factory-env-docker-file`, mounted read-only by `subPath` at its `FACTORY_ENV_FILE` |
  | `linear` | `factory-env`: Postgres's password and the API's token; `factory-env-linear` |
  | `starter` | `factory-env`: the broker's password |
  | a worker | `factory-env-docker` only |

  A pod takes `factory-env`'s variables by key (`secretKeyRef`), only those named; a worker takes all of
  `factory-env-docker` (`envFrom`), `api` only its three keys by key, and `linear` all of `factory-env-linear`. A URL that holds a password is built in
  the pod's environment from the Secret's variable (`amqp://admin:$(FACTORY_RABBITMQ_PASSWORD)@rabbitmq/`), so no
  Secret holds a URL. k8s expands `$(X)` only from a
  variable defined earlier in the same container (in its `env` above, or by its `envFrom`), and leaves any other
  `$(X)` as it is, without an error: so each variable a value refers to comes before that value. A misordered
  `RABBITMQ_SERVER_ADDITIONAL_ERL_ARGS` would set the Erlang cookie to the public text `$(FACTORY_RABBITMQ_PASSWORD)`
  and still pass every check (A2).

### Deploying

- **R11** `k8s/Makefile` has one target, `secrets` (R9): `env` must be `x500`, and `K8S_CONTEXT` (default `microk8s`)
  names the context. It runs `python -m shibui_runtime.factory.k8s_secrets`, so that its logic is tested offline (A8).

  A deploy (x500's: D9, D33) applies the base through an overlay (R1) and waits for the rollout of every Deployment and
  StatefulSet: one that doesn't finish fails the deploy. A field the manifests set and that was changed by hand
  (`kubectl set env`, `kubectl edit`) goes back to the manifest's at the next deploy; a field they don't set, such as
  an environment variable added by hand, stays until it is removed by hand (`kubectl set env … NAME-`). It prunes
  nothing: an object a later commit removes is deleted by hand, as the MR that removes it says. A `helm upgrade` of the
  chart (D35) removes what a commit drops from it, but x500 deploys through `k8s/base` until `shibui-factory` deploys
  the chart, and that deploy still prunes nothing. A commit whose image
  the weekly cleanup removed is built and pushed again by retrying its pipeline's `build` and `upload` jobs. A deploy
  whose new API never becomes ready leaves the old one serving and fails at the rollout wait (D28); the fix is deployed
  as usual, and nothing is deleted by hand. k8s replaces a singleton crashing at its start by itself once a deploy
  mends its template (O8, D23): nothing is deleted by hand. A singleton that runs but is still unready when the
  rollout wait fails, which `linear`, `orchestrator` and `starter` can, having a readiness probe (D24, D29), wasn't
  tried: its pod is deleted by hand (`kubectl delete pod linear-0`, `orchestrator-0` or `starter-0`), so that it starts
  again on the current template.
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
  them to `tag:k8s` on port 443. MagicDNS and HTTPS are on already. The install is a component of gamble-infra (D20),
  `gamble-infra/k8s/tailscale-operator/`: a Makefile that runs `helm upgrade --install` with the
  pinned chart version and a committed values file, the OAuth client's ID and secret read from a local file and never
  committed. That component is made in a session there, and its README holds the OAuth client's and the tailnet
  policy's steps (D20).

### The first deploy

- **R14** By hand, in this order, as `docs/RUNTIME.md` writes it (D21, D26). The deploys of master's merges have applied
  the manifests before it (D9): the workloads exist, on empty volumes, and wait for the Secrets.
  1. Before: R13; x500's bucket and IAM user made (D14), their three variables in `.env.x500`;
     `FACTORY_POSTGRES_PASSWORD` and `FACTORY_API_TOKEN` in `docker/.env` (`docs/RUNTIME.md`); the image of master's
     head in the registry (R5). No Secrets yet.
  2. From here to step 6's mention, nobody writes in Linear's agent sessions (D21).
  3. `make -C k8s secrets env=x500`, only now: the Secrets start the applied workloads on their empty volumes, `linear`
     among them, which mustn't run beside another adapter of the app (D16). The migrations make the tables
     ([store](store.md) R4), and the adapter records its first start ([linear](linear.md) R37), so no prompt written
     before it counts ([linear](linear.md) R11).
  4. A run of `shibui-factory`'s pipeline by hand (D9), which deploys master's head and replaces no pod when the last
     deploy was that commit. The rollout finishes.
  5. `srt` on tp2 with `FACTORY_API_URL` at R7's API name (it reads the token from `docker/.env`,
     [clients](clients.md) D14): `srt tasks` answers, with no task. Then the probe of R7's hook name: an unsigned
     delivery from outside, repeated until it gets 401 (M4's `deliver.py`), so that the name answers with its
     certificate before any delivery of Linear's (O5: on Nov 11 2026 the probe got its 401 at its first try;
     only the API's name waited for its certificate, a first connection of 6.2 seconds, all of it the TLS handshake).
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
    master's `upload` is about to push. That pipeline also has `K8S_CONFIG` (R5, D33), unmasked: a branch whose CI
    prints it puts the cluster's admin kubeconfig into a job log, which the job reads with its GitLab token, and from
    its own pod it then reaches the k8s API as its admin; the same reach by a shorter way. This held before M5 for x500;
    M5 puts the factory's secrets there. Closing the socket's way takes a change to the runner (no socket for branch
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

- **O1** Answered: see R7.
- **O7** Answered: see "The cluster as found".
- **O8** Answered: see R11 and D23.
- **O2** Answered: see [api](api.md) R18, [api](api.md) D18 and [clients](clients.md) D15.
- **O3** Answered: see R6.
- **O4** Answered: see R17.
- **O5** Answered: see R14.
- **O6** Answered: see [starter](starter.md) D9 and R17.

## Acceptance

Offline, in CI and in a factory job alike. `tests/test_factory_k8s.py` reads what `kubectl kustomize` renders of
`k8s/base` through the test's overlay, `tests/fixtures/factory/k8s-overlay/`, which supplies D33's list and nothing else
(kubectl's own kustomize: the factory's image has kubectl and no `kustomize`), and checks the rendered objects alone,
copying no value that a requirement or decision doesn't name. The overlay generates its ConfigMaps from the fixture
workspace `tests/fixtures/factory/conf/`, its `repos.toml`, `mcp-servers.json`, `workspace.md` and the playbook
`sample`, whose ConfigMap it mounts into `api` and `orchestrator` as `shibui-factory`'s overlay mounts its playbooks
(D34); the three carry R1's labels, `app.kubernetes.io/name: factory`, so that R1's check covers every rendered object.
Those files lie outside the overlay's directory, which kustomize's default load restrictor refuses, so the test renders
with `--load-restrictor LoadRestrictionsNone`. It also renders the chart (D35), `helm template -n factory` of
`charts/factory/` with `tests/fixtures/factory/chart-values.yaml`, which holds the fixture workspace as values (its
repos, catalog and rules, and `playbooks: [sample]`) and x500's settings (worker2 for `postgres` and `rabbitmq`, the
orchestrator's Linear keys, both Ingresses as R7 has them), and runs every check the two renders share on both: R1,
R2, R3, R4, R6, R7, R8, R10 and the mounts of the workspace's files. The base's own (its overlay, its files,
`factory-workspace`, the `default` ServiceAccount) stay the kustomize render's. Without `helm` on `PATH` the chart's
tests fail, naming it, as A7's do without `kubectl`.

- **A1** `tests/test_factory_k8s.py`: R2 and D8, offline.
- **A2** `tests/test_factory_k8s.py`: R1, R3, R4, R6, R9, R10, D13, D17 to D19, D23, D24, D28, D29, D34, contracts R5a,
  starter R9a, orchestrator R23 and linear R45, offline.
- **A3** `tests/test_factory_k8s.py`: R2, R4, R6, D34, [worker](worker.md) R24 and [starter](starter.md) D5, offline.
- **A4** `tests/test_factory_k8s.py`: R5, D9, D10 and D33, offline.
- **A5** `tests/test_factory_k8s.py`: R7, R8 and D6, offline.
- **A6** `tests/test_factory_k8s.py`: R9, R10 and [contracts](contracts.md) R5a, offline.
- **A7** `tests/test_factory_k8s.py`: R1, D13, D33 and D34, offline.
- **A8** `tests/test_factory_k8s.py`: R9, D15 and D31, offline.
- **A9** `tests/test_factory_k8s.py`: D35: the test values are the fixture workspace's files; the rendered `repos.toml`
  and `mcp-servers.json`, read back by `repos.load_repos` and as `select_mcp_servers` reads them, equal the values; the
  defaults without `mcpServers`, `rules` and `playbooks`; the objects' kinds and names, selectors, `serviceName`s and
  claim templates are the kustomize render's, its differences named; `factory-conf`'s mounts and the checksum
  annotations; the required values; `helm lint`; `examples/values.yaml`'s render; offline.

Integration runs on x500, by Christian and a session:

- **I1** The first deploy (R14): every step; x500's record empty and migrated at its first start; every
  pod ready, and none restarted in the 5 minutes after all were (restarts while they wait for each other at the start,
  R3's start order, don't count); O1's names; O5; O7.
- **I2** The token ([api](api.md) R24): R7's API name answers 401 without the token and with a wrong one, `/health`
  200, and `srt tasks` works with it.
- **I3** GAM-206's first line: a `software-change` task on runtime, delegated in Linear, goes from shape to its MR, its
  review loop and its report. One Job per job run (the starter's log of its launches against the
  record's jobs; finished Jobs stay listed for an hour, [starter](starter.md) D5), never two runs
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
- **I9** R12 and D9: a merge to master while a job runs; CI's `deploy-k8s` starts its deploy (D33), that job ends on
  its image, and the next job's pod runs the new tag; a branch's pipeline pushes no image and has no `deploy-k8s`; two
  merges in quick succession deploy one at a time, never the older over the newer; a deploy whose pods don't become
  ready fails its job; O6 measured on a node that hadn't pulled the image (see O6).
- **I10** x500 rebooted (Christian, with `x500-check`): the factory comes back by itself, a task that waited before can
  be approved from Linear after it, and the adapter's sweep brings any prompt whose delivery failed meanwhile.
- **I11** R16: a dump from x500 restored into a scratch database on x500's own Postgres (`factory_restore_check`,
  made and filled through `kubectl exec`), with the same number of tasks; the scratch database dropped afterwards.
- **I12** O8: the starter made to crash at its start, then a deploy of the deployed commit (a run of
  `shibui-factory`'s pipeline by hand), which sets it back: whether the starter's pod is replaced by itself within a
  minute, or only once it is deleted; R11 and `docs/RUNTIME.md` say what it showed.
- **I13** D14, before I1, as [worker](worker.md) I11 for the development ones: with `.env.x500`'s keys, `head-bucket`
  answers on `shibui-factory-x500`, and a `put-object` into `shibui-factory-dev` is refused;
  `get-public-access-block`, `get-bucket-encryption` and `get-bucket-lifecycle-configuration` show the bucket's
  settings ([RUNTIME.md](../RUNTIME.md), "The S3 bucket and the workers' identity").

## Stops

- A change to the cluster's configuration: its network plugin, its authorization, its add-ons or their settings (D1).
- Anything that needs a job to reach the cluster: jobs have no kubectl context and no token.
- A contract change.
