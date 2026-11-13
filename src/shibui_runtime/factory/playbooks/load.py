"""Loading and checking playbooks (docs/specs/playbooks.md R1 to R6).

A playbook is the folder `playbooks/<name>/`: `playbook.md` (YAML front matter, then the prose the router reads) and,
per template, `<template>.md` (front matter, then the Jinja2 prompt) with `<template>.schema.json`, the job's result
schema. Everything a workflow needs comes through these files (DESIGN.md principle 7): the orchestrator's, the API's
and the store's code names no playbook, no template and no result field.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Mapping
from dataclasses import dataclass
from dataclasses import field
from pathlib import Path
from typing import Annotated
from typing import Any
from typing import Literal

import jinja2
import yaml
from jinja2.sandbox import SandboxedEnvironment
from jsonschema import Draft202012Validator
from jsonschema import exceptions as schema_errors
from pydantic import BaseModel
from pydantic import ConfigDict
from pydantic import Field
from pydantic import ValidationError
from pydantic import field_validator

from shibui_runtime.factory import contracts as c

# R1: the image's copy; the orchestrator and the API read FACTORY_PLAYBOOKS_DIR, default this path (`srt replay`
# takes --playbooks)
PLAYBOOKS_DIR = Path('/home/richter/factory/playbooks')
MAX_TIMEOUT_S = 10_800  # R3, R5: a job's time limit, at most 3 hours (api D7)
DEFAULT_ROUTER_MODEL = 'claude-haiku-5-5'  # R2
DEFAULT_PLAYBOOK = 'question'  # R1: FACTORY_DEFAULT_PLAYBOOK's default, the API's setting (api R4)

_NAME = re.compile(r'^[a-z0-9][a-z0-9-]*$')  # R1: as the contracts' pool names
_SCHEMA_SUFFIX = '.schema.json'
# R4: what the front matter of a `task_template` playbook's template may hold
TASK_TEMPLATE_FIELDS = frozenset({'description', 'phase', 'session', 'retry'})


class PlaybookError(Exception):
    """A playbook fails a check of R5: the start stops, with the file and the check."""

    def __init__(self, path: Path, check: str) -> None:
        super().__init__(f'{path}: {check}')
        self.path = path
        self.check = check


# --- the front matter (R2, R3): a field that isn't one of them, or a value of the wrong type, is refused (R5) ---


class _Front(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True, frozen=True)


class Approval(_Front):
    """A job of `before` needs Christian's approval of the task's newest job of `after` (R2, orchestrator R33.4)."""

    before: str
    after: str


class PlaybookLimits(_Front):
    """R2: every limit counts per stint (orchestrator R41)."""

    max_jobs: int | None = Field(default=None, gt=0, description="A stint's jobs in all, retries not counted.")
    max_cost_usd: float | None = Field(default=None, gt=0, description="A stint's cost, the router's calls included.")
    per_template: dict[str, int] = Field(default_factory=dict, description="A template's jobs per stint.")


class PlaybookFront(_Front):
    description: str
    first: str
    templates: list[str] = Field(min_length=1)
    limits: PlaybookLimits = PlaybookLimits()
    approvals: list[Approval] = []
    task_template: bool = False
    router_model: str = DEFAULT_ROUTER_MODEL


Trigger = Literal['reply', 'approval', 'rejection', 'result', 'lost']  # R3, R9: a decision's trigger, by its kind (D18)


class Resume(_Front):
    """`{resume: [<template>, …]}`: the session the newest job of these templates reported (R9); with `on`, only for a
    decision whose trigger it names, and a new session otherwise (R3, R5, D18)."""

    resume: list[str] = Field(min_length=1)
    on: Annotated[list[Trigger], Field(min_length=1)] | None = None

    @field_validator('on')
    @classmethod
    def _each_once(cls, value: list[Trigger] | None) -> list[Trigger] | None:
        """R5: a trigger at most once."""
        if value is not None:
            twice = sorted({t for t in value if value.count(t) > 1})
            if twice:
                raise ValueError(f'`on` names {", ".join(twice)} twice')
        return value


class Fork(_Front):
    """`{fork: chosen}`: the session of the ended job the decision names as `source_job` (R9)."""

    fork: Literal['chosen']


Retry = Literal['none', 'fresh', 'resume']


class TemplateFront(_Front):
    description: str
    phase: str
    session: Literal['new'] | Resume | Fork
    retry: Retry
    ref: str | None = None
    model: str | None = None
    effort: Literal['low', 'medium', 'high', 'xhigh', 'max'] | None = None
    tools: dict[str, Any] = {}
    limits: dict[str, Any] | None = None
    params: dict[str, Any] | None = None
    router_fields: list[str] = []
    user_field: str | None = None
    mr_fields: list[str] = []
    spec_field: str | None = None


# --- the loaded playbook ---

EMPTY_PARAMS: dict[str, Any] = {'type': 'object', 'properties': {}, 'additionalProperties': False}  # R3's default


def sandbox() -> SandboxedEnvironment:
    """R7: Jinja2's sandbox, an undefined variable an error, no autoescaping."""
    return SandboxedEnvironment(undefined=jinja2.StrictUndefined, autoescape=False, keep_trailing_newline=True)


