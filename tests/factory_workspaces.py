"""The workspaces' test helpers (orchestrator A24, clients A11): a valid `Workspace` spec, a `Workspace` manifest of a
name and a spec, and orchestrator R65's cases, each a change of the spec that breaks one item, with its one failure.
Also the fixture workspace, `tests/fixtures/factory/conf/workspaces/fixture.yaml`, read from its file: the `Workspace`
that has the tests' made-up repos alpha, beta, gamma and delta as its targets, as `Story` takes it (playbooks R19), as
an orchestrator holds it (orchestrator R70), as the record holds it (api R34) and as a job's spec carries its part
(worker R43)."""

from __future__ import annotations

import copy
from collections.abc import Callable
from collections.abc import Sequence
from pathlib import Path
from typing import Any
from typing import NamedTuple

import yaml

from shibui_runtime.factory import contracts as c
from shibui_runtime.factory import workspaces
from shibui_runtime.factory.playbooks import Workspace

Change = Callable[[dict[str, Any]], object]

# --- the fixture workspace ---

FIXTURE_CONF = Path(__file__).parent / 'fixtures' / 'factory' / 'conf'  # its Workspace file and `playbooks/sample`
FIXTURE_FILE = FIXTURE_CONF / 'workspaces' / 'fixture.yaml'
_FIXTURE = yaml.safe_load(FIXTURE_FILE.read_text())
FIXTURE_NAME: str = _FIXTURE['metadata']['name']
FIXTURE_SPEC: dict[str, Any] = _FIXTURE['spec']  # as the file gives it
_FIXTURE_SPEC = c.WorkspaceSpec.model_validate(FIXTURE_SPEC)
FIXTURE_VERSION = workspaces.version(_FIXTURE_SPEC)  # orchestrator R65's
FIXTURE_REPOS: tuple[str, ...] = tuple(FIXTURE_SPEC['repos'])  # alpha, beta, gamma, delta, in the file's order
FIXTURE_URLS: dict[str, str] = {name: repo['url'] for name, repo in FIXTURE_SPEC['repos'].items()}
FIXTURE_RULES: str = FIXTURE_SPEC['rules']  # with a trailing blank line, the worker's to strip (worker R31)


def fixture_spec(change: Change | None = None) -> c.WorkspaceSpec:
    """The fixture's spec, with `change` applied to a copy of it."""
    data = copy.deepcopy(FIXTURE_SPEC)
    if change is not None:
        change(data)
    return c.WorkspaceSpec.model_validate(data)


def fixture_workspace() -> tuple[str, c.WorkspaceSpec]:
    """The fixture's name and spec, as `Story` takes them (playbooks R19)."""
    return FIXTURE_NAME, fixture_spec()


def fixture_held() -> dict[str, Workspace]:
    """The fixture as an orchestrator holds it (orchestrator R64, R70), under its name."""
    return {FIXTURE_NAME: Workspace(FIXTURE_NAME, FIXTURE_VERSION, _FIXTURE_SPEC)}


def fixture_job_workspace(repo: str, servers: Sequence[str] = ()) -> dict[str, Any]:
    """A job's part of the fixture for its target `repo` (contracts R25), as the render writes it (playbooks D65): the
    repo's URL, its context repos in order with their URLs, the catalog's entry of each of `servers` the catalog has
    (one it lacks fails the worker's setup, worker R14) and the rules."""
    catalog = FIXTURE_SPEC['mcpServers']
    target = FIXTURE_SPEC['repos'][repo]
    return {
        'name': FIXTURE_NAME,
        'version': FIXTURE_VERSION,
        'url': target['url'],
        'context': [{'name': name, 'url': FIXTURE_URLS[name]} for name in target.get('context', [])],
        'mcp_servers': {server: catalog[server] for server in servers if server in catalog},
        'rules': FIXTURE_RULES,
    }


# made-up repos: two targets, one with two context repos (a target and a context repo), one with a server; a catalog
# entry with a nested header and a list; rules of a bullet and its continuation
SPEC: dict[str, Any] = {
    'repos': {
        'web-app': {'url': 'https://github.com/example-org/web-app.git', 'context': ['shared-lib', 'style-guide']},
        'shared-lib': {'url': 'https://gitlab.com/example-org/shared-lib.git', 'mcpServers': ['docs-search']},
    },
    'contextRepos': {'style-guide': {'url': 'https://github.com/example-org/style-guide.git'}},
    'mcpServers': {
        'docs-search': {
            'type': 'http',
            'url': 'https://mcp.example.com/mcp',
            'headers': {'Authorization': 'Bearer ${DOCS_SEARCH_TOKEN}'},
            'args': ['-y', 'docs'],
        }
    },
    'rules': "- **Run the repo's checks before you push.** Its CLAUDE.md names them;\n  fix what fails.\n",
}

