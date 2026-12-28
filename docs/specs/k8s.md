# The factory on k8s

- **Milestone:** M5; M7 (the operator in place of the starter); M8 (the worker's probes, the orchestrator's S3); M8b
  (the worker's sidecar and its ServiceAccount, the orchestrator without S3, RBAC required); M9 (the API's
  ServiceAccount and Role, the definitions of `PlaybookRun` and `RunMessage`, the workers' grace period, the value
  `api.runs`; from its cleanup no token and no broker in the orchestrator); M10 (the definition of `Playbook` and the
  operator's rights on it; no playbook mounted from a ConfigMap, D49); M11 (no RabbitMQ in the chart, D50); M12 (the
  definition of `Workspace` and the operator's rights on it; from its cleanup no workspace in the chart's values, D52
  to D54).
- **Status:** its row in [README.md](README.md) ("The specs").
- **Code:** the chart `charts/factory/` and its example values `examples/values.yaml` (D35), the workflows
  `.github/workflows/ci.yml` (the image's push, the chart's publishing and the deploy's trigger, D37),
  `.github/workflows/docs.yml` (the docs site's publishing, D38) and `.github/workflows/cleanup.yml` (the images'
  cleanup, D55), `tests/test_factory_k8s.py` and the chart's test
  values `tests/fixtures/factory/chart-values.yaml`; from M7 the definition of `FactoryJob` in `charts/factory/crds/`,
  from M8b `JobResult`'s, from M9 `PlaybookRun`'s and `RunMessage`'s, from M10 `Playbook`'s, and from M12
  `Workspace`'s, which the operator's build generates ([operator](operator.md) R22).
  The parts other specs hold: the operator's rules ([operator](operator.md)), the API's token
  ([api](api.md) D16, R24) and its clients' ([clients](clients.md) D14, R13; [linear](linear.md) D23, R48), Postgres's
  password ([store](store.md) D9, R23).

## The task

The factory runs on a k8s cluster, and only there: one image, its entrypoints, its environment variables and its
credentials, from the env files on the host, with the deployment's own S3 bucket and AWS identity. It doesn't rely on
the cluster's NetworkPolicies, and runs on a cluster whose network plugin enforces none; until M8b it didn't rely on its
authorization either, and from M8b it needs one that limits each token to its Role (RBAC), since each worker's pod
holds a token in its sidecar (D1, D42). So the factory keeps jobs away from what they mustn't use with credentials, not
with networks: a token for the API, a password for Postgres, and no ServiceAccount token in any of its pods but the
operator's, the API's from M9 and, from M8b, the workers' sidecars'. The [operator](operator.md) starts the workers as
Jobs, one at a time for each `FactoryJob`. The Tailscale Kubernetes operator publishes `/hooks/linear` through Funnel
and puts the API on the tailnet, where `srt` on the host reaches it with the token. Linear's webhook points at the
deployment.

## Decisions

Christian's, Nov 9 2026, final:

- **D1** The factory relies on neither the cluster's NetworkPolicies nor its authorization: it needs no change to the
  cluster's configuration, and also runs on a cluster whose network plugin enforces no NetworkPolicy and whose
  authorization allows everything. Jobs are kept from the factory by tokens, users and passwords, not by networks.
  Installing Helm charts, such as the Tailscale operator, is no such change, and neither is installing the factory's
  own definition, `FactoryJob`, a cluster-wide object (M7, [operator](operator.md) D15). From M8b its authorization
  part is reversed: the factory needs RBAC on ([operator](operator.md) D25).
- **D2** Replaced by D30 (Nov 15 2026).
- **D3** The API is on the tailnet, with a bearer token, which `srt` and the Linear adapter send. The adapter
  answers Linear's webhook, whose deliveries carry Linear's signature, and it also calls the API, as `srt` does, to
  start tasks and pass replies, approvals and stops. A call from inside the cluster proves nothing, since a job's pod
  is inside too (D1).
- **D4** Removed (Dec 2026): a deployment's own.
- **D5** Replaced by [operator](operator.md) D2 (M7, Dec 7 2026): the operator starts the workers, a Job at a time for
  each `FactoryJob`; KEDA stays out.
- **D6** Removed (Dec 2026): a deployment's own.
- **D7** A worker's memory: 1 GiB requested, a 2 GiB limit, so that a repo's parallel test suite has room: a worker
  peaked at 654 MiB (implement with `make check`; fix 541, review 402) and about 1.3 cores, with every target repo's
  pytest in one process (Nov 9 2026).

Proposed with this spec:

- **D8** No ServiceAccount token in any pod of the factory but the operator's, a worker's sidecar's and the API's
  (below; `automountServiceAccountToken: false`, also on the namespace's `default` ServiceAccount and in the workers'
  Job template). On a cluster whose authorization allows everything, a token is the whole cluster, every Secret
  included. The operator's token is its means to start workers ([operator](operator.md) D3), and is root over everything
  it runs on (M7, Christian, Dec 6 2026: it replaces the starter's token, the only one before); from M9 the operator
  also creates the `FactoryJob`s with it ([operator](operator.md) D26). The workers still get none; from M8b each
  worker's pod gets one in its sidecar alone, with `patch` on `jobresults` and nothing else (D42). From M9 the API's pod
  mounts its token, to create runs and messages (D43), and since M9's cleanup the orchestrator's mounts none: it creates
  no `FactoryJob` ([orchestrator](orchestrator.md) D49).
- **D9** The image is CI's build of a master commit, `ghcr.io/christianrichter/shibui-runtime:<commit hash>`,
  deployed by that tag, and CI triggers the deploy of every merge to master (Christian, Nov 10 2026; the deploy of every
  merge kept, Nov 11 2026; the workflow and ghcr.io since Dec 4 2026, D37):
  - the workflow pushes the image only from master: pull requests, forks' included, build it, to show it builds, and
    push nothing, so the registry holds only merged commits, the versions that are deployed, until the cleanup (D55)
    deletes those no one needs;
  - a master run's last step, after the image's push and the chart's publishing, triggers the deployment's deploy
    pipeline (R5), always, a merge that brings a migration included: the services apply it at their start
    ([store](store.md) R4), with no dump taken first. The workflow doesn't wait for the deploy: a deploy that fails, or
    whose pods don't become ready, fails the deploy pipeline alone, which is where it shows (R5, R11). How that pipeline
    deploys, and in which order its runs go, is the deployment's own;
  - a redeploy by hand goes back when it names an earlier commit; never across a migration: a component refuses to
    start when the record holds a migration its code doesn't know ([store](store.md) R3), and no dump was taken before
    it, so past a migration the way is forward, a new merge.

  The control plane restarts on every merge, and running jobs finish on their image (R12). A merge that changes the
  pinned Claude Code version deploys too: a running task whose next job resumes a session the earlier version wrote may
  fail to resume it (DESIGN.md, "Running Claude Code"), which the task shows as a failed job. What a job reaches
  through a branch's workflow: D37 (R17).
- **D10** Replaced by [operator](operator.md) D12 (M7, Dec 7 2026): the workers run the chart's image, which the
  operator gets as a setting, so a deploy still moves the control plane and the workers together.
- **D11** Replaced by [operator](operator.md) R9 (M7, Dec 7 2026): the operator creates each Job for a known
  `FactoryJob`, so the Job and its pod carry the task's and the job's IDs as labels. The record's `worker` is still the
  pod's name ([worker](worker.md) R1: the worker's host name).
- **D12** The names: the Services `postgres`, `api` and `linear`, and from M7 `orchestrator`, the names every URL in the
  environment uses (`postgresql://…@postgres/factory`, `http://api:8000`, `http://orchestrator:8020`).
- **D13** Postgres on a hostpath claim, placed by the value `postgres.nodeSelector`; the chart's defaults name no node.
  On a cluster whose storage is hostpath, a volume can't move, so its node is named rather than left to the first
  scheduling.
- **D14** Removed (Dec 2026): a deployment's own.
- **D15** Removed (Dec 1 2026): a deployment's own.
- **D16** Removed (Dec 2026): a deployment's own.
- **D17** Every pod requests CPU and memory and has a memory limit (R6).
- **D18** The long-running containers `linear` and `orchestrator` of the runtime image, and the workers, run `tini --`
  first (the image's `tini` package): the orchestrator as PID 1 ignored SIGTERM ([orchestrator](orchestrator.md) D19),
  and a `claude` can outlive its parent (DESIGN.md "Running Claude Code").
- **D19** Removed (M11, [contracts](contracts.md) D33): no broker, so no queue UI (D50).
- **D20** Removed (Dec 2026): a deployment's own.
- **D21** Removed (Dec 2026): a deployment's own.
- **D22** Removed (Dec 2026): a deployment's own.
- **D23** The singletons (`orchestrator`, `linear`) are StatefulSets of one replica, not Deployments: a
  Deployment's ReplicaSet starts a replacement as soon as a pod is deleted or evicted, while the old one is still
  stopping, whatever its strategy, and two orchestrators or adapters must never run at once
  ([orchestrator](orchestrator.md) D1, [linear](linear.md) D18). The operator needs none of it: it is a Deployment
  whose second pod is a standby, through leader election ([operator](operator.md) D13). A StatefulSet starts
  the replacement once the old pod is gone. They use `podManagementPolicy: Parallel`: with the default, `OrderedReady`,
  a rollout waits for the old pod to be ready before replacing it, so a deploy that leaves a singleton crashing can't be
  mended by deploying the fix (Kubernetes documents this "forced rollback" for `OrderedReady`); one replica still means
  one pod, by its name. On 1.36 with `Parallel`, k8s replaces a crashing singleton's pod by itself once a deploy mends
  its template, within seconds (O8), so nothing is deleted by hand (R11). The API, of which two for a moment do no harm
  (each write is a create of a resource named by its ID, [api](api.md) D25), stays a Deployment, its strategy D28's.
- **D24** Readiness means the port listens, not `/health`: k8s takes a pod that isn't ready out of its Service, and
  `/health` answers 503 while Postgres is away ([api](api.md) R3, [linear](linear.md) R3), when the adapter still has
  to answer Linear. Postgres is ready when its own check passes, with R3's timings.

Christian's, Nov 10 2026, after the spec checks:

- **D25** Removed (Dec 2026): a deployment's own.
- **D26** Removed (Dec 2026).
- **D27** Replaced by D35 (Nov 30 2026).

Christian's, Nov 13 2026:

- **D28** The API's Deployment rolls out with `RollingUpdate`, `maxSurge: 1` and `maxUnavailable: 0`, its readiness
  D24's (Christian, Nov 13 2026): a deploy, or a `kubectl rollout restart deployment/api`, starts the new pod beside the
  old one and stops the old one once the new one is ready, so neither leaves a time without an API; until then a rollout
  stopped the old pod first, and left a few seconds without one. The API listens only once its start has succeeded
  ([api](api.md) R2), so a new API that fails its start never becomes ready and never replaces a running one: the old
  one keeps serving, and the deploy fails at R11's rollout wait. Two APIs for that moment do no harm (D23). The API
  migrates before it reads its playbooks, so the old API serves on a schema newer than its code
  from a deploy's migrations until it stops: for seconds at a deploy that brings a migration, and until the fix is
  deployed when the new one fails after its migrations. Accepted, as the singletons run old code on a just-migrated
  schema for seconds at such a deploy too ([store](store.md) R4); a migration that drops or renames what the API reads
  is the case to reconsider.

Christian's, Nov 15 2026:

- **D29** The orchestrator, which listened on no port until M7, is ready once `/tmp/ready` exists: it writes that
  empty file once its start has succeeded ([orchestrator](orchestrator.md) R42, its sync call's server included), and
  has an exec readiness probe, `test -f /tmp/ready`, with k8s's default timing, and no liveness or startup probe.
  Until then it had no probe, so a deploy passed while a new orchestrator crash-looped at its start; now its rollout
  wait fails (R11). On k8s a restarted container starts from a fresh writable layer, and the pod mounts nothing at
  `/tmp`, so the file of a previous run is never there. The probe catches a failure during the start, not a crash
  minutes later: the process never removes the file, and that is accepted. The starter had the same probe.

Christian's, Nov 15 2026:

- **D30** Removed (Dec 2026).

Christian's, Nov 15 2026:

- **D31** Removed (Dec 1 2026): a deployment's own.
- **D32** Removed (Nov 27 2026): a deployment's own.

Christian's, Nov 26 and 27 2026:

- **D33** Removed (Dec 2026): a deployment's own.

Christian's, Nov 25 and 28 2026:

- **D34** The image holds no workspace ([worker](worker.md) R23), and a workspace's playbooks are `Playbook` resources
  alone ([playbooks](playbooks.md) D61), which no pod mounts (D49). Why: runtime is to become open source, and a
  deployment's workspace lives in the deployment's own repo. (M12) From M12's cleanup no pod mounts a workspace's file,
  and `/opt/factory/conf/` in a pod holds nothing: a deployment's workspaces are `Workspace` resources
  ([operator](operator.md) R37), and a job carries its workspace's part in its spec ([worker](worker.md) D54).

Christian's, Nov 30 2026:

- **D35** A Helm chart in runtime, `charts/factory/`, replaces D27 as the form a deployment installs:
  `helm upgrade --install -n <namespace>` with a values file, and nothing else. Why: runtime is to become open source,
  and a chart is the form another deployment can install. Third-party parts, such as the Tailscale operator, are
  installed from their own charts.
  - The values, each commented in `charts/factory/values.yaml`, and `examples/values.yaml` a deployment's example: the
    image (`image.repository`, by default the published image `ghcr.io/christianrichter/shibui-runtime`, and
    `image.tag`, by default the chart's `appVersion`, which only the published chart has, D37; both required),
    `awsRegion` (the `AWS_REGION` of `api` and of the workers, default `eu-central-1`), `git.name` and `git.email` (the
    workers' `FACTORY_GIT_NAME` and `FACTORY_GIT_EMAIL`, left out when empty, the worker's defaults then applying,
    [worker](worker.md) D40), the Secrets' names (`secrets`, their keys fixed, R10), the Ingresses (`ingress.hooks`,
    `ingress.api`, R7), `postgres`'s `nodeSelector` (D13), each workload's and the workers' `resources` (R6's by
    default), `orchestrator.linearKeys` (its `FACTORY_LINEAR_KEYS`, left out when empty, and the orchestrator then has
    no keys, [orchestrator](orchestrator.md) D34), `operator.maxRunning` (the operator's `FACTORY_OPERATOR_MAX_RUNNING`,
    default 4, [operator](operator.md) D10), `operator.image.repository` and `operator.image.tag` (the operator's image,
    by default `ghcr.io/christianrichter/shibui-runtime-operator` and `image.tag`'s value, R5), `linear.enabled` (the
    Linear adapter, off by default, D36) and `serviceAccount.annotations` (the annotations of `factory-api` and
    `factory-worker`, none by default, below; until M9's step 3 also `serviceAccount.name`, D43, and until the chart
    0.11.0 a switch, below). What R2 to R6 fix besides is no value. The render fails with a message naming the value
    with `image.repository` set empty, without `image.tag` in a chart without an `appVersion` (a chart rendered from a
    clone: `Chart.yaml` has none), for an enabled Ingress without its `className` or `host`, for an enabled
    `ingress.hooks` without `linear.enabled`, naming both (D36), and for an enabled ServiceAccount (the switch below)
    without its `name` until M9's step 3 (D43).
  - The ServiceAccount of `api` and the workers (Christian, Dec 2 2026; [worker](worker.md) D41): until M9's step 3,
    with a switch on (default off), the chart rendered one ServiceAccount named `serviceAccount.name` (default
    `factory`) in the release's namespace, with `serviceAccount.annotations` and `automountServiceAccountToken: false`,
    and `api`'s pod and, until M8b's step 2, the workers' Job template ran as it (R2, R4); from M9's step 3 `api` runs
    as `factory-api` (D43) and this ServiceAccount is gone. From M8b's step 2 the workers run as `factory-worker`
    (D42). `factory-api` and `factory-worker` carry `serviceAccount.annotations` (default `{}`: IRSA's
    `eks.amazonaws.com/role-arn`, or none for EKS Pod Identity, which associates a role with the ServiceAccount's
    namespace and name) whenever it holds any, so that on EKS the role has to trust both ([RUNTIME.md](../RUNTIME.md));
    the orchestrator's ServiceAccount `factory-orchestrator` (D40) carries no annotations, since the orchestrator uses
    no AWS identity ([orchestrator](orchestrator.md) D44). The chart names no ServiceAccount made outside it. Until the
    chart 0.11.0 the annotations needed the switch, `serviceAccount.enabled`, on; from 0.11.0 it is gone (Christian,
    Dec 18 2026), and a values file that still sets it renders the same as one without it: the chart has no values
    schema, and reads it nowhere. Why: on EKS the workers' AWS role reaches the pods through their ServiceAccount, and
    `factory-env-docker` then holds no AWS key; the switch had no effect of its own (the review of Dec 18 2026).
  - (M12) A deployment's workspaces are `Workspace` resources it applies (D52; [operator](operator.md) R37), which no
    value names and the chart renders none of: the values hold no workspace (D54).
  - A workspace's playbooks aren't values: a deployment applies each as a `Playbook` resource (D47;
    [operator](operator.md) R32), which no value names, and the chart mounts none (D49). The built-in `question`, `job`,
    `software-change` and `small-change` are the chart's own `Playbook`s, which no value names either (D51).
  - A change of what the pods read from the chart restarts them by checksum annotations on the pod templates, so the
    chart's ConfigMaps keep fixed names: the operator carries `checksum/worker-job.yaml`, of the rendered workers'
    template, which it reads once, at its start ([operator](operator.md) R2). The workers need none: every job's pod is
    new. A `Playbook`'s change restarts nothing: the orchestrator takes it at its call ([orchestrator](orchestrator.md)
    D51); nor does a `Workspace`'s, which the orchestrator takes at its call too ([orchestrator](orchestrator.md) D56).
  - Every object keeps the name, R1's labels, the selector (only `app.kubernetes.io/name`) and, for the StatefulSets,
    the `serviceName` and the `volumeClaimTemplates` that a deployment's running objects have: Kubernetes lets neither
    a selector nor a StatefulSet's claim templates change, and the release took those objects over in place (Nov 30
    2026), their volumes kept. Names aren't prefixed with the release's, so one release goes into one namespace. The
    chart's templates set R1's two labels and no other; Helm adds `app.kubernetes.io/managed-by: Helm` and its
    `meta.helm.sh/*` annotations when it installs, never into a selector.
  - The chart holds neither the namespace nor its `default` ServiceAccount: Helm 3 refuses to install an object that
    exists without its release's labels and annotations, k8s makes `default` with every namespace, and `helm
    uninstall` would delete the namespace with Postgres's volume. A release goes into the namespace
    given to the install, which its objects and its RoleBindings' subjects name; the deployment makes the
    namespace and sets its `default` ServiceAccount before the first install (R9), so D8 holds.

Christian's, Dec 2 2026:

- **D36** The Linear adapter is opt-in, as the Ingresses and `orchestrator.linearKeys` are: the value `linear.enabled`,
  `false` by default. With it on, the chart renders the StatefulSet `linear`, its Services `linear` and `linear-pods`
  and, with `ingress.hooks`, the Ingress `factory-hooks`, as before the value existed. With it off, it renders none of
  them and nothing that uses `secrets.envLinear`, so the deployment needs three Secrets, not four (R9). The hooks Ingress
  belongs to the adapter: an enabled `ingress.hooks` with `linear.enabled` off fails the render, with a message naming
  both, and `ingress.hooks` stays where it is in the values. `orchestrator.linearKeys` doesn't depend on it. Why: a
  deployment that starts its tasks only from `srt` or the API needs no Linear app, and its first install
  doesn't fail when an adapter without Linear's settings starts.

Christian's, Dec 4 2026:

- **D37** runtime's CI is the GitHub Actions workflow `.github/workflows/ci.yml` of
  `github.com/christianrichter/shibui-runtime`, and it publishes the image and the chart to ghcr.io. Why: runtime moves
  to that public repo, and another deployment installs what it publishes.
  - The image is `ghcr.io/christianrichter/shibui-runtime:<commit hash>`, the Makefile's `COMMIT_HASH` (R5), pushed
    from master only; no `latest` and no release tags, but for a tag added by hand that keeps an image from the
    cleanup (D55).
  - A push to master and every pull request, forks' included, run the job `test`, `make check` on `ubuntu-24.04` with
    a `postgres:16` service and its CI-only login ([store](store.md) I2), helm and uv installed from their release
    tarballs at the Dockerfile's versions, each checked against its SHA-256; then the job `build`, `make build`, without
    `network=host`, with D56's cache. A push to another branch, or a tag, runs nothing: a branch is checked through its
    pull request (Christian, Dec 4 2026). Only a `push` to `refs/heads/master` in the repository
    `christianrichter/shibui-runtime`, after both succeeded, pushes the image, then publishes the chart, then triggers
    the deploy; a pull request's run, a fork's included, only checks and builds.
  - The chart is an OCI chart, `oci://ghcr.io/christianrichter/charts/shibui-runtime`, under `charts/` so that it
    doesn't share the image's name, and each version is published once: the workflow asks the registry whether
    `Chart.yaml`'s `version` exists. Only a clear "not found" counts as absent: the chart is then packaged with the
    commit's `COMMIT_HASH` as its `appVersion` and pushed. An existing version pushes nothing, and any other failure of
    the check fails the run, so a published version is never overwritten. Raising `version` in `Chart.yaml` by hand
    publishes the next one. No `concurrency` group: two master runs that both find a raised version absent both push
    it, accepted as rare. The published chart runs its own image by default (D35).
  - The deploy's trigger is a master run's last step: a `POST` to the pipeline trigger URL in the repository secret
    `DEPLOY_TRIGGER_URL`, with the form fields `token`, the secret `DEPLOY_TRIGGER_TOKEN`, and `ref=master`. It is
    skipped when either secret is unset or empty, so the workflow names no deployment and a fork's run doesn't fail. A
    failed post fails the run; the workflow doesn't wait for the deploy (D9).
  - The token is the workflow's own `GITHUB_TOKEN`, `contents: read`, and `packages: write` only for the job that
    pushes; `docker login` and `helm registry login` take it on stdin. The only action is `actions/checkout`, pinned by
    its commit SHA, with its default shallow clone; the only secrets are the trigger's two.
  - Accepted: a branch pushed to the repository, a job's included (R17), can change the workflow on that branch, and
    its run can then push packages with the workflow's token and read the trigger's secrets, as the open registry on
    the LAN let a job push a tag before. No GitHub environment guards the secrets.
  - (M7, Christian, Dec 6 and 7 2026) The operator's checks are the job `operator`, on `ubuntu-24.04`, beside `test`:
    a JDK 25 installed from its release tarball, checked against its SHA-256, as helm and uv are, then
    `make operator-check` ([operator](operator.md) R21, R22, D19), not part of `make check`
    ([operator](operator.md) D16). `build` needs it too, builds the operator's image from `operator/Dockerfile` with
    `make operator-build` beside `make build`, and on master pushes it with `make operator-upload`, after the runtime
    image and before the chart, as `ghcr.io/christianrichter/shibui-runtime-operator:<commit hash>`, under the same
    tag.
  - (Christian, Dec 14 2026) Each of the two pushes, `make upload` and then `make operator-upload`, is tried up to
    three times on its own, with a pause of 10 seconds after its first failed try and of 30 seconds after its second;
    each failed try writes a warning annotation naming its target and the try, and a third failed try fails the run,
    so nothing after it runs. Why: ghcr.io ended the operator's push with `unknown blob` on Dec 9 and Dec 14 2026, which
    failed the run, and the chart and the deploy waited for a person's re-run.
  - (Christian, Dec 20 2026) A failed push of the chart is tried again, up to three times in all, with a pause of 10
    seconds after the first failed try and of 30 seconds after the second, as the images' pushes are; each failed try
    writes a warning annotation naming the chart and the try, and a third failed try fails the run. Every try first
    asks the registry whether the version is there, so a push that reached the registry although helm reported an
    error ends the step as published, and a published version is still never overwritten. Any answer but "published"
    or a clear "not found" fails the run at once: only a failed push is tried again. Why: on Dec 20 2026 ghcr.io
    refused the chart 0.12.0 with `failed to perform "Tag" on destination: … not found`, after both images had been
    pushed, and the deploy was skipped until a person ran the job again.

