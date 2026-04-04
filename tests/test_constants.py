"""Tests for shared constants."""

from shibui_runtime.constants import INPUT_QUEUE
from shibui_runtime.constants import OUTPUT_QUEUE
from shibui_runtime.constants import REPOS
from shibui_runtime.constants import TEXT_QUEUE
from shibui_runtime.constants import THINKING_QUEUE


def test_queue_names_are_prefixed():
    for q in [INPUT_QUEUE, OUTPUT_QUEUE, TEXT_QUEUE, THINKING_QUEUE]:
        assert q.startswith('claude.')


def test_repos_list():
    assert 'shibuihq' in REPOS
    assert 'gamble' in REPOS
    assert 'gamble2sql' in REPOS
    assert 'runtime' in REPOS
