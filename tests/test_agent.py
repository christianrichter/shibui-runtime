"""Tests for Agent model and state persistence."""

import tempfile

from shibui_runtime.agent import Agent
from shibui_runtime.agent import load_state
from shibui_runtime.agent import save_state


def test_agent_to_dict_roundtrip():
    agent = Agent('test-agent', repo='shibuihq')
    agent.session_id = 'sess-123'
    agent.messages = 5

    d = agent.to_dict()
    restored = Agent.from_dict(d)

    assert restored.name == 'test-agent'
    assert restored.repo == 'shibuihq'
    assert restored.session_id == 'sess-123'
    assert restored.messages == 5
    assert restored.pending == 0  # always reset on load


def test_save_and_load_state():
    agents_by_name = {
        'alpha': Agent('alpha', repo='gamble'),
        'beta': Agent('beta'),
    }
    agents_by_name['alpha'].session_id = 'sess-abc'
    agents_by_name['alpha'].messages = 3

    with tempfile.NamedTemporaryFile(suffix='.json', delete=False) as f:
        path = f.name

    save_state(path, agents_by_name)

    _loaded_agents, loaded_by_name = load_state(path)
    assert set(loaded_by_name.keys()) == {'alpha', 'beta'}
    assert loaded_by_name['alpha'].session_id == 'sess-abc'
    assert loaded_by_name['alpha'].messages == 3
    assert loaded_by_name['beta'].repo is None


def test_load_state_missing_file():
    agents, agents_by_name = load_state('/tmp/nonexistent_state_file.json')
    assert agents == {}
    assert agents_by_name == {}


def test_load_state_corrupt_json():
    with tempfile.NamedTemporaryFile(suffix='.json', delete=False, mode='w') as f:
        f.write('not valid json{{{')
        path = f.name

    agents, agents_by_name = load_state(path)
    assert agents == {}
    assert agents_by_name == {}
