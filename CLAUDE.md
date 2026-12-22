# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Project Overview

runtime (older docs: shibui-runtime) is the software factory: headless Claude Code jobs, one per container, started
by its operator as Kubernetes Jobs, with their sessions and artifacts in S3, ending in MRs for a person to review. A Haiku router picks
each task's next step from a playbook's rules, and guards in code check every pick; the Linear adapter turns an issue
delegated to the factory into a task.

- [docs/OVERVIEW.md](docs/OVERVIEW.md): how it works, in short: the parts, a task, what you type.
- [docs/DESIGN.md](docs/DESIGN.md): why, and how the parts fit; its "Milestones" table holds each milestone's state.
- [docs/specs/](docs/specs/README.md): what each part does, one spec per component; the README holds the rules and each
  spec's status.
- [docs/RUNTIME.md](docs/RUNTIME.md): the image, the env files, the Linear adapter's setup, adding a target repo, the
  MCP catalog, the Secrets, applying the resources' definitions, a deployment's playbooks and workspaces, CI and the
  published image and chart.

## Working conventions

- **Worktrees.** A worktree Claude Code creates gets the env files `.worktreeinclude` lists; run `make init` there
  first.
- **Run `make check` before pushing:** a branch's pull request runs it as CI's `test` job (`.github/workflows/ci.yml`);
  a push alone doesn't. Check the branch's checks are green before asking for a merge (`gh pr checks <branch>`, or
  `gh run list --branch <branch>`); merge only on green checks.
