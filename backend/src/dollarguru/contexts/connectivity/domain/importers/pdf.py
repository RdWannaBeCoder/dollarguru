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
from dataclasses import dataclass, replace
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
from dollarguru.core.money import Money
from dollarguru.engines import date_formats

LINE_TOLERANCE = 3.0  # points: words whose tops differ by less sit on one line
_MONTHS = "jan|feb|mar|apr|may|jun|jul|aug|sep|sept|oct|nov|dec"
_SHORT_DATE = re.compile(rf"^(?P<m>{_MONTHS})\.? ?(?P<d>\d{{1,2}})$", re.IGNORECASE)
_DAY_MONTH = re.compile(rf"^(?P<d>\d{{1,2}}) ?(?P<m>{_MONTHS})\.?$", re.IGNORECASE)
# Rows that print the year: "01 Dec 2026" (Tangerine bank) and "09-Nov-2026" (Tangerine card).
_FULL_DATE = re.compile(
    rf"^(?P<d>\d{{1,2}})[ -](?P<m>{_MONTHS})\.?[ -](?P<y>\d{{4}})$", re.IGNORECASE
)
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
    # One unsigned Amount column (Tangerine): a row's sign is the direction its running balance
    # moved. A row whose balance moved by a different amount keeps its sign and fails the
    # running-balance check, so it is flagged rather than guessed.
    sign_from_balance: bool = False
    # Opening and closing balances are rows of the table ("Opening Balance ... 1,234.56"),
    # read from their Balance column, not from a summary box.
    balances_from_rows: bool = False
    # Every transaction prints its date (Tangerine): a line with amounts and no date is a total
    # or a summary, never a row.
    dated_rows: bool = False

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
    """ "October2,2026" -> "October 2, 2026" and "Nov. 9" -> "Nov 9", so the dates parse."""
    value = value.replace(".", "")
    value = re.sub(r"(?<=[A-Za-z])(?=\d)", " ", value)
    value = re.sub(r",(?=\d)", ", ", value)
    return " ".join(value.split())


def _period(template: PdfTemplate, text: str) -> tuple[date, date]:
    m = re.search(template.period, text, re.IGNORECASE)
    if m is None:
        raise StatementError("no_period", "statement period not found")
    to = date_formats.parse(_spaced(m["to"]), template.period_format)
    start = _spaced(m["from"])
    if not re.search(r"\d{4}$", start):
        # "Nov 9 to Dec 9, 2026": the start's year is the end's, or the year before when the
        # start month falls after the end month (a Dec-Jan period).
        month = date_formats.parse(f"{start.split()[0][:3]} 1, 2000", "Mon DD, YYYY").month
        start = f"{start}, {to.year if month <= to.month else to.year - 1}"
    return date_formats.parse(start, template.period_format), to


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
    full = _FULL_DATE.match(text)
    if full is not None:
        month = date_formats.parse(f"{full['m'][:3]} 1, 2000", "Mon DD, YYYY").month
        try:
            return date(int(full["y"]), month, int(full["d"]))
        except ValueError:
            return None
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
    """The table's columns, from its header line. Each label is found as a run of words (so
    "Transaction Date" and "Transaction Description" are told apart); any other header word
    becomes a `skip` column, so values under an unknown heading (rewards, category) are never
    read as an amount or a description."""
    text = squash(_line_text(line))
    if not all(squash(label) in text for label, role in template.columns if role != "skip"):
        return None
    used: set[int] = set()
    cols: list[_Col] = []
    for label, role in template.columns:
        found = _find_label(line, squash(label), used)
        if found is not None:
            i, j = found
            used.update(range(i, j))
            cols.append(_Col(role, line[i].x0, line[j - 1].x1))
    cols.extend(_Col("skip", w.x0, w.x1) for i, w in enumerate(line) if i not in used)
    cols.sort(key=lambda c: c.x0)
    return cols


