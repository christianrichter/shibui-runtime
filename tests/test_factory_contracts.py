"""The factory's contracts (docs/specs/contracts.md): validation rules, names, and the generated schemas."""

import json
import re
from datetime import UTC
from datetime import datetime
from pathlib import Path
from uuid import UUID
from uuid import uuid4

import pytest
from pydantic import TypeAdapter
from pydantic import ValidationError

from shibui_runtime.factory import contracts as c
from shibui_runtime.factory import schemas

SCHEMA_DIR = Path(__file__).resolve().parents[1] / 'docs' / 'specs' / 'schemas'
NOW = datetime(2026, 11, 2, 9, 0, tzinfo=UTC)
RESULT_SCHEMA = {'type': 'object', 'properties': {'verdict': {'type': 'string'}}, 'required': ['verdict']}


def job(**overrides: object) -> dict:
    spec: dict = {
        'job_id': str(uuid4()),
        'task_id': str(uuid4()),
        'attempt': 1,
        'repo': 'runtime',
        'ref': 'origin/master',
        'session': {'mode': 'new', 'session_id': str(uuid4())},
        'prompt': 'Say hello.',
        'result_schema': RESULT_SCHEMA,
        'limits': {'timeout_s': 3600, 'max_turns': 50},
        'created_at': NOW.isoformat(),
    }
    spec.update(overrides)
    return spec


def test_schema_files_are_current() -> None:
    rendered = schemas.render()
    committed = {p.name: p.read_text() for p in SCHEMA_DIR.glob('*.schema.json')}
    assert committed == rendered, 'docs/specs/schemas/ is stale: run `make schemas`'


def test_job_spec_round_trip() -> None:
    spec = c.ClaudeJob.model_validate(job())
    assert c.ClaudeJob.model_validate_json(spec.model_dump_json()) == spec
    assert spec.pool == c.DEFAULT_POOL
    assert spec.tools.permission_mode == 'default'


@pytest.mark.parametrize(
    'session',
    [
        {'mode': 'new'},
        {'mode': 'new', 'session_id': str(uuid4()), 'source_session_id': str(uuid4())},
        {'mode': 'resume'},
        {'mode': 'resume', 'session_id': str(uuid4()), 'source_session_id': str(uuid4())},
        {'mode': 'fork'},
    ],
)
def test_invalid_sessions(session: dict) -> None:
    with pytest.raises(ValidationError):
        c.SessionSpec.model_validate(session)


def test_fork_cannot_write_to_its_source() -> None:
    source = str(uuid4())
    with pytest.raises(ValidationError):
        c.SessionSpec.model_validate({'mode': 'fork', 'session_id': source, 'source_session_id': source})


def test_valid_sessions() -> None:
    source = uuid4()
    assert c.SessionSpec(mode='resume', source_session_id=source).session_id is None
    assert c.SessionSpec(mode='resume', session_id=source, source_session_id=source).session_id == source
    assert c.SessionSpec(mode='fork', source_session_id=source).session_id is None


@pytest.mark.parametrize(
    'overrides',
    [
        {'prompt': None},
        {'prompt_key': 'artifacts/x/y/prompt.md'},
        {'result_schema': {'type': 'string'}},
        {'repo': 'Runtime'},
        {'ref': '--upload-pack=touch /tmp/x'},
        {'ref': 'main branch'},
        {'effort': 'extreme'},
        {'attempt': 0},
        {'limits': {'timeout_s': 0}},
        {'version': 2},
        {'tools': {'permission_mode': 'bypassPermissions'}},
    ],
)
def test_invalid_job_specs(overrides: dict) -> None:
    with pytest.raises(ValidationError):
        c.ClaudeJob.model_validate(job(**overrides))


def test_the_time_limit_is_at_most_three_hours() -> None:
    """api D7."""
    assert c.Limits(timeout_s=10_800).timeout_s == 10_800
    with pytest.raises(ValidationError):
        c.Limits(timeout_s=10_801)


def test_prompt_key_instead_of_prompt() -> None:
    spec = c.ClaudeJob.model_validate(job(prompt=None, prompt_key='artifacts/t/j/prompt.md'))
    assert spec.prompt is None


def test_unknown_fields_are_ignored() -> None:
    assert c.ClaudeJob.model_validate(job(added_later='x')).repo == 'runtime'


def ids() -> dict:
    return {'message_id': uuid4(), 'job_id': uuid4(), 'task_id': uuid4(), 'attempt': 1, 'sent_at': NOW}


