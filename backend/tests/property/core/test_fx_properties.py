from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest
from hypothesis import given

from dollarguru.core.currency import CAD, EUR, JPY, USD
from dollarguru.core.decimals import FX_RATE, Rounding, ensure_fits, quantize
from dollarguru.core.errors import FxError, PrecisionError
from dollarguru.core.fx import FxRate, FxSource, convert, cross
from dollarguru.core.money import Money
from support.strategies import ALL_MODES, FX_RATES, HALF_MODES, fx_rate, money

pytestmark = pytest.mark.property


def exact_quote_minor(m: Money, fx: FxRate) -> Decimal:
    return m.to_decimal() * fx.rate * Decimal(10) ** fx.quote.minor_units


@given(money(USD), fx_rate(USD, CAD), HALF_MODES)
def test_half_rounding_error_is_at_most_half_a_minor_unit(
    m: Money, fx: FxRate, mode: Rounding
) -> None:
    # The bound INV-02 (transfer legs net within 1 minor unit per FX leg) relies on.
    result = convert(m, fx, mode).result
    assert abs(Decimal(result.amount_minor) - exact_quote_minor(m, fx)) <= Decimal("0.5")


@given(money(USD), fx_rate(USD, JPY), ALL_MODES)
def test_any_rounding_error_is_below_one_minor_unit(m: Money, fx: FxRate, mode: Rounding) -> None:
    result = convert(m, fx, mode).result
    assert result.currency == JPY
    assert abs(Decimal(result.amount_minor) - exact_quote_minor(m, fx)) < 1


@given(money(USD), fx_rate(USD, CAD))
def test_conversion_keeps_sign_and_the_rate(m: Money, fx: FxRate) -> None:
    converted = convert(m, fx, Rounding.HALF_EVEN)
    assert converted.fx == fx
    assert converted.original == m
    if m.is_zero():
        assert converted.result.is_zero()
    else:
        assert not (m.is_positive() and converted.result.is_negative())
        assert not (m.is_negative() and converted.result.is_positive())


@given(money(USD), fx_rate(USD, CAD))
def test_round_trip_error_is_bounded(m: Money, fx: FxRate) -> None:
    """USD -> CAD -> USD comes back within a documented bound, not exactly.

    Error sources: rounding to CAD cents (<= 0.5 CAD minor = 0.5/rate USD minor), the inverse
    rate rounded to 10 dp (relative error <= 0.5e-10 * inverse / inverse), and the final
    rounding (<= 0.5 USD minor).
    """
    back = convert(convert(m, fx, Rounding.HALF_EVEN).result, fx.inverse(), Rounding.HALF_EVEN)
    inverse_rel_error = Decimal("0.5e-10") / fx.inverse().rate
    bound = (
        Decimal("0.5") / fx.rate
        + Decimal("0.5")
        + abs(Decimal(m.amount_minor)) * inverse_rel_error
        + Decimal("0.5") * inverse_rel_error
    )
    assert abs(back.result.amount_minor - m.amount_minor) <= bound


@given(FX_RATES)
def test_inverse_fits_and_is_close(rate: Decimal) -> None:
    fx = FxRate(USD, CAD, date(2026, 12, 11), rate, FxSource.BOC_VALET)
    inv = fx.inverse()
    ensure_fits(inv.rate, FX_RATE)
    assert abs(inv.rate - 1 / rate) <= Decimal("0.5e-10")


@given(fx_rate(USD, CAD), fx_rate(CAD, EUR))
def test_cross_equals_product_rounded(a: FxRate, b: FxRate) -> None:
    product = a.rate * b.rate
    if product >= Decimal(10) ** FX_RATE.max_integer_digits:
        with pytest.raises(PrecisionError):
            cross(a, b)
        return
    if quantize(product, FX_RATE, Rounding.HALF_EVEN) == 0:
        with pytest.raises(FxError):
            cross(a, b)
        return
    c = cross(a, b)
    assert (c.base, c.quote) == (USD, EUR)
    assert c.rate == quantize(product, FX_RATE, Rounding.HALF_EVEN)
