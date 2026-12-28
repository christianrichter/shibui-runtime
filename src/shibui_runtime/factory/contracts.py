"""The factory's contracts: the events (a task's status events, which the orchestrator writes into the record, D27; from
M11 no other, D33), the job spec, the shapes of the operator's small sync call with the orchestrator (contracts R19,
D17), from M9 of its run call (R22, D25), from M10 of its playbook call (R23, D30) and from M12 of its workspace call
(R24, D35), a job's outcome, its worker's termination message (D19), and the names they use.

docs/specs/contracts.md holds the rules (ordering, versions, how a consumer takes a message); the fields are defined
here, and docs/specs/schemas/ holds the JSON Schemas generated from these models (`make schemas`, checked by the tests).
"""

from __future__ import annotations

import posixpath
import re
from datetime import datetime
from typing import Annotated
from typing import Any
from typing import Literal
from typing import Self
from uuid import UUID

from pydantic import AfterValidator
from pydantic import BaseModel
from pydantic import ConfigDict
from pydantic import Field
from pydantic import model_validator

CONTRACT_VERSION = 1

# --- Shapes and limits the parts share ---

DEFAULT_POOL = 'default'  # the pool a job runs in when its template names none, the only one (api R5)
NAME_PATTERN = re.compile(r'^[a-z0-9][a-z0-9-]*$')  # a repo's or a pool's name
REF_PATTERN = re.compile(r'^[^-\s]\S*$')  # a branch, tag or commit; never starts with "-" (git would read an option)
# where a task or a message came from (api R4, linear R40); `kubectl` (D26, M9): a run or a message made without one
Source = Literal['tui', 'web', 'linear', 'api', 'kubectl']
Effort = Literal['low', 'medium', 'high', 'xhigh', 'max']  # Claude Code's --effort
MAX_SPEC_BYTES = 256 * 1024  # a job spec's JSON is at most 256 KiB (api D22, D7; playbooks R8)
MAX_TIMEOUT_S = 10_800  # a job's time limit, at most 3 hours (api D7); a Job's deadline is 4.5 (operator D9)
INPUT_NAME_PATTERN = re.compile(r'^[A-Za-z0-9_][A-Za-z0-9._-]{0,99}$')  # an input's name (inputs R4), in full
# refused as an input's name, in any case (inputs D10)
INSTRUCTION_NAMES = ('claude.md', 'claude.local.md', 'agents.md')
MAX_INPUT_BYTES = 20 * 1024 * 1024  # a file attached to a task is at most 20 MiB (inputs D7)


def check_input_name(name: str) -> str:
    """inputs R4, R9, D10: the name of a file attached to a task, matched in full (Python's `$` alone would pass a
    trailing line break), and none of the names Claude Code loads instructions from, in any case."""
    if not INPUT_NAME_PATTERN.fullmatch(name):
        raise ValueError(f'the name {name!r} does not match {INPUT_NAME_PATTERN.pattern}')
    if name.lower() in INSTRUCTION_NAMES:
        raise ValueError(f'the name {name!r} is refused: Claude Code reads instructions from a file of that name')
    return name


InputName = Annotated[str, Field(pattern=INPUT_NAME_PATTERN.pattern), AfterValidator(check_input_name)]


# --- S3 keys, in the bucket named by FACTORY_S3_BUCKET (contracts R5; inputs R6). ---


def session_key(session_id: UUID) -> str:
    """The transcript of a session."""
    return f'sessions/{session_id}.jsonl'


def session_dir_prefix(session_id: UUID) -> str:
    """The session's own directory (tool results, subagent transcripts), when it has one."""
    return f'sessions/{session_id}/'


def session_path(session_id: UUID, relative: str) -> str | None:
    """A file of the session's directory, `relative` to it, as the directory `claude -r` reads holds it:
    `<session id>/<relative>`, normalised. None for what is never listed, served nor written (worker R12, api R26,
    clients D19): an empty path, one ending in `/`, or one that resolves outside `<session id>/`."""
    if not relative or relative.endswith('/'):
        return None
    path = posixpath.normpath(posixpath.join(str(session_id), relative))
    return path if path.startswith(f'{session_id}/') else None