NUL = chr(0)
SURROGATE = chr(0xD800)  # a lone surrogate, a high one
LOW_SURROGATE = chr(0xDFFF)  # a lone low surrogate, the last of R65's range
PASSWORD = 's3cret-password'  # noqa: S105 (a fake, which no failure may show)
PATTERN = c.NAME_PATTERN.pattern
FORGES = '(github.com, gitlab.com)'


def spec(change: Change | None = None) -> dict[str, Any]:
    """A copy of SPEC with `change` applied to it."""
    data = copy.deepcopy(SPEC)
    if change is not None:
        change(data)
    return data


def workspace_spec(change: Change | None = None) -> c.WorkspaceSpec:
    return c.WorkspaceSpec.model_validate(spec(change))


def manifest(name: Any, data: dict[str, Any]) -> dict[str, Any]:
    """A `Workspace` manifest (operator R37, clients R2) of `name` and the spec `data`."""
    return {
        'apiVersion': 'shibui-runtime.crichter.io/v1alpha1',
        'kind': 'Workspace',
        'metadata': {'name': name},
        'spec': data,
    }


class Case(NamedTuple):
    """A spec broken one way: the workspace's name, the change of SPEC, and the one failure R65 gives."""

    id: str
    name: str
    change: Change | None
    failure: str


def _url(section: str, repo: str, url: str) -> Change:
    return lambda s: s[section][repo].update(url=url)


def _rename(section: str, old: str, new: str) -> Change:
    return lambda s: s[section].update({new: s[section].pop(old)})


def _rules(text: Callable[[str], str]) -> Change:
    return lambda s: s.update(rules=text(s['rules']))


def _style_guide_as(new: str) -> Change:
    """The context repo `style-guide` renamed, and web-app's context entry with it."""

    def change(s: dict[str, Any]) -> None:
        _rename('contextRepos', 'style-guide', new)(s)
        s['repos']['web-app']['context'] = ['shared-lib', new]

    return change


def _url_cases() -> list[Case]:
    """R65's item 5, for a target and for a context repo."""
    cases = []
    for kind, section, repo, host in (
        ('repo', 'repos', 'web-app', 'github.com'),
        ('context repo', 'contextRepos', 'style-guide', 'github.com'),
    ):
        path = f'example-org/{repo}.git'
        start = f"{kind} '{repo}': its url "
        for id_, url, failure in (
            ('http', f'http://{host}/{path}', "has the scheme 'http', not https"),
            (
                'unknown-host',
                f'https://bitbucket.org/{path}',
                f"is on 'bitbucket.org', which is no forge the factory knows {FORGES}",
            ),
            ('user-name', f'https://x-access-token@{host}/{path}', 'holds a user name or a password'),
            ('password', f'https://x-access-token:{PASSWORD}@{host}/{path}', 'holds a user name or a password'),
            ('password-alone', f'https://:{PASSWORD}@{host}/{path}', 'holds a user name or a password'),
            ('empty-user-information', f'https://@{host}/{path}', 'holds a user name or a password'),
            ('no-url', f'https://[{host}/{path}', 'does not parse as a URL'),
        ):
            cases.append(Case(f'{kind.replace(" ", "-")}-{id_}', 'example', _url(section, repo, url), start + failure))
    return cases


ITEM_2 = ' holds a NUL or a lone surrogate'
ENTRY = "spec['mcpServers']['docs-search']"

