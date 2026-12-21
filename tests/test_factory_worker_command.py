"""Worker A1: the command line for each session mode, tool policy, effort, MCP selection and the context repos' flag
settings (R14, R33), exactly."""

import json
from pathlib import Path
from uuid import uuid4

import pytest

from shibui_runtime.factory import repos
from shibui_runtime.factory.worker.command import build_command
from shibui_runtime.factory.worker.command import expected_session_id
from shibui_runtime.factory.worker.command import flag_settings
from shibui_runtime.factory.worker.command import pick_servers
from shibui_runtime.factory.worker.command import select_mcp_servers
from shibui_runtime.factory.worker.repo import SetupError
from tests.factory_fakes import NO_HOOKS_SETTINGS
from tests.factory_fakes import RESULT_SCHEMA
from tests.factory_fakes import make_job

SCHEMA = json.dumps(RESULT_SCHEMA, separators=(',', ':'))
BASE = [
    'claude',
    '-p',
    '--output-format',
    'stream-json',
    '--verbose',
    '--include-partial-messages',
    '--json-schema',
    SCHEMA,
    '--permission-mode',
    'default',
    '--strict-mcp-config',
    '--settings',
    NO_HOOKS_SETTINGS,
]


def test_new_session() -> None:
    sid = uuid4()
    job = make_job(session={'mode': 'new', 'session_id': str(sid)})
    assert build_command(job, mcp_config=None) == [*BASE, '--session-id', str(sid)]
    assert expected_session_id(job) == sid


def test_resume_keeps_the_source_id() -> None:
    source = uuid4()
    job = make_job(session={'mode': 'resume', 'source_session_id': str(source)})
    assert build_command(job, mcp_config=None) == [*BASE, '--resume', str(source)]
    assert expected_session_id(job) == source


def test_fork_with_and_without_an_id() -> None:
    source, copy = uuid4(), uuid4()
    job = make_job(session={'mode': 'fork', 'source_session_id': str(source), 'session_id': str(copy)})
    assert build_command(job, mcp_config=None) == [
        *BASE,
        '--resume',
        str(source),
        '--fork-session',
        '--session-id',
        str(copy),
    ]
    assert expected_session_id(job) == copy
    job = make_job(session={'mode': 'fork', 'source_session_id': str(source)})
    assert build_command(job, mcp_config=None) == [*BASE, '--resume', str(source), '--fork-session']
    assert expected_session_id(job) is None  # R17: the init event's ID is the job's session


def test_tool_policy_limits_model_and_effort(tmp_path: Path) -> None:
    sid = uuid4()
    job = make_job(
        session={'mode': 'new', 'session_id': str(sid)},
        tools={
            'permission_mode': 'acceptEdits',
            'allowed_tools': ['Read', 'Bash(git log:*)'],
            'disallowed_tools': ['Edit', 'Bash(git push:*)'],
            'mcp_servers': ['example-mcp'],
        },
        limits={'timeout_s': 600, 'max_turns': 40, 'max_budget_usd': 2.5},
        model='haiku',
        effort='medium',
    )
    mcp = tmp_path / 'mcp-config.json'
    cmd = build_command(job, mcp_config=mcp)
    expected_base = list(BASE)
    expected_base[expected_base.index('default')] = 'acceptEdits'
    # D16: the image's CLAUDE_CODE_EFFORT_LEVEL outranks --effort, so the flag settings carry the job's level too
    effort_settings = {'disableAllHooks': True, 'env': {'CLAUDE_CODE_EFFORT_LEVEL': 'medium'}}
    expected_base[expected_base.index(NO_HOOKS_SETTINGS)] = json.dumps(effort_settings)
    assert cmd == [
        *expected_base,
        '--session-id',
        str(sid),
        '--allowedTools',
        'Read',
        'Bash(git log:*)',
        '--disallowedTools',
        'Edit',
        'Bash(git push:*)',
        '--max-turns',
        '40',
        '--max-budget-usd',
        '2.5',
        '--model',
        'haiku',
        '--effort',
        'medium',
        '--mcp-config',
        str(mcp),
    ]


@pytest.mark.parametrize(
    'overrides',
    [
        {},
        {'session': {'mode': 'resume', 'source_session_id': str(uuid4())}},
        {'session': {'mode': 'fork', 'source_session_id': str(uuid4())}},
        {'tools': {'allowed_tools': ['Read'], 'disallowed_tools': ['Write']}},
        {'model': 'haiku', 'effort': 'max'},
    ],
)
def test_the_prompt_is_never_an_argument(overrides: dict) -> None:
    job = make_job(prompt='SECRET PROMPT', **overrides)
    cmd = build_command(job, mcp_config=None)
    assert not any('SECRET PROMPT' in arg for arg in cmd)
    assert cmd[-1] != ''  # nothing left for a list option to swallow


