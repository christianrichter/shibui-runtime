"""Command dispatch and task publishing for the TUI."""

from __future__ import annotations

import re
from datetime import UTC
from datetime import datetime
from typing import TYPE_CHECKING
from uuid import uuid4

import aio_pika
from rich.text import Text
from textual.widgets import RichLog

from shibui_runtime.client.pipeline_task import PipelineTask
from shibui_runtime.client.pipeline_task import save_pipeline_state
from shibui_runtime.client.tui.format import STATUS_ICONS
from shibui_runtime.client.tui.format import stage_display
from shibui_runtime.common.constants import DEFAULT_MAX_ITERATIONS
from shibui_runtime.common.constants import PIPELINE_STATE_FILE
from shibui_runtime.common.constants import REPOS
from shibui_runtime.common.envelope import WORKFLOWS
from shibui_runtime.common.envelope import TaskEnvelope
from shibui_runtime.common.envelope import WorkflowDef

if TYPE_CHECKING:
    from shibui_runtime.client.tui.app import PipelineTUI


async def submit_task(
    app: PipelineTUI,
    prompt: str,
    workflow: str = 'plan-implement-review',
    repo: str | None = None,
    max_iterations: int = DEFAULT_MAX_ITERATIONS,
) -> str:
    import coolname

    assert app.exchange is not None

    if workflow not in WORKFLOWS:
        app._emit_detail(f'Unknown workflow: {workflow}. Available: {", ".join(WORKFLOWS)}')
        return ''

    wf = WORKFLOWS[workflow]
    if wf.requires_repo and not repo:
        repos_hint = ', '.join(f'#{r}' for r in REPOS)
        app._emit_detail(f'{workflow} requires a repo. Prefix with #<name> ({repos_hint}).')
        return ''

    first_stage = wf.stages[0]
    task_id = f'task-{coolname.generate_slug(2)}-{uuid4().hex[:8]}'

    envelope = TaskEnvelope(
        correlation_id=task_id,
        workflow=workflow,
        stage=first_stage,
        original_prompt=prompt,
        repo=repo,
        max_iterations=max_iterations,
    )

    await app.exchange.publish(
        aio_pika.Message(
            body=envelope.model_dump_json().encode(),
            content_type='application/json',
            correlation_id=task_id,
        ),
        routing_key=f'task.{first_stage}',
    )

    task = PipelineTask(envelope=envelope)
    app.pipeline_tasks[task_id] = task
    save_pipeline_state(PIPELINE_STATE_FILE, app.pipeline_tasks)
    app._refresh_task_table()
    return task_id


def parse_repo_flag(text: str) -> tuple[str, str | None]:
    """Extract a `#<repo>` token from anywhere in the line.

    The first `#<name>` token (at start or preceded by whitespace, followed
    by whitespace or end-of-string) whose name is in ``REPOS`` is stripped
    out and returned. Unknown `#<name>` tokens are left as literal text.
    """
    for m in re.finditer(r'(?:^|(?<=\s))#([\w-]+)(?=\s|$)', text):
        if m.group(1) in REPOS:
            cleaned = text[: m.start()] + text[m.end() :]
            return re.sub(r'\s+', ' ', cleaned).strip(), m.group(1)
    return text.strip(), None


def resolve_workflow(query: str, registry: dict[str, WorkflowDef] | None = None) -> tuple[str | None, list[str]]:
    """Prefix-match ``query`` against workflow names.

    Returns ``(match, candidates)``. An exact match always wins over a
    prefix match. Otherwise, ``match`` is the unique key whose name starts
    with ``query``, or ``None`` if zero or multiple keys match;
    ``candidates`` is the full list of matching keys (for error messages).
    ``registry`` defaults to ``WORKFLOWS`` — override only in tests.
    """
    reg = registry if registry is not None else WORKFLOWS
    if query in reg:
        return query, [query]
    matches = [name for name in reg if name.startswith(query)]
    if len(matches) == 1:
        return matches[0], matches
    return None, matches


def help_lines() -> list[str]:
    """Command reference + workflow list.

    Shared between the TUI welcome text and the `/help` command so they
    never drift.
    """
    lines = [
        'Pipeline TUI (Ctrl+Q to quit) — Enter: newline, Ctrl+J: submit',
        'Commands: /workflow <name> [#repo] <msg>, /advance [summary], /tasks, /task <id>, /prune [days], /help',
        '  |  Ctrl+D: delete task  |  Ctrl+Up/Down: history',
        f'Repo selector (anywhere in line): {", ".join(f"#{r}" for r in REPOS)}',
        'Workflows (prefix-match allowed):',
    ]
    for wf in WORKFLOWS.values():
        repo_marker = ' [requires #repo]' if wf.requires_repo else ''
        lines.append(f'  {wf.name:24}  {wf.description}{repo_marker}')
    return lines


