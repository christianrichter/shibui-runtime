"""clients A9: `srt conf check` (R2, R4, R13) on the fixture workspace tests/fixtures/factory/conf/, and with `--values`
on examples/values.yaml with examples/ (k8s D35), and on copies of either changed one way each, through `cli.run`
without the API's token; A11: `<dir>/workspaces/`'s `Workspace` files (R2, D23; orchestrator R65), examples/ among
them."""

from __future__ import annotations

import errno
import io
import os
import shutil
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
import yaml

from shibui_runtime.factory import repos
from shibui_runtime.factory.client import cli
from shibui_runtime.factory.client.checkout import CHECKOUT
from tests.factory_workspaces import CASES
from tests.factory_workspaces import Case
from tests.factory_workspaces import manifest
from tests.factory_workspaces import spec

ROOT = Path(__file__).resolve().parents[1]
FIXTURE = ROOT / 'tests' / 'fixtures' / 'factory' / 'conf'
EXAMPLES = ROOT / 'examples'
EXAMPLE_VALUES = EXAMPLES / 'values.yaml'


async def conf_check(tmp_path: Path, *argv: str) -> tuple[int, str, str]:
    """`srt conf check` as it runs, with no token in the environment and a checkout without docker/.env (R13)."""
    out, err = io.StringIO(), io.StringIO()
    checkout = tmp_path / 'checkout'
    checkout.mkdir(exist_ok=True)
    code = await cli.run(['conf', 'check', *argv], out=out, err=err, env={}, checkout=checkout)
    return code, out.getvalue(), err.getvalue()


def copy(tmp_path: Path) -> Path:
    """The fixture workspace's three files and playbooks, without its `workspaces/`."""
    conf = tmp_path / 'conf'
    shutil.copytree(FIXTURE, conf, ignore=shutil.ignore_patterns('workspaces'))
    return conf


def edit(path: Path, old: str, new: str) -> None:
    text = path.read_text()
    assert old in text
    path.write_text(text.replace(old, new, 1))


async def test_the_fixture_workspace_passes_without_a_token(tmp_path: Path) -> None:
    """R2, R4, R13: the fixture workspace, with neither FACTORY_API_TOKEN nor docker/.env."""
    assert await conf_check(tmp_path, str(FIXTURE)) == (0, f'{FIXTURE}: every check passed\n', '')


def unknown_context(conf: Path) -> str:
    edit(conf / 'repos.toml', 'context = ["alpha"]', 'context = ["other"]')
    return "repos.toml: repo 'beta' names the context repo 'other', which is no repo of the file"


def own_context(conf: Path) -> str:
    edit(conf / 'repos.toml', 'context = ["alpha"]', 'context = ["beta"]')
    return "repos.toml: repo 'beta' names itself as a context repo"


def bad_name(conf: Path) -> str:
    edit(conf / 'repos.toml', '[repos.delta]', '[repos.Delta_X]')
    return "repos.toml: repo 'Delta_X' is not a repo name the contracts take (^[a-z0-9][a-z0-9-]*$)"


def unknown_host(conf: Path) -> str:
    edit(conf / 'repos.toml', 'https://gitlab.com/example/alpha', 'https://bitbucket.org/example/alpha')
    return (
        "repos.toml: repo 'alpha' is on 'bitbucket.org', which is no forge the factory knows (github.com, gitlab.com)"
    )


def server_not_in_catalog(conf: Path) -> str:
    edit(conf / 'repos.toml', 'mcp_servers = ["example"]', 'mcp_servers = ["example", "wiki"]')
    return "repos.toml: repo 'beta' names MCP servers that mcp-servers.json does not have: wiki"


def missing_catalog(conf: Path) -> str:
    (conf / 'mcp-servers.json').unlink()
    return 'mcp-servers.json: missing, while repos.toml names MCP servers (beta: example; gamma: example)'


def catalog_without_servers(conf: Path) -> str:
    (conf / 'mcp-servers.json').write_text('{"servers": {}}')
    return 'mcp-servers.json: no object `mcpServers`'


def catalog_servers_not_an_object(conf: Path) -> str:
    (conf / 'mcp-servers.json').write_text('{"mcpServers": []}')
    return 'mcp-servers.json: no object `mcpServers`'


def catalog_not_an_object(conf: Path) -> str:
    (conf / 'mcp-servers.json').write_text('[]')
    return 'mcp-servers.json: no object `mcpServers`'


