"""orchestrator A24's part: R65's check of a workspace's name and spec, item by item (`tests/factory_workspaces.py`'s
cases), the one text, and the version of a spec, offline."""

from __future__ import annotations

import hashlib
from typing import Any

import pytest

from shibui_runtime.factory import contracts as c
from shibui_runtime.factory import workspaces
from shibui_runtime.factory.workspaces import Target
from tests.factory_workspaces import CASES
from tests.factory_workspaces import NUL
from tests.factory_workspaces import PASSWORD
from tests.factory_workspaces import SPEC
from tests.factory_workspaces import Case
from tests.factory_workspaces import Change
from tests.factory_workspaces import spec
from tests.factory_workspaces import workspace_spec


def test_the_example_spec_passes() -> None:
    """R65: a spec that breaks no item, with no given targets; a name of 63 characters."""
    assert workspaces.check('example', workspace_spec()) == []
    assert workspaces.check('a' * 63, workspace_spec()) == []


@pytest.mark.parametrize('case', CASES, ids=[case.id for case in CASES])
def test_each_item_fails_alone_with_its_text(case: Case) -> None:
    """R65's items 1 to 8, each broken alone: its one failure, which never shows a password."""
    failures = workspaces.check(case.name, workspace_spec(case.change))
    assert failures == [case.failure]
    assert PASSWORD not in failures[0]


@pytest.mark.parametrize('rules', [None, '', '\n   \n\t\n'], ids=['absent', 'empty', 'blank-lines'])
def test_no_rules_pass(rules: str | None) -> None:
    """R65's item 8: an absent `rules`, `""` and blank lines alone mean no rules."""
    data = spec(lambda s: s.pop('rules') if rules is None else s.update(rules=rules))
    assert workspaces.check('example', c.WorkspaceSpec.model_validate(data)) == []


def test_a_target_of_another_workspace_fails_naming_that_workspace() -> None:
    """R65's item 9: compared by the target's name, the first given workspace that has it named; a context repo of the
    spec that is another workspace's target passes."""
    others = [Target('third', 'unrelated'), Target('other', 'shared-lib'), Target('fourth', 'shared-lib')]
    others.append(Target('other', 'style-guide'))
    assert workspaces.check('example', workspace_spec(), others) == [
        "repo 'shared-lib' is a target of the workspace 'other'"
    ]


def test_a_given_target_of_the_checked_name_is_ignored() -> None:
    """R65's item 9: a target of the checked workspace's own name is no other workspace's."""
    assert workspaces.check('example', workspace_spec(), [Target('example', 'web-app')]) == []


def several(s: dict[str, Any]) -> None:
    """A spec that breaks items 2 and 4 to 8, item 5 twice."""
    s['rules'] = f'# Rules{NUL}\n'
    s['repos']['web-app']['url'] = 'http://github.com/example-org/web-app.git'
    s['contextRepos']['style-guide']['url'] = 'https://user@github.com/example-org/style-guide.git'
    s['repos']['web-app']['context'].append('nowhere')
    s['repos']['shared-lib']['mcpServers'].append('wiki')
    s['contextRepos']['Bad.Name'] = {'url': 'https://gitlab.com/example-org/bad.git'}


def test_every_failure_comes_in_r65s_order_and_the_one_text_counts_the_rest() -> None:
    """R65: every item runs on the whole spec, in R65's order, `repos` before `contextRepos` within an item; the one
    text is the first failure and ` (and <n> more)`."""
    failures = workspaces.check('Bad_Name', workspace_spec(several), [Target('other', 'web-app')])
    assert failures == [
        "the name 'Bad_Name' is not a workspace name the factory takes (^[a-z0-9][a-z0-9-]*$, at most 63 characters)",
        "spec['rules'] holds a NUL or a lone surrogate",
        "context repo 'Bad.Name' is not a repo name the contracts take (^[a-z0-9][a-z0-9-]*$)",
        "repo 'web-app': its url has the scheme 'http', not https",
        "context repo 'style-guide': its url holds a user name or a password",
        "repo 'web-app' names the context repo 'nowhere', which is no repo of `repos` or `contextRepos`",
        "repo 'shared-lib' names the MCP server 'wiki', which is not in `mcpServers`",
        '`rules`: line 1 is a heading: the rules are a bullet list without one',
        "repo 'web-app' is a target of the workspace 'other'",
    ]
    assert workspaces.message(failures) == failures[0] + ' (and 8 more)'
    assert workspaces.message(failures[:1]) == failures[0]
    assert workspaces.message([]) is None


def test_a_url_with_several_problems_is_one_failure() -> None:
    """R65's item 5: one failure per URL, its problems joined."""
    data = spec(lambda s: s['repos']['web-app'].update(url='http://user@bitbucket.org/web-app.git'))
    assert workspaces.check('example', c.WorkspaceSpec.model_validate(data)) == [
        "repo 'web-app': its url has the scheme 'http', not https; is on 'bitbucket.org', which is no forge the factory "
        'knows (github.com, gitlab.com); holds a user name or a password'
    ]


