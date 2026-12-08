"""Generate the JSON Schemas of the factory's contracts into docs/specs/schemas/ (`make schemas`)."""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

from pydantic import TypeAdapter

from shibui_runtime.factory.contracts import Command
from shibui_runtime.factory.contracts import Event
from shibui_runtime.factory.contracts import JobObserved
from shibui_runtime.factory.contracts import JobObservedAnswer
from shibui_runtime.factory.contracts import JobOutcome
from shibui_runtime.factory.contracts import JobSpec
from shibui_runtime.factory.contracts import ResultMessage

ADAPTERS: dict[str, TypeAdapter[Any]] = {
    'job': TypeAdapter(JobSpec),
    'result-message': TypeAdapter(ResultMessage),
    'event': TypeAdapter(Event),
    'command': TypeAdapter(Command),
    'job-observed': TypeAdapter(JobObserved),
    'job-observed-answer': TypeAdapter(JobObservedAnswer),
    'job-outcome': TypeAdapter(JobOutcome),  # contracts D19
}


def render() -> dict[str, str]:
    """File name -> content of every schema file."""
    files = {}
    for name, adapter in ADAPTERS.items():
        schema = {'$schema': 'https://json-schema.org/draft/2020-12/schema', **adapter.json_schema()}
        files[f'{name}.schema.json'] = json.dumps(schema, indent=2, sort_keys=True) + '\n'
    return files


def main() -> None:
    out = Path(sys.argv[1]) if len(sys.argv) > 1 else Path('docs/specs/schemas')
    out.mkdir(parents=True, exist_ok=True)
    for name, content in render().items():
        (out / name).write_text(content)
        print(out / name)


if __name__ == '__main__':
    main()
