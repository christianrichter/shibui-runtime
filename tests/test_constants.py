"""Tests for shared constants."""

from shibui_runtime.common.constants import REPOS
from shibui_runtime.common.constants import RK_TEXT
from shibui_runtime.common.constants import RK_THINKING


def test_routing_keys_are_prefixed():
    for rk in [RK_TEXT, RK_THINKING]:
        assert rk.startswith('claude.')


def test_repos_list():
    assert 'shibuihq' in REPOS
    assert 'gamble' in REPOS
    assert 'gamble2sql' in REPOS
    assert 'runtime' in REPOS