def artifact_key(task_id: UUID, job_id: UUID, name: str) -> str:
    """A file a job stores with its results; `name` is a relative path without `..`."""
    if not name or name.startswith('/') or '..' in name.split('/'):
        raise ValueError(f'invalid artifact name: {name!r}')
    return f'artifacts/{task_id}/{job_id}/{name}'


def input_key(task_id: UUID, message_id: UUID, name: str) -> str:
    """A file attached to a task with one of its messages (inputs R6); `name` is an input's name (inputs R4)."""
    return f'inputs/{task_id}/{message_id}/{check_input_name(name)}'


def project_dir_name(cwd: str) -> str:
    """The directory under `~/.claude/projects/` where Claude Code keeps the sessions started in `cwd`."""
    return re.sub(r'[^A-Za-z0-9]', '-', cwd)


# --- Shared parts ---


class _Model(BaseModel):
    # Unknown fields are ignored, so a new optional field doesn't break an older consumer.
    model_config = ConfigDict(frozen=True, extra='ignore')


class _Message(_Model):
    version: Literal[1] = Field(default=1, description='Contract version; a breaking change raises it.')


# --- jobs: the job spec (orchestrator -> worker, as a FactoryJob's job file) ---


class SessionSpec(_Model):
    """Which Claude Code session a run writes to, and which session it continues."""

    mode: Literal['new', 'resume', 'fork'] = Field(
        description='new: a new session; resume: continue a session; fork: continue a copy of a session.'
    )
    session_id: UUID | None = Field(
        default=None,
        description='The session this run writes to: required for new, equal to the source for resume, and for fork '
        'the copy.',
    )
    source_session_id: UUID | None = Field(default=None, description='The session to resume or fork.')

    @model_validator(mode='after')
    def _check_mode(self) -> Self:
        if self.mode == 'new':
            if self.session_id is None or self.source_session_id is not None:
                raise ValueError('a new session needs session_id and no source_session_id')
        elif self.source_session_id is None:
            raise ValueError(f'{self.mode} needs source_session_id')
        elif self.mode == 'resume' and self.session_id not in (None, self.source_session_id):
            raise ValueError('resume writes to its source session: session_id must be empty or equal the source')
        elif self.mode == 'fork' and self.session_id == self.source_session_id:
            raise ValueError('a fork must not write to its source session')
        return self


class ToolPolicy(_Model):
    """The tools a run may use. Never --dangerously-skip-permissions."""

    permission_mode: Literal['default', 'acceptEdits', 'plan', 'auto'] = 'default'
    allowed_tools: tuple[str, ...] = Field(default=(), description='Passed as --allowedTools.')
    disallowed_tools: tuple[str, ...] = Field(default=(), description='Passed as --disallowedTools.')
    mcp_servers: tuple[str, ...] = Field(
        default=(),
        description="MCP servers from the workspace's catalog the run may use; no others (--strict-mcp-config).",
    )
    credentials: bool = Field(
        default=True,
        description='false: the run gets neither the GitLab nor the GitHub token, nor any other credential-named '
        "variable, and git loses its credentials before the setup runs the repo's code (contracts D9, worker R32).",
    )


class Limits(_Model):
    timeout_s: int = Field(gt=0, le=MAX_TIMEOUT_S, description='Wall-clock limit of the run, enforced by the worker.')
    max_turns: int | None = Field(default=None, gt=0, description='Passed as --max-turns.')
    max_budget_usd: float | None = Field(default=None, gt=0, description='Passed as --max-budget-usd (an estimate).')


class InputFile(_Model):
    """A file attached to the job's task (inputs R9), which the worker downloads before Claude Code starts (inputs
    R13)."""

    name: InputName = Field(description='Its file name: the worker puts it at `local_state/inputs/<name>`.')
    key: str = Field(description='Its S3 key (`input_key`).')
    sha256: str = Field(pattern=r'^[0-9a-f]{64}$', description='The SHA-256 of its bytes, which the API computed.')
    bytes: int = Field(ge=0, le=MAX_INPUT_BYTES, description='Its size in bytes.')


