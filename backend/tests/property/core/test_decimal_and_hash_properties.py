from __future__ import annotations

from decimal import Decimal

import pytest
from hypothesis import given
from hypothesis import strategies as st

from dollarguru.core.decimals import (
    FX_RATE,
    INTEREST_RATE,
    UNIT_PRICE,
    Rounding,
    Scale,
    ensure_fits,
    quantize,
)
from dollarguru.core.hashing import inputs_hash
from support.strategies import ALL_MODES

pytestmark = pytest.mark.property

SCALES = st.sampled_from([FX_RATE, INTEREST_RATE, UNIT_PRICE])


@given(st.decimals(min_value=-999, max_value=999, places=14, allow_nan=False), SCALES, ALL_MODES)
def test_quantize_is_idempotent_and_fits(value: Decimal, scale: Scale, mode: Rounding) -> None:
    once = quantize(value, scale, mode)
    assert quantize(once, scale, mode) == once
    assert ensure_fits(once, scale) == once
    assert abs(once - value) < scale.exponent


JSONISH = st.recursive(
    st.none()
    | st.booleans()
    | st.integers()
    | st.text(max_size=5)
    | st.decimals(allow_nan=False, allow_infinity=False, places=4),
    lambda children: (
        st.lists(children, max_size=4) | st.dictionaries(st.text(max_size=5), children, max_size=4)
    ),
    max_leaves=20,
)


@given(st.dictionaries(st.text(max_size=5), JSONISH, max_size=6))
def test_hash_ignores_key_order(d: dict[str, object]) -> None:
    reordered = dict(reversed(list(d.items())))
    assert inputs_hash(d) == inputs_hash(reordered)


@given(st.dictionaries(st.text(max_size=5), JSONISH, min_size=1, max_size=6), st.integers())
def test_hash_changes_when_a_field_changes(d: dict[str, object], marker: int) -> None:
    key = next(iter(d))
    changed = {**d, key: {"changed": marker, "was": d[key]}}
    assert inputs_hash(changed) != inputs_hash(d)
