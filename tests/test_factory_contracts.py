"""The factory's contracts (docs/specs/contracts.md): validation rules, names, and the generated schemas."""

import json
from datetime import UTC
from datetime import datetime
from pathlib import Path
from typing import get_args
from uuid import UUID
from uuid import uuid4

import pytest
import yaml
from pydantic import TypeAdapter
from pydantic import ValidationError

from shibui_runtime.factory import contracts as c
from shibui_runtime.factory import schemas
from shibui_runtime.factory.api_models import NewTask

SCHEMA_DIR = Path(__file__).resolve().parents[1] / 'docs' / 'specs' / 'schemas'
WORKSPACE_DEFINITION = (
    Path(__file__).resolve().parents[1] / 'charts' / 'factory' / 'crds' / 'workspaces.shibui-runtime.crichter.io-v1.yml'
)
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


def test_make_schemas_removes_a_schema_it_no_longer_renders(tmp_path: Path) -> None:
    """contracts A3, D3: `make schemas` writes every schema, and removes the schema file of a contract that went (the
    result messages', M8's cleanup) and nothing else."""
    (tmp_path / 'result-message.schema.json').write_text('{}')
    (tmp_path / 'notes.md').write_text('kept')
    schemas.write(tmp_path)
    assert {p.name: p.read_text() for p in tmp_path.glob('*.schema.json')} == schemas.render()
    assert (tmp_path / 'notes.md').read_text() == 'kept'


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


def test_a_stored_spec_holding_prompt_key_null_validates() -> None:
    """contracts R9, worker R11: a spec stored before `prompt_key` went, which holds it as null, reads as before."""
    stored = json.dumps(job(prompt_key=None))
    spec = c.ClaudeJob.model_validate_json(stored)
    assert spec.prompt == 'Say hello.'
    assert 'prompt_key' not in spec.model_dump()


def test_unknown_fields_are_ignored() -> None:
    assert c.ClaudeJob.model_validate(job(added_later='x')).repo == 'runtime'


def failed(reason: str, detail: str = '') -> c.JobOutcome:
    return c.JobOutcome.model_validate({'version': 1, 'state': 'failed', 'reason': reason, 'detail': detail})


def test_failure_reason_is_closed() -> None:
    with pytest.raises(ValidationError):
        failed('oops')


def test_a_cancelled_job_fails_with_its_own_reason() -> None:
    """contracts D7: `cancelled`, a value added to the closed list; version 1."""
    outcome = failed('cancelled', 'the task was cancelled')
    assert c.JobOutcome.model_validate_json(outcome.model_dump_json()) == outcome
    assert outcome.version == 1


@pytest.mark.parametrize('reason', ['upload', 'result_mismatch', 'deleted'])
def test_a_failed_takes_each_reason_m8_adds(reason: str) -> None:
    """contracts A4, D21: values added to the closed list; version 1."""
    outcome = failed(reason)
    assert c.JobOutcome.model_validate_json(outcome.model_dump_json()) == outcome
    assert outcome.version == 1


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
        'warnings': ['a warning'],
        'claude_version': '2.1.316',
        'result_sha256': SHA256,
    } | overrides


def test_a_job_outcome_round_trips() -> None:
    """contracts A4, D19, R9: a `finished`'s and a `failed`'s outcome through JSON; an unknown field is ignored, and
    so is the `artifact_keys` an older worker's outcome holds."""
    given = outcome()
    finished = c.JobOutcome.model_validate(given)
    failed = c.JobOutcome.model_validate(
        {'version': 1, 'state': 'failed', 'reason': 'upload', 'detail': 'upload of x failed 3 times'}
    )
    for each in (finished, failed):
        assert c.JobOutcome.model_validate_json(each.model_dump_json()) == each
    assert (failed.session_id, failed.warnings, failed.result_sha256) == (None, (), None)
    assert c.JobOutcome.model_validate({**given, 'added_later': 'x'}) == finished
    assert c.JobOutcome.model_validate({**given, 'artifact_keys': ['artifacts/t/j/result.json']}) == finished
    assert 'artifact_keys' not in finished.model_dump()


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


