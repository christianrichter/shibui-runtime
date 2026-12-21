"""What a workspace playbook's tests need (playbooks R19): a task's history with fixed IDs and times, and a template
rendered on it as the orchestrator renders it (`Story`, with the rows and the clock it builds on); the checks on a
prompt's steps, a template's allow and deny rules and the prose's sections; and what no prompt restates of the
factory's workspace file (playbooks D47). `Story` knows no playbook: a finished job's default result comes from its
caller (`results`). With `workspace`, a workspace's name and spec, it checks them and renders with them as the
orchestrator renders with a workspace it holds (playbooks R19, D65); without it, from the conf directory's repos.toml.

It imports only `contracts`, `playbooks`, `store` and `workspaces` of the package, and nothing outside the package's
runtime dependencies (no pytest), so a repo that only installs the package can import it. Nothing in the package
imports it (tests/test_factory_imports.py)."""

from __future__ import annotations

import re
from collections.abc import Callable
from datetime import UTC
from datetime import datetime
from datetime import timedelta
from fnmatch import fnmatchcase
from typing import Any
from uuid import UUID
from uuid import uuid4

from shibui_runtime.factory import contracts as c
from shibui_runtime.factory import workspaces
from shibui_runtime.factory.playbooks import Playbook
from shibui_runtime.factory.playbooks import RenderedJob
from shibui_runtime.factory.playbooks import Workspace
from shibui_runtime.factory.playbooks import render_job
from shibui_runtime.factory.store import InputRow
from shibui_runtime.factory.store import JobRow
from shibui_runtime.factory.store import MessageRow
from shibui_runtime.factory.store import TaskRow

T0 = datetime(2026, 11, 2, 9, 0, tzinfo=UTC)

TEMPLATE: dict[str, Any] = {
    'repo': 'alpha',
    'ref': 'master',
    'prompt': 'Read note.txt and report the code word.',
    'result_schema': {'type': 'object', 'properties': {'answer': {'type': 'string'}}, 'required': ['answer']},
    'tools': {'disallowed_tools': ['Edit', 'Write', 'NotebookEdit']},
    'model': 'haiku',
    'effort': 'medium',
    'limits': {'timeout_s': 1800, 'max_turns': 50},
    'pool': 'default',
}


class Clock:
    """A clock the tests move; each reading is a microsecond later, so rows created in turn have an order."""

    def __init__(self, start: datetime = T0) -> None:
        self.at = start

    def __call__(self) -> datetime:
        self.at += timedelta(microseconds=1)
        return self.at

    def advance(self, seconds: float) -> None:
        self.at += timedelta(seconds=seconds)


def task_row(at: datetime = T0, **fields: Any) -> TaskRow:
    values: dict[str, Any] = {
        'id': uuid4(),
        'repo': 'alpha',
        'ref': 'master',
        'playbook': 'job',
        'template': TEMPLATE,
        'state': 'running',
        'source': 'api',
        'created_at': at,
        'updated_at': at,
    }
    values.update(fields)
    return TaskRow.model_validate(values)


def job_row(task_id: UUID, at: datetime = T0, **fields: Any) -> JobRow:
    job_id = fields.pop('id', uuid4())
    session_id = fields.pop('session_id', uuid4())
    values: dict[str, Any] = {
        'id': job_id,
        'task_id': task_id,
        'state': 'queued',
        'spec': {'job_id': str(job_id), 'session': {'mode': 'new', 'session_id': str(session_id)}},
        'session_id': session_id,
        'created_at': at,
    }
    values.update(fields)
    return JobRow.model_validate(values)


def message_row(task_id: UUID, at: datetime = T0, **fields: Any) -> MessageRow:
    values: dict[str, Any] = {
        'id': uuid4(),
        'task_id': task_id,
        'kind': 'prompt',
        'text': 'hello',
        'source': 'api',
        'created_at': at,
    }
    values.update(fields)
    return MessageRow.model_validate(values)


# --- a task's history, rendered (playbooks R7 to R10) ---

TASK_ID = UUID('7a51c0de-0000-4000-8000-000000000000')