Christian's, Dec 5 2026:

- **D38** runtime's docs site (`zensical.toml`, `make docs`) is public at `https://shibui-runtime.crichter.io/`, a
  custom domain on the GitHub Pages site of `christianrichter/shibui-runtime`, published by its own workflow,
  `.github/workflows/docs.yml`, not by `ci.yml`. Why: runtime is public, so its docs are too, and a failed site build
  must never hold up `ci.yml`'s image, chart or deploy.
  - The custom domain comes from the repository's Pages settings, made by hand with its DNS record
    ([RUNTIME.md](../RUNTIME.md), "CI and releases"), so the repo has no `CNAME` file.
  - Only a `push` to `master` runs it, with no pull request, manual trigger, tag or `paths` filter: pull requests and
    other branches don't build the site.
  - Its job `build`, on `ubuntu-24.04`, checks out with `ci.yml`'s `actions/checkout`, its SHA and version comment and
    its default shallow clone; installs uv as `ci.yml`'s job `test` does, from its release tarball checked against its
    SHA-256, with `ci.yml`'s `UV_VERSION` and `UV_SHA256`, moved together; runs `make docs`, with Zensical pinned in
    `pyproject.toml`'s `docs` group; and uploads `site/` with `actions/upload-pages-artifact`. Its job `publish`, after
    `build`, on `ubuntu-24.04` in the environment `github-pages`, deploys it with `actions/deploy-pages`, only in the
    repository `christianrichter/shibui-runtime`: a fork's master push only builds the site.
  - The workflow's `permissions` are `contents: read`, and only `publish` has its own, exactly `pages: write` and
    `id-token: write`. Its only actions are `actions/checkout` and GitHub's two Pages actions, each pinned by the full
    commit SHA of a release tag, with that version in a comment. It uses no secret and names no URL but uv's release's.
  - One `concurrency` group, with `cancel-in-progress: false`: two runs never publish at once, a started run is never
    cancelled, and GitHub keeps only the newest waiting run.