def test_a_spec_with_the_workspace_removed_on_nov_18_no_longer_validates() -> None:
    """contracts D35, D15: a spec stored before Nov 18 2026 holds `workspace` with its old shape, which doesn't
    validate as a `ClaudeJob` from M12 on."""
    with pytest.raises(ValidationError):
        c.ClaudeJob.model_validate(job(workspace={'commit': 'a' * 40, 'path': 'rules/SHARED.md'}))


def test_credentials_default_to_true() -> None:
    """contracts D9: `credentials`, optional, default true; false runs the job without the tokens."""
    assert c.ToolPolicy().credentials is True
    assert c.ClaudeJob.model_validate(job(tools={'credentials': False})).tools.credentials is False


def test_events_by_kind() -> None:
    """A1: R16, D33: `Event` takes a task's two status events, and nothing else: the schema holds them alone."""
    adapter: TypeAdapter = TypeAdapter(c.Event)
    task, job_id = uuid4(), uuid4()
    events = [
        c.JobStatus(task_id=task, job_id=job_id, attempt=1, seq=0, sent_at=NOW, state='running', template='plan'),
        c.TaskStatus(task_id=task, seq=1, sent_at=NOW, state='waiting', phase='plan', question='Approve the plan?'),
    ]
    for event in events:
        assert adapter.validate_json(event.model_dump_json()) == event
    assert set(schema_of('event')['$defs']) == {'JobStatus', 'TaskStatus'}


JOB_EVENT = {'task_id': str(uuid4()), 'job_id': str(uuid4()), 'attempt': 1, 'seq': 0, 'sent_at': NOW.isoformat()}


@pytest.mark.parametrize(
    'event',
    [
        JOB_EVENT | {'kind': 'thinking', 'text': 'hm'},
        JOB_EVENT | {'kind': 'text', 'text': 'hi'},
        JOB_EVENT | {'kind': 'tool_use', 'name': 'Bash', 'input_preview': '{"command": "ls"}'},
        JOB_EVENT | {'kind': 'tool_result', 'name': 'Bash', 'is_error': True, 'preview': 'exit 1'},
        JOB_EVENT | {'kind': 'result_delta', 'partial_json': '{"verd'},
    ],
    ids=['thinking', 'text', 'tool_use', 'tool_result', 'result_delta'],
)
def test_a_former_job_event_is_refused(event: dict) -> None:
    """A1: D33, R8: the five job events, as a worker before M11 sent them, are no `Event`."""
    with pytest.raises(ValidationError):
        TypeAdapter(c.Event).validate_python(event)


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
        {'result': 1},
        {'result': {'structured_output': {}}},
    ],
)
def test_a_report_refuses_what_is_outside_its_shape(field: dict) -> None:
    """contracts R19, D22, D23."""
    with pytest.raises(ValidationError):
        c.JobObserved.model_validate(observed(**field))


def test_a_start_report_with_pod_started_at_and_outcome_round_trips() -> None:
    """contracts A4: R19, D22, R9."""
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


def test_a_report_takes_its_result_as_an_optional_string() -> None:
    """contracts A6: R19's `result`, D23, R9."""
    text = '{"structured_output": {"summary": "Grüße\\n"}}\n'
    end = c.JobObserved.model_validate(
        observed(phase='Succeeded', reason='Completed', exit_code=0, outcome=outcome(), result=text)
    )
    assert (end.result, end.version) == (text, 1)
    assert c.JobObserved.model_validate_json(end.model_dump_json()) == end
    assert c.JobObserved.model_validate(observed(result=None)).result is None
    assert c.JobObserved.model_validate(observed()).result is None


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
    """contracts A4, D19."""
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