def test_result_messages_by_type() -> None:
    adapter: TypeAdapter = TypeAdapter(c.ResultMessage)
    messages = [
        c.JobStarted(**ids(), worker='factory-worker-1', claude_version='2.1.316', heartbeat_s=60),
        c.JobHeartbeat(**ids()),
        c.JobFinished(**ids(), result={'verdict': 'ok'}, session_id=uuid4(), cost_usd=0.01, num_turns=2, duration_s=9),
        c.JobFailed(**ids(), reason='timeout', detail='stopped after 3600 s'),
    ]
    for message in messages:
        assert adapter.validate_json(message.model_dump_json()) == message


def test_a_finished_without_a_cost_keeps_version_1() -> None:
    """contracts D10: `finished`'s `cost_usd` is optional, default none, as `failed`'s is; `version` 1."""
    finished = c.JobFinished(**ids(), result={'verdict': 'ok'}, session_id=uuid4(), num_turns=2, duration_s=9)
    assert (finished.cost_usd, finished.version) == (None, 1)
    assert TypeAdapter(c.ResultMessage).validate_json(finished.model_dump_json()) == finished


def test_a_final_messages_own_cost_is_optional() -> None:
    """contracts D14: `own_cost_usd`, optional, default none, never negative, on `finished` and `failed`; `version`
    1, and a message without it, as an older worker sends it, still validates."""
    finished = c.JobFinished(**ids(), result={}, session_id=uuid4(), num_turns=2, duration_s=9, own_cost_usd=0.5)
    failed = c.JobFailed(**ids(), reason='timeout', detail='')
    assert (finished.own_cost_usd, failed.own_cost_usd, finished.version, failed.version) == (0.5, None, 1, 1)
    older = json.loads(finished.model_dump_json())
    del older['own_cost_usd']
    assert TypeAdapter(c.ResultMessage).validate_python(older).own_cost_usd is None
    with pytest.raises(ValidationError, match='own_cost_usd'):
        c.JobFinished.model_validate({**older, 'own_cost_usd': -0.1})
    with pytest.raises(ValidationError, match='own_cost_usd'):
        c.JobFailed.model_validate({**failed.model_dump(), 'own_cost_usd': -0.1})


def test_failure_reason_is_closed() -> None:
    with pytest.raises(ValidationError):
        c.JobFailed(**ids(), reason='oops', detail='')  # type: ignore[arg-type]


def test_a_cancelled_job_fails_with_its_own_reason() -> None:
    """contracts D7: `cancelled`, a value added to the closed list; version 1."""
    failed = c.JobFailed(**ids(), reason='cancelled', detail='the task was cancelled')
    assert TypeAdapter(c.ResultMessage).validate_json(failed.model_dump_json()) == failed
    assert failed.version == 1


@pytest.mark.parametrize('reason', ['upload', 'result_mismatch', 'deleted'])
def test_a_failed_takes_each_reason_m8_adds(reason: str) -> None:
    """contracts A4, D21: values added to the closed list; version 1."""
    failed = c.JobFailed(**ids(), reason=reason, detail='')  # type: ignore[arg-type]
    assert TypeAdapter(c.ResultMessage).validate_json(failed.model_dump_json()) == failed
    assert failed.version == 1


SHA256 = 'ab' * 32


def outcome(**overrides: object) -> dict:
    return {
        'version': 1,
        'state': 'finished',
        'session_id': str(uuid4()),
        'cost_usd': 0.02,
        'own_cost_usd': 0.01,
        'num_turns': 3,
        'duration_s': 4.2,
        'artifact_keys': ['artifacts/t/j/result.json'],
        'warnings': ['a warning'],
        'claude_version': '2.1.316',
        'result_sha256': SHA256,
    } | overrides


def test_a_job_outcome_round_trips() -> None:
    """contracts A4, D19: a `finished`'s and a `failed`'s outcome through JSON; an unknown field is ignored."""
    given = outcome()
    finished = c.JobOutcome.model_validate(given)
    failed = c.JobOutcome.model_validate(
        {'version': 1, 'state': 'failed', 'reason': 'upload', 'detail': 'upload of x failed 3 times'}
    )
    for each in (finished, failed):
        assert c.JobOutcome.model_validate_json(each.model_dump_json()) == each
    assert (failed.session_id, failed.warnings, failed.result_sha256) == (None, (), None)
    assert c.JobOutcome.model_validate({**given, 'added_later': 'x'}) == finished


