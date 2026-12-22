# Concepts

The factory turns a task into a series of jobs. A small set of concepts carries it, and most of them are Kubernetes
resources of the factory's own, so `kubectl get` and k9s show them like any other workload.

```mermaid
flowchart LR
  WS[Workspace] -- repos and rules --> PBR
  PB[Playbook] -- templates and rules --> PBR[PlaybookRun]
  RM[RunMessage] -- reply, approval, cancel --> PBR
  PBR -- next step --> FJ[FactoryJob]
  FJ -- one pod, one Claude Code session --> JR[JobResult]
  JR -- router and guards --> PBR
```

| Concept | What it is | With `srt` and Linear | With `kubectl` |
|---|---|---|---|
| [Workspace](workspaces.md)<br>`Workspace` (`ws`) | The repos the factory works on, the repos its jobs only read, the MCP servers they may use, and rules for every job | `srt conf check`, to check the files before they are applied | `kubectl get ws`, `kubectl apply` |
| [Playbook](playbooks.md)<br>`Playbook` (`pb`) | A kind of work: its job templates, the rules for what comes next, limits and approvals | `srt submit --playbook`, `srt playbook render`; a `playbook:<name>` label in Linear | `kubectl get pb`, `kubectl apply` |
| [Task](runs.md)<br>`PlaybookRun` (`pbr`) | One run of a playbook on one repo | `srt submit`, `srt tasks`, `srt show`; a Linear issue delegated to the factory | `kubectl get pbr`, `kubectl apply` |
| [Message](runs.md#messages)<br>`RunMessage` (`rmsg`) | A reply, an approval or a rejection, or a cancel, sent to a task | `srt reply`, `srt approve`, `srt reject`, `srt cancel`; the agent chat in Linear | `kubectl get rmsg`, `kubectl apply` |
| [Job](jobs.md)<br>`FactoryJob` (`fj`) | One step of a task: one pod, one headless Claude Code session | `srt show`, `srt session pull`; a comment on the Linear issue | `kubectl get fj`, `kubectl logs` |
| [Result](jobs.md#outcome-and-result)<br>`JobResult` (`jr`) | What a job hands back, in the shape its template defines | `srt show` | `kubectl get jr <name> -o yaml` |

`srt` and Linear show the record, which keeps a task after it ends; `kubectl` shows what is on the cluster now, where a
task's resources go a while after it ends. So `srt` and Linear are the way to work with tasks, and `kubectl` the way to
run the factory: its playbooks and workspaces, and what its jobs are doing.

Some concepts are not resources:

- **Template:** one kind of job in a playbook, such as `plan` or `review`: its prompt, model, tools, session and result
  schema.
- **Router and guards:** after each event, a small model picks the task's next step from the playbook's rules, and
  code checks the pick.
- **Decision:** the router's pick, recorded with what triggered it and why.
- **Gate:** an approval a playbook requires before a job may start. Code enforces it.
- **Session:** a Claude Code conversation that a later job can continue, or that starts fresh.

A playbook describes a workflow; a task is one run of it. These pages, `srt` and Linear speak of tasks and jobs, and
`PlaybookRun` and `FactoryJob` are their resources on the cluster. The two pairs differ in two ways:

- **A task outlives its `PlaybookRun`.** The `PlaybookRun`'s name is the task's ID. A while after the task ends, the
  operator deletes it with its messages and `FactoryJob` resources, and the task stays in the record, where `srt show`
  still finds it.
- **A job can have more than one `FactoryJob`.** Each `FactoryJob` is one attempt at its job, named
  `<job id>-a<attempt>`: a lost job that is retried keeps its ID and gets a second one.
