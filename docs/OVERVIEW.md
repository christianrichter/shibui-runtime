# The software factory, in short

How the built factory works, what you can change and what you can't. A map, not a spec: the reasons are in
[DESIGN.md](DESIGN.md), the exact rules in [specs/](specs/README.md) (playbooks.md for the templates and the review
loop, orchestrator.md for the decisions, the guards and the costs).

## In one paragraph

You describe a change. The factory turns it into a spec, a plan, code, a merge request and a review loop, each step a
headless `claude -p` job in its own container. Between jobs a small model, the **router** (Haiku), reads what happened
and picks the next step from the **playbook's** rules; code checks every pick against hard **guards**. It stops for you
twice by design (the spec and the plan), and otherwise only when it has a question. It never merges: that is always
yours, but for one exception, a workspace's playbook that leaves the merge to its repo's CI, on a label its report sets
(below).

## The parts

```
 you ── Linear chat ──► Funnel ──► linear (:8010)
                                     │
                      ┌──────────────┘
                      ▼
 you ── srt ────────► API (:8000) ──► PlaybookRun, RunMessage (the task and your input)
                                          │
                                          ▼
                                        operator ──► orchestrator ──► router (Haiku) + guards
                                          │              │
                                          │              └── Postgres: tasks, jobs, messages, decisions, inputs
                                          ▼
                                        worker (at most 4 at once)
                                          │  a fresh clone of the repo, its context repos read-only beside it,
                                          │  the task's files in local_state/inputs/, `claude -p` with the job's prompt
                                          └─► S3: the session's transcript and the job's artifacts
```

- **API:** what `srt` and the Linear adapter talk to. **Orchestrator:** takes the results and your messages,
  asks the router, applies the decision, and names a `FactoryJob` for each job. **Operator:** starts one worker
  container per `FactoryJob`, and reports its end with its outcome and its result, which the worker's sidecar wrote
  into the job's `JobResult`. **Worker:** runs one job and exits.
- **Runs and messages:** a task is a `PlaybookRun` on the cluster, and each reply, approval or cancel a `RunMessage`:
  the API creates them, or you do with `kubectl apply`; the operator calls the orchestrator for each run and creates
  the `FactoryJob`s it answers, and a cancel deletes them, which stops their workers (DESIGN.md "Runs and messages").
  A running job's live output is its pod's log ("Where to look").
- **Playbooks** are `Playbook`s on the cluster, the built-in ones the chart installs and a workspace's own: the
  operator sends their files to the orchestrator, which checks them and uses a valid version from the next decision,
  with no restart; `kubectl get pb` shows each one's `Ready` and the version in use (DESIGN.md "Playbooks").
- **Workspaces** (M12) are `Workspace`s on the cluster, one or more, each with its target repos, the repos only read
  there, its MCP catalog and its rules: the operator sends each to the orchestrator, which checks it and uses a valid
  version from the next job, with no restart; `kubectl get ws` shows each one's `Ready`, its counts and the version in
  use, and a repo is a target of one workspace at most (DESIGN.md "Workspaces"). Until M12's cleanup the chart's
  `workspace` values serve every repo no `Workspace` has.
- **Linear adapter** (`linear`): optional, on with the chart's `linear.enabled` ([specs/k8s.md](specs/k8s.md) D36);
  the one part that talks to Linear. It answers Linear's webhook, which Tailscale Funnel
  publishes, turns an issue delegated to the factory into a task (`software-change`, or the playbook a
  `playbook:<name>` label names), passes your replies, approvals and stop to the API, and posts what the task does back
  to the issue ("From Linear", below).
- **Postgres** is the record. **S3** holds each job's transcript (`sessions/`) and artifacts (`artifacts/<task>/<job>/`:
  `prompt.md`, `context.json`, `result.json`, `stderr.log`, `stream.jsonl`), and the files attached to a task
  (`inputs/<task>/<message>/`, which the API puts, [specs/inputs.md](specs/inputs.md)).