Christian's, Dec 7 2026, with M7's spec:

- **D39** Removed (M7's cleanup): the chart renders no starter and has no value `orchestrator.jobDelivery`.
- **D40** The operator's objects (Christian, Dec 6 and 7 2026; [operator](operator.md) D13, D15,
  [orchestrator](orchestrator.md) D36, D39):
  - the definition of `FactoryJob` in the chart's `crds/`, which Helm installs with a release's first install and
    never upgrades: the chart's definitions are applied before each upgrade, as R11 has it ([RUNTIME.md](../RUNTIME.md),
    "The chart's definitions"). A release installed before M7 gets even the first definition that way, before the
    deploy that brings the operator; from M8b the definition of `JobResult` in `crds/` too, applied the same way before
    M8b's step 1 ([contracts](contracts.md) D24), from M9 those of `PlaybookRun` and `RunMessage` before M9's step 1
    (D45), from M10 `Playbook`'s before M10's step 1 (D48), and from M12 `Workspace`'s before M12's step 1 (D53);
  - the Deployment `operator`, one replica, its ServiceAccount `factory-operator` and its Role (R2), the worker's Job
    template mounted (R4);
  - the orchestrator's ServiceAccount `factory-orchestrator`, with no Role since M9's cleanup (R2), and the Service
    `orchestrator` for the sync call (R3), from M9 the run call's too ([orchestrator](orchestrator.md) R47), from M10
    the playbook call's ([orchestrator](orchestrator.md) R57), and from M12 the workspace call's
    ([orchestrator](orchestrator.md) R64);
  - the sync call's token, `FACTORY_OPERATOR_TOKEN`, a fourth key of `factory-env` (R9), which the operator and the
    orchestrator take by key and no worker gets. Why `factory-env`: it is the Secret of `docker/.env`, which no worker
    mounts, and a deployment makes it already. The operator requires it ([operator](operator.md) R1), so the key is in
    the Secret before the deploy that brings the operator, as the definition is.
- **D41** (M8) The worker's container has two exec probes (Christian, Dec 8 2026; [worker](worker.md) D46): a liveness
  probe that fails once the alive file is 300 seconds old, 5 × the worker's 60-second interval ([worker](worker.md) R37)
  as the lease was, and then writes the marker `{"reason":"Hung"}` to the termination file ([operator](operator.md)
  D21), every 30 seconds with `failureThreshold: 1`, so that the tolerance lies in the file's age and a worker that
  recovers before it leaves no marker; and a readiness probe on the ready file every 5 seconds, for the start report
  ([operator](operator.md) D22). Why: k8s kills a hung worker's container and, with `restartPolicy: Never`, doesn't
  restart it, and without the marker the pod's status doesn't say it was the probe ([operator](operator.md),
  "Kubernetes, JOSDK and fabric8 as found").
  - The probe counts a missing alive file as fresh (Christian, Dec 18 2026); until then it counted it as infinitely
    old. Why: a job that empties `/tmp` got its worker killed at the probe's next look. Accepted: a worker that hangs
    after its alive file was deleted is ended only by its Job's deadline ([operator](operator.md) D9).
- **D42** (M8b) Each worker's pod has the result sidecar ([worker](worker.md) D49), a native sidecar (an init
  container with `restartPolicy: Always`) of the workers' image, which alone mounts the pod's ServiceAccount token,
  through a projected volume of the token, the cluster's CA and the namespace; the pod keeps
  `automountServiceAccountToken: false`. The workers run as one ServiceAccount the chart makes, `factory-worker`, whose
  Role allows `patch` on `jobresults` and nothing else, not one per job (Christian, Dec 10 2026). It reverses, for the
  sidecar, D8's "The workers still get none" (Dec 6 2026). Why: the result reaches the operator without S3
  ([operator](operator.md) D24); the token stays out of job code's reach in a container of its own, as another user,
  without a shared process namespace (from a worker's container on a deployment's microk8s 1.36.2, also as root
  through its `sudo`, no file, mount or process of it was found, Dec 10 2026); a job could change another job's
  `JobResult` only through its own sidecar, which takes the name from its pod, and the orchestrator's hash check would
  then fail that job without a forged result ([orchestrator](orchestrator.md) R46); and a Role per job would cost
  three objects per job and the operator's right to make Roles, while Kubernetes lets an identity make a Role only for
  rights it holds, so the operator would hold `patch` on every `JobResult` anyway.

Christian's, Dec 9 and 10 2026, with M9's spec:

- **D43** (M9) The API runs as a ServiceAccount of its own, `factory-api`, which the chart makes from M9's step 3
  ([contracts](contracts.md) D28), with a Role bound to it for `playbookruns` (create, get) and `runmessages` (create,
  get) alone; its pod mounts its token, as the operator's does (R2). It carries `serviceAccount.annotations` whenever
  it holds any (D35), as `factory-worker` does (D42), so that on EKS the AWS role trusts it for the API's S3
  ([api](api.md) D21, [inputs](inputs.md) D3); D35's shared ServiceAccount, which only `api` ran as since M8b's step 2,
  goes, and so does the value `serviceAccount.name` (Christian, Dec 9 2026, the ServiceAccount; Dec 10 2026, its
  Role). Why: the API creates a task's run and its messages ([api](api.md) D24, D29); a ServiceAccount of its own, so
  that the one the workers shared never carries the API's rights; the least its writes need, no `watch`, since its
  status stream reads the record ([api](api.md) D27), and no `patch`, since a cancel is a message
  ([operator](operator.md) D29).
- **D44** (M9) The worker's Job template sets `terminationGracePeriodSeconds: 60`; every other pod keeps R2's 10
  (Christian, Dec 10 2026). Why: a cancel deletes the worker's `FactoryJob` ([operator](operator.md) R30), and the
  worker then stops its run and uploads its session and artifacts ([worker](worker.md) D50, R41), each upload tried
  three times ([worker](worker.md) R20), which a large session doesn't do in 10 seconds; the same holds at a deadline
  or a drain. It replaces R2's 10 seconds for the workers. Accepted: the stop is [worker](worker.md) R18's, SIGINT,
  then SIGTERM after `FACTORY_STOP_GRACE_S` (30 seconds by default) and SIGKILL after as long again, so a Claude Code
  that ignores SIGINT uses the whole 60 seconds, and the kubelet's SIGKILL cuts the uploads; Claude Code ended its
  turn within a second of SIGINT ([worker](worker.md) O5).
- **D45** (M9) The definitions of `PlaybookRun` and `RunMessage` ([operator](operator.md) D27, R23, R24) are in the
  chart's `crds/` beside `FactoryJob`'s and `JobResult`'s, generated by the operator's build, and applied with the
  chart's other definitions before each upgrade (R11), so before M9's step 1 ([contracts](contracts.md) D28), as D40
  has it (Christian, Dec 10 2026). Why: Helm never upgrades `crds/` ([operator](operator.md) D15), and the operator of
  step 1 watches both kinds.
