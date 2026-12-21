"""The check of a workspace's name and spec, and the spec's version (orchestrator R65, D56, D57), which the
orchestrator's workspace call and `srt conf check` both run (clients D23). It reads no database and no file: item 9
compares the spec's targets with the other workspaces' targets its caller gives. Until M12's cleanup `srt conf check`'s
checks of a workspace's files run its helpers where they check the same thing (`is_name`, `forge_problem`,
`context_problems`, `unknown_servers`, `rules_problems`), with their own texts (clients R2). A catalog entry gets no
check (worker D31)."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Container
from collections.abc import Iterable
from collections.abc import Iterator
from collections.abc import Mapping
from collections.abc import Sequence
from typing import Any
from typing import NamedTuple
from urllib.parse import urlsplit

from shibui_runtime.factory import contracts as c
from shibui_runtime.factory import repos

MAX_NAME = 63  # R65's item 1: a workspace's name becomes a label's value (operator R42)


class Target(NamedTuple):
    """A target of another workspace, for R65's item 9: its workspace's name and the repo's."""

    workspace: str
    repo: str


def is_name(name: str) -> bool:
    """The contracts' NAME_PATTERN, matched in full (Python's `$` alone would pass a trailing line break)."""
    return c.NAME_PATTERN.fullmatch(name) is not None


def forge_problem(host: str | None) -> str | None:
    """playbooks D32: None when a URL's `host` is one of `repos.FORGES`, else the text that names it and the forges."""
    if host in repos.FORGES:
        return None
    return f'is on {host!r}, which is no forge the factory knows ({", ".join(repos.FORGES)})'


def context_problems(contexts: Mapping[Any, Iterable[Any]], known: Container[Any], where: str) -> Iterator[str]:
    """R65's item 6, worker R33, D30: each repo's context entries, in order, one that names its own repo or that isn't
    in `known` (the repos `where` names) a problem."""
    for name, entries in contexts.items():
        for entry in entries:
            if entry == name:
                yield f'repo {name!r} names itself as a context repo'
            elif entry not in known:
                yield f'repo {name!r} names the context repo {entry!r}, which is no repo of {where}'


def unknown_servers(names: Iterable[Any], catalog: Container[Any]) -> list[Any]:
    """R65's item 7, worker D31: the names of a repo's MCP servers that aren't the catalog's, in order."""
    return [name for name in names if not isinstance(name, str) or name not in catalog]


def rules_problems(text: str) -> list[str]:
    """R65's item 8, worker R31, D35: the workspace's rules are a bullet list without a heading, which the worker writes
    after the factory's own: the first non-blank line a bullet (`- `), every other non-blank line a bullet or a
    continuation (white space first), and no line a heading (`#`). One problem per line at most; blank lines alone have
    none."""
    problems = []
    filled = [(n, line) for n, line in enumerate(text.splitlines(), 1) if line.strip()]
    for i, (n, line) in enumerate(filled):
        if line.startswith('#'):
            problems.append(f'line {n} is a heading: the rules are a bullet list without one')
        elif i == 0 and not line.startswith('- '):
            problems.append(f'line {n}, the first, is not a bullet (`- `)')
        elif not line.startswith('- ') and not line[0].isspace():
            problems.append(f'line {n} is neither a bullet (`- `) nor a continuation (white space first)')
    return problems


def spec_object(spec: c.WorkspaceSpec) -> dict[str, Any]:
    """R65: the spec as the check reads it, with the definition's field names, tuples as lists, each catalog entry
    whole, and each absent optional field its empty value (a repo's `context` and `mcpServers` `[]`, `contextRepos` and
    `mcpServers` `{}`, `rules` `""`): the object the version is taken of, which the record keeps beside it (R66)."""
    return {
        'repos': {
            name: {'url': repo.url, 'context': list(repo.context or ()), 'mcpServers': list(repo.mcpServers or ())}
            for name, repo in spec.repos.items()
        },
        'contextRepos': {name: {'url': repo.url} for name, repo in (spec.contextRepos or {}).items()},
        'mcpServers': dict(spec.mcpServers or {}),
        'rules': spec.rules or '',
    }


def version(spec: c.WorkspaceSpec) -> str:
    """R65: the version of a spec that passed `check`, the SHA-256 in hex of `spec_object`'s JSON with its keys sorted,
    no white space, in UTF-8, so an absent optional field and an empty one give one version. A spec whose text holds a
    lone surrogate, which `check` refuses (item 2), has none: its encoding raises UnicodeEncodeError."""
    text = json.dumps(spec_object(spec), sort_keys=True, separators=(',', ':'), ensure_ascii=False)
    return hashlib.sha256(text.encode('utf-8')).hexdigest()


