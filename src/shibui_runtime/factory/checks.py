"""The checks the API and the orchestrator share (orchestrator D46): `POST /tasks`'s body and checks (api R4, R5), the
422s of a reply, an approval and a cancel (api R9 to R11) and a task's files (inputs R5); and for the run call, a run's
spec read as `POST /tasks`'s body (orchestrator R48), its messages checked as their routes check a request
(orchestrator R50), and the references to their files (inputs R23). A refusal is a `CheckError`, its text the reason in
the API's words; the API answers it with a 422 (`api/app.py`), and the orchestrator refuses the run or the message
with it. The repo's check is the caller's `repo_check`, in the same place of the checks' order: the API passes api
R34's, against the record's workspaces, and the orchestrator R70's for a run and a reply (orchestrator R48, R50). Both
read a recorded version's targets with `recorded_targets` and refuse a repo no workspace has with `no_workspace`, so
that the two give the same words and the same list for the same record."""

from __future__ import annotations

from collections.abc import Callable
from collections.abc import Iterable
from collections.abc import Mapping
from collections.abc import Sequence
from datetime import datetime
from typing import Any
from uuid import UUID
from uuid import uuid4

from pydantic import BaseModel
from pydantic import ValidationError

from shibui_runtime.factory import contracts as c
from shibui_runtime.factory import repos  # the file's repos when a refusal is built, never at import (worker D29)
from shibui_runtime.factory.api_models import MAX_REQUEST_FILE_BYTES
from shibui_runtime.factory.api_models import MAX_REQUEST_FILES
from shibui_runtime.factory.api_models import TEMPLATE_FIELDS
from shibui_runtime.factory.api_models import NewApproval
from shibui_runtime.factory.api_models import NewCancel
from shibui_runtime.factory.api_models import NewMessage
from shibui_runtime.factory.api_models import NewTask
from shibui_runtime.factory.playbooks import validation_errors
from shibui_runtime.factory.store import InputRow
from shibui_runtime.factory.store import TaskRow
from shibui_runtime.factory.template import JobTemplate
from shibui_runtime.factory.template import job_spec

MAX_TEXT_BYTES = 64 * 1024  # api R5 (M3), R9, R10, R11
MAX_TASK_FILES = 50  # inputs D7: a task's files, its `inputs` rows, at most 50 ...
MAX_TASK_FILE_BYTES = 100 * 1024 * 1024  # ... and at most 100 MiB in all
# orchestrator R48: the fields of a run's `template` read as `POST /tasks`'s body, api R4's template fields
RUN_TEMPLATE_FIELDS = ('repo', 'ref', 'prompt', *TEMPLATE_FIELDS)
# api D35: the template's fields whose own fields are the contracts' models', each such field refused when unknown
NESTED: dict[str, type[BaseModel]] = {'tools': c.ToolPolicy, 'limits': c.Limits}
# orchestrator R50: each type of a run's message, and the body model of its route (api R9 to R11)
MESSAGE_BODIES: dict[str, type[BaseModel]] = {'reply': NewMessage, 'approval': NewApproval, 'cancel': NewCancel}


class CheckError(Exception):
    """A check refused the input; the text is its reason, in the API's words."""


RepoCheck = Callable[[str], None]  # a repo's check, which raises to refuse it


def recorded_targets(spec: Mapping[str, Any]) -> list[str]:
    """orchestrator R70, R65's item 9 (D58), api R34: the targets of a recorded spec, the keys of its `repos`, whatever
    a check now says of the rest of it."""
    found = spec.get('repos')
    return list(found) if isinstance(found, Mapping) else []


def no_workspace(repo: str, recorded: Iterable[str]) -> CheckError:
    """orchestrator R70, api R34: the refusal of a repo that no current version names and, until M12's cleanup, that
    the mounted `repos.toml` doesn't hold, naming the recorded targets and the file's repos, each once and sorted, or
    none."""
    names = sorted({*recorded, *repos.REPO_URLS})
    return CheckError(f'no workspace has the repo {repo!r}: recorded: {", ".join(names) or "none"}')


def check_template(template: JobTemplate, prompt: str | None = None, *, repo_check: RepoCheck) -> None:
    """api R5 (and R9 for a reply, whose text is the prompt). The time limit of 3 hours is `Limits`'s, so the
    template's validation refuses it (api D7)."""
    repo_check(template.repo)
    if template.pool != c.DEFAULT_POOL:
        raise CheckError(f'pool {template.pool!r}: only {c.DEFAULT_POOL!r} exists')
    try:
        job = job_spec(
            template,
            job_id=uuid4(),
            task_id=uuid4(),
            session=c.SessionSpec(mode='resume', source_session_id=uuid4()),
            created_at=datetime.now().astimezone(),
            prompt=prompt,
        )
    except ValidationError as e:
        raise CheckError(f'the job spec does not validate: {e.errors()[0]["msg"]}') from e
    size = len(job.model_dump_json().encode())
    if size > c.MAX_SPEC_BYTES:  # api D7, D22, R5
        raise CheckError(f'the job spec is {size} bytes, above 256 KiB')


