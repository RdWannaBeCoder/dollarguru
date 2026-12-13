"""Money: an exact amount in integer minor units of one currency (ADR-004).

Rules this type enforces:
- The amount is an `int` of minor units (cents for CAD). Floats, bools and Decimals are refused.
- Amounts fit PostgreSQL BIGINT, so whatever Python accepts the database can store.
- Arithmetic and ordering only work within one currency. Crossing currencies needs an explicit
  `FxRate` (see `dollarguru.core.fx.convert`).
- Anything that could produce a fraction of a minor unit (`scale`, `Money.of` with extra
  decimals) requires the caller to name a `Rounding` mode.
- `allocate` splits an amount so the parts always sum exactly to the whole (INV-01).
"""

from __future__ import annotations

import decimal
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from decimal import Decimal
from typing import Any, Self

from dollarguru.core.currency import DEFAULT_CURRENCIES, Currency
from dollarguru.core.decimals import CONTEXT, Rounding, to_decimal
from dollarguru.core.errors import (
    CurrencyMismatchError,
    MoneyError,
    MoneyOverflowError,
    PrecisionError,
)

BIGINT_MIN = -(2**63)
BIGINT_MAX = 2**63 - 1


@dataclass(frozen=True, slots=True, order=False)
class Money:
    """An immutable amount of one currency, in integer minor units."""

    amount_minor: int
    currency: Currency

    def __post_init__(self) -> None:
        if type(self.amount_minor) is not int:
            raise TypeError(
                f"amount_minor must be int, got {type(self.amount_minor).__name__}; "
                "use Money.of() to parse a decimal amount"
            )
        if not isinstance(self.currency, Currency):  # pyright: ignore[reportUnnecessaryIsInstance]
            raise TypeError(f"currency must be a Currency, got {type(self.currency).__name__}")
        if not BIGINT_MIN <= self.amount_minor <= BIGINT_MAX:
            raise MoneyOverflowError("amount does not fit a BIGINT column")

    # ------------------------------------------------------------------ construction

    @classmethod
    def zero(cls, currency: Currency) -> Self:
        return cls(0, currency)

    @classmethod
    def of(
        cls, value: str | int | Decimal, currency: Currency, rounding: Rounding | None = None
    ) -> Self:
        """Parse a major-unit amount such as "123.45".

        With `rounding=None`, a value with more decimals than the currency has raises
        `PrecisionError`, so "12.345 CAD" is never silently turned into 12.35.
        """
        major = to_decimal(value)
        with decimal.localcontext(CONTEXT):
            minor = major.scaleb(currency.minor_units)
            if minor != minor.to_integral_value():
                if rounding is None:
                    raise PrecisionError(
                        f"{value} has more than {currency.minor_units} decimals for "
                        f"{currency.code}; pass a Rounding to round it"
                    )
                minor = minor.to_integral_value(rounding=rounding.decimal_mode)
            return cls(int(minor), currency)

    # ------------------------------------------------------------------ views

    def to_decimal(self) -> Decimal:
        """The major-unit amount at the currency's exact scale, e.g. Decimal("123.45")."""
        with decimal.localcontext(CONTEXT):
            return Decimal(self.amount_minor).scaleb(-self.currency.minor_units)

    def __str__(self) -> str:
        return f"{self.to_decimal()} {self.currency.code}"

    def __repr__(self) -> str:
        return f"Money({self.to_decimal()!s}, {self.currency.code})"

    def is_zero(self) -> bool:
        return self.amount_minor == 0

    def is_negative(self) -> bool:
        return self.amount_minor < 0

    def is_positive(self) -> bool:
        return self.amount_minor > 0

    # ------------------------------------------------------------------ arithmetic

    def _same(self, other: object, op: str) -> Money:
        if not isinstance(other, Money):
            raise TypeError(f"cannot {op} Money and {type(other).__name__}")
        if other.currency != self.currency:
            raise CurrencyMismatchError(
                f"cannot {op} {self.currency.code} and {other.currency.code} without an FxRate"
            )
        return other

    def __add__(self, other: Money) -> Money:
        return Money(self.amount_minor + self._same(other, "add").amount_minor, self.currency)

    def __sub__(self, other: Money) -> Money:
        return Money(self.amount_minor - self._same(other, "subtract").amount_minor, self.currency)

    def __neg__(self) -> Money:
        return Money(-self.amount_minor, self.currency)

    def __pos__(self) -> Money:
        return self

    def __abs__(self) -> Money:
        return Money(abs(self.amount_minor), self.currency)

    def __mul__(self, factor: int) -> Money:
        # Only exact integer multiples. A Decimal factor needs a rounding decision: use scale().
        if type(factor) is not int:
            raise TypeError("Money can only be multiplied by int; use scale() for Decimal factors")
        return Money(self.amount_minor * factor, self.currency)

    __rmul__ = __mul__

    def scale(self, factor: Decimal | int | str, rounding: Rounding) -> Money:
        """Multiply by an exact Decimal factor (a rate, a share) and round once to minor units."""
        exact = to_decimal(factor)
        with decimal.localcontext(CONTEXT):
            product = Decimal(self.amount_minor) * exact
            minor = int(product.to_integral_value(rounding=rounding.decimal_mode))
        return Money(minor, self.currency)

    # ------------------------------------------------------------------ ordering

    def __lt__(self, other: Money) -> bool:
        return self.amount_minor < self._same(other, "compare").amount_minor

    def __le__(self, other: Money) -> bool:
        return self.amount_minor <= self._same(other, "compare").amount_minor

    def __gt__(self, other: Money) -> bool:
        return self.amount_minor > self._same(other, "compare").amount_minor

    def __ge__(self, other: Money) -> bool:
        return self.amount_minor >= self._same(other, "compare").amount_minor

    # ------------------------------------------------------------------ allocation

    def allocate(self, weights: Sequence[int | Decimal]) -> list[Money]:
        """Split into parts proportional to `weights` that sum exactly to `self` (INV-01).

        Largest-remainder method on the absolute amount: each part first gets the floor of its
        exact share, then the leftover minor units go one each to the parts with the largest
        remainders, earlier positions first on ties. Every part is therefore within one minor
        unit of its exact share and the result is deterministic. A negative amount is split as
        its absolute value and negated, so allocation is symmetric around zero.
        """
        if not weights:
            raise MoneyError("allocate needs at least one weight")
        exact_weights = [to_decimal(w) for w in weights]
        if any(w < 0 for w in exact_weights):
            raise MoneyError("allocation weights must be non-negative")
        with decimal.localcontext(CONTEXT):
            total = sum(exact_weights, Decimal(0))
            if total == 0:
                raise MoneyError("allocation weights must not all be zero")
            magnitude = abs(self.amount_minor)
            shares = [Decimal(magnitude) * w / total for w in exact_weights]
            floors = [int(s.to_integral_value(rounding=decimal.ROUND_FLOOR)) for s in shares]
            remainders = [s - f for s, f in zip(shares, floors, strict=True)]
        leftover = magnitude - sum(floors)
        order = sorted(range(len(shares)), key=lambda i: (-remainders[i], i))
        for i in order[:leftover]:
            floors[i] += 1
        sign = -1 if self.amount_minor < 0 else 1
        return [Money(sign * part, self.currency) for part in floors]

    # ------------------------------------------------------------------ JSON

    def to_json(self) -> dict[str, str]:
        """`{"amount": "123.45", "currency": "CAD"}`: a decimal string, never a JSON number."""
        return {"amount": str(self.to_decimal()), "currency": self.currency.code}

    @classmethod
    def from_json(
        cls, data: Mapping[str, Any], registry: Mapping[str, Currency] = DEFAULT_CURRENCIES
    ) -> Self:
        """Parse the JSON form. The amount must be a string with at most the currency's decimals."""
        if set(data) != {"amount", "currency"}:
            raise MoneyError('money JSON must have exactly "amount" and "currency"')
        amount, code = data["amount"], data["currency"]
        if not isinstance(amount, str):
            raise TypeError("money amount must be a decimal string, not a JSON number")
        if not isinstance(code, str):
            raise TypeError("money currency must be a string")
        return cls.of(amount, registry[code])


def sum_money(amounts: Iterable[Money], currency: Currency) -> Money:
    """Sum amounts that must all be in `currency`; an empty iterable sums to zero."""
    total = Money.zero(currency)
    for amount in amounts:
        total += amount
    return total
