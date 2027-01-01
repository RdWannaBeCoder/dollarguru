from __future__ import annotations

from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from uuid import UUID

import pytest

from dollarguru.core.currency import CAD, EUR, USD
from dollarguru.core.errors import FxError
from dollarguru.core.fx import FxRate, FxSource
from dollarguru.core.money import Money
from dollarguru.engines.account_match import LedgerAccount, SeenAccount, match
from dollarguru.engines.data_quality import AccountSummary, Check, run_checks
from dollarguru.engines.freshness import STALE_AFTER, AccountBalance, balance_at_risk, is_stale

A = UUID(int=1)
B = UUID(int=2)
INST = UUID(int=100)
TODAY = date(2026, 12, 12)
NOW = datetime(2026, 12, 12, 15, 0, tzinfo=UTC)


def summary(**kw: object) -> AccountSummary:
    base = AccountSummary(
        account_id=A,
        kind="credit_card",
        recent_amounts_minor=[-100] * 10,
        currency_mismatches=0,
        latest_balance_minor=-5000,
        balance_unchanged_since=None,
        last_activity_on=TODAY,
        provider_reports_closed=False,
        adapter_reports_balances=True,
        has_transactions=True,
    )
    return replace(base, **kw)  # type: ignore[arg-type]


def checks(s: AccountSummary) -> list[Check]:
    return [f.check for f in run_checks([s], TODAY).value]


def test_a_guessed_type_asks_to_be_confirmed() -> None:
    [found] = run_checks([summary(guessed_type="qshr")], TODAY).value
    assert (found.check, found.detail, found.fixable) == (
        Check.UNMAPPED_SUBTYPE,
        {"subtype": "qshr"},
        False,
    )


def test_clean_account_has_no_findings() -> None:
    result = run_checks([summary()], TODAY)
    assert result.value == []
    assert result.engine_version == "data_quality/2"
    assert result.inputs_hash.startswith("sha256:")


def test_inverted_sign() -> None:
    found = run_checks([summary(recent_amounts_minor=[100] * 8 + [-100] * 2)], TODAY).value
    assert [f.check for f in found] == [Check.INVERTED_SIGN]
    assert found[0].fixable
    assert dict(found[0].detail) == {"inflows": 8, "sample": 10}
    assert checks(summary(recent_amounts_minor=[100] * 7 + [-100] * 3)) == []
    assert checks(summary(recent_amounts_minor=[100] * 4)) == []  # too few
    assert checks(summary(kind="depository", recent_amounts_minor=[100] * 10)) == []


def test_currency_mismatch_and_missing_balance() -> None:
    found = run_checks([summary(currency_mismatches=3)], TODAY).value
    assert [(f.check, dict(f.detail)) for f in found] == [(Check.CURRENCY_MISMATCH, {"skipped": 3})]
    assert not found[0].fixable
    assert checks(summary(latest_balance_minor=None)) == [Check.MISSING_BALANCE]
    assert checks(summary(latest_balance_minor=None, adapter_reports_balances=False)) == []
    assert checks(summary(latest_balance_minor=None, has_transactions=False)) == []


def test_stale_liability() -> None:
    loan = summary(kind="mortgage", recent_amounts_minor=[])
    assert checks(loan) == []
    assert checks(replace(loan, provider_reports_closed=True)) == [Check.STALE_LIABILITY]
    quiet = replace(loan, balance_unchanged_since=TODAY - timedelta(days=95), last_activity_on=None)
    found = run_checks([quiet], TODAY).value
    assert dict(found[0].detail) == {
        "reason": "no_change",
        "quiet_since": (TODAY - timedelta(days=95)).isoformat(),
    }
    recent = replace(quiet, last_activity_on=TODAY - timedelta(days=10))
    assert checks(recent) == []
    assert checks(replace(loan, last_activity_on=None)) == []
    assert checks(replace(loan, latest_balance_minor=0, provider_reports_closed=True)) == []


def test_is_stale() -> None:
    assert is_stale(None, NOW)
    assert not is_stale(NOW - STALE_AFTER, NOW)
    assert is_stale(NOW - STALE_AFTER - timedelta(seconds=1), NOW)


def rate(base: object, value: str) -> FxRate:
    return FxRate.published(base, CAD, date(2026, 12, 11), value, FxSource.BOC_VALET)  # type: ignore[arg-type]