- **D46** Removed (M9's cleanup, [contracts](contracts.md) D29): the chart has no `api.runs`, and the API no
  `FACTORY_API_RUNS`; values that still set it render the same, since the chart has no values schema.

Christian's, Dec 15 2026, with M10's spec:

- **D47** (M10) Who may create or change a `Playbook` ([operator](operator.md) R32) programs the factory's jobs: their
  prompts, their tools and, through `tools.credentials`, whether they get the forge tokens ([playbooks](playbooks.md)
  R3; [worker](worker.md) R32), as who may edit the chart's values does (Christian, Dec 15 2026). The chart grants
  `playbooks` to no Role but the operator's (R2): the API's (D43) and the workers' (D42) get nothing of them, and a
  person applies a `Playbook` with the rights on the release's namespace that the deployment gives, which
  [RUNTIME.md](../RUNTIME.md) says. Why: a playbook's prompts and tools are what its jobs run with, so the right to
  apply one is as wide as the right to change the release.
- **D48** (M10) The definition of `Playbook` ([operator](operator.md) D32, R32) is in the chart's `crds/` beside the
  others, generated by the operator's build, and applied with the chart's other definitions before each upgrade (R11),
  so before M10's step 1 ([contracts](contracts.md) D31), as D40 and D45 have it (Christian, Dec 15 2026). Why: Helm
  never upgrades `crds/` ([operator](operator.md) D15), and the operator of step 1 watches the kind.
- **D49** (M10) The chart has no values `workspace.playbooks` and `workspace.playbooksChecksum`, and `api` and
  `orchestrator` mount no playbook's ConfigMap and carry no annotation `checksum/playbooks` ([contracts](contracts.md)
  D32; D35, R3); a values file that still sets either renders as one without it, as one that still sets `api.runs` does
  (D46), since the chart has no values schema (Christian, Dec 15 2026). The playbooks' ConfigMaps, `factory-playbook-*`,
  that a deployment made for an earlier chart aren't the release's, so Helm leaves them, and the deployment deletes them
  by hand once this chart is deployed ([RUNTIME.md](../RUNTIME.md) at commit `79c032b`). Why: a workspace's playbooks
  are `Playbook`s, which the orchestrator records and the API reads from the record ([orchestrator](orchestrator.md)
  D51, [api](api.md) D31), so a change needs no restart; and a deploy that still passes the checksum keeps working until
  the deployment changes it.

Christian's, Dec 17 2026, with M11's spec:

- **D50** (M11) The chart has no RabbitMQ ([contracts](contracts.md) D33, D34): no StatefulSet `rabbitmq`, no
  Services `rabbitmq` and `rabbitmq-pods`, no value `rabbitmq`, no broker variable in `api` (`AMQP_URL`,
  `RABBITMQ_MANAGEMENT_URL`, `FACTORY_WORKER_AMQP_URL`, `FACTORY_RABBITMQ_PASSWORD`) and no `AMQP_URL` in the workers'
  Job template (R4). A values file that still sets `rabbitmq` renders as one without it, as one that still sets
  `api.runs` does (D46), since nothing reads it and the chart has no values schema (Christian, Dec 17 2026). An
  upgraded deployment keeps two things of the broker: the claim `data-rabbitmq-0`, which Kubernetes leaves when Helm
  deletes the StatefulSet whose claim template made it, and `factory-env`'s key `FACTORY_RABBITMQ_PASSWORD` (R9), which
  the chart no longer names; the deployment deletes the claim and removes the key, and its line in `docker/.env`, after
  the cleanup's deploy ([RUNTIME.md](../RUNTIME.md) at commit `79c032b`). Why: the workers' live output is their log
  lines ([worker](worker.md) D52) and the API streams the record's status alone ([api](api.md) D33), so nothing uses
  the broker; and a deploy whose values still set `rabbitmq` keeps working until the deployment changes them. It
  replaces D19.

Christian's, Dec 17 and 18 2026:

- **D51** The chart installs the built-in playbooks `question`, `job`, `software-change` and `small-change` as
  `Playbook`s ([operator](operator.md) R32) in the release's namespace, each with its folder's files unchanged;
  `test-flow` and `test-guards`, the tests' and the integration checks', are neither rendered nor packaged (Christian,
  Dec 17 and 18 2026; `small-change` Dec 19 2026, below). Why: a workspace's playbook shows in `kubectl get pb` with
  its version and `Ready`, while the built-in ones came only inside the image and showed nowhere; with them, every
  playbook a deployment uses shows there.
  - How the chart gets the files: runtime's `playbooks/` stays where it is and stays the only copy in the repo. The
    chart holds a committed relative symlink, `charts/factory/playbooks` → `../../playbooks`, and
    `charts/factory/.helmignore` lists `playbooks/test-flow/` and `playbooks/test-guards/`. The template
    `templates/playbooks.yaml` goes over `.Files.Glob "playbooks/*/playbook.md"` and renders one `Playbook` per folder:
    named after the folder, in the release's namespace, with R1's labels and `factory`, and its `spec.files` each file
    at the folder's top level by name, its text written with `toJson`; a file whose name starts with a dot is left out,
    as `srt playbook render` leaves it out ([playbooks](playbooks.md) D60). Helm doesn't evaluate the text it reads
    through `.Files`, so the playbooks' Jinja braces are safe, and `helm package` writes the files themselves into the
    chart. The session that wrote the task tried it on Dec 18 2026 with helm 3.22.2: `helm template` rendered the three
    with the files `srt playbook render` gives, the packaged chart rendered the same, and `helm lint` passed. Helm
    prints one line on stderr about the link, which is expected and no error. Why: one copy, so the chart's and the
    image's can't differ.
  - The render fails when the glob finds no `playbook.md`, with a message saying that no built-in playbook was found
    under `playbooks/` and that an upgrade would delete them all: a missing link, an empty folder, a clone made without
    symlinks. The template doesn't name them; the test that pins exactly `job`, `question`, `small-change` and
    `software-change` catches a folder added to or dropped from `playbooks/` (A9).
  - A deployment doesn't change a built-in playbook: it copies it under a new name ([orchestrator](orchestrator.md)
    D55). So no value leaves one out or changes it, and nothing in `values.yaml` changes.
  - The `Playbook`s carry no annotation from the template, and so no `helm.sh/resource-policy: keep`: with it, Helm
    would leave the old files in place at an upgrade.
  - A deployment that has a `Playbook` of its own with a built-in one's name deletes it before the upgrade: otherwise
    Helm refuses the upgrade, before it changes anything, since the release didn't make that object (R11,
    [RUNTIME.md](../RUNTIME.md)).
  - An uninstall deletes the `Playbook`s while the operator still runs, then the release: without an operator nothing
    removes their finalizer ([operator](operator.md) R36). Whoever deletes the whole namespace deletes its
    `PlaybookRun`s and `FactoryJob`s first too, since they carry finalizers as well ([RUNTIME.md](../RUNTIME.md)).
  - The chart's version becomes 0.9.0. A playbook changed later reaches a deployment that installs the chart from a
    checkout with its next deploy, and one that installs the published chart with the next raised chart version (D37);
    no check in CI asks for a raised version.
  - It is the second of three releases: the first let the record's version of a built-in's name win over the image's
    copy ([orchestrator](orchestrator.md) D55); the third removes the image's copies. Until then the image kept them as
    the fallback, so this release could be taken back: Helm deletes the three `Playbook`s, and the orchestrator uses
    the image's copies again.
  - The third release, the chart 0.10.0, so that the published chart brings its image (Christian, Dec 18 2026): the
    image holds no playbooks, and the three `Playbook`s are the only copy of the built-in playbooks a deployment has
    ([orchestrator](orchestrator.md) D55, [api](api.md) D36). Taking it back goes to 0.9.0, whose image has the copies
    again. A deployment goes through the chart 0.9.0 first, and upgrades to 0.10.0 only once its three `Playbook`s are
    `Ready` ([RUNTIME.md](../RUNTIME.md) at commit `79c032b`): one that skips 0.9.0 has none of them recorded, so its
    running tasks ask at their next decision, and the API refuses new tasks, until the operator has delivered them,
    usually within seconds.
  - The chart 0.12.0 installs `small-change` too, so that the published chart has it ([playbooks](playbooks.md) D63;
    Christian, Dec 19 2026): its folder in `playbooks/` renders through the same link and glob, and the template
    doesn't change.

Christian's, Dec 20 2026, with M12's spec:

- **D52** (M12) Who may create or change a `Workspace` ([operator](operator.md) R37) chooses which repos the factory's
  jobs clone and, with the forge tokens, push to, the rules every job of the workspace follows, and the MCP servers its
  jobs call, with the variables of `factory-env-docker` that their entries name ([worker](worker.md) D31), as who may
  change the release does (Christian, Dec 20 2026). The chart grants `workspaces` (get, list, watch, update, patch: its
  finalizer, [operator](operator.md) R38, R41) and `workspaces/status` (update, patch) to the operator's Role alone
  (R2): the API's (D43) and the workers' (D42) get nothing of them, the orchestrator's ServiceAccount has no Role
  (D40), and a person applies a `Workspace` with the rights on the release's namespace that the deployment gives, which
  [RUNTIME.md](../RUNTIME.md) says. Why: a workspace decides where the factory's tokens are used and what every job of
  it is told, so the right to apply one is as wide as the right to change the release; the API checks a task's repo
  against the record, not the resources ([api](api.md) D37).
- **D53** (M12) The definition of `Workspace` ([operator](operator.md) D37, R37) is in the chart's `crds/` beside the
  others, generated by the operator's build, and applied with the chart's other definitions before each upgrade (R11),
  so before M12's step 1 ([contracts](contracts.md) D36), as D40, D45 and D48 have it (Christian, Dec 20 2026). Why:
  Helm never upgrades `crds/` ([operator](operator.md) D15), and the operator of step 1 watches the kind.
- **D54** (M12) At M12's cleanup ([contracts](contracts.md) D37) the chart has no value `workspace`, no ConfigMap
  `factory-conf`, no mount of a workspace's file in `api`, `orchestrator`, `linear` or the workers' Job template (D34;
  R3, R4) and no annotation `checksum/repos.toml` (D35); its render no longer fails without `workspace.repos`; a values
  file that still sets `workspace` renders as one without it, as one that still sets `api.runs` or `rabbitmq` does
  (D46, D50), since the chart has no values schema; `checksum/worker-job.yaml` stays, since the operator still reads the
  workers' template at its start (D35). The chart's version becomes 0.14.0 with M12's step 3, the first release in
  which the orchestrator, the API and the Linear adapter all take a `Workspace` while the values' workspace still
  serves every repo no `Workspace` has, and 0.15.0 with the cleanup; a deployment that installs the published chart
  applies its `Workspace`s on 0.14.0 and upgrades to 0.15.0 once each is `Ready` ([RUNTIME.md](../RUNTIME.md) at commit
  `93ae709`), as it went through 0.9.0 before 0.10.0 (D51). After the cleanup's deploy the deployment removes
  `workspace` from its values, which the chart ignores meanwhile (Christian, Dec 20 2026). Why: from the switch every
  repo is a target of a `Workspace`, which the orchestrator records and uses without a restart
  ([orchestrator](orchestrator.md) D56), and a job carries its workspace's part in its spec ([worker](worker.md) D54),
  so the mounted files would be a second home for it; a deploy whose values still set `workspace` keeps working until
  the deployment changes them; and a deployment that skipped 0.14.0 would start 0.15.0's images with no `Workspace`
  recorded, so its new tasks would be refused and its running ones would ask at their next decision
  ([orchestrator](orchestrator.md) R70) until it applied them.

Christian's, Dec 21 2026:

