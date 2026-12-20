from __future__ import annotations

from dataclasses import replace
from datetime import date
from decimal import Decimal
from uuid import UUID

from dollarguru.core.currency import CAD, USD
from dollarguru.core.money import Money
from dollarguru.engines.dedupe import (
    Candidate,
    dedupe_key,
    match_pending,
    normalize_description,
    similarity,
    suspected_duplicates,
)

ACCT = UUID("00000000-0000-4000-8000-0000000000a1")
OTHER = UUID("00000000-0000-4000-8000-0000000000a2")


def uid(n: int) -> UUID:
    return UUID(int=n)


def cand(  # noqa: PLR0913 - a test builder
    n: int,
    amount: int,
    desc: str = "TIM HORTONS #1234",
    *,
    posted: date | None = None,
    authorized: date | None = None,
    identity: str | None = None,
    account: UUID = ACCT,
    pending_ref: str | None = None,
    currency: object = CAD,
) -> Candidate:
    return Candidate(
        txn_id=uid(n),
        account_id=account,
        amount=Money(amount, currency),  # type: ignore[arg-type]
        description=desc,
        posted_on=posted,
        authorized_on=authorized,
        identity=identity or f"c|{n}",
        pending_ref=pending_ref,
        external_id=f"ext-{n}",
    )


def test_normalize_drops_references_and_noise() -> None:
    assert normalize_description("POS Purchase TIM HORTONS #1234 ref 99881234") == (
        "pos purchase tim hortons ref"
    )
    assert (
        normalize_description("Interac e-Transfer 1A2B3C4D5E to SAM") == "interac e transfer to sam"
    )


def test_similarity_bounds() -> None:
    assert similarity("Tim Hortons", "TIM HORTONS #22") == Decimal(1)
    assert similarity("", "") == Decimal(1)
    assert similarity("a", "") == Decimal(0)
    assert similarity("a", "a") == Decimal(1)
    s = similarity("Loblaws Ottawa", "Metro Ottawa")
    assert Decimal(0) < s < Decimal(1)
    assert s == s.quantize(Decimal("0.001"))


def test_dedupe_key_stable_and_sensitive() -> None:
    m = Money(-1250, CAD)
    a = dedupe_key(ACCT, date(2026, 12, 1), m, "Tim Hortons #1")
    assert a == dedupe_key(ACCT, date(2026, 12, 1), m, "TIM HORTONS #2")
    assert a != dedupe_key(ACCT, None, m, "Tim Hortons")
    assert a != dedupe_key(ACCT, date(2026, 12, 1), Money(-1251, CAD), "Tim Hortons")


def test_pending_matched_by_provider_link_first() -> None:
    p1 = cand(1, -1000, authorized=date(2026, 12, 1))
    p2 = cand(2, -5000, "Other", authorized=date(2026, 12, 1))
    posted = cand(3, -5000, "Other", posted=date(2026, 12, 2), pending_ref="ext-1")
    assert match_pending(posted, [p1, p2]) == uid(1)


def test_pending_ref_unknown_falls_back_to_heuristics() -> None:
    p = cand(1, -1000, authorized=date(2026, 12, 1))
    posted = cand(2, -1180, posted=date(2026, 12, 3), pending_ref="gone")
    assert match_pending(posted, [p]) == uid(1)


def test_pending_heuristic_rules() -> None:
    p = cand(1, -10000, "Esso Gas", authorized=date(2026, 12, 1))
    # Fuel hold: authorized $100, posted $64 -> within the fixed 20 major-unit slack? no; 36 off
    assert match_pending(cand(2, -6400, "Esso Gas", posted=date(2026, 12, 2)), [p]) is None
    assert match_pending(cand(3, -11900, "ESSO GAS", posted=date(2026, 12, 2)), [p]) == uid(1)
    small = cand(4, -500, "Cafe", authorized=date(2026, 12, 1))  # tip: 5.00 -> 7.50
    assert match_pending(cand(5, -750, "CAFE", posted=date(2026, 12, 1)), [small]) == uid(4)
    # too late, wrong sign, wrong currency, dissimilar, other account, not pending, no auth date
    assert match_pending(cand(6, -10000, "Esso Gas", posted=date(2026, 12, 9)), [p]) is None
    assert match_pending(cand(7, 10000, "Esso Gas", posted=date(2026, 12, 2)), [p]) is None
    usd = cand(8, -10000, "Esso Gas", posted=date(2026, 12, 2), currency=USD)
    assert match_pending(usd, [p]) is None
    assert match_pending(cand(9, -10000, "Amazon", posted=date(2026, 12, 2)), [p]) is None
    other = cand(10, -10000, "Esso Gas", posted=date(2026, 12, 2), account=OTHER)
    assert match_pending(other, [p]) is None
    posted_row = cand(11, -10000, "Esso Gas", posted=date(2026, 12, 1))
    assert (
        match_pending(cand(12, -10000, "Esso Gas", posted=date(2026, 12, 2)), [posted_row]) is None
    )
    no_auth = cand(13, -10000, "Esso Gas")
    assert match_pending(cand(14, -10000, "Esso Gas", posted=date(2026, 12, 2)), [no_auth]) is None
    before = cand(15, -10000, "Esso Gas", posted=date(2026, 11, 30))
    assert match_pending(before, [p]) is None


