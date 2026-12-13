"""Pydantic field type for Money: `{"amount": "123.45", "currency": "CAD"}` (docs/02 §5).

Use `MoneyField` in DTOs. Input amounts must be decimal strings; JSON numbers are rejected so a
float can never sneak in through the API.
"""

from __future__ import annotations

from typing import Annotated, Any

from pydantic import PlainSerializer, PlainValidator, WithJsonSchema

from dollarguru.core.money import Money


def _validate(value: Any) -> Money:
    if isinstance(value, Money):
        return value
    # Pydantic only turns ValueError into a ValidationError, so type problems are re-raised as one.
    if not isinstance(value, dict):
        raise ValueError("money must be an object with amount and currency")
    try:
        return Money.from_json(value)  # pyright: ignore[reportUnknownArgumentType]
    except TypeError as exc:
        raise ValueError(str(exc)) from exc


def _serialize(value: Money) -> dict[str, str]:
    return value.to_json()


MONEY_JSON_SCHEMA: dict[str, Any] = {
    "type": "object",
    "title": "Money",
    "properties": {
        "amount": {
            "type": "string",
            "pattern": r"^-?\d+(\.\d+)?$",
            "description": "Decimal string in major units, at most the currency's minor units.",
            "examples": ["123.45"],
        },
        "currency": {"type": "string", "pattern": "^[A-Z]{3}$", "examples": ["CAD"]},
    },
    "required": ["amount", "currency"],
    "additionalProperties": False,
}

MoneyField = Annotated[
    Money,
    PlainValidator(_validate),
    PlainSerializer(_serialize, return_type=dict[str, str]),
    WithJsonSchema(MONEY_JSON_SCHEMA),
]