@pytest.mark.parametrize(
    'field',
    [
        {'version': None},
        {'state': None},
        {'state': 'lost'},
        {'version': 2},
        {'reason': 'oops'},
        {'result_sha256': SHA256.upper()},
        {'result_sha256': SHA256[:-1]},
        {'result_sha256': 'g' * 64},
        {'num_turns': -1},
    ],
)
def test_a_job_outcome_refuses_what_is_outside_its_shape(field: dict) -> None:
    """contracts A4, D19: `version` and `state` required, `version` 1, the closed reasons, the hash's pattern."""
    given = {key: value for key, value in outcome(**field).items() if value is not None}
    with pytest.raises(ValidationError):
        c.JobOutcome.model_validate(given)


def test_the_outcomes_schema_requires_version_and_state() -> None:
    """contracts A4, D19."""
    schema = json.loads(schemas.render()['job-outcome.schema.json'])
    assert schema['required'] == ['version', 'state']


def test_a_spec_queued_with_the_removed_workspace_still_validates() -> None:
    """contracts D15, R9: a spec queued or stored before `workspace` was removed validates as version 1, the field
    ignored: the worker validates a queued spec this way, and the orchestrator a stored one (orchestrator R21a, R29)."""
    spec = c.ClaudeJob.model_validate(job(workspace={'commit': 'a' * 40, 'path': 'rules/SHARED.md'}))
    assert spec.version == 1
    assert 'workspace' not in spec.model_dump()


def test_credentials_default_to_true() -> None:
    """contracts D9: `credentials`, optional, default true; false runs the job without the tokens."""
    assert c.ToolPolicy().credentials is True
    assert c.ClaudeJob.model_validate(job(tools={'credentials': False})).tools.credentials is False


def test_events_by_kind() -> None:
    adapter: TypeAdapter = TypeAdapter(c.Event)
    task, job_id = uuid4(), uuid4()
    events = [
        c.ThinkingDelta(task_id=task, job_id=job_id, attempt=1, seq=0, sent_at=NOW, text='hm'),
        c.TextDelta(task_id=task, job_id=job_id, attempt=1, seq=1, sent_at=NOW, text='hi'),
        c.ToolUse(
            task_id=task, job_id=job_id, attempt=1, seq=2, sent_at=NOW, name='Bash', input_preview='{"command": "ls"}'
        ),
        c.ToolResult(
            task_id=task, job_id=job_id, attempt=1, seq=3, sent_at=NOW, name='Bash', is_error=True, preview='exit 1'
        ),
        c.ResultDelta(task_id=task, job_id=job_id, attempt=1, seq=4, sent_at=NOW, partial_json='{"verd'),
        c.JobStatus(task_id=task, job_id=job_id, attempt=1, seq=0, sent_at=NOW, state='running', template='plan'),
        c.TaskStatus(task_id=task, seq=1, sent_at=NOW, state='waiting', phase='plan', question='Approve the plan?'),
    ]
    for event in events:
        assert adapter.validate_json(event.model_dump_json()) == event


def test_tool_input_preview_is_capped() -> None:
    """R18: a `tool_use` carries the tool's input cut at 2,000 characters."""
    with pytest.raises(ValidationError):
        c.ToolUse(
            task_id=uuid4(), job_id=uuid4(), attempt=1, seq=0, sent_at=NOW, name='Write', input_preview='x' * 2001
        )


def test_tool_result_preview_is_capped() -> None:
    """R18, D13."""
    fields = {'task_id': uuid4(), 'job_id': uuid4(), 'attempt': 1, 'seq': 0, 'sent_at': NOW, 'name': 'Read'}
    assert len(c.ToolResult(**fields, is_error=False, preview='x' * 2000).preview) == 2000
    with pytest.raises(ValidationError):
        c.ToolResult(**fields, is_error=False, preview='x' * 2001)


def test_commands_by_type() -> None:
    adapter: TypeAdapter = TypeAdapter(c.Command)
    base = {'command_id': uuid4(), 'task_id': uuid4(), 'sent_at': NOW, 'source': 'tui'}
    commands = [
        c.TaskCreated(**base),
        c.UserMessage(**base, user_message_id=uuid4()),
        c.Approval(**base, user_message_id=uuid4(), approved=True),
        c.Cancel(**base, reason='not needed'),
    ]
    for command in commands:
        assert adapter.validate_json(command.model_dump_json()) == command


