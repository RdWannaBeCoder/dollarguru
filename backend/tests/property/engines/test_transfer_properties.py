"""Properties of transfer pairing and category decisions (docs/specs/M1.8.md §9)."""

from __future__ import annotations

import random
from datetime import date
from uuid import UUID

import pytest
from hypothesis import given
from hypothesis import strategies as st

from dollarguru.core.currency import CAD, USD
from dollarguru.core.money import Money
from dollarguru.engines.transfers import WINDOW_DAYS, Evidence, Leg, Pair, pair

pytestmark = pytest.mark.property

LEG = st.tuples(
    st.integers(1, 3),
    st.sampled_from([-500, 500, -700, 700, 0]),
    st.dates(date(2026, 11, 1), date(2026, 11, 14)),
    st.sampled_from(list(Evidence)),
    st.sampled_from([CAD, CAD, USD]),
)
LEGS = st.lists(LEG, max_size=14).map(
    lambda rows: [
        Leg(UUID(int=100 + n), UUID(int=a), Money(m, c), d, e)
        for n, (a, m, d, e, c) in enumerate(rows)
    ]
)


@given(LEGS)
def test_links_are_valid_and_use_a_row_once(legs: list[Leg]) -> None:
    by_id = {x.txn_id: x for x in legs}
    value = pair(legs).value
    used = [i for p, _ in value.linked for i in (p.out_id, p.in_id)]
    assert len(used) == len(set(used))
    for p, score in (*value.linked, *value.suggested):
        out, inn = by_id[p.out_id], by_id[p.in_id]
        assert (out.amount + inn.amount).is_zero()  # INV-02
        assert out.amount.is_negative()
        assert out.account_id != inn.account_id
        assert abs((out.posted_on - inn.posted_on).days) <= WINDOW_DAYS
        assert Evidence.AGAINST not in {out.evidence, inn.evidence}
        assert 0 < score <= 1
    assert not {i for p, _ in value.suggested for i in (p.out_id, p.in_id)} & set(used)


@given(LEGS, st.integers(0, 1000))
def test_input_order_does_not_matter(legs: list[Leg], seed: int) -> None:
    shuffled = list(legs)
    random.Random(seed).shuffle(shuffled)  # noqa: S311 - a seeded shuffle
    assert pair(shuffled) == pair(legs)


@given(LEGS)
def test_a_rejected_pair_never_comes_back(legs: list[Leg]) -> None:
    blocked = frozenset(p for p, _ in pair(legs).value.linked)
    again = pair(legs, blocked).value
    assert not blocked & {p for p, _ in (*again.linked, *again.suggested)}
    assert all(isinstance(p, Pair) for p in blocked)