- **A change under `operator/` runs `make operator-check` before pushing:** CI's `operator` job runs it (operator D16,
  D19), with the JDK 25 on `PATH` (the image's, worker D44). A change to the classes of the `FactoryJob`, `JobResult`,
  `PlaybookRun`, `RunMessage`, `Playbook` or `Workspace` resource runs `make operator-crd` and commits the definitions
  it writes into `charts/factory/crds/`; `make operator-check` fails while one is stale (operator R22). Its first run in
  a job's container downloads and compiles everything (6 min 38 s on Dec 18 2026, 7 s run again), and a foreground
  command ends after 10 minutes at most, so a job runs it once, early.
- **The suite stays offline:** no S3 or network; the tests use the fakes in `tests/factory_fakes.py` (a stub
  `claude`, S3, git). The Postgres side runs against CI's service, or a database given by hand
  (`tests/CLAUDE.md`), through `tests/factory_pg.py`.
- **PR titles.** GitHub's squash commit takes the PR title, so PR titles are plain imperatives without a
  `fix:`/`feat:` prefix.
- **Specs.** `docs/specs/README.md` holds the rules: one home per fact, requirements cited by number in code, tests and
  commits ("worker R9"), and a change that deviates from a spec changes it in the same MR. A test's docstring cites
  the spec's number (for example "playbooks D22") instead of restating the rule, so that a later change to the spec
  can't leave the test describing the old rule. A spec line that only gives a number to a rule the code already
  follows, or the task's spec already states, so that a test can cite it, changes no rule. A factory job adds such a
  line and names it in the MR's description: it isn't a change the task's spec doesn't describe, even where that spec
  says the specs change only as it lists. The contracts are code (`factory/contracts.py`); `make schemas` regenerates
  `docs/specs/schemas/`, and a test fails when they are stale.
- **The docs site.** Its pages, in `website/docs/`, explain the factory to the public and follow `website/CLAUDE.md`;
  `docs/` stays the one home of every rule. A change that adds, removes or renames a concept, a component, a custom
  resource, or a key of a playbook's or a template's front matter or of a workspace's spec, updates the page that names
  it in the same MR.
- **Jobs run the image, not this checkout.** The package and the `docker/*.json` configs reach the factory worker only
  in a built image: CI's build of a merged commit, which a deployment installs with the chart; no workspace is in it: a
  deployment's workspaces are `Workspace` resources it applies (k8s D52, D54), and its playbooks are `Playbook`
  resources it applies (playbooks D61). Each job clones its own repo afresh, at its ref (worker R9).
- **The repos a job can target are its workspaces' targets.** A deployment's workspaces are `Workspace` resources it
  applies, each with its target repos, its context repos, its MCP catalog and its rules, in the format
  `examples/workspaces/example.yaml` documents (operator R37), a repo a target of one workspace at most. The
  orchestrator and the API take a repo from its `Workspace` alone (orchestrator R70, api R34), the Linear adapter asks
  the API's `GET /repos` (linear D33), and a job carries its part of its `Workspace` in its spec, from which its worker
  takes all of it, reading no conf file (worker R43, D54). The tests run against the fixture workspace
  `tests/fixtures/factory/conf/`: its `Workspace` file in `workspaces/` and its playbook `playbooks/sample`
  (`tests/__init__.py`). Adding one: [docs/RUNTIME.md](docs/RUNTIME.md) ("Adding a target repo"). Each target repo
  keeps a `make init` target, which the worker runs in every job's clone.

## Repository layout

```
src/shibui_runtime/factory/  The factory (Python, src-layout, hatchling)
tests/                       test_factory_*.py, the fakes and helpers, fixtures/factory/conf/ (the fixture workspace)
playbooks/                   The built-in playbooks: question, job, software-change, small-change, test-flow,
                             test-guards (playbooks.md); the chart installs question, job, software-change and
                             small-change from it (k8s D51)
examples/                    values.yaml, an example values file for the chart (k8s D35), workspaces/example.yaml,
                             an example `Workspace` (clients D23), and its example playbook, playbooks/summarize/;
                             only the tests read them, and the image doesn't copy them
docker/                      claude.json (the onboarding state), settings.json (worker D16), workspace.md (the
                             factory's, above every job's repo, R31)
operator/                    The operator (Java 25, Gradle, JOSDK on fabric8; docs/specs/operator.md): the FactoryJob,
                             JobResult, PlaybookRun, RunMessage, Playbook and Workspace resources' classes, its four
                             reconcilers, the sync call's, the run call's, the playbook call's and the workspace call's
                             classes generated from docs/specs/schemas/, the versions in gradle/libs.versions.toml, the
                             locks and gradle/verification-metadata.xml
charts/factory/              The factory's Helm chart, what a deployment installs (docs/specs/k8s.md D35); crds/, the
                             definitions of FactoryJob, JobResult, PlaybookRun, RunMessage, Playbook and Workspace,
                             generated from the operator's classes (`make operator-crd`); playbooks, a link to the
                             repo's playbooks/, and .helmignore, which leaves out test-flow and test-guards (k8s D51)
docs/                        DESIGN.md, OVERVIEW.md, specs/, RUNTIME.md ("Project Overview"): the repo's own reference,
                             not on the docs site
zensical.toml, website/      The docs site (Zensical), at https://shibui-runtime.crichter.io/: its config; in
                             website/docs/ its pages (index.md, the landing page; how-it-works.md, concepts/,
                             guides/, architecture.md) and their images, the drawing among them; in
                             website/overrides/ the landing page's template, the theme overrides and the stylesheet;
                             website/CLAUDE.md, the pages' rules
Dockerfile, .dockerignore    The image
Makefile                     The commands (below)
.github/workflows/           ci.yml, CI: the checks, and on master the image, the chart and the deploy's trigger (k8s
                             D37); docs.yml, on master the docs site's build and publishing (k8s D38); cleanup.yml,
                             weekly and by hand the deletion of the images' versions no one needs (k8s D55)
src/CLAUDE.md, tests/CLAUDE.md, charts/CLAUDE.md
                             The package's module map and import rule; the tests' helpers and the Postgres side; the
                             chart
.claude/rules/               build-and-ci.md (CI, the image, the tools' versions)
.worktreeinclude             The env files a worktree gets ("Working conventions")
```

Each package's spec names its modules in its **Code** line. A folder's `CLAUDE.md` loads when a session reads or edits
a file in that folder, and a rule in `.claude/rules/` when it reads or edits a file its `paths:` names; read either by
path when a task needs it before that. Factory jobs may edit the folders' CLAUDE.md files, but not the rules: Claude
Code refuses edits under `.claude/`, so a rule's change goes into the MR's description for Christian to push.

## Development Commands

```bash
make init                   # = uv sync (runtime deps + the dev group: pytest/ruff/mypy)
make lint                   # ruff check src tests
make format                 # ruff format src tests
make typecheck              # mypy src
make test                   # pytest (coverage on by default), JUnit + coverage XML into reports/
uv run pytest -vv <files>   # some tests: pytest's options hold -q, so -vv names each skipped test
make format-check           # ruff format --check src tests
make lock-check             # uv.lock up to date with pyproject.toml
make check                  # what the CI test job runs: lock-check init lint format-check typecheck test
make schemas                # docs/specs/schemas/ from factory/contracts.py (a test fails when they are stale)
make operator-check         # the CI operator job: ./gradlew check in operator/ (tests, static checks, the CRDs)
make operator-format        # the operator's Java formatted (Spotless, palantir-java-format)
make operator-crd           # charts/factory/crds/ from the operator's classes (make operator-check fails when stale)
uv run srt conf check examples/  # a workspace's Workspace files and playbooks checked as the factory reads them (R2)
make build                  # the factory's image: shibui-runtime + christianrichter/shibui-runtime:<commit> (Docker)
make operator-build         # the operator's image (operator/Dockerfile), tagged as make build tags its own (Docker)
                            # no Docker in a job: both run in CI or on a host; its PR first builds a changed Dockerfile
make operator-upload        # pushes it to ghcr.io/christianrichter/shibui-runtime-operator:<commit> (CI's login)
make docs                   # the docs site into site/ (zensical.toml; the docs group, not in make init; docs.yml)
                            # run before pushing website/ or zensical.toml; its output must say No issues found
                            # no PR builds the site (docs.yml: a push to master only), and a dead link fails no build
make docs-serve             # the docs site's preview on localhost:8000
```

The test suite needs `helm` and `jq` on PATH (`test_factory_k8s.py` renders the chart with `helm template`, and runs
CI's step "Build the image", which reads the event's payload with `jq`). The chart's notes, with where a deployment's
Secrets are made: `charts/CLAUDE.md`.

## Running the factory

A deployment installs the chart `charts/factory/` with its values, `helm upgrade --install -n <namespace>` (k8s D35;
`examples/values.yaml` is an example). `srt`: [docs/OVERVIEW.md](docs/OVERVIEW.md) ("What you type"). The
record is Postgres's database `factory`, user `factory`, the password `docker/.env`'s `FACTORY_POSTGRES_PASSWORD`
(store R23). A job's record in S3: its artifacts (`prompt.md`, `context.json`, `result.json`, `stderr.log`,
`stream.jsonl`) under `artifacts/<task id>/<job id>/`, its transcript under `sessions/` (`artifact_key`, `session_key`
in `factory/contracts.py`). Never export the API's token: an exported token would be in the environment of every
Claude Code session started from that shell (clients D14).

