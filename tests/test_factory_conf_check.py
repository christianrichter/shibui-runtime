"""clients A9: `srt conf check` (R2, R4, R13) on the fixture workspace tests/fixtures/factory/conf/ and on copies of it
changed one way each, through `cli.run` without the API's token; A11: `<dir>/workspaces/`'s `Workspace` files (R2,
D23; orchestrator R65), examples/ among them."""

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

from shibui_runtime.factory.client import cli
from shibui_runtime.factory.client.checkout import CHECKOUT
from tests.factory_workspaces import CASES
from tests.factory_workspaces import PASSWORD
from tests.factory_workspaces import Case
from tests.factory_workspaces import manifest
from tests.factory_workspaces import spec

ROOT = Path(__file__).resolve().parents[1]
FIXTURE = ROOT / 'tests' / 'fixtures' / 'factory' / 'conf'
EXAMPLES = ROOT / 'examples'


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


async def test_values_is_no_option(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """R2, R4: `--values`, an option of `srt conf check` until M12's workspaces served every repo, is argparse's usage
    error, which argparse prints on stderr."""
    assert await conf_check(tmp_path, str(EXAMPLES), '--values', str(EXAMPLES / 'values.yaml')) == (2, '', '')
    assert f'unrecognized arguments: --values {EXAMPLES / "values.yaml"}' in capsys.readouterr().err


async def test_a_workspace_without_playbooks_passes(tmp_path: Path) -> None:
    """R2, playbooks R1: `<dir>/playbooks/` is optional."""
    conf = copy(tmp_path)
    shutil.rmtree(conf / 'playbooks')
    assert await conf_check(tmp_path, str(conf)) == (0, f'{conf}: every check passed\n', '')


async def test_a_folder_named_with_a_dot_or_an_underscore_is_not_checked(tmp_path: Path) -> None:
    """R2, playbooks R1: a folder of `<dir>/playbooks/` whose name starts with a dot or an underscore, neither a
    playbook."""
    conf = copy(tmp_path)
    for name in ('.git', '_draft'):
        (conf / 'playbooks' / name).mkdir()
        (conf / 'playbooks' / name / 'notes.txt').write_text('not a playbook\n')
    assert await conf_check(tmp_path, str(conf)) == (0, f'{conf}: every check passed\n', '')


# --- A11: `<dir>/workspaces/`, a deployment's `Workspace` files (R2, D23; orchestrator R65) ---

EXAMPLE_WORKSPACE = EXAMPLES / 'workspaces' / 'example.yaml'


def workspaces_dir(tmp_path: Path, files: dict[str, Any]) -> Path:
    """A `<dir>` whose `workspaces/` holds `files`, each a file name with its text, or with the data YAML writes for
    it."""
    conf = tmp_path / 'deployment'
    (conf / 'workspaces').mkdir(parents=True)
    for name, content in files.items():
        (conf / 'workspaces' / name).write_text(content if isinstance(content, str) else yaml.safe_dump(content))
    return conf


async def test_the_old_files_beside_workspaces_are_not_read(tmp_path: Path) -> None:
    """A11, R2, D23: repos.toml, mcp-servers.json and workspace.md are neither asked for nor read, each broken here;
    the playbooks are checked as before."""
    conf = workspaces_dir(tmp_path, {'example.yaml': manifest('example', spec())})
    shutil.copytree(FIXTURE / 'playbooks', conf / 'playbooks')
    assert await conf_check(tmp_path, str(conf)) == (0, f'{conf}: every check passed\n', '')
    (conf / 'repos.toml').write_text('[repos.alpha\n')
    (conf / 'mcp-servers.json').write_text('not JSON')
    (conf / 'workspace.md').write_text('# a heading\n')
    assert await conf_check(tmp_path, str(conf)) == (0, f'{conf}: every check passed\n', '')


async def test_a_dir_without_workspaces_is_checked_on_its_playbooks_alone(tmp_path: Path) -> None:
    """A11, R2: a `<dir>` without `workspaces/` passes when its playbooks do, naming no missing workspace, and fails
    on a broken one."""
    conf = tmp_path / 'deployment'
    shutil.copytree(FIXTURE / 'playbooks', conf / 'playbooks')
    assert await conf_check(tmp_path, str(conf)) == (0, f'{conf}: every check passed\n', '')
    edit(conf / 'playbooks' / 'sample' / 'playbook.md', 'first: note', 'first: nothing')
    code, out, err = await conf_check(tmp_path, str(conf))
    assert (code, err, [line.split(':')[0] for line in out.splitlines()]) == (11, '', ['playbooks/sample/playbook.md'])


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
    """A11, R2: YAML's problem with its line and column on one line, and a directory named like a manifest
    unreadable."""
    conf = workspaces_dir(tmp_path, {'broken.yaml': 'spec: [\n'})
    (conf / 'workspaces' / 'folder.yaml').mkdir()
    code, out, err = await conf_check(tmp_path, str(conf))
    lines = out.splitlines()
    assert (code, err, len(lines)) == (11, '', 2)
    problem = "expected the node content, but found '<stream end>'"
    assert lines[0] == f'workspaces/broken.yaml: not valid YAML: {problem}, line 2, column 1'
    assert lines[1].startswith('workspaces/folder.yaml: unreadable: ')


async def test_a_yaml_error_shows_nothing_of_its_line(tmp_path: Path) -> None:
    """A11, R2: a YAML error on a line that holds a URL with a password: the problem, its line and its column, and
    nothing of the line, which PyYAML's own message quotes."""
    broken = f'      url: https://u:{PASSWORD}@gh.io: x'
    text = f'spec:\n  repos:\n    web-app:\n{broken}\n'
    with pytest.raises(yaml.YAMLError) as raised:
        yaml.safe_load(text)
    assert PASSWORD in str(raised.value)
    conf = workspaces_dir(tmp_path, {'example.yaml': text})
    column = broken.index(': x') + 1
    line = f'workspaces/example.yaml: not valid YAML: mapping values are not allowed here, line 4, column {column}\n'
    assert await conf_check(tmp_path, str(conf)) == (11, line, '')


async def test_a_yaml_error_without_a_mark_is_its_problem_alone(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A11, R2: a YAML error whose problem has no mark: the problem alone, on one line, without PyYAML's context and
    note."""
    error = yaml.MarkedYAMLError(context='while parsing', problem='found an\n  odd thing', note='a note')
    assert error.problem_mark is None

    def raises(stream: str) -> None:
        raise error

    monkeypatch.setattr(yaml, 'safe_load_all', raises)
    conf = workspaces_dir(tmp_path, {'example.yaml': 'spec: {}\n'})
    line = 'workspaces/example.yaml: not valid YAML: found an odd thing\n'
    assert await conf_check(tmp_path, str(conf)) == (11, line, '')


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


async def test_the_workspace_lines_come_before_the_playbooks(tmp_path: Path) -> None:
    """A11, R2: the `Workspace` files and the playbooks both checked, the `Workspace` files' lines first."""
    conf = tmp_path / 'examples'
    shutil.copytree(EXAMPLES, conf)
    edit(conf / 'workspaces' / 'example.yaml', 'context: [shared-lib]', 'context: [nowhere]')
    edit(conf / 'playbooks' / 'summarize' / 'summary.md', 'phase: summary\n', 'phase: summary\ncolour: blue\n')
    workspace_line = (
        "workspaces/example.yaml: repo 'web-app' names the context repo 'nowhere', which is no repo of `repos` or "
        '`contextRepos`\n'
    )
    playbook_line = 'playbooks/summarize/summary.md: front matter: colour: not a field it takes\n'
    assert await conf_check(tmp_path, str(conf)) == (11, workspace_line + playbook_line, '')


async def test_examples_pass(tmp_path: Path) -> None:
    """A11, R2, D23: examples/, its `Workspace` file examples/workspaces/example.yaml among it."""
    assert await conf_check(tmp_path, str(EXAMPLES)) == (0, f'{EXAMPLES}: every check passed\n', '')