class JobContextRepo(_Model):
    """A context repo of the job's repo in its workspace (R25): its name, a directory's (worker R33), and its URL."""

    name: str = Field(pattern=NAME_PATTERN.pattern)
    url: str


class JobWorkspace(_Model):
    """The job's part of the workspace that has its repo as a target (R25, D35), from which the worker takes the repo's
    URL, its context repos, its MCP servers and its rules (worker R43, D54)."""

    name: str = Field(pattern=NAME_PATTERN.pattern, description="The workspace's name.")
    version: str = Field(pattern=r'^[0-9a-f]{64}$', description="The workspace's version (orchestrator R65, R66).")
    url: str = Field(description="The clone URL of the job's repo.")
    context: tuple[JobContextRepo, ...] = Field(description="The repo's context repos, in its list's order.")
    mcp_servers: dict[str, dict[str, Any]] = Field(
        description="Each server the spec's `tools.mcp_servers` names to its entry in the workspace's catalog, an "
        'object of any fields, kept whole.'
    )
    rules: str = Field(description="The workspace's rules; empty when it has none.")


class ClaudeJob(_Message):
    """One run of Claude Code: everything a worker needs, nothing more (the worker has no database access)."""

    kind: Literal['claude'] = 'claude'
    job_id: UUID
    task_id: UUID
    attempt: int = Field(ge=1, description='1 for the first run of this job, 2 for its retry.')
    pool: str = Field(default=DEFAULT_POOL, pattern=NAME_PATTERN.pattern)
    repo: str = Field(pattern=NAME_PATTERN.pattern, description='A repo a job can target, e.g. web-app.')
    ref: str = Field(
        pattern=REF_PATTERN.pattern,
        description='The branch, tag or commit the repo is checked out at; never starts with "-" (git would read an '
        'option).',
    )
    session: SessionSpec
    prompt: str = Field(description='The rendered prompt, sent on stdin.')
    result_schema: dict[str, Any] = Field(description='JSON Schema of the result, passed as --json-schema.')
    tools: ToolPolicy = ToolPolicy()
    model: str | None = Field(default=None, description='Passed as --model; the image default if empty.')
    effort: Effort | None = Field(default=None, description='Passed as --effort; the image default if empty.')
    limits: Limits
    created_at: datetime
    inputs: tuple[InputFile, ...] = Field(
        default=(),
        description="The files attached to the task's messages the job sees (inputs R10), which the worker downloads "
        'into `local_state/inputs/` and lists in `local_state/manifest.json` (inputs R13, R14).',
    )
    workspace: JobWorkspace | None = Field(
        default=None,
        description="The job's part of its workspace (R25), from which the worker takes the repo's URL, its context "
        'repos, its MCP servers and its rules; a job without it fails its setup (worker R43, D54).',
    )

    @model_validator(mode='after')
    def _check(self) -> Self:
        if self.result_schema.get('type') != 'object':
            raise ValueError('result_schema must describe an object')
        return self


# One variant: command jobs come later, if a step doesn't fit a job (contracts D5); adding a variant is an additive
# change.
JobSpec = ClaudeJob


# --- the outcome: a job's end as its worker's termination message (contracts D18, D19; worker R36) ---

# orchestrator R18, D30: the job's cost is its own cost; the session's running total is kept beside it
_COST_DESCRIPTION = (
    "Claude Code's `total_cost_usd`: for a resumed or forked session, the session's running total, earlier runs "
    'included.'
)
_OWN_COST_DESCRIPTION = (  # contracts D14, worker R19
    "This run's own cost: the `costUSD` of every model in each `result` event's `model_usage_since_last_result`, "
    'summed over the run; none when no `result` event carried that field.'
)

FailureReason = Literal[
    'setup',  # the repo or the environment couldn't be prepared
    'session_restore',  # the session to resume or fork isn't in S3
    'timeout',  # the wall-clock limit
    'max_turns',  # result subtype error_max_turns
    'max_budget',  # result subtype error_max_budget_usd
    'no_structured_output',  # no structured_output, or error_max_structured_output_retries
    'invalid_result',  # structured_output that doesn't match the result_schema
    'claude_error',  # error_during_execution, no result event, or a crash
    'cancelled',  # the job of a cancelled task, its FactoryJob deleted (contracts D7, orchestrator R55)
    # a finished whose artifacts the worker couldn't write, or whose result it couldn't hand to its sidecar or was above
    # 512 KiB (contracts D21, worker D48, R20)
    'upload',
    'result_mismatch',  # the result missing or not matching the outcome's hash (contracts D21, orchestrator R46)
    'deleted',  # the job's FactoryJob was deleted before its end (contracts D21, orchestrator R44)
]


