# The docs site

The public site at https://shibui-runtime.crichter.io/, built by Zensical from `website/docs/` (`zensical.toml`'s
`docs_dir`) with the theme overrides in `website/overrides/`: `home.html`, the landing page's template, `main.html`,
the fonts, and `assets/stylesheets/runtime.css`. `docs/` is the repo's own reference (DESIGN.md, the specs, RUNTIME.md)
and is not on the site; the pages link it on GitHub.

## What a page holds

- **Explanation, not rules.** The pages say what the factory is and how its parts work together, for someone who
  evaluates or uses it. The rules, the reasons and the operating steps stay in `docs/`, their one home
  (`docs/specs/README.md`, "Where each fact lives"). When a page and `docs/` disagree, `docs/` holds and the page is
  fixed.
- **Nothing that changes often.** No figure from the specs (caps, costs, time limits, the number of jobs at once), no
  model name in the prose, no requirement or decision number, and options only in a command example. Then a page
  changes only when a concept, a component or a resource is added, removed or renamed.
- **Lists of fields only in the Guides.** The Guides have two parts, as their index says. Setting up a factory: each
  guide walks through a file a deployment writes, built on the repository's examples that the tests check
  (`examples/workspaces/`, `examples/playbooks/`). Working with it: a task's text, Linear, and following and
  operating tasks. A guide may list a file's keys, a task's sections or a client's commands, each with one line on
  what it does; the rules of each stay in the specs, which the guide links. A change that adds, removes or renames
  a key of a playbook's or a template's front matter, or of a workspace's spec, updates its guide.
- **Only what is built.** Nothing planned, on a page or in the drawing.

## How a page is written

- **The pages describe; they never address the reader.** No "you" or "your", and no imperative outside a command
  example or a button. A sentence's subject is a part of the factory, a resource, or a role: a person, a client, a
  deployment.
- **Task and job in prose, the resources in code.** "Task" and "job" are what a person starts, follows and approves, as
  `srt`, Linear and the pull requests say. `PlaybookRun` and `FactoryJob`, always in backticks, appear only where the
  text is about the Kubernetes objects: `kubectl`, the operator, a status, an owner. A task is never a "run". The two
  pairs differ, as Concepts says: a task outlives its `PlaybookRun`, and a job can have several `FactoryJob` attempts.
- **Links to `docs/` go to GitHub,** `https://github.com/christianrichter/shibui-runtime/blob/master/docs/...`, since
  `docs/` is not on the site. A link to a section of the landing page is a plain relative URL (`../#security`): its
  sections are in `home.html`, and the build checks the anchors of Markdown pages only.
- **A `<placeholder>` outside backticks is raw HTML:** its text disappears, and `<template>` swallows the rest of the
  page. Write placeholders in backticks.
- **The drawing** is `website/docs/images/factory-architecture.excalidraw` and its export beside it, the `.svg`;
  DESIGN.md shows it too. Open the `.excalidraw` on excalidraw.com (menu, Open), edit it, save it back and export the
  SVG next to it.

## Before pushing

`make docs` builds the site into `site/`, and its output must say `No issues found`; `make docs-serve` previews it on
localhost:8000. No pull request builds the site: the docs workflow builds and publishes it on a push to master only.
