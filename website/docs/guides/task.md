# Writing a task

A task's text is the title and description of a Linear issue, or the text given to `srt submit`. A job reads the
text, the files attached to the task, its repo and its context repos; it reads no memory, no database and no Linear.
So every fact, decision and piece of data the work needs is in the text or in an attached file.

## Choosing the playbook

The playbook decides what becomes of the text:

| Playbook | What the text becomes | Chosen by |
|---|---|---|
| `question` | A question, answered read-only from the repo | Default for `srt submit` |
| `software-change` | The source of a spec: `shape` writes the spec from the text, asks what the text leaves open, and a person approves the spec before anything is planned | Default for a Linear issue |
| `small-change` | The spec itself: `implement` works from the text as it stands, and stops and asks where the text leaves a decision open | Named with `srt submit`, or the label `playbook:small-change` |

Between the two playbooks for a change, what decides is whether the text leaves anything to decide, not the size of
the change. A text that settles every decision and says exactly what to change suits `small-change`, where a spec and
a plan would only repeat it. A text that leaves a design open, or a default that only the code can settle, takes
`software-change`.

## The sections

The text of a change has these sections, in this order:

| Section | What it holds |
|---|---|
| The task | A paragraph: what is to change, and why |
| Decisions | Each decision the change needs, numbered, with its answer |
| The changes | What must change, part by part: the code, the docs, the tests |
| Not in scope | What a neighbouring change could take along, and this one doesn't |
| The bar | What "done" means: the checks that pass, what can be seen to work, what stays as it is |
| Stops | When a job stops and asks instead of deciding, each as "condition: stop and say what" |
| Agent notes | At the end: where to look in the code, such as the files and functions involved and how similar code does it today |

**Under `software-change`,** `shape` turns The task, Decisions, Not in scope, The bar and Stops into the spec's
sections of the same names, and carries each item of The changes into the spec, under Decisions or as a list of its
own. It adds one section the text doesn't have, Left to the plan: the open questions about how the change is built,
which the plan answers. The later jobs see only the spec, so the Agent notes reach `shape` alone, and a fact the plan
needs belongs in The changes.

**Under `small-change`,** the text is the spec: the jobs that write, review and fix the code read all of it, the Agent
notes too.

## What makes a text work

- **What, not how.** Decisions and The changes say what must be true afterwards: behaviour that a person or another
  component relies on, an interface, a refusal, a doc that changes. How the change is built is left to the plan,
  unless a person decided it.
- **The defaults settled first.** A decision left for `shape` to confirm comes back as one of its questions, and the
  task waits for the answer. A text that writes each decision as made goes on without that stop. A default stays open
  only where settling it needs the code that `shape` reads.
- **Names, not line numbers.** The changes and the Agent notes name files, functions and other symbols. Line numbers
  move with every merged change, and a job finds a name by searching the code.
- **Stops for what can't be known in advance:** a precondition that may not hold, an assumption the text couldn't
  check, scope beyond what is listed, data or access the job lacks, and a decision only a person makes. The last stop
  is always the same one:

    > A change the spec doesn't describe: stop and ask. A line this change makes untrue, because it restates or cites
    > what changes, isn't such a change: update it and name it in the MR's description.

- **No other issue's ID.** The text names no Linear issue but the task's own, and names other issues in words. Before
  a task completes, the merge-request guard checks the branch, title and description that a job reports for the merge
  request, against the Linear team keys the deployment sets. An ID of another issue there refuses the completion, and
  a fix job removes it. A task started with `srt submit` has no issue of its own, so for it every such ID is refused.

## Files

A task takes files that the text can't carry, such as a log, a screenshot, a PDF or a data extract. `srt submit` and
`srt reply` attach them:

```bash
srt submit web-app "$(cat task.md)" --playbook small-change --attach crash.log
srt reply <task id> "The log of the second try" --attach second.log
```

From Linear, a file uploaded into the issue's description, or into the agent chat, goes with the task or with the
reply. Every job of the task finds the files in `local_state/inputs/` of its clone, listed in
`local_state/manifest.json`, and the files of a reply reach every job that starts after it. `srt show` lists each
message's files.

## An example

The text of GAM-503, the task that [How it works](../how-it-works.md) follows, which added a repo filter to `srt tasks`
with `software-change`. It left `shape` nothing to ask: the spec was approved as written. Its decisions name who made
them, a convention of the workspace it came from. In Linear its Agent notes were a collapsed section; here they are a
heading, as `srt submit` would take them.