async def dispatch(app: PipelineTUI, line: str) -> None:
    if not line:
        return

    if line == '/help':
        for ln in help_lines():
            app._emit_detail(ln)
        return

    if line == '/tasks':
        if not app.pipeline_tasks:
            app._emit_detail('No tasks.')
        else:
            for tid in sorted(app.pipeline_tasks, key=lambda t: app.pipeline_tasks[t].created_at, reverse=True):
                t = app.pipeline_tasks[tid]
                icon = STATUS_ICONS.get(t.status, '?')
                stage = stage_display(t.workflow, t.current_stage)
                app._emit_detail(f'  {icon} {tid}: {t.workflow} {stage} iter={t.iteration} ({t.status})')
        return

    m = re.match(r'^/task\s+(\S+)$', line)
    if m:
        task_id = m.group(1)
        # Allow partial match
        matches = [tid for tid in app.pipeline_tasks if tid.startswith(task_id)]
        if len(matches) == 1:
            app.selected_task_id = matches[0]
            app._refresh_stream_pane()
            app._show_task_detail(matches[0])
        elif len(matches) > 1:
            app._emit_detail(f'Ambiguous ID, matches: {", ".join(matches[:5])}')
        else:
            app._emit_detail(f'No task matching: {task_id}')
        return

    # /advance [summary] — move the selected awaiting-input task to its next stage.
    if line == '/advance' or line.startswith('/advance '):
        parts = line.split(' ', 1)
        summary = parts[1].strip() if len(parts) > 1 else None
        await advance_selected_task(app, summary)
        return

    if line.startswith('/prune'):
        parts = line.split()
        try:
            days = int(parts[1]) if len(parts) > 1 else 7
        except ValueError:
            app._emit_detail('Usage: /prune [days]')
            return
        now = datetime.now(UTC)
        to_delete = []
        for tid, t in app.pipeline_tasks.items():
            if t.status in ('running', 'pending'):
                continue
            try:
                created = datetime.fromisoformat(t.created_at)
            except (ValueError, TypeError):
                continue
            age_days = (now - created).total_seconds() / 86400
            if age_days >= days:
                to_delete.append((tid, age_days))
        if not to_delete:
            app._emit_detail(f'No completed/failed tasks older than {days} day(s).')
        else:
            for tid, age_days in to_delete:
                app._emit_detail(f'  Deleted {tid} ({age_days:.1f}d old)')
                del app.pipeline_tasks[tid]
                app.task_stream_buffers.pop(tid, None)
            if app.selected_task_id and app.selected_task_id not in app.pipeline_tasks:
                app.selected_task_id = None
                app.query_one('#stream', RichLog).clear()
                app.query_one('#detail', RichLog).clear()
            save_pipeline_state(PIPELINE_STATE_FILE, app.pipeline_tasks)
            app._refresh_task_table()
        return

    # Everything below this point accepts a `#repo` token anywhere in the
    # line. Parse it once so slash commands and plain text share the same
    # repo-resolution path — `#runtime /pipeline foo` and
    # `/pipeline #runtime foo` are equivalent.
    cleaned, repo = parse_repo_flag(line)
    if not cleaned:
        app._emit_detail('Provide a message after the repo name.')
        return

    # /workflow <name> [#repo] <prompt> — unified workflow entry point.
    # Name resolution is prefix-matched against WORKFLOWS.keys().
    if cleaned == '/workflow' or cleaned.startswith('/workflow '):
        rest = cleaned[len('/workflow') :].strip()
        if not rest:
            for ln in help_lines():
                app._emit_detail(ln)
            return
        parts = rest.split(None, 1)
        query = parts[0]
        body = parts[1].strip() if len(parts) > 1 else ''
        match, candidates = resolve_workflow(query)
        if match is None and not candidates:
            app._emit_detail(f'Unknown workflow: {query}. Available: {", ".join(WORKFLOWS)}')
            return
        if match is None:
            app._emit_detail(f'Ambiguous workflow prefix {query!r}: {", ".join(candidates)}')
            return
        if not body:
            app._emit_detail(f'Usage: /workflow {match} [#repo] <message>')
            return
        task_id = await submit_task(app, body, workflow=match, repo=repo)
        if task_id:
            app._emit_detail(f'Submitted: {task_id} ({match})')
            wf = WORKFLOWS[match]
            if wf.interactive:
                t = app.pipeline_tasks[task_id]
                t.chat_history.append({'role': 'user', 'content': body})
                t.status = 'running'
                save_pipeline_state(PIPELINE_STATE_FILE, app.pipeline_tasks)
                app.selected_task_id = task_id
                app._refresh_stream_pane()
                app._update_prompt_placeholder()
        return

    if cleaned.startswith('/'):
        app._emit_detail(f'Unknown command: {cleaned}')
        return

    # Plain text -> reply to selected awaiting-input task, or direct workflow
    if app.selected_task_id:
        selected = app.pipeline_tasks.get(app.selected_task_id)
        if selected and selected.awaiting_input:
            await reply_to_task(app, app.selected_task_id, cleaned)
            return

    task_id = await submit_task(app, cleaned, workflow='direct', repo=repo)
    if task_id:
        suffix = f', repo: {repo}' if repo else ''
        app._emit_detail(f'Submitted: {task_id} (direct{suffix})')


