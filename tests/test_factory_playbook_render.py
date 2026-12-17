"""clients A10: `srt playbook render` (R14, D20, R13's exception for it) through `cli.run`, without the API's token and
with a transport that fails the test on any request: the documents' form, the usage errors, and each rendered folder's
`spec.files`, read back with a YAML parser and written into a folder, giving the folder's version (playbooks R6)."""

from __future__ import annotations

import io
import os
import shutil
from collections.abc import Callable
from pathlib import Path
from typing import Any

import httpx
import pytest
import yaml

from shibui_runtime.factory.client import cli
from shibui_runtime.factory.playbooks.load import version_of

ROOT = Path(__file__).resolve().parents[1]
PLAYBOOKS = ROOT / 'playbooks'
SAMPLE = ROOT / 'tests' / 'fixtures' / 'factory' / 'conf' / 'playbooks' / 'sample'
SUMMARIZE = ROOT / 'examples' / 'playbooks' / 'summarize'
CRD = yaml.safe_load((ROOT / 'charts' / 'factory' / 'crds' / 'playbooks.shibui-runtime.crichter.io-v1.yml').read_text())
SUBDIRECTORY = "is a subdirectory: a Playbook holds only the files at its folder's top level"
EDGE = {  # A10's texts, and the ones a literal block can't hold as they are
    'breaks.md': '\n\n',
    'bom.md': '\ufeffa BOM\n',
    'crlf.md': 'one\r\ntwo\r\n',
    'empty.md': '',
    'leading.md': '  two spaces\n one\n',
    'nel.md': 'a\x85b\n',
    'nul.md': 'a\x00b\n',
    'separators.md': 'a\u2028b\u2029c\n',
    'tab.md': 'a\tb\n',
    'trailing.md': 'trailing   \nwhite space\t\n',
    'true.md': 'true',
    'unterminated.md': 'no final line break\nat all',
    'yaml.md': 'key: value\n- item\n---\n...\n# a comment\n&a *b !tag\n{a: 1}\n"quoted"\n',
    'z-kept.md': 'x\n\n\n',  # the last: rendered alone, its kept line breaks end the stream
}


def no_api(request: httpx.Request) -> httpx.Response:
    raise AssertionError(f'srt playbook render called the API: {request.url}')  # R13


async def render(tmp_path: Path, *dirs: str) -> tuple[int, str, str]:
    """`srt playbook render` as it runs, with no token in the environment and a checkout without docker/.env (R13)."""
    out, err = io.StringIO(), io.StringIO()
    checkout = tmp_path / 'checkout'
    checkout.mkdir(exist_ok=True)
    argv = ['playbook', 'render', *dirs]
    code = await cli.run(argv, out=out, err=err, env={}, checkout=checkout, transport=httpx.MockTransport(no_api))
    return code, out.getvalue(), err.getvalue()


def files_of(folder: Path) -> dict[str, str]:
    return {path.name: path.read_bytes().decode() for path in sorted(folder.iterdir())}


async def test_it_runs_without_a_token_or_the_api(tmp_path: Path) -> None:
    """R13, R14: neither FACTORY_API_TOKEN nor docker/.env, and no request."""
    code, out, err = await render(tmp_path, str(SAMPLE))
    assert (code, err) == (0, '')
    assert out


async def test_each_folder_is_one_document_in_the_order_given(tmp_path: Path) -> None:
    """R14: the documents in the order given, a `---` line between two and none before the first; each with the
    `Playbook` definition's group, version and kind, the folder's name, no namespace, and its files by name in the
    order of the names."""
    code, out, err = await render(tmp_path, str(SUMMARIZE), str(SAMPLE))
    assert (code, err) == (0, '')
    assert not out.startswith('---')
    assert out.count('\n---\n') == 1
    docs = list(yaml.safe_load_all(out))
    api_version = f'{CRD["spec"]["group"]}/{CRD["spec"]["versions"][0]["name"]}'
    for doc, folder in zip(docs, (SUMMARIZE, SAMPLE), strict=True):
        assert list(doc) == ['apiVersion', 'kind', 'metadata', 'spec']
        assert (doc['apiVersion'], doc['kind']) == (api_version, CRD['spec']['names']['kind'])
        assert doc['metadata'] == {'name': folder.name}
        assert list(doc['spec']) == ['files']
        assert list(doc['spec']['files']) == sorted(doc['spec']['files'])
        assert doc['spec']['files'] == files_of(folder)
    assert '\n    playbook.md: |\n' in out  # a text of several lines, as a literal block