OBSERVED_REASONS = (
    'Completed',
    'Error',
    'OOMKilled',
    'DeadlineExceeded',
    'InvalidJobFile',
    'TooManyRestarts',
    'JobGone',
    'Started',  # D22, from M8
    'Hung',
    'Deleted',
)


def observed(**overrides: object) -> dict:
    return {'phase': 'Failed', 'exit_code': 1, 'reason': 'Error', 'message': 'exit 1', 'restarts': 0} | overrides


def test_the_sync_calls_shapes_round_trip() -> None:
    """contracts R19, D17."""
    report = c.JobObserved.model_validate(observed())
    answer = c.JobObservedAnswer(recorded=True)
    assert c.JobObserved.model_validate_json(report.model_dump_json()) == report
    assert c.JobObservedAnswer.model_validate_json(answer.model_dump_json()) == answer
    assert (report.version, answer.version) == (1, 1)


@pytest.mark.parametrize('reason', OBSERVED_REASONS)
def test_a_report_takes_each_reason_of_the_set(reason: str) -> None:
    """contracts R19, A4: D22's reasons among them."""
    assert c.JobObserved.model_validate(observed(reason=reason)).reason == reason


@pytest.mark.parametrize(
    'field',
    [
        {'reason': 'NotStarted'},
        {'reason': 'Oops'},
        {'phase': 'Pending'},
        {'restarts': -1},
        {'started_at': 'yesterday'},
        {'outcome': {'state': 'finished'}},
    ],
)
def test_a_report_refuses_what_is_outside_its_shape(field: dict) -> None:
    """contracts R19: the closed set of reasons, the three phases; D22: `started_at` a time, `outcome` a `JobOutcome`."""
    with pytest.raises(ValidationError):
        c.JobObserved.model_validate(observed(**field))


def test_a_start_report_with_pod_started_at_and_outcome_round_trips() -> None:
    """contracts A4, D22: the phase `Running`, the reason `Started`, and `pod`, `started_at` and `outcome`, through
    JSON; a report without them still validates, each None."""
    start = c.JobObserved.model_validate(
        observed(phase='Running', reason='Started', exit_code=None, pod='factory-worker-x', started_at=NOW.isoformat())
    )
    assert (start.phase, start.reason, start.pod, start.started_at, start.outcome) == (
        'Running',
        'Started',
        'factory-worker-x',
        NOW,
        None,
    )
    given = outcome()
    end = c.JobObserved.model_validate(observed(phase='Succeeded', reason='Completed', exit_code=0, outcome=given))
    assert end.outcome == c.JobOutcome.model_validate(given)
    for each in (start, end):
        assert c.JobObserved.model_validate_json(each.model_dump_json()) == each
    bare = c.JobObserved.model_validate(observed())
    assert (bare.pod, bare.started_at, bare.outcome, bare.version) == (None, None, None, 1)


@pytest.mark.parametrize(
    ('given', 'complete'),
    [
        (outcome(), True),
        (outcome(result_sha256=None), True),  # orchestrator R46 fails it, D19 doesn't
        (outcome(session_id=None), False),
        (outcome(num_turns=None), False),
        (outcome(duration_s=None), False),
        ({'version': 1, 'state': 'failed', 'reason': 'upload', 'detail': 'it broke'}, True),
        ({'version': 1, 'state': 'failed', 'reason': 'upload', 'detail': ''}, True),
        ({'version': 1, 'state': 'failed', 'reason': 'upload'}, False),
        ({'version': 1, 'state': 'failed', 'detail': 'it broke'}, False),
    ],
)
def test_an_outcome_has_its_states_fields(given: dict, complete: bool) -> None:
    """contracts A4, D19: `reason` and `detail` for a `failed`; `session_id`, `num_turns` and `duration_s` for a
    `finished`."""
    assert c.has_state_fields(c.JobOutcome.model_validate(given)) is complete


def test_a_reports_exit_code_is_optional() -> None:
    """contracts R19: none when the worker container left none."""
    without = observed(phase='Failed', reason='JobGone')
    del without['exit_code']
    assert c.JobObserved.model_validate(without).exit_code is None
    assert c.JobObserved.model_validate(observed(exit_code=None)).exit_code is None
    assert c.JobObserved.model_validate(observed(exit_code=137, reason='OOMKilled')).exit_code == 137


