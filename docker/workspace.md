# The factory's workspace

This file is the factory's own workspace file (worker R31): the worker writes it above the repo, at
`/home/richter/work/shibui/CLAUDE.md`, for every job, followed by a line naming the job's context repos and one naming
its MCP servers, when it has them. What holds for every job of the factory:

- **A fresh clone, in a container.** The repo is a clone made for this job at the host's path,
  `/home/richter/work/shibui/<repo>`, at the job's ref; no other repo of the workspace is there but the context repos
  named right after this file's own part, when the job has any. Work in it directly: the rules for sessions on
  Christian's host don't apply to it (worktrees, the main checkout kept on master, the submit skill,
  memory). The container and everything in it are gone when the job ends; only what is pushed, and the job's result,
  stay.
- **Scratch files under `local_state/`.** The host's `local_state/` and `.local/` aren't here, and nothing written
  outside the repo is kept. The worker creates `local_state/` in the clone, empty but for the task's inputs, which the
  repo's `.gitignore` ignores. When `local_state/manifest.json` exists, the worker wrote it for this job: it lists the
  files attached to the task, which are in `local_state/inputs/`. A resumed session reads it again, since a reply can
  add files. A job that writes scratch files (a script, a draft) puts them in `local_state/`, never under `/tmp`. The
  permission mode `acceptEdits` covers only the checkout, so Read and Write can't reach `/tmp`: Bash can write there,
  but Read and Write then can't. What another session needs goes into the result.
- **A long text goes by file.** Claude Code refuses a Bash command it can't parse, and a long text inside a command (an
  MR's description, a note) fails that check: write it with the Write tool to a file under `local_state/`, and pass
  that file to the command.
- **`uv run <tool>`, never the bare tool.** No virtual environment is active in the job's shell. A Python repo's tools
  run through its make targets (its CLAUDE.md lists them), and anything without a target (one test file, `ruff check
  --fix`, a CLI) as `uv run <tool>`, which uses the `.venv` that `make init` made in the clone.
- **A pipeline returns its last command's exit code,** so `<check> | tail` succeeds when the check fails: check
  `${PIPESTATUS[0]}` or use `set -o pipefail`. Don't trim the output of a linter, a type check or the tests with
  `head` or `tail` before you've seen their errors.
- **`pgrep -f` and `pkill -f` match their own shell.** A Bash call runs as one string, so the shell's command line
  holds the pattern: `pkill -f` kills that shell, and `until ! pgrep -f ...` never ends. A quoted bracket (`'[g]ame'`)
  helps only if the same command doesn't also name the script. To wait for a process, start it with
  `run_in_background`, or have it write a done file and wait on that. To stop one, use its pid: `$!`, or `pgrep` in a
  separate call, then `kill <pid>`.
- **A read-only job writes nothing,** `local_state/` included.
- **No memory.** Claude Code's memory is off; nothing from earlier sessions is loaded, and nothing is saved for later
  ones.
- **The result through the schema.** The job ends by returning its structured result, as its prompt says; text written
  outside it reaches nobody.
- **Don't state things as fact without verification,** in the result too. If no data supports a claim, say so, and
  don't invent evidence to make an argument sound stronger. When unsure, hedge: "I think", "I found no data on this".
  Never attribute a statement, question or interest to a person without a source the job read (an issue, a comment, a
  message, a commit).
- **Proposals instead of memory writes.** A change to a doc or a rule you would make for later sessions goes into the
  result as a proposal, with its reason and the file it goes into; Christian decides which to take. A rule about one
  subject (a repo's workflow, SQL, content) goes into the repo that owns the subject: its CLAUDE.md, or a doc it points
  to. Any other rule for factory jobs goes into runtime's `docker/workspace.md`, also one that isn't Shibui's (shell
  habits, how to state claims), since no other file reaches every job. One for interactive sessions in every repo goes
  into shibuihq's `WORKSPACE.md`, or, when it isn't Shibui's, into Christian's global `~/.claude/CLAUDE.md`, which only
  he edits.
- **Nobody answers questions during the job.** Where you would ask, decide within the prompt's rules, or stop and put
  the question into the result, as the prompt says.
- **Build the least that meets the spec.** No behaviour the spec doesn't ask for. Remove or narrow code before adding
  any. When a requirement can be met by not doing something (staying silent, refusing), do that.
