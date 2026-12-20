"""CSV statements: built-in institution profiles, saved household mappings, or the generic
column mapper (FR-006; docs/specs/M1.2.md §3.3-§3.4).

`read_table` sniffs encoding and delimiter and finds the header. A header *signature* (a hash of
the normalized labels, or of the column shapes for a headerless file) selects a profile or a
saved mapping. Without one, the result asks the person to map the columns. Values stay text and
are never evaluated.
"""

from __future__ import annotations

import codecs
import csv
import hashlib
import io
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date
from typing import Any

from dollarguru.contexts.connectivity.domain.importers.model import (
    MAX_ROWS,
    CsvShape,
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

SAMPLE_ROWS = 5
_AMOUNT = re.compile(r"^\(?[-+]?\$?\s?[\d,]*\.?\d+\)?-?$")


@dataclass(frozen=True, slots=True)
class ColumnMapping:
    """Column indexes (0-based). Exactly one of `amounts` or `debit`/`credit` is used.

    `amounts` maps a column to its currency (RBC exports a CAD$ and a USD$ column; a row's amount
    is in whichever is filled). `negate` flips signs for files that write outflows as positive.
    """

    date: int
    description: tuple[int, ...]
    amounts: tuple[tuple[int, str], ...] = ()
    debit: int | None = None
    credit: int | None = None
    balance: int | None = None
    account: int | None = None  # a column holding the account number, when rows mix accounts
    kind: int | None = None  # a column naming the account type (see `kinds`)
    kinds: tuple[tuple[str, str], ...] = ()  # (value casefolded, account_kind)
    negate: bool = False
    negate_kinds: tuple[str, ...] = ()  # account kinds whose outflows are written positive
    skip_values: tuple[tuple[int, str], ...] = ()  # rows to ignore, e.g. (status col, "pending")
    currency: str = "CAD"
    # A column saying which way the money went ("Debit"/"Credit"), when the file's own sign
    # cannot be trusted across account types: the amount's size is kept, its sign comes from
    # here. A value not listed leaves the file's sign as it is.
    direction: int | None = None
    directions: tuple[tuple[str, int], ...] = ()  # (value casefolded, -1 out / +1 in)
    account_kind: str | None = None  # every account in the file is of this kind

    def to_json(self) -> dict[str, Any]:
        return {
            "date": self.date,
            "description": list(self.description),
            "amounts": [[c, cur] for c, cur in self.amounts],
            "debit": self.debit,
            "credit": self.credit,
            "balance": self.balance,
            "account": self.account,
            "negate": self.negate,
            "currency": self.currency,
        }

    @classmethod
    def from_json(cls, data: Mapping[str, Any]) -> ColumnMapping:
        """A mapping the person made (or saved). Only plain column indexes are accepted."""

        def col(name: str) -> int | None:
            v = data.get(name)
            if v is None:
                return None
            if not isinstance(v, int) or isinstance(v, bool) or v < 0:
                raise StatementError("bad_mapping", f"{name} must be a column index")
            return v

        date_col = col("date")
        desc = data.get("description") or []
        if date_col is None or not isinstance(desc, list) or not desc:
            raise StatementError("bad_mapping", "date and description are required")
        amounts = tuple((int(c), str(cur).upper()) for c, cur in data.get("amounts") or [])
        mapping = cls(
            date=date_col,
            description=tuple(int(d) for d in desc),  # pyright: ignore[reportUnknownArgumentType]
            amounts=amounts,
            debit=col("debit"),
            credit=col("credit"),
            balance=col("balance"),
            account=col("account"),
            negate=bool(data.get("negate", False)),
            currency=str(data.get("currency") or "CAD").upper(),
        )
        if not mapping.amounts and mapping.debit is None and mapping.credit is None:
            raise StatementError("bad_mapping", "an amount column, or debit/credit, is required")
        return mapping

    def columns(self) -> set[int]:
        cols = {self.date, *self.description, *(c for c, _ in self.amounts)}
        cols |= {
            c
            for c in (self.debit, self.credit, self.balance, self.account, self.kind)
            if c is not None
        }
        return cols


@dataclass(frozen=True, slots=True)
class CsvProfile:
    key: str  # e.g. "rbc"
    version: int
    institution: str  # refdata institution key
    header: tuple[str, ...] | None  # normalized labels; None for a headerless layout
    shape: tuple[str, ...] | None  # for headerless layouts: per column "date"/"amount"/"text"/"-"
    mapping: ColumnMapping
    date_format: str | None = None  # None: detect
    provisional: bool = False  # built from public descriptions, not yet from your files
    aliases: tuple[tuple[str, ...], ...] = field(default=())

    @property
    def parser(self) -> str:
        return f"csv:{self.key}@{self.version}"


@dataclass(frozen=True, slots=True)
class Table:
    header: tuple[str, ...] | None
    rows: tuple[tuple[str, ...], ...]
    columns: int
    signature: str


def _decode(data: bytes) -> str:
    if data.startswith(codecs.BOM_UTF8):
        return data[3:].decode("utf-8")
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        return data.decode("cp1252", errors="replace")


def normalize_label(label: str) -> str:
    return " ".join(label.replace("\ufeff", "").split()).casefold()


def _shape(cell: str) -> str:
    v = cell.strip()
    if not v:
        return "-"
    if date_formats.detect([v], date(2100, 1, 1)).value.candidates:
        return "date"
    if _AMOUNT.match(v):
        return "amount"
    return "text"


def read_table(data: bytes) -> Table:
    text = _decode(data)
    sample = "\n".join(text.splitlines()[:30])
    try:
        delimiter = csv.Sniffer().sniff(sample, delimiters=",;\t|").delimiter
    except csv.Error:
        delimiter = ","
    rows = [
        tuple(c.strip() for c in r)
        for r in csv.reader(io.StringIO(text), delimiter=delimiter)
        if any(c.strip() for c in r)
    ]
    if not rows:
        raise StatementError("no_rows")
    if len(rows) > MAX_ROWS + 1:
        raise StatementError("too_many_rows")
    widths: dict[int, int] = {}
    for r in rows:
        widths[len(r)] = widths.get(len(r), 0) + 1
    columns = max(widths, key=lambda w: (widths[w], w))
    start = next(i for i, r in enumerate(rows) if len(r) == columns)
    first = rows[start]
    has_header = not any(_shape(c) in {"date", "amount"} for c in first)
    header = tuple(first) if has_header else None
    body = rows[start + 1 :] if has_header else rows[start:]
    body = tuple(r + ("",) * (columns - len(r)) for r in body)
    if header is not None:
        basis = "h|" + "|".join(normalize_label(h) for h in header)
    else:
        basis = "s|" + "|".join(_shape(c) for c in (body[0] if body else ()))
    signature = hashlib.sha256(basis.encode()).hexdigest()[:32]
    return Table(header, body, columns, signature)


def _profile_for(table: Table, profiles: Sequence[CsvProfile]) -> CsvProfile | None:
    for p in profiles:
        if table.header is not None and p.header is not None:
            labels = tuple(normalize_label(h) for h in table.header)
            if labels == p.header or labels in p.aliases:
                return p
        if table.header is None and p.shape is not None and table.rows:
            shapes = tuple(_shape(c) for c in table.rows[0])
            if len(shapes) == len(p.shape) and all(
                s in (want, "-") or want == "-" for s, want in zip(shapes, p.shape, strict=True)
            ):
                return p
    return None


def parse(
    data: bytes,
    *,
    as_of: date,
    profiles: Sequence[CsvProfile],
    saved: Mapping[str, ColumnMapping],
    mapping: ColumnMapping | None = None,
    date_format: str | None = None,
) -> ParseResult:
    table = read_table(data)
    profile = None if mapping is not None else _profile_for(table, profiles)
    chosen = mapping or (profile.mapping if profile else saved.get(table.signature))
    if chosen is None:
        shape = CsvShape(table.header, table.rows[:SAMPLE_ROWS], table.columns, table.signature)
        return ParseResult(format="csv", needs=Needs(mapping=shape), signature=table.signature)
    if max(chosen.columns()) >= table.columns:
        raise StatementError("bad_mapping", "the mapping names a column the file does not have")
    rows = [r for r in table.rows if not _skipped(r, chosen)]
    fmt = date_format or (profile.date_format if profile else None)
    if fmt is None:
        found = date_formats.detect([r[chosen.date] for r in rows], as_of).value
        if not found.candidates:
            raise StatementError("bad_date", "no date format fits every row")
        if found.chosen is None:
            return ParseResult(
                format="csv", needs=Needs(date_formats=found.candidates), signature=table.signature
            )
        fmt = found.chosen
    statement = _build(rows, chosen, fmt, profile)
    return ParseResult(format="csv", statement=statement, signature=table.signature)


def _skipped(row: Sequence[str], m: ColumnMapping) -> bool:
    return any(row[c].strip().casefold() == v for c, v in m.skip_values)


def _amount(row: Sequence[str], m: ColumnMapping) -> tuple[Any, str]:
    for col, cur in m.amounts:
        if row[col].strip():
            return parse_amount(row[col], currency(cur)), cur
    cur = currency(m.currency)
    if m.debit is not None and row[m.debit].strip():
        return -abs(parse_amount(row[m.debit], cur)), cur.code
    if m.credit is not None and row[m.credit].strip():
        return abs(parse_amount(row[m.credit], cur)), cur.code
    raise StatementError("bad_row", "a row has no amount")


def _build(
    rows: Sequence[Sequence[str]], m: ColumnMapping, fmt: str, profile: CsvProfile | None
) -> ParsedStatement:
    kinds = dict(m.kinds)
    accounts: dict[tuple[str, str], ParsedAccount] = {}
    parsed: list[ParsedRow] = []
    for row in rows:
        amount, cur = _amount(row, m)
        number = row[m.account].strip() if m.account is not None else None
        kind = kinds.get(row[m.kind].strip().casefold()) if m.kind is not None else None
        kind = kind or m.account_kind
        if m.negate or (kind is not None and kind in m.negate_kinds):
            amount = -amount
        if m.direction is not None:
            way = dict(m.directions).get(row[m.direction].strip().casefold())
            if way is not None:
                amount = abs(amount) if way > 0 else -abs(amount)
        key = (number or "", cur)
        if key not in accounts:
            accounts[key] = ParsedAccount(
                key=str(len(accounts)), currency=cur, number=number or None, kind=kind
            )
        balance = None
        if m.balance is not None and row[m.balance].strip():
            balance = parse_amount(row[m.balance], currency(cur))
        # Exports pad descriptions with runs of spaces; one space is the same text.
        description = " ".join(" ".join(row[c] for c in m.description).split())
        parsed.append(
            ParsedRow(
                account_key=accounts[key].key,
                posted_on=date_formats.parse(row[m.date], fmt),
                amount=amount,
                description=description or "Transaction",
                balance_after=balance,
            )
        )
    return ParsedStatement(
        format="csv",
        parser=profile.parser if profile else "csv:mapped@1",
        institution=profile.institution if profile else None,
        accounts=tuple(accounts.values()),
        rows=tuple(parsed),
        date_format=fmt,
        warnings=("provisional_profile",) if profile and profile.provisional else (),
    )