def test_the_sync_calls_shapes_ignore_unknown_fields() -> None:
    """contracts R19 (R9)."""
    assert c.JobObserved.model_validate(observed(added_later='x')).reason == 'Error'
    assert c.JobObservedAnswer.model_validate({'recorded': False, 'added_later': 'x'}).recorded is False


def test_broker_names() -> None:
    """A1, R1: the names of contracts.md's table, as literals, and the functions that build the others."""
    assert (c.COMMANDS_QUEUE, c.RESULTS_QUEUE, c.RESULTS_EXCHANGE, c.EVENTS_EXCHANGE) == (
        'factory.commands',
        'factory.results',
        'factory.results-in',
        'factory.events',
    )
    assert (c.DEAD_LETTER_EXCHANGE, c.DEAD_LETTER_QUEUE) == ('factory.dlx', 'factory.dead-letters')
    task = UUID('00000000-0000-4000-8000-000000000001')
    job_id = UUID('00000000-0000-4000-8000-000000000002')
    assert c.job_event_key(task, job_id, 'text') == f'task.{task}.job.{job_id}.text'
    assert c.task_status_key(task) == f'task.{task}.status'


def test_s3_keys() -> None:
    """R5: the keys `session_key`, `session_dir_prefix` and `artifact_key` build."""
    session = UUID('f4bef325-30b4-402f-a28c-fc4873cc3d03')
    task, job_id = uuid4(), uuid4()
    assert c.session_key(session) == f'sessions/{session}.jsonl'
    assert c.session_dir_prefix(session) == f'sessions/{session}/'
    assert c.artifact_key(task, job_id, 'logs/stderr.log') == f'artifacts/{task}/{job_id}/logs/stderr.log'
    for bad in ('', '/etc/passwd', '../x', 'a/../b'):
        with pytest.raises(ValueError, match='artifact'):
            c.artifact_key(task, job_id, bad)


def input_file(**overrides: object) -> dict:
    return {'name': 'run.log', 'key': 'inputs/t/m/run.log', 'sha256': 'a' * 64, 'bytes': 3} | overrides


@pytest.mark.parametrize(
    'name',
    ['CLAUDE.md', 'claude.local.md', 'agents.md', 'Agents.MD', '.claude', '-x', 'a' * 101, 'a\n', 'a b', 'a/b', ''],
)
def test_an_input_file_refuses_each_bad_name(name: str) -> None:
    """inputs R9 (R4's pattern, D10's names)."""
    with pytest.raises(ValidationError):
        c.InputFile.model_validate(input_file(name=name))
    with pytest.raises(ValueError, match='name'):
        c.input_key(uuid4(), uuid4(), name)


@pytest.mark.parametrize('name', ['a' * 100, 'a.B-c_1', '_x', '9.png', 'CLAUDE.md.txt'])
def test_an_input_file_takes_a_good_name(name: str) -> None:
    """inputs R9 (R4's pattern)."""
    assert c.InputFile.model_validate(input_file(name=name)).name == name


@pytest.mark.parametrize(
    'field', [{'sha256': 'A' * 64}, {'sha256': 'a' * 63}, {'bytes': -1}, {'bytes': 20 * 2**20 + 1}]
)
def test_an_input_files_sha256_and_bytes(field: dict) -> None:
    """inputs R9."""
    with pytest.raises(ValidationError):
        c.InputFile.model_validate(input_file(**field))
    for size in (0, 20 * 2**20):
        assert c.InputFile.model_validate(input_file(bytes=size)).bytes == size


def test_input_key() -> None:
    """inputs R6, R9."""
    task, message = uuid4(), uuid4()
    assert c.input_key(task, message, 'run.log') == f'inputs/{task}/{message}/run.log'


def test_a_spec_without_inputs_keeps_version_1() -> None:
    """inputs R9 (contracts R9)."""
    spec = c.ClaudeJob.model_validate(job())
    assert (spec.inputs, spec.version) == ((), 1)
    attached = c.ClaudeJob.model_validate(job(inputs=[input_file()]))
    assert c.ClaudeJob.model_validate_json(attached.model_dump_json()) == attached
    assert attached.inputs[0].name == 'run.log'


@pytest.mark.parametrize(
    'name',
    [
        c.COMMANDS_QUEUE,
        c.RESULTS_QUEUE,
        c.DEAD_LETTER_QUEUE,
        c.DEAD_LETTER_EXCHANGE,
        'amq.default',  # RabbitMQ's name for the default exchange: a write there reaches every queue
        'amq.topic',
    ],
)
def test_the_worker_account_can_not_touch(name: str) -> None:
    """Contracts R5a."""
    for pattern in (c.WORKER_CONFIGURE, c.WORKER_WRITE, c.WORKER_READ):
        assert not re.search(pattern, name), (pattern, name)


