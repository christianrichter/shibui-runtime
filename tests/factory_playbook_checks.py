"""What the playbook suites check a playbook with, shared by software-change's tests (`test_factory_playbooks.py`) and
blog-post's (`test_factory_blog_post.py`), so that no suite imports another's test module: a prompt's numbered steps,
a template's allow and deny rules matched as a headless job meets them, a section of the router's prose, and what no
prompt restates (playbooks D46, D47)."""

from __future__ import annotations

import re
from fnmatch import fnmatchcase

from shibui_runtime.factory import contracts as c

# playbooks D47: what `docker/workspace.md` and `conf/workspace.md` say, which no prompt restates, and runtime's own
# examples
RESTATED = (
    '/tmp',
    'worktree',
    "rules for sessions on Christian's host",
    'submit skill',
    'The worker creates',
    "can't parse",
    'for runtime',
    '-vv',
    'uv run',
    'pipefail',
    'PIPESTATUS',
    'pgrep',
    'pkill',
)


def flat(text: str | None) -> str:
    return re.sub(r'\s+', ' ', text or '')


def steps_of(prompt: str) -> dict[int, str]:
    """A prompt's top-level numbered steps, those after `## The steps` when it has that heading, up to the next
    heading, each flattened (an indented list stays in its step)."""
    body = prompt.split('## The steps', 1)[1] if '## The steps' in prompt else prompt
    body = re.split(r'\n## ', body, maxsplit=1)[0]
    parts = re.split(r'\n(\d+)\. ', '\n' + body)
    return {int(n): flat(text) for n, text in zip(parts[1::2], parts[2::2], strict=True)}


def rule_globs(rules: tuple[str, ...], tool: str) -> list[str]:
    """The globs of a list's `<tool>(<glob>)` rules."""
    return [r[len(tool) + 1 : -1] for r in rules if r.startswith(f'{tool}(') and r.endswith(')')]


def refuses(tools: c.ToolPolicy | None, command: str) -> bool:
    """Whether a template's deny list refuses a Bash command: `Bash` itself, or a `Bash(<glob>)` rule that the whole
    command matches, `*` matching any text."""
    assert tools is not None
    return 'Bash' in tools.disallowed_tools or any(
        fnmatchcase(command, g) for g in rule_globs(tools.disallowed_tools, 'Bash')
    )


def allows(tools: c.ToolPolicy | None, command: str) -> bool:
    """Whether a headless job may run a Bash command: an allow rule takes it (nobody answers a prompt), and no deny rule
    refuses it."""
    assert tools is not None
    taken = 'Bash' in tools.allowed_tools or any(
        fnmatchcase(command, g) for g in rule_globs(tools.allowed_tools, 'Bash')
    )
    return taken and not refuses(tools, command)


def section(prose: str, title: str) -> str:
    """The prose's section headed `## <n>. <title>` or `## <title>`, flattened, up to the next heading."""
    found = re.search(rf'^## (?:\d+\. )?{re.escape(title)}\n(.*?)(?=^## |\Z)', prose, re.S | re.M)
    assert found, title
    return flat(found.group(1))
