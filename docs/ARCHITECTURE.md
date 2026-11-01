# Pipeline Architecture

> **Current system, on its way out.** This describes the pipeline that runs today: the `TaskEnvelope`, verdict routing
> and per-stage queues. The software factory in [DESIGN.md](DESIGN.md) replaces it over milestones M2 and M3; this file
> is deleted when M2 switches the old system off.

The pipeline system is built from composable primitives: workflows, stages, verdicts, and session resume. New workflows are assembled by wiring these components together.

## Workflows

A workflow is a named, ordered list of stage names plus client-facing metadata. Defined in `src/shibui_runtime/common/envelope.py`:

```python
@dataclass(frozen=True)
class WorkflowDef:
    name: str
    stages: tuple[str, ...]
    description: str = ''
    interactive: bool = False           # first stage expects a user dialog (e.g. brainstorm)
    requires_repo: bool = False         # client rejects submission if no #repo is set

WORKFLOWS: dict[str, WorkflowDef] = {
    'plan-implement-review': WorkflowDef(
        name='plan-implement-review',
        stages=('plan', 'implement', 'review'),
        description='Plan -> Implement -> Review with rework loop',
        requires_repo=True,
    ),
    'brainstorm-pipeline': WorkflowDef(
        name='brainstorm-pipeline',
        stages=('chat', 'plan', 'implement', 'review'),
        description='Conversational refinement, then plan/implement/review',
        interactive=True,
        requires_repo=True,
    ),
    'direct': WorkflowDef(
        name='direct',
        stages=('execute',),
        description='Single-pass execution',
    ),
    'ask': WorkflowDef(
        name='ask',
        stages=('ask',),
        description='Post-mortem Q&A on a completed session',
    ),
}
```

`ask` is submitted by the TUI's `/ask` command: a new task whose envelope carries the session ID of a complete or failed task, so the `ask` stage resumes that session and answers a follow-up question.

Adding a workflow = new entry here + prompt files for any novel stages. The TUI's `/workflow` command picks it up automatically via prefix match on the `name` field — no TUI code changes required. Shared stages (like `plan`, `implement`, `review`) fall back to existing templates automatically.

## Stages

A stage is a name paired with a prompt template. The pipeline worker loads prompts from `src/shibui_runtime/server/prompts/{workflow}/{stage}.md`, falling back to `prompts/plan-implement-review/{stage}.md` if the workflow doesn't override it. This is how `brainstorm-pipeline` reuses `plan.md`, `implement.md`, and `review.md` without duplicating them.

Templates are rendered with jinja2. `build_prompt()` in `pipeline_worker.py` passes `envelope.model_dump()` as the rendering context, so any field on `TaskEnvelope` is available as a top-level variable (`{{ original_prompt }}`, `{{ iteration }}`, `{{ user_reply }}`, etc.) and accumulated stage outputs are reachable via dot-access (`{{ results.plan.data.response }}`, `{% for issue in results.review.data.issues %}…{% endfor %}`). New downstream fields require no Python changes — templates pull them directly. Use `{% if results.plan %}` guards for optional results, since undefined access is permissive.

## Verdicts

A verdict is a routing decision returned by Claude via `report_result(verdict=...)`. The pipeline worker's `determine_next_route()` handles all verdicts uniformly across workflows:

| Verdict | Routing key | Effect |
|---------|-------------|--------|
| *(absent)* | `task.{next_stage}` | Advance to next stage; `task.complete` if last stage |
| `complete` | `task.complete` | Terminal success -> `results.queue` |
| `fail` | `task.failed` | Terminal failure -> `failures.queue` |
| `prev` | `task.{prev_stage}` | Rework loop: `iteration++`, fails if `max_iterations` reached |
| `respond` | `task.{stage}.response` | Conversational reply back to the TUI — any stage can use this |

Stages don't need to return a verdict. Plan and implement stages typically omit it (advance automatically). Review uses `complete`/`prev`/`fail` — or `respond` when the reviewer wants to ask a clarifying question. Chat uses `respond`.

The `respond` verdict is a generic bidirectional checkpoint: when a stage emits it, the worker publishes the envelope to `task.{stage}.response`, the TUI displays the response, and the user can either type a reply (which the TUI re-publishes to `task.{stage}` with `user_reply` set and the session resumed) or call `/advance` to package the conversation and move on to the next stage.

## report_result fields

Claude calls the `report_result` MCP tool to submit structured output. Only the relevant fields need to be passed:

| Field | Used by | Purpose |
|-------|---------|---------|
| `response` | plan, chat, execute | Main text output (plan spec, chat reply, execution summary) |
| `summary` | review, execute | Short one-liner description |
| `verdict` | review, chat | Routing decision (see table above) |
| `issues` | review | List of problems found |
| `pr_url` | implement | Pull/merge request URL |
| `pr_number` | implement | PR number |
| `branch` | implement | Branch name |

## TaskEnvelope

The envelope is the message that flows through stages, accumulating context:

```
TaskEnvelope
  correlation_id   Unique task ID
  workflow          Which workflow (key into WORKFLOWS)
  stage             Current stage name
  iteration         Rework iteration count (1-based)
  max_iterations    Failure threshold for 'prev' verdict
  original_prompt   User's request text
  repo              Target repository (optional)
  session_id        Claude session for continuation (see below)
  user_reply        User's message during a respond-verdict continuation (see below)
  results           dict[str, StageResult] — output from each completed stage
  tags              Free-form labels (srt pipeline --tag, +tag in the TUI)
```

