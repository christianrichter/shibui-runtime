"""The factory's contracts: the messages between the API, the orchestrator and the workers (commands and events), the
job spec, the shapes of the operator's small sync call with the orchestrator (contracts R19, D17) and from M9 of its run
call (R22, D25), a job's outcome, its worker's termination message (D19), and the names they use.

docs/specs/contracts.md holds the rules (acknowledgements, ordering, versions, dead letters); the fields are defined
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

import aio_pika
from pydantic import AfterValidator
from pydantic import BaseModel
from pydantic import ConfigDict
from pydantic import Field
from pydantic import model_validator

CONTRACT_VERSION = 1

# --- Broker names. The `factory.` prefix (contracts D4) kept the factory apart from the old pipeline's names. ---

COMMANDS_QUEUE = 'factory.commands'
EVENTS_EXCHANGE = 'factory.events'
DEAD_LETTER_EXCHANGE = 'factory.dlx'
DEAD_LETTER_QUEUE = 'factory.dead-letters'
DEFAULT_POOL = 'default'

# The arguments of every durable queue but the dead-letter queue itself (contracts.md R2): classic queues that
# dead-letter to factory.dlx, with no TTL and no length limit. The orchestrator and the API declare with exactly these.
DURABLE_QUEUE_ARGUMENTS: dict[str, str] = {
    'x-queue-type': 'classic',
    'x-dead-letter-exchange': DEAD_LETTER_EXCHANGE,
}

# The account whose task and job statuses count (contracts R4a): RabbitMQ refuses a `user_id` that isn't the sender's
# login, so this is the one thing about a status event a job can't forge, whichever route the event took.
ORCHESTRATOR_USER = 'admin'

# The worker's account on the broker (contracts R5a): the patterns RabbitMQ matches against a resource's name, and on
# the events exchange against a routing or binding key. `amq.default`, RabbitMQ's name for the default exchange in its
# checks, matches none of them, since a write there reaches every queue.
WORKER_CONFIGURE = r'^factory\.worker\.'
WORKER_WRITE = r'^(factory\.events|factory\.worker\..*)$'
WORKER_READ = r'^(factory\.events|factory\.worker\..*)$'
WORKER_TOPIC_WRITE = r'^task\.[0-9a-f-]+\.job\.[0-9a-f-]+\.[a-z_]+$'
WORKER_TOPIC_READ = r'^task\.[0-9a-f-]+\.status$'

# --- Shapes and limits the parts share ---

NAME_PATTERN = re.compile(r'^[a-z0-9][a-z0-9-]*$')  # a repo's or a pool's name
REF_PATTERN = re.compile(r'^[^-\s]\S*$')  # a branch, tag or commit; never starts with "-" (git would read an option)
# where a command came from (api R4, linear R40); `kubectl` (D26, M9): a run or a message made without one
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


def job_event_key(task_id: UUID, job_id: UUID, kind: str) -> str:
    """Routing key of a job's event on the events exchange."""
    return f'task.{task_id}.job.{job_id}.{kind}'


def task_status_key(task_id: UUID) -> str:
    """Routing key of the orchestrator's status events of a task (the task's and its jobs')."""
    return f'task.{task_id}.status'


