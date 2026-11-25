- **Sessions on Christian's host.** Their rules don't apply to a job (worktrees, the main checkout kept on master, the
  submit skill, memory), and the host's `local_state/` and `.local/` aren't here.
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
- **Don't state things as fact without verification,** in the result too. If no data supports a claim, say so, and
  don't invent evidence to make an argument sound stronger. When unsure, hedge: "I think", "I found no data on this".
  Never attribute a statement, question or interest to a person without a source the job read (an issue, a comment, a
  message, a commit).
- **Where another rule goes.** A rule for every job of the factory goes into runtime's `docker/workspace.md`; one for
  every job in this workspace, also one that isn't Shibui's (shell habits, how to state claims), into runtime's
  `conf/workspace.md`; one for interactive sessions in every repo into shibuihq's `WORKSPACE.md`, or, when it isn't
  Shibui's, into Christian's global `~/.claude/CLAUDE.md`, which only he edits. Christian decides which proposals to
  take.