# --- the run call (M9): contracts A7, R22, D25, D26 ---

RUN_FILE = {'name': 'notes.md', 'key': 'inputs/t/m/notes.md', 'sha256': 'a' * 64, 'bytes': 12}


def run_observed(**overrides: object) -> dict:
    return {
        'uid': '5b0c2a1e-0000-4000-8000-000000000001',
        'spec': {
            'playbook': 'job',
            'repo': 'runtime',
            'ref': 'master',
            'prompt': 'Say hello.',
            'template': {'limits': {'timeout_s': 600}, 'tools': {'allowed_tools': ['Read']}},
            'linearIssue': 'ABC-1',
            'source': 'kubectl',
            'files': [RUN_FILE],
        },
        'deleted': False,
        'messages': [
            {
                'name': '00000000-0000-4000-8000-000000000002',
                'type': 'approval',
                'text': 'ship it',
                'approved': True,
                'files': [RUN_FILE],
                'source': 'kubectl',
                'created_at': '2026-12-13T10:00:00Z',
            }
        ],
        'factory_jobs': [
            {'name': '00000000-0000-4000-8000-000000000003-a1', 'phase': 'Running'},
            {'name': '00000000-0000-4000-8000-000000000004-a1', 'refused': 'spec.job: Required value'},
        ],
    } | overrides


# a job with nested fields, a float, a null and one the contracts don't know
ANSWERED_JOB = {
    'version': 1,
    'kind': 'claude',
    'job_id': '00000000-0000-4000-8000-000000000005',
    'limits': {'timeout_s': 3600, 'max_budget_usd': 2.5},
    'prompt': None,
    'added_later': {'nested': [1, 'two', None]},
}


def run_answer(**overrides: object) -> dict:
    return {
        'recorded': True,
        'state': 'waiting',
        'phase': 'review',
        'question': 'Merge it?',
        'cost_usd': 1.25,
        'deciding': True,
        'messages': [
            {'name': '00000000-0000-4000-8000-000000000002', 'verdict': 'accepted'},
            {'name': '00000000-0000-4000-8000-000000000006', 'verdict': 'refused', 'reason': 'already cancelled'},
        ],
        'factory_jobs': [{'name': '00000000-0000-4000-8000-000000000005-a1', 'job': ANSWERED_JOB}],
    } | overrides


def schema_of(name: str) -> dict:
    return json.loads(schemas.render()[f'{name}.schema.json'])


def test_the_run_calls_shapes_round_trip() -> None:
    """contracts A7: R22, D25; `version` 1, written by default."""
    observed_run = c.RunObserved.model_validate(run_observed())
    answer = c.RunAnswer.model_validate(run_answer())
    assert c.RunObserved.model_validate_json(observed_run.model_dump_json()) == observed_run
    assert c.RunAnswer.model_validate_json(answer.model_dump_json()) == answer
    assert (observed_run.version, answer.version) == (1, 1)
    assert json.loads(observed_run.model_dump_json())['spec']['linearIssue'] == 'ABC-1'
    assert json.loads(answer.model_dump_json())['version'] == 1


