"""The router's decision (docs/specs/orchestrator.md D23, R24): its model, whose JSON Schema is the call's
`--json-schema`. One flat object: `action` and `reason` always, and the fields of the action it picks; fields another
action uses are ignored."""

from __future__ import annotations

import json
from typing import Any
from typing import Literal
from typing import Self
from uuid import UUID

from pydantic import BaseModel
from pydantic import ConfigDict
from pydantic import Field
from pydantic import ValidationError
from pydantic import model_validator

Action = Literal['start_job', 'ask_user', 'complete', 'fail']


# orchestrator R24, R31. The docstring is the schema's `description` (decision_schema), which reaches the model: it is
# written for the router and names no requirement.
class Decision(BaseModel):
    """The next step of the task: `action` and `reason`, and the fields of that action. `source_job` and
    `approve_job` are a job's full ID, as the input's history gives it."""

    model_config = ConfigDict(extra='forbid', frozen=True)

    action: Action = Field(
        description='start_job: start a job of a template; ask_user: ask Christian and wait; complete: the task is '
        'done; fail: the task failed.'
    )
    reason: str = Field(
        min_length=1, description='Why: the rule of the playbook you applied, and what in the input led to it.'
    )
    template: str | None = Field(
        default=None, description="start_job: the template to start, one of the playbook's templates."
    )
    params: dict[str, Any] = Field(
        default_factory=dict, description="start_job: the template's parameters, valid against its `params` schema."
    )
    source_job: UUID | None = Field(
        default=None,
        description='start_job of a template whose session is a fork: the full ID of the ended job whose session it '
        'forks.',
    )
    notes: str | None = Field(
        default=None,
        description='start_job: notes for the job, appended to its prompt in a section of their own; the only way your '
        'own words reach a job.',
    )
    question: str | None = Field(default=None, description='ask_user: the question for Christian.')
    approve_job: UUID | None = Field(
        default=None,
        description='ask_user, when the question asks Christian to approve a job: its full ID; /approve then approves '
        'that job.',
    )
    at_limit: bool = Field(
        default=False,
        description="ask_user, when you ask because a limit in `task.left` has been reached: true. Christian's reply "
        'then starts a new stint with fresh limits.',
    )
    summary: str | None = Field(default=None, description='complete: the summary for the MR (and Linear, later).')

    @model_validator(mode='after')
    def _fields_of_the_action(self) -> Self:
        needed = {'start_job': 'template', 'ask_user': 'question', 'complete': 'summary'}.get(self.action)
        if needed is not None and not (getattr(self, needed) or '').strip():
            raise ValueError(f'{self.action} needs `{needed}`')
        return self


def decision_schema() -> dict[str, Any]:
    """The call's `--json-schema` (R24, R32): the model's schema, its `$defs` and titles left out."""
    schema = Decision.model_json_schema()
    schema.pop('title', None)
    for prop in schema['properties'].values():
        prop.pop('title', None)
        prop.pop('default', None)
    return schema


DECISION_SCHEMA_JSON = json.dumps(decision_schema(), separators=(',', ':'))


def parse_decision(output: Any) -> tuple[Decision | None, str | None]:
    """Guard 1's second half (R33.1): the call's `structured_output` as a Decision, or what's wrong with it."""
    try:
        return Decision.model_validate(output), None
    except ValidationError as e:
        problems = '; '.join(f'{".".join(map(str, err["loc"])) or "(decision)"}: {err["msg"]}' for err in e.errors())
        return None, f'the decision does not validate: {problems}'
