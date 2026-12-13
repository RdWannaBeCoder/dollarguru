from __future__ import annotations

import pytest
from pydantic import BaseModel, ValidationError

from dollarguru.core.currency import CAD
from dollarguru.core.money import Money
from dollarguru.core.money_json import MoneyField


class Payment(BaseModel):
    amount: MoneyField


def test_round_trip_as_decimal_string() -> None:
    dto = Payment.model_validate_json('{"amount": {"amount": "26025.00", "currency": "CAD"}}')
    assert dto.amount == Money(2602500, CAD)
    assert dto.model_dump_json() == '{"amount":{"amount":"26025.00","currency":"CAD"}}'
    assert dto.model_dump(mode="json") == {"amount": {"amount": "26025.00", "currency": "CAD"}}


def test_accepts_money_instances() -> None:
    assert Payment(amount=Money(1, CAD)).amount == Money(1, CAD)


@pytest.mark.parametrize(
    "payload",
    [
        '{"amount": {"amount": 12.5, "currency": "CAD"}}',
        '{"amount": {"amount": "12.345", "currency": "CAD"}}',
        '{"amount": {"amount": "1", "currency": "XYZ"}}',
        '{"amount": "12.50"}',
    ],
)
def test_rejects_bad_payloads(payload: str) -> None:
    with pytest.raises(ValidationError):
        Payment.model_validate_json(payload)


def test_json_schema_says_string() -> None:
    schema = Payment.model_json_schema()
    money = schema["properties"]["amount"]
    assert money["properties"]["amount"]["type"] == "string"
    assert money["additionalProperties"] is False