class JobOutcome(_Model):
    """`finished`'s and `failed`'s fields but the message's own and `result`, which stays in `result.json`; a consumer
    checks that it has its state's fields (contracts D19). Its JSON is at most 3,072 bytes (worker R36)."""

    version: Literal[1] = Field(description='Contract version; a breaking change raises it.')
    state: Literal['finished', 'failed']
    reason: FailureReason | None = Field(default=None, description="A `failed`'s reason.")
    detail: str | None = Field(default=None, description="A `failed`'s detail, cut in its middle to fit.")
    session_id: UUID | None = None
    cost_usd: float | None = Field(default=None, ge=0, description=_COST_DESCRIPTION)
    own_cost_usd: float | None = Field(default=None, ge=0, description=_OWN_COST_DESCRIPTION)
    num_turns: int | None = Field(default=None, ge=0)
    duration_s: float | None = Field(default=None, ge=0)
    warnings: tuple[str, ...] = Field(default=(), description="A `finished`'s warnings, the last dropped to fit.")
    claude_version: str | None = Field(default=None, description="The worker's Claude Code version.")
    result_sha256: str | None = Field(
        default=None,
        pattern=r'^[0-9a-f]{64}$',
        description="A `finished`'s: the SHA-256 of `result.json`'s bytes as the worker wrote them.",
    )


def has_state_fields(outcome: JobOutcome) -> bool:
    """D19: an outcome is one only with the fields its state's message requires: `reason` and `detail` for a `failed`,
    `session_id`, `num_turns` and `duration_s` for a `finished` (orchestrator R44)."""
    if outcome.state == 'failed':
        return outcome.reason is not None and outcome.detail is not None
    return outcome.session_id is not None and outcome.num_turns is not None and outcome.duration_s is not None


# --- events: a task's status events (orchestrator -> the record, D27; the API streams them, api R30); from M11 no other
# stream (D33) ---


class _Event(_Message):
    task_id: UUID
    seq: int = Field(
        ge=0,
        description="Starts at 0 and grows by one within the task's status events, which the orchestrator writes.",
    )
    sent_at: datetime


JobState = Literal['queued', 'running', 'finished', 'failed', 'lost']
TaskState = Literal['running', 'waiting', 'done', 'failed', 'cancelled']


class JobStatus(_Event):
    """From the orchestrator, in the task's status stream: a job's state changed."""

    kind: Literal['job_status'] = 'job_status'
    job_id: UUID
    attempt: int = Field(ge=1)
    state: JobState
    template: str | None = None


class TaskStatus(_Event):
    """From the orchestrator, in the task's status stream: the task's state or phase changed."""

    kind: Literal['task_status'] = 'task_status'
    state: TaskState
    phase: str | None = Field(default=None, description="A phase name from the task's playbook.")
    question: str | None = Field(default=None, description='When waiting: what the factory asks.')


Event = Annotated[JobStatus | TaskStatus, Field(discriminator='kind')]


# --- the sync call: a FactoryJob's start and end (operator -> orchestrator, POST /jobs/<name>/observed; contracts R19,
# D17, D22). The operator's Java classes are generated from these shapes' JSON Schemas (operator R22). ---

# operator R13 to R15b's and R17a's reasons, a closed set (D22: `Started`, `Hung` and `Deleted` from M8)
ObservedReason = Literal[
    'Completed',
    'Error',
    'OOMKilled',
    'DeadlineExceeded',
    'InvalidJobFile',
    'TooManyRestarts',
    'JobGone',
    'Started',
    'Hung',
    'Deleted',
]


