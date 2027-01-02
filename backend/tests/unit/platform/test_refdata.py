"""System reference data files and their validation (spec §4.4, §4.5)."""

from __future__ import annotations

import uuid
from importlib import resources
from pathlib import Path

import pytest
import yaml
from pydantic import ValidationError

from dollarguru.contexts.platform.application.refdata import FILES, read_files
from dollarguru.contexts.platform.domain.jobs import JobArgsError, check_job_args
from dollarguru.contexts.platform.domain.refdata import (
    REFDATA_NAMESPACE,
    RefdataError,
    reference_id,
)

REPO = Path(__file__).resolve().parents[4]
# Every expense line of CRA Form T776 (guide T4036, Rev. 25), cited in categories.yaml.
T776_EXPENSE_LINES = {
    "8521", "8690", "8710", "8810", "8860", "8871", "8960",
    "9060", "9180", "9200", "9220", "9270", "9281",
}  # fmt: skip


def _texts() -> dict[str, str]:
    pkg = resources.files("dollarguru.refdata")
    return {name: (pkg / name).read_text(encoding="utf-8") for name in FILES}


def _with(name: str, mutate: object) -> dict[str, str]:
    texts = _texts()
    data = yaml.safe_load(texts[name])
    mutate(data)  # type: ignore[operator]
    texts[name] = yaml.safe_dump(data)
    return texts


def test_packaged_files_are_valid() -> None:
    bundle, sha = read_files()
    assert len(sha) == 64
    assert {c.code for c in bundle.currencies} >= {"CAD", "USD", "EUR", "GBP", "JPY", "KWD"}
    assert {i.key for i in bundle.institutions} >= {"scotiabank", "tangerine", "rbc", "sun_life"}
    assert len(bundle.categories) > 80
    assert len(bundle.merchants) > 100


def test_household_institutions_route_as_decided() -> None:
    by_key = {i.key: i for i in read_files()[0].institutions}
    assert by_key["scotiabank"].routing[0] == "plaid"
    assert by_key["tangerine"].routing[0] == "plaid"
    assert by_key["rbc"].meta["file_first_class"] is True
    assert by_key["sun_life"].routing == ("file",)  # Plaid to be confirmed in M1.3


def test_t776_expense_lines_are_complete() -> None:
    hints = {r.tax_hint for r in read_files()[0].categories if r.tax_hint}
    lines = {h.removeprefix("CA.T776.") for h in hints if h.startswith("CA.T776.")}
    assert lines >= T776_EXPENSE_LINES
    rental = [r for r in read_files()[0].categories if r.parent_key == "rental"]
    assert {r.tax_hint for r in rental} == {f"CA.T776.{n}" for n in T776_EXPENSE_LINES}
    assert all(r.grp == "business" for r in rental)


def test_rivera_fixture_uses_only_system_category_keys() -> None:
    keys = {r.key for r in read_files()[0].categories}
    data = yaml.safe_load((REPO / "seed" / "rivera_household.yaml").read_text())
    used = {s["cat"] for t in data["transactions"] for s in t.get("splits", [t])}
    used |= {m["default_category"] for m in data["platform"]["merchants"] if m["default_category"]}
    assert used <= keys


def test_parents_come_first_and_children_inherit_the_group() -> None:
    rows = read_files()[0].categories
    seen: set[str] = set()
    for r in rows:
        assert r.parent_key is None or r.parent_key in seen
        seen.add(r.key)
    by_key = {r.key: r for r in rows}
    assert by_key["groceries"].grp == "essential"
    assert by_key["dining"].grp == "discretionary"  # child overrides its parent


def test_ids_are_stable_uuid5() -> None:
    assert uuid.UUID("0777c483-2733-42f0-9677-6036163a7775") == REFDATA_NAMESPACE
    assert reference_id("category", "groceries") == uuid.uuid5(
        REFDATA_NAMESPACE, "category:groceries"
    )


@pytest.mark.parametrize(
    ("name", "mutate", "message"),
    [
        (
            "merchants.yaml",
            lambda d: d["merchants"].append(dict(d["merchants"][0])),
            "duplicate merchant keys",
        ),
        ("merchants.yaml", lambda d: d["merchants"][0].update(category="nope"), "unknown category"),
        (
            "merchants.yaml",
            lambda d: d["merchants"][1].update(aliases=d["merchants"][0]["aliases"]),
            "alias",
        ),
        ("categories.yaml", lambda d: d["categories"][0].pop("grp"), "needs a grp"),
        ("categories.yaml", lambda d: d["retired"].append("groceries"), "both live and retired"),
        (
            "currencies.yaml",
            lambda d: d.update(currencies=[c for c in d["currencies"] if c["code"] != "CAD"]),
            "CAD",
        ),
    ],
)
def test_inconsistent_files_are_refused(name: str, mutate: object, message: str) -> None:
    with pytest.raises(RefdataError, match=message):
        read_files(_with(name, mutate))


@pytest.mark.parametrize(
    ("name", "mutate"),
    [
        ("institutions.yaml", lambda d: d["institutions"][0].update(routing=["wallet"])),
        ("institutions.yaml", lambda d: d["institutions"][0].update(routing=["plaid", "plaid"])),
        ("institutions.yaml", lambda d: d["institutions"][0].update(kind="casino")),
        ("institutions.yaml", lambda d: d["institutions"][0].update(meta={"provider_ids": "x"})),
        ("institutions.yaml", lambda d: d["institutions"][0].update(meta={"note": {"a": "b"}})),
        (
            "institutions.yaml",
            lambda d: d["institutions"][0].update(meta={"provider_ids": {"wallet": "x"}}),
        ),
        ("institutions.yaml", lambda d: d["institutions"][0].update(key="Bad Key")),
        ("merchants.yaml", lambda d: d["merchants"][0].update(aliases=["lower case"])),
        ("categories.yaml", lambda d: d["categories"][0].update(tax_hint="T776.8521")),
        ("currencies.yaml", lambda d: d["currencies"][0].update(minor_units=5)),
    ],
)
def test_bad_values_fail_validation(name: str, mutate: object) -> None:
    with pytest.raises(ValidationError):
        read_files(_with(name, mutate))


def test_job_args_carry_ids_dates_and_tokens_only() -> None:
    hh = uuid.uuid4()
    assert check_job_args(
        {"household_id": hh, "on": __import__("datetime").date(2026, 1, 2), "n": 3}
    ) == {
        "household_id": str(hh),
        "on": "2026-01-02",
        "n": 3,
    }
    for bad in (
        {"name": "Alex Rivera"},
        {"amount": 12.5},
        {"x": {"a": 1}},
        {"Bad": 1},
        {"n": 1 << 60},
    ):
        with pytest.raises(JobArgsError):
            check_job_args(bad)
