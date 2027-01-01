"""The investment side of a statement import (docs/specs/M1.4.md §3.5, §3.6).

What Claude copied from an investment statement or GIC confirmation becomes typed rows,
positions and GIC terms here, without calculating anything: amounts go through `Money.of`, and
the direction of a row comes from its activity type. Positions and terms a person chose to keep
become `holding` raw records, marked as estimates. No ledger fact is made from them, so they can
never change a balance (FR-111).
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence, Set
from dataclasses import dataclass, replace
from datetime import date
from decimal import Decimal
from typing import Any

from dollarguru.contexts.connectivity.application.import_ports import BatchRow
from dollarguru.contexts.connectivity.domain.adapter import RawItem
from dollarguru.contexts.connectivity.domain.importers.model import (
    ParsedAccount,
    ParsedGic,
    ParsedPosition,
    ParsedRow,
    ParsedStatement,
    currency,
)
from dollarguru.contexts.connectivity.domain.importers.serialize import (
    gic_to_json,
    position_to_json,
)
from dollarguru.contexts.documents.application.extraction import (
    DraftAccount,
    DraftRow,
    StatementDraft,
)
from dollarguru.core.money import Money
from dollarguru.engines import investment_flows, statement_checks
from dollarguru.engines.investment_flows import Activity
from dollarguru.engines.transfers import INVESTMENT_KINDS

GIC = "gic"  # Claude's word for the account of a GIC confirmation


def file_kind(draft_kind: str | None) -> str | None:
    return "fixed_income_holder" if draft_kind == GIC else draft_kind


def _in_text(numbers: Iterable[Decimal | None], printed: Set[Decimal]) -> bool | None:
    """Every number is in the PDF's text layer; None when it has none, or there is no number."""
    known = [n for n in numbers if n is not None]
    if not printed or not known:
        return None
    return all(abs(n) in printed for n in known)


def account_facts(
    draft: StatementDraft, a: DraftAccount, parsed: ParsedAccount, printed: Set[Decimal]
) -> ParsedAccount:
    """`parsed` with what only an investment or GIC account has."""
    if parsed.kind not in INVESTMENT_KINDS:
        return parsed
    cur = currency(a.currency)
    out = replace(
        parsed,
        registered_plan=a.plan,
        cash=None if a.cash is None else Money.of(a.cash, cur),
        balances_in_text=_in_text((a.opening, a.closing, a.cash), printed),
    )
    if out.closing is not None and out.closing_on is None:
        days = [p.as_of for p in draft.positions if p.account == a.key and p.as_of]
        out = replace(out, closing_on=max(days, default=None))
    gics = [g for g in draft.gics if g.account == a.key]
    if out.closing is None and gics and out.kind == "fixed_income_holder":
        # A GIC confirmation prints no balance: the account is worth its principal from the day
        # the last of them was issued. Accrued interest is M2.3's engine.
        issued = [g.issue_date for g in gics if g.issue_date]
        total = Money.zero(cur)
        for g in gics:
            total += Money.of(g.principal, cur)
        out = replace(out, closing=total, closing_on=max(issued, default=None))
    return out


def activity_of(r: DraftRow, account: ParsedAccount) -> Activity | None:
    if account.kind not in INVESTMENT_KINDS:
        return None
    return Activity(r.activity) if r.activity else Activity.OTHER


def positions_of(
    draft: StatementDraft, accounts: Mapping[str, ParsedAccount], printed: Set[Decimal]
) -> tuple[tuple[ParsedPosition, ...], tuple[ParsedGic, ...]]:
    """Positions and GICs of the investment accounts; any on another kind are a misreading."""

    def money(amount: Decimal | None, account: str) -> Money | None:
        return None if amount is None else Money.of(amount, currency(accounts[account].currency))

    positions = tuple(
        ParsedPosition(
            account_key=p.account,
            name=p.name,
            symbol=p.symbol,
            units=p.units,
            price=p.price,
            value=money(p.value, p.account),
            as_of=p.as_of or accounts[p.account].closing_on,
            book_cost=money(p.book_cost, p.account),
            in_text_layer=_in_text(p.numbers, printed),
        )
        for p in draft.positions
        if accounts[p.account].kind in INVESTMENT_KINDS
    )
    gics = tuple(
        ParsedGic(
            account_key=g.account,
            name=g.name,
            principal=Money.of(g.principal, currency(accounts[g.account].currency)),
            rate_pct=g.rate_percent,
            issued_on=g.issue_date,
            matures_on=g.maturity_date,
            compounding=g.compounding,
            payout=g.payout,
            redeemable=g.redeemable,
            maturity_value=money(g.maturity_value, g.account),
            in_text_layer=_in_text(g.numbers, printed),
        )
        for g in draft.gics
        if accounts[g.account].kind in INVESTMENT_KINDS
    )
    return positions, gics


