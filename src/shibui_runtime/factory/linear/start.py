"""Starting a task from Linear (docs/specs/linear.md R21 to R23, R22a, D3, D24, D32): the playbook and the repo an
issue's labels name, the request without its mention, the task's prompt, and the request to `POST /tasks`. Pure
functions: the prompts' handling (`prompts.py`) reads the issue, the timelines and the repos' names (M12: `GET /repos`,
R49) and sends the request.

The prompt is Markdown under fixed headings. It holds what the new task can't see by itself (D24): for a first task the
issue and the request; for a follow-up also the task it follows, the MRs of the issue's tasks and the newest spec.
Above 64 KiB of UTF-8 (api R5) the earlier spec is cut first, then the description, each on a character boundary and
with a line that says so; a request that is still too long is sent as it is, and the API's 422 refuses it (R21)."""

from __future__ import annotations

import re
from collections.abc import Callable
from collections.abc import Iterable
from typing import Any

from shibui_runtime.factory.linear.client import LinearIssue
from shibui_runtime.factory.linear.timeline import TaskView

PLAYBOOK = 'software-change'  # D3: without a playbook label (R22a)
REF = 'master'  # R21, D19: every task starts from master
REPO_LABEL = 'repo:'  # R22
PLAYBOOK_LABEL = 'playbook:'  # R22a, D32
MAX_PROMPT_BYTES = 64 * 1024  # R23, api R5: the prompt in UTF-8

# R23 (O4): the mention's leading `@factory`, the app's label, in any case, and the white space after it
_MENTION = re.compile(r'@factory(?=\s|$)\s*', re.IGNORECASE)

FIRST_PROMPT = """\
# {identifier}: {title}

A task from the Linear issue {identifier} ({url}).

## The request

{request}

## The issue's description

{description}
"""

FOLLOW_UP_PROMPT = """\
# {identifier}: {title}

A task from the Linear issue {identifier} ({url}). It follows task {newest}, the issue's newest task, which is \
{state}. This task has a branch and an MR of its own, and starts from master: a merge of an earlier MR that hasn't \
happened yet isn't in it.

## The request

{request}

## The issue's description

{description}

## The MRs of the issue's tasks

{mrs}

## The newest spec

{spec}
"""

NO_REQUEST = '(No request beyond the issue.)'
NO_DESCRIPTION = '(The issue has no description.)'
NO_MRS = "(None of the issue's tasks has an MR.)"
NO_SPEC = "(None of the issue's tasks has a spec.)"
SPEC_OF = "The spec of task {task}, the issue's newest task with one:\n\n{spec}"
SPEC_CUT = '\n\n(The spec is cut here, to keep the prompt within 64 KiB: the whole of it is in `srt show {task}`.)'
DESCRIPTION_CUT = (
    '\n\n(The description is cut here, to keep the prompt within 64 KiB: the whole of it is on the issue.)'
)


def repo_from_labels(names: Iterable[str], repos: Iterable[str]) -> str | None:
    """R22: the repo when exactly one is named by labels `repo:<name>`, the name one of `repos`, R49's names, in any
    case, and the repo that name as `repos` gives it (a label comes back by its own name, not its group's, R22);
    otherwise None, and the session waits for a repo."""
    by_lower = {name.lower(): name for name in repos}
    named = set()
    for label in names:
        if label[: len(REPO_LABEL)].lower() == REPO_LABEL:
            repo = by_lower.get(label[len(REPO_LABEL) :].lower())
            if repo is not None:
                named.add(repo)
    return named.pop() if len(named) == 1 else None