- **Where it runs:** on a k8s cluster, in a namespace of its own ([specs/k8s.md](specs/k8s.md)). Every merge to master
  publishes the image, and a deployment whose deploy the workflow triggers deploys it. Postgres is a StatefulSet with
  its volume on one node, the API and the factory's operator Deployments, the orchestrator and the Linear adapter
  StatefulSets of one. Each worker is a Job, which the operator creates per `FactoryJob`, at most 4
  `FactoryJob`s starting or running at once by default ([specs/operator.md](specs/operator.md) D10). The Tailscale
  operator publishes `/hooks/linear` through Funnel and puts the API on the tailnet, under one of the tailnet's names,
  where `srt` reaches it with the API's token (`FACTORY_API_URL`). Everything runs one image, CI's build of
  a master commit, but the factory's operator, which runs its own image of the same commit, and S3 is AWS's
  (docs/RUNTIME.md).

## The words

| Word | What it is | Example |
|---|---|---|
| **Playbook** | A kind of work: which jobs exist, their order (as prose for the router), limits, approvals | `software-change`, `question`, `job` |
| **Task** | One run of a playbook, with its own ID | `srt show 80ce1032` |
| **Template** | One kind of job in a playbook: prompt, model, tools, session mode, result schema | `plan`, `review`, `fix` |
| **Job** | One run of a template: one container, one `claude -p` | a review round |
| **Session** | A Claude conversation that later jobs can continue | plan, implement and every fix share one |
| **Decision** | The router's pick after each event, recorded with its reason | `start_job review` |
| **Trigger** | What caused a decision: a job's result, your reply, an approval or rejection, a lost job | |
| **Gate** | An approval code enforces | plan needs the spec approved |

## The playbooks

- **`question`**, the default: one read-only answer from the repo (Sonnet); a reply asks a follow-up in the same
  session.
- **`job`**: a task's own job template, any fields (`srt submit --template job.json`).
- **`software-change`**: from a spec to an MR through the review loop (below).
- **`small-change`**: for a change whose text already says exactly what to change, from the text straight to an MR:
  implement, a review, at most one fix, a second review of that fix's commit, and the report. No spec, no plan and no
  approval: the task's text is the spec, implement stops and asks where it leaves a decision open, and your review of
  the MR is the gate. What the second review finds stays open: the report lists it, and your reply fixes it. Choose it
  with `--playbook small-change`, or a `playbook:small-change` label on the Linear issue, when the text settles every
  decision ([specs/playbooks.md](specs/playbooks.md) D63).
- **`test-flow`** and **`test-guards`**: for the tests and the integration checks.
- **A workspace's own playbooks**: each with its own spec, beside the built-in ones, each a `Playbook` resource
  (`srt playbook render <dir> | kubectl apply --server-side -f -`), checked when applied: one that fails is `Ready`
  false and stops nothing. The chart installs `question`, `job`, `software-change` and `small-change` as `Playbook`s
  too, so `kubectl get pb` lists them beside the workspace's own ([specs/k8s.md](specs/k8s.md) D51); to change a
  built-in, copy it under a new name ([specs/orchestrator.md](specs/orchestrator.md) D55)
  ([specs/playbooks.md](specs/playbooks.md) R1, R5, D61).

## A software-change task

```
 srt submit runtime '<the task>' --playbook software-change, or a Linear issue
   │
   ▼
 shape ─── questions? ──► you reply ──► shape again (same session) ─┐
   │                                                                │
   └── spec ready ──► you: /approve ◄───────────────────────────────┘      GATE 1: the spec
                        │
                        ▼
                      plan ─── questions? ──► you reply ──► plan again (same session)
                        │
                        └── plan ready ──► you: /approve                   GATE 2: the plan
                                             │
                                             ▼
                                         implement ──► branch factory/<task>, MR opened as a draft
                                             │
                     ┌───────────────────────┘
                     ▼
              ┌─► review (fresh session, the round's changes only)
              │      │ findings
              │      ▼
              │    fix (sorts each finding: fix / reject / leave / ask)
              │      │
              └──────┤ something fixed ─► next round
                     │ nothing to fix, or prose only
                     ▼
                  report ──► the MR marked ready, except in the cases of specs/playbooks.md D54, and a note on it
                     │       (rounds, costs, sessions, the pipeline)
                     ▼
                  complete ──► you review and merge
```