def test_a_run_observeds_required_and_optional_fields() -> None:
    """contracts A7: R22's required and optional fields of `RunObserved`."""
    definitions = schema_of('run-observed')['$defs']
    assert schema_of('run-observed')['required'] == ['uid', 'spec', 'deleted', 'messages', 'factory_jobs']
    assert definitions['RunSpec']['required'] == ['playbook']
    assert definitions['ObservedMessage']['required'] == ['name', 'type', 'created_at']
    assert definitions['ObservedFactoryJob']['required'] == ['name']
    assert 'required' not in definitions['RunFile']
    bare = {
        'uid': 'u',
        'spec': {'playbook': 'job'},
        'deleted': True,
        'messages': [{'name': 'm', 'type': 'reply', 'created_at': '2026-12-13T10:00:00Z'}],
        'factory_jobs': [{'name': 'f'}],
    }
    assert c.RunObserved.model_validate(bare).spec.repo is None
    nulls = {
        **bare,
        'spec': dict.fromkeys(('repo', 'ref', 'prompt', 'template', 'linearIssue', 'source', 'files'), None)
        | {'playbook': 'job'},
        'messages': [
            dict.fromkeys(('text', 'approved', 'files', 'source'), None)
            | {'name': 'm', 'type': 'reply', 'created_at': 'x', 'files': [dict.fromkeys(RUN_FILE, None)]}
        ],
        'factory_jobs': [{'name': 'f', 'phase': None, 'refused': None}],
    }
    assert c.RunObserved.model_validate(nulls).messages[0].files == (c.RunFile(),)
    for path in (('spec', 'playbook'), ('messages', 0, 'name'), ('messages', 0, 'type'), ('messages', 0, 'created_at')):
        body = json.loads(json.dumps(bare))
        container = body
        for step in path[:-1]:
            container = container[step]
        del container[path[-1]]
        with pytest.raises(ValidationError):
            c.RunObserved.model_validate(body)


def test_a_run_observed_takes_any_value() -> None:
    """contracts A7: R22's values of `RunObserved`."""
    odd_file = {'name': '../CLAUDE.md', 'key': '', 'sha256': 'not a hash', 'bytes': -1}
    body = run_observed(
        spec={'playbook': 'no such playbook', 'source': 'carrier pigeon', 'ref': '-x', 'repo': 'Not A Repo!'},
        messages=[
            {
                'name': 'not-a-uuid',
                'type': 'shout',
                'text': 'x' * (1024 * 1024),
                'source': 'somewhere',
                'files': [odd_file],
                'created_at': 'whenever',
            }
        ],
    )
    observed_run = c.RunObserved.model_validate(body)
    assert observed_run.messages[0].type == 'shout'
    assert observed_run.messages[0].files == (c.RunFile.model_validate(odd_file),)
    text = json.dumps(schema_of('run-observed'))
    for constraint in ('"enum"', '"pattern"', '"maxLength"', '"minimum"', '"maximum"', '"format"'):
        assert constraint not in text, constraint


def test_a_run_answers_fields() -> None:
    """contracts A7: R22's fields of `RunAnswer`."""
    schema = schema_of('run-answer')
    assert schema['required'] == ['recorded']
    assert schema['$defs']['MessageVerdict']['required'] == ['name', 'verdict']
    assert schema['$defs']['FactoryJobToCreate']['required'] == ['name', 'job']
    refused = c.RunAnswer.model_validate({'recorded': False, 'refused': 'no playbook named x'})
    assert (refused.state, refused.deciding, refused.messages, refused.factory_jobs) == (None, False, (), ())
    for state in ('running', 'waiting', 'done', 'failed', 'cancelled'):
        assert c.RunAnswer.model_validate(run_answer(state=state)).state == state
    for field in ({'state': 'Running'}, {'state': 'queued'}, {'recorded': None}):
        with pytest.raises(ValidationError):
            c.RunAnswer.model_validate(run_answer(**field))
    with pytest.raises(ValidationError):
        c.RunAnswer.model_validate(run_answer(messages=[{'name': 'm', 'verdict': 'maybe'}]))
    assert c.RunAnswer.model_validate(run_answer(added_later='x')).recorded is True


def test_a_run_answers_job_is_an_object_without_fields() -> None:
    """contracts A7: R22's `job` (operator D5, R28)."""
    job_schema = schema_of('run-answer')['$defs']['FactoryJobToCreate']['properties']['job']
    assert job_schema['type'] == 'object'
    assert 'properties' not in job_schema
    assert job_schema.get('additionalProperties', True) is True
    answer = c.RunAnswer.model_validate(run_answer())
    assert json.loads(answer.model_dump_json())['factory_jobs'][0]['job'] == ANSWERED_JOB


