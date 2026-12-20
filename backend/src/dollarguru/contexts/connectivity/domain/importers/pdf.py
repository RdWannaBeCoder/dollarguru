"""PDF statement templates (docs/specs/M1.2.md §3.3, Q3).

A template reads the PDF's own text layer with word positions (pdfplumber): it finds the
transaction table by its column headers, assigns each word to the column whose header sits above
it, joins wrapped description lines, and reads the opening and closing balances and the period
from labelled lines. No OCR runs on the server: a PDF with no text layer, or one no template
recognises, goes to the unknown-PDF path (Claude, with the person's consent per file).

Templates are data. They are PROVISIONAL until rebuilt from `tools/import_sniff.py` layouts of
your own statements; a provisional template adds a warning to every preview.
"""

from __future__ import annotations

import io
import re
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date
from typing import Any

from dollarguru.contexts.connectivity.domain.importers.model import (
    MAX_PAGES,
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

LINE_TOLERANCE = 3.0  # points: words whose tops differ by less sit on one line
_MONTHS = "jan|feb|mar|apr|may|jun|jul|aug|sep|sept|oct|nov|dec"
_SHORT_DATE = re.compile(rf"^(?P<m>{_MONTHS})\.? ?(?P<d>\d{{1,2}})$", re.IGNORECASE)
_DAY_MONTH = re.compile(rf"^(?P<d>\d{{1,2}}) ?(?P<m>{_MONTHS})\.?$", re.IGNORECASE)
_MONEY = r"\(?-?\$?[\d,]+\.\d{2}\)?(?:\s?(?:CR|DR))?"


@dataclass(frozen=True, slots=True)
class PdfTemplate:
    key: str
    version: int
    institution: str
    account_kind: str
    fingerprint: tuple[str, ...]  # every phrase must appear on page 1 (case-insensitive)
    # header label (casefolded, may be several words) → role:
    # date | description | debit | credit | amount | balance | skip
    columns: tuple[tuple[str, str], ...]
    opening: tuple[str, ...]  # labels before the opening balance
    closing: tuple[str, ...]
    period: str  # regex with named groups `from` and `to` (full dates in a known format)
    period_format: str  # a date_formats code for those groups
    stop: tuple[str, ...] = ()  # a line starting with one of these ends the table on that page
    negate: bool = False  # the statement prints outflows as positive (credit cards)
    liability: bool = False  # balances are owed: stored negative (docs/01 sign convention)
    provisional: bool = False

    @property
    def parser(self) -> str:
        return f"template:{self.key}@{self.version}"


@dataclass(frozen=True, slots=True)
class _Word:
    text: str
    x0: float
    x1: float
    top: float


def _lines(words: Sequence[_Word]) -> list[list[_Word]]:
    out: list[list[_Word]] = []
    for w in sorted(words, key=lambda w: (round(w.top), w.x0)):
        if out and abs(out[-1][0].top - w.top) < LINE_TOLERANCE:
            out[-1].append(w)
        else:
            out.append([w])
    return [sorted(line, key=lambda w: w.x0) for line in out]


def _line_text(line: Sequence[_Word]) -> str:
    return " ".join(w.text for w in line)


def read_pages(data: bytes) -> list[list[_Word]]:
    import pdfplumber  # noqa: PLC0415 - heavy import, only in the parser child process

    pages: list[list[_Word]] = []
    try:
        with pdfplumber.open(io.BytesIO(data)) as pdf:
            if len(pdf.pages) > MAX_PAGES:
                raise StatementError("too_many_pages")
            for page in pdf.pages:
                words: list[dict[str, Any]] = page.extract_words()
                pages.append(
                    [
                        _Word(str(w["text"]), float(w["x0"]), float(w["x1"]), float(w["top"]))
                        for w in words
                    ]
                )
    except StatementError:
        raise
    except Exception as exc:  # pdfminer raises many types on damaged files
        raise StatementError("bad_pdf", type(exc).__name__) from exc
    return pages


def page_text(pages: Sequence[Sequence[_Word]]) -> str:
    return "\n".join(_line_text(line) for page in pages for line in _lines(page))


def match(template: PdfTemplate, first_page: str) -> bool:
    text = first_page.casefold()
    return all(p.casefold() in text for p in template.fingerprint)


def _period(template: PdfTemplate, text: str) -> tuple[date, date]:
    m = re.search(template.period, text, re.IGNORECASE)
    if m is None:
        raise StatementError("no_period", "statement period not found")
    clean = lambda v: " ".join(v.split())  # noqa: E731
    return (
        date_formats.parse(clean(m["from"]), template.period_format),
        date_formats.parse(clean(m["to"]), template.period_format),
    )


def _labelled_amount(labels: Sequence[str], text: str, cur: str) -> Any:
    for label in labels:
        m = re.search(re.escape(label) + r"[^\n\d(-]*(" + _MONEY + ")", text, re.IGNORECASE)
        if m:
            return parse_amount(m.group(1), currency(cur))
    return None


def _row_date(text: str, start: date, end: date) -> date | None:
    """Statement rows print "Dec 3" or "03 Dec" with no year: take it from the period, and the
    year before when the month falls after the period's end month (a Dec-Jan statement)."""
    m = _SHORT_DATE.match(text) or _DAY_MONTH.match(text)
    if m is None:
        return None
    month = date_formats.parse(f"{m['m'][:3]} 1, 2000", "Mon DD, YYYY").month
    year = end.year if month <= end.month else end.year - 1
    if start.year == end.year:
        year = end.year
    try:
        return date(year, month, int(m["d"]))
    except ValueError:
        return None


@dataclass(slots=True)
class _Col:
    role: str
    x0: float
    x1: float


def _header(line: Sequence[_Word], template: PdfTemplate) -> list[_Col] | None:
    text = _line_text(line).casefold()
    if not all(label in text for label, role in template.columns if role != "skip"):
        return None
    cols: list[_Col] = []
    for label, role in template.columns:
        first = label.split()[0]
        word = next((w for w in line if w.text.casefold().startswith(first)), None)
        if word is not None:
            cols.append(_Col(role, word.x0, word.x1))
    cols.sort(key=lambda c: c.x0)
    return cols


def _assign(word: _Word, cols: Sequence[_Col]) -> str:
    """The column whose header is nearest on the left of the word's right edge, so a
    right-aligned amount under a header lands in that header's column."""
    best = cols[0]
    for c in cols:
        if c.role in {"debit", "credit", "amount", "balance"}:
            # numbers are right-aligned: compare right edges
            if word.x1 >= c.x0 - 2:
                best = c
        elif word.x0 >= c.x0 - 2:
            best = c
    return best.role


def parse(data: bytes, *, templates: Sequence[PdfTemplate], as_of: date) -> ParseResult:
    pages = read_pages(data)
    if not any(pages):
        return ParseResult(format="pdf", needs=Needs(unknown_pdf=True))
    first = "\n".join(_line_text(line) for line in _lines(pages[0]))
    template = next((t for t in templates if match(t, first)), None)
    if template is None:
        return ParseResult(format="pdf", needs=Needs(unknown_pdf=True))
    return ParseResult(format="pdf", statement=_read(template, pages, as_of))


def _read(template: PdfTemplate, pages: Sequence[Sequence[_Word]], as_of: date) -> ParsedStatement:
    text = page_text(pages)
    start, end = _period(template, text)
    cur = "CAD"
    sign = -1 if template.liability else 1
    opening = _labelled_amount(template.opening, text, cur)
    closing = _labelled_amount(template.closing, text, cur)
    rows: list[ParsedRow] = []
    for page in pages:
        cols: list[_Col] | None = None
        for line in _lines(page):
            joined = _line_text(line).casefold()
            if cols is None:
                cols = _header(line, template)
                continue
            if any(joined.startswith(s.casefold()) for s in template.stop):
                break
            cells: dict[str, list[str]] = {}
            for w in line:
                cells.setdefault(_assign(w, cols), []).append(w.text)
            when = _row_date(" ".join(cells.get("date", [])), start, end)
            desc = " ".join(cells.get("description", []))
            money = {
                r: " ".join(cells[r])
                for r in ("debit", "credit", "amount", "balance")
                if cells.get(r)
            }
            if when is None:
                if rows and desc and not money:  # a wrapped description line
                    last = rows[-1]
                    rows[-1] = ParsedRow(
                        last.account_key,
                        last.posted_on,
                        last.amount,
                        f"{last.description} {desc}",
                        balance_after=last.balance_after,
                    )
                continue
            if not ({"debit", "credit", "amount"} & money.keys()):
                continue  # "Opening balance" and similar lines carry no row amount
            rows.append(_row(template, when, desc, money, cur, sign))
            if len(rows) > MAX_ROWS:
                raise StatementError("too_many_rows")
    if not rows and opening is None:
        raise StatementError("no_rows", "template matched but no table was read")
    account = ParsedAccount(
        key="0",
        currency=cur,
        name=None,
        kind=template.account_kind,
        opening=opening * sign if opening is not None else None,
        closing=closing * sign if closing is not None else None,
        closing_on=end,
        period_from=start,
        period_to=end,
    )
    return ParsedStatement(
        format="pdf",
        parser=template.parser,
        institution=template.institution,
        accounts=(account,),
        rows=tuple(rows),
        warnings=("provisional_profile",) if template.provisional else (),
    )


def _row(
    template: PdfTemplate, when: date, desc: str, money: dict[str, str], cur: str, sign: int
) -> ParsedRow:
    c = currency(cur)
    if "amount" in money:
        amount = parse_amount(money["amount"], c)
    elif "debit" in money:
        amount = -abs(parse_amount(money["debit"], c))
    else:
        amount = abs(parse_amount(money["credit"], c))
    if template.negate:
        amount = -amount
    balance = parse_amount(money["balance"], c) * sign if "balance" in money else None
    return ParsedRow("0", when, amount, desc or "Transaction", balance_after=balance)


RBC_CHEQUING = PdfTemplate(
    key="rbc_chequing",
    version=1,
    institution="rbc",
    account_kind="chequing",
    fingerprint=("royal bank", "opening balance", "closing balance"),
    columns=(
        ("date", "date"),
        ("description", "description"),
        ("withdrawals", "debit"),
        ("deposits", "credit"),
        ("balance", "balance"),
    ),
    opening=("Opening Balance",),
    closing=("Closing Balance",),
    period=r"from (?P<from>[A-Za-z]+ \d{1,2},? \d{4}) to (?P<to>[A-Za-z]+ \d{1,2},? \d{4})",
    period_format="Mon DD, YYYY",
    stop=("closing balance",),
    provisional=True,
)

RBC_CREDIT_CARD = PdfTemplate(
    key="rbc_credit_card",
    version=1,
    institution="rbc",
    account_kind="credit_card",
    fingerprint=("rbc", "previous statement balance", "new balance"),
    columns=(
        ("transaction date", "date"),
        ("posting date", "skip"),
        ("activity description", "description"),
        ("amount", "amount"),
    ),
    opening=("Previous Statement Balance", "Previous Balance"),
    closing=("New Balance",),
    period=(
        r"statement from (?P<from>[A-Za-z]+ \d{1,2},? \d{4}) "
        r"to (?P<to>[A-Za-z]+ \d{1,2},? \d{4})"
    ),
    period_format="Mon DD, YYYY",
    stop=("new balance", "total account balance"),
    negate=True,  # purchases print positive and payments negative; the ledger wants outflows < 0
    liability=True,
    provisional=True,
)

PDF_TEMPLATES: tuple[PdfTemplate, ...] = (RBC_CHEQUING, RBC_CREDIT_CARD)
