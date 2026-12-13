from __future__ import annotations

from decimal import Decimal

import pytest

from dollarguru.core.currency import CAD, DEFAULT_CURRENCIES, JPY, KWD, USD, Currency
from dollarguru.core.decimals import Rounding
from dollarguru.core.errors import (
    CurrencyMismatchError,
    DomainError,
    MoneyError,
    MoneyOverflowError,
    PrecisionError,
    UnknownCurrencyError,
)
from dollarguru.core.money import BIGINT_MAX, BIGINT_MIN, Money, sum_money


def cad(text: str) -> Money:
    return Money.of(text, CAD)


class TestConstruction:
    def test_holds_integer_minor_units(self) -> None:
        m = Money(12345, CAD)
        assert m.amount_minor == 12345
        assert m.to_decimal() == Decimal("123.45")
        assert str(m) == "123.45 CAD"
        assert repr(m) == "Money(123.45, CAD)"

    @pytest.mark.parametrize("bad", [1.5, 1.0, True, Decimal(1), "100"])
    def test_rejects_non_int_amounts(self, bad: object) -> None:
        with pytest.raises(TypeError):
            Money(bad, CAD)  # type: ignore[arg-type]

    def test_rejects_currency_code_string(self) -> None:
        with pytest.raises(TypeError):
            Money(1, "CAD")  # type: ignore[arg-type]

    def test_bigint_bounds(self) -> None:
        assert Money(BIGINT_MAX, CAD).amount_minor == BIGINT_MAX
        assert Money(BIGINT_MIN, CAD).amount_minor == BIGINT_MIN
        with pytest.raises(MoneyOverflowError):
            Money(BIGINT_MAX + 1, CAD)
        with pytest.raises(MoneyOverflowError):
            Money(BIGINT_MIN - 1, CAD)
        with pytest.raises(MoneyOverflowError):
            _ = Money(BIGINT_MAX, CAD) + Money(1, CAD)

    def test_errors_are_domain_and_value_errors(self) -> None:
        assert issubclass(MoneyError, DomainError)
        assert issubclass(DomainError, ValueError)


class TestOf:
    @pytest.mark.parametrize(
        ("text", "currency", "minor"),
        [
            ("123.45", CAD, 12345),
            ("-0.01", CAD, -1),
            ("100", CAD, 10000),
            ("  7.5 ", CAD, 750),
            ("1e3", CAD, 100000),
            ("1500", JPY, 1500),
            ("1.234", KWD, 1234),
            ("12.340", CAD, 1234),
        ],
    )
    def test_parses_exact_values(self, text: str, currency: Currency, minor: int) -> None:
        assert Money.of(text, currency).amount_minor == minor

    def test_accepts_int_and_decimal(self) -> None:
        assert Money.of(5, CAD) == Money(500, CAD)
        assert Money.of(Decimal("0.10"), CAD) == Money(10, CAD)

    @pytest.mark.parametrize(("text", "currency"), [("12.345", CAD), ("1.5", JPY), ("0.0001", KWD)])
    def test_extra_decimals_need_a_rounding(self, text: str, currency: Currency) -> None:
        with pytest.raises(PrecisionError):
            Money.of(text, currency)

    @pytest.mark.parametrize(
        ("text", "rounding", "minor"),
        [
            ("0.125", Rounding.HALF_UP, 13),
            ("0.125", Rounding.HALF_EVEN, 12),
            ("0.135", Rounding.HALF_EVEN, 14),
            ("-0.125", Rounding.HALF_UP, -13),
            ("-0.125", Rounding.HALF_EVEN, -12),
            ("0.129", Rounding.DOWN, 12),
            ("-0.129", Rounding.DOWN, -12),
            ("0.121", Rounding.UP, 13),
            ("-0.121", Rounding.UP, -13),
            ("-0.121", Rounding.FLOOR, -13),
            ("0.129", Rounding.FLOOR, 12),
            ("-0.129", Rounding.CEILING, -12),
            ("0.121", Rounding.CEILING, 13),
        ],
    )
    def test_rounding_modes(self, text: str, rounding: Rounding, minor: int) -> None:
        assert Money.of(text, CAD, rounding).amount_minor == minor

    @pytest.mark.parametrize("bad", ["", "abc", "NaN", "Infinity", "1,000.00"])
    def test_rejects_non_numbers(self, bad: str) -> None:
        with pytest.raises(ValueError, match="decimal"):
            Money.of(bad, CAD)

    def test_rejects_float(self) -> None:
        with pytest.raises(TypeError):
            Money.of(0.1, CAD)  # type: ignore[arg-type]

    def test_overflowing_parse(self) -> None:
        with pytest.raises(MoneyOverflowError):
            Money.of("1e30", CAD)


