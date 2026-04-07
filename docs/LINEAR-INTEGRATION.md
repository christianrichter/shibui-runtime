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

Linear plays the same role as the TUI — it is a client adapter that bridges between the pipeline (RabbitMQ) and the user (Linear UI).

### Inbound: Linear -> pipeline

A Linear webhook fires when a relevant event occurs (ticket created, comment added). A webhook handler translates this into a pipeline message:

```
Linear ticket created / comment added
  -> webhook fires
    -> handler creates TaskEnvelope(stage='chat', original_prompt=...)
    -> publishes to task.chat
```

For follow-up messages, the handler includes the `session_id` from the previous response so Claude resumes the conversation with full context.

### Outbound: pipeline -> Linear

A consumer service listens on `task.chat.response` and posts Claude's response back to Linear:

```
task.chat.response message arrives
  -> consumer reads envelope
  -> looks up Linear ticket ID from correlation_id mapping
  -> posts response as comment on the Linear ticket via Linear API
```

### Advancing to plan stage

When the user signals readiness (e.g., changes ticket status to "Ready", adds a label, or uses a specific command in a comment), the adapter:

1. Formats the chat history into the prompt (same as the TUI's `/submit`)
2. Publishes a new envelope to `task.plan`
3. The automated pipeline takes over (plan -> implement -> review)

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

A minimal Linear adapter would need:

1. **Webhook endpoint** — receives Linear events (ticket created, comment added), publishes to `task.chat`
2. **Response consumer** — listens on `task.chat.response`, posts comments to Linear tickets
3. **Ticket mapping** — maps `correlation_id` <-> Linear ticket ID (could be stored in the ticket metadata itself or a lightweight store)
4. **Advance trigger** — detects when the user wants to move to the plan stage (status change, label, command)