def test_balance_at_risk() -> None:
    fresh = NOW - timedelta(hours=1)
    old = NOW - timedelta(hours=80)
    accounts = [
        AccountBalance(UUID(int=1), Money(-123456, CAD), fresh, True, False),  # unhealthy
        AccountBalance(UUID(int=2), Money(50000, CAD), old, True, True),  # stale
        AccountBalance(UUID(int=3), Money(99999, CAD), fresh, True, True),  # fine
        AccountBalance(UUID(int=4), Money(77777, CAD), old, False, False),  # manual
        AccountBalance(UUID(int=5), None, None, True, False),  # no balance
        AccountBalance(UUID(int=6), Money(10000, USD), old, True, True),  # USD, stale
    ]
    usd = rate(USD, "1.3800000000")
    result = balance_at_risk(accounts, CAD, {"USD": usd}, NOW)
    assert result.value.total == Money(123456 + 50000 + 13800, CAD)
    assert result.value.account_ids == (UUID(int=1), UUID(int=2), UUID(int=6))
    assert result.value.rates == (usd,)
    assert result.engine_version == "freshness/2"


def test_balance_at_risk_needs_rates() -> None:
    old = NOW - timedelta(hours=80)
    accounts = [AccountBalance(A, Money(100, EUR), old, True, True)]
    with pytest.raises(FxError):
        balance_at_risk(accounts, CAD, {}, NOW)
    with pytest.raises(FxError):
        balance_at_risk(accounts, CAD, {"EUR": rate(USD, "1.38")}, NOW)
    assert balance_at_risk([], CAD, {}, NOW).value.total == Money(0, CAD)
    eur = rate(EUR, "1.5")
    assert balance_at_risk(accounts, CAD, {"EUR": eur}, NOW).value.total == Money(150, CAD)
    assert eur.rate == Decimal("1.5")


def ledger(n: int, **kw: object) -> LedgerAccount:
    base = LedgerAccount(
        account_id=UUID(int=n),
        institution_id=INST,
        currency="CAD",
        kind="depository",
        masks=frozenset({"0917"}),
        adapters=frozenset({"plaid"}),
    )
    return replace(base, **kw)  # type: ignore[arg-type]


def test_account_match_exact_and_suggestions() -> None:
    seen = SeenAccount(INST, "CAD", "depository", "0917")
    assert match(seen, "file", [ledger(1)]).link_to == UUID(int=1)
    assert match(seen, "plaid", [ledger(1)]).link_to is None  # same adapter: a new account
    two = match(seen, "file", [ledger(2), ledger(1)])
    assert two.link_to is None
    assert two.suggest == (UUID(int=1), UUID(int=2))
    weak = match(SeenAccount(INST, "CAD", "depository", None), "file", [ledger(1)])
    assert (weak.link_to, weak.suggest) == (None, (UUID(int=1),))
    assert match(seen, "file", [ledger(1, closed=True)]).suggest == ()
    assert match(seen, "file", [ledger(1, currency="USD")]).suggest == ()
    assert match(SeenAccount(None, "CAD", "depository", "0917"), "file", [ledger(1)]).suggest == ()
    other_kind = match(seen, "file", [ledger(1, kind="credit_card")])
    assert (other_kind.link_to, other_kind.suggest) == (None, (UUID(int=1),))


def test_account_match_joint_account_becomes_a_secondary_route() -> None:
    """Sam links the joint account Alex's Plaid Item already brings in (spec §3.6)."""
    seen = SeenAccount(INST, "CAD", "depository", "0917")
    alex = replace(ledger(1), adapters=frozenset({"plaid"}), live_adapters=frozenset({"plaid"}))
    joint = match(seen, "plaid", [alex])
    assert (joint.link_to, joint.secondary) == (UUID(int=1), True)
    # A disconnected (or file) route doesn't shadow: nothing to be secondary to.
    gone = replace(alex, live_adapters=frozenset())
    assert match(seen, "plaid", [gone]).link_to is None
    # Two live look-alikes: never guess.
    twin = replace(ledger(2), adapters=frozenset({"plaid"}), live_adapters=frozenset({"plaid"}))
    assert match(seen, "plaid", [alex, twin]).link_to is None
    # An exact match on another route wins over a shadowed one.
    stmt = replace(ledger(3), adapters=frozenset({"file"}))
    assert match(seen, "plaid", [alex, stmt]) == match(seen, "plaid", [stmt])
    assert match(seen, "plaid", [alex, stmt]).secondary is False
