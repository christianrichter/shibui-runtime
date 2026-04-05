"""Tests for PipelineTask model and state persistence."""

import tempfile

from shibui_runtime.pipeline_task import PipelineTask
from shibui_runtime.pipeline_task import load_pipeline_state
from shibui_runtime.pipeline_task import save_pipeline_state


def test_pipeline_task_roundtrip():
    task = PipelineTask(
        task_id='task-gentle-moose-abc123',
        workflow='plan-implement-review',
        original_prompt='add hello endpoint',
        current_stage='plan',
        repo='shibuihq',
    )
    task.status = 'running'
    task.iteration = 2
    task.results['plan'] = {'spec': 'do the thing'}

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
    assert t.results['plan'] == {'spec': 'do the thing'}


def test_load_pipeline_state_missing_file():
    loaded = load_pipeline_state('/tmp/nonexistent_pipeline_state.json')
    assert loaded == {}


def test_load_pipeline_state_corrupt_json():
    with tempfile.NamedTemporaryFile(suffix='.json', delete=False, mode='w') as f:
        f.write('not valid json{{{')
        path = f.name

    loaded = load_pipeline_state(path)
    assert loaded == {}
