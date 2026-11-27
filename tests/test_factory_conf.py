"""runtime's own conf/, the workspace's files the image copies to /opt/factory/conf/ (worker D29 to D31, D35,
R23, R31): read by its path from the repo root, never through FACTORY_CONF_DIR, which points the other tests at the
fixture workspace (tests/__init__.py), and checked by `srt conf check` (clients R2), which checks the files' form, not
their wording. With conf/ gone, these tests fail and the factory's own tests still pass."""

from __future__ import annotations

import io
import re
import tomllib
from pathlib import Path

from shibui_runtime.factory.client import cli

ROOT = Path(__file__).resolve().parents[1]
CONF = ROOT / 'conf'


def tables() -> dict[str, dict]:
    return tomllib.loads((CONF / 'repos.toml').read_text())['repos']


async def test_srt_conf_check_passes_conf(tmp_path: Path) -> None:
    """D29 to D31, D35, R31; clients R2, R4, R13; playbooks R5: `srt conf check` on conf/, without the API's token."""
    out, err = io.StringIO(), io.StringIO()
    code = await cli.run(['conf', 'check', str(CONF)], out=out, err=err, env={}, checkout=tmp_path)
    assert (code, out.getvalue(), err.getvalue()) == (0, f'{CONF}: every check passed\n', '')


def test_the_dockerfile_names_no_repo_url() -> None:
    """R23, D28: the build clones no repo of conf/repos.toml."""
    dockerfile = (ROOT / 'Dockerfile').read_text()
    for table in tables().values():
        assert table['url'] not in dockerfile, table['url']


def test_the_factorys_workspace_file_names_no_repo_of_conf() -> None:
    """R31, D35: docker/workspace.md holds the rules of every job of the factory, whatever the workspace, so it names
    none of its repos (nor a person: tests/test_factory_worker_start.py)."""
    text = (ROOT / 'docker' / 'workspace.md').read_text()
    for name in tables():
        assert not re.search(rf'(?<![\w-]){re.escape(name)}(?![\w-])', text), name
