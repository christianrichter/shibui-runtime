# Specs

The specs say exactly what each part of the software factory does. [DESIGN.md](../DESIGN.md) says why, and how the
parts fit together; a spec adds precision and doesn't repeat the design.

## Where each fact lives

| Fact | Its one home |
|---|---|
| Why, and how the parts fit | [DESIGN.md](../DESIGN.md) |
| The public explanation of the concepts and the architecture | The docs site's pages, `website/docs/`: they explain and link here, and restate no rule, figure or field (`website/CLAUDE.md`) |
| What a component must do | Its spec here: numbered requirements and acceptance tests |
| The fields of a message, and of the operator's sync call | The code, `src/shibui_runtime/factory/contracts.py`, with the JSON Schemas generated from it in [schemas/](schemas/) |
| The fields of a custom resource | The operator's Java classes in `operator/`, with the definition generated from them in `charts/factory/crds/` ([operator.md](operator.md) R22) |
| Scope and order | The Linear issue. It points to the spec and repeats none of it. |
| A spec's status | Its row in the table below: the status; the spec's header points to the row |
| How it was built: what was built when, the measurements, the runs, the costs | git and the MR descriptions |
| The history of [DESIGN.md](../DESIGN.md), [OVERVIEW.md](../OVERVIEW.md) and [RUNTIME.md](../RUNTIME.md), which say only what holds now | DESIGN.md's table "Milestones"; RUNTIME.md keeps no one-time upgrade step once the release that needs it is deployed |

- **A spec stays true.** When an implementation has to deviate from its spec, the same MR changes the spec. A spec
  describes what is built or about to be built, never what was once planned.
- **An item a change touches loses its history.** The change states it as it holds afterwards, without what held before
  or the milestone step that brought it; git and the MR descriptions keep the history. A decision's line naming what it
  replaced, and a removed item's stub, stay.
- **Requirements have numbers,** and commits, tests and reviews cite them: "worker R9".
- **A decision is its rule, who decided it and when, and one line of why.** When it replaces an earlier decision, that
  line names the old one and why it was replaced ("reverses D4: …").
- **A number is never reused.** A replaced or removed item keeps its number as a one-line stub that names the date or
  the change that removed it, and where the rule lives now, if anywhere: "**D4** Replaced by D24 (Nov 13 2026).",
  "**O3** Answered: see R14.", "**R12** Removed (Nov 15 2026)."
- **A spec holds rules only,** and the environment facts "The template" allows. An item's why line states the fact it
  rests on in a clause: a number, or the Claude Code version a behaviour was checked on. The full record of a
  measurement, a probe or an integration run goes into its MR's description, and setup done by hand into
  [RUNTIME.md](../RUNTIME.md). Stories go: how a decision came about, task and job IDs, who said what, which review
  round changed something; git and the MRs keep them.
- **An ID of another spec is always qualified,** also after a qualified one in the same sentence: "orchestrator R31",
  never a bare "R31" in clients.md. Applied migrations keep their comments (store R3); new ones follow the rule.
- **A spec is written when its milestone is next,** not earlier, so what the previous milestone taught goes into it.
- **A fresh session checks a new spec** before its implementation starts: against DESIGN.md, the contracts and the
  other specs, for contradictions, open decisions and requirements that can't be tested. Not for style.

## The template

Every spec has these sections. The task, the decisions, what is not in scope and the stops are also parts of the spec
that the `software-change` playbook's `shape` job writes ([playbooks.md](playbooks.md)).

1. **Header:** the milestone, a **Status** line that points to the spec's row below, the code it governs.
2. **The task:** a paragraph.
3. **Decisions:** D1, D2, …, each its rule, who decided it and when, and one line of why, naming what it replaced. A
   decision taken while implementing is added here and marked as such.
4. **Requirements:** R1, R2, …, each one testable.
5. **Not in scope.**
6. **Open checks:** O1, O2, …: what isn't known yet, how to find out, and which requirements the answer can change.
   An answered check becomes a stub that points to the requirements, or the section of environment facts, holding the
   answer; what the probe found goes into the MR's description.
7. **Acceptance:** A1, A2, … are offline tests that run in CI, each one line naming its test files, the requirements
   and decisions they cover, and where they run; the tests hold the cases. I1, I2, … are integration runs, by hand or
   in a test environment, each with what it must show. Their results go into the MR's description.
8. **Stops:** when an implementing session stops and asks instead of deciding.

A spec whose requirements rest on facts about an environment that a job can't look up (a cluster's configuration, a
service's behaviour) holds those facts in a section of their own after the task, with the dates they were read.

## The specs

A row's status is draft, agreed or implemented, with no date. A row changes only when its spec's status changes (draft
to agreed to implemented); a change to the spec's code, its manifests or its text leaves the row as it is. The Milestone
column names the milestones that shaped a spec; what changed it since, and when, is in git: the commits that touch the
paths of its Code line.

| Spec | Milestone | Status |
|---|---|---|
| [contracts.md](contracts.md) | every milestone, first used by M1; M11 (no broker) | implemented |
| [worker.md](worker.md) | M1; M3 (the cancel, the workspace rules); M5 (the worker as a k8s Job); M11 (the live output as log lines) | implemented |
| [store.md](store.md) | M2; M3 (migration 0002); M4 (migration 0004, a task's Linear issue; migration 0005, the Linear adapter's record); M5 (Postgres's password) | implemented |
| [api.md](api.md) | M2; M3 (playbooks, decisions); M4 (a task's Linear issue); M5 (the token); M11 (no broker, the status events alone) | implemented |
| [orchestrator.md](orchestrator.md) | M2; M3 (the router, the guards); M4 (a task's Linear issue); M5 (k8s, Postgres's password) | implemented |
| [clients.md](clients.md) | M2; M3 (playbooks, `srt replay`); M4 (a task's Linear issue); M5 (the API's token); M11 (no TUI) | implemented |
| [playbooks.md](playbooks.md) | M3; M4 (a task's Linear issue) | implemented |
| [linear.md](linear.md) | M4; M5 (the API's token, k8s) | implemented |
| [k8s.md](k8s.md) | M5; with M5's parts of api.md, clients.md, linear.md, orchestrator.md, the starter's spec, store.md and worker.md, named in each one's Milestone line; M11 (no broker) | implemented |
| [inputs.md](inputs.md) | none | implemented |
| [operator.md](operator.md) | M7, M8, M8b, M9, M10, M12; with M7's, M8's, M8b's, M9's, M10's and M12's parts of api.md, clients.md, contracts.md, inputs.md, k8s.md, linear.md, orchestrator.md, playbooks.md, store.md and worker.md, named in each one's Milestone line | implemented |

## Implementing a spec

A spec is implemented by the factory, as a `software-change` task whose text carries the spec's decisions and stops, or
by a session; either way a review loop with a fresh reviewer each round follows before the merge.
