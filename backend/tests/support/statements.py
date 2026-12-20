"""Synthetic statement files in your banks' layouts, filled with Rivera data (M1.2 §3.4).

Never real data: every name, number and amount is made up. The layouts follow the provisional
profiles and templates until they are rebuilt from `tools/import_sniff.py` output.
"""

from __future__ import annotations

import csv
import io
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date
from decimal import Decimal


@dataclass(frozen=True)
class Line:
    on: date
    description: str
    amount: Decimal  # outflows negative


RIVERA_DECEMBER: tuple[Line, ...] = (
    Line(date(2026, 12, 1), "NORTHBANK MORTGAGE PMT", Decimal("-1850.00")),
    Line(date(2026, 12, 3), "TIM HORTONS #1234", Decimal("-4.50")),
    Line(date(2026, 12, 3), "TIM HORTONS #1234", Decimal("-4.50")),
    Line(date(2026, 12, 4), "PAYROLL RIVERA ALEX", Decimal("3200.00")),
    Line(date(2026, 12, 9), "MAPLECARD PAYMENT", Decimal("-1701.80")),
    Line(date(2026, 12, 15), "LOBLAWS 1234 OTTAWA", Decimal("-1234.56")),
)
OPENING = Decimal("5000.00")
ACCOUNT = "01234-5678901"


def closing(lines: Sequence[Line] = RIVERA_DECEMBER, opening: Decimal = OPENING) -> Decimal:
    return opening + sum((ln.amount for ln in lines), Decimal(0))


def rbc_csv(lines: Sequence[Line] = RIVERA_DECEMBER, account: str = ACCOUNT) -> bytes:
    out = [
        '"Account Type","Account Number","Transaction Date","Cheque Number",'
        '"Description 1","Description 2","CAD$","USD$"'
    ]
    for ln in lines:
        out.append(
            f'Chequing,{account},{ln.on.month}/{ln.on.day}/{ln.on.year},,"{ln.description}",,'
            f"{ln.amount},"
        )
    return ("\n".join(out) + "\n").encode()


def tangerine_csv(lines: Sequence[Line] = RIVERA_DECEMBER) -> bytes:
    out = ["Date,Transaction,Name,Memo,Amount"]
    for ln in lines:
        kind = "DEBIT" if ln.amount < 0 else "CREDIT"
        out.append(f'{ln.on.month}/{ln.on.day}/{ln.on.year},{kind},"{ln.description}",,{ln.amount}')
    return ("\n".join(out) + "\n").encode()


_SCOTIA_FILTER = (
    "Search filter (Posted dates and amounts), From date=2026-12-01, To date=2026-12-31"
)


def _crlf_bom(rows: Sequence[Sequence[str]]) -> bytes:
    out = io.StringIO()
    csv.writer(out, lineterminator="\r\n").writerows(rows)
    return b"\xef\xbb\xbf" + out.getvalue().encode()


def scotia_chequing_csv(lines: Sequence[Line] = RIVERA_DECEMBER) -> bytes:
    """Scotiabank's bank-account export as import_sniff.py showed it: a Filter column only the
    first row fills, Amount signed, a running Balance, UTF-8 with BOM and CRLF."""
    rows: list[list[str]] = [
        ["Filter", "Date", "Description", "Sub-description", "Type of Transaction", "Amount",
         "Balance"],
    ]  # fmt: skip
    bal = OPENING
    for i, ln in enumerate(lines):
        bal += ln.amount
        rows.append([
            _SCOTIA_FILTER if i == 0 else "",
            ln.on.isoformat(),
            ln.description,
            "Ref 123 ",
            "Debit" if ln.amount < 0 else "Credit",
            f"{ln.amount:.2f}",
            f"{bal:.2f}",
        ])  # fmt: skip
    return _crlf_bom(rows)


def scotia_card_csv(lines: Sequence[Line] = RIVERA_DECEMBER, last4: str = "4242") -> bytes:
    """Scotiabank's credit-card export: purchases positive, payments negative, a Status column
    and the card number masked to its last four digits by the bank."""
    rows: list[list[str]] = [
        ["Filter", "Date", "Description", "Sub-description", "Status", "Type of Transaction",
         "Amount", "Associated card number"],
    ]  # fmt: skip
    for i, ln in enumerate(lines):
        rows.append([
            _SCOTIA_FILTER if i == 0 else "",
            ln.on.isoformat(),
            f"{ln.description}   ",
            "Restaurants (Point of sale)",
            "posted",
            "Debit" if ln.amount < 0 else "Credit",
            f"{-ln.amount:.2f}",
            f"************{last4}",
        ])  # fmt: skip
    rows.append(["", "2026-12-19", "PENDING THING", "", "pending", "Debit", "9.99",
                 f"************{last4}"])  # fmt: skip
    return _crlf_bom(rows)


