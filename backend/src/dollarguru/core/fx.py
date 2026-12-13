"""FX rates and explicit currency conversion (ADR-004, docs/01-domain-model.md §I).

`FxRate(base, quote, rate)` means **1 unit of base = rate units of quote**, the Bank of Canada
Valet convention (series FXUSDCAD: 1 USD = rate CAD). Rates are Decimal at NUMERIC(18,10).

This module never looks a rate up. Choosing "the rate for date X" belongs to the platform
context (M0.5). Every converted figure keeps the rate it used (`Converted.fx`), as docs/01
requires, so a number can always be traced back to its rate, date and source.
"""

from __future__ import annotations

import decimal
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from enum import StrEnum

from dollarguru.core.currency import Currency
from dollarguru.core.decimals import CONTEXT, FX_RATE, Rounding, ensure_fits, quantize, to_decimal
from dollarguru.core.errors import CurrencyMismatchError, FxDateMismatchError, FxError
from dollarguru.core.money import Money


class FxSource(StrEnum):
    """Where a rate came from; matches `fx_rate.source` in docs/schema/001_core.sql."""

    BOC_VALET = "boc_valet"
    PROVIDER = "provider"
    MANUAL = "manual"


@dataclass(frozen=True, slots=True)
class FxRate:
    """1 `base` = `rate` `quote`, as published on `as_of` by `source`.

    `derived_from` is empty for a published rate. For an inverse or a cross rate it holds the
    published rates it was computed from, so the derivation stays auditable.
    """

    base: Currency
    quote: Currency
    as_of: date
    rate: Decimal
    source: FxSource
    derived_from: tuple[FxRate, ...] = ()

    def __post_init__(self) -> None:
        if self.base == self.quote:
            raise FxError(f"an FX rate needs two different currencies, got {self.base.code} twice")
        if not isinstance(self.rate, Decimal):  # pyright: ignore[reportUnnecessaryIsInstance]
            raise TypeError(f"rate must be Decimal, got {type(self.rate).__name__}")
        if not self.rate.is_finite() or self.rate <= 0:
            raise FxError(f"rate must be a positive finite number, got {self.rate}")
        ensure_fits(self.rate, FX_RATE)

    @classmethod
    def published(
        cls, base: Currency, quote: Currency, as_of: date, rate: str | Decimal, source: FxSource
    ) -> FxRate:
        """Build a rate from a published figure. It must already fit NUMERIC(18,10) exactly."""
        return cls(base, quote, as_of, to_decimal(rate), source)

    @property
    def is_derived(self) -> bool:
        return bool(self.derived_from)

    def inverse(self) -> FxRate:
        """quote -> base, rounded half-even to 10 dp. Marked as derived from this rate."""
        with decimal.localcontext(CONTEXT):
            inverted = Decimal(1) / self.rate
        # Cannot underflow: the largest NUMERIC(18,10) rate is < 1e8, so its inverse is > 1e-8.
        # A tiny rate's inverse can overflow the column; quantize raises PrecisionError then.
        rate = quantize(inverted, FX_RATE, Rounding.HALF_EVEN)
        return FxRate(self.quote, self.base, self.as_of, rate, self.source, (self,))


def cross(first: FxRate, second: FxRate) -> FxRate:
    """Chain two rates through their shared currency: A->B then B->C gives A->C.

    BoC publishes every rate against CAD, so USD->EUR is (USD->CAD) then (CAD->EUR), where the
    second leg is usually `eur_cad.inverse()`. Both legs must be for the same date. The result
    is rounded half-even to 10 dp and records both legs in `derived_from`. Both legs must come
    from the same source.
    """
    if first.quote != second.base:
        raise CurrencyMismatchError(
            f"cannot chain {first.base.code}->{first.quote.code} with "
            f"{second.base.code}->{second.quote.code}"
        )
    if first.as_of != second.as_of:
        raise FxDateMismatchError(
            f"cross rate legs have different dates: {first.as_of} and {second.as_of}"
        )
    with decimal.localcontext(CONTEXT):
        product = first.rate * second.rate
    rate = quantize(product, FX_RATE, Rounding.HALF_EVEN)
    if rate == 0:
        raise FxError("cross rate underflows NUMERIC(18,10)")
    if first.source != second.source:
        # A cross rate labelled with one source would misstate where half of it came from.
        raise FxError(f"cross rate legs have different sources: {first.source}, {second.source}")
    return FxRate(first.base, second.quote, first.as_of, rate, first.source, (first, second))


@dataclass(frozen=True, slots=True)
class Converted:
    """A converted amount together with the original and the exact rate used."""

    original: Money
    result: Money
    fx: FxRate


def convert(money: Money, fx: FxRate, rounding: Rounding) -> Converted:
    """Convert `money` from `fx.base` to `fx.quote`, rounding once into quote minor units.

    The product is computed exactly in Decimal; the only rounding is the final one, so with a
    HALF_* mode the result is within 0.5 minor unit of the exact value. INV-02 (transfer legs
    net to zero within 1 minor unit per FX leg) relies on that bound.
    """
    if money.currency != fx.base:
        raise CurrencyMismatchError(
            f"cannot convert {money.currency.code} with a {fx.base.code}->{fx.quote.code} rate"
        )
    with decimal.localcontext(CONTEXT):
        exact_quote_minor = (money.to_decimal() * fx.rate).scaleb(fx.quote.minor_units)
        minor = int(exact_quote_minor.to_integral_value(rounding=rounding.decimal_mode))
    return Converted(money, Money(minor, fx.quote), fx)
