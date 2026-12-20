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


def squash(text: str) -> str:
    """Text without whitespace, casefolded. Some statements (RBC's) are typeset so tightly that
    the text layer runs a phrase's words together ("Openingbalance"); matching on squashed text
    reads both spellings the same."""
    return re.sub(r"\s+", "", text).casefold()


def match(template: PdfTemplate, first_page: str) -> bool:
    text = squash(first_page)
    return all(squash(p) in text for p in template.fingerprint)


def _spaced(value: str) -> str:
    """ "October2,2026" -> "October 2, 2026", so run-together dates parse."""
    value = re.sub(r"(?<=[A-Za-z])(?=\d)", " ", value)
    value = re.sub(r",(?=\d)", ", ", value)
    return " ".join(value.split())


def _period(template: PdfTemplate, text: str) -> tuple[date, date]:
    m = re.search(template.period, text, re.IGNORECASE)
    if m is None:
        raise StatementError("no_period", "statement period not found")
    return (
        date_formats.parse(_spaced(m["from"]), template.period_format),
        date_formats.parse(_spaced(m["to"]), template.period_format),
    )


_ON_DATE = r"(?:\s*on\s*[A-Za-z]+\.?\s*\d{1,2},?\s*\d{4})?"


def _labelled_amount(labels: Sequence[str], text: str, cur: str) -> Any:
    """The amount after a label such as "Closing balance", allowing run-together words and an
    "on <date>" between them ("Yourclosingbalanceon November1,2026 =$1,234.56")."""
    for label in labels:
        words = r"\s*".join(re.escape(w) for w in label.split())
        pattern = words + _ON_DATE + r"[^\n\d(-]*(" + _MONEY + ")"
        m = re.search(pattern, text, re.IGNORECASE)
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
    text = squash(_line_text(line))
    if not all(squash(label) in text for label, role in template.columns if role != "skip"):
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
    rows = _table_rows(template, pages, start, end, cur, sign)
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


MARGIN = 8.0  # points: words starting this far left of the first column are margin print


@dataclass(slots=True)
class _Pending:
    """A description line that has no amount yet: either the first line of a row whose amounts
    print on the next line (RBC), or the wrapped tail of the row before."""

    when: date | None
    text: str


def _table_rows(  # noqa: PLR0912 - one pass over a printed table, branch per line type
    template: PdfTemplate,
    pages: Sequence[Sequence[_Word]],
    start: date,
    end: date,
    cur: str,
    sign: int,
) -> list[ParsedRow]:
    """Rows of the transaction table, page by page.

    A dated line starts a day; later rows of the same day print no date. A line with amounts is
    a row. A line with only a description is held: if the next line with amounts has no date
    of its own, the held text begins that row (RBC prints a row's first description line, then
    a reference line carrying the amounts); otherwise it was the tail of the previous row.
    Lines with only a balance ("Opening balance") and words in the left margin are skipped.
    """
    rows: list[ParsedRow] = []
    day: date | None = None
    for page in pages:
        cols: list[_Col] | None = None
        pending: _Pending | None = None
        for line in _lines(page):
            if cols is None:
                cols = _header(line, template)
                continue
            if any(squash(_line_text(line)).startswith(squash(s)) for s in template.stop):
                break
            left = cols[0].x0 - MARGIN
            cells: dict[str, list[str]] = {}
            for w in line:
                if w.x0 >= left:
                    cells.setdefault(_assign(w, cols), []).append(w.text)
            dated = _row_date(" ".join(cells.get("date", [])), start, end)
            desc = " ".join(cells.get("description", []))
            money = {
                r: " ".join(cells[r])
                for r in ("debit", "credit", "amount", "balance")
                if cells.get(r)
            }
            has_amount = bool({"debit", "credit", "amount"} & money.keys())
            if not has_amount:
                if money or not desc:
                    continue  # "Opening balance 1,234.56" and blank-ish lines
                if pending is not None and dated is None:
                    pending.text = f"{pending.text} {desc}"
                    continue
                _attach_tail(rows, pending)
                day = dated or day
                pending = _Pending(dated, desc)
                continue
            if dated is not None:
                _attach_tail(rows, pending)
                pending = None
                day = dated
            if pending is not None:
                desc = f"{pending.text} {desc}".strip()
                day = pending.when or day
                pending = None
            if day is None:
                continue  # amounts before any date: not a transaction row
            rows.append(_row(template, day, desc, money, cur, sign))
            if len(rows) > MAX_ROWS:
                raise StatementError("too_many_rows")
        _attach_tail(rows, pending)
    return rows


def _attach_tail(rows: list[ParsedRow], pending: _Pending | None) -> None:
    if pending is None or not rows:
        return
    last = rows[-1]
    rows[-1] = ParsedRow(
        last.account_key,
        last.posted_on,
        last.amount,
        f"{last.description} {pending.text}",
        balance_after=last.balance_after,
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
    # Rebuilt from import_sniff.py layouts of Rahul's Sep and Oct 2026 statements (2026-12-20):
    # "Your RBC personal banking account statement"; a summary ("Your opening balance on
    # <date>", deposits, withdrawals, "Your closing balance on <date>"); a table "Date |
    # Description | Withdrawals ($) | Deposits ($) | Balance ($)" with "02Oct" dates printed
    # only on a day's first row, and most rows on two lines (description, then a reference line
    # with the amounts). The text layer runs most words together.
    fingerprint=("rbc personal banking", "opening balance", "closing balance"),
    columns=(
        ("date", "date"),
        ("description", "description"),
        ("withdrawals", "debit"),
        ("deposits", "credit"),
        ("balance", "balance"),
    ),
    opening=("your opening balance", "opening balance"),
    closing=("your closing balance", "closing balance"),
    period=(
        r"from\s*(?P<from>[A-Za-z]+\s*\d{1,2},?\s*\d{4})\s*"
        r"to\s*(?P<to>[A-Za-z]+\s*\d{1,2},?\s*\d{4})"
    ),
    period_format="Mon DD, YYYY",
    stop=("closing balance",),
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
        r"statement\s*from\s*(?P<from>[A-Za-z]+\s*\d{1,2},?\s*\d{4})\s*"
        r"to\s*(?P<to>[A-Za-z]+\s*\d{1,2},?\s*\d{4})"
    ),
    period_format="Mon DD, YYYY",
    stop=("new balance", "total account balance"),
    negate=True,  # purchases print positive and payments negative; the ledger wants outflows < 0
    liability=True,
    provisional=True,
)

PDF_TEMPLATES: tuple[PdfTemplate, ...] = (RBC_CHEQUING, RBC_CREDIT_CARD)