def test_pending_still_pending_has_no_heuristic_match() -> None:
    p = cand(1, -1000, authorized=date(2026, 12, 1))
    assert match_pending(cand(2, -1000, authorized=date(2026, 12, 1)), [p]) is None


def test_pending_tie_breaks_on_amount_difference() -> None:
    a = cand(1, -1000, authorized=date(2026, 12, 1))
    b = cand(2, -1100, authorized=date(2026, 12, 1))
    assert match_pending(cand(3, -1100, posted=date(2026, 12, 2)), [a, b]) == uid(2)


def test_suspected_duplicates() -> None:
    old = cand(1, -2599, "NETFLIX.COM", posted=date(2026, 12, 1), identity="plaid|x")
    new = cand(2, -2599, "Netflix.com 866", posted=date(2026, 12, 2), identity="file|y")
    found = suspected_duplicates(new, [old], frozenset())
    assert [(d.txn_id, d.duplicate_of) for d in found] == [(uid(2), uid(1))]
    assert found[0].score >= Decimal("0.8")
    assert suspected_duplicates(new, [old], frozenset({(uid(2), uid(1))})) == []


def test_not_duplicates() -> None:
    new = cand(2, -2599, "Netflix", posted=date(2026, 12, 2), identity="file|y")
    same_identity = cand(1, -2599, "Netflix", posted=date(2026, 12, 2), identity="file|y")
    itself = new
    other_acct = cand(3, -2599, "Netflix", posted=date(2026, 12, 2), account=OTHER)
    other_amount = cand(4, -2600, "Netflix", posted=date(2026, 12, 2))
    pending = cand(5, -2599, "Netflix", authorized=date(2026, 12, 2))
    far = cand(6, -2599, "Netflix", posted=date(2026, 12, 9))
    different = cand(7, -2599, "Spotify", posted=date(2026, 12, 2))
    no_day = cand(8, -2599, "Netflix")
    pool = [same_identity, itself, other_acct, other_amount, pending, far, different, no_day]
    assert suspected_duplicates(new, pool, frozenset()) == []


def test_duplicates_sorted_by_score() -> None:
    new = cand(9, -2599, "Netflix com", posted=date(2026, 12, 2), identity="n")
    a = cand(1, -2599, "Netflix co", posted=date(2026, 12, 2))
    b = cand(2, -2599, "Netflix com", posted=date(2026, 12, 2))
    found = suspected_duplicates(new, [a, b], frozenset())
    assert [d.duplicate_of for d in found] == [uid(2), uid(1)]


def test_rows_of_one_file_route_are_never_each_others_duplicates() -> None:
    """dedupe/2: two identical coffees in one statement file are two purchases (M1.2 §3.5)."""

    day = date(2026, 12, 3)
    a = replace(cand(1, -450, posted=day, identity="conn|file:aa"), external_id="file:aa")
    b = replace(cand(2, -450, posted=day, identity="conn|file:bb"), external_id="file:bb")
    assert suspected_duplicates(b, [a], frozenset()) == []
    # The same row from another connection (a manual entry, a bank feed) is still suspected.
    other = replace(cand(3, -450, posted=day, identity="other|file:cc"), external_id="file:cc")
    assert [d.duplicate_of for d in suspected_duplicates(other, [a], frozenset())] == [uid(1)]
    manual = cand(4, -450, posted=day, identity="none|4")
    assert [d.duplicate_of for d in suspected_duplicates(manual, [a], frozenset())] == [uid(1)]