def ofx(lines: Sequence[Line] = RIVERA_DECEMBER, acctid: str = "5678901") -> bytes:
    trns = "".join(
        f"<STMTTRN><TRNTYPE>{'DEBIT' if ln.amount < 0 else 'CREDIT'}"
        f"<DTPOSTED>{ln.on:%Y%m%d}120000[-5:EST]<TRNAMT>{ln.amount}<FITID>F{i:04d}"
        f"<NAME>{ln.description.replace('&', '&amp;')}</STMTTRN>\n"
        for i, ln in enumerate(lines)
    )
    body = (
        "OFXHEADER:100\nDATA:OFXSGML\nVERSION:102\n\n<OFX><SIGNONMSGSRSV1><SONRS><STATUS><CODE>0"
        "<SEVERITY>INFO</STATUS><DTSERVER>20261220</SONRS></SIGNONMSGSRSV1>\n<BANKMSGSRSV1>"
        "<STMTTRNRS><STMTRS><CURDEF>CAD<BANKACCTFROM><BANKID>000300012"
        f"<ACCTID>{acctid}<ACCTTYPE>CHECKING</BANKACCTFROM>\n<BANKTRANLIST>"
        "<DTSTART>20261201<DTEND>20261231\n"
        f"{trns}</BANKTRANLIST><LEDGERBAL><BALAMT>{closing(lines)}<DTASOF>20261231"
        "</LEDGERBAL></STMTRS></STMTTRNRS></BANKMSGSRSV1></OFX>\n"
    )
    return body.encode()


def qif(lines: Sequence[Line] = RIVERA_DECEMBER, *, dmy: bool = False) -> bytes:
    out = ["!Type:Bank"]
    for ln in lines:
        d = f"{ln.on:%d/%m/%Y}" if dmy else f"{ln.on:%m/%d/%Y}"
        out += [f"D{d}", f"T{ln.amount}", f"P{ln.description}", "^"]
    return ("\n".join(out) + "\n").encode()


def _money(v: Decimal) -> str:
    return f"{abs(v):,.2f}"


def rbc_chequing_pdf(lines: Sequence[Line] = RIVERA_DECEMBER, opening: Decimal = OPENING) -> bytes:
    """An RBC chequing statement in the layout import_sniff.py showed for real ones: words of the
    summary run together, "01Dec" dates only on a day's first row, each row's description on one
    line and its amounts on the next, and a reference code printed in the left margin."""
    from reportlab.pdfgen import canvas  # noqa: PLC0415 - test-only dependency

    buf = io.BytesIO()
    c = canvas.Canvas(buf, pagesize=(612, 792))
    end = closing(lines, opening)
    c.drawString(286, 740, "Your RBC personal banking")
    c.drawString(387, 715, "account statement")
    c.drawString(420, 690, "FromDecember1,2026toDecember31,2026")
    c.drawString(45, 650, "RiveraHousehold 01234-5678901")
    c.drawString(45, 620, "YouropeningbalanceonDecember1,2026")
    c.drawRightString(380, 620, f"${_money(opening)}")
    c.drawString(45, 605, "YourclosingbalanceonDecember31,2026")
    c.drawRightString(380, 605, f"={'-' if end < 0 else ''}${_money(end)}")
    y = 560
    for x, label in (
        (45, "Date"),
        (90, "Description"),
        (319, "Withdrawals($)"),
        (424, "Deposits($)"),
        (554, "Balance($)"),
    ):
        c.drawString(x, y, label)
    y -= 12
    c.drawString(90, y, "Openingbalance")
    c.drawRightString(600, y, _money(opening))
    c.drawString(15, y - 6, "-1-2026-0-01-ABC1234567")  # margin print, not part of the table
    bal = opening
    last_day = None
    for ln in lines:
        y -= 12
        bal += ln.amount
        if ln.on != last_day:
            c.drawString(45, y, ln.on.strftime("%d%b"))
            last_day = ln.on
        c.drawString(90, y, ln.description)
        y -= 12
        col = 370 if ln.amount < 0 else 470
        c.drawRightString(col, y, _money(ln.amount))
        c.drawRightString(600, y, _money(bal))
    y -= 12
    c.drawString(90, y, "Closingbalance")
    c.drawRightString(600, y, f"${_money(bal)}")
    c.save()
    return buf.getvalue()


def unknown_pdf() -> bytes:
    from reportlab.pdfgen import canvas  # noqa: PLC0415 - test-only dependency

    buf = io.BytesIO()
    c = canvas.Canvas(buf)
    c.drawString(40, 750, "Harbour Trust  Statement of account")
    c.drawString(40, 730, "2026-12-03  COFFEE  4.50")
    c.save()
    return buf.getvalue()


def _three_lines(description: str) -> tuple[str, str, str]:
    """Split a description over the lines above, on and below a row's date line."""
    words = description.split()
    if len(words) < 3:  # short descriptions stay on the date line
        return "", description, ""
    return words[0], " ".join(words[1:-1]), words[-1]