class Story:
    """A task, its messages and its jobs, oldest first, every ID from a counter and every time from a clock, so that a
    prompt renders the same each time; `render` renders a template for the task's next job. With `attached`, every
    message comes with a file (inputs R10), whose IDs and times take nothing from the counter or the clock. A finished
    job added without a result takes `results(<template>)`; without `results`, that is a ValueError. With `workspace`,
    a workspace's name and spec, the spec is checked as orchestrator R65 checks a call's but for its item 9, then the
    repo against its targets, and the first failure is a ValueError; its jobs render with it, its version R65's
    (playbooks R19)."""

    def __init__(
        self,
        book: Playbook,
        repo: str,
        *,
        prompt: str,
        attached: bool = False,
        results: Callable[[str], dict[str, Any]] | None = None,
        workspace: tuple[str, c.WorkspaceSpec] | None = None,
        **task_fields: Any,
    ) -> None:
        self.workspace: Workspace | None = None
        if workspace is not None:
            name, spec = workspace
            failure = workspaces.message(workspaces.check(name, spec))
            if failure is not None:
                raise ValueError(failure)
            if repo not in spec.repos:
                raise ValueError(f'the repo {repo!r} is not a target of the workspace {name!r}')
            self.workspace = Workspace(name, workspaces.version(spec), spec)
        self.book = book
        self.clock = Clock()
        self.count = 0
        self.attached = attached
        self.results = results
        fields: dict[str, Any] = {'id': TASK_ID, 'repo': repo, 'playbook': book.name, 'template': None}
        fields.update(task_fields)
        self.task: TaskRow = task_row(self.clock(), **fields)
        self.messages: list[MessageRow] = []
        self.jobs: list[JobRow] = []
        self.inputs: list[InputRow] = []
        self.say('prompt', prompt)

    def next_id(self) -> UUID:
        self.count += 1
        return UUID(f'{self.count:08x}-0000-4000-8000-{self.count:012x}')

    def say(self, kind: str, text: str, **fields: Any) -> MessageRow:
        message = message_row(self.task.id, self.clock(), id=self.next_id(), kind=kind, text=text, **fields)
        self.messages.append(message)
        if self.attached:
            name = f'file-{len(self.messages)}.png'
            key = c.input_key(self.task.id, message.id, name)
            row = InputRow(
                task_id=self.task.id, message_id=message.id, name=name, key=key, sha256='0' * 64, bytes=7,
                created_at=message.created_at,
            )  # fmt: skip
            self.inputs.append(row)
        return message

    def add(
        self,
        template: str,
        state: str = 'finished',
        result: dict[str, Any] | None = None,
        *,
        reported: bool = True,
        **fields: Any,
    ) -> JobRow:
        session = self.next_id()
        if state == 'finished' and result is None:
            if self.results is None:
                raise ValueError(f'a finished {template} job without a result, and no `results` to take it from')
            result = self.results(template)
        job = job_row(
            self.task.id,
            self.clock(),
            id=self.next_id(),
            template=template,
            state=state,
            result=result if state == 'finished' else None,
            session_id=session,
            reported_session_id=session if reported else None,
            ended_at=self.clock(),
            **fields,
        )
        self.jobs.append(job)
        return job

    def render(
        self,
        template: str,
        *,
        params: dict[str, Any] | None = None,
        source_job: UUID | None = None,
    ) -> str:
        """The prompt of the next job, rendered as the orchestrator renders it (playbooks R7 to R9). A new session's ID
        is random, but no template prints it: it only tells a resumed session from a new one."""
        return self.job(template, params=params, source_job=source_job).spec.prompt or ''

    def job(
        self,
        template: str,
        *,
        params: dict[str, Any] | None = None,
        source_job: UUID | None = None,
    ) -> RenderedJob:
        """The next job as `render` renders it, its spec whole."""
        job = render_job(
            self.book,
            template,
            task=self.task,
            messages=self.messages,
            jobs=self.jobs,
            created_at=self.clock(),
            job_id=self.next_id(),
            params=params,
            source_job=source_job,
            inputs=self.inputs,
            workspace=self.workspace,
        )
        assert [i.name for i in job.spec.inputs] == [i.name for i in self.inputs if not self._refused(i.message_id)]
        return job

    def _refused(self, message_id: UUID) -> bool:
        return next(m for m in self.messages if m.id == message_id).refused


# --- the checks on a prompt, a template's tools and the prose (playbooks D46, D47) ---

# playbooks D47: what the factory's workspace file, docker/workspace.md, says, which no prompt restates; a workspace's
# tests add its own rules' phrases
RESTATED = ('/tmp', 'worktree', 'The worker creates', "can't parse")  # noqa: S108 (a phrase, not a path)


def flat(text: str | None) -> str:
    return re.sub(r'\s+', ' ', text or '')


def steps_of(prompt: str) -> dict[int, str]:
    """A prompt's top-level numbered steps, those after `## The steps` when it has that heading, up to the next
    heading, each flattened (an indented list stays in its step)."""
    body = prompt.split('## The steps', 1)[1] if '## The steps' in prompt else prompt
    body = re.split(r'\n## ', body, maxsplit=1)[0]
    parts = re.split(r'\n(\d+)\. ', '\n' + body)
    return {int(n): flat(text) for n, text in zip(parts[1::2], parts[2::2], strict=True)}


def rule_globs(rules: tuple[str, ...], tool: str) -> list[str]:
    """The globs of a list's `<tool>(<glob>)` rules."""
    return [r[len(tool) + 1 : -1] for r in rules if r.startswith(f'{tool}(') and r.endswith(')')]


def refuses(tools: c.ToolPolicy | None, command: str) -> bool:
    """Whether a template's deny list refuses a Bash command: `Bash` itself, or a `Bash(<glob>)` rule that the whole
    command matches, `*` matching any text."""
    assert tools is not None
    return 'Bash' in tools.disallowed_tools or any(
        fnmatchcase(command, g) for g in rule_globs(tools.disallowed_tools, 'Bash')
    )


def allows(tools: c.ToolPolicy | None, command: str) -> bool:
    """Whether a headless job may run a Bash command: an allow rule takes it (nobody answers a prompt), and no deny rule
    refuses it."""
    assert tools is not None
    taken = 'Bash' in tools.allowed_tools or any(
        fnmatchcase(command, g) for g in rule_globs(tools.allowed_tools, 'Bash')
    )
    return taken and not refuses(tools, command)


def section(prose: str, title: str) -> str:
    """The prose's section headed `## <n>. <title>` or `## <title>`, flattened, up to the next heading."""
    found = re.search(rf'^## (?:\d+\. )?{re.escape(title)}\n(.*?)(?=^## |\Z)', prose, re.S | re.M)
    assert found, title
    return flat(found.group(1))