class TestArithmetic:
    def test_add_sub_neg_abs(self) -> None:
        assert cad("1.10") + cad("2.20") == cad("3.30")
        assert cad("1.10") - cad("2.20") == cad("-1.10")
        assert -cad("5") == cad("-5")
        assert +cad("5") == cad("5")
        assert abs(cad("-5")) == cad("5")

    def test_multiply_by_int_only(self) -> None:
        assert cad("1.25") * 3 == cad("3.75")
        assert 3 * cad("1.25") == cad("3.75")
        with pytest.raises(TypeError):
            cad("1") * Decimal(2)  # type: ignore[operator]
        with pytest.raises(TypeError):
            cad("1") * 1.5  # type: ignore[operator]
        with pytest.raises(TypeError):
            _ = cad("1") * True

    def test_scale_rounds_once_with_named_mode(self) -> None:
        # PRD FR-122 Northbank example: $25,000 at 4.10% simple for one year = $26,025.00.
        assert cad("25000.00").scale(Decimal("1.041"), Rounding.HALF_UP) == cad("26025.00")
        assert cad("0.05").scale("0.5", Rounding.HALF_UP) == Money(3, CAD)
        assert cad("0.05").scale("0.5", Rounding.HALF_EVEN) == Money(2, CAD)
        assert cad("10").scale(-1, Rounding.HALF_UP) == cad("-10")

    def test_mixed_currency_is_an_error(self) -> None:
        with pytest.raises(CurrencyMismatchError):
            _ = cad("1") + Money.of("1", USD)
        with pytest.raises(CurrencyMismatchError):
            _ = cad("1") - Money.of("1", USD)
        with pytest.raises(CurrencyMismatchError):
            _ = cad("1") < Money.of("1", USD)

    def test_non_money_operand(self) -> None:
        with pytest.raises(TypeError):
            cad("1") + 1  # type: ignore[operator]

    def test_comparisons(self) -> None:
        a, b = cad("1"), cad("2")
        assert a < b
        assert a <= b
        assert b > a
        assert b >= a
        assert a <= cad("1.00")
        assert max(a, b) == b

    def test_equality_across_currencies_is_false_not_an_error(self) -> None:
        assert cad("1") != Money.of("1", USD)
        assert len({cad("1"), Money.of("1", USD), cad("1.00")}) == 2

    def test_predicates(self) -> None:
        assert Money.zero(CAD).is_zero()
        assert cad("-1").is_negative()
        assert cad("1").is_positive()
        assert not cad("0").is_positive()

    def test_sum_money(self) -> None:
        assert sum_money([cad("1"), cad("2.50")], CAD) == cad("3.50")
        assert sum_money([], USD) == Money.zero(USD)
        with pytest.raises(CurrencyMismatchError):
            sum_money([cad("1")], USD)


class TestAllocate:
    def test_even_split_with_remainder_goes_first(self) -> None:
        assert cad("100").allocate([1, 1, 1]) == [
            Money(3334, CAD),
            Money(3333, CAD),
            Money(3333, CAD),
        ]

    def test_negative_is_symmetric(self) -> None:
        assert cad("-100").allocate([1, 1, 1]) == [
            Money(-3334, CAD),
            Money(-3333, CAD),
            Money(-3333, CAD),
        ]

    def test_largest_remainder_wins(self) -> None:
        # Exact shares: 0.30, 0.70 minor -> remainders .3 and .7, so the second part gets it.
        assert Money(1, CAD).allocate([3, 7]) == [Money(0, CAD), Money(1, CAD)]

    def test_decimal_weights_and_zero_weight(self) -> None:
        assert cad("10").allocate([Decimal("0.25"), Decimal(0), Decimal("0.75")]) == [
            cad("2.50"),
            cad("0"),
            cad("7.50"),
        ]

    @pytest.mark.parametrize("weights", [[], [0, 0], [1, -1]])
    def test_bad_weights(self, weights: list[int]) -> None:
        with pytest.raises(MoneyError):
            cad("1").allocate(weights)


class TestJson:
    def test_round_trip(self) -> None:
        m = cad("-1234.50")
        assert m.to_json() == {"amount": "-1234.50", "currency": "CAD"}
        assert Money.from_json(m.to_json()) == m
        assert Money(1500, JPY).to_json() == {"amount": "1500", "currency": "JPY"}

    def test_rejects_json_number(self) -> None:
        with pytest.raises(TypeError):
            Money.from_json({"amount": 12.5, "currency": "CAD"})

    def test_rejects_bad_shapes(self) -> None:
        with pytest.raises(MoneyError):
            Money.from_json({"amount": "1"})
        with pytest.raises(MoneyError):
            Money.from_json({"amount": "1", "currency": "CAD", "extra": "x"})
        with pytest.raises(TypeError):
            Money.from_json({"amount": "1", "currency": 124})
        with pytest.raises(UnknownCurrencyError):
            Money.from_json({"amount": "1", "currency": "XYZ"})
        with pytest.raises(PrecisionError):
            Money.from_json({"amount": "1.001", "currency": "CAD"})

    def test_custom_registry(self) -> None:
        assert Money.from_json({"amount": "1", "currency": "CAD"}, DEFAULT_CURRENCIES) == cad("1")