- **D55** The versions of the two images, `ghcr.io/christianrichter/shibui-runtime` and
  `ghcr.io/christianrichter/shibui-runtime-operator`, that no one needs any more are deleted by a workflow of its own,
  `.github/workflows/cleanup.yml`, not by `ci.yml`, so that a failed cleanup never holds up CI. Why: nothing deleted
  one, and on Dec 21 2026 the registry held 82 runtime images of about 750 MB each (61 GB of distinct layers) and 71
  operator images, from 18 days of pushes.
  - It runs on the schedule `0 4 * * 1` (Mondays, 04:00 UTC) and by hand (`workflow_dispatch`), its one job only in the
    repository `christianrichter/shibui-runtime` (`if: github.repository == …`), so a fork's run skips it. A run by
    hand is a dry run unless its boolean input `dry_run`, by default true, is false: it lists what it would delete and
    deletes nothing. A run deletes only when it is a `schedule` run, which has no input, or a `workflow_dispatch` run
    with `dry_run` false.
  - Which commits are kept is decided once for both images. A commit is kept when it is one of the 20 newest, by its
    runtime version's `created_at`, a tie going to the higher version id; when it is the `appVersion` of one of the 5
    highest versions of the chart in semantic-version order (0.12.1 above 0.12.0, 0.10.0 above 0.9.0), which runs that
    commit's images by default (D35, D37); or when its version in either image also carries a tag that isn't a commit
    tag, such as one added by hand to keep the image a deployment is pinned to. A commit tag is R5's `COMMIT_HASH`, 8
    or more lowercase hex digits (`^[0-9a-f]{8,}$`).
  - In each of the two images a version is kept when any of its tags is a kept commit or isn't a commit tag; every
    other version, an untagged one included, is deleted, with all its tags. A kept commit with no version in one image
    is no failure: the chart 0.1.0's `0bf7d628` has no operator image. A commit with an operator image but no runtime
    image is kept only by the chart or by a tag added by hand.
  - The chart is only read: its versions are the tags of its package's versions, an untagged one ignored. The
    `appVersion` of each of the 5 highest is read from the registry with `curl`, with an anonymous pull token for
    `repository:christianrichter/charts/shibui-runtime:pull` from ghcr.io's token endpoint: the version's manifest,
    then its config blob, which holds `appVersion`. The workflow installs nothing and deletes from no package but the
    two images.
  - It fails closed: every read is made before the first delete, and a version list that can't be read, an empty one of
    the runtime image or of the chart, or an `appVersion` of the 5 that can't be read, is empty or isn't a commit tag
    fails the run with nothing deleted. A delete GitHub refuses (its rule against deleting a public version with more
    than 5,000 downloads, missing rights, any other answer) doesn't stop the run: it tries the rest, then fails,
    listing each refused version with GitHub's answer.
  - It calls GitHub's REST API with `gh` and the workflow's own token: `GET
    /users/christianrichter/packages/container/{package}/versions`, every page (`--paginate`, `per_page=100`), for
    `shibui-runtime`, `shibui-runtime-operator` and `charts%2Fshibui-runtime`, a version's tags its
    `metadata.container.tags`, and `DELETE …/versions/{id}` for the two images. The workflow's `permissions` are
    `contents: read`, and its job's exactly `packages: write`, a dry run's too. It has no checkout, no action and no
    secret, and names no deployment; its only expressions are the job's `if:` and the step's `env:` (the token, the
    event's name, `inputs.dry_run`). GitHub's docs (Dec 21 2026) say a workflow's `GITHUB_TOKEN` can delete a version
    through the REST API when it has admin permission to the package, which the repository whose workflow published
    it has by default; they don't say whether that token is "the authenticated user" of the `/user/…` paths, so the
    paths name the user.
  - The log names, for each image, every version the run deletes, or would delete, with its tags, and the counts of the
    versions kept and deleted; a dry run says it is one.
- **D56** CI's build of the runtime image reads an inline cache, which the master push that pushes the image writes into
  it. Why: CI builds on a fresh runner without a cache, and a step run again never gives the same bytes, if only because
  of the files' times, so every master push pushed about 760 MB of new layers; with the cache, a change to `src/` or
  `README.md` rebuilds and pushes only the steps from the package's copy on, about 26 MB.
  - The cache is inline, in each runtime image a master push pushes, and a build reads it from the runtime image of the
    previous master commit: on a master push, the commit master was at before the push; on a pull request, its base
    commit. No separate cache image and no new package.
  - A pull request's build reads the cache and writes nothing; a pull request still pushes nothing (D37).
  - A missing or unreadable cache image means a full build, never a failed one: the first master push with the cache,
    a commit whose run pushed no image, an image deleted from the registry.
  - The cached steps rerun only when the cache misses: when `ubuntu:24.04`'s digest changes, when a step or an earlier
    step changes, or when there's no cache image. No timed refresh. Accepted: between two updates of the base image,
    the image picks up no Ubuntu package updates.
  - The `Dockerfile`'s steps stay as they are, the package and its dependencies one step, so a change to `src/` or
    `README.md` still rebuilds and pushes that step. Only the runtime image: the operator's build is unchanged, since
    its image already shares its layers.
  - A host's `make build` without arguments builds as before, without a cache, and `network=host` keeps working.
  - No new action: `ci.yml` keeps `actions/checkout` as its only action, the build uses the runner's own Docker and
    buildx, and the pushed images keep their names and tags (D9, D37).
  - The step "Build the image" reads the previous master commit from the event's payload, `$GITHUB_EVENT_PATH`, with
    `jq`: `before` on a `push`, `pull_request.base.sha` on a `pull_request`. The cache image is
    `ghcr.io/christianrichter/shibui-runtime:<the commit's first 8 hex digits>`, R5's tag from the default shallow
    clone; a payload without a commit passes none, and an image pushed under a longer tag (R5) misses. The read needs no
    login, since the images are public, so a fork's pull request reads the cache too; the workflow gains no expression,
    secret, URL or action.
  - The build writes the cache with the build argument `BUILDKIT_INLINE_CACHE=1`, which Docker's docs give as
    equivalent to `--cache-to type=inline`: no pull request writes, so no run before a master push shows that the
    runner's Docker accepts a write, and every builder accepts a build argument; at worst the pushed image holds no
    cache and the next build is a full one.
  - It writes exactly when the run pushes the images, D37's push to `refs/heads/master` in
    `christianrichter/shibui-runtime`; every other run, a fork's master push included, only reads.
  - The Makefile's `build` takes `cache_from=<image>`, which adds `--cache-from` with that image, read only, and
    `inline_cache=1`, which adds `--build-arg BUILDKIT_INLINE_CACHE=1`, both empty by default, so its command without
    them is unchanged; they are CI's. `make upload` is unchanged: the cache is in the image's config, which `docker tag`
    and `docker push` keep, and the layers taken from the cache came from the registry, so the push skips them.
  - No `--pull`: from the `FROM` step on, BuildKit's cache keys hold the digest of `ubuntu:24.04` that the build
    resolved, so a cache image built on another digest misses from the first step.

## Requirements

### The manifests

- **R1** The factory's manifests are the chart `charts/factory/`'s (D35), which holds no Secret (R9). Every object, pod
  template and claim template the chart renders carries the label `app.kubernetes.io/part-of: factory` and the label
  `app.kubernetes.io/name`, and no other: on the objects of a workload (R3) and on what only it uses (its Services,
  ConfigMap, ServiceAccount, Role and binding, and the Ingress whose backend it is), the workload's name
  (`factory-worker` for R4's Jobs, `api` for `factory-api`); on the built-in playbooks' `Playbook`s (D51) and, until
  M9's step 3, on the ServiceAccount of `api` and, until M8b's step 2, the workers (D35), which they share, `factory`.
  The release's namespace and its `default` ServiceAccount aren't the chart's: the deployment makes them (R9), and they
  are asked no labels. A `Playbook` or, from M12, a `Workspace` a deployment applies (D47, D52) is asked no labels, and
  neither is the definition in `crds/`, which Helm installs as the operator's build wrote it ([operator](operator.md)
  R22).
- **R2** Every pod of the factory sets `automountServiceAccountToken: false` (but the operator's and, from M9's step 3,
  the API's, which mount their tokens, D8, D43; from M8b a worker's sidecar mounts its pod's through a projected
  volume, D42), `enableServiceLinks: false`, the seccomp profile `RuntimeDefault`
  (a pod runs without one unless it asks, and the kubelets don't set one by default) and
  `terminationGracePeriodSeconds: 10` (which [api](api.md) R20 is timed against; k8s's default is 30), but the workers'
  Job template, from M9 60 (D44). The namespace's `default` ServiceAccount sets `automountServiceAccountToken: false`
  too. With D35's switch on, until M9's step 3, `api`'s pod and, until M8b's step 2, the workers' Job
  template ran as D35's ServiceAccount, still with `automountServiceAccountToken: false`, which the ServiceAccount sets
  too; no other pod names it. The operator's pod runs as the ServiceAccount `factory-operator`, with a Role in the
  release's namespace bound to it: `factoryjobs` and `factoryjobs/status` (get, list, watch, create, update, patch,
  delete), `jobs` and `configmaps` (get, list, watch, create, delete), from M8b `jobresults` (create, get), from M9
  `playbookruns` (get, list, watch, update, patch: its finalizer, [operator](operator.md) R26, R31, and from M12 its
  label `shibui-runtime.crichter.io/workspace`, [operator](operator.md) R42; and delete: a run 7
  days after its end, [operator](operator.md) D36, in a rule of its own, without `playbooks`), `runmessages` (get,
  list, watch, patch: the label and the owner reference of one made without them, [operator](operator.md) R25; and
  delete, which the admission plugin `OwnerReferencesPermissionEnforcement`, where a cluster has it on, asks of whoever
  changes an object's owner references, as far as I know its docs; the operator deletes no message),
  `playbookruns/status` and `runmessages/status` (update, patch), from M10 `playbooks` (get, list, watch, update,
  patch: its finalizer, [operator](operator.md) R33, R36) and `playbooks/status` (update, patch), which no other Role
  of the chart names (D47), from M12 `workspaces` (get, list, watch, update, patch: its finalizer,
  [operator](operator.md) R38, R41) and `workspaces/status` (update, patch), which no other Role of the chart names
  either (D52), no `playbookruns/finalizers` (the owner references it sets carry no `blockOwnerDeletion`,
  [operator](operator.md) R28, which the cluster checks only on such a reference, as far as I know Kubernetes' docs),
  `pods` (get, list, watch), `leases` (get, create, update, patch: fabric8's leader
  election renews and takes the Lease with PATCH) and
  `events`, in the core group and in `events.k8s.io` (create, patch). The orchestrator's pod runs as the ServiceAccount
  `factory-orchestrator`, mounts no token, and the chart gives its ServiceAccount no Role
  ([orchestrator](orchestrator.md) D49). From M9's step 3 the API's pod runs as the ServiceAccount `factory-api`, with a
  Role for `playbookruns` (create, get) and `runmessages` (create, get) alone (D43). From M8b's step 2 the chart makes
  the ServiceAccount `factory-worker`, with `automountServiceAccountToken: false` and `serviceAccount.annotations`
  whenever it holds any (D35), and a Role bound to it for `jobresults` (patch) alone (D42). On a cluster with
  RBAC off they bind nothing, and they say what each needs; from M8b the operator refuses to start there
  ([operator](operator.md) R2a). `enableServiceLinks: false` keeps k8s from adding a variable per Service
  (`POSTGRES_PORT=tcp://…`, `API_PORT=…`) to every container, which an image could read as a setting of its own.
- **R3** The workloads, one replica each, each its component's deployment ([api](api.md) R21, [store](store.md) R16,
  [orchestrator](orchestrator.md) R23, [linear](linear.md) R45, [operator](operator.md) R1): its entrypoint (through
  `tini --` where D18 says) and the environment variables its component reads, a password or the token taken from a
  Secret by key (R10).

  | Name | Kind | Ports (a ClusterIP Service of the name) | Ready when |
  |---|---|---|---|
  | `postgres` | StatefulSet, a 5 Gi claim at `/var/lib/postgresql/data`, placed by its `nodeSelector` (D13) | 5432 | `pg_isready -U factory -d factory` succeeds, every 5 s, 5 s timeout, 12 failures |
  | `api` | Deployment, `RollingUpdate` (D28) | 8000 | port 8000 listens |
  | `orchestrator` | StatefulSet, `Parallel` (D23) | 8020, the sync call ([orchestrator](orchestrator.md) R43) | `/tmp/ready` exists (D29) |
  | `linear`, only with `linear.enabled` (D36) | StatefulSet, `Parallel` (D23) | 8010 | port 8010 listens |
  | `operator` | Deployment, leader election ([operator](operator.md) D13) | none | `GET /ready` on port 8080 answers 200 ([operator](operator.md) R3) |

  Each StatefulSet also has a headless Service, `<name>-pods`, as the one it is governed by. `linear` and its Services
  `linear` and `linear-pods` exist only with `linear.enabled` (D36). Each workload has one container, of its name, and
  no container has `args`; `postgres` runs its image's own command, as a StatefulSet with the default pod management
  policy, and its claim is `ReadWriteOnce`. A Service's `targetPort` equals
  its `port`, each port is named when there are more, and each Service selects its workload's name label. No pod sets
  `hostname`, `subdomain`, `hostNetwork` or `hostPort`. The chart mounts into `orchestrator` its `.env.docker` (R10),
  and nothing else into `api`, `orchestrator` or `linear` (D49, D54); no pod mounts anything under
  `/opt/factory/conf/` (D34). The checks are readiness probes; nothing has a liveness or startup probe but,
  from M8, the worker's container its liveness probe (R4, D41). A worker's pod reaches every pod and Service (D1, R17).
  k8s adds the `KUBERNETES_*` variables to every container, which `enableServiceLinks: false` doesn't remove (the
  operator's and, from M9, the API's Kubernetes clients use them). There is no start order: a service that can't reach
  Postgres at its start exits non-zero ([store](store.md) R4, [api](api.md) R2, [orchestrator](orchestrator.md) R1) and
  k8s restarts it; the operator asks the orchestrator again until it answers ([operator](operator.md) R17). A worker's
  name in the record is its pod's name, `factory-worker-<job id>-a<attempt>-<restarts>-<5 characters>`
  ([operator](operator.md) R9). A worker's Job has the deadline as its `activeDeadlineSeconds` ([operator](operator.md)
  D9). The workers take the chart's image, which a deploy changes with the control plane's ([operator](operator.md)
  D12).

- **R4** The worker's Job template, `charts/factory/templates/_worker-job.tpl`, rendered from the values `awsRegion`,
  `worker.resources` and `secrets.envDocker`, whose defaults are the region, the resources and the Secret's name below,
  `git.name` and `git.email`, empty by default, and until M8b's step 2 D35's switch, in the ConfigMap
  `factory-worker-job` mounted read-only into the operator's pod as the directory `/opt/factory/k8s/`, with
  `FACTORY_K8S_JOB_TEMPLATE=/opt/factory/k8s/worker-job.yaml`, and never applied as an object itself: a Job with
  `backoffLimit: 0` and `restartPolicy: Never` ([worker](worker.md) R22: k8s never retries it);
  `ttlSecondsAfterFinished: 3600`, so that k8s deletes a finished Job, with its pod and its log, an hour after it ended
  ([operator](operator.md) D8); from M9 `terminationGracePeriodSeconds: 60` (D44); R2's other pod settings,
  `automountServiceAccountToken: false` among them (the operator
  refuses a template without it, [operator](operator.md) R2), and until M8b's step 2, with D35's switch on, the
  `serviceAccountName` of D35's ServiceAccount; no image (the operator sets it, [operator](operator.md) R9);
  `terminationMessagePolicy: FallbackToLogsOnError` on the worker's container, so a worker that fails leaves the end of
  its log as its terminated message ([operator](operator.md) R5); the command
  `tini -- python3 -m shibui_runtime.factory.worker`; `envFrom` the Secret `factory-env-docker` and nothing else of
  R9's, plus `AWS_REGION=eu-central-1`, then
  `FACTORY_GIT_NAME` from `git.name` and `FACTORY_GIT_EMAIL` from `git.email`, each only
  when its value is set ([worker](worker.md) D40), an `env` entry that wins over the same variable in
  `factory-env-docker` (Kubernetes takes `env` over `envFrom`); no `DATABASE_URL`; no mount of a workspace's file
  (D34, D54); no other volume but the job file's, which the operator adds ([operator](operator.md) R9), and
  from M8b the volumes `result` and `token` (below); the capability `NET_RAW`
  dropped ([worker](worker.md) D25: pods on a node share a
  bridge too); D7's memory and R6's CPU, and no `ephemeral-storage` (R6); a topology spread over the nodes
  (`maxSkew: 1`, `whenUnsatisfiable: ScheduleAnyway`); R1's labels, `app.kubernetes.io/name: factory-worker` and
  `app.kubernetes.io/part-of: factory`, on the Job and its pod, beside which the operator adds its own
  ([operator](operator.md) R9). From M8 (D41), the worker's container has a liveness probe, `exec` of `sh -c` with `[
  $(( $(date +%s) - $(stat -c %Y /tmp/factory-alive 2>/dev/null || date +%s) )) -lt 300 ]
  || { printf %s '{"reason":"Hung"}' > /dev/termination-log; exit 1; }`, `initialDelaySeconds: 30`, `periodSeconds: 30`,
  `timeoutSeconds: 10` and `failureThreshold: 1`, and a readiness probe, `exec` of `test -e /tmp/factory-ready`,
  `periodSeconds: 5` and `timeoutSeconds: 5` ([worker](worker.md) R37, R38). From M8b's step 2 (D42): the
  `serviceAccountName` `factory-worker`, whatever the values say; an `emptyDir` volume `result`, mounted
  at `/opt/factory/result` into the worker's container and the sidecar, with `FACTORY_RESULT_DIR=/opt/factory/result`
  in both ([worker](worker.md) R39, R40); and an init container `result-sidecar` with `restartPolicy: Always`, the
  command `tini -- python3 -m shibui_runtime.factory.sidecar`, no image (the operator sets it,
  [operator](operator.md) R9), `FACTORY_RESULT_NAME` from the pod's label `shibui-runtime.crichter.io/factoryjob`
  through the Downward API, `runAsUser` and `runAsGroup` 1001, `runAsNonRoot: true`,
  `allowPrivilegeEscalation: false`, `readOnlyRootFilesystem: true`, every capability dropped, R6's resources, and, into
  it alone, read-only at `/var/run/secrets/kubernetes.io/serviceaccount`, the projected volume `token`: a
  `serviceAccountToken` at `token` with `expirationSeconds: 3600`, the ConfigMap `kube-root-ca.crt`'s `ca.crt`, and the
  namespace from the Downward API at `namespace`.
- **R5** Every container of the runtime image runs `ghcr.io/christianrichter/shibui-runtime:<commit hash>` (D9, D37),
  with `imagePullPolicy: IfNotPresent`: the chart runs `<image.repository>:<image.tag>` (D35), by default the published
  image at the published chart's `appVersion`; a deployment's values may set both. The tag is the one the workflow
  pushes, the Makefile's `COMMIT_HASH` (`git describe --match=NeVeRmAtCh --always --abbrev=8`, the commit's first 8 or
  more hex digits: more when 8 are ambiguous among the objects of the clone that makes it; the workflow's shallow clone
  gives 8). The operator's container runs `<operator.image.repository>:<operator.image.tag>`, by default
  `ghcr.io/christianrichter/shibui-runtime-operator` at `image.tag`'s value, the same commit ([operator](operator.md)
  R21). Postgres runs `postgres:16`. The image
  installs `tini` (D18). CI is
  the workflow `.github/workflows/ci.yml` (D9, D37):
  - a push to master and every pull request run the jobs `test` and `operator`, then the job `build`, which builds
    the two images;
  - only a push to master in `christianrichter/shibui-runtime`, after them, pushes the two images, then publishes the
    chart, both in `build`, the job with `packages: write`; then the job `deploy`, after `build`, triggers the
    deployment's deploy with the secrets `DEPLOY_TRIGGER_URL` and `DEPLOY_TRIGGER_TOKEN`, without waiting for it, and
    skips its step when either is unset or empty;
  - the workflow names no `K8S_CONFIG`, no kubeconfig and no cluster: the deploy is the deployment's own.
- **R6** Resources (D7, D17):

  | Pod | CPU request | CPU limit | Memory request | Memory limit |
  |---|---|---|---|---|
  | a worker | 500m | 2 | 1 Gi | 2 Gi |
  | a worker's sidecar (M8b) | 10m | 200m | 32 Mi | 128 Mi |
  | `postgres` | 100m | | 256 Mi | 1 Gi |
  | `api` | 100m | | 128 Mi | 512 Mi |
  | `orchestrator` | 100m | | 256 Mi | 1 Gi (the router's `claude -p` takes about 300 MB for seconds) |
  | `linear` | 50m | | 128 Mi | 512 Mi |
  | `operator` | 100m | | 256 Mi | 512 Mi (a JVM: 150 to 232 MiB and 3m to 52m CPU while reconciling up to five `FactoryJob`s, about 450m for a new pod's first half minute while the JVM starts; its heap at most a quarter of the limit, no `-Xmx`) |

  No pod requests or limits `ephemeral-storage`: a worker on the largest target repo writes far less than a node's free
  disk (O3: that repo's clone with its `.venv` took 739 MiB and a job on it about 0.8 GiB, an estimate, against 55 GiB
  free on a node, Nov 11 2026; since worker D28 a job's `make init` also downloads its packages, that repo's 710 MB on
  the host).

- **R7** Two Ingresses of the class `tailscale`, both TLS on the tailnet's names:
  - `factory-hooks`: the annotation `tailscale.com/funnel: "true"`, `tls.hosts: [factory-hooks]`, one rule with one
    path, `/hooks/linear`, of type `Prefix`, to `linear:8010`, and no default backend.
  - `factory-api`: no Funnel annotation, `tls.hosts: [factory-api]`, the default backend `api:8000`.

  Each backend's port is a port of its Service.

  The chart renders each Ingress only when its value enables it, `ingress.hooks` or `ingress.api` (both off by
  default), in these shapes, with the value's class (`className`), annotations and host (`tls.hosts`) in place of the
  constants above; an enabled one without its class or its host fails the render, naming the value. `factory-hooks`
  renders only with `linear.enabled` too: an enabled `ingress.hooks` without it fails the render, naming both (D36).
- **R8** No Service of the factory is a NodePort or a LoadBalancer, and the factory has no other Ingress: it answers
  nothing on the LAN, and on the tailnet only through R7.

### The Secrets

- **R9** The three Secrets the chart's pods read (R10), plus `factory-env-linear` with `linear.enabled` (D36), live in
  the release's namespace, under the names the chart's `secrets` values give (D35), by default `factory-env`,
  `factory-env-docker`, `factory-env-docker-file` and `factory-env-linear`. The deployment makes them, with
  `docs/RUNTIME.md`'s commands ("The Secrets") or a secret manager; neither the chart nor this repo holds one:
  - `factory-env` holds `FACTORY_POSTGRES_PASSWORD` ([store](store.md) R23), `FACTORY_API_TOKEN`
    ([api](api.md) R24) and from M7 `FACTORY_OPERATOR_TOKEN` (the sync call's, D40), from `docker/.env`, which never
    enters the image's build context; and, when the host's `docker/.env` holds it,
    `srt session pull`'s `FACTORY_WORK_ROOT` ([clients](clients.md) R2), which no pod reads;
  - `factory-env-docker` holds a key per variable of the deployment's `.env.docker`, for the workers' `envFrom`, of
    whose keys `api` reads the bucket's and, when the Secret holds them, the workers' AWS keys and their role
    ([inputs](inputs.md) R2). Every job gets all of it, so it never holds any of `factory-env`'s keys;
  - `factory-env-docker-file` holds the same content as one file under the key `.env.docker`, for the orchestrator's
    mount ([orchestrator](orchestrator.md) R40 reads a file);
  - `factory-env-linear`, only with `linear.enabled`, holds a key per variable of `.env.linear` ([linear](linear.md)
    R46).

  A line can mean one thing as written, which is what `kubectl create secret --from-env-file` reads, and another to
  `envfile.parse_env`, which reads the orchestrator's mounted `.env.docker` ([orchestrator](orchestrator.md) R40) and
  `srt`'s `docker/.env` ([clients](clients.md) D14, R12): it takes quotes, `export`, white space at either end and a
  comment after the value (a `#` after white space) away, and splits a line at every line break `str.splitlines()`
  knows; and a shell that sources `docker/.env` (`docs/RUNTIME.md`'s commands) expands a `$`. So that a value means the
  same to each, every file the Secrets are made from is UTF-8, and holds only `NAME=value` lines, blank lines and
  whole-line comments, with no quote in a value, no `export`, no `#` (any `#`, the simpler rule, though one that follows
  no white space is read alike), no `$`, no white space at either end of a value, and in no line a line break other
  than `\n` (`\r`, `\x0b`, `\x0c`, `\x1c` to `\x1e`, `\x85`, U+2028, U+2029); a secret manager's values keep the same
  rule. Nothing checks it: a line that breaks it can give a pod a value other than the one written, without an error.

  The namespace is made before the first install, and its `default` ServiceAccount holds
  `automountServiceAccountToken: false` (D8); the chart holds neither (D35). A Secret made with `kubectl` is applied
  with `kubectl apply --server-side` (a client-side apply would copy the values into the annotation
  `last-applied-configuration`). No value is printed, and no Secret is read back (`kubectl get secret`, which with `-o
  yaml`, `-o json` or a `jsonpath` shows the values): they would reach the terminal and a session's transcript. `kubectl
  describe secret` shows only the keys and their sizes, and is the check to use.

  A pod reads a Secret only when it is recreated, so after a change the deployment restarts what reads the Secrets:
  `deployment/api statefulset/orchestrator deployment/operator`, and `statefulset/linear` with `linear.enabled`. The
  workers need no restart: the
  next ones take the Secret, and running ones keep theirs. `postgres` is left out of that restart, which would cost the
  database for a moment. A new `FACTORY_POSTGRES_PASSWORD` takes effect in the database only on an empty volume
  (`POSTGRES_PASSWORD`), so it is set in the running one first (`ALTER USER`, through `kubectl exec`, the value from
  `docker/.env` by the shell, never typed or printed), then the Secrets are made, then the restarts, `postgres`
  included. A new `FACTORY_API_TOKEN` or
  `FACTORY_OPERATOR_TOKEN` needs only the Secrets and the restarts. `docs/RUNTIME.md` holds the commands.

  A deployment may make the namespace, its `default` ServiceAccount and the Secrets with a tool of its own, whose rules
  are the deployment's.
- **R10** Which pod gets which Secret, and nothing else of them:

  | Pod | Secrets |
  |---|---|
  | `postgres` | `factory-env`: `FACTORY_POSTGRES_PASSWORD` |
  | `api` | `factory-env`: Postgres's password and the API's token; `factory-env-docker`: `FACTORY_S3_BUCKET`, and, optional, `AWS_ACCESS_KEY_ID`, `AWS_SECRET_ACCESS_KEY` and `FACTORY_AWS_ROLE_ARN` ([inputs](inputs.md) R2) |
  | `orchestrator` | `factory-env`: Postgres's password and the sync call's token; `factory-env-docker-file`, mounted read-only by `subPath` at its `FACTORY_ENV_FILE`; nothing of `factory-env-docker` ([orchestrator](orchestrator.md) D44) |
  | `linear`, with `linear.enabled` (D36) | `factory-env`: Postgres's password and the API's token; `factory-env-linear` |
  | `operator` | `factory-env`: the sync call's token |
  | a worker | `factory-env-docker` only |

  A pod takes `factory-env`'s variables by key (`secretKeyRef`), only those named; a worker takes all of
  `factory-env-docker` (`envFrom`), `api` only its bucket's key by key and its three optional keys by key with
  `optional: true`, which a Secret without them satisfies, and `linear`, with `linear.enabled`, all of
  `factory-env-linear`. The orchestrator takes only Postgres's password and the sync call's token
  ([orchestrator](orchestrator.md) D49). No pod gets a broker variable (D50). A URL that holds a password is built in
  the pod's environment from the Secret's variable
  (`postgresql://factory:$(FACTORY_POSTGRES_PASSWORD)@postgres/factory`), so no Secret holds a URL. k8s expands
  `$(X)` only from a variable defined earlier in the same container (in its `env` above, or by its `envFrom`), and
  leaves any other `$(X)` as it is, without an error: so each variable a value refers to comes before that value.

### Deploying

- **R11** A deploy runs `helm upgrade --install` of the chart (D35) with the deployment's values, and its `--wait`, the
  rollout wait, fails the deploy when the workloads don't become ready. As helm v3.22.1's `pkg/kube/client.go` does it
  (`update`, `createPatch`): an object a commit drops from the chart is deleted by the next `helm upgrade`, unless it
  carries `helm.sh/resource-policy: keep`; a field the chart sets that was changed by hand (`kubectl set env`, `kubectl
  edit`) goes back to the chart's value at the next deploy, while a field the chart doesn't set, such as an environment
  variable added by hand, stays until it is removed by hand (`kubectl set env … NAME-`). A commit whose image is missing
  from the registry is built and pushed again by re-running its master run of the workflow (D37). A deploy whose new API
  never becomes ready leaves the old one serving and fails at the rollout wait (D28); the fix is deployed as usual, and
  nothing is deleted by hand. k8s replaces a singleton crashing at its start by itself once a deploy mends its template
  (O8, D23): nothing is deleted by hand. A singleton that runs but is still unready when the rollout wait fails, which
  `linear` and `orchestrator` can, having a readiness probe (D24, D29), wasn't tried: its pod is deleted by hand
  (`kubectl delete pod linear-0` or `orchestrator-0`), so that it starts again on the current template. Before each
  upgrade the chart's six definitions in `crds/` (`FactoryJob`, `JobResult`, `PlaybookRun`, `RunMessage`, `Playbook`
  and, from M12, `Workspace`) are applied, those of the commit or the chart version that upgrade installs
  ([RUNTIME.md](../RUNTIME.md), "The chart's definitions"; [operator](operator.md) D15), with rights on the whole
  cluster, since they are cluster-wide objects: Helm installs `crds/` only with a release's first install, and an
  upgrade that brings a kind the cluster doesn't know fails (D40, D45, D48, D53). A deploy that a merge to master
  triggers (D37) applies them itself, before its upgrade. The deploy that brings the operator needs `factory-env`'s
  `FACTORY_OPERATOR_TOKEN` first (D40). Helm refuses an upgrade to the chart 0.9.0 or later, before it changes anything,
  while the release's namespace holds a `Playbook` named `question`, `job` or `software-change`, or from 0.12.0
  `small-change`, that the release didn't make; the deployment deletes it first (D51). M8's cleanup was merged only when
  no `FactoryJob` was without a phase, `Pending`, `Starting` or `Running` and no job in the record was `running`, or
  `queued` with a lease or with its `FactoryJob` not yet created, and the orchestrator's log showed its bucket check
  passed since its last start ([contracts](contracts.md) D20, which accepts the window up to the end of its deploy).
  M9's cleanup is merged only when no task without a run is `running` or `waiting`, no job of such a task is `queued` or
  `running`, and `factory.commands` holds no message ([contracts](contracts.md) D28). M10's cleanup is merged only when
  every name in the deployment's `workspace.playbooks` has a `Playbook` that is `Ready` with its folder's version
  ([contracts](contracts.md) D31). M12's cleanup is merged only when [contracts](contracts.md) D36's conditions hold,
  as [RUNTIME.md](../RUNTIME.md) lists them.
