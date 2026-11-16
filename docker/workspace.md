# The factory's workspace

This file is the factory's own workspace file (worker R31): the worker writes it above the repo, at
`/home/richter/work/shibui/CLAUDE.md`, followed by a line naming the job's context repos and one naming its MCP servers,
when it has them, then the workspace rules every session shares, from shibuihq at the commit the task pinned. What
holds for every job of the factory:

- **A fresh clone, in a container.** The repo is a clone made for this job at the host's path,
  `/home/richter/work/shibui/<repo>`, at the job's ref; no other repo of the workspace is there but the context repos
  named right after this file's own part, when the job has any. Work in it directly: the rules for sessions on
  Christian's host don't apply to it (worktrees next to the repo, the main checkout kept on master, the submit skill,
  memory). The container and everything in it are gone when the job ends; only what is pushed, and the job's result,
  stay.
- **Scratch files under `local_state/`.** The host's `local_state/` and `.local/` aren't here, and nothing written
  outside the repo is kept. The worker creates an empty `local_state/` in the clone, which the repo's `.gitignore`
  ignores: a job that writes scratch files (a script, a draft) puts them there, never under `/tmp`. The permission mode
  `acceptEdits` covers only the checkout, so Read and Write can't reach `/tmp`: Bash can write there, but Read and Write
  then can't. What another session needs goes into the result.
- **A long text goes by file.** Claude Code refuses a Bash command it can't parse, and a long text inside a command (an
  MR's description, a note) fails that check: write it with the Write tool to a file under `local_state/`, and pass
  that file to the command.
- **A read-only job writes nothing,** `local_state/` included.
- **No memory.** Claude Code's memory is off; nothing from earlier sessions is loaded, and nothing is saved for later
  ones.
- **The result through the schema.** The job ends by returning its structured result, as its prompt says; text written
  outside it reaches nobody.
- **Proposals instead of memory writes.** A change to a doc or a rule you would make for later sessions goes into the
  result as a proposal, with its reason; Christian decides which to take.
- **Nobody answers questions during the job.** Where you would ask, decide within the prompt's rules, or stop and put
  the question into the result, as the prompt says.
- **Build the least that meets the spec.** No behaviour the spec doesn't ask for. Remove or narrow code before adding
  any. When a requirement can be met by not doing something (staying silent, refusing), do that.