def test_the_worker_account_can_do_its_job() -> None:
    """Contracts R5a, worker R30: what `AmqpBroker` does, and no more."""
    status_queue = 'factory.worker.0a1b2c3d.0a1b2c3d'  # worker D23
    assert re.search(c.WORKER_CONFIGURE, status_queue)
    assert re.search(c.WORKER_WRITE, status_queue)  # binding it
    assert re.search(c.WORKER_READ, status_queue)
    for name in (c.RESULTS_EXCHANGE, c.EVENTS_EXCHANGE):
        assert not re.search(c.WORKER_CONFIGURE, name), name
    assert c.WORKER_READ == r'^(factory\.events|factory\.worker\..*)$'  # R5a, D16: the events and its own queues
    assert re.search(c.WORKER_WRITE, c.RESULTS_EXCHANGE)
    assert not re.search(c.WORKER_READ, c.RESULTS_EXCHANGE)
    assert re.search(c.WORKER_WRITE, c.EVENTS_EXCHANGE)
    assert re.search(c.WORKER_READ, c.EVENTS_EXCHANGE)


def test_the_worker_account_on_the_events_exchange() -> None:
    """Contracts R4, R5a: job keys to publish and status keys to bind, and nothing broader. R4a stops a status that
    gets onto the exchange another way."""
    task, job_id = uuid4(), uuid4()
    for kind in ('thinking', 'text', 'tool_use', 'tool_result', 'result_delta'):
        assert re.search(c.WORKER_TOPIC_WRITE, c.job_event_key(task, job_id, kind)), kind
    assert not re.search(c.WORKER_TOPIC_WRITE, c.task_status_key(task))
    assert re.search(c.WORKER_TOPIC_READ, c.task_status_key(task))
    for key in ('#', 'task.#', f'task.{task}.#', 'task.*.status', c.job_event_key(task, job_id, 'text')):
        assert not re.search(c.WORKER_TOPIC_READ, key), key


def test_project_dir_name_matches_claude_code() -> None:
    # The rule matched all 21 session directories Claude Code had created on the host (Nov 2 2026), underscores and
    # spaces included: every character but a letter or digit becomes '-'.
    assert c.project_dir_name('/home/dev/work/runtime') == '-home-dev-work-runtime'
    assert (
        c.project_dir_name('/tmp/claude-1000/-home-dev-work-runtime/abc_1/scratchpad')
        == '-tmp-claude-1000--home-dev-work-runtime-abc-1-scratchpad'
    )


def test_job_spec_options() -> None:
    spec = c.ClaudeJob.model_validate(
        job(ref='3e1f2a9', effort='medium', tools={'permission_mode': 'auto', 'mcp_servers': ['example-mcp']})
    )
    assert spec.effort == 'medium'
    assert spec.tools.mcp_servers == ('example-mcp',)


def test_durable_queue_arguments() -> None:
    assert c.DURABLE_QUEUE_ARGUMENTS == {'x-queue-type': 'classic', 'x-dead-letter-exchange': c.DEAD_LETTER_EXCHANGE}


def test_amqp_properties() -> None:
    spec = c.ClaudeJob.model_validate(job())
    assert c.amqp_properties(spec) == {
        'content_type': 'application/json',
        'type': 'claude',
        'message_id': f'{spec.job_id}:1',
    }
    started = c.JobStarted(**ids(), worker='w', claude_version='2.1.316', heartbeat_s=60)
    assert c.amqp_properties(started)['message_id'] == str(started.message_id)
    assert c.amqp_properties(started)['type'] == 'started'
    cancel = c.Cancel(command_id=uuid4(), task_id=uuid4(), sent_at=NOW, source='api')
    assert c.amqp_properties(cancel) == {
        'content_type': 'application/json',
        'type': 'cancel',
        'message_id': str(cancel.command_id),
    }
    event = c.TextDelta(task_id=uuid4(), job_id=uuid4(), attempt=1, seq=0, sent_at=NOW, text='x')
    assert c.amqp_properties(event) == {'content_type': 'application/json', 'type': 'text'}
    with pytest.raises(TypeError):
        c.amqp_properties(c.Limits(timeout_s=1))
