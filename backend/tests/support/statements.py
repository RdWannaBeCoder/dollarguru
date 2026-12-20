"""Synthetic statement files in your banks' layouts, filled with Rivera data (M1.2 §3.4).

Never real data: every name, number and amount is made up. The layouts follow the provisional
profiles and templates until they are rebuilt from `tools/import_sniff.py` output.
"""

from __future__ import annotations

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
    from reportlab.pdfgen import canvas  # noqa: PLC0415 - test-only dependency

    buf = io.BytesIO()
    c = canvas.Canvas(buf, pagesize=(612, 792))
    y = 750
    c.drawString(40, y, "Royal Bank of Canada  Personal Banking Statement")
    c.drawString(40, y - 15, "Rivera Household  Account 01234-5678901")
    c.drawString(40, y - 30, "From December 1, 2026 to December 31, 2026")
    c.drawString(40, y - 50, f"Opening Balance  ${_money(opening)}")
    c.drawString(40, y - 65, f"Closing Balance  ${_money(closing(lines, opening))}")
    y -= 100
    for x, label in (
        (40, "Date"),
        (100, "Description"),
        (330, "Withdrawals ($)"),
        (430, "Deposits ($)"),
        (520, "Balance ($)"),
    ):
        c.drawString(x, y, label)
    y -= 15
    c.drawString(40, y, "Dec 1")
    c.drawString(100, y, "Opening Balance")
    c.drawRightString(580, y, _money(opening))
    bal = opening
    for ln in lines:
        y -= 15
        bal += ln.amount
        c.drawString(40, y, f"Dec {ln.on.day}")
        c.drawString(100, y, ln.description)
        col = 410 if ln.amount < 0 else 500
        c.drawRightString(col, y, _money(ln.amount))
        c.drawRightString(580, y, _money(bal))
    y -= 15
    c.drawString(100, y, "Closing Balance")
    c.drawRightString(580, y, _money(bal))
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
