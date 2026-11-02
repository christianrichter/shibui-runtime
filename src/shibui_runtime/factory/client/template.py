"""The default template for a plain prompt (clients D5): read-only, the result `{"answer": string}`, effort medium,
30 minutes, 50 turns."""

from __future__ import annotations

from typing import Any

DEFAULT_TEMPLATE: dict[str, Any] = {
    'ref': 'master',
    'result_schema': {
        'type': 'object',
        'properties': {'answer': {'type': 'string', 'description': 'The answer to the prompt, in Markdown.'}},
        'required': ['answer'],
        'additionalProperties': False,
    },
    'tools': {'disallowed_tools': ['Edit', 'Write', 'NotebookEdit']},
    'effort': 'medium',
    'limits': {'timeout_s': 1800, 'max_turns': 50},
}


def default_template(repo: str, prompt: str) -> dict[str, Any]:
    return {**DEFAULT_TEMPLATE, 'repo': repo, 'prompt': prompt}