# --- the playbook call (M10): contracts A8, R23, D30 ---

PLAYBOOK_FILES = {
    'playbook.md': '---\nphases: [run]\n---\nThe prose.\n',
    'job.md': 'Do it.\n',
    'job.schema.json': '{"type": "object"}\n',
}
VERSION = 'a' * 64


def test_the_playbook_calls_shapes_round_trip() -> None:
    """contracts A8: R23, D30; `version` 1, written by default."""
    observed_playbook = c.PlaybookObserved.model_validate({'files': PLAYBOOK_FILES, 'deleted': False})
    answer = c.PlaybookAnswer.model_validate({'ready': False, 'playbook_version': VERSION, 'message': 'job.md: broken'})
    assert c.PlaybookObserved.model_validate_json(observed_playbook.model_dump_json()) == observed_playbook
    assert c.PlaybookAnswer.model_validate_json(answer.model_dump_json()) == answer
    assert (observed_playbook.version, answer.version) == (1, 1)
    assert json.loads(observed_playbook.model_dump_json()) == {'version': 1, 'files': PLAYBOOK_FILES, 'deleted': False}
    assert json.loads(answer.model_dump_json()) == {
        'version': 1,
        'ready': False,
        'playbook_version': VERSION,
        'message': 'job.md: broken',
    }


def test_a_playbook_answers_version_is_the_contracts() -> None:
    """contracts A8: R23: the playbook's version is `playbook_version`, and `version` the contract's, 1, as every call
    shape's."""
    assert set(c.PlaybookAnswer.model_fields) == {'version', 'ready', 'playbook_version', 'message'}
    assert set(schema_of('playbook-answer')['properties']) == {'version', 'ready', 'playbook_version', 'message'}
    assert schema_of('playbook-answer')['properties']['version']['const'] == 1
    assert schema_of('playbook-observed')['properties']['version']['const'] == 1
    with pytest.raises(ValidationError):
        c.PlaybookAnswer.model_validate({'ready': True, 'version': VERSION})


def test_the_playbook_calls_required_and_optional_fields() -> None:
    """contracts A8: R23's required and optional fields, the expected lists taken from R23 and checked against
    contracts.py: optional the fields R23 may give as none, required the others but the contract's `version`; `files`
    empty in a call."""
    assert schema_of('playbook-observed')['required'] == ['files', 'deleted']
    assert schema_of('playbook-answer')['required'] == ['ready']
    assert c.PlaybookObserved.model_validate({'files': {}, 'deleted': True}).files == {}
    for missing in ({'files': {}}, {'deleted': False}):
        with pytest.raises(ValidationError):
            c.PlaybookObserved.model_validate(missing)
    bare = c.PlaybookAnswer.model_validate({'ready': True})
    assert (bare.playbook_version, bare.message) == (None, None)
    nulls = c.PlaybookAnswer.model_validate({'ready': False, 'playbook_version': None, 'message': None})
    assert (nulls.playbook_version, nulls.message) == (None, None)
    for body in ({}, {'ready': None}, {'playbook_version': VERSION}):
        with pytest.raises(ValidationError):
            c.PlaybookAnswer.model_validate(body)
    assert c.PlaybookAnswer.model_validate({'ready': True, 'added_later': 'x'}).ready is True


def test_a_playbook_observed_takes_any_file() -> None:
    """contracts A8: R23, no constraint on a file's name, its text or their number."""
    odd = {'': 'empty name', '.': 'dot', '..': 'dots', 'a/b': 'slash', '.hidden': '', 'n' * 300: 'long', 'nul\x00': 'x'}
    many = {f'file-{number}.md': 'x' * (1024 * 1024 if number == 0 else 1) for number in range(1000)}
    for files in (odd, many):
        assert c.PlaybookObserved.model_validate({'files': files, 'deleted': False}).files == files
    text = json.dumps(schema_of('playbook-observed'))
    constraints = ('"enum"', '"pattern"', '"maxLength"', '"minLength"', '"maxProperties"', '"propertyNames"')
    for constraint in (*constraints, '"patternProperties"', '"format"'):
        assert constraint not in text, constraint


