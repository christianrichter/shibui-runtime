"""Rendering a template into a job spec (docs/specs/playbooks.md R7 to R10).

The context is the task, its messages and its earlier jobs as the store holds them (R7); the decision adds the
template's `params`, a fork's `source_job` and the router's `notes`, which reach the prompt only in the section code
appends (D2, R8). Every job of a repo gets the repo's MCP servers in its tools (D43), and every job the inputs of the
messages its render takes (inputs R10), which no prompt names. A repo of a workspace (orchestrator R70) renders from
the workspace its caller passes, with the version the caller took (D65): its forge, its servers and the job spec's
`workspace`; until M12's cleanup a repo of no workspace renders from `REPO_URLS` and `REPO_MCP_SERVERS`, without the
field (orchestrator D60). A rendering error is the decision's verdict (orchestrator R33's `render`).
"""

from __future__ import annotations

from collections.abc import Mapping
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any
from uuid import UUID
from uuid import uuid4

import jinja2
from jsonschema import Draft202012Validator
from pydantic import ValidationError

from shibui_runtime.factory import contracts as c
from shibui_runtime.factory import repos  # the repo map when a job renders, never at import (worker D29)
from shibui_runtime.factory.playbooks.load import Fork
from shibui_runtime.factory.playbooks.load import Playbook
from shibui_runtime.factory.playbooks.load import Resume
from shibui_runtime.factory.playbooks.load import Template
from shibui_runtime.factory.repos import WORK_ROOT
from shibui_runtime.factory.repos import ForgeError
from shibui_runtime.factory.store.base import InputRow
from shibui_runtime.factory.store.base import JobRow
from shibui_runtime.factory.store.base import MessageRow
from shibui_runtime.factory.store.base import TaskRow
from shibui_runtime.factory.template import JobTemplate

NOTES_HEADING = '## Notes from the router'  # R8
ENDED = ('finished', 'failed')  # an ended job a fork may name (D3, R9)


class RenderError(Exception):
    """The job doesn't render, validate or fit (R7, R8): the decision's verdict, which goes back to the router."""


@dataclass(frozen=True)
class Workspace:
    """D65, orchestrator R69, R70: a workspace a job of one of its targets renders with, its name, its version
    (orchestrator R65's, which its holder took) and its spec."""

    name: str
    version: str
    spec: c.WorkspaceSpec


@dataclass(frozen=True)
class RenderedJob:
    """A job as R7 to R9 render it, before it is stored: its spec, and what its row records besides."""

    spec: c.ClaudeJob
    template: str
    phase: str
    params: dict[str, Any]
    session_id: UUID  # the session the job writes to (store R7)
    resumes_job_id: UUID | None  # the job whose session it resumes or forks (R9)


def short(value: object) -> str:
    """store D2: the first 8 hex digits."""
    return str(value)[:8]


def validation_errors(error: ValidationError) -> str:
    """A spec that doesn't validate, on one line (R8; orchestrator R21a): each error's dotted `loc`, or `(job)`, and
    its `msg`, joined with `; `; not pydantic's multi-line text with its URLs."""
    return '; '.join(f'{".".join(map(str, e["loc"])) or "(job)"}: {e["msg"]}' for e in error.errors())


def project_dir(repo: str) -> str:
    """The directory under `~/.claude/projects/` a job's transcript is written to (contracts' `project_dir_name`)."""
    return c.project_dir_name(str(WORK_ROOT / repo))


def visible_messages(messages: Sequence[MessageRow]) -> list[MessageRow]:
    """The messages a job sees: a refused one changed nothing (orchestrator R6a), so it isn't the task's (D16)."""
    return [m for m in messages if not m.refused]


def spec_inputs(messages: Sequence[MessageRow], inputs: Sequence[InputRow]) -> list[dict[str, Any]]:
    """inputs R10, D6: the inputs of the messages a job sees (`messages` oldest first, the refused left out), by
    message, oldest first, then by name."""
    place = {m.id: i for i, m in enumerate(visible_messages(messages))}
    kept = sorted((row for row in inputs if row.message_id in place), key=lambda row: (place[row.message_id], row.name))
    return [{'name': row.name, 'key': row.key, 'sha256': row.sha256, 'bytes': row.bytes} for row in kept]