def _find_label(line: Sequence[_Word], want: str, used: set[int]) -> tuple[int, int] | None:
    """Indexes [i, j) of the first unused run of words that spells `want` (squashed)."""
    for i in range(len(line)):
        joined, j = "", i
        while j < len(line) and j not in used and len(joined) < len(want):
            joined += squash(line[j].text)
            j += 1
        if j > i and joined.startswith(want):
            return i, j
    return None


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
    table = _table_rows(template, pages, start, end, cur, sign)
    rows = table.rows
    if template.balances_from_rows:
        opening, closing = table.opening, table.closing
    else:
        opening = _labelled_amount(template.opening, text, cur)
        closing = _labelled_amount(template.closing, text, cur)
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
    """Description lines that have no amount yet: either the first lines of a row whose amounts
    print on a later line (RBC), the lines around a row's date line (Tangerine centres a row's
    date and amounts on a wrapped description), or the wrapped tail of the row before."""

    when: date | None
    text: str
    first_top: float
    last_top: float


@dataclass(slots=True)
class _Table:
    rows: list[ParsedRow]
    opening: Money | None = None  # from an "Opening balance" row's Balance column
    closing: Money | None = None


def _is_label(desc: str, labels: Sequence[str]) -> bool:
    text = squash(desc)
    return any(text.startswith(squash(label).removeprefix("your")) for label in labels)


def _table_rows(  # noqa: PLR0912, PLR0915 - one pass over a printed table
    template: PdfTemplate,
    pages: Sequence[Sequence[_Word]],
    start: date,
    end: date,
    cur: str,
    sign: int,
) -> _Table:
    """Rows of the transaction table, page by page.

    A line with amounts is a row; a dated line starts a day, and later rows of the same day may
    print no date. A line with only a description is held, and goes to whichever row's line is
    nearer on the page: the row above (a wrapped tail) or the next line with amounts (the row's
    first lines). On a tie it starts the next row unless that row prints its own date. Opening
    and closing balance rows, balance-only lines and words in the left margin are not rows.
    """
    table = _Table([])
    rows = table.rows
    c = currency(cur)
    day: date | None = None
    previous_balance: Money | None = None
    for page in pages:
        cols: list[_Col] | None = None
        pending: _Pending | None = None
        last_row_top: float | None = None
        for line in _lines(page):
            if cols is None:
                cols = _header(line, template)
                continue
            if any(squash(_line_text(line)).startswith(squash(s)) for s in template.stop):
                break
            top = line[0].top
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
            balance = parse_amount(money["balance"], c) if "balance" in money else None
            if desc and _is_label(desc, template.opening):
                table.opening = table.opening or balance
                previous_balance = balance
                continue
            if desc and _is_label(desc, template.closing):
                table.closing = balance
                break
            has_amount = bool({"debit", "credit", "amount"} & money.keys())
            if has_amount and dated is None and template.dated_rows:
                continue  # a total or summary line inside the table
            if not has_amount:
                if money or not desc:
                    continue  # balance-only and blank-ish lines
                if pending is not None and dated is None:
                    gap_new = top - pending.last_top
                    gap_prev = pending.first_top - last_row_top if last_row_top else float("inf")
                    if pending.when is None and gap_new > gap_prev:
                        _attach_tail(rows, pending)  # it was the tail of the row above
                        pending = _Pending(None, desc, top, top)
                    else:
                        pending.text = f"{pending.text} {desc}"
                        pending.last_top = top
                    continue
                _attach_tail(rows, pending)
                day = dated or day
                pending = _Pending(dated, desc, top, top)
                continue
            if pending is not None:
                forward = pending.when is not None
                if not forward:
                    d_next = top - pending.last_top
                    d_prev = pending.first_top - last_row_top if last_row_top else float("inf")
                    forward = d_next < d_prev or (d_next == d_prev and dated is None)
                if forward:
                    desc = f"{pending.text} {desc}".strip()
                    day = pending.when or day
                else:
                    _attach_tail(rows, pending)
                pending = None
            day = dated or day
            if day is None:
                continue  # amounts before any date: not a transaction row
            row = _row(template, day, desc, money, cur, sign)
            if template.sign_from_balance and balance is not None and previous_balance is not None:
                moved = balance - previous_balance
                if abs(moved.amount_minor) == abs(row.amount.amount_minor):
                    row = replace(row, amount=moved)
            if balance is not None:
                previous_balance = balance
            rows.append(row)
            last_row_top = top
            if len(rows) > MAX_ROWS:
                raise StatementError("too_many_rows")
        _attach_tail(rows, pending)
    return table