# R65's items 1 to 8, each broken alone (item 9 needs the other workspaces' targets: tests/test_factory_workspaces.py)
CASES: list[Case] = [
    # 1. the name
    *(
        Case(
            id_,
            name,
            None,
            f'the name {name!r} is not a workspace name the factory takes ({PATTERN}, at most 63 characters)',
        )
        for id_, name in (
            ('name-not-the-pattern', 'Example_1'),
            ('name-with-a-line-break', 'example\n'),
            ('name-of-64', 'a' * 64),
        )
    ),
    # 2. a NUL or a lone surrogate, in a key and in a text, at any depth
    Case('nul-in-a-text', 'example', _rules(lambda t: t + f'- a rule{NUL}\n'), "spec['rules']" + ITEM_2),
    Case(
        'surrogate-in-a-text',
        'example',
        _url('repos', 'web-app', f'https://github.com/example-org/web-app{SURROGATE}.git'),
        "spec['repos']['web-app']['url']" + ITEM_2,
    ),
    Case(
        'nul-in-a-key',
        'example',
        lambda s: s['mcpServers']['docs-search']['headers'].update({f'X-Token{NUL}': 'v'}),
        f"the key {f'X-Token{NUL}'!r} in {ENTRY}['headers']" + ITEM_2,
    ),
    Case(
        'surrogate-in-a-key',
        'example',
        lambda s: s['mcpServers'].update({f'docs{SURROGATE}': {'type': 'http'}}),
        f"the key {f'docs{SURROGATE}'!r} in spec['mcpServers']" + ITEM_2,
    ),
    Case(
        'nul-in-an-entrys-nested-value',
        'example',
        lambda s: s['mcpServers']['docs-search']['headers'].update(Authorization=f'Bearer {NUL}'),
        f"{ENTRY}['headers']['Authorization']" + ITEM_2,
    ),
    Case(
        'surrogate-in-an-entrys-list',
        'example',
        lambda s: s['mcpServers']['docs-search']['args'].append(SURROGATE),
        f"{ENTRY}['args'][2]" + ITEM_2,
    ),
    Case(
        'low-surrogate-in-a-text',
        'example',
        lambda s: s['mcpServers']['docs-search'].update(url=f'https://mcp.example.com/mcp{LOW_SURROGATE}'),
        f"{ENTRY}['url']" + ITEM_2,
    ),
    # 3. no repo
    Case(
        'no-repo',
        'example',
        lambda s: s.update(repos={}),
        '`repos` has no repo: a workspace has at least one target',
    ),
    # 4. the names, and none in both
    Case(
        'target-name-not-the-pattern',
        'example',
        _rename('repos', 'web-app', 'Web_App'),
        f"repo 'Web_App' is not a repo name the contracts take ({PATTERN})",
    ),
    Case(
        'context-repo-name-not-the-pattern',
        'example',
        _style_guide_as('Style.Guide'),
        f"context repo 'Style.Guide' is not a repo name the contracts take ({PATTERN})",
    ),
    Case(
        'name-in-both',
        'example',
        lambda s: s['contextRepos'].update({'shared-lib': {'url': 'https://gitlab.com/example-org/shared-lib.git'}}),
        "repo 'shared-lib' is in `contextRepos` too: a repo is a target or a context repo, not both",
    ),
    # 5. each URL
    *_url_cases(),
    # 6. each context entry
    Case(
        'context-names-no-repo',
        'example',
        lambda s: s['repos']['web-app']['context'].append('nowhere'),
        "repo 'web-app' names the context repo 'nowhere', which is no repo of `repos` or `contextRepos`",
    ),
    Case(
        'context-names-its-own',
        'example',
        lambda s: s['repos']['web-app']['context'].append('web-app'),
        "repo 'web-app' names itself as a context repo",
    ),
    # 7. each server
    Case(
        'server-not-in-the-catalog',
        'example',
        lambda s: s['repos']['shared-lib']['mcpServers'].append('wiki'),
        "repo 'shared-lib' names the MCP server 'wiki', which is not in `mcpServers`",
    ),
    Case(
        'no-catalog',
        'example',
        lambda s: s.pop('mcpServers'),
        "repo 'shared-lib' names the MCP server 'docs-search', which is not in `mcpServers`",
    ),
    # 8. the rules
    Case(
        'rules-with-a-heading',
        'example',
        _rules(lambda t: '# Rules\n' + t),
        '`rules`: line 1 is a heading: the rules are a bullet list without one',
    ),
    Case(
        'rules-first-not-a-bullet',
        'example',
        _rules(lambda t: '\n  a continuation first\n' + t),
        '`rules`: line 2, the first, is not a bullet (`- `)',
    ),
    Case(
        'rules-with-a-plain-line',
        'example',
        _rules(lambda t: t + 'Plain text.\n'),
        '`rules`: line 3 is neither a bullet (`- `) nor a continuation (white space first)',
    ),
]