def test_a_run_answers_workspace_is_optional() -> None:
    """contracts A9: R22's `workspace`, optional and none by default, and none in a refused answer."""
    assert 'workspace' not in schema_of('run-answer')['required']
    assert c.RunAnswer.model_validate(run_answer()).workspace is None
    assert c.RunAnswer.model_validate({'recorded': False, 'refused': 'no playbook named x'}).workspace is None
    answer = c.RunAnswer.model_validate(run_answer(workspace='example'))
    assert answer.workspace == 'example'
    assert json.loads(answer.model_dump_json())['workspace'] == 'example'
    assert json.loads(c.RunAnswer(recorded=True).model_dump_json())['workspace'] is None


# --- the workspace call (M12): contracts A9, R24, D35 ---

# a catalog entry with nested objects, a list, a float, a bool and a null, which the shapes keep whole
CATALOG_ENTRY = {
    'type': 'stdio',
    'command': 'npx',
    'args': ['-y', '@example/docs-search'],
    'env': {'DOCS_TOKEN': '${DOCS_TOKEN}'},
    'timeout': 2.5,
    'enabled': True,
    'note': None,
    'nested': {'deeper': [1, {'x': 'y'}]},
}
WORKSPACE_SPEC = {
    'repos': {
        'web-app': {'url': 'https://github.com/example-org/web-app.git', 'context': ['shared-lib', 'style-guide']},
        'shared-lib': {'url': 'https://gitlab.com/example-org/shared-lib.git', 'mcpServers': ['docs-search']},
    },
    'contextRepos': {'style-guide': {'url': 'https://github.com/example-org/style-guide.git'}},
    'mcpServers': {'docs-search': CATALOG_ENTRY},
    'rules': '- **Run the checks.**\n',
}


def test_the_workspace_calls_shapes_round_trip() -> None:
    """contracts A9: R24, D35; `version` 1, written by default, and the definition's camelCase names."""
    observed_workspace = c.WorkspaceObserved.model_validate({'spec': WORKSPACE_SPEC, 'deleted': False})
    answer = c.WorkspaceAnswer.model_validate(
        {'ready': True, 'workspace_version': VERSION, 'repos': 2, 'context_repos': 1, 'mcp_servers': 1}
    )
    assert c.WorkspaceObserved.model_validate_json(observed_workspace.model_dump_json()) == observed_workspace
    assert c.WorkspaceAnswer.model_validate_json(answer.model_dump_json()) == answer
    assert (observed_workspace.version, answer.version) == (1, 1)
    written = json.loads(observed_workspace.model_dump_json(exclude_none=True))
    assert written == {'version': 1, 'spec': WORKSPACE_SPEC, 'deleted': False}
    assert json.loads(answer.model_dump_json()) == {
        'version': 1,
        'ready': True,
        'workspace_version': VERSION,
        'message': None,
        'repos': 2,
        'context_repos': 1,
        'mcp_servers': 1,
    }