- **R12** A deploy while jobs run is safe, but M8's cleanup's (R11), M8b's cleanup's ([contracts](contracts.md) D24),
  M9's cleanup's ([contracts](contracts.md) D28) and M12's cleanup's (R11, [contracts](contracts.md) D36): a worker's
  Job doesn't depend on the operator's pod, and a restarted operator reconciles the `FactoryJob`s as it finds them
  ([operator](operator.md) D2). Running workers keep their image to the end; the next ones take the new image
  ([operator](operator.md) D12).

### The Tailscale operator

- **R13** Removed (Dec 2026): a deployment's own.

### The first deploy

- **R14** Removed (Dec 2026): a deployment's own.
- **R15** Removed (Dec 2026): a deployment's own.

### Backups

- **R16** Removed (Dec 2026): a deployment's own.

### What a job reaches

- **R17** Accepted (D1), and written in DESIGN.md's "Security" and `docs/RUNTIME.md`: on a cluster that enforces no
  NetworkPolicy, a job's pod reaches every pod and Service of the cluster, and the internet. Its worker's container
  holds no ServiceAccount token (R2, R4), so the k8s API refuses it (401, or 403 as `system:anonymous` where the API
  server takes anonymous requests, as a deployment's microk8s did on Dec 10 2026); from M8b its sidecar holds one, out
  of job code's reach, whose Role may only patch `jobresults` (D42). What keeps it from the factory:
  - the API: the token ([api](api.md) R24), which no job gets;
  - Postgres: its password ([store](store.md) R23), which no job gets;
  - `linear`: Linear's signature on every delivery ([linear](linear.md) R4);
  - the orchestrator's sync calls, the per-job one, from M9 the run's, from M10 the playbook's and from M12 the
    workspace's: their token ([orchestrator](orchestrator.md) R43, R47, R57, R64), which no job gets; the operator
    serves nothing but its readiness
    ([operator](operator.md) R3);
  - the Tailscale operator's proxies: their tailnet keys are in Secrets of the Tailscale operator's namespace, which
    nothing in a job can read without a token.

  Accepted as well (proposed with this spec):
  - until M8b, on a cluster whose authorization allows everything, every other pod of the cluster holds a token that
    can do anything (the add-ons, the Tailscale operator and its proxies), so a job that runs code in one of them holds
    the cluster, the factory's Secrets included; what stands in the way is each add-on's own surface; from M8b the
    factory doesn't run there ([operator](operator.md) R2a);
  - (M8b) a job that escapes its container holds its sidecar's token, which may patch any job's `JobResult`: the
    orchestrator's hash check fails the job whose result it changed ([orchestrator](orchestrator.md) R46); and job code
    may hand its sidecar any result for its own job, as it may write its own outcome ([worker](worker.md) D45);
  - another running job's open ports.

## Not in scope

- NetworkPolicies, another network plugin, an upgrade of the add-ons (D1); KEDA (D5). Turning RBAC on where it is off,
  which a deployment does by hand before M8b ([operator](operator.md) D25, [RUNTIME.md](../RUNTIME.md)).
- Scheduled backups.
- High availability: one replica of each; a node that fails takes what runs on it along until it is back, Postgres
  included (D13).
- Terraform for the AWS resources ([worker](worker.md) D17).
- Pools other than `default` and `command` jobs (later); a node outside the cluster, which a job reaches over SSH
  (DESIGN.md "Milestones", M6).
- TLS between the factory's pods.
- `.env.docker`'s X API keys and email password, which reach every job with credentials ([worker](worker.md) D22):
  Christian may remove them from the file, since nothing in the factory reads them.
- (M12) A `Workspace` the chart renders from its values: a deployment writes and applies its own (D52, D54); a Secret
  per workspace; a `Repo` kind; the git identity and the Linear keys per workspace: they stay the chart's values
  `git.name`, `git.email` and `orchestrator.linearKeys` (D35), for every workspace of the release.
- Temporary S3 credentials per job (deferred by Christian, Nov 10 2026): a part of the factory other than the workers
  would hold the long-lived key of the workers' IAM user and give each Job credentials from an `AssumeRole` of a role
  with the same policy, valid until the Job's deadline. A job that reads its credentials ([worker](worker.md) D18)
  would then hold hours of access to the bucket, not access until the key is rotated. It needs code in that part.

## Open checks

- **O1** Answered: see R7.
- **O7** Answered (Dec 2026): a deployment's own.
- **O8** Answered: see R11 and D23.
- **O2** Answered: see [api](api.md) R18, [api](api.md) D18 and [clients](clients.md) D15.
- **O3** Answered: see R6.
- **O4** Answered: see R17.
- **O5** Answered (Dec 2026): a deployment's own.
- **O6** Answered: its rule, the starter's D9 and R17, is gone with the starter (M7's cleanup).