`StageResult` holds `stage`, `data` (the report_result fields), and `session_id` (Claude session from that run).

Navigation: `envelope.next_stage()` and `envelope.prev_stage()` return the adjacent stage in the workflow's stage list, or `None` at the boundaries.

## Session resume

Both rework and chat continuation use the same underlying mechanism: Claude's `--resume <session_id>` flag, which continues a previous conversation with full context.

**Rework resume** — When review returns `verdict='prev'`, the envelope routes back to the previous stage with `iteration++`. The worker looks up `StageResult.session_id` from that stage's previous run and resumes the session. Claude sees everything it did before, plus the new prompt with review feedback.

```
Review: verdict='prev', issues=[...]
  -> envelope.iteration++, route to task.implement
  -> worker reads results['implement'].session_id from previous run
  -> claude --resume <session_id> (with review feedback in prompt)
```

**Respond continuation** — After any stage run that emits `verdict='respond'`, the worker sets `envelope.session_id` to the session from that run and routes to `task.{stage}.response`. The TUI (bound to wildcard `task.*.response`) stores the session ID on the task, marks it `awaiting_input=True`, and displays the response. The user can then type a reply: the TUI re-publishes an envelope to `task.{stage}` with `user_reply` set and the session ID preserved. Interactive stage templates wrap their body in `{% if user_reply %}{% include '_shared/reply.md' %}{% else %}…{% endif %}`, so a reply-bearing envelope renders the minimal continuation snippet — Claude has the full prior context via `--resume`.

```
Stage worker runs -> emits respond -> sets envelope.session_id
  -> routes to task.{stage}.response -> TUI receives, stores task.session_id
  -> user types next message -> TUI creates envelope with user_reply + session_id
  -> worker: same template, user_reply branch renders _shared/reply.md include
  -> claude --resume <session_id> (conversation continues)
```

The priority logic in `pipeline_worker.py`: check for a stage-result session first (rework case), then fall back to envelope-level session (respond case). These are semantically different sources but the same resume mechanism.

## RabbitMQ topology

All routing goes through a single topic exchange: `agent.exchange`.

Work queues are auto-generated from `WORKFLOWS` in `topology.py`:

| Queue | Binding key | Source |
|-------|-------------|--------|
| `{stage}.work` | `task.{stage}` | Generated for each unique stage across all workflows |
| `results.queue` | `task.complete` | Terminal: successful tasks |
| `failures.queue` | `task.failed` | Terminal: failed tasks |
| `pipeline.progress` | `pipeline.progress` | Stage lifecycle events |

Work queues have a 1-hour TTL and dead-letter to `agent.dlx` (fanout), which feeds `agent.dead-letters`. The terminal queues and `pipeline.progress` have no consumer and no TTL; clients read their own copies (below).

Response routing keys like `task.chat.response`, `task.review.response`, etc. are consumed directly by the TUI via an exclusive queue bound to the wildcard `task.*.response`, not through persistent work queues. Any stage that emits `verdict='respond'` is captured by this single binding.

Claude's streamed output goes to the same exchange: `run_claude()` publishes every thinking delta with routing key `claude.thinking` and every text delta with `claude.text`, each with a `correlation_id` header. Like results, failures, progress and responses, these are consumed through exclusive auto-delete queues that each TUI binds for itself, so every connected client gets a full copy instead of competing for messages.

## Flow diagram

```
User (TUI or CLI)
  |
  v
TaskEnvelope(workflow, stage=first_stage, original_prompt, repo)
  |
  |  published to agent.exchange with routing_key = task.{stage}
  v
{stage}.work queue
  |
  |  consumed by pipeline worker (STAGE env var)
  v
Pipeline Worker
  1. build_prompt(envelope) -- jinja render with envelope.model_dump() as context
  2. run claude --resume <session_id?> -p <prompt>
  3. Claude calls report_result(...) -> writes JSON file
  4. Worker reads result, stores in envelope.results[stage]
  5. determine_next_route(envelope):
     |
     +-- verdict=None ----> task.{next_stage} (or task.complete if last)
     +-- verdict=complete -> task.complete -> results.queue
     +-- verdict=fail -----> task.failed -> failures.queue
     +-- verdict=prev -----> task.{prev_stage}, iteration++
     +-- verdict=respond --> task.{stage}.response -> TUI
     |
  6. Publish envelope to next routing key
  v
Next worker picks up from {next_stage}.work
  ... repeat until terminal state
```

## Adding a new workflow

1. Add a `WorkflowDef` entry to `WORKFLOWS` in `envelope.py` — the TUI's `/workflow` command picks it up automatically via prefix match on the name
2. Create prompt templates in `prompts/{workflow}/` for novel stages (shared stages use fallback)
3. Rebuild Docker image -- queues, bindings, watcher polling, and dispatch are all auto-generated
4. Submit: `srt pipeline "task" --workflow {name}` from the CLI, or `/workflow {name-prefix} [#repo] <task>` in the TUI

If the new workflow's stages produce novel output fields, downstream templates can reach them directly via `{{ results.<stage>.data.<field> }}` — no `build_prompt()` changes needed.