def message(failures: Sequence[str]) -> str | None:
    """R65: the one text of the orchestrator's answer and start, the first failure followed by ` (and <n> more)` when
    there are `n` more; None without a failure."""
    if not failures:
        return None
    more = len(failures) - 1
    return failures[0] + (f' (and {more} more)' if more else '')


def check(name: str, spec: c.WorkspaceSpec, others: Sequence[Target] = ()) -> list[str]:
    """R65: every failure of the workspace `name`'s `spec`, in R65's order, each item run on the whole spec; within an
    item one per thing that breaks it, `repos` in their order, then `contextRepos`. `others` are the other workspaces'
    targets (item 9), a given target of `name` ignored. A text shows a key or a text of the spec as its `repr`, so it
    holds no NUL and no lone surrogate, and never a URL, which may hold a password."""
    failures: list[str] = []
    obj = spec_object(spec)
    context_repos = obj['contextRepos']
    # 1. the name, which becomes a label's value (operator R42)
    if not is_name(name) or len(name) > MAX_NAME:
        failures.append(
            f'the name {name!r} is not a workspace name the factory takes ({c.NAME_PATTERN.pattern}, at most '
            f'{MAX_NAME} characters)'
        )
    # 2. no NUL and no lone surrogate, which the record would replace (store R12a), in any key or text
    _unsafe(obj, 'spec', failures)
    # 3. a target at least
    if not spec.repos:
        failures.append('`repos` has no repo: a workspace has at least one target')
    # 4. the names, and none in both
    for kind, names in (('repo', spec.repos), ('context repo', context_repos)):
        for repo in names:
            if not is_name(repo):
                failures.append(f'{kind} {repo!r} is not a repo name the contracts take ({c.NAME_PATTERN.pattern})')
    for repo in spec.repos:
        if repo in context_repos:
            failures.append(f'repo {repo!r} is in `contextRepos` too: a repo is a target or a context repo, not both')
    # 5. each URL: https, a forge's host, no user name or password (the URL stands in the record and in every job's spec)
    for kind, entries in (('repo', obj['repos']), ('context repo', context_repos)):
        for repo, entry in entries.items():
            if problems := _url_problems(entry['url']):
                failures.append(f'{kind} {repo!r}: its url {"; ".join(problems)}')
    # 6. each context entry another repo of the workspace
    contexts = {repo: entry['context'] for repo, entry in obj['repos'].items()}
    known = {*spec.repos, *context_repos}
    failures += context_problems(contexts, known, '`repos` or `contextRepos`')
    # 7. each server of a repo one of the catalog's
    for repo, entry in obj['repos'].items():
        for server in unknown_servers(entry['mcpServers'], obj['mcpServers']):
            failures.append(f'repo {repo!r} names the MCP server {server!r}, which is not in `mcpServers`')
    # 8. the rules a bullet list without a heading
    failures += [f'`rules`: {problem}' for problem in rules_problems(obj['rules'])]
    # 9. no target another workspace's
    for repo in spec.repos:
        owner = next((t.workspace for t in others if t.repo == repo and t.workspace != name), None)
        if owner is not None:
            failures.append(f'repo {repo!r} is a target of the workspace {owner!r}')
    return failures


def _holds_unsafe(text: str) -> bool:
    """R65's item 2: a NUL or a lone surrogate (a code point from U+D800 to U+DFFF)."""
    return any(ord(ch) == 0 or 0xD800 <= ord(ch) <= 0xDFFF for ch in text)


def _unsafe(value: Any, path: str, failures: list[str]) -> None:
    """R65's item 2 at any depth: each key and each text under `path`, one failure each."""
    if isinstance(value, str):
        if _holds_unsafe(value):
            failures.append(f'{path} holds a NUL or a lone surrogate')
    elif isinstance(value, Mapping):
        for key, item in value.items():
            if isinstance(key, str) and _holds_unsafe(key):
                failures.append(f'the key {key!r} in {path} holds a NUL or a lone surrogate')
            _unsafe(item, f'{path}[{key!r}]', failures)
    elif isinstance(value, list | tuple):
        for i, item in enumerate(value):
            _unsafe(item, f'{path}[{i}]', failures)


def _url_problems(url: str) -> list[str]:
    """R65's item 5: `urlsplit`'s scheme `https`, its host a key of `repos.FORGES`, and no user information in the
    authority (an `@`, an empty one included); a URL `urlsplit` refuses is one problem, never a crash."""
    try:
        parts = urlsplit(url)
        host = parts.hostname
    except ValueError:
        return ['does not parse as a URL']
    problems = []
    if parts.scheme != 'https':
        problems.append(f'has the scheme {parts.scheme!r}, not https')
    if (forge := forge_problem(host)) is not None:
        problems.append(forge)
    if '@' in parts.netloc:
        problems.append('holds a user name or a password')
    return problems
