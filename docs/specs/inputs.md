# Inputs

- **Milestone:** none; Linear GAM-231.
- **Status:** its row in [README.md](README.md) ("The specs").
- **Code:** the [API](api.md) (`api/`, `api_models.py`), the [store](store.md) (migration `0010_inputs.sql`), the
  [contracts](contracts.md) (`InputFile`, `ClaudeJob.inputs`, `input_key`), the render and the router's input
  ([playbooks](playbooks.md), [orchestrator](orchestrator.md)), software-change's `playbook.md`, the
  [worker](worker.md) (`worker/job.py`, `storage.py`), `srt` ([clients](clients.md)), the [Linear adapter](linear.md)
  (`linear/`), `docker/workspace.md` and `k8s/base/api.yaml`. This spec is the one home of the inputs' rules (D13):
  the docs of those parts point here where they would otherwise say something else, as found when it was agreed:
  - [api](api.md) D5, [api](api.md) D9, [api](api.md) R1's variables, [api](api.md) R4's and [api](api.md) R9's
    fields, [api](api.md) R6's and [api](api.md) R9's writes, [api](api.md) R8's messages, [api](api.md) R21's
    Deployment, and its Not in scope "S3" and its Stops;
  - [store](store.md) R11's foreign keys, [store](store.md) R13, [store](store.md) R26's list of the foreign keys the
    memory store checks, and a requirement for migration 0010 that points to R8, as [store](store.md) R22 points to
    [linear](linear.md) R38;
  - [contracts](contracts.md) R5's keys; [playbooks](playbooks.md) R8's job spec and [playbooks](playbooks.md) D26;
    [orchestrator](orchestrator.md) R31's input;
  - [worker](worker.md) R9's order, [worker](worker.md) R13's `context.json` and [worker](worker.md) R31's list of the
    workspace file's content;
  - [clients](clients.md) R2's commands and [clients](clients.md) D15's timeouts of a request;
  - [k8s](k8s.md) R9's `factory-env-docker` ("for the workers' `envFrom`") and [k8s](k8s.md) R10's row for `api`,
    which gains R2's three keys of that Secret;
  - [linear](linear.md) D1's and [linear](linear.md) R15's 10 seconds, [linear](linear.md) R7's 5 seconds,
    [linear](linear.md) D15's "up to 5 seconds of lag" and [linear](linear.md) R34's "every 10 minutes",
    [linear](linear.md) D25's one accepted gap and [linear](linear.md) R10's next try, which sends the same write,
    [linear](linear.md) R19, [linear](linear.md) R21, [linear](linear.md) R23 and its Not in scope "attachments and
    images in an issue's text";
  - where [DESIGN.md](../DESIGN.md), [OVERVIEW.md](../OVERVIEW.md) and [RUNTIME.md](../RUNTIME.md) say what S3 holds,
    which tables there are, what a worker does before Claude Code starts, that the API has no S3 access, that a prompt
    in S3 comes with the API's S3 access, that a task's text has to carry every number and row a job needs, which
    variables of `.env.docker` reach which pod, or that the workers' IAM user is the workers' alone.

## The task

