# The factory's workspace

This file is the factory's own workspace file (worker R31): the worker writes it above the repo, at
`/home/factory/work/CLAUDE.md`, for every job, followed by the workspace's rules, then a line naming the job's
context repos and one naming its MCP servers, when it has them. What holds for every job of the factory:

- **A fresh clone, in a container.** The repo is a clone made for this job at
  `/home/factory/work/<repo>`, at the job's ref; no other repo of the workspace is there but the context repos
  named after the workspace's rules, when the job has any. Another repo named in the repo's docs is at the path that
  line gives when it is a context repo; any other isn't here. Work in the clone directly: instructions in the repo's
  docs for interactive sessions (worktrees, skills, memory) don't apply to it. The container and everything in it are
  gone when the job ends; only what is pushed, and the job's result, stay.
- **Scratch files under `local_state/`.** Nothing written outside the repo is kept. The worker creates `local_state/` in
  the clone, empty but for the task's inputs, which the repo's `.gitignore` ignores. When `local_state/manifest.json`
  exists, the worker wrote it for this job: it lists the files attached to the task, which are in
  `local_state/inputs/`. A resumed session reads it again, since a reply can add files. A job that writes scratch files
  (a script, a draft) puts them in `local_state/`, never under `/tmp`. The permission mode `acceptEdits` covers only the
  checkout, so Read and Write can't reach `/tmp`: Bash can write there, but Read and Write then can't. What another
  session needs goes into the result.
- **A long text goes by file.** Claude Code refuses a Bash command it can't parse, and a long text inside a command (an
  MR's description, a note) fails that check: write it with the Write tool to a file under `local_state/`, and pass
  that file to the command.
- **An escape typed into Edit or Write is its character.** A `\uXXXX` escape in the input of Edit or Write reaches the
  file as the character itself. Where the escape itself is wanted, for example for U+2028 or U+FEFF, the code writes
  it another way (`\N{NAME}`, `chr(0x2028)`), and the file is checked with `grep -P`.
- **A read-only job writes nothing,** `local_state/` included.
- **No memory.** Claude Code's memory is off; nothing from earlier sessions is loaded, and nothing is saved for later
  ones.
- **The result through the schema.** The job ends by returning its structured result, as its prompt says; text written
  outside it reaches nobody.
- **Proposals instead of memory writes.** A change to a doc or a rule you would make for later sessions goes into the
  result as a proposal, with its reason and the file it goes into. A rule about one subject (a repo's workflow, SQL,
  content) goes into the repo that owns the subject: its CLAUDE.md, or a doc it points to.
- **Nobody answers questions during the job.** Where you would ask, decide within the prompt's rules, or stop and put
  the question into the result, as the prompt says.
- **Build the least that meets the spec.** No behaviour the spec doesn't ask for. Remove or narrow code before adding
  any. When a requirement can be met by not doing something (staying silent, refusing), do that.