@dataclass(frozen=True)
class Template:
    name: str
    path: Path
    front: TemplateFront
    source: str  # the prompt, before rendering
    prompt: jinja2.Template
    ref: jinja2.Template | None
    schema: dict[str, Any] | None  # None for a `task_template` playbook's template (R4)
    params: dict[str, Any]
    tools: c.ToolPolicy | None
    limits: c.Limits | None

    def spec_of(self, result: Mapping[str, Any] | None) -> str | None:
        """R10: the task's spec from a finished job's result, when the template has a `spec_field` and the result a
        value there; a string as it is, any other value as JSON."""
        if self.front.spec_field is None or not result or result.get(self.front.spec_field) is None:
            return None
        value = result[self.front.spec_field]
        return value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)


@dataclass(frozen=True)
class Playbook:
    name: str
    path: Path
    front: PlaybookFront
    prose: str
    templates: dict[str, Template]  # every template in the folder; the router may start those of `front.templates`
    version: str  # R6
    files: tuple[str, ...] = field(default=())

    @property
    def allowed(self) -> list[str]:
        return list(self.front.templates)


# --- reading the files ---

_BOOL = 'tag:yaml.org,2002:bool'


class _FrontLoader(yaml.SafeLoader):
    """R3, D18: PyYAML's safe loader with YAML 1.2's booleans only (`true`, `false`), so `on`, `off`, `yes` and `no`
    stay strings: YAML 1.1's `on` would turn `session: {resume: [plan], on: [reply]}`'s key into `True`."""


_FrontLoader.yaml_implicit_resolvers = {
    first: [(tag, pattern) for tag, pattern in resolvers if tag != _BOOL]
    for first, resolvers in yaml.SafeLoader.yaml_implicit_resolvers.items()
}
_FrontLoader.add_implicit_resolver(_BOOL, re.compile(r'^(?:true|True|TRUE|false|False|FALSE)$'), list('tTfF'))


def split_front_matter(path: Path, text: str) -> tuple[dict[str, Any], str]:
    """YAML between `---` lines at the top, then the body; its booleans are YAML 1.2's (`_FrontLoader`)."""
    lines = text.splitlines(keepends=True)
    if not lines or lines[0].rstrip('\r\n') != '---':
        raise PlaybookError(path, 'no front matter: the file must start with a line `---`')
    for i in range(1, len(lines)):
        if lines[i].rstrip('\r\n') == '---':
            try:
                front = yaml.load(''.join(lines[1:i]), Loader=_FrontLoader)  # noqa: S506 (a SafeLoader)
            except yaml.YAMLError as e:
                raise PlaybookError(path, f'the front matter is not valid YAML: {e}') from e
            if front is None:
                front = {}
            if not isinstance(front, dict):
                raise PlaybookError(path, 'the front matter is not a mapping')
            return front, ''.join(lines[i + 1 :])
    raise PlaybookError(path, 'the front matter has no closing line `---`')


