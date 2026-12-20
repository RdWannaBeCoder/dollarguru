"""QIF bank and credit-card files (FR-006). No account identity: the person picks the account.

Fields read: D (date), T/U (amount), P (payee), M (memo), N (number), ^ (end of record).
Dates use the shared detector, since QIF writers disagree on day and month order.
"""

from __future__ import annotations

from datetime import date

from dollarguru.contexts.connectivity.domain.importers.model import (
    MAX_ROWS,
    Needs,
    ParsedAccount,
    ParsedRow,
    ParsedStatement,
    ParseResult,
    StatementError,
    currency,
    parse_amount,
)
from dollarguru.engines import date_formats

VERSION = "qif@1"
_TYPES = {"bank": "chequing", "cash": "chequing", "ccard": "credit_card", "oth l": "loan"}


def looks_like_qif(data: bytes) -> bool:
    return data.lstrip()[:12].lower().startswith((b"!type:", b"!account"))


def _records(text: str) -> tuple[str | None, list[dict[str, str]]]:
    kind: str | None = None
    records: list[dict[str, str]] = []
    current: dict[str, str] = {}
    for raw in text.splitlines():
        line = raw.rstrip()
        if not line:
            continue
        if line.startswith("!"):
            if line.lower().startswith("!type:"):
                kind = _TYPES.get(line[6:].strip().lower(), kind)
        elif line.startswith("^"):
            if current:
                records.append(current)
            current = {}
            if len(records) > MAX_ROWS:
                raise StatementError("too_many_rows")
        else:
            current.setdefault(line[0], line[1:].strip())
    if current:
        records.append(current)
    return kind, records


def parse(data: bytes, *, as_of: date, date_format: str | None, currency_code: str) -> ParseResult:
    kind, records = _records(data.decode("utf-8", errors="replace"))
    if not records:
        raise StatementError("no_rows")
    # Quicken writes 2-digit years as 1/2'26; normalize the apostrophe before detection.
    dates = [r.get("D", "").replace("'", "/").replace(" ", "") for r in records]
    fmt = date_format
    if fmt is None:
        found = date_formats.detect(dates, as_of).value
        if not found.candidates:
            raise StatementError("bad_date", "no date format fits every row")
        if found.chosen is None:
            return ParseResult(format="qif", needs=Needs(date_formats=found.candidates))
        fmt = found.chosen
    cur = currency(currency_code)
    rows: list[ParsedRow] = []
    for r, d in zip(records, dates, strict=True):
        amount = r.get("T") or r.get("U")
        if amount is None:
            raise StatementError("bad_row", "QIF record without an amount")
        payee, memo = r.get("P", ""), r.get("M", "")
        rows.append(
            ParsedRow(
                account_key="0",
                posted_on=date_formats.parse(d, fmt),
                amount=parse_amount(amount, cur),
                description=(payee if not memo or memo == payee else f"{payee} {memo}").strip()
                or "Transaction",
            )
        )
    statement = ParsedStatement(
        format="qif",
        parser=VERSION,
        institution=None,
        accounts=(ParsedAccount(key="0", currency=cur.code, kind=kind),),
        rows=tuple(rows),
        date_format=fmt,
    )
    return ParseResult(format="qif", statement=statement)
