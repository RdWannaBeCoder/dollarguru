"""Plaid account type/subtype -> account kind and registered plan (docs/specs/M1.3.md §3.4)."""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from dollarguru.engines.plaid_mapping import (
    ENGINE_VERSION,
    FALLBACK_BY_TYPE,
    LOAN,
    REGISTERED,
    Mapped,
    map_account,
    owed_is_positive,
)

SQL = Path(__file__).parents[3] / "migrations" / "sql" / "0001_core.up.sql"


def _enum(name: str) -> set[str]:
    text = SQL.read_text(encoding="utf-8")
    found = re.search(rf"CREATE TYPE {name}\s+AS ENUM \(([^)]*)\)", text)
    assert found is not None
    return {v.strip().strip("'") for v in found.group(1).split(",")}


def test_version() -> None:
    assert ENGINE_VERSION == "plaid_mapping/3"


@pytest.mark.parametrize(
    ("plaid_type", "subtype", "expected"),
    [
        ("investment", "tfsa", Mapped("investment", "TFSA", known=True)),
        ("investment", "RRSP", Mapped("investment", "RRSP", known=True)),
        ("brokerage", " fhsa ", Mapped("investment", "FHSA", known=True)),
        ("investment", "resp", Mapped("investment", "RESP", known=True)),
        ("investment", "lira", Mapped("investment", "LIRA", known=True)),
        ("investment", "gic", Mapped("fixed_income_holder", None, known=True)),
        ("investment", "lrsp", Mapped("investment", None, known=True)),
        ("investment", "something new", Mapped("investment", None, known=False)),
        ("depository", "checking", Mapped("depository", None, known=True)),
        ("depository", "savings", Mapped("depository", None, known=True)),
        ("depository", "weird", Mapped("depository", None, known=False)),
        ("credit", "credit card", Mapped("credit_card", None, known=True)),
        ("credit", None, Mapped("credit_card", None, known=False)),
        ("loan", "mortgage", Mapped("mortgage", None, known=True)),
        ("loan", "home equity", Mapped("line_of_credit", None, known=True)),
        ("loan", "line of credit", Mapped("line_of_credit", None, known=True)),
        ("loan", "auto", Mapped("loan", None, known=True)),
        ("loan", "mystery", Mapped("loan", None, known=False)),
        ("other", "prepaid", Mapped("other_asset", None, known=False)),
        (None, None, Mapped("other_asset", None, known=False)),
    ],
)
def test_map_account(plaid_type: str | None, subtype: str | None, expected: Mapped) -> None:
    assert map_account(plaid_type, subtype) == expected


def test_every_target_is_a_database_enum_value() -> None:
    kinds = _enum("account_kind")
    plans = _enum("registered_plan")
    assert set(REGISTERED.values()) <= plans
    assert set(LOAN.values()) <= kinds
    assert set(FALLBACK_BY_TYPE.values()) <= kinds
    assert "other_asset" in kinds


@pytest.mark.parametrize(
    ("kind", "owed"),
    [
        ("credit_card", True),
        ("line_of_credit", True),
        ("loan", True),
        ("mortgage", True),
        ("depository", False),
        ("investment", False),
    ],
)
def test_owed_is_positive(kind: str, owed: bool) -> None:
    assert owed_is_positive(kind) is owed
