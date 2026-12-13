"""Ruleset files: format, citations, hashing and the typed view (spec §4.6, CLAUDE.md #8)."""

from __future__ import annotations

import copy
import re
from datetime import date
from pathlib import Path

import pytest

from dollarguru.contexts.tax.application.rulesets import read_packaged
from dollarguru.contexts.tax.domain.ruleset import (
    ALLOWED_SOURCE_DOMAINS,
    CaRuleSet,
    RulesetError,
    parse_ruleset,
)
from dollarguru.core.currency import CAD
from dollarguru.core.money import Money

SRC = Path(__file__).resolve().parents[3] / "src" / "dollarguru"
SOURCE = {"url": "https://www.canada.ca/x.html", "title": "t", "retrieved": date(2026, 12, 13)}
META = {
    "jurisdiction": "CA",
    "tax_year": 2026,
    "version": "2026.9",
    "effective_from": date(2026, 1, 1),
    "status": "partial",
}


def _files(**data: object) -> dict[str, object]:
    return {"meta": META, "plans": {"sources": {"s": SOURCE}, **data}}


def _by_year() -> dict[int, CaRuleSet]:
    return {p.meta.tax_year: CaRuleSet.from_parsed(p) for p in read_packaged()}


def test_packaged_rulesets_parse() -> None:
    years = {p.meta.tax_year: p for p in read_packaged()}
    assert set(years) >= {2026, 2027}
    assert years[2026].meta.status == "complete"
    assert years[2027].meta.status == "partial"


def test_every_citation_is_official_and_dated() -> None:
    for p in read_packaged():
        assert p.citations
        for c in p.citations:
            host = re.sub(r"^https://([^/]+)/.*$", r"\1", c["url"])
            assert any(host == d or host.endswith("." + d) for d in ALLOWED_SOURCE_DOMAINS)
            assert date.fromisoformat(c["retrieved"]) <= date(2026, 12, 31)


def test_2026_values() -> None:
    r = _by_year()[2026]
    assert r.tfsa_annual_limit == Money.of("7000.00", CAD)
    assert r.rrsp_dollar_limit == Money.of("33810.00", CAD)
    assert r.fhsa_annual_limit == Money.of("8000.00", CAD)
    assert r.fhsa_lifetime_limit == Money.of("40000.00", CAD)
    assert r.rrsp_contribution_deadline == date(2027, 3, 1)
    assert r.t1_filing_deadline == date(2027, 4, 30)


def test_2027_is_partial() -> None:
    r = _by_year()[2027]
    assert r.tfsa_annual_limit == Money.of("7500.00", CAD)
    assert r.rrsp_dollar_limit == Money.of("35390.00", CAD)
    assert r.rrsp_contribution_deadline is None


def test_content_hash_ignores_key_order() -> None:
    a = parse_ruleset(
        _files(
            x={"value": "1.00", "unit": "cad", "source": "s"},
            y={"value": 2, "unit": "years", "source": "s"},
        )
    )
    b = parse_ruleset(
        _files(
            y={"value": 2, "unit": "years", "source": "s"},
            x={"value": "1.00", "unit": "cad", "source": "s"},
        )
    )
    assert a.content_hash == b.content_hash
    c = parse_ruleset(
        _files(
            x={"value": "1.01", "unit": "cad", "source": "s"},
            y={"value": 2, "unit": "years", "source": "s"},
        )
    )
    assert c.content_hash != a.content_hash


@pytest.mark.parametrize(
    ("leaf", "message"),
    [
        ({"value": "1.00", "unit": "cad", "source": "nope"}, "not in this file's sources"),
        ({"value": "1.00", "unit": "cad"}, "exactly value, unit, source"),
        ({"value": 7000, "unit": "cad", "source": "s"}, "decimal strings"),
        ({"value": "7000", "unit": "cad", "source": "s"}, "2 places"),
        ({"value": 0.18, "unit": "rate", "source": "s"}, "decimal strings"),
        ({"value": "2027-03-01", "unit": "date", "source": "s"}, "expected a date"),
        ({"value": "1.00", "unit": "furlongs", "source": "s"}, "unknown unit"),
        ({"value": {"2009": "5000.00"}, "unit": "cad_by_year", "source": "s"}, "ints"),
        ({"value": "1.00", "unit": "cad", "source": "s", "extra": 1}, "exactly"),
    ],
)
def test_bad_leaves_are_refused(leaf: dict[str, object], message: str) -> None:
    with pytest.raises(RulesetError, match=message):
        parse_ruleset(_files(v=leaf))


def test_unofficial_sources_are_refused() -> None:
    files = _files(v={"value": "1.00", "unit": "cad", "source": "s"})
    plans = copy.deepcopy(files["plans"])
    plans["sources"]["s"]["url"] = "https://www.example.com/limits"  # type: ignore[index]
    with pytest.raises(RulesetError, match="official"):
        parse_ruleset({"meta": META, "plans": plans})


def test_meta_is_required_and_consistent() -> None:
    with pytest.raises(RulesetError):
        parse_ruleset({"plans": {}})
    with pytest.raises(RulesetError, match="effective_from"):
        parse_ruleset(
            {
                "meta": {**META, "effective_from": date(2025, 1, 1)},
                "plans": {
                    "sources": {"s": SOURCE},
                    "v": {"value": "1.00", "unit": "cad", "source": "s"},
                },
            }
        )


def test_missing_tfsa_history_years_are_an_error() -> None:
    r = _by_year()[2026]
    with pytest.raises(RulesetError):
        CaRuleSet.from_content(2030, "x", "h", {"registered_plans": {}}).tfsa_cumulative_limit(2009)
    assert r.tfsa_cumulative_limit(2026) == Money.of("7000.00", CAD)
    assert r.tfsa_cumulative_limit(1990) == r.tfsa_cumulative_limit(2009)


# Distinctive statutory amounts that must only ever appear in rulesets/ (CLAUDE.md #8).
STATUTORY = ("33810", "33,810", "35390", "35,390", "109000", "116500", "17695", "18195", "74600")


def test_no_statutory_numbers_in_python_source() -> None:
    offenders = [
        f"{p.relative_to(SRC)}: {n}"
        for p in SRC.rglob("*.py")
        for n in STATUTORY
        if n in p.read_text(encoding="utf-8")
    ]
    assert offenders == []
