"""Pair the two sides of a transfer between a household's own accounts (FR-025, INV-02; M1.8 §3.3).

Pure, and independent of input order. Two rows can be one transfer when they are in different
accounts, in the same currency, with exactly opposite amounts, at most `WINDOW_DAYS` apart, and
at least one side looks like a transfer. Equal amounts alone prove nothing: a $50 dinner and a
$50 refund are not a transfer.

What each side looks like (`Evidence`) comes from `engines/categorize.py`:

- STRONG     the bank's wording or the provider says transfer, card payment or contribution
- ETRANSFER  an Interac e-Transfer: usually to someone outside the household, so it pairs only
             with another e-Transfer or a STRONG side
- ACCOUNT    nothing in the wording, but the row is on an investment account, or is money into a
             card or loan
- NONE       nothing either way
- AGAINST    a known purchase, pay, fee or interest: never one side of a transfer

Rows that can pair form groups. A group with one possible pair is linked. Several equal rows
between the same two accounts are linked by closest dates (every such pairing gives the same
totals). Anything else is only suggested, for a person to decide.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from enum import StrEnum
from uuid import UUID

from dollarguru.core.engine import EngineResult
from dollarguru.core.money import Money

ENGINE_VERSION = "transfers/2"
WINDOW_DAYS = 5  # PRD FR-025
MAX_SUGGESTIONS = 3  # per outgoing row, closest dates first


class Evidence(StrEnum):
    STRONG = "strong"
    ETRANSFER = "etransfer"
    ACCOUNT = "account"
    NONE = "none"
    AGAINST = "against"


@dataclass(frozen=True, slots=True)
class Leg:
    txn_id: UUID
    account_id: UUID
    amount: Money
    posted_on: date
    evidence: Evidence


@dataclass(frozen=True, slots=True, order=True)
class Pair:
    out_id: UUID
    in_id: UUID


@dataclass(frozen=True, slots=True)
class Pairing:
    linked: tuple[tuple[Pair, Decimal], ...]  # (pair, score); a row is in at most one pair
    suggested: tuple[tuple[Pair, Decimal], ...]


def _evident(a: Evidence, b: Evidence) -> bool:
    sides = {a, b}
    if Evidence.AGAINST in sides:
        return False
    if Evidence.STRONG in sides:
        return True
    if Evidence.ETRANSFER in sides:
        return sides == {Evidence.ETRANSFER}
    return Evidence.ACCOUNT in sides


def _days(out: Leg, inn: Leg) -> int:
    return abs((inn.posted_on - out.posted_on).days)


def _score(out: Leg, inn: Leg) -> Decimal:
    """How sure the match is, for the audit trail only: it never decides anything."""
    strong = [out.evidence, inn.evidence].count(Evidence.STRONG)
    base = {2: Decimal("1.000"), 1: Decimal("0.950")}.get(strong, Decimal("0.900"))
    return base - Decimal("0.010") * _days(out, inn)


def _groups(edges: Mapping[UUID, Sequence[Leg]], outs: Mapping[UUID, Leg]) -> list[list[UUID]]:
    """Connected groups of outgoing rows that share possible partners."""
    by_in: dict[UUID, list[UUID]] = defaultdict(list)
    for out_id, partners in edges.items():
        for p in partners:
            by_in[p.txn_id].append(out_id)
    seen: set[UUID] = set()
    groups: list[list[UUID]] = []
    for start in sorted(outs):
        if start in seen or not edges[start]:
            continue
        seen.add(start)
        group, todo = [start], [start]
        while todo:
            for p in edges[todo.pop()]:
                for other in by_in[p.txn_id]:
                    if other not in seen:
                        seen.add(other)
                        group.append(other)
                        todo.append(other)
        groups.append(sorted(group))
    return groups


def _closest(outs: Sequence[Leg], ins: Sequence[Leg], blocked: frozenset[Pair]) -> list[Pair]:
    """Link as many equal rows as possible, with the fewest days between them.

    Both sides are in date order and an optimal matching never needs to cross, so this is a
    small alignment table: best[i][j] = (pairs, -days) using the first i outs and j ins.
    """
    n, m = len(outs), len(ins)
    best = [[(0, 0)] * (m + 1) for _ in range(n + 1)]
    for i in range(1, n + 1):
        for j in range(1, m + 1):
            options = [best[i - 1][j], best[i][j - 1]]
            if _allowed(outs[i - 1], ins[j - 1], blocked):
                pairs, days = best[i - 1][j - 1]
                options.append((pairs + 1, days - _days(outs[i - 1], ins[j - 1])))
            best[i][j] = max(options)
    found: list[Pair] = []
    i, j = n, m
    while i and j:
        if best[i][j] == best[i - 1][j]:
            i -= 1
        elif best[i][j] == best[i][j - 1]:
            j -= 1
        else:
            i, j = i - 1, j - 1
            found.append(Pair(outs[i].txn_id, ins[j].txn_id))
    return found


def _allowed(out: Leg, inn: Leg, blocked: frozenset[Pair]) -> bool:
    return (
        out.account_id != inn.account_id
        and _days(out, inn) <= WINDOW_DAYS
        and _evident(out.evidence, inn.evidence)
        and Pair(out.txn_id, inn.txn_id) not in blocked
    )


def _order(leg: Leg) -> tuple[date, UUID]:
    return leg.posted_on, leg.txn_id


def pair(legs: Iterable[Leg], blocked: frozenset[Pair] = frozenset()) -> EngineResult[Pairing]:
    """Match `legs` (posted, current rows that are not linked yet).

    `blocked` holds pairs a person rejected or unlinked: they are never matched again.
    """
    pool = sorted(legs, key=_order)
    if len({x.txn_id for x in pool}) != len(pool):
        raise ValueError("a transaction appears twice")
    outs = {x.txn_id: x for x in pool if x.amount.is_negative()}
    ins: dict[tuple[str, int], list[Leg]] = defaultdict(list)
    for x in pool:
        if x.amount.is_positive():
            ins[x.amount.currency.code, x.amount.amount_minor].append(x)
    edges = {
        out.txn_id: [
            i
            for i in ins.get((out.amount.currency.code, -out.amount.amount_minor), [])
            if _allowed(out, i, blocked)
        ]
        for out in outs.values()
    }
    linked: list[tuple[Pair, Decimal]] = []
    suggested: list[tuple[Pair, Decimal]] = []
    by_id = {x.txn_id: x for x in pool}
    for group in _groups(edges, outs):
        rows = sorted((outs[o] for o in group), key=_order)
        partners = {p.txn_id: p for o in group for p in edges[o]}
        if len({r.account_id for r in rows}) == 1 == len({p.account_id for p in partners.values()}):
            target = linked
            pairs = _closest(rows, sorted(partners.values(), key=_order), blocked)
        else:
            target = suggested
            pairs = [
                Pair(o.txn_id, p.txn_id)
                for o in rows
                for p in sorted(edges[o.txn_id], key=lambda p, o=o: (_days(o, p), _order(p)))[
                    :MAX_SUGGESTIONS
                ]
            ]
        target.extend((p, _score(by_id[p.out_id], by_id[p.in_id])) for p in pairs)
    value = Pairing(tuple(sorted(linked)), tuple(sorted(suggested)))
    return EngineResult[Pairing].of(
        value, engine_version=ENGINE_VERSION, inputs={"legs": pool, "blocked": blocked}
    )


# What the outgoing side of a linked transfer is, by the account the money went to.
_PLAN_CATEGORY: Mapping[str, str] = {
    "TFSA": "savings_tfsa",
    "RRSP": "savings_rrsp",
    "SPOUSAL_RRSP": "savings_rrsp",
    "FHSA": "savings_fhsa",
    "RESP": "savings_resp",
}
_DEBT_CATEGORY: Mapping[str, str] = {
    "credit_card": "credit_card_payment",
    "mortgage": "mortgage_principal",
    "loan": "loan_principal",
    "line_of_credit": "loan_principal",
}
INVESTMENT_KINDS = frozenset({"investment", "fixed_income_holder"})
DEBT_KINDS = frozenset(_DEBT_CATEGORY)


@dataclass(frozen=True, slots=True)
class AccountFacts:
    kind: str  # an account_kind value
    registered_plan: str | None = None


PLAN_CATEGORIES = frozenset(_PLAN_CATEGORY.values())


def out_category(source: AccountFacts, target: AccountFacts, worded: str | None = None) -> str:
    """The category of the outgoing side; the incoming side is always `transfer` (FR-032).

    `worded` is the category the bank's wording gives the outgoing row. When nobody has said
    which plan the target is, a plan the wording names ("TFSA CONTRIBUTION") is kept.

    A contribution is money that enters a registered plan or an investment account from outside
    one. Moving money between two plans (a TFSA transfer, RRSP to RRIF) is not a contribution.
    """
    if target.kind in _DEBT_CATEGORY:
        return _DEBT_CATEGORY[target.kind]
    if target.kind in INVESTMENT_KINDS and source.registered_plan is None:
        if target.registered_plan is not None:
            return _PLAN_CATEGORY.get(target.registered_plan, "transfer")
        if source.kind not in INVESTMENT_KINDS:
            return worded if worded in PLAN_CATEGORIES else "savings_non_registered"
    return "transfer"
