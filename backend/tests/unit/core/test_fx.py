from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest

from dollarguru.core.currency import CAD, EUR, JPY, USD
from dollarguru.core.decimals import Rounding
from dollarguru.core.errors import (
    CurrencyMismatchError,
    FxDateMismatchError,
    FxError,
    PrecisionError,
)
from dollarguru.core.fx import FxRate, FxSource, convert, cross
from dollarguru.core.money import Money

DAY = date(2026, 12, 11)
USDCAD = FxRate.published(USD, CAD, DAY, "1.3650", FxSource.BOC_VALET)
EURCAD = FxRate.published(EUR, CAD, DAY, "1.4800", FxSource.BOC_VALET)


class TestFxRate:
    def test_published(self) -> None:
        assert USDCAD.rate == Decimal("1.3650")
        assert not USDCAD.is_derived

    @pytest.mark.parametrize("rate", ["0", "-1.2"])
    def test_rate_must_be_positive(self, rate: str) -> None:
        with pytest.raises(FxError):
            FxRate.published(USD, CAD, DAY, rate, FxSource.MANUAL)

    def test_rate_must_fit_numeric_18_10(self) -> None:
        with pytest.raises(PrecisionError):
            FxRate.published(USD, CAD, DAY, "1.36500000001", FxSource.MANUAL)
        with pytest.raises(PrecisionError):
            FxRate.published(USD, CAD, DAY, "123456789", FxSource.MANUAL)

    def test_rate_must_be_decimal(self) -> None:
        with pytest.raises(TypeError):
            FxRate(USD, CAD, DAY, 1.365, FxSource.MANUAL)  # type: ignore[arg-type]

    def test_needs_two_currencies(self) -> None:
        with pytest.raises(FxError):
            FxRate.published(CAD, CAD, DAY, "1", FxSource.MANUAL)

    def test_inverse(self) -> None:
        inv = USDCAD.inverse()
        assert (inv.base, inv.quote, inv.as_of, inv.source) == (CAD, USD, DAY, FxSource.BOC_VALET)
        assert inv.rate == Decimal("0.7326007326")
        assert inv.derived_from == (USDCAD,)
        assert inv.is_derived

    def test_inverse_at_the_column_limits(self) -> None:
        huge = FxRate.published(USD, JPY, DAY, "99999999", FxSource.MANUAL)
        assert huge.inverse().rate == Decimal("0.0000000100")
        tiny = FxRate.published(JPY, USD, DAY, "0.0000000099", FxSource.MANUAL)
        with pytest.raises(PrecisionError):
            tiny.inverse()  # 101010101.01... does not fit NUMERIC(18,10)


class TestCross:
    def test_usd_to_eur_through_cad(self) -> None:
        usdeur = cross(USDCAD, EURCAD.inverse())
        assert (usdeur.base, usdeur.quote) == (USD, EUR)
        # 1.3650 * 0.6756756757 = 0.92229729733..., half-even to 10 dp
        assert usdeur.rate == Decimal("0.9222972973")
        assert usdeur.derived_from == (USDCAD, EURCAD.inverse())

    def test_legs_must_chain(self) -> None:
        with pytest.raises(CurrencyMismatchError):
            cross(USDCAD, EURCAD)

    def test_legs_must_share_a_date(self) -> None:
        other_day = FxRate.published(CAD, EUR, date(2026, 12, 10), "0.67", FxSource.BOC_VALET)
        with pytest.raises(FxDateMismatchError):
            cross(USDCAD, other_day)

    def test_legs_must_share_a_source(self) -> None:
        manual = FxRate.published(CAD, EUR, DAY, "0.67", FxSource.MANUAL)
        with pytest.raises(FxError):
            cross(USDCAD, manual)

    def test_cross_underflow(self) -> None:
        a = FxRate.published(USD, CAD, DAY, "0.0000100000", FxSource.MANUAL)
        b = FxRate.published(CAD, EUR, DAY, "0.0000010000", FxSource.MANUAL)
        with pytest.raises(FxError):
            cross(a, b)

    def test_cross_rate_cannot_equal_base(self) -> None:
        with pytest.raises(FxError):
            cross(USDCAD, USDCAD.inverse())


class TestConvert:
    def test_usd_to_cad(self) -> None:
        result = convert(Money.of("100.00", USD), USDCAD, Rounding.HALF_UP)
        assert result.result == Money.of("136.50", CAD)
        assert result.original == Money.of("100.00", USD)
        assert result.fx is USDCAD

    def test_rounds_once_with_named_mode(self) -> None:
        # 0.01 USD * 1.3650 = 0.01365 CAD = 1.365 cents
        assert convert(Money(1, USD), USDCAD, Rounding.HALF_UP).result == Money(1, CAD)
        assert convert(Money(1, USD), USDCAD, Rounding.CEILING).result == Money(2, CAD)

    def test_zero_decimal_quote_currency(self) -> None:
        usdjpy = FxRate.published(USD, JPY, DAY, "152.37", FxSource.PROVIDER)
        assert convert(Money.of("10.00", USD), usdjpy, Rounding.HALF_EVEN).result == Money(
            1524, JPY
        )

    def test_wrong_base_currency(self) -> None:
        with pytest.raises(CurrencyMismatchError):
            convert(Money.of("1", CAD), USDCAD, Rounding.HALF_UP)
