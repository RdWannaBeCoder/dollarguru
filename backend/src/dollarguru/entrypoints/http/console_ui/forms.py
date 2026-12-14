"""The console's generic form layer (docs/specs/M0.8.md §3.7).

A form is a Pydantic input model plus field metadata. `render` hands both to the `form` macro;
`parse` validates posted fields with the same model and returns field-level errors to show
inline. Handlers then call the same application services the `/v1` routes call. Money fields
(ledger milestones) will be parsed as decimal strings into `Money`, never floats.
"""

from __future__ import annotations

import secrets
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from pydantic import BaseModel, ValidationError

IDEMPOTENCY_FIELD = "idempotency_key"


@dataclass(frozen=True, slots=True)
class Field:
    name: str
    label: str
    kind: str = "text"  # text | date | select | checkbox | hidden
    choices: Sequence[tuple[str, str]] = ()
    required: bool = False
    help: str | None = None
    max_length: int | None = None


@dataclass(frozen=True, slots=True)
class FormSpec:
    id: str
    title: str
    action: str
    submit: str
    model: type[BaseModel]
    fields: Sequence[Field]


@dataclass(frozen=True, slots=True)
class FormState:
    spec: FormSpec
    values: Mapping[str, str] = field(default_factory=dict[str, str])
    errors: Mapping[str, str] = field(default_factory=dict[str, str])
    message: str | None = None
    idempotency_key: str = field(default_factory=lambda: secrets.token_urlsafe(24))


def parse(spec: FormSpec, form: Mapping[str, Any]) -> tuple[BaseModel | None, FormState]:
    """Validate posted fields. Blank optional fields count as not sent."""
    values = {f.name: str(form.get(f.name, "")).strip() for f in spec.fields}
    data: dict[str, object] = {}
    for f in spec.fields:
        raw = values[f.name]
        if f.kind == "checkbox":
            data[f.name] = raw in {"on", "true", "1"}
        elif raw:
            data[f.name] = raw
    key = str(form.get(IDEMPOTENCY_FIELD, "")) or secrets.token_urlsafe(24)
    try:
        model = spec.model.model_validate(data)
    except ValidationError as exc:
        errors: dict[str, str] = {}
        for err in exc.errors():
            name = str(err["loc"][0]) if err["loc"] else "__all__"
            errors.setdefault(name, err["msg"])
        return None, FormState(spec, values, errors, idempotency_key=key)
    return model, FormState(spec, values, idempotency_key=key)
