"""clients A9: `srt conf check` (R2, R4, R13) on examples/conf/, and on copies of it broken one way each, through
`cli.run` without the API's token."""

from __future__ import annotations

import io
import shutil
from collections.abc import Callable
from pathlib import Path

import pytest

from shibui_runtime.factory.client import cli
from shibui_runtime.factory.client.checkout import CHECKOUT

ROOT = Path(__file__).resolve().parents[1]
EXAMPLE = ROOT / 'examples' / 'conf'


async def conf_check(tmp_path: Path, *argv: str) -> tuple[int, str, str]:
    """`srt conf check` as it runs, with no token in the environment and a checkout without docker/.env (R13)."""
    out, err = io.StringIO(), io.StringIO()
    checkout = tmp_path / 'checkout'
    checkout.mkdir(exist_ok=True)
    code = await cli.run(['conf', 'check', *argv], out=out, err=err, env={}, checkout=checkout)
    return code, out.getvalue(), err.getvalue()


def copy(tmp_path: Path) -> Path:
    conf = tmp_path / 'conf'
    shutil.copytree(EXAMPLE, conf)
    return conf


def edit(path: Path, old: str, new: str) -> None:
    text = path.read_text()
    assert old in text
    path.write_text(text.replace(old, new, 1))


async def test_examples_conf_passes_without_a_token(tmp_path: Path) -> None:
    """R2, R4, R13: examples/conf/, with neither FACTORY_API_TOKEN nor docker/.env."""
    assert await conf_check(tmp_path, str(EXAMPLE)) == (0, f'{EXAMPLE}: every check passed\n', '')


def unknown_context(conf: Path) -> str:
    edit(conf / 'repos.toml', 'context = ["shared-lib"]', 'context = ["other"]')
    return "repos.toml: repo 'web-app' names the context repo 'other', which is no repo of the file"


def own_context(conf: Path) -> str:
    edit(conf / 'repos.toml', 'context = ["shared-lib"]', 'context = ["web-app"]')
    return "repos.toml: repo 'web-app' names itself as a context repo"


def bad_name(conf: Path) -> str:
    edit(conf / 'repos.toml', '[repos.web-app]', '[repos.Web_App]')
    return "repos.toml: repo 'Web_App' is not a repo name the contracts take (^[a-z0-9][a-z0-9-]*$)"


def unknown_host(conf: Path) -> str:
    edit(conf / 'repos.toml', 'https://gitlab.com/', 'https://bitbucket.org/')
    return "repos.toml: repo 'shared-lib' is on 'bitbucket.org', which is no forge the factory knows (github.com, gitlab.com)"


def server_not_in_catalog(conf: Path) -> str:
    edit(conf / 'repos.toml', 'mcp_servers = ["docs-search"]', 'mcp_servers = ["docs-search", "wiki"]')
    return "repos.toml: repo 'shared-lib' names MCP servers that mcp-servers.json does not have: wiki"


def missing_catalog(conf: Path) -> str:
    (conf / 'mcp-servers.json').unlink()
    return 'mcp-servers.json: missing, while repos.toml names MCP servers (shared-lib: docs-search)'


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
    edit(conf / 'playbooks' / 'summarize' / 'summary.md', 'phase: summary\n', 'phase: summary\ncolour: blue\n')
    return 'playbooks/summarize/summary.md: front matter: colour: not a field it takes'


def builtin_name(conf: Path) -> str:
    (conf / 'playbooks' / 'summarize').rename(conf / 'playbooks' / 'question')
    builtin = CHECKOUT / 'playbooks' / 'question'
    return f"playbooks/question: the built-in {builtin} has the same name: a workspace doesn't override a built-in playbook"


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
    builtin_name,
]


@pytest.mark.parametrize('broken', BROKEN, ids=[b.__name__ for b in BROKEN])
async def test_each_broken_file_is_named_with_its_check(tmp_path: Path, broken: Callable[[Path], str]) -> None:
    """R2, R4, playbooks R5: a copy of examples/conf/ broken one way."""
    conf = copy(tmp_path)
    line = broken(conf)
    assert await conf_check(tmp_path, str(conf)) == (11, line + '\n', '')


async def test_every_failure_is_reported_and_a_check_skips_when_its_input_failed(tmp_path: Path) -> None:
    """R2: a repos.toml that doesn't parse and a heading in workspace.md."""
    conf = copy(tmp_path)
    (conf / 'repos.toml').write_text('[repos.web-app\n')
    heading(conf)
    code, out, err = await conf_check(tmp_path, str(conf))
    lines = out.splitlines()
    assert (code, err, len(lines)) == (11, '', 2)
    assert lines[0].startswith('repos.toml: not valid TOML: ')
    assert lines[1] == 'workspace.md: line 1 is a heading: the rules are a bullet list without one'


async def test_a_dir_or_playbooks_that_is_not_a_directory_is_a_usage_error(tmp_path: Path) -> None:
    """R2, R4: a `<dir>` or a `--playbooks` that isn't a directory."""
    missing = tmp_path / 'missing'
    assert await conf_check(tmp_path, str(missing)) == (2, '', f'srt: {missing} is not a directory\n')
    a_file = tmp_path / 'file'
    a_file.write_text('')
    assert await conf_check(tmp_path, str(a_file)) == (2, '', f'srt: {a_file} is not a directory\n')
    code, out, err = await conf_check(tmp_path, str(EXAMPLE), '--playbooks', str(missing))
    assert (code, out, err) == (2, '', f'srt: --playbooks {missing} is not a directory\n')
