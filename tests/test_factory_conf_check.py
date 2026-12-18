"""clients A9: `srt conf check` (R2, R4, R13) on the fixture workspace tests/fixtures/factory/conf/, and with `--values`
on examples/values.yaml with examples/ (k8s D35), and on copies of either changed one way each, through `cli.run`
without the API's token."""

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
    conf = tmp_path / 'conf'
    shutil.copytree(FIXTURE, conf)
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
