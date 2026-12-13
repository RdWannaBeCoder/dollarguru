"""Golden vectors for the CA rulesets: figures CRA itself publishes (ADR-011 activation gate).

A ruleset version is activated (`refdata activate-ruleset`) only when these pass.
"""

from __future__ import annotations

import pytest

from dollarguru.contexts.tax.application.rulesets import read_packaged
from dollarguru.contexts.tax.domain.ruleset import CaRuleSet
from dollarguru.core.currency import CAD
from dollarguru.core.money import Money

pytestmark = pytest.mark.golden

# Cumulative TFSA room for someone eligible since 2009 who never contributed, as CRA and
# the financial press report it: $109,000 for 2026 and $116,500 for 2027.
CUMULATIVE_TFSA = {2026: "109000.00", 2027: "116500.00"}


@pytest.mark.parametrize(("year", "expected"), sorted(CUMULATIVE_TFSA.items()))
def test_cumulative_tfsa_room_since_2009(year: int, expected: str) -> None:
    rulesets = {p.meta.tax_year: CaRuleSet.from_parsed(p) for p in read_packaged()}
    assert rulesets[year].tfsa_cumulative_limit(2009) == Money.of(expected, CAD)


def test_history_agrees_between_years() -> None:
    by_year = {p.meta.tax_year: CaRuleSet.from_parsed(p) for p in read_packaged()}
    older, newer = by_year[2026].tfsa_limit_history, by_year[2027].tfsa_limit_history
    assert {y: v for y, v in newer.items() if y in older} == dict(older)