## What a job loads

A job is a headless `claude -p` session in a fresh clone of its repo, at `/home/factory/work/<repo>` (worker D7). It
loads ([docs/specs/worker.md](docs/specs/worker.md) R10, R14, R15, R33, R35):

- the repo's committed CLAUDE.md and, above it, the factory's workspace file `/home/factory/work/CLAUDE.md`,
  which the worker writes for every job (R31, D21): `docker/workspace.md`, then the workspace's rules, the spec's
  `workspace.rules` (R43), then a line naming the job's context repos and one naming its MCP servers, when it has them.
  Not the host's workspace file (D12). Any other `CLAUDE.md`, `CLAUDE.local.md`, `.claude/CLAUDE.md` or
  `.claude/rules/` above the repo fails the job (R10);
- no memory (`CLAUDE_CODE_DISABLE_AUTO_MEMORY=1`, D5) and nothing from the host: no mounts;
- no repo hooks (`--settings` with `disableAllHooks`, D14) and no repo `.mcp.json` (`--strict-mcp-config`); only the
  MCP servers its tool policy names, their entries from the spec's `workspace.mcp_servers` (R43, D15);
- none of the repo's Claude Code configuration: a sparse checkout keeps only `rules/` and `CLAUDE.md` of every
  `.claude/` folder, at any depth, and leaves out a symlink named `.claude` and the root `.mcp.json` (R35, D37);
- its repo's context repos (the spec's `workspace.context`, R33, R43, D30), cloned at master beside the repo: the same
  `--settings` JSON lists them as `permissions.additionalDirectories`, so the job reads them, and denies `Edit` under
  them, and they have no push URL. Not `--add-dir`, so nothing of them loads: no CLAUDE.md, rules, skills, commands,
  agents, settings or hooks;
- no plugin its image installs (D26), and the image's `docker/settings.json`: max effort unless the job sets `effort`
  (D16);
- its prompt on stdin, and its result schema as `--json-schema` (D2).

A rule a job must follow goes where the job loads it: a rule for one target repo in that repo's CLAUDE.md; one for
every job of the factory in `docker/workspace.md`; one for every job of one workspace in its rules (`spec.rules` of its
`Workspace`).

## Code Style

Single quotes, 120 char lines, ruff lint+format (force-single-line imports), mypy with `disallow_untyped_defs`.

The operator's Java: palantir-java-format at 120 columns (Spotless, `make operator-format`), javac's `-Xlint:all
-Werror` and Error Prone with its default checks (operator D19).
