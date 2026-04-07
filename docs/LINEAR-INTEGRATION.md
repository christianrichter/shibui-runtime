# Linear Integration Concept

This document describes how Linear can be integrated as a client for the brainstorm pipeline, replacing or coexisting with the TUI.

## Client-agnostic pipeline

The pipeline worker is fully client-agnostic. It processes stages through a uniform path:

1. Load prompt template
2. Run Claude
3. Read structured result via `report_result` MCP tool
4. Route based on the standardized verdict

### Verdict protocol

| Verdict | Action |
|---------|--------|
| `complete` | Route to results queue |
| `fail` | Route to failures queue |
| `prev` | Go back to previous stage (rework loop) |
| `respond` | Route to `task.{stage}.response` |
| *(none)* | Advance to next stage |

The `respond` verdict is the key mechanism for interactive stages. It routes the response to a stage-specific response queue (`task.chat.response` for the chat stage) without the worker knowing or caring who consumes it.

## How the TUI works today

The TUI is one client implementation:

```
User types in TUI
  -> TUI publishes envelope to task.chat
    -> pipeline worker processes chat stage
      -> Claude calls report_result(response=..., verdict="respond")
        -> worker routes to task.chat.response
          -> TUI consumes from task.chat.response
            -> displays response to user
```

The TUI binds an exclusive, auto-delete queue to `task.chat.response`. It tracks active brainstorm sessions by `correlation_id` and ignores responses for unknown tasks.

On `/submit`, the TUI publishes a new envelope directly to `task.plan`, advancing the brainstorm into the automated pipeline stages.

## How Linear would work

Linear plays the same role as the TUI — it is a client adapter that bridges between the pipeline (RabbitMQ) and the user (Linear UI). The adapter is a standalone service that uses the Linear API (not the Linear MCP server, which is designed for interactive Claude Code sessions).

### Trigger mechanism: labels

The adapter triggers on a **label**, not on ticket creation or updates. This avoids webhook noise from intermediate saves while writing a ticket.

Workflow:
1. User creates/edits a ticket in Linear — saves as many times as needed
2. When ready, user attaches the **"brainstorm"** label
3. Linear webhook fires with a `label_added` event
4. Adapter checks if the added label matches the trigger — if not, ignores
5. Adapter reads the ticket description and publishes to `task.chat`

Why labels over custom status:
- Zero Linear workflow configuration — labels work out of the box
- Doesn't interfere with the existing status flow (ticket stays in Backlog/Todo/etc.)
- Easy to cancel — remove the label before the adapter picks it up
- A custom "Brainstorm" status is also viable (Settings → Workflow → Add State) if board visibility is preferred, but requires team workflow changes

### Inbound: Linear -> pipeline

The webhook handler acts on two event types:

**Label added ("brainstorm")** — starts a new brainstorm session:
```
Linear webhook (label_added, label="brainstorm")
  -> handler reads ticket title + description
  -> creates TaskEnvelope(stage='chat', original_prompt=ticket_content)
  -> publishes to task.chat
  -> records mapping: correlation_id <-> Linear ticket ID
```

**Comment added** — sends a follow-up message in an active session:
```
Linear webhook (comment_created)
  -> handler checks if ticket has an active brainstorm session
  -> creates TaskEnvelope(stage='chat', original_prompt=comment_text, session_id=...)
  -> publishes to task.chat
```

For follow-up messages, the handler includes the `session_id` from the previous response so Claude resumes the conversation with full context.

### Outbound: pipeline -> Linear

A consumer loop in the same adapter service listens on `task.chat.response` and posts Claude's response back to Linear via the API:

```
task.chat.response message arrives
  -> consumer reads envelope
  -> looks up Linear ticket ID from correlation_id mapping
  -> posts response as comment on the Linear ticket via Linear API
```

### Advancing to plan stage

When the user signals readiness (e.g., adds a "submit" label, or uses a `/submit` command in a comment), the adapter:

1. Formats the chat history into the prompt (same as the TUI's `/submit`)
2. Publishes a new envelope to `task.plan`
3. The automated pipeline takes over (plan -> implement -> review)

### Linear status flow

The adapter can optionally update the ticket status as the pipeline progresses:

```
[Backlog] + "brainstorm" label -> chat loop starts
  -> adapter moves ticket to [In Progress] when submitted to plan
    -> pipeline completes -> adapter moves ticket to [Done]
    -> pipeline fails -> adapter moves ticket to [Cancelled] or adds error comment
```

### Architecture diagram

```
                         RabbitMQ
                    +-----------------+
                    |  agent.exchange  |
                    +--------+--------+
                             |
              +--------------+--------------+
              |              |              |
        task.chat    task.chat.response   task.plan
              |              |              |
              v              |              v
        +----------+         |        +----------+
        | chat     |         |        | plan     |
        | worker   |---------+        | worker   |-> ...
        +----------+                  +----------+

    Clients (interchangeable):

    +-------+                         +----------------+
    |  TUI  |-- publishes to -------->| task.chat      |
    |       |<- consumes from --------|task.chat.resp  |
    +-------+                         +----------------+

    +---------+                       +----------------+
    | Linear  |-- webhook handler --->| task.chat      |
    | adapter |<- consumer -----------|task.chat.resp  |
    +---------+                       +----------------+
```

## Coexistence: multiple clients

Multiple clients can run simultaneously. With a topic exchange, each client binds its own queue to `task.chat.response` and receives a copy of every response. Each client filters by `correlation_id`:

- The TUI checks `self.pipeline_tasks.get(envelope.correlation_id)` — drops unknown IDs
- The Linear adapter checks its ticket-to-correlation mapping — drops unknown IDs

A brainstorm started via the TUI is invisible to the Linear adapter, and vice versa. No coordination between clients is needed.

## Linear adapter components

A minimal Linear adapter is a single service with:

1. **Webhook endpoint** — receives Linear events (label added, comment created), publishes to `task.chat`
2. **Response consumer** — RabbitMQ consumer loop on `task.chat.response`, posts comments to Linear tickets via the API
3. **Ticket mapping** — maps `correlation_id` <-> Linear ticket ID (could be stored in the ticket metadata itself or a lightweight store)
4. **Advance trigger** — detects when the user wants to move to the plan stage (e.g., "submit" label or `/submit` in a comment)
5. **Status updater** — optionally moves tickets through Linear statuses as the pipeline progresses