async def reply_to_task(app: PipelineTUI, task_id: str, message: str) -> None:
    """Send a user reply to a task that is awaiting input.

    Publishes a new envelope back to the task's current stage with
    ``user_reply`` set. The worker resumes the session and renders the
    reply template instead of the normal stage prompt.
    """
    assert app.exchange is not None

    task = app.pipeline_tasks.get(task_id)
    if not task:
        app._emit_detail('Task not found')
        return

    envelope = task.envelope.model_copy(update={'user_reply': message})

    await app.exchange.publish(
        aio_pika.Message(
            body=envelope.model_dump_json().encode(),
            content_type='application/json',
            correlation_id=task_id,
        ),
        routing_key=f'task.{task.current_stage}',
    )

    task.chat_history.append({'role': 'user', 'content': message})
    task.awaiting_input = False
    task.status = 'running'
    save_pipeline_state(PIPELINE_STATE_FILE, app.pipeline_tasks)
    app._refresh_task_table()

    if app.selected_task_id == task_id:
        stream = app.query_one('#stream', RichLog)
        stream.write(Text(f'\nYou: {message}', style='bold'))

    app._emit_detail(f'[{task_id[:20]}] reply sent to {task.current_stage}')
    app._update_prompt_placeholder()


async def advance_selected_task(app: PipelineTUI, summary: str | None = None) -> None:
    """Advance the selected awaiting-input task to its next workflow stage.

    Packages the conversation history into the prompt so the next stage
    has full context (no session resume — the next stage starts fresh).
    """
    if not app.selected_task_id:
        app._emit_detail('No task selected. Click a task in the table first.')
        return

    task = app.pipeline_tasks.get(app.selected_task_id)
    if not task:
        app._emit_detail('Selected task not found')
        return
    if not task.awaiting_input:
        app._emit_detail('Selected task is not awaiting input.')
        return

    wf = WORKFLOWS.get(task.workflow)
    if not wf:
        app._emit_detail(f'Unknown workflow: {task.workflow}')
        return
    try:
        idx = wf.stages.index(task.current_stage)
    except ValueError:
        app._emit_detail(f'Stage {task.current_stage} not in workflow {wf.name}')
        return
    if idx + 1 >= len(wf.stages):
        app._emit_detail('Task already at last stage; cannot advance.')
        return
    next_stage = wf.stages[idx + 1]

    # Package conversation history into the prompt. Next stage starts fresh
    # (no session resume) so everything it needs to know must be in the text.
    parts = []
    for entry in task.chat_history:
        role = 'User' if entry.get('role') == 'user' else f'Claude ({entry.get("stage", "")})'
        parts.append(f'{role}: {entry.get("content", "")}')
    context = '\n\n'.join(parts)
    prompt = f'{task.original_prompt}\n\n## Conversation\n\n{context}' if context else task.original_prompt
    if summary:
        prompt += f'\n\n## Additional Context\n\n{summary}'

    assert app.exchange is not None
    envelope = task.envelope.model_copy(
        update={
            'stage': next_stage,
            'iteration': 1,
            'original_prompt': prompt,
            'user_reply': None,
            'session_id': None,
        }
    )
    await app.exchange.publish(
        aio_pika.Message(
            body=envelope.model_dump_json().encode(),
            content_type='application/json',
            correlation_id=task.task_id,
        ),
        routing_key=f'task.{next_stage}',
    )

    task.envelope = envelope
    task.awaiting_input = False
    task.status = 'running'
    save_pipeline_state(PIPELINE_STATE_FILE, app.pipeline_tasks)
    app._refresh_task_table()
    app._update_prompt_placeholder()

    app._emit_detail(f'[{task.task_id[:20]}] advanced to {next_stage}')