def missing_rules(conf: Path) -> str:
    (conf / 'workspace.md').unlink()
    return 'workspace.md: missing'


def empty_rules(conf: Path) -> str:
    (conf / 'workspace.md').write_text('\n   \n')
    return "workspace.md: empty: the workspace's rules are a bullet list"


def continuation_first(conf: Path) -> str:
    path = conf / 'workspace.md'
    path.write_text('\n  a continuation first\n' + path.read_text())
    return 'workspace.md: line 2, the first, is not a bullet (`- `)'


def heading(conf: Path) -> str:
    path = conf / 'workspace.md'
    path.write_text('# Rules\n' + path.read_text())
    return 'workspace.md: line 1 is a heading: the rules are a bullet list without one'


def plain_line(conf: Path) -> str:
    path = conf / 'workspace.md'
    text = path.read_text()
    path.write_text(text + 'Plain text.\n')
    return f'workspace.md: line {len(text.splitlines()) + 1} is neither a bullet (`- `) nor a continuation (white space first)'


def unknown_field(conf: Path) -> str:
    edit(conf / 'playbooks' / 'sample' / 'note.md', 'phase: note\n', 'phase: note\ncolour: blue\n')
    return 'playbooks/sample/note.md: front matter: colour: not a field it takes'


BROKEN: list[Callable[[Path], str]] = [
    unknown_context,
    own_context,
    bad_name,
    unknown_host,
    server_not_in_catalog,
    missing_catalog,
    catalog_without_servers,
    catalog_servers_not_an_object,
    catalog_not_an_object,
    missing_rules,
    empty_rules,
    continuation_first,
    heading,
    plain_line,
    unknown_field,
]


@pytest.mark.parametrize('broken', BROKEN, ids=[b.__name__ for b in BROKEN])
async def test_each_broken_file_is_named_with_its_check(tmp_path: Path, broken: Callable[[Path], str]) -> None:
    """R2, R4, playbooks R5: a copy of the fixture workspace broken one way."""
    conf = copy(tmp_path)
    line = broken(conf)
    assert await conf_check(tmp_path, str(conf)) == (11, line + '\n', '')


@pytest.mark.parametrize('broken', [unknown_context, own_context], ids=['unknown', 'own'])
async def test_the_context_checks_are_load_repos_own(tmp_path: Path, broken: Callable[[Path], str]) -> None:
    """R2: a context entry `repos.load_repos` refuses is reported in its words (conf_check's copy of its checks)."""
    conf = copy(tmp_path)
    broken(conf)
    with pytest.raises(ValueError, match='context repo') as refused:
        repos.load_repos((conf / 'repos.toml').read_text())
    assert await conf_check(tmp_path, str(conf)) == (11, f'{refused.value}\n', '')


async def test_every_failure_is_reported_and_a_check_skips_when_its_input_failed(tmp_path: Path) -> None:
    """R2: a repos.toml that doesn't parse and a heading in workspace.md."""
    conf = copy(tmp_path)
    (conf / 'repos.toml').write_text('[repos.alpha\n')
    heading(conf)
    code, out, err = await conf_check(tmp_path, str(conf))
    lines = out.splitlines()
    assert (code, err, len(lines)) == (11, '', 2)
    assert lines[0].startswith('repos.toml: not valid TOML: ')
    assert lines[1] == 'workspace.md: line 1 is a heading: the rules are a bullet list without one'


async def test_a_dir_that_is_not_a_directory_is_a_usage_error(tmp_path: Path) -> None:
    """R2, R4: a `<dir>` that isn't a directory."""
    missing = tmp_path / 'missing'
    assert await conf_check(tmp_path, str(missing)) == (2, '', f'srt: {missing} is not a directory\n')
    a_file = tmp_path / 'file'
    a_file.write_text('')
    assert await conf_check(tmp_path, str(a_file)) == (2, '', f'srt: {a_file} is not a directory\n')