def task_spec(task: TaskRow, messages: Sequence[MessageRow]) -> str | None:
    """D5: the spec a `spec_field` set, and the task's first message until there is one."""
    if task.spec is not None:
        return task.spec
    first = next((m for m in messages if m.kind == 'prompt'), None)
    return first.text if first is not None else None


def _job_view(job: JobRow) -> dict[str, Any]:
    """R7's fields of a job, as JSON values (IDs and times as text, so a template compares them with a result's)."""
    data = job.model_dump(mode='json')
    keys = (
        'id', 'template', 'state', 'attempt', 'result', 'failure_reason', 'failure_detail', 'session_id',
        'reported_session_id', 'cost_usd', 'created_at', 'ended_at',
    )  # fmt: skip
    return {key: data[key] for key in keys}


def context(
    playbook: Playbook,
    *,
    task: TaskRow,
    messages: Sequence[MessageRow],
    jobs: Sequence[JobRow],
    job_id: UUID,
    session_id: UUID,
    resumed: bool,
    params: Mapping[str, Any],
    url: str | None = None,
) -> dict[str, Any]:
    """R7: what a template's prompt and `ref` are rendered with; `url` the repo's in its workspace (D65), none for a
    repo of `REPO_URLS`. Values are inserted as they are: a message's text is never rendered as a template."""
    shown = visible_messages(messages)
    views = [_job_view(j) for j in jobs]
    finished: dict[str, Any] = dict.fromkeys(playbook.templates)
    for view in views:  # oldest first, so the newest stays
        if view['template'] in finished and view['state'] == 'finished':
            finished[view['template']] = view
    return {
        'task': {
            'id': str(task.id),
            'short': short(task.id),
            'repo': task.repo,
            'ref': task.ref,
            'playbook': task.playbook,
            'spec': task_spec(task, shown),
            'phase': task.phase,
            'forge': repos.forge(task.repo, url),  # D32, D65: ForgeError for a repo or host the factory doesn't know
            'linear_issue': task.linear_issue,  # D34, linear R41: none without one
        },
        'messages': [
            {
                'kind': m.kind,
                'text': m.text,
                'source': m.source,
                'approved': m.approved,
                'approves_job_id': str(m.approves_job_id) if m.approves_job_id else None,  # D51
                'created_at': m.created_at.isoformat(),
            }
            for m in shown
        ],
        'jobs': views,
        'finished': finished,
        'job': {
            'id': str(job_id),
            'session_id': str(session_id),
            'resumed': resumed,
            'project_dir': project_dir(task.repo),
        },
        'params': dict(params),
    }


def params_errors(template: Template, params: Mapping[str, Any]) -> list[str]:
    """What's wrong with a decision's `params` against the template's `params` schema (orchestrator R33.2)."""
    validator = Draft202012Validator(template.params)
    return [
        f'{"/".join(map(str, e.absolute_path)) or "(params)"}: {e.message}' for e in validator.iter_errors(dict(params))
    ]


def fork_problem(job_id: UUID, state: str, reported: bool) -> str | None:
    """D3, R9 (orchestrator R33.2): why a fork can't take this job's session, or None: the job must have ended
    (`finished` or `failed`) and reported a session. Guard 2 and `session_for` say it with this one text."""
    if state in ENDED and reported:
        return None
    return (
        f'source_job {short(job_id)} is {state} and reported {"a session" if reported else "no session"}: a fork '
        'needs an ended job (finished or failed) that reported a session'
    )


def session_for(
    template: Template, jobs: Sequence[JobRow], source_job: UUID | None
) -> tuple[c.SessionSpec, UUID | None]:
    """R9: the session and the job whose session it resumes or forks (D18: a resume on every decision)."""
    mode = template.front.session
    if isinstance(mode, Resume):
        for i in range(len(jobs) - 1, -1, -1):
            job = jobs[i]
            if job.template not in mode.resume or job.reported_session_id is None:
                continue
            # orchestrator R8's "reported": a session a later job found missing is passed over
            missing = any(
                later.failure_reason == 'session_restore' and later.session_id == job.reported_session_id
                for later in jobs[i + 1 :]
            )
            if not missing:
                return c.SessionSpec(mode='resume', source_session_id=job.reported_session_id), job.id
        return c.SessionSpec(mode='new', session_id=uuid4()), None
    if isinstance(mode, Fork):
        if source_job is None:
            raise RenderError(f'template {template.name} forks the session of a job the decision names: no source_job')
        source = next((j for j in jobs if j.id == source_job), None)
        if source is None:
            raise RenderError(f'source_job {source_job} is not a job of the task')
        problem = fork_problem(source.id, source.state, source.reported_session_id is not None)
        if problem is not None:
            raise RenderError(problem)
        return c.SessionSpec(mode='fork', session_id=uuid4(), source_session_id=source.reported_session_id), source.id
    return c.SessionSpec(mode='new', session_id=uuid4()), None