??? example "GAM-503's text"

    ```markdown
    # Runtime: srt tasks --repo and GET /tasks?repo= list one repo's tasks

    ## The task

    `srt tasks` lists the tasks of every repo, and a factory serves several repos,
    so one repo's tasks are found only by reading past the others. The API's
    `GET /tasks` gets a `repo` filter, and `srt tasks` a `--repo` option that sends
    it.

    ## Decisions

    1. The filter matches the task's repo name exactly, the name `GET /tasks`
       returns as `repo` (such as `runtime`). It is repeatable, like `state`: a task
       matches when its repo is any of the names given. It combines with `state` and
       `id_prefix` as those combine now: a task is listed only when every filter
       given holds. Christian's (Dec 22 2026).
    2. A name is not checked: a name that no workspace holds, or no task has, gets
       200 and an empty list. The route reads no workspace, so a task whose repo has
       since left its workspace stays listable. Christian's (Dec 22 2026).
    3. No migration and no new index: the filter is one more condition in the query
       `state` already filters. Christian's (Dec 22 2026).
    4. `srt tasks --repo <name>` is repeatable, like `--state`, without `choices`:
       `srt` doesn't know the repos. Christian's (Dec 22 2026).

    ## The changes

    - The store: `list_tasks` in `store/base.py`, `store/memory.py` and
      `store/postgres.py` takes the repo names as it takes `states`, and filters by
      them.
    - The API: the route `list_tasks` in `api/app.py` takes `repo`, a repeatable
      query parameter like `state`, and passes it to the store.
    - The client: `ApiClient.tasks` in `api_client.py` takes the repo names and
      sends each as a `repo` parameter.
    - `srt`: the parser of `tasks` in `client/cli.py` gets `--repo` (repeatable),
      which `Cli.tasks` passes on; the module docstring's usage line of `srt tasks`
      shows it.
    - The specs: api.md R7 names `repo` (repeatable) among the filters of
      `GET /tasks`; clients.md R2's line for `srt tasks` shows `[--repo <name>]...`.
    - The tests: the store's (`tests/test_factory_store.py`, beside the asserts on
      `id_prefix` and `states`), the API's (`tests/test_factory_api.py`), `srt`'s
      (`tests/test_factory_srt.py`), and the fake API (`FakeApi` in
      `tests/factory_client_api.py`) honours `repo`, its docstring's line for
      `tasks` saying so.

    ## Not in scope

    - Any other filter (playbook, workspace, source), and prefix or pattern matching
      on the repo.
    - Checking a name against the workspaces, and `GET /repos`.
    - The Linear adapter: its call of `GET /tasks` in `linear/timeline.py` stays as
      it is.
    - `srt show`, `srt follow` and the other commands.

    ## The bar

    - `make check` passes.
    - `GET /tasks?repo=a&repo=b` lists the tasks of both repos and of no other,
      newest first; with `state` as well, only those of the given states;
      `GET /tasks?repo=` and a name no task has get 200 and `[]`.
    - `srt tasks --repo runtime --repo gamble` sends `repo=runtime` and
      `repo=gamble`; `srt tasks` without `--repo` sends no `repo`.
    - `git grep -n "srt tasks \[" -- docs src`: each match shows
      `[--repo <name>]...`.
    - After the deploy (Christian): `srt tasks --repo runtime` against x500 lists
      runtime's tasks alone.

    ## Stops

    - A caller of `list_tasks` or `ApiClient.tasks` that The changes don't name and
      that would have to change: stop and name it.
    - The filter turns out to need a migration or an index to be correct: stop and
      say why.
    - A change the spec doesn't describe: stop and ask. A line this change makes
      untrue, because it restates or cites what changes, isn't such a change: update
      it and name it in the MR's description.

    ## Agent notes

    - `list_tasks` in `store/postgres.py` filters `state` with
      `cardinality(...) = 0 OR state = ANY(...)`; the repo's condition can take the
      same form. `store/memory.py` filters the same way in Python.
    - `ApiClient.tasks` builds its query as a list of pairs, so a repeated `repo` is
      one pair per name, as `state` is.
    - The test of `srt tasks` asserts the request's path with its query string
      (`fake.requests`), so it shows the parameters' order.
    - `ApiClient.resolve` calls `ApiClient.tasks` with `id_prefix`, and the Linear
      adapter's timeline with `limit`; neither passes a repo.
    ```

The full rules for a task's text are in the
[overview's "Writing a task"](https://github.com/christianrichter/shibui-runtime/blob/master/docs/OVERVIEW.md#writing-a-task),
and how `shape` turns a text into a spec is in
[its prompt](https://github.com/christianrichter/shibui-runtime/blob/master/playbooks/software-change/shape.md).