def test_the_workspace_calls_required_and_optional_fields() -> None:
    """contracts A9: R24's required and optional fields: `spec` and `deleted`; `ready`; `repos` and each `url`; every
    other field optional, none when absent."""
    observed_schema = schema_of('workspace-observed')
    definitions = observed_schema['$defs']
    assert observed_schema['required'] == ['spec', 'deleted']
    assert definitions['WorkspaceSpec']['required'] == ['repos']
    assert definitions['WorkspaceRepo']['required'] == ['url']
    assert definitions['ContextRepo']['required'] == ['url']
    assert schema_of('workspace-answer')['required'] == ['ready']
    bare = c.WorkspaceObserved.model_validate({'spec': {'repos': {}}, 'deleted': True})
    assert (bare.spec.contextRepos, bare.spec.mcpServers, bare.spec.rules) == (None, None, None)
    nulls = {
        'spec': {
            'repos': {'a': {'url': 'u', 'context': None, 'mcpServers': None}},
            'contextRepos': None,
            'mcpServers': None,
            'rules': None,
        },
        'deleted': False,
    }
    assert c.WorkspaceObserved.model_validate(nulls).spec.repos['a'] == c.WorkspaceRepo(url='u')
    for missing in (
        {'deleted': False},
        {'spec': {'repos': {}}},
        {'spec': {}, 'deleted': False},
        {'spec': {'repos': {'a': {}}}, 'deleted': False},
        {'spec': {'repos': {}, 'contextRepos': {'b': {}}}, 'deleted': False},
    ):
        with pytest.raises(ValidationError):
            c.WorkspaceObserved.model_validate(missing)
    answer = c.WorkspaceAnswer.model_validate({'ready': False})
    assert (
        answer.workspace_version,
        answer.message,
        answer.repos,
        answer.context_repos,
        answer.mcp_servers,
    ) == (None, None, None, None, None)
    for body in ({}, {'ready': None}, {'workspace_version': VERSION}):
        with pytest.raises(ValidationError):
            c.WorkspaceAnswer.model_validate(body)
    assert c.WorkspaceAnswer.model_validate({'ready': True, 'added_later': 'x'}).ready is True
    assert (
        c.WorkspaceObserved.model_validate({'spec': {'repos': {}}, 'deleted': False, 'added_later': 1}).deleted is False
    )


def test_a_workspace_answers_version_is_the_contracts() -> None:
    """contracts A9: R24: the workspace's version is `workspace_version`, and `version` the contract's, 1, as every
    call shape's."""
    fields = {'version', 'ready', 'workspace_version', 'message', 'repos', 'context_repos', 'mcp_servers'}
    assert set(c.WorkspaceAnswer.model_fields) == fields
    assert set(schema_of('workspace-answer')['properties']) == fields
    assert schema_of('workspace-answer')['properties']['version']['const'] == 1
    assert schema_of('workspace-observed')['properties']['version']['const'] == 1
    with pytest.raises(ValidationError):
        c.WorkspaceAnswer.model_validate({'ready': True, 'version': VERSION})


def test_a_workspace_specs_names_are_the_definitions() -> None:
    """contracts A9: R24, `WorkspaceSpec`'s, `WorkspaceRepo`'s and `ContextRepo`'s fields are the committed definition's
    (operator R37)."""
    [crd] = [document for document in yaml.safe_load_all(WORKSPACE_DEFINITION.read_text()) if document]
    spec = crd['spec']['versions'][0]['schema']['openAPIV3Schema']['properties']['spec']
    assert set(c.WorkspaceSpec.model_fields) == set(spec['properties'])
    assert set(c.WorkspaceRepo.model_fields) == set(spec['properties']['repos']['additionalProperties']['properties'])
    assert set(c.ContextRepo.model_fields) == set(
        spec['properties']['contextRepos']['additionalProperties']['properties']
    )


def test_a_workspace_observed_takes_any_value() -> None:
    """contracts A9: R24, none of the orchestrator's rules: no pattern, minimum or size, and nothing on a catalog
    entry's fields, which comes back whole."""
    odd = {
        'repos': {'Not A Name!': {'url': '', 'context': ['', 'x' * 300], 'mcpServers': ['nowhere']}},
        'contextRepos': {'..': {'url': 'not a url'}},
        'mcpServers': {'': {}, 'docs-search': CATALOG_ENTRY},
        'rules': 'x' * (1024 * 1024),
    }
    observed_workspace = c.WorkspaceObserved.model_validate({'spec': odd, 'deleted': False})
    assert json.loads(observed_workspace.model_dump_json())['spec']['mcpServers'] == odd['mcpServers']
    assert observed_workspace.spec.repos['Not A Name!'].context == ('', 'x' * 300)
    for name in ('workspace-observed', 'workspace-answer'):
        text = json.dumps(schema_of(name))
        constraints = ('"enum"', '"pattern"', '"maxLength"', '"minLength"', '"maxProperties"', '"propertyNames"')
        for constraint in (*constraints, '"patternProperties"', '"minimum"', '"maximum"', '"format"'):
            assert constraint not in text, (name, constraint)