def tangerine_chequing_pdf(
    lines: Sequence[Line] = RIVERA_DECEMBER, opening: Decimal = OPENING
) -> bytes:
    """A Tangerine chequing statement in the layout import_sniff.py showed for a real one: the
    title spread over three lines, a period line with no "From", "01 Dec 2026" dates, one
    unsigned Amount column, Opening and Closing Balance rows, long descriptions wrapped above
    and below the date line, and footer text after the table."""
    from reportlab.pdfgen import canvas  # noqa: PLC0415 - test-only dependency

    buf = io.BytesIO()
    c = canvas.Canvas(buf, pagesize=(612, 792))
    c.drawString(470, 760, "Tangerine")
    c.drawString(470, 748, "Chequing")
    c.drawString(470, 736, "statement")
    c.drawString(43, 700, "Rivera Household")
    c.drawString(330, 700, "December 1, 2026 To December 31, 2026")
    c.drawString(43, 685, "Account 4012345678")
    y = 640
    for x, label in (
        (43, "Transaction Date"),
        (203, "Transaction Description"),
        (438, "Amount($)"),
        (523, "Balance($)"),
    ):
        c.drawString(x, y, label)
    y -= 24
    c.drawString(43, y, "01 Dec 2026")
    c.drawString(203, y, "Opening Balance")
    c.drawRightString(570, y, _money(opening))
    bal = opening
    for ln in lines:
        y -= 24
        bal += ln.amount
        above, on, below = _three_lines(ln.description)
        c.drawString(43, y, ln.on.strftime("%d %b %Y"))
        if above:
            c.drawString(203, y + 6, above)
        c.drawString(203, y, on)
        if below:
            c.drawString(203, y - 6, below)
        c.drawRightString(480, y, _money(abs(ln.amount)))
        c.drawRightString(570, y, _money(bal))
    y -= 24
    c.drawString(43, y, "31 Dec 2026")
    c.drawString(203, y, "Closing Balance")
    c.drawRightString(570, y, _money(bal))
    c.drawString(43, y - 40, "Interest rates are subject to change. 1.00 per cent paid monthly.")
    c.save()
    return buf.getvalue()


def tangerine_card_pdf(
    lines: Sequence[Line] = RIVERA_DECEMBER,
    previous: Decimal = Decimal("812.40"),
    period: str = "Dec 1 to Dec 31, 2026",
) -> bytes:
    """A Tangerine Mastercard statement in the layout import_sniff.py showed for a real one:
    a page 1 summary, then a table with two dates per row ("09-Nov-2026"), a description printed
    3pt above and 6pt below the date line, an unknown column between Description and Amount, a
    rewards column after Amount, purchases printed positive, and a sidebar on the right."""
    from reportlab.pdfgen import canvas  # noqa: PLC0415 - test-only dependency

    owed = previous - sum((ln.amount for ln in lines), Decimal(0))
    buf = io.BytesIO()
    c = canvas.Canvas(buf, pagesize=(612, 1008))
    c.drawString(42, 960, "Tangerine World Mastercard")
    c.drawString(42, 930, f"Statement period {period}")
    c.drawString(42, 900, "Previous balance")
    c.drawRightString(300, 900, f"${_money(previous)}")
    c.drawString(42, 885, "New balance")
    c.drawRightString(300, 885, f"${_money(owed)}")
    c.drawString(42, 860, f"Your new balance is ${_money(owed)}.")
    c.showPage()
    c.setFont("Helvetica", 7)  # the real table is set small: two dates fit in 49pt
    y = 900
    for x, label in (
        (42, "Transaction"),
        (91, "Posted"),
        (140, "Description"),
        (259, "Category"),
        (300, "Amount"),
        (334, "Reward"),
    ):
        c.drawString(x, y, label)
    c.drawString(42, y - 10, "Date")
    c.drawString(91, y - 10, "Date")
    c.drawString(420, y, "Your rewards")
    y -= 34
    for i, ln in enumerate(lines):
        # The description prints on its own lines, 3pt above and 6pt below the date line.
        words = ln.description.split()
        half = max(1, len(words) // 2)
        day = ln.on.strftime("%d-%b-%Y")
        c.drawString(42, y, day)
        c.drawString(91, y, day)
        c.drawString(140, y + 3, " ".join(words[:half]))
        if words[half:]:
            c.drawString(140, y - 6, " ".join(words[half:]))
        c.drawString(259, y, "Other")
        printed = -ln.amount  # purchases positive, payments and credits negative
        c.drawRightString(332, y, f"{'-' if printed < 0 else ''}${_money(abs(printed))}")
        c.drawString(345, y, "\u2013" if printed < 0 else "0.02")
        c.drawString(420, y, f"Sidebar note {i}")
        c.drawRightString(590, y, "$1.23")
        y -= 24
    c.drawString(140, y, "Total purchases")
    c.drawRightString(332, y, "$9.99")
    c.save()
    return buf.getvalue()