def _attach_tail(rows: list[ParsedRow], pending: _Pending | None) -> None:
    if pending is None or not rows:
        return
    rows[-1] = replace(rows[-1], description=f"{rows[-1].description} {pending.text}")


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

TANGERINE_CREDIT_CARD = PdfTemplate(
    key="tangerine_credit_card",
    version=1,
    institution="tangerine",
    account_kind="credit_card",
    # Built from the import_sniff.py layout of Rahul's Tangerine Mastercard statement
    # (2026-12-20): page 1 summarises "Previous balance", "New balance" and "Statement period
    # Nov 9 to Dec 9, 2026"; the table (page 2 on) is headed "Transaction Date | Posted Date |
    # Description | <column> | Amount | <rewards>", with "09-Nov-2026" dates, a description that
    # may wrap above and below its date line, and a sidebar on the right.
    fingerprint=("tangerine", "mastercard", "previous balance", "new balance"),
    columns=(
        ("transaction", "date"),
        ("posted", "skip"),
        ("description", "description"),
        ("amount", "amount"),
    ),
    opening=("previous balance",),
    closing=("new balance",),
    period=(
        r"statement\s*period\s*(?P<from>[A-Za-z]+\.?\s*\d{1,2}(?:,?\s*\d{4})?)\s*"
        r"to\s*(?P<to>[A-Za-z]+\.?\s*\d{1,2},?\s*\d{4})"
    ),
    period_format="Mon DD, YYYY",
    negate=True,  # purchases print positive and payments negative; the ledger wants outflows < 0
    liability=True,
    dated_rows=True,
)

TANGERINE_CHEQUING = PdfTemplate(
    key="tangerine_chequing",
    version=1,
    institution="tangerine",
    account_kind="chequing",
    # Built from the import_sniff.py layout of Rahul's Tangerine chequing statement (2026-12-20):
    # a period line "December 1, 2026 To December 31, 2026"; a table "Transaction Date |
    # Transaction Description | Amount ($) | Balance ($)" that opens and closes with "Opening
    # Balance" and "Closing Balance" rows; "01 Dec 2026" dates; one UNSIGNED amount column; and
    # descriptions that may wrap above and below the line with the date and amounts.
    fingerprint=("tangerine", "chequing", "transaction description", "opening balance"),
    columns=(
        ("transaction date", "date"),
        ("transaction description", "description"),
        ("amount", "amount"),
        ("balance", "balance"),
    ),
    opening=("opening balance",),
    closing=("closing balance",),
    period=(
        r"(?P<from>[A-Za-z]+\s*\d{1,2},?\s*\d{4})\s*"
        r"to\s*(?P<to>[A-Za-z]+\s*\d{1,2},?\s*\d{4})"
    ),
    period_format="Mon DD, YYYY",
    sign_from_balance=True,
    balances_from_rows=True,
    dated_rows=True,
)

# The card's fingerprint goes first: a chequing statement never prints "previous balance", but
# a card statement may mention a chequing account.
PDF_TEMPLATES: tuple[PdfTemplate, ...] = (
    TANGERINE_CREDIT_CARD,
    TANGERINE_CHEQUING,
    RBC_CHEQUING,
    RBC_CREDIT_CARD,
)