class JobObserved(_Message):
    """What the operator reports of a FactoryJob that has ended (operator R17), and from M8 of one whose worker has
    started (`Running`, operator R17a; D22)."""

    phase: Literal['Succeeded', 'Failed', 'Running']
    exit_code: int | None = Field(default=None, description='None when the worker container left none.')
    reason: ObservedReason
    message: str = ''
    restarts: int = Field(
        ge=0, description='The pods made again (operator R11, R12) and the refused starts (operator R10).'
    )
    pod: str | None = Field(default=None, description="The worker's pod (D22).")
    started_at: datetime | None = Field(default=None, description='When its worker container started (D22).')
    outcome: JobOutcome | None = Field(
        default=None, description="The worker's outcome, when its termination message is one (D19, D22)."
    )
    result: str | None = Field(
        default=None,
        description="The text the job's `JobResult` holds, sent with an end whose outcome is a `finished` with "
        '`result_sha256` (D23).',
    )


class JobObservedAnswer(_Message):
    """The orchestrator's answer to a `JobObserved` (orchestrator R43)."""

    recorded: bool = Field(description="True once the report's unit has committed.")


# --- the run call (M9): a PlaybookRun, its messages and its FactoryJobs (operator -> orchestrator, POST
# /runs/<name>/sync; contracts R22, D25). `RunObserved` has plain JSON types and none of the contracts' constraints, so a
# body the operator builds from a resource the API server took always validates; the values' rules are the
# orchestrator's. The operator's Java classes are generated from these shapes' JSON Schemas (operator R22). ---


class RunFile(_Model):
    """A file of a run or a message as its resource holds it (operator R23, R24), every field optional."""

    name: str | None = None
    key: str | None = None
    sha256: str | None = None
    bytes: int | None = None


class RunSpec(_Model):
    """A `PlaybookRun`'s spec as the resource holds it, with the definition's field names (operator R23)."""

    playbook: str
    repo: str | None = None
    ref: str | None = None
    prompt: str | None = None
    template: dict[str, Any] | None = None
    linearIssue: str | None = None  # noqa: N815 (the definition's name)
    source: str | None = None
    files: tuple[RunFile, ...] | None = None


class ObservedMessage(_Model):
    """A `RunMessage` not yet `Accepted` or `Refused` (operator R24, R27); it carries no `run`: the call is its run's."""

    name: str
    type: str
    text: str | None = None
    approved: bool | None = None
    files: tuple[RunFile, ...] | None = None
    source: str | None = None
    created_at: str = Field(description="The resource's `creationTimestamp`.")


class ObservedFactoryJob(_Model):
    """A `FactoryJob` of the run with its `phase`, or a create of one the cluster refused, with `refused`, the API
    server's message (operator R28)."""

    name: str
    phase: str | None = None
    refused: str | None = None


class RunObserved(_Message):
    """What the operator sends for a `PlaybookRun` (operator R27)."""

    uid: str = Field(description="The run's `metadata.uid`.")
    spec: RunSpec
    deleted: bool = Field(description='True once the run is being deleted (operator R31).')
    messages: tuple[ObservedMessage, ...] = Field(description='By creation time, then name.')
    factory_jobs: tuple[ObservedFactoryJob, ...]


class MessageVerdict(_Model):
    """The orchestrator's verdict on a message the call brought."""

    name: str
    verdict: Literal['accepted', 'refused']
    reason: str | None = Field(default=None, description="A refusal's reason.")


class FactoryJobToCreate(_Model):
    """A `queued` job of the task whose `FactoryJob` the request didn't list: its `FactoryJob`'s name and its `job`, the
    stored `ClaudeJob`, an object without fields here so that the operator keeps it whole (operator D5, R28)."""

    name: str
    job: dict[str, Any]


class RunAnswer(_Message):
    """The orchestrator's answer to a `RunObserved` (orchestrator R47); a refused answer carries nothing but `recorded`
    false and `refused`."""

    recorded: bool = Field(
        description="False in a refused answer; otherwise true when the record holds the run's task after the call's "
        'unit, or the call said `deleted` and its unit has committed.'
    )
    refused: str | None = Field(default=None, description="A refused run's reason.")
    state: TaskState | None = None
    phase: str | None = Field(default=None, description="A phase name from the task's playbook.")
    question: str | None = None
    cost_usd: float | None = None
    deciding: bool = Field(default=False, description='True while the task has a decision due.')
    messages: tuple[MessageVerdict, ...] = ()
    factory_jobs: tuple[FactoryJobToCreate, ...] = ()
    workspace: str | None = Field(
        default=None,
        description="The name of the task's workspace (operator R42); none for a task without one and in a refused "
        'answer.',
    )