async def test_a_dot_entry_and_entries_that_are_no_file_are_left_out(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """R14, playbooks D60: a dot file and a ConfigMap volume's `..data` directory are left out, and so are a broken
    link and a FIFO; a link to a file is followed; `.` names the current folder."""
    folder = tmp_path / 'notes'
    shutil.copytree(SAMPLE, folder)
    (folder / '.hidden').write_text('x')
    (folder / '..data').mkdir()
    (folder / '..data' / 'playbook.md').write_text('y')
    (folder / 'broken.md').symlink_to(tmp_path / 'missing')
    os.mkfifo(folder / 'pipe')
    (tmp_path / 'linked.md').write_text('linked\n')
    (folder / 'linked.md').symlink_to(tmp_path / 'linked.md')
    monkeypatch.chdir(folder)
    code, out, err = await render(tmp_path, '.')
    assert (code, err) == (0, '')
    doc = yaml.safe_load(out)
    assert doc['metadata'] == {'name': 'notes'}
    assert doc['spec']['files'] == files_of(SAMPLE) | {'linked.md': 'linked\n'}


def folder_with(tmp_path: Path, change: Callable[[Path], Any]) -> Path:
    folder = tmp_path / 'sample'
    shutil.copytree(SAMPLE, folder)
    change(folder)
    return folder


def not_a_directory(tmp_path: Path) -> tuple[list[str], str]:
    return [str(tmp_path / 'missing')], f'{tmp_path / "missing"} is not a directory'


def a_file(tmp_path: Path) -> tuple[list[str], str]:
    (tmp_path / 'file').write_text('')
    return [str(tmp_path / 'file')], f'{tmp_path / "file"} is not a directory'


def a_subdirectory(tmp_path: Path) -> tuple[list[str], str]:
    folder = folder_with(tmp_path, lambda f: (f / 'sub').mkdir())
    return [str(folder)], f'{folder / "sub"} {SUBDIRECTORY}'


def a_symlinked_directory(tmp_path: Path) -> tuple[list[str], str]:
    folder = folder_with(tmp_path, lambda f: (f / 'link').symlink_to(tmp_path))
    return [str(folder)], f'{folder / "link"} {SUBDIRECTORY}'


def not_utf_8(tmp_path: Path) -> tuple[list[str], str]:
    folder = folder_with(tmp_path, lambda f: (f / 'note.md').write_bytes(b'\xff\xfe'))
    return [str(folder)], f'{folder / "note.md"} is not UTF-8: '


def no_dir(tmp_path: Path) -> tuple[list[str], str]:
    return [], 'playbook render needs at least one <dir>'


def after_a_valid_one(tmp_path: Path) -> tuple[list[str], str]:
    return [str(SAMPLE), str(tmp_path / 'missing')], f'{tmp_path / "missing"} is not a directory'


USAGE_ERRORS = [not_a_directory, a_file, a_subdirectory, a_symlinked_directory, not_utf_8, no_dir, after_a_valid_one]


@pytest.mark.parametrize('case', USAGE_ERRORS, ids=[case.__name__ for case in USAGE_ERRORS])
async def test_each_usage_error_prints_one_srt_line_and_nothing_else(
    tmp_path: Path, case: Callable[[Path], tuple[list[str], str]]
) -> None:
    """R14, R4: exit 2, one `srt:` line on stderr naming the error, and nothing on stdout, also after a folder that
    reads."""
    dirs, line = case(tmp_path)
    code, out, err = await render(tmp_path, *dirs)
    assert (code, out) == (2, '')
    assert err.startswith(f'srt: {line}')
    assert err.endswith('\n')
    assert err.count('\n') == 1


async def test_a_rendered_folder_gives_the_folders_version(tmp_path: Path) -> None:
    """R14, playbooks R6: every built-in playbook, examples/playbooks/summarize and a folder of A10's texts (trailing
    white space, no final line break, lines that look like YAML) and more, rendered together and alone, so that its last
    text ends the stream; each document's files, read back with a YAML parser and written into a folder of its name,
    give its folder's version, and the texts are the files' exactly."""
    edge = tmp_path / 'edge'
    edge.mkdir()
    for name, text in EDGE.items():
        (edge / name).write_bytes(text.encode())
    folders = [*sorted(PLAYBOOKS.iterdir()), edge, SUMMARIZE]
    for rendered in (folders, [edge]):
        code, out, err = await render(tmp_path, *map(str, rendered))
        assert (code, err) == (0, '')
        docs = list(yaml.safe_load_all(out))
        for folder, doc in zip(rendered, docs, strict=True):
            back = tmp_path / 'back' / str(len(rendered)) / doc['metadata']['name']
            back.mkdir(parents=True)
            for name, text in doc['spec']['files'].items():
                (back / name).write_bytes(text.encode())
            assert version_of(back) == version_of(folder), folder
            assert doc['spec']['files'] == files_of(folder), folder
        assert docs[rendered.index(edge)]['spec']['files'] == EDGE