Everything after gate 2 runs on its own. A fix round fixes only a finding that breaks something written down (the
spec, the repo's specs or CLAUDE.md, a check, what the MR says it does); the rest it leaves as follow-ups. The task
stops and asks you when:

- a job has questions (shape, plan, implement and fix can ask);
- implement's final checks fail;
- a cap is reached (software-change, per stint: 40 jobs, $100; per template: shape 20, plan 3, implement 2, review 5,
  fix 5, research 5, ask 5, report 2); every reply of yours starts a new stint, with fresh limits, and an approval or
  a rejection doesn't (orchestrator R41);
- a job fails or is lost, or a review lost its findings;
- implement reported no MR, or the report didn't post its note;
- the router's decisions broke the guards twice (orchestrator R35).

Rarer stops come from the orchestrator itself when something underneath goes wrong (a decision that errors because its
playbook is no longer loaded or its input can't be built, a first job that doesn't render); its question says what
happened. A router call that fails counts as a broken decision.

A reply that only asks a question (about a result, the spec, the plan, a finding) gets an answer, from the record or
from an `ask` job, and reruns nothing; a gate stays open while you ask.

Who runs what:

| Template | Model, effort | Session | Tools |
|---|---|---|---|
| shape | Opus, high | resumes the last shape's | read-only; no tokens |
| plan | Opus, xhigh | resumes the last plan's | read-only; no tokens |
| implement | Opus, xhigh | resumes plan's | full: edit, commit, push, MR |
| review | Opus, high | always new (independent eyes) | Bash, read and the review skill; no tokens |
| fix | Opus, xhigh | resumes implement's, then the last fix's | full |
| research, ask | Sonnet, medium | new; ask forks an earlier job's | research: read-only and the web; ask: no tools |
| report | Haiku, low | new | `glab mr note`, `glab ci get`, `glab mr update --ready` (GitHub: `gh pr comment`, `gh pr view`, `gh pr ready`), writes in `local_state/` |
| the router | Haiku | one call per decision | none |

## What you type

`srt submit <repo> <text>` starts a task (without `--playbook`, of the default playbook, `question`), and `srt reply
<id> <text>` replies to one: the router decides what a reply leads to. Both take `--attach <file>`, repeatable. Also:
`srt show <id>` (the timeline with every decision and its reason), `srt follow <id>`, `srt tasks`, `srt
session pull <session id> <repo>` and then `claude -r <session id>` (a job's transcript), `srt replay <id>` (a task's
decisions made again with changed playbooks), `srt conf check <dir>` (a workspace's files checked as the factory reads
them, from M12 its `Workspace` files in `<dir>/workspaces/`), and `srt playbook render <dir>` (a playbook's folder as a
`Playbook` to apply).

`srt approve <id> [text]` approves the job the question names, and the text goes to the next job as notes; `srt reject
<id> [text]` rejects it, and the same phase runs again with your reason; `srt cancel <id> [reason]` ends the task, and
a running job is stopped. Approvals work only while the task is `waiting`; a reply also reaches a task that is `done`
or `failed`, for 7 days after its end. `srt approve` works only on a question that names a job (it says "/approve
approves `<template>` job `<8 hex>`"). A reply can do more than answer: "start the review", "go to the report", "end the
task" (once an MR exists).

## Writing a task

A task's text is a Linear issue's title and description, or the text you give `srt submit`.

- **The text is the whole task.** A job reads the task's text, the files attached to the task, its repo and its
  context repos (its workspace's); it reads no memory, no database and no Linear. Every fact, decision
  and piece of data the job needs goes into the text, or into a file attached to the task: one given to `srt submit
  --attach` or `srt reply --attach`, or one uploaded in the Linear issue's description. Every job of the task finds
  those files in `local_state/inputs/` ([specs/inputs.md](specs/inputs.md)).
- **The sections** of a `software-change` task: The task, Decisions, The changes, Not in scope, The bar and Stops,
  then Agent notes at the end. Shape turns The task, Decisions, Not in scope, The bar and Stops into the spec's
  sections of the same names
  ([shape's prompt](https://github.com/christianrichter/shibui-runtime/blob/master/playbooks/software-change/shape.md),
  step 2). The spec has no section for The changes: shape carries each of its items into the spec, under Decisions or
  as a list of their own, so that each says what must change. Shape adds the spec's "Left to the plan" itself; the
  text has no such section.
- **What, not how.** Decisions and The changes say what must be true afterwards. How it is built belongs to the plan,
  unless you decided it; shape lists the open questions about how under "Left to the plan"
  ([specs/playbooks.md](specs/playbooks.md) D58).
- **Settle the defaults first.** A decision the text leaves as a default for shape to confirm comes back as one of
  shape's questions
  ([shape's prompt](https://github.com/christianrichter/shibui-runtime/blob/master/playbooks/software-change/shape.md),
  steps 2 to 4), and the task waits for your answer. Decide each one before the task starts and write it as your
  decision. Leave a default to shape only where settling it needs the code shape reads.
- **The Agent notes reach shape only.** The spec has no section for them, and the later jobs see only the spec: a fact
  the plan needs goes into The changes ([specs/playbooks.md](specs/playbooks.md) D58). They name files, functions and
  other symbols, not line numbers: line numbers move with every merged change, and a job finds a name by searching
  the code.
- **Stops**, each as "condition: stop and say what", cover a precondition that may not hold, an assumption the text
  couldn't verify, scope beyond what's listed, data or access the job lacks, and a decision only you make. The last
  is always "A change the spec doesn't describe: stop and ask. A line this change makes untrue, because it restates
  or cites what changes, isn't such a change: update it and name it in the MR's description."
- **No other issue's ID.** The text names no Linear issue but the task's own: the MR guard refuses to complete a task
  whose MR names another issue of the deployment's Linear keys (the chart's `orchestrator.linearKeys`,
  `FACTORY_LINEAR_KEYS`), and refuses none when there are no keys ([specs/orchestrator.md](specs/orchestrator.md) D16,
  R36, D34). A task started with `srt submit` has no issue of its own, so for it every ID of those keys is refused.

## From Linear

The Linear adapter's rules are in [specs/linear.md](specs/linear.md).
How to write the issue's description: "Writing a task", above.

- **Start:** delegate an issue to Factory, or mention it on one. A `repo:<name>` label picks the repo; without one,
  the chat asks, with a button per repo. A `playbook:<name>` label picks the playbook, such as
  `playbook:small-change`, for every task started from the issue; without one it is `software-change`, and with two
  nothing starts and the chat asks you to leave one. The issue's title and description are the task's text, and the
  issue moves to the team's first started state.
- **Talk** in the issue's agent chat: answers to the factory's questions go there, never in the issue's comments.
- **Approve or reject** with the Approve and Reject buttons under a question that names a job, next to a Stop button,
  or type `/approve` or `/reject`, with text after it if you like.
- **Stop:** "Stop session" cancels the task, or type `/stop`, or the Stop button under a question.
- **What comes back:** each job's result as a comment on the issue (shape's and plan's only once approved), a line per
  ended job and a running line in the chat, the MR in the session's header, and the task's end. Once a task ends whose
  report marked the MR ready, the issue moves to the team's In Review state, and a later reply leaves it there. The
  MR's description ends with `Closes <the issue>`, so your merge closes the issue; the factory never moves it to Done.
- **After the end:** for 7 days, while the issue is open, a reply in the same session goes on with a done or failed
  task, on its branch and MR; after them the task's run is gone, and the factory refuses the reply. `/new <request>`
  starts a new task from master, with its own branch and MR, and so does a reply once the issue is closed, or after a
  stop.

## Three layers: what changes how

| Layer | Holds | To change it |
|---|---|---|
| **Code**: orchestrator, worker, guards, store, contracts | the mechanics: queues, sessions, costs, the record, the guards | an MR and the merge, which CI deploys |
| **Playbook**: `playbooks/<name>/playbook.md` | front matter the code enforces (templates, the first one, limits, approvals); prose the router follows | edit the folder; then the same merge |
| **Template**: `<template>.md` and `.schema.json` | one job kind: model, effort, tools, session, retry, limits; the prompt; the result's shape and who sees which field | edit the files; then the same merge |

The orchestrator's and the API's code name no playbook but the default, `question`; of the clients, the Linear adapter
starts `software-change` unless a `playbook:<name>` label names another, and `srt submit --template` the `job` playbook.
A new kind of work (a backfill, a QA run) is a new folder, not new code.

## Flexible

- Models, effort, tools, time and turn limits, session modes: front-matter lines per template.
- Behaviour is prose: how review findings are sorted, what `checks` holds, how the pipeline is read all live in the
  templates, not in the orchestrator.
- Limits and approvals per playbook; a variant (say, one without the plan gate) is another folder.
- Two ways to try a change without a merge:
  - the `job` playbook with a template file (`srt submit --template job.json`);
  - `srt replay <id> --playbooks <dir>`, which shows how the router would decide with changed prose.

## Constraints

- **A change reaches the factory with a build.** Every merge to master publishes the image, and a deployment whose
  deploy the workflow triggers deploys it: the orchestrator, the API and the Linear adapter restart on the merged
  commit's image, the operator on its own image of that commit, and the next workers run the merged commit's image,
  while running ones finish on theirs. Then
  every task's next decisions and jobs follow the new playbooks. A task's own MR changes nothing for it until the
  factory runs a build of that MR. A workspace's playbook changes without a build: its `Playbook`, once applied and
  `Ready`, is used from every task's next decision; and from M12 so does a workspace: its `Workspace`, once applied
  and `Ready`, from every task's next job.
- **Jobs start with nothing from the host:** a fresh clone, no memory, not the host's `local_state/`. The clone keeps
  only `rules/` and `CLAUDE.md` of every `.claude/` folder, and leaves out a symlink named `.claude` and the root
  `.mcp.json` (worker D37). Beside the clone, its repo's context repos (its workspace's), at master and read-only
  (worker D30); any other repo isn't there. Its MCP servers are its template's and its repo's (its workspace's, such as
  `docs-search` for `shared-lib`, worker D31), never a repo's `.mcp.json`. What a
  task's text has to carry: "Writing a task", above.
- **Jobs are not sandboxed.** A job gets git's tokens (shape, plan and review don't) and `.env.docker`'s other secrets
  (worker D22), and it can read the worker's own credentials (worker D18). Its pod reaches every pod and Service of
  the cluster, besides the internet, the LAN and the tailnet, and credentials keep it from the factory: the API's
  token, Postgres's password, Linear's signature, and no ServiceAccount token in its container (its pod's sidecar holds
  one, out of its reach, which may only patch `JobResult`s; k8s R17, D42). These are deferred with the other security
  items.
- **The router can't change a template's session mode, tools or model, and can't skip a gate.** It picks only which
  ended job an `ask` forks. Code enforces the rest.
- **The factory never merges or approves an MR.** The review job runs without the GitLab and GitHub tokens (worker
  D22: no hard boundary, but no ready path). The one exception, Christian's: a workspace's playbook may leave the merge
  to its repo's CI, on a label its report sets once the playbook turns that on (DESIGN.md "Goal"). Until then
  Christian merges those too.
- **One job at a time per task; four at once overall**: heavy work on a node slows jobs and can make timing-sensitive
  tests fail.
- **The soft layers are models reading text.** An ambiguous rule gets inconsistent decisions, and a prompt is guidance,
  not a guarantee. When something goes wrong, look for the gap between a prompt, a rule and what the jobs did.

## Where to look

- A task's story: `srt show <id>`; the decisions with their reasons are the fastest way to see why it did something.
- A running job's live output: its pod's log, a line per block of its run (`kubectl logs`, k9s;
  [specs/worker.md](specs/worker.md) R42), kept until its Job goes, an hour after it ends
  ([specs/operator.md](specs/operator.md) D8); after that, its `stream.jsonl` in S3.
- A job's work: its `stream.jsonl` in S3, or its transcript through `srt session pull`.
- In k9s, from M12 Enter on a workspace opens its runs, which carry the label `shibui-runtime.crichter.io/workspace`
  ([specs/operator.md](specs/operator.md) D39); Enter on a run opens its `FactoryJob`s, which carry the label
  `shibui-runtime.crichter.io/run`, and Enter on a `FactoryJob` its pods, with this in `~/.config/k9s/jumps.yaml`
  (written for k9s 0.60). A job's pod is there until an hour after its end ([specs/operator.md](specs/operator.md) D8).

  ```yaml
  jumps:
    "shibui-runtime.crichter.io/v1alpha1/workspaces":
      targetGVR: "shibui-runtime.crichter.io/v1alpha1/playbookruns"
      labelSelector: "shibui-runtime.crichter.io/workspace={{.metadata.name}}"
    "shibui-runtime.crichter.io/v1alpha1/playbookruns":
      targetGVR: "shibui-runtime.crichter.io/v1alpha1/factoryjobs"
      labelSelector: "shibui-runtime.crichter.io/run={{.metadata.name}}"
    "shibui-runtime.crichter.io/v1alpha1/factoryjobs":
      targetGVR: "v1/pods"
      labelSelector: "shibui-runtime.crichter.io/factoryjob={{.metadata.name}}"
  ```
- The design and the rules: [DESIGN.md](DESIGN.md), [specs/](specs/README.md).