def check_input(s: ParsedStatement, a: ParsedAccount) -> statement_checks.Investments | None:
    """What the statement checks need for an investment account; None for any other, and for
    files that carry no activity types, positions or terms (a CSV of an investment account)."""
    mine = [p for p in s.positions if p.account_key == a.key]
    gics = [g for g in s.gics if g.account_key == a.key]
    if a.kind not in INVESTMENT_KINDS:
        return None
    return statement_checks.Investments(
        positions=[
            statement_checks.Position(p.value, p.units, p.price, p.in_text_layer) for p in mine
        ],
        gics=[statement_checks.Gic(g.issued_on, g.matures_on, g.in_text_layer) for g in gics],
        cash=a.cash,
        balances_in_text=a.balances_in_text,
    )


# ------------------------------------------------------------------ what enters the ledger


def outside_rows(options: Mapping[str, Any]) -> frozenset[int]:
    return frozenset(int(i) for i in options.get("outside_rows") or ())


def enters_ledger(row: ParsedRow, *, outside: bool) -> bool:
    if row.activity is None:
        return True
    activity = Activity(row.activity)
    booked = investment_flows.book(activity, row.amount, row.description, from_outside=outside)
    return booked.value is not None


@dataclass(frozen=True, slots=True)
class RowView:
    index: int
    activity: str
    enters_ledger: bool
    outside: bool  # a person said this purchase was paid from outside the account


@dataclass(frozen=True, slots=True)
class InvestmentsView:
    accounts: tuple[ParsedAccount, ...] = ()
    rows: tuple[RowView, ...] = ()
    positions: tuple[tuple[ParsedPosition, bool], ...] = ()  # (position, a check fails on it)
    gics: tuple[tuple[ParsedGic, bool], ...] = ()
    kept: bool | None = None  # None until the import is committed


def view(
    b: BatchRow, statement: ParsedStatement | None, checks: Mapping[str, Any]
) -> InvestmentsView:
    if statement is None:
        return InvestmentsView()
    outside = outside_rows(b.options)
    failing: dict[str, set[int]] = {"positions": set(), "gics": set()}
    for per_account in checks.values():
        for result in per_account.get("results", {}).values():
            for what, indexes in failing.items():
                if result["verdict"] == "fail":
                    indexes.update(result.get(what) or ())
    return InvestmentsView(
        accounts=tuple(a for a in statement.accounts if a.kind in INVESTMENT_KINDS),
        rows=tuple(
            RowView(i, r.activity, enters_ledger(r, outside=i in outside), i in outside)
            for i, r in enumerate(statement.rows)
            if r.activity is not None
        ),
        positions=tuple((p, i in failing["positions"]) for i, p in enumerate(statement.positions)),
        gics=tuple((g, i in failing["gics"]) for i, g in enumerate(statement.gics)),
        kept=None if b.committed_at is None else bool(b.options.get("include_positions")),
    )


# ------------------------------------------------------------------ what is kept


def holding_items(
    b: BatchRow, statement: ParsedStatement, external: Mapping[str, str], observed_at: Any
) -> list[RawItem]:
    """Positions and GIC terms as raw records, when the person chose to keep them."""
    if not b.options.get("include_positions"):
        return []

    def item(what: str, n: int, account_key: str, as_of: date | None, body: Any) -> RawItem:
        account = external[account_key]
        return RawItem(
            kind="holding",
            external_id=f"{b.batch_id}:{what}:{n}",
            payload={
                "batch": str(b.batch_id),
                "account": account,
                "source": "statement",
                "estimated": statement.parser.startswith("claude_vision"),
                "as_of": None if as_of is None else as_of.isoformat(),
                what: {k: v for k, v in body.items() if k not in {"account", "as_of"}},
            },
            observed_at=observed_at,
            batch_id=b.batch_id,
        )

    positions: Sequence[RawItem] = [
        item("position", n, p.account_key, p.as_of, position_to_json(p))
        for n, p in enumerate(statement.positions)
    ]
    gics = [
        item(GIC, n, g.account_key, g.issued_on, gic_to_json(g))
        for n, g in enumerate(statement.gics)
    ]
    return [*positions, *gics]
