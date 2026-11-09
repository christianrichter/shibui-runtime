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
| A spec's status | The table below; the spec's header says it in a line |
| How it was built: the MRs, the runs, the costs | [HISTORY.md](../HISTORY.md) and the MR descriptions |

- **A spec stays true.** When an implementation has to deviate from its spec, the same MR changes the spec. A spec
  describes what is built or about to be built, never what was once planned.
- **Requirements have numbers,** and commits, tests and reviews cite them: "worker R9".
- **A spec is written when its milestone is next,** not earlier, so what the previous milestone taught goes into it.
- **A fresh session checks a new spec** before its implementation starts: against DESIGN.md, the contracts and the
  other specs, for contradictions, open decisions and requirements that can't be tested. Not for style.

## The template

Every spec has these sections. The task, the decisions, what is not in scope and the stops are also parts of the spec
that the `software-change` playbook's `shape` job writes ([playbooks.md](playbooks.md)).

1. **Header:** the milestone, the Linear issue, the status (draft, agreed, implemented) and its date, the code it
   governs.
2. **The task:** a paragraph.
3. **Decisions:** D1, D2, …, each with who decided it and when. A decision taken while implementing is added here
   and marked as such.
4. **Requirements:** R1, R2, …, each one testable.
5. **Not in scope.**
6. **Open checks:** O1, O2, …: what isn't known yet, how to find out, and which requirements the answer can change.
7. **Acceptance:** A1, A2, … are offline tests that run in CI; I1, I2, … are integration runs, by hand or in a test
   environment, each with what it must show.
8. **Stops:** when an implementing session stops and asks instead of deciding.

## The specs

| Spec | Milestone | Status |
|---|---|---|
| [contracts.md](contracts.md) | every milestone, first used by M1 | implemented, Nov 2 2026; D7 to D9 Nov 3 2026; D10 Nov 4 2026; D11 and D12 Nov 5 2026 |
| [worker.md](worker.md) | M1, GAM-212; M3 (the cancel, the workspace rules), GAM-214 | implemented, Nov 2 2026; M3's part Nov 3 2026; D24 and D25 Nov 5 2026; D26 Nov 6 2026 |
| [store.md](store.md) | M2, GAM-213; M3 (migration 0002), GAM-214; migration 0003 (a job's own cost); M4 (migration 0004, a task's Linear issue; migration 0005, the Linear adapter's record) | implemented, Nov 2 2026; 0002 Nov 3 2026; 0003 Nov 4 2026; 0004 Nov 6 2026; 0005 Nov 7 2026 |
| [api.md](api.md) | M2, GAM-213; M3 (playbooks, decisions), GAM-214; M4 (a task's Linear issue) | implemented, Nov 2 2026; M3's part Nov 3 2026; R20 and D2's additions Nov 5 2026; M4's `linear_issue` and `source` `linear` Nov 6 2026 |
| [orchestrator.md](orchestrator.md) | M2, GAM-213; M3 (the router, the guards), GAM-214; M4 (a task's Linear issue) | implemented, Nov 2 2026; M3's part Nov 3 2026; D30, D31 and the trigger's rendering Nov 4 2026; R1's additions Nov 5 2026; the task's own issue in R36 Nov 6 2026 |
| [starter.md](starter.md) | M2, GAM-213 | implemented, Nov 2 2026; D7 and R9a Nov 5 2026 |
| [clients.md](clients.md) | M2, GAM-213; M3 (playbooks, `srt replay`), GAM-214; M4 (a task's Linear issue) | implemented, Nov 2 2026; M3's part Nov 3 2026; the TUI's shutdown and the replay cut Nov 4 2026; the issue in `srt show` Nov 6 2026; the TUI's Markdown detail pane Nov 8 2026 |
| [playbooks.md](playbooks.md) | M3, GAM-214; M4 (a task's Linear issue) | implemented, Nov 3 2026; D18 to D27 Nov 4 2026; D28 to D30 Nov 5 2026; D31 to D34 Nov 6 2026; plan's resume after a reply (D18) shown in a hand run Nov 5 2026 |
| [linear.md](linear.md) | M4, GAM-203 | agreed, Nov 6 2026; R39 to R44 implemented Nov 6 2026; R24, R25, R27 and R38, and R26's hold, Nov 7 2026; O4 and O5 answered Nov 8 2026; R1 to R13, R15 to R23, R35 to R37 and R45 to R47 (the service, its webhook, the prompts and the sweep) Nov 8 2026; R28 to R32 and R34 (the pass) Nov 9 2026; R21's refused start (the wait for a repo ends), and the pass's and the prompts' cleanups, Nov 9 2026; integration runs I1 to I8 passed Nov 9 2026; D21 (a typed `/stop`, the Stop option), D22 (a released reply closes its session again), Nov 9 2026 |
| x500, the 5950x pool | M5, M6 | Linear issues only, for now |

## Implementing a spec

A spec is implemented by the factory, as a `software-change` task whose text carries the spec's decisions and stops, or
by a session; either way a review loop with a fresh reviewer each round follows before the merge.