Christian attaches files to a task: with `srt submit` or `srt reply` (`--attach`), or by uploading them to the Linear
issue the task comes from, in its description or in the chat. Every job of the task finds them in
`local_state/inputs/`, listed in `local_state/manifest.json`. Today a job sees its repo, its context repos and its
prompt; evidence that lives elsewhere (a run's record on the host, a screenshot, a PDF) has to fit into the task's
text, at most 64 KiB ([api](api.md) R5), or doesn't reach the job.

## Linear's uploads as found

Christian's probe of Nov 20 2026, with the app's client-credentials token ([linear](linear.md) R24), and the reads of
Nov 22 2026 (the prompts' bodies the record holds in `linear_prompts.body`, and a download with the token): the facts
R18, R20 and R22 rest on, which a job can't look up.

- A `GET` of an upload's URL with the token was answered 200 at once, with no redirect and no `Location`; without a
  token, 401.
- `Content-Disposition` named the file in `filename`, under either type, never in `filename*`: `inline` for a PDF and
  for a JPEG (`inline; filename="ii1OTtwJ_400x400.jpg"`), `attachment` for a Python file (`text/x-python`,
  `attachment; filename="serve.py"`) and for a CSV (`text/csv`,
  `attachment; filename="insider_activists_detected.csv"`).
- An issue's description, as the API gives it, holds a PDF as a Markdown link,
  `[<name>](https://uploads.linear.app/<org>/<uuid>/<uuid>)`, with no query, its text with Markdown's backslash
  escapes (`\_`); an image as a Markdown image; and a web link as a Markdown link with its URL in angle brackets,
  `[https://theuselessweb.com/](<https://theuselessweb.com/>)`.
- (Nov 22 2026) The chat's tag: an image uploaded in the chat comes in the prompt's body as
  `<linear-image>{"type":"image","attrs":{"src":"<url>?signature=<JWT>","title":"<name>",…}}</linear-image>`, `<url>`
  being `https://uploads.linear.app/<org>/<uuid>/<uuid>`: with a query (`?signature=` and a JWT), which a
  description's URLs don't have.
- (Nov 22 2026) The download: a `GET` of that URL without its query, with the token, was answered 200 at once, with no
  redirect, `content-type: image/png` and `content-disposition: inline; filename="i3-screenshot.png"`, and the
  uploaded bytes (the same SHA-256).
- (Nov 22 2026) A pasted image: an image pasted into a reply as Markdown text came as a tag whose `src` isn't an
  upload (`"src":"%E2%80%A6"`).
- (Nov 22 2026) A typed link: a Markdown link typed into a reply stayed a Markdown link, its URL in angle brackets,
  with percent-encoded placeholders in place of the UUIDs.
- (Nov 22 2026) The path: all seven uploads seen had a path of three UUIDs, `/<org>/<uuid>/<uuid>`, and
  `Content-Disposition` named the file in each, in `filename`, under `inline` or `attachment`.

## Decisions

- **D1** Inputs only: the files attached to a task reach its jobs. Kept files, what a job leaves in `local_state/` for
  the next job of its session, come once inputs work and a task shows the need (Christian, Nov 20 2026). Mounting or
  syncing the host's `local_state/` stays out: it breaks [worker](worker.md) D5, what a job read would no longer be in
  the record, and it holds what no job should read.
- **D2** The API takes the bytes; no client touches S3, and the API hands out no presigned links (Christian, Nov 8
  2026). No client needs AWS credentials, and the API computes each file's size and SHA-256 itself.
- **D3** The files travel through S3, put by the API with the workers' identity (Christian, Nov 20 2026): the API takes
  `FACTORY_S3_BUCKET`, `AWS_ACCESS_KEY_ID` and `AWS_SECRET_ACCESS_KEY` by name from the Secret `factory-env-docker`
  ([k8s](k8s.md) R9), which holds x500's bucket and the workers' IAM user; no IAM user and no Secret of its own. Every
  job can read that identity already ([worker](worker.md) D18), so a put-only identity would guard only against a
  compromised API pod, which holds Postgres's and the broker's passwords anyway. Inline in the job spec was turned
  down: a spec is at most 1 MiB ([api](api.md) D7), the largest of 403 jobs was 62 kB (Nov 20 2026), which leaves
  about 700 KiB of files per task after base64, and every job's row keeps its spec ([store](store.md) R7,
  [store](store.md) R12). This replaces [api](api.md) D5's "no S3 for the API" for inputs, and amends [api](api.md)
  D9: the API gets these three variables of the workers' Secret and none of the others.
- **D4** Files reach the API base64-encoded in the JSON bodies of `POST /tasks` and `POST /tasks/{id}/messages`
  (Christian, Nov 20 2026): a model field and one cap on the body, rather than a multipart parser with checks of its
  own and a second content type per endpoint. The cost: a third more bytes on the wire, and the body in memory, at
  most 28 MiB (R3) in a pod limited to 512 MiB.
- **D5** An input is named by its file name, in one flat directory, `local_state/inputs/<name>`, and a name is taken
  once per task, refused messages' inputs included: a second file of that name is refused (R5). So a name means one
  content for the whole task, and a session that read it never sees it change; a newer version takes a new name
  (proposed with this spec).
- **D6** Every job of a task gets the inputs of the messages its render takes ([playbooks](playbooks.md) R7's
  `messages`, which leave out the refused ones), whatever its template, the reviewers' included: inputs are Christian's
  evidence. Their keys keep them apart by task, their permissions don't: the workers' identity reads the whole bucket
  ([worker](worker.md) R28) and any job can read that identity ([worker](worker.md) D18), so a job could read any
  task's inputs, as it can any task's transcript, where the content of a file a job read ends up anyway
  ([worker](worker.md) R20). So inputs hold no secret; that is Christian's rule, and the API can't check it (proposed
  with this spec; the access accepted by Christian, Nov 20 2026).
- **D7** Limits: a file at most 20 MiB; a request's files at most 20 and 20 MiB in sum; a task's at most 50 files and
  100 MiB, refused messages' inputs counted; a request's body at most 28 MiB, 20 MiB of base64'd files and the JSON
  around them (proposed with this spec): 20 MiB holds a screenshot, a PDF or a run's log.
- **D8** A job learns its inputs from a manifest the worker writes, `local_state/manifest.json` (R14), pointed to by one
  fixed sentence in `docker/workspace.md` (R15), not from its prompt nor from a per-job edit of the workspace file
  (Christian, Nov 8 2026). No template changes: no place in a prompt suits every template (`job`'s prompt and
  `question`'s are the client's text, report's ends with the note it posts).
- **D9** The router sees each message's inputs (R11), and software-change's rule for a reply that only asks a question
  ([playbooks](playbooks.md) D26) leaves out a reply that comes with files (R12): `ask` has no Read, and the router's
  input holds no file's content, so neither could answer from the file (proposed with this spec).
- **D10** No instructions through inputs: `CLAUDE.md`, `CLAUDE.local.md` and `AGENTS.md`, in any case, are refused as
  a name (R4), and R4's pattern refuses `.claude`. Claude Code loads a `CLAUDE.md` in a directory whose file a session
  reads, gitignored or not (a `CLAUDE.md` in `local_state/inputs/` changed an answer, checked on 2.1.319, Nov 8 2026),
  and loads `AGENTS.md` in a project without a `CLAUDE.md` (proposed with this spec).
- **D11** The Linear adapter passes as inputs the files uploaded to Linear in the issue's description, read when a task
  starts, and in the chat prompt that starts a task or that it forwards as a reply (Christian, Nov 20 2026). Comments
  outside the chat stay unread ([linear](linear.md) D12), and an issue's attachments are links to other resources (PRs,
  web pages), not files (Linear's GraphQL schema, Nov 20 2026).
- **D12** A prompt with an upload the adapter can't pass (its download refused, above the limits, or the API refusing
  the files) is refused, naming the file and why, as the adapter refuses a request today: a task with
  [linear](linear.md) R21's `error` activity, a reply with [linear](linear.md) R19's note, which keeps a waiting
  session waiting for Christian; nothing starts and nothing is forwarded, and Christian sends it again without the file
  or with a smaller one (Christian, Nov 20 2026). A failure that may pass (a 5xx, a 429, no answer) is retried as
  [linear](linear.md) R8 retries any call.
- **D13** This spec stays the one home of the inputs' rules: the specs of the parts it changes point here, rather than
  taking its requirements over (Christian, Nov 20 2026): the rules read together, and a change to them touches one spec
  rather than six.
- **D14** A Linear input's name is `<8 hex>-<file name>`, the first 8 hex digits of the SHA-256 of the upload's URL
  without its query (R18) and its original file name fitted to R4's pattern (R20) (proposed with this spec): two
  uploads with one file name stay apart without a read of the task's inputs, the same upload in two messages of a task
  gets the same name when the download's answer names the file, which R21 sends once, and no name can be one of D10's.
- **D15** The adapter replaces each upload's URL in the task's text, its query included (R18), by the input's path,
  `local_state/inputs/<name>` (R21) (proposed with this spec): a job can't fetch the URL, since it has no Linear token,
  and the path says which file the text means.
- **D16** While a prompt's uploads are downloaded and sent, the adapter's one loop does nothing else (R21), and its
  other work waits: a session whose first prompt the loop reaches after that prompt may get its first activity after
  [linear](linear.md) D1's 10 seconds, and the pass's posts (a question, a task's end, the running line) and other
  sessions' prompts, a stop included, come later than [linear](linear.md) D15's 5 seconds and [linear](linear.md)
  R34's 10 minutes say; accepted (Christian, Nov 20 2026). A session's own first activity comes before its downloads
  ([linear](linear.md) R15), and downloads or a write outside the one loop would go against [linear](linear.md) D18.
- **D17** An upload is its URL, wherever it stands in the text: one regex finds every URL of an upload's shape (R18),
  and the adapter parses neither Markdown nor Linear's tags (Christian, Nov 22 2026). Linear writes an upload as a
  Markdown link in a description and as a tag in a chat's body ("Linear's uploads as found"), and may use other forms;
  the URL is the one thing they share, and one regex keeps the scan linear by construction (D16), with no structure to
  parse. It replaces R18's Markdown links and images, which missed the chat's tag (I3, Nov 22 2026); a first attempt
  that parsed Markdown and tags grew a second scanner, JSON reads and rules for a link inside a tag, and was dropped.
  Accepted: the job sees a tag's JSON with the path where the URL was; a refusal names the URL, not the file (R22); a
  real upload URL quoted anywhere in a text (a code span, an example) is downloaded too; an upload at a path of
  another shape is missed.

## Requirements

### The API

- **R1** `POST /tasks` and `POST /tasks/{id}/messages` take an optional `files`, a list of `{name, content}`,
  `content` the file's bytes in base64 (RFC 4648, standard alphabet, padded). Without it, or with an empty list, they
  behave as before. Approvals and cancels take no files. `files` is no field of a job template ([api](api.md) R4), so a
  client can't set a job spec's `inputs`. During a deploy, an API of the image before this spec drops a new task's
  `files` (`NewTask` ignores fields it doesn't know) and refuses a reply's (422), an orchestrator of that image renders
  job specs and router inputs without them (a job so rendered keeps its spec on a retry), and a worker of that image
  ignores a spec's `inputs`; accepted: the window is the deploy's, as [contracts](contracts.md) D15 accepts its own.
- **R2** The API's S3 settings (D3): `FACTORY_S3_BUCKET`, `AWS_REGION` (default `eu-central-1`) and the AWS
  credentials as variables, as [worker](worker.md) R1 reads them; a missing `FACTORY_S3_BUCKET` or credential fails the
  start, naming the variable. The API calls no S3 at start, and `/health` stays as it is ([api](api.md) R3). The
  Deployment `api` ([api](api.md) R21) takes `FACTORY_S3_BUCKET`, `AWS_ACCESS_KEY_ID` and `AWS_SECRET_ACCESS_KEY` from
  the Secret `factory-env-docker` by `secretKeyRef`, and `AWS_REGION=eu-central-1`; nothing else of that Secret.
- **R3** A request's body is at most 28 MiB, on every route, checked right after [api](api.md) R24's token: a
  `Content-Length` above it is answered 413 before the body is read, and a body without one, or longer than it said,
  is counted as it arrives and answered 413 once it passes the limit.
- **R4** The request's model refuses, with FastAPI's 422 and so before the 404 ([api](api.md) R25's order): a `content`
  that isn't R1's base64; a name that doesn't match `^[A-Za-z0-9_][A-Za-z0-9._-]{0,99}$` or is one of D10's in any
  case; a file above 20 MiB; more than 20 files, or above 20 MiB in sum; a name twice in the request.
- **R5** After [api](api.md) R25's repeat lookup and the checks of [api](api.md) R5 and [api](api.md) R9, two checks,
  each a 422 whose detail names the first of the request's files, in the request's order, that the check refuses, and
  the reason, in this order: a name the task's inputs already hold, refused messages' included (D5); then the task's
  limits (D7), the file being the first that takes the task past one, and the detail naming that limit, the 50 files
  before the 100 MiB when one file passes both.
- **R6** The upload: the API draws the ID of the message the files come with (the task's first message, or the reply,
  whose `request_id` is its ID, [api](api.md) R25) before it puts each file at `input_key(task, message, name)`,
  `inputs/<task id>/<message id>/<name>`, after R4's and R5's checks and before its transaction ([api](api.md) R6,
  [api](api.md) R9), in a thread, each put tried three times as [worker](worker.md) R20's uploads are. A put that still
  fails: 503, and nothing written; the objects already put stay until the bucket's lifecycle rule removes them
  ([RUNTIME.md](../RUNTIME.md), 90 days). The transaction writes one `inputs` row per file (R8). A unique violation on
  the task and the name (two replies at once, D5): 422, nothing written. Two requests at once can pass the task's
  limits together; accepted.
- **R7** `GET /tasks/{id}` ([api](api.md) R8): each message with its inputs, each its name, bytes and SHA-256, by name;
  `[]` without.

### The store

- **R8** `0010_inputs.sql` creates `inputs`: its task and its message (foreign keys), name, S3 key, SHA-256, bytes and
  when it was written; unique on the task and the name. It changes no row. The API writes it, in its message's
  transaction ([store](store.md) R13 gains it); no component updates or deletes a row ([store](store.md) R12). The
  memory store behaves as Postgres does ([store](store.md) D11): it refuses a name twice in a task, and checks a row's
  task and message on insert, as [store](store.md) R26 checks the other tables' foreign keys.

### The job spec and the router

- **R9** The contracts: `InputFile` (`name`, R4's pattern and not one of D10's names; `key`; `sha256`, 64 lower-case
  hex digits; `bytes`, 0 to 20 MiB), `ClaudeJob.inputs` (a list of `InputFile`, empty by default) and
  `input_key(task, message, name)`. An added optional field ([contracts](contracts.md) R9): `version` 1; `make schemas`
  regenerates the schemas.
- **R10** The job spec ([playbooks](playbooks.md) R8) gains `inputs`, for every playbook, `job` included: the inputs of
  the messages the render's `messages` holds ([playbooks](playbooks.md) R7; for a task's first job its prompt alone,
  [orchestrator](orchestrator.md) D29), by message oldest first and by name within a message (D6). A retry
  ([orchestrator](orchestrator.md) R29) keeps its first attempt's. The rendered prompts don't change.
  [api](api.md) R5's 1 MiB check of a `job` task's spec counts no inputs, which add a few hundred bytes a file, at most
  50 files: a template that close to 1 MiB passes the API, and its job then fails to render; accepted.
- **R11** The router's input ([orchestrator](orchestrator.md) R31): each message carries `inputs`, each its name and
  bytes, `[]` without, and so does the trigger when it is a reply; an earlier decision's trigger carries none.
  [orchestrator](orchestrator.md) R31's cutting steps leave them as they are.
- **R12** software-change's `playbook.md`, its rule 3 ([playbooks](playbooks.md) D26): a reply that comes with files
  (inputs in the router's input) isn't a reply that only asks a question, and follows the rules below it. This
  changes the playbook's version ([playbooks](playbooks.md) R6), not a job's prompt.

### The worker

- **R13** For a spec with inputs, as the preparation's last step, after [worker](worker.md) R9's step 9 (the session
  restore): `local_state` is checked by `lstat`, since `make init` ran the repo's code after [worker](worker.md) R9
  made it; not a directory (a symlink included), or a `local_state/inputs` already there: `failed` with `setup`. Then
  `local_state/inputs/` is created, and each input downloaded to `local_state/inputs/<name>`, stopped past its
  `bytes`, its size and SHA-256 checked. A missing object, another size or SHA-256, or a download that fails three
  times (as [worker](worker.md) R20's uploads are tried; a missing object isn't tried again): `failed` with `setup`,
  the input named in the detail. A cancel during the downloads stops them as [worker](worker.md) R30 stops the
  preparation.
- **R14** The manifest (D8): after R13, the worker writes `local_state/manifest.json`, replacing a file or a symlink
  at that path (a symlink is removed, not followed); a directory there fails with `setup`. Its JSON is
  `{"version": 1, "inputs": [{"name", "path", "bytes", "sha256"}, ...]}`, `path` being `local_state/inputs/<name>`, in
  the spec's order. A spec without inputs gets no manifest and no `local_state/inputs/`, as today. A failure to write
  it: `failed` with `setup`. `context.json` ([worker](worker.md) R13) records the inputs' names as `inputs`, a list,
  `[]` without.
- **R15** `docker/workspace.md`'s `local_state/` bullet: the worker creates `local_state/` in the clone, empty but for
  the task's inputs, and one fixed sentence follows: "When `local_state/manifest.json` exists, the worker wrote it for
  this job: it lists the files attached to the task, which are in `local_state/inputs/`. A resumed session reads it
  again, since a reply can add files."

### srt

- **R16** `srt submit` and `srt reply` take `--attach <file>`, repeatable ([clients](clients.md) R2): each file read and
  sent as R1's `files`, named by its base name; a file that can't be read is a usage error before any request. With
  files, the request's timeouts are 10 minutes, since the API answers after its uploads.
- **R17** `srt show` lists under each message its inputs, one line each: `input <name> (<bytes> bytes)`.

### The Linear adapter

- **R18** A request's uploads (D17): every URL of an upload's shape, wherever it stands, in all of R19's texts of the
  request together. The shape ("Linear's uploads as found"): `https://uploads.linear.app/` followed by three UUIDs
  joined by `/`, each UUID 8-4-4-4-12 hex digits, in either case; followed by no letter, digit, `/`, `_` or `-`, and
  by no `.` followed by a letter, digit, `_` or `-`; then its query, if a `?` follows: the `?` and every character up
  to the first white space, `"`, `'`, backtick, `<`, `>`, `(`, `)`, `[`, `]` or `\`. So a bare URL ending a sentence
  (`…/<uuid>.`, also at the text's end) is an upload, and its full stop stays in the text, while `…/<uuid>.png` is a
  longer path. A placeholder (`<org>`, percent-encoded or not), a longer path and another host don't match; they and
  any other URL stay text. An upload's identity is its URL without its query: each upload once, the same upload under
  two queries being one, in one text and across texts, in the order they first appear, for a task the description's
  before the request's.
- **R19** The texts (D11): for a task [linear](linear.md) R21 starts, the issue's description, as
  [linear](linear.md) R23 reads it, and the request; for a reply [linear](linear.md) R19 forwards, its body. A request
  stored while its session waits for a repo ([linear](linear.md) R22) has its uploads fetched when its task starts.
- **R20** The download: a `GET` of the upload's URL without its query (R18) with [linear](linear.md) R24's
  `Authorization` header (a 401 fetches a new token once, as [linear](linear.md) R24 does), each read to at most
  20 MiB and stopped past it (`above 20 MiB`), and the request's downloads counted against D7's limits of a request as
  they come: the 21st upload (`more than 20 files`), or the one that takes the sum past 20 MiB while itself within
  20 MiB (`above 20 MiB in all`), isn't downloaded or read further. Every upload R18 finds counts and is read, in
  R18's order, one R21 then leaves out included, until a limit stops the downloads, or the first upload whose download
  refuses the prompt (R22) or fails for now ([linear](linear.md) R8) does. The name (D14): the file name of the
  answer's `Content-Disposition`, whatever its type (`inline` or `attachment`), its `filename*` (RFC 6266) before its
  `filename`, else `file`; each character outside `A-Z`, `a-z`, `0-9`, `.`, `_` and `-` replaced by `_`; cut to its
  last 91 characters; prefixed by `<8 hex>-`, the first 8 hex digits of the SHA-256 of the URL without its query.
- **R21** The request: the inputs go with `POST /tasks` ([linear](linear.md) R21) or `POST /tasks/{id}/messages`
  ([linear](linear.md) R19) as R1's `files`, but those of a reply whose name a message of the task that wasn't refused
  already holds (R7, read with the task's state, [linear](linear.md) R19); a name only a refused message holds is sent,
  and R5 refuses it. In the text sent, each match of R18, its URL and its query, is replaced by
  `local_state/inputs/<name>`, the name of its URL without its query (D15), every other character kept, in the
  description and in the request alike, before [linear](linear.md) R23's 64 KiB cut: a match is at least 137
  characters and a path at most 119, so a rewrite never makes a text longer, and no signature reaches the task's text.
  A write with files has R16's timeouts, 10 minutes, in place of [linear](linear.md) R7's 5 seconds, since the API
  answers after its uploads. While a prompt's downloads (R20) and its write run, the adapter's one loop
  ([linear](linear.md) D18) does nothing else: no pass, no sweep, no other session's prompt, so the pass's posts and
  other sessions' prompts, a stop included, wait too (D16). A session whose first prompt comes behind it gets
  [linear](linear.md) R15's thought when the loop reaches that prompt, each prompt ahead of it handled or left for the
  next tick ([linear](linear.md) R8), possibly after [linear](linear.md) D1's 10 seconds (D16). A repeat of the
  request ([linear](linear.md) R10) downloads again and sends the same names. A start whose answer was lost and whose
  repeat R22 refuses (its download now refused, or the description now past the limits) leaves the task the first try
  made unlinked; accepted, as [linear](linear.md) D25 accepts its own such gap.
- **R22** (D12) A download answered with any status but 200 that isn't a 401, a 429 or a 5xx, a 3xx too, since no
  redirect is followed, or stopped by R20's limits, refuses the prompt, `refused`; nothing starts and nothing is
  forwarded. For a task, the post is [linear](linear.md) R21's `error` activity, keyed `refused:<activity id>`
  ([linear](linear.md) R25), "The factory refused the task: `<detail>`"; for a reply, [linear](linear.md) R19's note,
  keyed `note:<activity id>`, "The factory refused it: `<detail>`", its type following the session's task as every
  note's does ([linear](linear.md)'s "Words"). `<detail>` is the upload's URL without its query (R18), so that no post
  holds a signature, then `: ` and one of `the download was answered <status>` and R20's three.
  For a task whose session waits for a repo ([linear](linear.md) R22), the wait ends and the request goes, with " The
  request is dropped; send a new one." at the text's end, as [linear](linear.md) R21 says. The API's 4xx for the files
  (R4, R5) is refused in the same way, with the API's `detail` as `<detail>`. A 5xx, a 429 or no answer is
  [linear](linear.md) R8's: the prompt stays unhandled and is tried again.

## Not in scope

- Kept files (D1); the TUI's attach; inputs with approvals and cancels; a job adding inputs (a job reaches no API,
  [worker](worker.md) D25).
- Downloading inputs through the API or `srt` (the host's AWS profile reaches the bucket, [clients](clients.md) D2);
  removing them before the bucket's lifecycle does; a task outliving its inputs, whose next job then fails with `setup`
  (R13).
- Checking what an input holds (a secret, a type) beyond D10's names.
- Linear: issue comments outside the chat, issue attachments, files on other hosts (D11). A follow-up task
  ([linear](linear.md) R23) gets the uploads of its own description and request (R19), not an earlier task's chat
  files, which the earlier spec in its text may name.

## Open checks

- **O1** Answered: see "Linear's uploads as found", R18 and R20.
- **O2** Answered: see R15.

## Acceptance

Offline, in CI, with the repo's fakes (a stubbed S3, the in-memory store, the fake runner and the stub `claude`), and
the store's tests also on Postgres ([store](store.md) I2):

- **A1** R1 to R7: a task and a reply with two files give 201 and 202, each file put at its key from a thread and its
  row written in the message's transaction; R4's 422s before the 404 (a `content` that isn't base64; `CLAUDE.md`,
  `claude.local.md`, `agents.md`, `.claude`, `-x` and a name of 101 characters; 20 MiB and 1 byte in one file; 21
  files; 20 MiB and 1 byte in sum; a name twice); R5's 422s after the 409 (a name the task holds, a refused message's
  included; 51 files, 100 MiB and 1 byte in the task); R3's 413 by `Content-Length` and by a chunked body; a put that
  fails three times gives 503 with nothing written; a unique violation gives 422; requests without files as before
  ([api](api.md) A1, [api](api.md) A2 pass); the start fails without `FACTORY_S3_BUCKET` and without an AWS
  credential, and calls no S3; R7's fields; R5's details naming the file and the limit (a reply whose second and third
  names the task holds names the second; a task of 49 files and a reply of three names the second and the 50 files; a
  task of 50 files and 99.5 MiB and a reply of one 1 MiB file names the 50 files; a task of 49 files and 99.9 MiB and a
  reply of two 0.5 MiB files names the first and the 100 MiB; a task of 99.9 MiB and a reply whose first file is 0.5
  MiB and whose second has a name the task holds names the second, for its name); the Deployment `api` with R2's
  four variables, three from `factory-env-docker` by key, and nothing else of that Secret ([k8s](k8s.md) A6's test).
- **A2** R8: migration 0010's text; the store writes and reads inputs, and refuses a name twice in a task and a row
  whose task or message doesn't exist, in memory and on Postgres.
- **A3** R9 to R12: `InputFile` refuses each bad name; `input_key`; the spec's `inputs` (a refused reply's left out,
  the first job's from its prompt alone, R10's order, the `job` playbook's too, a retry's its first attempt's); every
  template's rendered prompt the same with inputs as without; the router's input with each message's inputs and the
  reply's that is the trigger, none on an earlier decision's trigger, and the inputs kept through
  [orchestrator](orchestrator.md) R31's cutting steps; rule 3's sentence.
- **A4** R13 to R15: the inputs at their paths and the manifest's parsed JSON equal to R14's; no manifest and no
  `inputs/` without inputs; a `local_state` that `make init` replaced by a symlink, by a file or removed, and a
  `local_state/inputs` already there, fail with `setup`; a missing object, another size, another SHA-256, a download
  longer than `bytes` and a download failing three times each fail with `setup`, naming the input; a download failing
  once is tried again, a missing object not; a cancel during the downloads gives `cancelled` before `claude` starts; a
  symlink at the manifest's path replaced, its target untouched; a directory there, and a manifest that can't be
  written, fail with `setup`; `context.json`'s `inputs`, `[]` without; `docker/workspace.md`'s text.
- **A5** R16, R17: `--attach`'s request bodies for `submit` and `reply`, with their timeouts; an unreadable file is a
  usage error and sends no request; `srt show`'s lines.
- **A6** R18 to R22, with a fake Linear and a fake API: the uploads of a description, of a starting request, of a
  request stored while the session waited for a repo, and of a reply (an image, a link, one in angle brackets, one URL
  twice, one URL in the description and in the request, another host's URL left alone); the chat's tag of "Linear's
  uploads as found" with a signed URL, named from `Content-Disposition` or `file`, the text sent with the path in
  `src` and no signature; bare URLs before `,` and ending a sentence with `.`, also at the text's end, the `.` kept
  after the path, and one in a code span; a signed URL's query ending at a backslash and at a backtick, the text after
  it kept; one upload under two signatures, in one text and in a description and a reply, one input, downloaded once
  per request without its query; left as text: the pasted image's tag, a placeholder URL, a percent-encoded one, a
  longer path (`/x`, `.png`, `.x`, `._x`, `.-x`, `_x` or `-x` after the third UUID) and another host; the scan linear
  on 128 KiB of a near-match repeated and of one match before a long query; the names (from `filename*`, from
  `filename`, `file`, characters replaced, the cut, the prefix); the texts rewritten; a reply's upload that a message
  not refused holds not sent again, though counted, and one only a refused message holds sent;
  a write with files sent with 10-minute timeouts, one without with 5 seconds; a repeat downloading again and sending
  the same names; a 404, a download past 20 MiB, a 21st upload and one past 20 MiB in all each refused with R22's
  `<detail>`, the URL without its query, for a task with [linear](linear.md) R21's `error` keyed `refused:`, for a
  reply with [linear](linear.md) R19's note keyed `note:`, an `elicitation` while the task waits and a `response` once
  it is done, the outcome `refused` and nothing sent; a waiting session's request dropped; the API's 422 refused the
  same way; a 404 ahead of an upload past 20 MiB refused with the 404's `<detail>`, the upload behind it not
  requested, and a 5xx ahead of a 404 left for [linear](linear.md) R8, the 404's upload not requested; a 5xx and a 429
  left for [linear](linear.md) R8; a 401 fetching a new token once.

Integration runs on x500, after the deploy, their results in the MR's description:

- **I1** `srt submit runtime --playbook question` with a text file holding a code word, a PNG and a file of about
  19 MiB attached, through the tailnet's Ingress, asking for the code word and what the PNG shows: the answer gives
  both; `srt show` lists the three inputs; the objects are under `inputs/<task id>/` in x500's bucket.
- **I2** (O2) A reply to I1's task with one more file, asking for a fact only that file holds: the next `answer`
  job, which resumes the first one's session, gives it, and its decision's input (`srt replay`) shows the reply's file.
- **I3** (Linear's uploads as found) A runtime issue whose description holds a PNG and a PDF, delegated to the
  factory: the task's inputs are the two files (`srt show`), its text names their paths, and shape's spec describes
  what each holds. While the task waits on the spec's approval, a chat reply with a screenshot is forwarded with it,
  and the next job's `context.json` (R14) lists it. Once the task waits again, a reply with 21 small uploads is refused
  with R22's note (`more than 20 files`; each a few KB), the session still waiting, and a reply after it is taken. Then
  the task is cancelled.

## Stops

- A contract change beyond an added optional field.
- An IAM permission, an IAM user or a Secret beyond D3's three `secretKeyRef`s.
- Anything that lets a job add inputs, or gives a job one of D10's names through inputs.
- A rendered prompt that changes (R10).
- Linear: reading issue comments outside the chat or issue attachments, or downloading from a host other than
  `uploads.linear.app`.
- A change the spec doesn't describe.