def _problems(error: ValidationError) -> str:
    """pydantic's errors, each with where it is; a field the model doesn't have says so (R5's first check)."""
    found = []
    for err in error.errors():
        where = '.'.join(map(str, err['loc'])) or '(the whole)'
        found.append(f'{where}: not a field it takes' if err['type'] == 'extra_forbidden' else f'{where}: {err["msg"]}')
    return '; '.join(found)


def _front[T: BaseModel](model: type[T], path: Path, data: dict[str, Any]) -> T:
    try:
        return model.model_validate(data)
    except ValidationError as e:
        raise PlaybookError(path, f'front matter: {_problems(e)}') from None


def _object_schema(path: Path, schema: Any, what: str) -> dict[str, Any]:
    """R5: a valid JSON Schema (Draft 2020-12) that describes an object."""
    if not isinstance(schema, dict):
        raise PlaybookError(path, f'{what} is not a JSON object')
    try:
        Draft202012Validator.check_schema(schema)
    except schema_errors.SchemaError as e:
        raise PlaybookError(path, f'{what} is not a valid JSON Schema (Draft 2020-12): {e.message}') from None
    if schema.get('type') != 'object':
        raise PlaybookError(path, f'{what} does not describe an object (`"type": "object"`)')
    return schema


def _contract[T: BaseModel](model: type[T], path: Path, value: Any, what: str) -> T:
    """R5: `tools` and `limits` as the contracts' models take them; a field they don't know is refused too, since they
    ignore it (contracts R9) and a misspelt deny list would be lost."""
    if not isinstance(value, dict):
        raise PlaybookError(path, f'{what} is not a mapping')
    unknown = sorted(set(value) - set(model.model_fields))
    if unknown:
        raise PlaybookError(path, f'{what}: fields the contracts do not know: {", ".join(unknown)}')
    try:
        return model.model_validate(value)
    except ValidationError as e:
        raise PlaybookError(path, f'{what}: {_problems(e)}') from None


def _compile(env: SandboxedEnvironment, path: Path, source: str, what: str) -> jinja2.Template:
    try:
        return env.from_string(source)
    except jinja2.TemplateSyntaxError as e:
        raise PlaybookError(path, f'{what} does not compile as Jinja2 (line {e.lineno}): {e.message}') from None


def version_of(folder: Path) -> tuple[str, tuple[str, ...]]:
    """R6: the SHA-256 of the folder's files, in the order of their paths, each path and its bytes."""
    digest = hashlib.sha256()
    names = []
    for path in sorted(p for p in folder.rglob('*') if p.is_file()):
        rel = path.relative_to(folder).as_posix()
        data = path.read_bytes()
        digest.update(f'{rel}\0{len(data)}\0'.encode())
        digest.update(data)
        names.append(rel)
    return digest.hexdigest(), tuple(names)


def _load_template(env: SandboxedEnvironment, folder: Path, name: str, task_template: bool) -> Template:
    path = folder / f'{name}.md'
    data, body = split_front_matter(path, path.read_text())
    front = _front(TemplateFront, path, data)
    schema_path = folder / f'{name}{_SCHEMA_SUFFIX}'
    if task_template:
        extra = sorted(set(data) - TASK_TEMPLATE_FIELDS)
        if extra:
            raise PlaybookError(
                path,
                f'a task_template playbook takes these from the task (R4), not its front matter: {", ".join(extra)}',
            )
        if schema_path.exists():
            raise PlaybookError(
                schema_path, "a task_template playbook takes its result schema from the task's template"
            )
        return Template(
            name, path, front, body, _compile(env, path, body, 'the prompt'), None, None, EMPTY_PARAMS, None, None
        )

    if not schema_path.is_file():
        raise PlaybookError(schema_path, f'missing: the result schema of template {name}')
    try:
        schema = json.loads(schema_path.read_text())
    except json.JSONDecodeError as e:
        raise PlaybookError(schema_path, f'not valid JSON: {e}') from None
    schema = _object_schema(schema_path, schema, 'the result schema')
    params = _object_schema(path, front.params, '`params`') if front.params is not None else EMPTY_PARAMS
    properties = schema.get('properties') or {}
    named = [*front.router_fields, *front.mr_fields]
    named += [f for f in (front.user_field, front.spec_field) if f is not None]
    missing = [f for f in named if f not in properties]
    if missing:
        raise PlaybookError(path, f"fields the result schema's properties don't have: {', '.join(missing)}")
    tools = _contract(c.ToolPolicy, path, front.tools, '`tools`')
    if front.limits is None:
        raise PlaybookError(path, '`limits` is missing (at least `timeout_s`)')
    limits = _contract(c.Limits, path, front.limits, '`limits`')
    if limits.timeout_s > MAX_TIMEOUT_S:
        raise PlaybookError(path, f'`limits.timeout_s` is {limits.timeout_s}, above {MAX_TIMEOUT_S} (api D7)')
    ref = _compile(env, path, front.ref, '`ref`') if front.ref is not None else None
    prompt = _compile(env, path, body, 'the prompt')
    return Template(name, path, front, body, prompt, ref, schema, params, tools, limits)


