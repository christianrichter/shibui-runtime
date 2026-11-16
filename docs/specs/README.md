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
| How it was built: what was built when, the MRs, the runs, the costs | [HISTORY.md](../HISTORY.md) and the MR descriptions |

- **A spec stays true.** When an implementation has to deviate from its spec, the same MR changes the spec. A spec
  describes what is built or about to be built, never what was once planned.
- **Requirements have numbers,** and commits, tests and reviews cite them: "worker R9".
- **A decision is its rule, who decided it and when, and one line of why.** When it replaces an earlier decision, that
  line names the old one and why it was replaced ("reverses D4: …").
- **A number is never reused.** A replaced or removed item keeps its number as a one-line stub that names the date or
  the change that removed it, and where the rule lives now, if anywhere: "**D4** Replaced by D24 (Nov 13 2026).",
  "**O3** Answered: see R14.", "**R12** Removed (Nov 15 2026)."
- **A spec holds rules only.** Facts (measurements, costs, probe results, the integration runs' results) go to
  [HISTORY.md](../HISTORY.md), and setup done by hand to [RUNTIME.md](../RUNTIME.md). Stories go: how a decision came
  about, task and job IDs, who said what, which review round changed something; git and the MRs keep them. An item
  whose facts moved may say "(HISTORY.md)" in its why line.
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
   An answered check becomes a stub that points to the requirements holding the answer; what the probe found goes to
   HISTORY.md.
7. **Acceptance:** A1, A2, … are offline tests that run in CI; I1, I2, … are integration runs, by hand or in a test
   environment, each with what it must show. Their results go to HISTORY.md ("The integration runs' records").
8. **Stops:** when an implementing session stops and asks instead of deciding.

## The specs

A row's status is draft, agreed or implemented, with the day it was reached: for implemented, the day the spec's newest
part was built. A part counts as built when a change to the spec's code or its manifests landed, a removal included;
a change to docs alone moves no date. What was built when is in [HISTORY.md](../HISTORY.md) ("The specs, part by
part").

| Spec | Milestone | Status |
|---|---|---|
| [contracts.md](contracts.md) | every milestone, first used by M1; GAM-278 (the `tool_result` event); GAM-294 (x500 only: the broker's accounts); GAM-292 (a final message's own cost) | implemented, Nov 16 2026 |
| [worker.md](worker.md) | M1, GAM-212; M3 (the cancel, the workspace rules), GAM-214; GAM-253 (the principle in the workspace file); GAM-267 (the target repos in repos.toml, the build without clones or secret); GAM-268 (the context repos); GAM-270 (the MCP servers per target repo); GAM-273 (git's tokens through a credential helper, the redacted session); GAM-278 (the tool results in the events, every event redacted); GAM-281 (the OAuth token out of the setup, the image's dependencies from uv.lock, the whole command in the log); GAM-288 (one redactor, full clones, every artifact redacted); GAM-294 (x500 only: the worker as a Job only); GAM-292 (the own cost from the stream); GAM-296 (the image's login shell bash) | implemented, Nov 16 2026 |
| [store.md](store.md) | M2, GAM-213; M3 (migration 0002), GAM-214; migration 0003 (a job's own cost); M4 (migration 0004, a task's Linear issue; migration 0005, the Linear adapter's record); GAM-264 (limits per stint: migration 0006); GAM-275 (the Postgres side in CI); GAM-294 (x500 only: the StatefulSet `postgres`); GAM-292 (migration 0008: one typed trigger, the second runs' columns dropped) | implemented, Nov 16 2026 |
| [worker.md](worker.md) | M1, GAM-212; M3 (the cancel, the workspace rules), GAM-214; GAM-253 (the principle in the workspace file); GAM-267 (the target repos in repos.toml, the build without clones or secret); GAM-268 (the context repos); GAM-270 (the MCP servers per target repo); GAM-273 (git's tokens through a credential helper, the redacted session); GAM-278 (the tool results in the events, every event redacted); GAM-281 (the OAuth token out of the setup, the image's dependencies from uv.lock, the whole command in the log); GAM-294 (x500 only: the worker as a Job only); GAM-292 (the own cost from the stream); GAM-296 (the image's login shell bash) | implemented, Nov 16 2026 |
| [store.md](store.md) | M2, GAM-213; M3 (migration 0002), GAM-214; migration 0003 (a job's own cost); M4 (migration 0004, a task's Linear issue; migration 0005, the Linear adapter's record); GAM-264 (limits per stint: migration 0006); GAM-275 (the Postgres side in CI); GAM-294 (x500 only: the StatefulSet `postgres`); GAM-287 (the backends' bases, the memory backends as Postgres, the timeline's snapshot); GAM-291 (migration 0007: a column of the Linear record dropped); GAM-292 (migration 0008: one typed trigger, the second runs' columns dropped) | implemented, Nov 16 2026 |
| [api.md](api.md) | M2, GAM-213; M3 (playbooks, decisions), GAM-214; M4 (a task's Linear issue); GAM-294 (x500 only: the Deployment `api`); GAM-291 (writes repeated with a client-chosen `request_id`); GAM-292 (no second run in the checks and the job view) | implemented, Nov 16 2026 |
| [orchestrator.md](orchestrator.md) | M2, GAM-213; M3 (the router, the guards), GAM-214; M4 (a task's Linear issue); GAM-264 (limits per stint); GAM-281 (the ready file); GAM-294 (x500 only: R13's question, the StatefulSet `orchestrator`); GAM-290 (the router's model a constant); GAM-292 (one typed trigger, one attempt function, the own cost from the stream, no second-run tracking) | implemented, Nov 16 2026 |
| [starter.md](starter.md) | M2, GAM-213; GAM-281 (a failed launch pauses, the ready file); GAM-294 (the k8s backend only); GAM-289 (finished Jobs left to a TTL) | implemented, Nov 15 2026 |
| [clients.md](clients.md) | M2, GAM-213; M3 (playbooks, `srt replay`), GAM-214; M4 (a task's Linear issue); GAM-264 (limits per stint: `srt replay`'s `left`); GAM-278 (a tool's result in the stream); GAM-294 (x500 only: the token's file); GAM-290 (`srt replay`'s default model); GAM-292 (`srt replay` through the orchestrator's attempt); GAM-293 (one stream loop, the detail pane's Markdown through Rich, Textual's own quit) | implemented, Nov 16 2026 |
| [playbooks.md](playbooks.md) | M3, GAM-214; M4 (a task's Linear issue); GAM-247 (the review loop's prose stop, test gaps); GAM-253 (build the least that meets the spec); GAM-264 (limits per stint); GAM-270 (the repo's MCP servers in every job); GAM-277 (a plan's questions written out in its summary); GAM-290 (one home per rule, the tests by property, drafts by title, review's narrow deny list and the approved plan); GAM-292 (plan resumes its own newest session on every decision) | implemented, Nov 16 2026 |
| [linear.md](linear.md) | M4, GAM-203; GAM-265 (a reply to an ended task, `/new`); GAM-294 (x500 only: the StatefulSet `linear`, the Funnel Ingress); GAM-291 (writes to the API repeated with their ID, a prompt that keeps failing set aside, the review's cleanups) | implemented, Nov 16 2026 |
| [k8s.md](k8s.md) | M5, GAM-206; with M5's parts of api.md, clients.md, linear.md, orchestrator.md, starter.md, store.md and worker.md, named in each one's Milestone line; GAM-281 (the orchestrator's and the starter's readiness); GAM-294 (the factory on x500 only, D30; A2's direct checks); GAM-289 (the Secrets and the deploy made simpler, D31, D32) | implemented, Nov 15 2026 |
| the 5950x pool | M6 | its Linear issue only, for now |

## Implementing a spec

A spec is implemented by the factory, as a `software-change` task whose text carries the spec's decisions and stops, or
by a session; either way a review loop with a fresh reviewer each round follows before the merge.
