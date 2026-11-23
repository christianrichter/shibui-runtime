# Specs

The specs say exactly what each part of the software factory does. [DESIGN.md](../DESIGN.md) says why, and how the
parts fit together; a spec adds precision and doesn't repeat the design.

## Where each fact lives

| Fact | Its one home |
|---|---|
| Why, and how the parts fit | [DESIGN.md](../DESIGN.md) |
| What a component must do | Its spec here: numbered requirements and acceptance tests |
| The fields of a message | The code, `src/shibui_runtime/factory/contracts.py`, with the JSON Schemas generated from it in [schemas/](schemas/) |
| Scope and order | The Linear issue. It points to the spec and repeats none of it. |
| A spec's status | Its row in the table below: the status and its date; the spec's header points to the row |
| How it was built: what was built when, the measurements, the runs, the costs | git and the MR descriptions |

- **A spec stays true.** When an implementation has to deviate from its spec, the same MR changes the spec. A spec
  describes what is built or about to be built, never what was once planned.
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

1. **Header:** the milestone, the Linear issue, a **Status** line that points to the spec's row below, the code it
   governs.
2. **The task:** a paragraph.
3. **Decisions:** D1, D2, …, each its rule, who decided it and when, and one line of why, naming what it replaced. A
   decision taken while implementing is added here and marked as such.
4. **Requirements:** R1, R2, …, each one testable.
5. **Not in scope.**
6. **Open checks:** O1, O2, …: what isn't known yet, how to find out, and which requirements the answer can change.
   An answered check becomes a stub that points to the requirements, or the section of environment facts, holding the
   answer; what the probe found goes into the MR's description.
7. **Acceptance:** A1, A2, … are offline tests that run in CI; I1, I2, … are integration runs, by hand or in a test
   environment, each with what it must show. Their results go into the MR's description.
8. **Stops:** when an implementing session stops and asks instead of deciding.

A spec whose requirements rest on facts about an environment that a job can't look up (a cluster's configuration, a
service's behaviour) holds those facts in a section of their own after the task, with the dates they were read:
k8s.md's "The cluster as found".

## The specs

A row's status is draft, agreed or implemented, with the day it was reached: for implemented, the day the spec's newest
part was built. A part counts as built when a change to the spec's code or its manifests landed, a removal included;
a change to docs alone moves no date. The Milestone column names the milestones that shaped a spec; what changed it
since, and when, is in git.

| Spec | Milestone | Status |
|---|---|---|
| [contracts.md](contracts.md) | every milestone, first used by M1 | implemented, Nov 20 2026 |
| [worker.md](worker.md) | M1, GAM-212; M3 (the cancel, the workspace rules), GAM-214; M5 (the worker as a k8s Job), GAM-206 | implemented, Nov 20 2026 |
| [store.md](store.md) | M2, GAM-213; M3 (migration 0002), GAM-214; M4 (migration 0004, a task's Linear issue; migration 0005, the Linear adapter's record); M5 (Postgres's password), GAM-206 | implemented, Nov 20 2026 |
| [api.md](api.md) | M2, GAM-213; M3 (playbooks, decisions), GAM-214; M4 (a task's Linear issue); M5 (the token), GAM-206 | implemented, Nov 20 2026 |
| [orchestrator.md](orchestrator.md) | M2, GAM-213; M3 (the router, the guards), GAM-214; M4 (a task's Linear issue); M5 (k8s, Postgres's password), GAM-206 | implemented, Nov 20 2026 |
| [starter.md](starter.md) | M2, GAM-213; M5 (the k8s backend), GAM-206 | implemented, Nov 15 2026 |
| [clients.md](clients.md) | M2, GAM-213; M3 (playbooks, `srt replay`), GAM-214; M4 (a task's Linear issue); M5 (the API's token), GAM-206 | implemented, Nov 23 2026 |
| [playbooks.md](playbooks.md) | M3, GAM-214; M4 (a task's Linear issue) | implemented, Nov 23 2026 |
| [linear.md](linear.md) | M4, GAM-203; M5 (the API's token, k8s), GAM-206 | implemented, Nov 23 2026 |
| [k8s.md](k8s.md) | M5, GAM-206; with M5's parts of api.md, clients.md, linear.md, orchestrator.md, starter.md, store.md and worker.md, named in each one's Milestone line | implemented, Nov 20 2026 |
| [inputs.md](inputs.md) | none, GAM-231 | implemented, Nov 20 2026 |
| [blog-post.md](blog-post.md) | none, GAM-251 | implemented, Nov 23 2026 |
| the 5950x pool | M6, GAM-285 | its Linear issue only, for now |

## Implementing a spec

A spec is implemented by the factory, as a `software-change` task whose text carries the spec's decisions and stops, or
by a session; either way a review loop with a fresh reviewer each round follows before the merge.