# --- the version (R65) ---

LITERAL = (
    '{"contextRepos":{"style":{"url":"https://github.com/o/style.git"}},'
    '"mcpServers":{"docs":{"headers":{"A":"Bearer ${T}"},"type":"http","url":"https://m.example.com/mcp"}},'
    '"repos":{"web":{"context":["style"],"mcpServers":["docs"],"url":"https://github.com/o/web.git"}},'
    '"rules":"- Grüße, «rules»\\n"}'
)


def test_the_version_is_the_sha256_of_r65s_json() -> None:
    """R65: the JSON with its keys sorted, no white space, a non-ASCII text as it is, in UTF-8, whatever the order the
    spec gave its keys in."""
    given = {
        'rules': '- Grüße, «rules»\n',
        'repos': {'web': {'url': 'https://github.com/o/web.git', 'mcpServers': ['docs'], 'context': ['style']}},
        'mcpServers': {'docs': {'url': 'https://m.example.com/mcp', 'type': 'http', 'headers': {'A': 'Bearer ${T}'}}},
        'contextRepos': {'style': {'url': 'https://github.com/o/style.git'}},
    }
    expected = hashlib.sha256(LITERAL.encode('utf-8')).hexdigest()
    assert workspaces.version(c.WorkspaceSpec.model_validate(given)) == expected


def test_absent_and_empty_optional_fields_give_one_version() -> None:
    """R65: each absent optional field takes its empty value, so absent, null and empty give one object and one
    version."""
    url = 'https://github.com/o/web.git'
    absent = {'repos': {'web': {'url': url}}}
    nulls = {
        'repos': {'web': {'url': url, 'context': None, 'mcpServers': None}},
        'contextRepos': None,
        'mcpServers': None,
        'rules': None,
    }
    empty = {
        'repos': {'web': {'url': url, 'context': [], 'mcpServers': []}},
        'contextRepos': {},
        'mcpServers': {},
        'rules': '',
    }
    objects = [workspaces.spec_object(c.WorkspaceSpec.model_validate(given)) for given in (absent, nulls, empty)]
    assert objects == [empty] * 3
    versions = {workspaces.version(c.WorkspaceSpec.model_validate(given)) for given in (absent, nulls, empty)}
    assert versions == {hashlib.sha256(LITERAL_EMPTY.encode()).hexdigest()}


LITERAL_EMPTY = (
    '{"contextRepos":{},"mcpServers":{},"repos":{"web":{"context":[],"mcpServers":[],'
    '"url":"https://github.com/o/web.git"}},"rules":""}'
)


CHANGES: list[tuple[str, Change]] = [
    ('a-url', lambda s: s['repos']['web-app'].update(url='https://github.com/example-org/web-app-2.git')),
    ('a-context-entry-dropped', lambda s: s['repos']['web-app']['context'].pop()),
    ('the-context-reordered', lambda s: s['repos']['web-app']['context'].reverse()),
    ('a-server-dropped', lambda s: s['repos']['shared-lib']['mcpServers'].clear()),
    ('an-entrys-nested-value', lambda s: s['mcpServers']['docs-search']['headers'].update(Authorization='Bearer x')),
    ('a-catalog-entry-added', lambda s: s['mcpServers'].update(wiki={'type': 'http'})),
    ('the-rules', lambda s: s.update(rules=s['rules'] + '- one more.\n')),
    ('a-context-repo-added', lambda s: s['contextRepos'].update(extra={'url': 'https://github.com/o/extra.git'})),
    ('a-repo-renamed', lambda s: s['repos'].update({'web-app-2': s['repos'].pop('web-app')})),
]


@pytest.mark.parametrize('change', [change for _, change in CHANGES], ids=[name for name, _ in CHANGES])
def test_any_change_gives_a_new_version(change: Change) -> None:
    """R65: the version is taken of the whole spec."""
    assert workspaces.version(workspace_spec(change)) != workspaces.version(workspace_spec())


def test_the_versions_object_has_the_definitions_names() -> None:
    """R65: `spec_object` holds `WorkspaceSpec`'s, `WorkspaceRepo`'s and `ContextRepo`'s fields, every catalog entry
    whole, tuples as lists."""
    obj = workspaces.spec_object(workspace_spec())
    assert set(obj) == set(c.WorkspaceSpec.model_fields)
    assert all(set(entry) == set(c.WorkspaceRepo.model_fields) for entry in obj['repos'].values())
    assert all(set(entry) == set(c.ContextRepo.model_fields) for entry in obj['contextRepos'].values())
    assert obj['repos']['web-app'] == {**SPEC['repos']['web-app'], 'mcpServers': []}
    assert obj['repos']['shared-lib']['context'] == []
    assert obj['mcpServers'] == SPEC['mcpServers']
    assert obj['rules'] == SPEC['rules']
