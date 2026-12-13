from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta, timezone
from decimal import Decimal

import pytest
from pydantic import BaseModel

from dollarguru.core.currency import CAD, USD
from dollarguru.core.engine import EngineResult
from dollarguru.core.hashing import canonical_json, inputs_hash
from dollarguru.core.money import Money
from dollarguru.core.provenance import Certainty


@dataclass(frozen=True)
class Inputs:
    amount: Money
    rate: Decimal


class Model(BaseModel):
    n: int


def test_hash_format_and_stability() -> None:
    h = inputs_hash({"a": 1, "b": [Decimal("1.5"), None, True]})
    assert h.startswith("sha256:")
    assert len(h) == len("sha256:") + 64
    assert h == inputs_hash({"b": [Decimal("1.5"), None, True], "a": 1})


def test_types_are_tagged_so_they_do_not_collide() -> None:
    values: list[object] = [
        "1",
        1,
        Decimal(1),
        True,
        Money(1, CAD),
        Money(1, USD),
        CAD,
        Certainty.VERIFIED,
        "verified",
        date(2026, 1, 1),
        "2026-01-01",
    ]
    assert len({inputs_hash(v) for v in values}) == len(values)


def test_decimal_scale_is_significant() -> None:
    # Decided in the M0.2 spec, Q4: a different stored scale is a different input.
    assert inputs_hash(Decimal("1.10")) != inputs_hash(Decimal("1.1"))


def test_datetimes_hash_as_utc_instants() -> None:
    est = datetime(2026, 12, 11, 9, 0, tzinfo=timezone(timedelta(hours=-5)))
    assert inputs_hash(est) == inputs_hash(datetime(2026, 12, 11, 14, 0, tzinfo=UTC))


def test_supported_containers() -> None:
    value = {
        "dc": Inputs(Money(5, CAD), Decimal("0.1")),
        "model": Model(n=3),
        "tuple": (1, 2),
        "set": {3, 1, 2},
        "frozen": frozenset({"b", "a"}),
        "id": uuid.UUID(int=1),
    }
    text = canonical_json(value)
    assert '"$set":[1,2,3]' in text
    assert '"$type":"Inputs"' in text
    assert canonical_json((1, 2)) == canonical_json([1, 2])


@pytest.mark.parametrize("bad", [0.1, {1: "x"}, object(), Decimal("NaN"), Inputs])
def test_rejects_unsupported_inputs(bad: object) -> None:
    with pytest.raises((TypeError, ValueError)):
        inputs_hash(bad)


def test_engine_result() -> None:
    inputs = Inputs(Money(100, CAD), Decimal("0.05"))
    result = EngineResult.of(Money(5, CAD), engine_version="demo@1", inputs=inputs)
    assert result.value == Money(5, CAD)
    assert result.engine_version == "demo@1"
    assert result.inputs_hash == inputs_hash(inputs)
    with pytest.raises(ValueError, match="engine_version"):
        EngineResult.of(1, engine_version="", inputs=inputs)
