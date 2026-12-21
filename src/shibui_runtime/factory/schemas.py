"""Generate the JSON Schemas of the factory's contracts into docs/specs/schemas/ (`make schemas`), and remove the
schema files of the contracts that went (contracts D3)."""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

from pydantic import TypeAdapter

from shibui_runtime.factory.contracts import Event
from shibui_runtime.factory.contracts import JobObserved
from shibui_runtime.factory.contracts import JobObservedAnswer
from shibui_runtime.factory.contracts import JobOutcome
from shibui_runtime.factory.contracts import JobSpec
from shibui_runtime.factory.contracts import PlaybookAnswer
from shibui_runtime.factory.contracts import PlaybookObserved
from shibui_runtime.factory.contracts import RunAnswer
from shibui_runtime.factory.contracts import RunObserved
from shibui_runtime.factory.contracts import WorkspaceAnswer
from shibui_runtime.factory.contracts import WorkspaceObserved

ADAPTERS: dict[str, TypeAdapter[Any]] = {
    'job': TypeAdapter(JobSpec),
    'event': TypeAdapter(Event),
    'job-observed': TypeAdapter(JobObserved),
    'job-observed-answer': TypeAdapter(JobObservedAnswer),
    'job-outcome': TypeAdapter(JobOutcome),  # contracts D19
    'run-observed': TypeAdapter(RunObserved),  # contracts R22, D25
    'run-answer': TypeAdapter(RunAnswer),
    'playbook-observed': TypeAdapter(PlaybookObserved),  # contracts R23, D30
    'playbook-answer': TypeAdapter(PlaybookAnswer),
    'workspace-observed': TypeAdapter(WorkspaceObserved),  # contracts R24, D35
    'workspace-answer': TypeAdapter(WorkspaceAnswer),
}


def render() -> dict[str, str]:
    """File name -> content of every schema file."""
    files = {}
    for name, adapter in ADAPTERS.items():
        schema = {'$schema': 'https://json-schema.org/draft/2020-12/schema', **adapter.json_schema()}
        files[f'{name}.schema.json'] = json.dumps(schema, indent=2, sort_keys=True) + '\n'
    return files


def write(out: Path) -> None:
    """Every schema file into `out`, and a schema file there that `render` no longer gives removed."""
    out.mkdir(parents=True, exist_ok=True)
    files = render()
    for name, content in files.items():
        (out / name).write_text(content)
        print(out / name)
    for stale in sorted({p.name for p in out.glob('*.schema.json')} - set(files)):
        (out / stale).unlink()
        print(f'{out / stale} removed')


def main() -> None:
    write(Path(sys.argv[1]) if len(sys.argv) > 1 else Path('docs/specs/schemas'))


if __name__ == '__main__':
    main()