def check_text(text: str | None, what: str) -> None:
    """api R5, R9 to R11: a text at most 64 KiB of UTF-8."""
    if text is not None and len(text.encode()) > MAX_TEXT_BYTES:
        raise CheckError(f'{what} is above 64 KiB of UTF-8')


def check_inputs(held: Sequence[InputRow], files: Sequence[tuple[str, int]]) -> None:
    """inputs R5: the files, each its name and its size in bytes, against the task's inputs (`held`, its `inputs` rows,
    which a reply refused since Dec 18 2026 doesn't have, inputs D5), each refusal naming the first of the files the
    check refuses: first a name the task holds (inputs D5), then the task's limits (inputs D7), the 50 files before the
    100 MiB."""
    names = {row.name for row in held}
    taken = next((name for name, _ in files if name in names), None)
    if taken is not None:
        raise CheckError(f'file {taken}: the task holds a file of that name already')
    count, total = len(held), sum(row.bytes for row in held)
    for name, size in files:
        count, total = count + 1, total + size
        if count > MAX_TASK_FILES:
            raise CheckError(f'file {name}: a task holds at most {MAX_TASK_FILES} files')
        if total > MAX_TASK_FILE_BYTES:
            raise CheckError(f'file {name}: a task holds at most 100 MiB of files')


def check_playbook(
    name: str | None, playbooks: Mapping[str, bool], *, default: str | None, loader: str
) -> tuple[str, bool]:
    """api R4, R5 (orchestrator R48): the playbook named, or the default one, is one of `playbooks`, each name with
    whether it has `task_template`, the ones `loader` has; the orchestrator has no default, so an empty name names
    none. Returns the name and its flag."""
    chosen = name or default or ''
    if chosen not in playbooks:
        raise CheckError(f'no playbook {chosen!r}: {loader} loaded {", ".join(sorted(playbooks))}')
    return chosen, playbooks[chosen]


def unknown_fields(data: Mapping[str, Any]) -> list[str]:
    """api D35: the fields of `tools` and `limits` that the contracts' `ToolPolicy` and `Limits` don't know, each by its
    path; a value that isn't a mapping is the model's to refuse."""
    found = []
    for name, model in NESTED.items():
        value = data.get(name)
        if isinstance(value, Mapping):
            found += [f'{name}.{key}' for key in value if key not in model.model_fields]
    return found


def task_template_of(
    new: NewTask,
    playbook: str,
    task_template: bool,
    run_template: Mapping[str, Any] | None = None,
    *,
    repo_check: RepoCheck,
) -> JobTemplate | None:
    """api R4, R5: the job template of a playbook with `task_template`, its `tools` and `limits` holding no field the
    contracts don't know (api D35), validated by the template's model; for any other playbook, none, and a template's
    field is refused (its templates declare them), and so is a run's `template` that holds none of api R4's template
    fields (orchestrator R48)."""
    if not task_template:
        given = new.template_fields()
        if given:
            raise CheckError(
                f"playbook {playbook} declares its templates: {', '.join(given)} is a job template's field"
            )
        if run_template is not None and all(run_template.get(name) is None for name in RUN_TEMPLATE_FIELDS):
            raise CheckError('a template for a playbook without task_template')
        check_text(new.prompt, 'the prompt')
        return None
    # the playbook, the source, the Linear issue (linear R40), the request's ID (api R25) and the files (inputs R1) are
    # the task's, not its job template's
    data = new.model_dump(exclude={'playbook', 'source', 'linear_issue', 'request_id', 'files'}, exclude_none=True)
    unknown = unknown_fields(data)
    if unknown:
        raise CheckError(f'the job template holds unknown fields: {", ".join(unknown)}')
    try:
        template = JobTemplate.model_validate(data)
    except ValidationError as e:
        problems = '; '.join(f'{".".join(map(str, err["loc"]))}: {err["msg"]}' for err in e.errors())
        raise CheckError(f'the job template does not validate: {problems}') from None
    check_template(template, repo_check=repo_check)
    return template


def check_task(
    new: NewTask,
    playbooks: Mapping[str, bool],
    *,
    default: str | None,
    loader: str,
    run_template: Mapping[str, Any] | None = None,
    repo_check: RepoCheck,
) -> tuple[str, JobTemplate | None]:
    """api R5's checks of `POST /tasks`, in its order: the playbook, the repo, then the template's or the prompt's.
    `playbooks` holds each name with whether it has `task_template`; returns the playbook's name and the template."""
    playbook, task_template = check_playbook(new.playbook, playbooks, default=default, loader=loader)
    repo_check(new.repo)
    return playbook, task_template_of(new, playbook, task_template, run_template, repo_check=repo_check)


