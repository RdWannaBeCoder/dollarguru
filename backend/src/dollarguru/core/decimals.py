"""Decimal helpers: declared scales, explicit rounding, no floats.

ADR-004: rates, FX and prices are `Decimal` stored as `NUMERIC(p, s)` with a declared scale per
field. Rounding happens only at defined boundaries and every boundary names its mode. That is
why `Rounding` has no default anywhere in this package.

All arithmetic here runs in a local decimal context, so results never depend on (or change)
the process-wide `decimal` context.
"""

from __future__ import annotations

import decimal
from dataclasses import dataclass
from decimal import Decimal
from enum import StrEnum

from dollarguru.core.errors import PrecisionError

# 38 digits covers NUMERIC(20,8) * NUMERIC(18,10) products and BIGINT amounts with room to spare.
PRECISION = 38

CONTEXT = decimal.Context(
    prec=PRECISION,
    # Only for inexact intermediate results; every rounding boundary names its own mode.
    rounding=decimal.ROUND_HALF_EVEN,
    traps=[decimal.InvalidOperation, decimal.DivisionByZero, decimal.Overflow],
)


class Rounding(StrEnum):
    """Rounding modes. Each engine declares which one it uses at each boundary."""

    HALF_UP = "half_up"  # CRA convention: tax rounded to the cent, half away from zero
    HALF_EVEN = "half_even"  # banker's rounding
    DOWN = "down"  # toward zero
    UP = "up"  # away from zero
    FLOOR = "floor"  # toward -infinity
    CEILING = "ceiling"  # toward +infinity

    @property
    def decimal_mode(self) -> str:
        return _MODES[self]


_MODES: dict[Rounding, str] = {
    Rounding.HALF_UP: decimal.ROUND_HALF_UP,
    Rounding.HALF_EVEN: decimal.ROUND_HALF_EVEN,
    Rounding.DOWN: decimal.ROUND_DOWN,
    Rounding.UP: decimal.ROUND_UP,
    Rounding.FLOOR: decimal.ROUND_FLOOR,
    Rounding.CEILING: decimal.ROUND_CEILING,
}


@dataclass(frozen=True, slots=True)
class Scale:
    """A PostgreSQL NUMERIC(precision, scale) declaration."""

    precision: int
    scale: int

    @property
    def exponent(self) -> Decimal:
        return Decimal(1).scaleb(-self.scale)

    @property
    def max_integer_digits(self) -> int:
        return self.precision - self.scale


# Declared scales, matching docs/schema/001_core.sql and docs/01-domain-model.md.
FX_RATE = Scale(18, 10)
UNIT_PRICE = Scale(20, 8)
QUANTITY = Scale(20, 8)
INTEREST_RATE = Scale(9, 6)
CONFIDENCE = Scale(4, 3)


def to_decimal(value: str | int | Decimal) -> Decimal:
    """Build a Decimal from str, int or Decimal. Floats (and bools) are refused."""
    if isinstance(value, bool) or not isinstance(value, str | int | Decimal):  # pyright: ignore[reportUnnecessaryIsInstance]
        raise TypeError(f"expected str, int or Decimal, got {type(value).__name__}")
    with decimal.localcontext(CONTEXT):
        try:
            result = Decimal(value.strip()) if isinstance(value, str) else Decimal(value)
        except decimal.InvalidOperation:
            raise ValueError(f"not a decimal number: {value!r}") from None
    if not result.is_finite():
        raise ValueError(f"decimal must be finite, got {value!r}")
    return result


def quantize(value: Decimal, scale: Scale, rounding: Rounding) -> Decimal:
    """Round `value` to `scale` with the named mode, and check it fits the column."""
    with decimal.localcontext(CONTEXT):
        result = value.quantize(scale.exponent, rounding=rounding.decimal_mode)
    ensure_fits(result, scale)
    return result


def ensure_fits(value: Decimal, scale: Scale) -> Decimal:
    """Raise PrecisionError unless `value` fits NUMERIC(precision, scale) exactly, unrounded."""
    if not value.is_finite():
        raise PrecisionError(f"{value} is not finite")
    exponent = value.as_tuple().exponent
    if (
        isinstance(exponent, int)
        and -exponent > scale.scale
        and value != value.quantize(scale.exponent, context=CONTEXT)
    ):
        raise PrecisionError(f"{value} has more than {scale.scale} decimal places")
    if value.adjusted() >= scale.max_integer_digits and value != 0:
        raise PrecisionError(
            f"{value} has more than {scale.max_integer_digits} integer digits "
            f"for NUMERIC({scale.precision},{scale.scale})"
        )
    return value
