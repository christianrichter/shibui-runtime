"""Tests for PipelineTask model."""

from shibui_runtime.client.pipeline_task import PipelineTask
from shibui_runtime.common.envelope import StageResult
from shibui_runtime.common.envelope import TaskEnvelope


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