def _render(template: jinja2.Template, values: dict[str, Any], what: str) -> str:
    try:
        return template.render(values)
    except jinja2.UndefinedError as e:
        raise RenderError(f'{what}: an undefined variable: {e.message}') from None
    except jinja2.exceptions.SecurityError as e:
        raise RenderError(f'{what}: the sandbox refused: {e}') from None
    except Exception as e:  # a template's own error (a filter on a None, a division) is the decision's verdict too
        raise RenderError(f'{what}: {type(e).__name__}: {e}') from None


def newest_reply(messages: Sequence[MessageRow]) -> MessageRow | None:
    replies = [m for m in visible_messages(messages) if m.kind == 'reply']
    return replies[-1] if replies else None


def with_notes(prompt: str, notes: str | None) -> str:
    """R8: the router's notes, in a last section code appends (D2); its own words reach a job nowhere else."""
    if not notes or not notes.strip():
        return prompt
    return f'{prompt.rstrip()}\n\n{NOTES_HEADING}\n\n{notes.strip()}\n'


def budget(template_budget: float | None, playbook: Playbook, task: TaskRow) -> float | None:
    """R8, orchestrator R37, R41: the smaller of the template's budget and what is left of the stint's
    `max_cost_usd`. A stint with nothing left is refused by guard 3 first."""
    cap = playbook.front.limits.max_cost_usd
    left = None if cap is None else cap - task.stint_cost_usd
    candidates = [b for b in (template_budget, left) if b is not None]
    return min(candidates) if candidates else None


def with_repo_servers(tools: dict[str, Any], servers: Sequence[str]) -> dict[str, Any]:
    """D43, R8 (worker R34, D31): the template's `mcp_servers` followed by the repo's that aren't there yet, and its
    `allowed_tools` followed by `mcp__<name>` for each of them not there yet; nothing else changes."""
    mcp_servers = list(tools.get('mcp_servers', ()))
    allowed = list(tools.get('allowed_tools', ()))
    for name in servers:
        if name not in mcp_servers:
            mcp_servers.append(name)
        if f'mcp__{name}' not in allowed:
            allowed.append(f'mcp__{name}')
    return {**tools, 'mcp_servers': mcp_servers, 'allowed_tools': allowed}


def job_workspace(workspace: Workspace, repo: str, servers: Sequence[str]) -> dict[str, Any]:
    """D65, contracts R25: the job's part of its workspace: its name and version, the repo's URL, its context repos in
    its list's order with their URLs, the catalog's entry, as it is, of each of `servers` (the merged
    `tools.mcp_servers`) and the rules. A server the catalog lacks raises RenderError."""
    spec = workspace.spec
    catalog = spec.mcpServers or {}
    for server in servers:
        if server not in catalog:
            raise RenderError(f'the MCP server {server!r} is not in the catalog of the workspace {workspace.name!r}')
    urls = {name: entry.url for name, entry in (spec.contextRepos or {}).items()}
    urls |= {name: entry.url for name, entry in spec.repos.items()}
    target = spec.repos[repo]
    return {
        'name': workspace.name,
        'version': workspace.version,
        'url': target.url,
        'context': [{'name': name, 'url': urls[name]} for name in target.context or ()],
        'mcp_servers': {server: catalog[server] for server in servers},
        'rules': spec.rules or '',
    }


