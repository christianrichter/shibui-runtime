"""runtime's own conf/, the workspace's files the image copies to /home/richter/factory/conf/ (worker D29 to D31, D35,
R23, R31): read by its path from the repo root, never through FACTORY_CONF_DIR, which points the other tests at the
fixture workspace (tests/__init__.py). With conf/ gone, these tests fail and the factory's own tests still pass."""

from __future__ import annotations

import json
import re
import tomllib
from pathlib import Path
from urllib.parse import urlsplit

from shibui_runtime.factory import contracts as c
from shibui_runtime.factory import repos

ROOT = Path(__file__).resolve().parents[1]
CONF = ROOT / 'conf'


def tables() -> dict[str, dict]:
    return tomllib.loads((CONF / 'repos.toml').read_text())['repos']


def test_the_loader_accepts_conf_repos_toml() -> None:
    """D29 to D31: conf/repos.toml loads, its maps in the file's order."""
    urls, context, mcp_servers = repos.load_repos((CONF / 'repos.toml').read_text())
    assert list(urls) == list(tables())
    assert urls
    assert list(context) == list(mcp_servers) == list(urls)


def test_every_repo_has_a_contracts_name_and_a_forge() -> None:
    """R9, D29; playbooks D32: each name is one the contracts take as a repo, and each URL's host is in FORGES."""
    for name, table in tables().items():
        assert c.NAME_PATTERN.fullmatch(name), name
        assert urlsplit(table['url']).hostname in repos.FORGES, name


def test_every_mcp_server_of_repos_toml_is_in_the_catalog() -> None:
    """R34, D31: the loader doesn't check the names, so this test checks conf/repos.toml against conf's catalog."""
    catalog = json.loads((CONF / 'mcp-servers.json').read_text())['mcpServers']
    named = {name for table in tables().values() for name in table.get('mcp_servers', ())}
    assert named
    assert named <= set(catalog), named - set(catalog)


def test_the_dockerfile_names_no_repo_url() -> None:
    """R23, D28: the build clones no repo of conf/repos.toml."""
    dockerfile = (ROOT / 'Dockerfile').read_text()
    for table in tables().values():
        assert table['url'] not in dockerfile, table['url']


# D35: conf/workspace.md's rules, in their order, each one bullet
RULES = (
    "- **Sessions on Christian's host.** Their rules don't apply to a job (worktrees, the main checkout kept on master, "
    "the submit skill, memory), and the host's `local_state/` and `.local/` aren't here.",
    "- **`uv run <tool>`, never the bare tool.** No virtual environment is active in the job's shell. A Python repo's "
    'tools run through its make targets (its CLAUDE.md lists them), and anything without a target (one test file, '
    '`ruff check --fix`, a CLI) as `uv run <tool>`, which uses the `.venv` that `make init` made in the clone.',
    "- **A pipeline returns its last command's exit code,** so `<check> | tail` succeeds when the check fails: check "
    "`${PIPESTATUS[0]}` or use `set -o pipefail`. Don't trim the output of a linter, a type check or the tests with "
    "`head` or `tail` before you've seen their errors.",
    "- **`pgrep -f` and `pkill -f` match their own shell.** A Bash call runs as one string, so the shell's command line "
    "holds the pattern: `pkill -f` kills that shell, and `until ! pgrep -f ...` never ends. A quoted bracket (`'[g]ame'`) "
    "helps only if the same command doesn't also name the script. To wait for a process, start it with "
    '`run_in_background`, or have it write a done file and wait on that. To stop one, use its pid: `$!`, or `pgrep` in a '
    'separate call, then `kill <pid>`.',
    "- **Don't state things as fact without verification,** in the result too. If no data supports a claim, say so, and "
    'don\'t invent evidence to make an argument sound stronger. When unsure, hedge: "I think", "I found no data on '
    'this". Never attribute a statement, question or interest to a person without a source the job read (an issue, a '
    'comment, a message, a commit).',
    "- **Where another rule goes.** A rule for every job of the factory goes into runtime's `docker/workspace.md`; one "
    "for every job in this workspace, also one that isn't Shibui's (shell habits, how to state claims), into runtime's "
    "`conf/workspace.md`; one for interactive sessions in every repo into shibuihq's `WORKSPACE.md`, or, when it isn't "
    "Shibui's, into Christian's global `~/.claude/CLAUDE.md`, which only he edits. Christian decides which proposals to "
    'take.',
)


def test_the_workspace_rules_are_conf_workspace_md_bullets() -> None:
    """R31, D35: conf/workspace.md is these bullets alone, in this order, without a heading: the worker writes it after
    the factory's text, as one bullet list."""
    flat = ' '.join((CONF / 'workspace.md').read_text().split())
    assert flat == ' '.join(RULES)


def test_the_factorys_workspace_file_names_no_repo_of_conf() -> None:
    """R31, D35: docker/workspace.md holds the rules of every job of the factory, whatever the workspace, so it names
    none of its repos (nor a person: tests/test_factory_worker_start.py)."""
    text = (ROOT / 'docker' / 'workspace.md').read_text()
    for name in tables():
        assert not re.search(rf'(?<![\w-]){re.escape(name)}(?![\w-])', text), name