def test_empty_lists_add_no_options() -> None:
    cmd = build_command(make_job(), mcp_config=None)
    for option in ('--allowedTools', '--disallowedTools', '--max-turns', '--max-budget-usd', '--model', '--effort'):
        assert option not in cmd
    assert json.loads(cmd[cmd.index('--settings') + 1]) == {'disableAllHooks': True}  # the image's effort holds
    assert '--mcp-config' not in cmd
    assert '--dangerously-skip-permissions' not in cmd


def test_context_repos_go_into_the_flag_settings() -> None:
    """A1, R14, R33, D30: two context repos, with and without effort."""
    sid = uuid4()
    dirs = [Path('/home/factory/work/shared-lib'), Path('/home/factory/work/runtime')]
    permissions = (
        '"permissions": {"additionalDirectories": ["/home/factory/work/shared-lib", '
        '"/home/factory/work/runtime"], "deny": ["Edit(//home/factory/work/shared-lib/**)", '
        '"Edit(//home/factory/work/runtime/**)"]}'
    )
    job = make_job(session={'mode': 'new', 'session_id': str(sid)})
    assert flag_settings(job, dirs) == '{"disableAllHooks": true, ' + permissions + '}'
    expected = [*BASE, '--session-id', str(sid)]
    expected[expected.index(NO_HOOKS_SETTINGS)] = flag_settings(job, dirs)
    assert build_command(job, mcp_config=None, context_dirs=dirs) == expected
    job = make_job(session={'mode': 'new', 'session_id': str(sid)}, effort='low')
    effort = '"env": {"CLAUDE_CODE_EFFORT_LEVEL": "low"}'
    assert flag_settings(job, dirs) == '{"disableAllHooks": true, ' + effort + ', ' + permissions + '}'
    assert '--add-dir' not in build_command(job, mcp_config=None, context_dirs=dirs)


def test_no_context_repos_leave_the_settings_as_they_were() -> None:
    """A1, R14, R33: no context repos, with and without effort."""
    assert flag_settings(make_job()) == NO_HOOKS_SETTINGS == '{"disableAllHooks": true}'
    effort = make_job(effort='medium')
    assert flag_settings(effort) == '{"disableAllHooks": true, "env": {"CLAUDE_CODE_EFFORT_LEVEL": "medium"}}'
    assert build_command(effort, mcp_config=None, context_dirs=()) == build_command(effort, mcp_config=None)


def test_mcp_selection_takes_only_the_named_servers(tmp_path: Path) -> None:
    catalog = tmp_path / 'mcp-servers.json'
    servers = {
        'example-mcp': {'type': 'http', 'url': 'https://mcp.example.com/mcp'},
        'context7': {'type': 'stdio', 'command': 'context7-mcp'},
    }
    catalog.write_text(json.dumps({'mcpServers': servers}))
    assert select_mcp_servers(('example-mcp',), catalog) == {'mcpServers': {'example-mcp': servers['example-mcp']}}
    with pytest.raises(SetupError, match='not in the catalog: postgres'):
        select_mcp_servers(('example-mcp', 'postgres'), catalog)
    missing = repos.missing_workspace_file(tmp_path / 'missing.json')
    assert missing is not None
    with pytest.raises(SetupError) as raised:  # worker D29: a missing catalog is the line that names it
        select_mcp_servers(('x',), tmp_path / 'missing.json')
    assert str(raised.value) == missing
    (tmp_path / 'broken.json').write_text('not JSON')
    with pytest.raises(SetupError, match='unreadable'):
        select_mcp_servers(('x',), tmp_path / 'broken.json')


def test_a_jobs_workspace_servers_are_its_entries_as_they_are() -> None:
    """A28, R43, R14, D31: each named server's entry, whole, in the names' order; a name the field lacks fails,
    named."""
    entries = {
        'docs-search': {'type': 'http', 'url': 'https://mcp.example.com/mcp', 'headers': {'A': 'Bearer ${DOCS_TOKEN}'}},
        'wiki': {'type': 'http', 'url': 'https://wiki.example.com/mcp', 'nested': {'list': [1, {'x': None}]}},
    }
    picked = pick_servers(('wiki', 'docs-search'), entries, "the job's workspace")
    assert picked == {'mcpServers': {'wiki': entries['wiki'], 'docs-search': entries['docs-search']}}
    assert list(picked['mcpServers']) == ['wiki', 'docs-search']
    with pytest.raises(SetupError) as raised:
        pick_servers(('wiki', 'postgres', 'other'), entries, "the job's workspace")
    assert str(raised.value) == "MCP servers not in the job's workspace: postgres, other"