def events_key(task_id: UUID) -> str:
    """contracts R4: what the API binds for a followed task from M9's step 3, its job events alone; the status events
    come from the record (api R30)."""
    return f'task.{task_id}.job.#'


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
        description="MCP servers from the image's catalog the run may use; no others (--strict-mcp-config).",
    )
    credentials: bool = Field(
        default=True,
        description='false: the run gets neither the GitLab nor the GitHub token, and git loses its credentials before '
        "the setup runs the repo's code (contracts D9, worker R32).",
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
    prompt: str | None = Field(default=None, description='The rendered prompt, sent on stdin.')
    prompt_key: str | None = Field(
        default=None, description='S3 key of the prompt, instead of prompt when it is large.'
    )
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

    @model_validator(mode='after')
    def _check(self) -> Self:
        if (self.prompt is None) == (self.prompt_key is None):
            raise ValueError('exactly one of prompt and prompt_key')
        if self.result_schema.get('type') != 'object':
            raise ValueError('result_schema must describe an object')
        return self


# One variant until command jobs come (a pool on a node outside the cluster, M6); adding a variant is an additive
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
    'setup',  # the repo, the prompt or the environment couldn't be prepared
    'session_restore',  # the session to resume or fork isn't in S3
    'timeout',  # the wall-clock limit
    'max_turns',  # result subtype error_max_turns
    'max_budget',  # result subtype error_max_budget_usd
    'no_structured_output',  # no structured_output, or error_max_structured_output_retries
    'invalid_result',  # structured_output that doesn't match the result_schema
    'claude_error',  # error_during_execution, no result event, or a crash
    'cancelled',  # the task was cancelled and the worker stopped the job (contracts D7, worker R30)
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
    artifact_keys: tuple[str, ...] = ()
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


# --- events: the live stream (workers and orchestrator -> exchange factory.events), never stored ---


class _Event(_Message):
    task_id: UUID
    seq: int = Field(
        ge=0,
        description="Starts at 0 and grows by one within its stream: a job attempt's events from its worker, or a "
        "task's status events from the orchestrator.",
    )
    sent_at: datetime


class _JobEvent(_Event):
    """From the worker running the job: routing key task.<task>.job.<job>.<kind>."""

    job_id: UUID
    attempt: int = Field(ge=1)


class ThinkingDelta(_JobEvent):
    kind: Literal['thinking'] = 'thinking'
    text: str


class TextDelta(_JobEvent):
    kind: Literal['text'] = 'text'
    text: str


class ToolUse(_JobEvent):
    kind: Literal['tool_use'] = 'tool_use'
    name: str
    # contracts R18: the cut the worker makes after its redaction (worker/broker.py's PREVIEW_CHARS)
    input_preview: str = Field(max_length=2000, description="The tool's input as JSON, cut at 2,000 characters.")


class ToolResult(_JobEvent):
    """What a tool returned (contracts D13): the text of a `tool_result` block, its tool's name and its error flag."""

    kind: Literal['tool_result'] = 'tool_result'
    name: str = Field(description="The tool's name, from its tool use; `?` for a tool use the worker never saw.")
    is_error: bool
    # contracts R18: the cut the worker makes after its redaction (worker/broker.py's PREVIEW_CHARS)
    preview: str = Field(max_length=2000, description="The tool's result as text, cut at 2,000 characters.")


class ResultDelta(_JobEvent):
    """A piece of the structured result as it is written (the StructuredOutput tool's input)."""

    kind: Literal['result_delta'] = 'result_delta'
    partial_json: str


JobState = Literal['queued', 'running', 'finished', 'failed', 'lost']
TaskState = Literal['running', 'waiting', 'done', 'failed', 'cancelled']


class JobStatus(_Event):
    """From the orchestrator, in the task's status stream (routing key task.<task>.status): a job's state changed."""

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


Event = Annotated[
    ThinkingDelta | TextDelta | ToolUse | ToolResult | ResultDelta | JobStatus | TaskStatus,
    Field(discriminator='kind'),
]


# --- commands: what clients ask for (API -> orchestrator, queue factory.commands) ---


class _Command(_Message):
    command_id: UUID = Field(description='Unique per command; a command seen twice is ignored.')
    task_id: UUID
    sent_at: datetime
    source: Source


class TaskCreated(_Command):
    """The API has stored a new task and its first message; the orchestrator starts its playbook."""

    type: Literal['task_created'] = 'task_created'


class UserMessage(_Command):
    """The API has stored a message from the user (a reply, an answer to a question)."""

    type: Literal['message'] = 'message'
    user_message_id: UUID = Field(description='The stored message (the messages table), not an AMQP message ID.')


class Approval(_Command):
    """The user approves or rejects what the task waits for (the plan, while plans are approved by hand)."""

    type: Literal['approval'] = 'approval'
    user_message_id: UUID = Field(description='The stored message that carries the approval and any note.')
    approved: bool


class Cancel(_Command):
    type: Literal['cancel'] = 'cancel'
    reason: str | None = None


Command = Annotated[TaskCreated | UserMessage | Approval | Cancel, Field(discriminator='type')]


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
    restarts: int = Field(ge=0, description='The pods made again (operator R11, R12).')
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


# --- AMQP properties (contracts.md R6) ---


def amqp_properties(message: BaseModel) -> dict[str, str]:
    """The AMQP `type` and `message_id` of a message; `content_type` is always application/json."""
    props = {'content_type': 'application/json'}
    if isinstance(message, ClaudeJob):
        props |= {'type': message.kind, 'message_id': f'{message.job_id}:{message.attempt}'}
    elif isinstance(message, _Command):
        props |= {'type': message.type, 'message_id': str(message.command_id)}  # type: ignore[attr-defined]
    elif isinstance(message, _Event):
        props |= {'type': message.kind}  # type: ignore[attr-defined]
    else:
        raise TypeError(f'not a factory message: {type(message).__name__}')
    return props


def amqp_message(message: BaseModel, *, persistent: bool, user_id: str | None = None) -> aio_pika.Message:
    """Contracts R6 and R7: JSON in UTF-8 with the properties of `amqp_properties()`; `user_id` for contracts R4a."""
    props = amqp_properties(message)
    return aio_pika.Message(
        body=message.model_dump_json().encode(),
        content_type=props['content_type'],
        type=props.get('type'),
        message_id=props.get('message_id'),
        user_id=user_id,
        delivery_mode=aio_pika.DeliveryMode.PERSISTENT if persistent else aio_pika.DeliveryMode.NOT_PERSISTENT,
    )
