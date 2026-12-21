"""Which module of the factory may import which: the table below is the rule's one home, and `src/CLAUDE.md` states
the rule. The process packages and the clients are leaves that nothing imports; what two of them share lives in a flat
module of `factory/`; `contracts` may be imported everywhere. The testing module (`testing`, playbooks R19) is for a
playbook's tests: no row lists it, so no module of the package imports it, and it imports nothing outside the standard
library and the package (no pytest).

A unit is a package directory under `src/shibui_runtime/factory/`, its submodules included, or a module there by its
stem. Every import counts, those inside functions too."""

from __future__ import annotations

import ast
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
FACTORY = ROOT / 'src' / 'shibui_runtime' / 'factory'
PREFIX = 'shibui_runtime.factory'

# each unit and what of the factory it may import, besides itself and `contracts`
ALLOWED: dict[str, frozenset[str]] = {
    'contracts': frozenset(),
    'repos': frozenset(),
    'proc': frozenset(),
    'redact': frozenset(),
    'envfile': frozenset(),
    'storage': frozenset({'redact'}),
    'api_client': frozenset({'api_models'}),
    'api_models': frozenset(),
    'store': frozenset(),
    'template': frozenset(),
    'playbooks': frozenset({'template', 'store', 'repos'}),
    'router': frozenset({'playbooks', 'store', 'proc', 'redact'}),
    # orchestrator D46: the checks the API and the orchestrator share
    'checks': frozenset({'api_models', 'template', 'playbooks', 'repos', 'store'}),
    # orchestrator R65: a workspace's check, which the orchestrator's call and `srt conf check` run (clients D23)
    'workspaces': frozenset({'repos'}),
    'orchestrator': frozenset({'router', 'playbooks', 'store', 'envfile', 'repos', 'checks', 'workspaces'}),
    'api': frozenset({'api_models', 'store', 'playbooks', 'template', 'repos', 'storage', 'checks'}),
    'worker': frozenset({'repos', 'proc', 'redact', 'storage', 'envfile'}),
    'client': frozenset({'api_client', 'api_models', 'router', 'playbooks', 'envfile', 'repos', 'workspaces'}),
    'linear': frozenset({'api_client', 'api_models', 'store'}),  # linear D33: the repos from the API's GET /repos
    'sidecar': frozenset(),  # worker D49: the result sidecar
    # the tools
    'schemas': frozenset(),
    # a workspace playbook's tests (playbooks R19); no row lists it
    'testing': frozenset({'playbooks', 'store', 'workspaces'}),
    # the package's own module: its docstring
    '__init__': frozenset(),
}


def unit_of(path: Path) -> str:
    """The package directory a file is in, or a module's stem."""
    first = path.relative_to(FACTORY).parts[0]
    return first.removesuffix('.py')


def imported_units(node: ast.Import | ast.ImportFrom) -> list[str] | None:
    """The units an import names; None for a relative import, which the rule doesn't place."""
    if isinstance(node, ast.ImportFrom):
        if node.level:
            return None
        if node.module == PREFIX:
            return [alias.name for alias in node.names]
        modules = [node.module or '']
    else:
        modules = [alias.name for alias in node.names]
    return [module.split('.')[2] for module in modules if module.startswith(f'{PREFIX}.')]


def problems() -> list[str]:
    found = []
    sources = sorted(FACTORY.rglob('*.py'))
    assert sources
    for source in sources:
        unit = unit_of(source)
        where = source.relative_to(ROOT)
        if unit not in ALLOWED:
            found.append(f'{where}: unit {unit!r} has no row in the table')
            continue
        allowed = ALLOWED[unit] | {unit, 'contracts'}
        for node in ast.walk(ast.parse(source.read_text())):
            if not isinstance(node, ast.Import | ast.ImportFrom):
                continue
            units = imported_units(node)
            if units is None:
                found.append(f'{where}:{node.lineno}: {ast.unparse(node)} (a relative import)')
                continue
            for target in units:
                if target not in allowed:
                    found.append(f'{where}:{node.lineno}: {ast.unparse(node)} ({unit} may not import {target})')
    return found


def test_each_module_imports_only_what_the_table_allows() -> None:
    found = problems()
    assert not found, '\n'.join(found)


def test_the_testing_module_imports_only_the_standard_library_and_the_package() -> None:
    """playbooks R19."""
    source = FACTORY / 'testing.py'
    found = []
    for node in ast.walk(ast.parse(source.read_text())):
        if isinstance(node, ast.Import):
            names = [alias.name for alias in node.names]
        elif isinstance(node, ast.ImportFrom):
            names = [node.module or '']
        else:
            continue
        found += [
            n
            for n in names
            if n != '__future__' and n.split('.')[0] not in {*sys.stdlib_module_names, 'shibui_runtime'}
        ]
    assert found == []
