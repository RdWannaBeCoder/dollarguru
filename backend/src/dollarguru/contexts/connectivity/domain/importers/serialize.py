"""JSON form of a parse result (docs/specs/M1.2.md §3.10).

The parser child process writes this to its stdout, and the worker reads it back; the worker also
stores the statement in `extraction.result` once every full account number in it has been
replaced by its last four digits and a keyed hash (`redact`). Money is always a decimal string.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import replace
from datetime import date
from decimal import Decimal
from typing import Any

from dollarguru.contexts.connectivity.domain.importers.model import (
    CsvShape,
    Needs,
    ParsedAccount,
    ParsedGic,
    ParsedPosition,
    ParsedRow,
    ParsedStatement,
    ParseResult,
    StatementError,
)
from dollarguru.core.money import Money

_ACCOUNT_MONEY = ("opening", "closing", "available", "total_debits", "total_credits", "cash")
_ACCOUNT_DATES = ("closing_on", "period_from", "period_to")


def _money(value: Money | None) -> dict[str, str] | None:
    return None if value is None else value.to_json()


def _read_money(value: Any) -> Money | None:
    return None if value is None else Money.from_json(value)


def _read_date(value: Any) -> date | None:
    return None if value is None else date.fromisoformat(value)


def account_to_json(a: ParsedAccount) -> dict[str, Any]:
    out: dict[str, Any] = {
        "key": a.key,
        "currency": a.currency,
        "number": a.number,
        "name": a.name,
        "kind": a.kind,
        "last4": a.last4,
        "registered_plan": a.registered_plan,
        "balances_in_text": a.balances_in_text,
    }
    out.update({k: _money(getattr(a, k)) for k in _ACCOUNT_MONEY})
    out.update({k: (v.isoformat() if (v := getattr(a, k)) else None) for k in _ACCOUNT_DATES})
    return out


def account_from_json(d: Mapping[str, Any]) -> ParsedAccount:
    return ParsedAccount(
        key=str(d["key"]),
        currency=str(d["currency"]),
        number=d.get("number"),
        name=d.get("name"),
        kind=d.get("kind"),
        last4=d.get("last4"),
        registered_plan=d.get("registered_plan"),
        balances_in_text=d.get("balances_in_text"),
        cash=_read_money(d.get("cash")),
        opening=_read_money(d.get("opening")),
        closing=_read_money(d.get("closing")),
        closing_on=_read_date(d.get("closing_on")),
        available=_read_money(d.get("available")),
        period_from=_read_date(d.get("period_from")),
        period_to=_read_date(d.get("period_to")),
        total_debits=_read_money(d.get("total_debits")),
        total_credits=_read_money(d.get("total_credits")),
    )


def row_to_json(r: ParsedRow) -> dict[str, Any]:
    return {
        "account": r.account_key,
        "posted_on": r.posted_on.isoformat(),
        "amount": r.amount.to_json(),
        "description": r.description,
        "fitid": r.fitid,
        "balance_after": _money(r.balance_after),
        "kind": r.kind,
        "confidence": None if r.confidence is None else str(r.confidence),
        "in_text_layer": r.in_text_layer,
        "activity": r.activity,
    }


def row_from_json(d: Mapping[str, Any]) -> ParsedRow:
    confidence = d.get("confidence")
    return ParsedRow(
        account_key=str(d["account"]),
        posted_on=date.fromisoformat(d["posted_on"]),
        amount=Money.from_json(d["amount"]),
        description=str(d["description"]),
        fitid=d.get("fitid"),
        balance_after=_read_money(d.get("balance_after")),
        kind=d.get("kind"),
        confidence=None if confidence is None else Decimal(confidence),
        in_text_layer=d.get("in_text_layer"),
        activity=d.get("activity"),
    )


def _number(value: Decimal | None) -> str | None:
    return None if value is None else format(value, "f")


def _read_number(value: Any) -> Decimal | None:
    return None if value is None else Decimal(value)


def _day(value: date | None) -> str | None:
    return None if value is None else value.isoformat()


def position_to_json(p: ParsedPosition) -> dict[str, Any]:
    return {
        "account": p.account_key,
        "name": p.name,
        "symbol": p.symbol,
        "units": _number(p.units),
        "price": _number(p.price),
        "value": _money(p.value),
        "as_of": _day(p.as_of),
        "book_cost": _money(p.book_cost),
        "in_text_layer": p.in_text_layer,
    }


def position_from_json(d: Mapping[str, Any]) -> ParsedPosition:
    return ParsedPosition(
        account_key=str(d["account"]),
        name=str(d["name"]),
        symbol=d.get("symbol"),
        units=_read_number(d.get("units")),
        price=_read_number(d.get("price")),
        value=_read_money(d.get("value")),
        as_of=_read_date(d.get("as_of")),
        book_cost=_read_money(d.get("book_cost")),
        in_text_layer=d.get("in_text_layer"),
    )


def gic_to_json(g: ParsedGic) -> dict[str, Any]:
    return {
        "account": g.account_key,
        "name": g.name,
        "principal": g.principal.to_json(),
        "rate_pct": _number(g.rate_pct),
        "issued_on": _day(g.issued_on),
        "matures_on": _day(g.matures_on),
        "compounding": g.compounding,
        "payout": g.payout,
        "redeemable": g.redeemable,
        "maturity_value": _money(g.maturity_value),
        "in_text_layer": g.in_text_layer,
    }


def gic_from_json(d: Mapping[str, Any]) -> ParsedGic:
    return ParsedGic(
        account_key=str(d["account"]),
        name=str(d["name"]),
        principal=Money.from_json(d["principal"]),
        rate_pct=_read_number(d.get("rate_pct")),
        issued_on=_read_date(d.get("issued_on")),
        matures_on=_read_date(d.get("matures_on")),
        compounding=d.get("compounding"),
        payout=d.get("payout"),
        redeemable=d.get("redeemable"),
        maturity_value=_read_money(d.get("maturity_value")),
        in_text_layer=d.get("in_text_layer"),
    )


def statement_to_json(s: ParsedStatement) -> dict[str, Any]:
    return {
        "format": s.format,
        "parser": s.parser,
        "institution": s.institution,
        "accounts": [account_to_json(a) for a in s.accounts],
        "rows": [row_to_json(r) for r in s.rows],
        "date_format": s.date_format,
        "warnings": list(s.warnings),
        "positions": [position_to_json(p) for p in s.positions],
        "gics": [gic_to_json(g) for g in s.gics],
    }


def statement_from_json(d: Mapping[str, Any]) -> ParsedStatement:
    return ParsedStatement(
        format=str(d["format"]),
        parser=str(d["parser"]),
        institution=d.get("institution"),
        accounts=tuple(account_from_json(a) for a in d["accounts"]),
        rows=tuple(row_from_json(r) for r in d["rows"]),
        date_format=d.get("date_format"),
        warnings=tuple(d.get("warnings") or ()),
        positions=tuple(position_from_json(p) for p in d.get("positions") or ()),
        gics=tuple(gic_from_json(g) for g in d.get("gics") or ()),
    )


def result_to_json(r: ParseResult) -> dict[str, Any]:
    shape = r.needs.mapping
    return {
        "format": r.format,
        "signature": r.signature,
        "statement": None if r.statement is None else statement_to_json(r.statement),
        "needs": {
            "date_formats": list(r.needs.date_formats),
            "unknown_pdf": r.needs.unknown_pdf,
            "mapping": None
            if shape is None
            else {
                "header": None if shape.header is None else list(shape.header),
                "sample": [list(row) for row in shape.sample],
                "columns": shape.columns,
                "signature": shape.signature,
            },
        },
    }


def result_from_json(d: Mapping[str, Any]) -> ParseResult:
    needs = d.get("needs") or {}
    shape = needs.get("mapping")
    return ParseResult(
        format=str(d["format"]),
        signature=d.get("signature"),
        statement=None if d.get("statement") is None else statement_from_json(d["statement"]),
        needs=Needs(
            date_formats=tuple(needs.get("date_formats") or ()),
            unknown_pdf=bool(needs.get("unknown_pdf")),
            mapping=None
            if shape is None
            else CsvShape(
                header=None if shape.get("header") is None else tuple(shape["header"]),
                sample=tuple(tuple(row) for row in shape["sample"]),
                columns=int(shape["columns"]),
                signature=str(shape["signature"]),
            ),
        ),
    )


def redact(s: ParsedStatement, number_hash: Callable[[str], str]) -> ParsedStatement:
    """The statement with each full account number replaced by `number_hash(number)`.

    `number` then holds the keyed hash (prefixed `hmac:`) and `last4` the last four digits, which
    is all the preview, the account link and the next file's matching need.
    """
    accounts = []
    for a in s.accounts:
        if a.number is None or a.number.startswith("hmac:"):
            accounts.append(a)
            continue
        accounts.append(replace(a, number=number_hash(a.number), last4=a.mask))
    return replace(s, accounts=tuple(accounts))


def require_redacted(s: ParsedStatement) -> None:
    for a in s.accounts:
        if a.number is not None and not a.number.startswith("hmac:"):
            raise StatementError("internal", "an account number was about to be stored")