# --- the job's workspace (M12): contracts A9, R25, D35 ---

JOB_WORKSPACE = {
    'name': 'example',
    'version': VERSION,
    'url': 'https://github.com/example-org/web-app.git',
    'context': [{'name': 'shared-lib', 'url': 'https://gitlab.com/example-org/shared-lib.git'}],
    'mcp_servers': {'docs-search': CATALOG_ENTRY},
    'rules': '- **Run the checks.**\n',
}


def test_a_job_is_valid_with_and_without_its_workspace() -> None:
    """contracts A9: R25, D35: `workspace` optional, none when absent, `version` still 1; given, it round-trips with its
    catalog entry kept whole."""
    without = c.ClaudeJob.model_validate(job())
    assert (without.workspace, without.version) == (None, 1)
    spec = c.ClaudeJob.model_validate(job(workspace=JOB_WORKSPACE))
    assert spec.version == 1
    assert c.ClaudeJob.model_validate_json(spec.model_dump_json()) == spec
    assert json.loads(spec.model_dump_json())['workspace'] == JOB_WORKSPACE
    assert spec.workspace is not None
    assert spec.workspace.context == (c.JobContextRepo(name='shared-lib', url=JOB_WORKSPACE['context'][0]['url']),)
    empty = c.ClaudeJob.model_validate(job(workspace=JOB_WORKSPACE | {'context': [], 'mcp_servers': {}, 'rules': ''}))
    assert empty.workspace is not None
    assert (empty.workspace.context, empty.workspace.mcp_servers, empty.workspace.rules) == ((), {}, '')


@pytest.mark.parametrize('field', list(JOB_WORKSPACE))
def test_each_field_of_a_jobs_workspace_is_required(field: str) -> None:
    """contracts A9: R25."""
    given = {key: value for key, value in JOB_WORKSPACE.items() if key != field}
    with pytest.raises(ValidationError):
        c.ClaudeJob.model_validate(job(workspace=given))
    with pytest.raises(ValidationError):
        c.ClaudeJob.model_validate(job(workspace=JOB_WORKSPACE | {'context': [{'name': 'shared-lib'}]}))


@pytest.mark.parametrize(
    'change',
    [
        {'name': 'Example'},
        {'name': 'web_app'},
        {'name': '-example'},
        {'name': 'example\n'},
        {'context': [{'name': 'Shared-Lib', 'url': 'u'}]},
        {'context': [{'name': '../shared-lib', 'url': 'u'}]},
        {'version': 'A' * 64},
        {'version': 'a' * 63},
        {'version': 'a' * 65},
        {'version': 'g' * 64},
    ],
)
def test_a_jobs_workspace_refuses_a_name_or_a_version_off_its_pattern(change: dict) -> None:
    """contracts A9: R25: `name` and each context repo's `name` match NAME_PATTERN, `version` is 64 lower-case hex
    digits."""
    with pytest.raises(ValidationError):
        c.ClaudeJob.model_validate(job(workspace=JOB_WORKSPACE | change))


def test_source_takes_kubectl() -> None:
    """contracts A7: D26; api R4's `source`."""
    assert 'kubectl' in get_args(c.Source)
    assert NewTask(repo='runtime', prompt='Say hello.', source='kubectl').source == 'kubectl'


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