def playbook_from_labels(names: Iterable[str]) -> str | tuple[str, ...]:
    """R22a (D32): the playbook the labels `playbook:<name>` name, in any case, the name in lower case (a label of
    exactly `playbook:` names nothing): with none `PLAYBOOK`, with one that name, which the API checks (D32); with two
    or more, those labels, in the issue's order, and no task starts."""
    labels = [label for label in names if label[: len(PLAYBOOK_LABEL)].lower() == PLAYBOOK_LABEL]
    named = {label[len(PLAYBOOK_LABEL) :].lower() for label in labels} - {''}
    if len(named) > 1:
        return tuple(label for label in labels if label[len(PLAYBOOK_LABEL) :])
    return named.pop() if named else PLAYBOOK


def request_of(body: str) -> str:
    """R23 (O4): the request without a leading `@factory`, in any case, and the white space after it; one anywhere
    else stays. A first task's request and a follow-up's alike."""
    mention = _MENTION.match(body)
    return body[mention.end() :] if mention else body


def _cut(text: str, keep_bytes: int) -> str:
    """The text's first `keep_bytes` bytes of UTF-8, on a character boundary."""
    return text.encode()[: max(keep_bytes, 0)].decode('utf-8', errors='ignore')


def _fit(render: Callable[[dict[str, str]], str], parts: dict[str, str], lines: dict[str, str]) -> str:
    """R23: the parts named in `lines`, in their order, cut until the rendered prompt is within 64 KiB of UTF-8."""
    for name, line in lines.items():
        excess = len(render(parts).encode()) - MAX_PROMPT_BYTES
        if excess <= 0:
            break
        value = parts[name]
        parts[name] = _cut(value, len(value.encode()) - excess - len(line.encode())) + line
    return render(parts)


def _common(issue: LinearIssue, request: str) -> dict[str, str]:
    stripped = request_of(request)
    return {
        'identifier': issue.identifier,
        'title': issue.title,
        'url': issue.url,
        'request': stripped if stripped.strip() else NO_REQUEST,
        'description': issue.description if issue.description.strip() else NO_DESCRIPTION,
    }


def first_prompt(issue: LinearIssue, request: str) -> str:
    """R23: a first task's prompt: the issue's title, its description, its identifier and URL, and the request."""
    parts = _common(issue, request)
    lines = {'description': DESCRIPTION_CUT} if parts['description'] != NO_DESCRIPTION else {}
    return _fit(lambda p: FIRST_PROMPT.format(**p), parts, lines)


def follow_up_prompt(issue: LinearIssue, request: str, tasks: list[TaskView]) -> str:
    """R23 (D24): a follow-up's prompt, `tasks` the issue's tasks oldest first: the request; that it follows the
    newest, with a branch and an MR of its own; that task's state; the issue's title and description; the MRs of the
    issue's tasks; and the spec of the issue's newest task that has one (a task stopped in its first shape has none)."""
    newest = tasks[-1]
    with_spec = next((t for t in reversed(tasks) if t.spec), None)
    mrs = [url for task in tasks for url in task.mr_urls()]
    parts = _common(issue, request) | {
        'newest': newest.short,
        'state': newest.state,
        'mrs': '\n'.join(f'- {url}' for url in mrs) if mrs else NO_MRS,
        'spec': (with_spec.spec or '') if with_spec else '',
    }
    lines: dict[str, str] = {}
    if with_spec is not None:
        lines['spec'] = SPEC_CUT.format(task=with_spec.short)
    if parts['description'] != NO_DESCRIPTION:
        lines['description'] = DESCRIPTION_CUT

    def render(p: dict[str, str]) -> str:
        spec = SPEC_OF.format(task=with_spec.short, spec=p['spec']) if with_spec is not None else NO_SPEC
        return FOLLOW_UP_PROMPT.format(**(p | {'spec': spec}))

    return _fit(render, parts, lines)


def new_task(repo: str, prompt: str, identifier: str, playbook: str = PLAYBOOK) -> dict[str, Any]:
    """R21: the body of `POST /tasks`, its playbook R22a's; the API's client adds `source` `linear`."""
    return {'playbook': playbook, 'repo': repo, 'ref': REF, 'prompt': prompt, 'linear_issue': identifier}