# --- the playbook call (M10): a Playbook's files (operator -> orchestrator, POST /playbooks/<name>/sync; contracts R23,
# D30). `PlaybookObserved` has plain JSON types and none of the playbooks' rules, so a body the operator builds from a
# resource the API server took always validates; the checks are the orchestrator's. The operator's Java classes are
# generated from these shapes' JSON Schemas (operator R22). ---


class PlaybookObserved(_Message):
    """What the operator sends for a `Playbook` (operator R34)."""

    files: dict[str, str] = Field(description='Its `spec.files`, each file name with its text; may be empty.')
    deleted: bool = Field(description='True once the `Playbook` is being deleted (operator R36).')


class PlaybookAnswer(_Message):
    """The orchestrator's answer to a `PlaybookObserved` (orchestrator R57), once the call's unit has committed."""

    ready: bool = Field(
        description='True when the files passed the checks; false otherwise and for a call that says `deleted`.'
    )
    playbook_version: str | None = Field(
        default=None,
        description='The version of the playbook (playbooks R6) the orchestrator decides with for its name after the '
        'unit, whatever the name (orchestrator D55); none when none.',
    )
    message: str | None = Field(default=None, description="The failed check's text; none when `ready` is true.")


# --- the workspace call (M12): a Workspace's spec (operator -> orchestrator, POST /workspaces/<name>/sync; contracts R24,
# D35). `WorkspaceSpec` has plain JSON types, the definition's field names and its required fields, and none of the
# orchestrator's rules, so a body the operator builds from a resource the API server took always validates; the check is
# the orchestrator's. The operator's Java classes are generated from these shapes' JSON Schemas (operator R22). ---


class WorkspaceRepo(_Model):
    """A target of a `Workspace` as the resource holds it (operator R37)."""

    url: str
    context: tuple[str, ...] | None = Field(default=None, description='The names of the repos read beside its clone.')
    mcpServers: tuple[str, ...] | None = Field(  # noqa: N815 (the definition's name)
        default=None, description="The names of the catalog's servers every job there gets."
    )


class ContextRepo(_Model):
    """A repo only read in a `Workspace` (operator R37)."""

    url: str


class WorkspaceSpec(_Model):
    """A `Workspace`'s spec as the resource holds it, with the definition's field names (operator R37)."""

    repos: dict[str, WorkspaceRepo]
    contextRepos: dict[str, ContextRepo] | None = None  # noqa: N815 (the definition's name)
    mcpServers: dict[str, dict[str, Any]] | None = Field(  # noqa: N815 (the definition's name)
        default=None, description="The catalog: each server's name to its entry, an object of any fields, kept whole."
    )
    rules: str | None = None


class WorkspaceObserved(_Message):
    """What the operator sends for a `Workspace` (operator R39)."""

    spec: WorkspaceSpec
    deleted: bool = Field(description='True once the `Workspace` is being deleted (operator R41).')


class WorkspaceAnswer(_Message):
    """The orchestrator's answer to a `WorkspaceObserved` (orchestrator R64), once the call's unit has committed."""

    ready: bool = Field(
        description='True when the spec passed the check; false otherwise and for a call that says `deleted`.'
    )
    workspace_version: str | None = Field(
        default=None,
        description='The version of the workspace the orchestrator decides with for its name after the unit; none when '
        'none.',
    )
    message: str | None = Field(default=None, description="The check's text; none when `ready` is true.")
    repos: int | None = Field(default=None, description="The number of that version's `repos`; none without a version.")
    context_repos: int | None = Field(
        default=None, description="The number of that version's `contextRepos`; none without a version."
    )
    mcp_servers: int | None = Field(
        default=None, description="The number of that version's `mcpServers`; none without a version."
    )
