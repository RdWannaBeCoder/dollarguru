from __future__ import annotations

import decimal
from decimal import Decimal

import pytest

from dollarguru.core.currency import CAD, DEFAULT_CURRENCIES, JPY, Currency, CurrencyRegistry
from dollarguru.core.decimals import (
    CONFIDENCE,
    FX_RATE,
    INTEREST_RATE,
    UNIT_PRICE,
    Rounding,
    Scale,
    ensure_fits,
    quantize,
    to_decimal,
)
from dollarguru.core.errors import MoneyError, PrecisionError, UnknownCurrencyError


class TestCurrency:
    @pytest.mark.parametrize("code", ["cad", "CA", "CADD", "C4D", ""])
    def test_bad_codes(self, code: str) -> None:
        with pytest.raises(MoneyError):
            Currency(code, 2)

    @pytest.mark.parametrize("units", [-1, 5, True, 2.0])
    def test_bad_minor_units(self, units: object) -> None:
        with pytest.raises(MoneyError):
            Currency("ABC", units)  # type: ignore[arg-type]

    def test_registry_lookup(self) -> None:
        assert DEFAULT_CURRENCIES["CAD"] is CAD
        assert DEFAULT_CURRENCIES.resolve("JPY") == JPY
        assert "USD" in DEFAULT_CURRENCIES
        assert len(DEFAULT_CURRENCIES) == len(list(DEFAULT_CURRENCIES))
        assert str(CAD) == "CAD"
        with pytest.raises(UnknownCurrencyError):
            DEFAULT_CURRENCIES["XYZ"]
        with pytest.raises(MoneyError):
            DEFAULT_CURRENCIES.resolve("cad")

    def test_registry_rejects_conflicts_but_allows_duplicates(self) -> None:
        assert len(CurrencyRegistry([CAD, Currency("CAD", 2)])) == 1
        with pytest.raises(MoneyError):
            CurrencyRegistry([CAD, Currency("CAD", 3)])


class TestDecimals:
    def test_declared_scales_match_ddl(self) -> None:
        assert (FX_RATE.precision, FX_RATE.scale) == (18, 10)
        assert (UNIT_PRICE.precision, UNIT_PRICE.scale) == (20, 8)
        assert (INTEREST_RATE.precision, INTEREST_RATE.scale) == (9, 6)
        assert (CONFIDENCE.precision, CONFIDENCE.scale) == (4, 3)

    @pytest.mark.parametrize(
        ("value", "expected"),
        [("1.5", Decimal("1.5")), (3, Decimal(3)), (Decimal("2"), Decimal(2))],
    )
    def test_to_decimal(self, value: str | int | Decimal, expected: Decimal) -> None:
        assert to_decimal(value) == expected

    @pytest.mark.parametrize("bad", [0.1, True, None, [1]])
    def test_to_decimal_rejects_non_decimal_types(self, bad: object) -> None:
        with pytest.raises(TypeError):
            to_decimal(bad)  # type: ignore[arg-type]

    @pytest.mark.parametrize("bad", ["x", "nan", "-Infinity"])
    def test_to_decimal_rejects_non_finite(self, bad: str) -> None:
        with pytest.raises(ValueError, match="decimal"):
            to_decimal(bad)

    def test_quantize_named_mode(self) -> None:
        assert quantize(Decimal("1.0000005"), INTEREST_RATE, Rounding.HALF_UP) == Decimal(
            "1.000001"
        )
        assert quantize(Decimal("1.0000005"), INTEREST_RATE, Rounding.HALF_EVEN) == Decimal(
            "1.000000"
        )

    def test_ensure_fits(self) -> None:
        assert ensure_fits(Decimal("1.3650000000000"), FX_RATE) == Decimal("1.365")
        with pytest.raises(PrecisionError):
            ensure_fits(Decimal("1.00000000001"), FX_RATE)
        with pytest.raises(PrecisionError):
            ensure_fits(Decimal("1000"), INTEREST_RATE)  # NUMERIC(9,6) holds at most 999.999999
        assert ensure_fits(Decimal("999.999999"), INTEREST_RATE)
        assert ensure_fits(Decimal(0), CONFIDENCE) == 0
        with pytest.raises(PrecisionError):
            ensure_fits(Decimal("NaN"), FX_RATE)

    def test_quantize_overflow_is_caught(self) -> None:
        with pytest.raises(PrecisionError):
            quantize(Decimal("12345678901"), Scale(10, 0), Rounding.HALF_UP)

    def test_global_context_untouched(self) -> None:
        before = decimal.getcontext().copy()
        quantize(Decimal("1.23456789"), FX_RATE, Rounding.FLOOR)
        assert decimal.getcontext().prec == before.prec
        assert decimal.getcontext().rounding == before.rounding