async def test_playbooks_is_no_option(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """R2, R4: `--playbooks`, an option of `srt conf check` until the image's playbooks went, is argparse's usage
    error, which argparse prints on stderr."""
    argv = [str(FIXTURE), '--playbooks', str(CHECKOUT / 'playbooks')]
    assert await conf_check(tmp_path, *argv) == (2, '', '')
    assert f'unrecognized arguments: --playbooks {CHECKOUT / "playbooks"}' in capsys.readouterr().err


async def test_a_workspace_playbook_named_question_passes(tmp_path: Path) -> None:
    """R2: each workspace playbook is loaded alone, compared with no other, so a folder named `question` passes."""
    conf = copy(tmp_path)
    (conf / 'playbooks' / 'sample').rename(conf / 'playbooks' / 'question')
    assert await conf_check(tmp_path, str(conf)) == (0, f'{conf}: every check passed\n', '')


async def test_an_unreadable_file_of_a_playbook_is_a_failure_line(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """R2, R4, playbooks R1, R5: a workspace playbook's regular file whose bytes can't be read, a stray one as a
    template's, is its folder's one failure, named under `<dir>`, and the other checks still run; not a traceback."""
    real = Path.read_bytes

    def read_bytes(self: Path) -> bytes:
        if self.name == 'notes.txt':
            raise PermissionError(errno.EACCES, os.strerror(errno.EACCES), str(self))
        return real(self)

    conf = copy(tmp_path)
    (conf / 'playbooks' / 'sample' / 'notes.txt').write_text('x')
    monkeypatch.setattr(Path, 'read_bytes', read_bytes)
    line = f'playbooks/sample/notes.txt: unreadable: {os.strerror(errno.EACCES)}\n'
    assert await conf_check(tmp_path, str(conf)) == (11, line, '')


# --- `--values`: a values file for the chart, its playbooks' folders in <dir>/playbooks/ (k8s D35) ---


async def test_the_example_values_pass_without_a_token(tmp_path: Path) -> None:
    """R2, R4, R13: examples/values.yaml with examples/, with neither FACTORY_API_TOKEN nor docker/.env."""
    found = await conf_check(tmp_path, '--values', str(EXAMPLE_VALUES), str(EXAMPLES))
    assert found == (0, f'{EXAMPLES}: every check passed\n', '')


def example_copy(tmp_path: Path) -> tuple[Path, Path]:
    """A copy of examples/values.yaml and examples/playbooks/ under one directory: the values file and the directory."""
    conf = tmp_path / 'example'
    shutil.copytree(EXAMPLES / 'playbooks', conf / 'playbooks')
    shutil.copy(EXAMPLE_VALUES, conf / 'values.yaml')
    return conf / 'values.yaml', conf


Change = Callable[[dict[str, Any]], Any]


def changed(values: Path, change: Change) -> None:
    """The values file with `change` applied to its data (its comments dropped)."""
    data = yaml.safe_load(values.read_text())
    change(data)
    values.write_text(yaml.safe_dump(data, sort_keys=False))


def workspace(change: Change) -> Change:
    return lambda data: change(data['workspace'])


def rules(text: Callable[[str], str]) -> Change:
    return workspace(lambda w: w.update(rules=text(w['rules'])))


RULES = yaml.safe_load(EXAMPLE_VALUES.read_text())['workspace']['rules']
NAMES = 'is not a repo name the contracts take (^[a-z0-9][a-z0-9-]*$)'
FORGES = "is on 'bitbucket.org', which is no forge the factory knows (github.com, gitlab.com)"
BROKEN_VALUES: list[tuple[str, Change, str]] = [
    ('no-workspace', lambda data: data.pop('workspace'), 'workspace: not a mapping'),
    ('workspace-a-list', lambda data: data.update(workspace=[]), 'workspace: not a mapping'),
    ('no-repos', workspace(lambda w: w.pop('repos')), 'workspace.repos: not a mapping of at least one repo'),
    ('empty-repos', workspace(lambda w: w.update(repos={})), 'workspace.repos: not a mapping of at least one repo'),
    ('no-url', workspace(lambda w: w['repos']['web-app'].pop('url')), "workspace.repos: repo 'web-app' has no `url`"),
    (
        'unknown-context',
        workspace(lambda w: w['repos']['web-app'].update(context=['other'])),
        "workspace.repos: repo 'web-app' names the context repo 'other', which is no repo of the file",
    ),
    (
        'own-context',
        workspace(lambda w: w['repos']['web-app'].update(context=['web-app'])),
        "workspace.repos: repo 'web-app' names itself as a context repo",
    ),
    (
        'bad-name',
        workspace(lambda w: w['repos'].update(Web_App=w['repos'].pop('web-app'))),
        f"workspace.repos: repo 'Web_App' {NAMES}",
    ),
    (
        'unknown-host',
        workspace(lambda w: w['repos']['shared-lib'].update(url='https://bitbucket.org/example-org/shared-lib.git')),
        f"workspace.repos: repo 'shared-lib' {FORGES}",
    ),
    (
        'server-not-in-catalog',
        workspace(lambda w: w['repos']['shared-lib']['mcp_servers'].append('wiki')),
        "workspace.repos: repo 'shared-lib' names MCP servers that workspace.mcpServers does not have: wiki",
    ),
    (
        'no-catalog',
        workspace(lambda w: w.pop('mcpServers')),
        "workspace.repos: repo 'shared-lib' names MCP servers that workspace.mcpServers does not have: docs-search",
    ),
    ('catalog-a-list', workspace(lambda w: w.update(mcpServers=[])), 'workspace.mcpServers: not a mapping'),
    ('empty-rules', rules(lambda _: ''), "workspace.rules: empty: the workspace's rules are a bullet list"),
    (
        'heading',
        rules(lambda text: '# Rules\n' + text),
        'workspace.rules: line 1 is a heading: the rules are a bullet list without one',
    ),
    (
        'continuation-first',
        rules(lambda text: '\n  a continuation first\n' + text),
        'workspace.rules: line 2, the first, is not a bullet (`- `)',
    ),
    (
        'plain-line',
        rules(lambda text: text + 'Plain text.\n'),
        f'workspace.rules: line {len(RULES.splitlines()) + 1} is neither a bullet (`- `) nor a continuation (white '
        'space first)',
    ),
    ('rules-a-list', workspace(lambda w: w.update(rules=['- a rule'])), 'workspace.rules: not a text'),
]


@pytest.mark.parametrize(('change', 'line'), [case[1:] for case in BROKEN_VALUES], ids=[c[0] for c in BROKEN_VALUES])
async def test_each_broken_value_is_named_with_its_check(tmp_path: Path, change: Change, line: str) -> None:
    """R2, R4: a copy of examples/values.yaml broken one way, each failure under the value's path."""
    values, conf = example_copy(tmp_path)
    changed(values, change)
    assert await conf_check(tmp_path, '--values', str(values), str(conf)) == (11, line + '\n', '')


async def test_a_broken_playbook_and_a_values_file_that_is_no_yaml(tmp_path: Path) -> None:
    """R2, R4, playbooks R5: a playbook of <dir>/playbooks/ checked as in a workspace's directory, though the values
    name none; a values file that doesn't parse, under its path."""
    values, conf = example_copy(tmp_path)
    edit(conf / 'playbooks' / 'summarize' / 'summary.md', 'phase: summary\n', 'phase: summary\ncolour: blue\n')
    line = 'playbooks/summarize/summary.md: front matter: colour: not a field it takes'
    assert await conf_check(tmp_path, '--values', str(values), str(conf)) == (11, line + '\n', '')
    values.write_text('workspace: [\n')
    code, out, err = await conf_check(tmp_path, '--values', str(values), str(conf))
    assert (code, err, len(out.splitlines())) == (11, '', 1)
    assert out.startswith(f'{values}: not valid YAML: ')


@pytest.mark.parametrize(
    'playbooks', [['other'], [], 'summarize'], ids=['names-no-folder', 'misses-the-folder', 'not-a-list']
)
async def test_workspace_playbooks_is_not_read(tmp_path: Path, playbooks: Any) -> None:
    """A9: R2, k8s D49: a values file's `workspace.playbooks`, which the chart doesn't read, isn't read: one that names
    no folder of <dir>/playbooks/, one that misses its folder, and one that isn't a list all pass."""
    values, conf = example_copy(tmp_path)
    changed(values, workspace(lambda w: w.update(playbooks=playbooks)))
    assert await conf_check(tmp_path, '--values', str(values), str(conf)) == (0, f'{conf}: every check passed\n', '')


async def both_pass(tmp_path: Path, change: Callable[[Path], None]) -> None:
    """`srt conf check` passes a copy of the fixture workspace and, with `--values`, a copy of examples/, each with
    `change` applied to its directory."""
    conf = copy(tmp_path)
    values, example = example_copy(tmp_path)
    for argv, folder in (([str(conf)], conf), (['--values', str(values), str(example)], example)):
        change(folder)
        assert await conf_check(tmp_path, *argv) == (0, f'{folder}: every check passed\n', ''), argv[0]


async def test_a_workspace_without_playbooks_passes(tmp_path: Path) -> None:
    """R2, playbooks R1: `<dir>/playbooks/` is optional, with and without `--values`."""
    await both_pass(tmp_path, lambda folder: shutil.rmtree(folder / 'playbooks'))


def unplayable(folder: Path) -> None:
    """A folder of `playbooks/` named with a dot and one with an underscore, neither a playbook."""
    for name in ('.git', '_draft'):
        (folder / 'playbooks' / name).mkdir()
        (folder / 'playbooks' / name / 'notes.txt').write_text('not a playbook\n')


async def test_a_folder_named_with_a_dot_or_an_underscore_is_not_checked(tmp_path: Path) -> None:
    """R2, playbooks R1: a folder of `<dir>/playbooks/` whose name starts with a dot or an underscore, with and without
    `--values`."""
    await both_pass(tmp_path, unplayable)


async def test_absent_rules_pass(tmp_path: Path) -> None:
    """R2, k8s D35: without `workspace.rules` the chart renders an empty workspace.md, which the worker takes."""
    values, conf = example_copy(tmp_path)
    changed(values, workspace(lambda w: w.pop('rules')))
    assert await conf_check(tmp_path, '--values', str(values), str(conf)) == (0, f'{conf}: every check passed\n', '')


async def test_a_values_file_that_is_not_a_file_is_a_usage_error(tmp_path: Path) -> None:
    """R2, R4: a `--values` that is missing or isn't a file."""
    for path in (tmp_path / 'missing.yaml', tmp_path):
        found = await conf_check(tmp_path, '--values', str(path), str(EXAMPLES))
        assert found == (2, '', f'srt: --values {path} is not a file\n')


# --- A11: `<dir>/workspaces/`, a deployment's `Workspace` files (R2, D23; orchestrator R65) ---

EXAMPLE_WORKSPACE = EXAMPLES / 'workspaces' / 'example.yaml'


def workspaces_dir(tmp_path: Path, files: dict[str, Any]) -> Path:
    """A `<dir>` without the three files whose `workspaces/` holds `files`, each a file name with its text, or with the
    data YAML writes for it."""
    conf = tmp_path / 'deployment'
    (conf / 'workspaces').mkdir(parents=True)
    for name, content in files.items():
        (conf / 'workspaces' / name).write_text(content if isinstance(content, str) else yaml.safe_dump(content))
    return conf


async def test_a_dir_with_workspaces_and_without_the_three_files_passes(tmp_path: Path) -> None:
    """A11, R2, D23: without `--values`, repos.toml, mcp-servers.json and workspace.md are neither asked for nor read;
    the playbooks are checked as before."""
    conf = workspaces_dir(tmp_path, {'example.yaml': manifest('example', spec())})
    shutil.copytree(FIXTURE / 'playbooks', conf / 'playbooks')
    assert await conf_check(tmp_path, str(conf)) == (0, f'{conf}: every check passed\n', '')
    (conf / 'repos.toml').write_text('[repos.alpha\n')  # not read
    (conf / 'workspace.md').write_text('# a heading\n')
    assert await conf_check(tmp_path, str(conf)) == (0, f'{conf}: every check passed\n', '')


def changed_manifest(change: Callable[[dict[str, Any]], object]) -> str:
    data = manifest('example', spec())
    change(data)
    return yaml.safe_dump(data)


NOT_MANIFESTS: list[tuple[str, str, str]] = [
    (
        'two-documents',
        changed_manifest(lambda _: None) + '---\n' + changed_manifest(lambda _: None),
        'not one YAML document: it holds 2',
    ),
    ('no-document', '', 'not one YAML document: it holds 0'),
    ('a-list', '- a\n- b\n', 'not a mapping'),
    ('a-text', 'a workspace\n', 'not a mapping'),
    (
        'another-api-version',
        changed_manifest(lambda m: m.update(apiVersion='v1')),
        '`apiVersion` is not shibui-runtime.crichter.io/v1alpha1',
    ),
    ('another-kind', changed_manifest(lambda m: m.update(kind='Playbook')), '`kind` is not Workspace'),
    ('no-metadata', changed_manifest(lambda m: m.pop('metadata')), '`metadata.name` is not a text'),
    ('no-name', changed_manifest(lambda m: m['metadata'].pop('name')), '`metadata.name` is not a text'),
    ('a-number-as-name', changed_manifest(lambda m: m['metadata'].update(name=12)), '`metadata.name` is not a text'),
    (
        'no-spec',
        changed_manifest(lambda m: m.pop('spec')),
        '`spec` is not a WorkspaceSpec: (spec): Input should be a valid dictionary or instance of WorkspaceSpec',
    ),
    (
        'a-repo-without-url',
        changed_manifest(lambda m: m['spec']['repos']['web-app'].pop('url')),
        '`spec` is not a WorkspaceSpec: repos.web-app.url: Field required',
    ),
    (
        'two-wrong-types',
        changed_manifest(lambda m: m['spec'].update(repos=[], rules=3)),
        '`spec` is not a WorkspaceSpec: repos: Input should be a valid dictionary; rules: Input should be a valid string',
    ),
]


@pytest.mark.parametrize(('text', 'line'), [case[1:] for case in NOT_MANIFESTS], ids=[c[0] for c in NOT_MANIFESTS])
async def test_a_file_that_is_no_workspace_manifest_is_one_failure(tmp_path: Path, text: str, line: str) -> None:
    """A11, R2, R4: a file that isn't one YAML document holding a `Workspace` manifest, one failure on one line."""
    conf = workspaces_dir(tmp_path, {'example.yaml': text})
    assert await conf_check(tmp_path, str(conf)) == (11, f'workspaces/example.yaml: {line}\n', '')


async def test_a_file_that_is_no_yaml_and_a_directory_named_yaml_are_one_failure_each(tmp_path: Path) -> None:
    """A11, R2: YAML's message with its marks on one line, and a directory named like a manifest unreadable."""
    conf = workspaces_dir(tmp_path, {'broken.yaml': 'spec: [\n'})
    (conf / 'workspaces' / 'folder.yaml').mkdir()
    code, out, err = await conf_check(tmp_path, str(conf))
    lines = out.splitlines()
    assert (code, err, len(lines)) == (11, '', 2)
    assert lines[0].startswith('workspaces/broken.yaml: not valid YAML: ')
    assert lines[1].startswith('workspaces/folder.yaml: unreadable: ')


@pytest.mark.parametrize('case', CASES, ids=[case.id for case in CASES])
async def test_each_check_of_r65_through_a_manifest(tmp_path: Path, case: Case) -> None:
    """A11, orchestrator R65's items 1 to 8 through a `Workspace` file, each broken alone, its line under its file."""
    conf = workspaces_dir(tmp_path, {'example.yaml': manifest(case.name, spec(case.change))})
    assert await conf_check(tmp_path, str(conf)) == (11, f'workspaces/example.yaml: {case.failure}\n', '')


def broken_several_ways(s: dict[str, Any]) -> None:
    s['repos']['web-app']['url'] = 'http://github.com/example-org/web-app.git'
    s['repos']['web-app']['context'].append('nowhere')
    s['rules'] = '# Rules\n' + s['rules']


async def test_every_failure_of_a_manifest_is_printed(tmp_path: Path) -> None:
    """A11, R2: every failure R65 gives, in its order, one line each."""
    conf = workspaces_dir(tmp_path, {'example.yaml': manifest('Example', spec(broken_several_ways))})
    pattern = '^[a-z0-9][a-z0-9-]*$'
    assert await conf_check(tmp_path, str(conf)) == (
        11,
        f"workspaces/example.yaml: the name 'Example' is not a workspace name the factory takes ({pattern}, at most 63 "
        'characters)\n'
        "workspaces/example.yaml: repo 'web-app': its url has the scheme 'http', not https\n"
        "workspaces/example.yaml: repo 'web-app' names the context repo 'nowhere', which is no repo of `repos` or "
        '`contextRepos`\n'
        'workspaces/example.yaml: `rules`: line 1 is a heading: the rules are a bullet list without one\n',
        '',
    )


async def test_a_target_in_two_files_fails_in_the_later_one(tmp_path: Path) -> None:
    """A11, R2, D23, orchestrator R65's item 9: in the order of the files' names, a file's targets against those of
    every manifest before it, one that failed R65 too, naming that file's workspace; a file that is no manifest has
    none; a target of the file's own workspace's name, in another file, is no other workspace's."""
    url = 'https://github.com/example-org/{}.git'
    conf = workspaces_dir(
        tmp_path,
        {
            'd.yaml': manifest('fourth', {'repos': {'other': {'url': url.format('other')}}}),
            'c.yaml': changed_manifest(lambda m: m.update(kind='Playbook')),
            'b.yaml': manifest('second', {'repos': {'web-app': {'url': url.format('web-app')}}}),
            'a.yaml': manifest('first', spec(lambda s: s.update(rules='# Rules\n'))),
            'e.yaml': manifest('fourth', {'repos': {'other': {'url': url.format('other')}}}),
        },
    )
    assert await conf_check(tmp_path, str(conf)) == (
        11,
        'workspaces/a.yaml: `rules`: line 1 is a heading: the rules are a bullet list without one\n'
        "workspaces/b.yaml: repo 'web-app' is a target of the workspace 'first'\n"
        'workspaces/c.yaml: `kind` is not Workspace\n',
        '',
    )


async def test_other_files_of_workspaces_are_ignored_and_an_empty_one_passes(tmp_path: Path) -> None:
    """A11, R2: an empty `workspaces/` passes; a file whose name doesn't end in `.yaml` isn't read."""
    conf = workspaces_dir(tmp_path, {})
    assert await conf_check(tmp_path, str(conf)) == (0, f'{conf}: every check passed\n', '')
    conf = workspaces_dir(
        tmp_path / 'other', {'notes.md': '# notes\n', 'example.yml': 'spec: [\n', 'example.yaml.orig': 'kind: x\n'}
    )
    (conf / 'workspaces' / 'drafts').mkdir()
    assert await conf_check(tmp_path, str(conf)) == (0, f'{conf}: every check passed\n', '')


async def test_the_workspace_lines_come_between_the_values_and_the_playbooks(tmp_path: Path) -> None:
    """A11, R2: with `--values`, the values' workspace, the `Workspace` files and the playbooks all checked, the
    `Workspace` files' lines after the values' and before the playbooks'; without it, before the playbooks'."""
    values, conf = example_copy(tmp_path)
    shutil.copytree(EXAMPLES / 'workspaces', conf / 'workspaces')
    changed(values, workspace(lambda w: w.update(mcpServers=[])))
    edit(conf / 'workspaces' / 'example.yaml', 'context: [shared-lib]', 'context: [nowhere]')
    edit(conf / 'playbooks' / 'summarize' / 'summary.md', 'phase: summary\n', 'phase: summary\ncolour: blue\n')
    workspace_line = (
        "workspaces/example.yaml: repo 'web-app' names the context repo 'nowhere', which is no repo of `repos` or "
        '`contextRepos`\n'
    )
    playbook_line = 'playbooks/summarize/summary.md: front matter: colour: not a field it takes\n'
    found = await conf_check(tmp_path, '--values', str(values), str(conf))
    assert found == (11, 'workspace.mcpServers: not a mapping\n' + workspace_line + playbook_line, '')
    assert await conf_check(tmp_path, str(conf)) == (11, workspace_line + playbook_line, '')


async def test_examples_pass_with_and_without_values(tmp_path: Path) -> None:
    """A11, R2, D23: examples/, its `Workspace` file examples/workspaces/example.yaml among it, without `--values` and
    with `--values examples/values.yaml`."""
    for argv in ([str(EXAMPLES)], ['--values', str(EXAMPLE_VALUES), str(EXAMPLES)]):
        assert await conf_check(tmp_path, *argv) == (0, f'{EXAMPLES}: every check passed\n', ''), argv


def test_the_example_workspace_is_the_example_values_workspace() -> None:
    """A11, D23: examples/workspaces/example.yaml is examples/values.yaml's `workspace` as a `Workspace` named after the
    file, each repo's `mcp_servers` as `mcpServers`, with no context repo."""
    data = yaml.safe_load(EXAMPLE_WORKSPACE.read_text())
    values = yaml.safe_load(EXAMPLE_VALUES.read_text())['workspace']
    renamed = {'mcp_servers': 'mcpServers'}
    expected = {
        'repos': {
            name: {renamed.get(key, key): value for key, value in table.items()}
            for name, table in values['repos'].items()
        },
        'mcpServers': values['mcpServers'],
        'rules': values['rules'],
    }
    assert data['metadata']['name'] == EXAMPLE_WORKSPACE.stem == 'example'
    assert data['spec'] == expected