def load_playbook(folder: Path) -> Playbook:
    """One playbook, checked as R5 says; a failure raises PlaybookError naming the file and the check."""
    name = folder.name
    if not _NAME.match(name):
        raise PlaybookError(folder, 'a playbook name is lower case letters, digits and `-` (R1)')
    path = folder / 'playbook.md'
    if not path.is_file():
        raise PlaybookError(path, 'missing')
    data, prose = split_front_matter(path, path.read_text())
    front = _front(PlaybookFront, path, data)

    names: list[str] = []
    for entry in sorted(folder.iterdir()):
        if entry.name == 'playbook.md':
            continue
        stem = entry.name.removesuffix(_SCHEMA_SUFFIX) if entry.name.endswith(_SCHEMA_SUFFIX) else None
        if entry.is_file() and entry.suffix == '.md' and _NAME.match(entry.stem):
            names.append(entry.stem)
        elif entry.is_file() and stem is not None and _NAME.match(stem) and (folder / f'{stem}.md').is_file():
            continue  # a template's schema
        else:
            raise PlaybookError(entry, "neither the playbook's file nor a template's prompt or result schema (R1)")

    named = {'first': [front.first], 'templates': front.templates}
    named['per_template'] = list(front.limits.per_template)
    named['approvals'] = [n for rule in front.approvals for n in (rule.before, rule.after)]
    for what, listed in named.items():
        for template in listed:
            if template not in names:
                raise PlaybookError(path, f'`{what}` names {template!r}, which is not a template in the folder')
            if template not in front.templates and what != 'templates':
                raise PlaybookError(path, f'`{what}` names {template!r}, which is not among `templates`')
    if len(set(front.templates)) != len(front.templates):
        raise PlaybookError(path, '`templates` names a template twice')
    bad_limits = {t: n for t, n in front.limits.per_template.items() if n <= 0}
    if bad_limits:
        raise PlaybookError(path, f'`limits.per_template` must be positive: {bad_limits}')
    if front.task_template and (len(names) != 1 or front.templates != names):
        raise PlaybookError(path, 'a task_template playbook has exactly one template (R4)')

    env = sandbox()
    templates = {n: _load_template(env, folder, n, front.task_template) for n in names}
    for loaded in templates.values():
        if isinstance(loaded.front.session, Resume):
            for resumed in loaded.front.session.resume:
                if resumed not in names:
                    raise PlaybookError(
                        loaded.path, f'`session.resume` names {resumed!r}, not a template in the folder'
                    )
                if resumed not in front.templates:
                    raise PlaybookError(loaded.path, f'`session.resume` names {resumed!r}, not among `templates`')
    version, files = version_of(folder)
    return Playbook(name, folder, front, prose, templates, version, files)


def load_playbooks(directory: Path, names: list[str] | None = None) -> dict[str, Playbook]:
    """R5: every playbook in `directory` (the orchestrator, the API), or the ones named (`srt replay`)."""
    if not directory.is_dir():
        raise PlaybookError(directory, 'the playbooks directory does not exist')
    if names is None:
        folders = sorted(p for p in directory.iterdir() if p.is_dir() and not p.name.startswith(('.', '_')))
    else:
        folders = [directory / name for name in names]
        for folder in folders:
            if not folder.is_dir():
                raise PlaybookError(folder, 'no such playbook')
    return {folder.name: load_playbook(folder) for folder in folders}
