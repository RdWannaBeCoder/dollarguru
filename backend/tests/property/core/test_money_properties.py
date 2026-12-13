from __future__ import annotations

from decimal import Decimal

import pytest
from hypothesis import assume, given
from hypothesis import strategies as st

from dollarguru.core.currency import CAD
from dollarguru.core.money import Money, sum_money
from support.strategies import ALL_MODES, AMOUNTS, CURRENCIES, money

pytestmark = pytest.mark.property


@given(money(CAD), money(CAD))
def test_addition_commutes(a: Money, b: Money) -> None:
    assert a + b == b + a


@given(money(CAD), money(CAD), money(CAD))
def test_addition_associates(a: Money, b: Money, c: Money) -> None:
    assert (a + b) + c == a + (b + c)


@given(money())
def test_inverses(a: Money) -> None:
    assert (a - a).is_zero()
    negated = -a
    assert -negated == a
    assert a + -a == Money.zero(a.currency)
    assert abs(a) >= Money.zero(a.currency)


@given(money(CAD), money(CAD))
def test_subtraction_is_adding_the_negation(a: Money, b: Money) -> None:
    assert a - b == a + -b


@given(money())
def test_json_round_trip(a: Money) -> None:
    assert Money.from_json(a.to_json()) == a


@given(money())
def test_decimal_round_trip(a: Money) -> None:
    assert Money.of(a.to_decimal(), a.currency) == a


@given(
    money(),
    st.lists(st.integers(min_value=0, max_value=10**6), min_size=1, max_size=20),
)
def test_allocate_sums_exactly_and_is_fair(a: Money, weights: list[int]) -> None:
    assume(sum(weights) > 0)
    parts = a.allocate(weights)
    assert len(parts) == len(weights)
    assert sum_money(parts, a.currency) == a  # INV-01
    total = sum(weights)
    for part, weight in zip(parts, weights, strict=True):
        exact = Decimal(a.amount_minor) * weight / total
        assert abs(Decimal(part.amount_minor) - exact) < 1
        if weight == 0:
            assert part.is_zero()


@given(
    money(), st.lists(st.decimals(min_value=0, max_value=1000, places=4), min_size=1, max_size=8)
)
def test_allocate_with_decimal_weights_sums_exactly(a: Money, weights: list[Decimal]) -> None:
    assume(sum(weights) > 0)
    assert sum_money(a.allocate(weights), a.currency) == a


@given(money(), st.integers(min_value=1, max_value=50))
def test_allocate_is_symmetric_around_zero(a: Money, n: int) -> None:
    assert [-p for p in a.allocate([1] * n)] == (-a).allocate([1] * n)


@given(AMOUNTS, CURRENCIES, st.decimals(min_value=-10, max_value=10, places=6), ALL_MODES)
def test_scale_rounds_by_less_than_one_minor_unit(
    minor: int, currency: object, factor: Decimal, mode: object
) -> None:
    a = Money(minor, currency)  # type: ignore[arg-type]
    exact = Decimal(minor) * factor
    assert abs(Decimal(a.scale(factor, mode).amount_minor) - exact) < 1  # type: ignore[arg-type]
