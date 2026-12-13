"""Hypothesis strategies for core primitives."""

from __future__ import annotations

from datetime import date
from decimal import Decimal

from hypothesis import strategies as st

from dollarguru.core.currency import CAD, JPY, KWD, USD, Currency
from dollarguru.core.decimals import Rounding
from dollarguru.core.fx import FxRate, FxSource
from dollarguru.core.money import Money

CURRENCIES = st.sampled_from([CAD, USD, JPY, KWD])
# Household-scale amounts (up to $10 billion) keep sums far from the BIGINT edge.
AMOUNTS = st.integers(min_value=-(10**12), max_value=10**12)
HALF_MODES = st.sampled_from([Rounding.HALF_UP, Rounding.HALF_EVEN])
ALL_MODES = st.sampled_from(list(Rounding))


def money(currency: Currency | None = None) -> st.SearchStrategy[Money]:
    if currency is not None:
        return st.builds(Money, AMOUNTS, st.just(currency))
    return st.builds(Money, AMOUNTS, CURRENCIES)


# Realistic FX range: 0.0001 to 10000, at 10 decimal places.
FX_RATES = st.decimals(
    min_value=Decimal("0.0001"), max_value=Decimal(10000), places=10, allow_nan=False
).filter(lambda r: r > 0)


def fx_rate(base: Currency, quote: Currency) -> st.SearchStrategy[FxRate]:
    return st.builds(
        FxRate,
        st.just(base),
        st.just(quote),
        st.just(date(2026, 12, 11)),
        FX_RATES,
        st.just(FxSource.BOC_VALET),
    )