## Acceptance

Offline, in CI and in a factory job alike. `tests/test_factory_k8s.py` reads what `helm template -n factory` renders of
the chart `charts/factory/` (D35) with `tests/fixtures/factory/chart-values.yaml`, which holds a deployment's settings
(a node for `postgres`, the orchestrator's Linear keys, `linear.enabled: true` (D36), both Ingresses as R7 has them) and
no workspace (D54), and what it renders with other values, and checks the rendered objects alone, copying no value that
a requirement or decision doesn't name. Without `helm` on `PATH` the chart's tests fail, naming it, and without `jq`
the test of D56's step "Build the image" does, naming it.

- **A1** `tests/test_factory_k8s.py`: R2 and D8, with D35's ServiceAccount off and on, offline.
- **A2** `tests/test_factory_k8s.py`: R1, R3, R4, R6, R9, R10, D13, D17, D18, D23, D24, D28, D29, D34, orchestrator
  R23 and linear R45, offline.
- **A3** `tests/test_factory_k8s.py`: R2, R4, R6, D34, [worker](worker.md) R24 and [operator](operator.md) D8, offline.
- **A4** `tests/test_factory_k8s.py`: R5, D9, D10, D37, D38, D55 and D56, offline.
- **A5** `tests/test_factory_k8s.py`: R7 and R8, offline.
- **A6** `tests/test_factory_k8s.py`: R9 and R10, offline.
- **A7** `tests/test_factory_k8s.py`: D13, offline.
- **A8** Removed (Dec 1 2026): a deployment's own.
- **A9** `tests/test_factory_k8s.py`: D35 and R2: the set of the objects (kind and name), each workload's selector,
  `serviceName` and claim templates, and the operator's and the orchestrator's Roles and RoleBindings equal the values
  the test writes out, a deployment's running objects'; the checksum annotations; the required values; D36: the render
  with `linear.enabled` off (none of the adapter's objects, no `factory-env-linear`, every other object as with it on)
  and the failure of an enabled `ingress.hooks` without it; `helm lint`; `examples/values.yaml`'s render; D51: exactly
  the four built-in `Playbook`s, each as `srt playbook render` prints its folder, in the release's namespace with R1's
  labels and no annotation, each one's version as the orchestrator takes it ([orchestrator](orchestrator.md) R58) equal
  to its folder's, a dot file in a playbook's folder left out, the packaged chart's render equal to the folder's, and
  the render's failure, naming why, without the chart's `playbooks` or with it empty; offline.
- **A10** `tests/test_factory_k8s.py`: D40, R2's Roles, R3's `operator` and the Service `orchestrator`, the
  definition in `charts/factory/crds/`, D37's job `operator` in `ci.yml`, the operator's rendered environment and
  image ([operator](operator.md) R20, R21), and R21's `distributionSha256Sum` in
  `operator/gradle/wrapper/gradle-wrapper.properties`, and Java 25 and fixed versions of JOSDK and fabric8 (no `+`, no
  `latest.*`, no range, no `-SNAPSHOT`) in its build script or its version catalog, offline.
- **A11** (M8) `tests/test_factory_k8s.py`: R4's probes, R10's `orchestrator` and D41, offline.
- **A12** (M8b) `tests/test_factory_k8s.py`: R2's `factory-worker` and its Role, and the operator's `jobresults`;
  R4's sidecar, its volumes and `FACTORY_RESULT_DIR`; R6's sidecar; R10's `orchestrator` from the cleanup; D35's
  annotations and D42, offline.
- **A13** (M9) `tests/test_factory_k8s.py`: D43 to D45, D46's end (the values without `api.runs`, and values that still
  set it rendered the same), R1's and R2's `factory-api` with its Role and token, R2's new rights of the operator's
  Role, R4's grace period, R10's `api`, R2's and R10's `orchestrator` without a token, a Role or the broker
  ([orchestrator](orchestrator.md) D49), and the definitions of `PlaybookRun` and `RunMessage` in
  `charts/factory/crds/`, offline.
- **A14** (M10) `tests/test_factory_k8s.py`: D47 and D48, R2's `playbooks` and `playbooks/status` in the operator's Role
  and in no other Role of the chart, and the definition of `Playbook` in `charts/factory/crds/`; D49: no playbook
  volume, mount or `checksum/playbooks` in `api` or `orchestrator`, and values that still set `workspace.playbooks` and
  `workspace.playbooksChecksum` rendered the same as values without them, offline.
- **A15** (M11) `tests/test_factory_k8s.py`: D50: no object of `rabbitmq`, no broker variable in `api` and no `AMQP_URL`
  in the workers' Job template, values that still set `rabbitmq` rendered the same as values without them, and the
  chart's version, 0.13.0 from Dec 20 2026 (D35, D51), offline.
- **A16** (M12) `tests/test_factory_k8s.py`: D52 and D53, R2's `workspaces` and `workspaces/status` in the operator's
  Role and in no other Role of the chart, and the definition of `Workspace` in `charts/factory/crds/`; the chart's
  version, 0.14.0 from M12's step 3 and 0.15.0 from its cleanup, in place of A15's (D54); from the cleanup D54: no
  `factory-conf`, no volume or mount of a workspace's file in `api`, `orchestrator`, `linear` or the workers' Job
  template, no `checksum/repos.toml`, a render without `workspace`, and values that still set `workspace` rendered the
  same as values without it, offline.

Integration runs on a deployment, by whoever runs it and a session:

- **I1** Removed (Dec 2026): a deployment's own.
- **I2** Removed (Dec 2026): a deployment's own.
- **I3** The milestone's first acceptance line: a `software-change` task on runtime, delegated in Linear, goes from
  shape to its MR, its review loop and its report. One Job per job run (the starter's log of its launches against the
  record's jobs; finished Jobs stay listed for an hour, the starter's D5, before M7), never two runs
  of one attempt (no job with a second `started`); the workers' account in `rabbitmqctl list_users` after the first
  launch (the starter's R9a, before M7); O3 measured on its implement job.
- **I4** The milestone's second acceptance line: a worker's pod deleted in the middle of a `review` job (`kubectl
  delete pod --force --grace-period=0`): the job is lost at the operator's report ([operator](operator.md) I9, I10),
  retried `fresh` as review's template
  says, and the task goes on.
- **I5** Removed (Dec 2026): a deployment's own.
- **I6** Removed (Dec 2026): a deployment's own.
- **I7** Replaced by [operator](operator.md) I3 to I6 (M7, Dec 7 2026).
- **I8** O2: `srt follow` through R7's name during a job, and the host's network cut while it follows.
- **I9** R12 and D9: a merge to master while a job runs; the workflow's trigger starts its deploy, that job ends on
  its image, and the next job's pod runs the new tag; a branch's run pushes no image, publishes no chart and triggers
  no deploy; a deploy whose pods don't become ready fails the deploy pipeline; O6 measured on a node that hadn't
  pulled the image (see O6).
- **I10** Removed (Dec 2026): a deployment's own.
- **I11** Removed (Dec 2026): a deployment's own.
- **I12** Removed (Dec 2026).
- **I13** Removed (Dec 2026): a deployment's own.
- **I14** (M8b, after step 2) A `job` task's worker pod runs as `factory-worker`, its sidecar's status in
  `initContainerStatuses`, and `kubectl auth can-i --list --as=system:serviceaccount:<namespace>:factory-worker` shows
  `jobresults` (patch) and nothing else of the factory's; after the cleanup, the orchestrator's pod has no key of
  `factory-env-docker` and its ServiceAccount no AWS annotation.
- **I15** (M9) After step 3, `kubectl auth can-i --list --as=system:serviceaccount:<namespace>:factory-api` shows
  `playbookruns` and `runmessages` (create, get) and nothing else of the factory's; after the cleanup, the same for
  `factory-orchestrator` shows nothing of the factory's, its pod mounts no token, and its environment has no
  `AMQP_URL`.
- **I16** (M10) After step 1, `kubectl auth can-i --list --as=system:serviceaccount:<namespace>:factory-operator`
  shows `playbooks` (get, list, watch, update, patch) and `playbooks/status` (update, patch), and the same for
  `factory-api` and `factory-worker` shows nothing of `playbooks`; after the cleanup, the pods of `api` and
  `orchestrator` mount no `factory-playbook-*` ConfigMap and carry no `checksum/playbooks`.
- **I17** (M11) After the cleanup's deploy (D50): no StatefulSet, Service or pod `rabbitmq` is left, every workload is
  ready, and a `job` task runs end to end; once the deployment has removed them, no claim `data-rabbitmq-0` and no key
  `FACTORY_RABBITMQ_PASSWORD` in `factory-env` (`kubectl describe secret`, R9).
- **I18** (M12) After step 1, `kubectl auth can-i --list --as=system:serviceaccount:<namespace>:factory-operator`
  shows `workspaces` (get, list, watch, update, patch) and `workspaces/status` (update, patch), and the same for
  `factory-api`, `factory-orchestrator` and `factory-worker` shows nothing of `workspaces`; after the cleanup's deploy
  (D54), no ConfigMap `factory-conf` is left, no pod of `api`, `orchestrator`, `linear` or a worker mounts a file under
  `/opt/factory/conf/` or carries `checksum/repos.toml`, every workload is ready, and a `job` task runs end to end.

## Stops

- A change to the cluster's configuration: its network plugin, its authorization beyond RBAC on
  ([operator](operator.md) D25), its add-ons or their settings (D1).
- Anything that needs job code to reach the cluster: it has no kubectl context and no token (its sidecar's is out of
  its reach, D42).
- A contract change.
