"""Tests for PipelineTask model and state persistence."""

import json
import tempfile

from shibui_runtime.client.pipeline_task import PipelineTask
from shibui_runtime.client.pipeline_task import load_pipeline_state
from shibui_runtime.client.pipeline_task import save_pipeline_state
from shibui_runtime.common.envelope import StageResult
from shibui_runtime.common.envelope import TaskEnvelope


def test_pipeline_task_roundtrip():
    envelope = TaskEnvelope(
        correlation_id='task-gentle-moose-abc123',
        workflow='plan-implement-review',
        stage='plan',
        original_prompt='add hello endpoint',
        repo='shibuihq',
    )
    envelope.iteration = 2
    envelope.results['plan'] = StageResult(stage='plan', data={'spec': 'do the thing'}, session_id='sess-1')
    task = PipelineTask(envelope=envelope, status='running')
    task.progress_snippets['implement'] = {'summary': 'in progress'}

    tasks = {'task-gentle-moose-abc123': task}
    with tempfile.NamedTemporaryFile(suffix='.json', delete=False) as f:
        path = f.name

    save_pipeline_state(path, tasks)
    loaded = load_pipeline_state(path)

    assert 'task-gentle-moose-abc123' in loaded
    t = loaded['task-gentle-moose-abc123']
    assert t.task_id == 'task-gentle-moose-abc123'
    assert t.workflow == 'plan-implement-review'
    assert t.repo == 'shibuihq'
    assert t.status == 'running'
    assert t.iteration == 2
    assert t.results['plan'].data == {'spec': 'do the thing'}
    assert t.results['plan'].session_id == 'sess-1'
    assert t.progress_snippets['implement'] == {'summary': 'in progress'}


def test_load_pipeline_state_missing_file():
    loaded = load_pipeline_state('/tmp/nonexistent_pipeline_state.json')
    assert loaded == {}


def test_load_pipeline_state_corrupt_json():
    with tempfile.NamedTemporaryFile(suffix='.json', delete=False, mode='w') as f:
        f.write('not valid json{{{')
        path = f.name

    loaded = load_pipeline_state(path)
    assert loaded == {}


def test_load_pipeline_state_old_format():
    """Files from before the envelope refactor should be discarded wholesale."""
    old_format = {
        'task-abc': {
            'task_id': 'task-abc',
            'workflow': 'plan-implement-review',
            'original_prompt': 'do something',
            'current_stage': 'plan',
            'status': 'running',
            'results': {'plan': {'spec': 'legacy'}},
        }
    }
    with tempfile.NamedTemporaryFile(suffix='.json', delete=False, mode='w') as f:
        json.dump(old_format, f)
        path = f.name

    loaded = load_pipeline_state(path)
    assert loaded == {}


def test_display_results_merge():
    """display_results() overlays envelope.results on top of progress_snippets."""
    envelope = TaskEnvelope(
        correlation_id='task-merge-test',
        workflow='plan-implement-review',
        stage='review',
        original_prompt='test merge',
    )
    envelope.results['plan'] = StageResult(stage='plan', data={'response': 'full plan text'})
    task = PipelineTask(envelope=envelope)
    task.progress_snippets['implement'] = {'summary': 'snippet only'}

    merged = task.display_results()
    assert merged == {
        'plan': {'response': 'full plan text'},
        'implement': {'summary': 'snippet only'},
    }

    # Envelope data wins when both stores have the same stage.
    task.progress_snippets['plan'] = {'response': 'stale snippet'}
    merged = task.display_results()
    assert merged['plan'] == {'response': 'full plan text'}