def render_job(
    playbook: Playbook,
    template_name: str,
    *,
    task: TaskRow,
    messages: Sequence[MessageRow],
    jobs: Sequence[JobRow],
    created_at: datetime,
    job_id: UUID | None = None,
    params: Mapping[str, Any] | None = None,
    source_job: UUID | None = None,
    notes: str | None = None,
    inputs: Sequence[InputRow] = (),
    workspace: Workspace | None = None,
) -> RenderedJob:
    """R7 to R9: the job spec of a new job of `template_name`, `attempt` 1. `jobs` are the task's jobs so far, oldest
    first; `messages` its messages, oldest first; `inputs` the task's (inputs R10); `workspace` the one that has the
    task's repo as a target (D65), none for a repo of `REPO_URLS` (orchestrator D60). Raises RenderError."""
    target = workspace.spec.repos[task.repo] if workspace is not None else None
    template = playbook.templates.get(template_name)
    if template is None:
        raise RenderError(f'playbook {playbook.name} has no template {template_name!r}')
    params = dict(params or {})
    problems = params_errors(template, params)
    if problems:
        raise RenderError(f'params of {template_name}: {"; ".join(problems)}')
    job_id = job_id or uuid4()
    session, resumes = session_for(template, jobs, source_job)
    session_id = session.session_id or session.source_session_id
    assert session_id is not None

    fields: dict[str, Any]
    if playbook.front.task_template:  # R4: the task's job template, its prompt not rendered
        if task.template is None:
            raise RenderError(f'playbook {playbook.name} runs the task template, and the task carries none')
        job_template = JobTemplate.model_validate(task.template)
        if jobs:
            reply = newest_reply(messages)
            if reply is None:
                raise RenderError(
                    f'a later job of playbook {playbook.name} takes its prompt from a reply: there is none'
                )
            prompt = reply.text
        else:
            prompt = job_template.prompt
        fields = job_template.model_dump(mode='json', exclude={'prompt', 'pool'})
        template_budget = job_template.limits.max_budget_usd
    else:
        try:
            values = context(
                playbook,
                task=task,
                messages=messages,
                jobs=jobs,
                job_id=job_id,
                session_id=session_id,
                resumed=session.mode == 'resume',
                params=params,
                url=target.url if target is not None else None,
            )
        except ForgeError as e:  # D32: the decision's verdict (R7), never a default forge
            raise RenderError(f'the forge of repo {task.repo!r}: {e}') from None
        prompt = _render(template.prompt, values, f'the prompt of {template_name}')
        ref = _render(template.ref, values, f'the ref of {template_name}').strip() if template.ref else task.ref
        assert template.tools is not None
        assert template.limits is not None
        fields = {
            'repo': task.repo,
            'ref': ref,
            'result_schema': template.schema,
            'tools': template.tools.model_dump(mode='json'),
            'model': template.front.model,
            'effort': template.front.effort,
            'limits': template.limits.model_dump(mode='json'),
        }
        template_budget = template.limits.max_budget_usd
    fields['repo'] = task.repo
    servers = repos.REPO_MCP_SERVERS.get(task.repo, ()) if target is None else target.mcpServers or ()
    fields['tools'] = with_repo_servers(fields['tools'], servers)  # D43, D65
    if workspace is not None:  # D65: the field counts in R8's 256 KiB below
        fields['workspace'] = job_workspace(workspace, task.repo, fields['tools']['mcp_servers'])
    fields['limits'] = {**fields['limits'], 'max_budget_usd': budget(template_budget, playbook, task)}
    try:
        spec = c.ClaudeJob.model_validate(
            {
                **fields,
                'job_id': job_id,
                'task_id': task.id,
                'attempt': 1,
                'pool': c.DEFAULT_POOL,
                'session': session,
                'prompt': with_notes(prompt, notes),
                'created_at': created_at,
                'inputs': spec_inputs(messages, inputs),
            }
        )
    except ValidationError as e:
        raise RenderError(f'the job spec of {template_name} does not validate: {validation_errors(e)}') from None
    size = len(spec.model_dump_json().encode())
    if size > c.MAX_SPEC_BYTES:  # R8: a job spec's JSON is at most 256 KiB (api D22)
        raise RenderError(f'the job spec of {template_name} is {size} bytes, above {c.MAX_SPEC_BYTES} (256 KiB)')
    return RenderedJob(spec, template_name, template.front.phase, params, session_id, resumes)