def check_reply(task: TaskRow, text: str, *, repo_check: RepoCheck) -> None:
    """api R9's 422 for the reply's text: for a task with a job template, the job it would start passes api R5 (the
    reply is its prompt), and a stored template that no longer validates refuses it; for any other, the reply is at
    most 64 KiB of UTF-8."""
    if task.template is not None:
        try:
            template = JobTemplate.model_validate(task.template)
        except ValidationError as e:
            raise CheckError(f"the task's job template does not validate: {validation_errors(e)}") from None
        check_template(template, prompt=text, repo_check=repo_check)
    else:
        check_text(text, 'the reply')


# --- the run call (orchestrator R48, R50; inputs R23) ---


def run_task(spec: c.RunSpec) -> NewTask:
    """orchestrator R48: a run's spec read as `POST /tasks`'s body, by its model: the spec's fields but `files` and
    `template`, `linearIssue` as `linear_issue`, and beside them the `template`'s fields that are api R4's template
    fields, the spec's own over the template's; a null counts as absent; `source` is `kubectl` when none is named. A
    `template` key that isn't one of them is refused, whatever its value (api D35)."""
    template = spec.template or {}
    unknown = [name for name in template if name not in RUN_TEMPLATE_FIELDS]
    if unknown:
        raise CheckError(f'the template holds unknown fields: {", ".join(unknown)}')
    data = {name: template[name] for name in RUN_TEMPLATE_FIELDS if template.get(name) is not None}
    own = {
        'playbook': spec.playbook,
        'repo': spec.repo,
        'ref': spec.ref,
        'prompt': spec.prompt,
        'linear_issue': spec.linearIssue,
        'source': spec.source,
    }
    data |= {name: value for name, value in own.items() if value is not None}
    data.setdefault('source', 'kubectl')
    try:
        return NewTask.model_validate(data)
    except ValidationError as e:
        raise CheckError(validation_errors(e)) from None


def check_files(
    files: Sequence[c.RunFile], *, task_id: UUID, message_id: UUID, held: Sequence[InputRow]
) -> list[c.InputFile]:
    """inputs R23: the references, in their order: each a valid `InputFile` (its name, its SHA-256, its size), no name
    twice, its key exactly `input_key(task, message, name)`; at most 20 files and 20 MiB in sum; then inputs R5's two
    checks against the task's inputs. Each refusal names the first file it refuses."""
    checked: list[c.InputFile] = []
    for i, file in enumerate(files):
        try:
            ref = c.InputFile.model_validate(file.model_dump(exclude_none=True))
        except ValidationError as e:
            raise CheckError(f'file {file.name or f"#{i + 1}"}: {validation_errors(e)}') from None
        if any(earlier.name == ref.name for earlier in checked):
            raise CheckError(f'file {ref.name}: the name is given twice')
        key = c.input_key(task_id, message_id, ref.name)
        if ref.key != key:
            raise CheckError(f'file {ref.name}: its key is not {key}')
        checked.append(ref)
    total = 0
    for count, ref in enumerate(checked, start=1):
        total += ref.bytes
        if count > MAX_REQUEST_FILES:
            raise CheckError(f'file {ref.name}: a request holds at most {MAX_REQUEST_FILES} files')
        if total > MAX_REQUEST_FILE_BYTES:
            raise CheckError(f'file {ref.name}: the files are above 20 MiB in all')
    check_inputs(held, [(ref.name, ref.bytes) for ref in checked])
    return checked


def check_message(
    message: c.ObservedMessage, task: TaskRow, held: Sequence[InputRow], *, repo_check: RepoCheck
) -> list[c.InputFile]:
    """orchestrator R50: a run's new message of a known `type`, checked as its route checks the API's request (api R9
    to R11), in its order: the route's body model (its fields, `source` one of the contracts' values; a reply's text,
    an approval's `approved`, which a reply or a cancel doesn't take; no files on an approval or a cancel), then the
    route's 422s, then a reply's files (inputs R23). Returns a reply's files."""
    text_name = 'reason' if message.type == 'cancel' else 'text'
    body: dict[str, Any] = {text_name: message.text, 'source': message.source, 'approved': message.approved}
    if message.files and message.type != 'reply':
        body['files'] = [file.model_dump(exclude_none=True) for file in message.files]
    try:
        MESSAGE_BODIES[message.type].model_validate({k: v for k, v in body.items() if v is not None})
    except ValidationError as e:
        raise CheckError(validation_errors(e)) from None
    if message.type == 'reply':
        check_reply(task, message.text or '', repo_check=repo_check)
        return check_files(message.files or (), task_id=task.id, message_id=UUID(message.name), held=held)
    check_text(message.text, 'the text' if message.type == 'approval' else 'the reason')
    return []
