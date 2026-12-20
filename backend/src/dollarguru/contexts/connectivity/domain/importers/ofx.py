"""OFX / QFX statements (OFX 1.x SGML and 2.x XML), read by a tolerant tag reader.

As built (M1.2 §13): `ofxtools` refuses files that miss any optional-in-practice element
(`LANGUAGE`, `TRNUID`, the nine-line SGML header), which bank exports often do, so this reader
pulls only the statement subset we use. It never runs an XML parser, so DOCTYPE/ENTITY tricks
(XXE, "billion laughs") have nothing to expand; a file that declares one is refused anyway.

Read: STMTRS (bank) and CCSTMTRS (card) with CURDEF, BANKACCTFROM/CCACCTFROM (ACCTID, ACCTTYPE),
BANKTRANLIST (DTSTART, DTEND, STMTTRN: TRNTYPE, DTPOSTED, TRNAMT, FITID, NAME, MEMO), LEDGERBAL
and AVAILBAL. OFX amounts are already signed from the account holder's view (debits negative).
"""

from __future__ import annotations

import re
from datetime import date

from dollarguru.contexts.connectivity.domain.importers.model import (
    MAX_ROWS,
    ParsedAccount,
    ParsedRow,
    ParsedStatement,
    ParseResult,
    StatementError,
    currency,
    parse_amount,
)

VERSION = "ofx@1"

_TAG = re.compile(r"<(/?)([A-Za-z0-9.]+)>([^<]*)")
_FORBIDDEN = re.compile(rb"<!(DOCTYPE|ENTITY)", re.IGNORECASE)
_STATEMENTS = ("STMTRS", "CCSTMTRS")
_KINDS = {
    "CHECKING": "chequing",
    "SAVINGS": "savings",
    "MONEYMRKT": "savings",
    "CREDITLINE": "line_of_credit",
    "CD": "fixed_income_holder",
}
_ENTITIES = {"&amp;": "&", "&lt;": "<", "&gt;": ">", "&quot;": '"', "&apos;": "'", "&nbsp;": " "}


def looks_like_ofx(data: bytes) -> bool:
    head = data[:4096].lstrip().upper()
    return b"OFXHEADER" in head or b"<OFX>" in head


def _decode(data: bytes) -> str:
    for enc in ("utf-8", "cp1252"):
        try:
            return data.decode(enc)
        except UnicodeDecodeError:
            continue
    raise StatementError("bad_encoding")  # pragma: no cover - cp1252 decodes almost anything


def _text(value: str) -> str:
    out = value.strip()
    for k, v in _ENTITIES.items():
        out = out.replace(k, v)
    return out


def _date(value: str) -> date:
    # DTPOSTED is YYYYMMDD[HHMMSS[.XXX]][[+-]TZ[:name]]; the date part is what statements mean.
    digits = value.strip()[:8]
    if not re.fullmatch(r"\d{8}", digits):
        raise StatementError("bad_date", f"bad OFX date {value!r}")
    return date(int(digits[:4]), int(digits[4:6]), int(digits[6:8]))


class _Node:
    __slots__ = ("children", "name", "value")

    def __init__(self, name: str, value: str = "") -> None:
        self.name, self.value = name, value
        self.children: list[_Node] = []

    def find(self, name: str) -> _Node | None:
        for c in self.children:
            if c.name == name:
                return c
            found = c.find(name)
            if found is not None:
                return found
        return None

    def all(self, name: str) -> list[_Node]:
        out: list[_Node] = []
        for c in self.children:
            if c.name == name:
                out.append(c)
            else:
                out.extend(c.all(name))
        return out

    def get(self, name: str) -> str | None:
        n = self.find(name)
        return _text(n.value) if n is not None and n.value.strip() else None


def _tree(text: str) -> _Node:
    """Build a tree from SGML (unclosed leaves) or XML (closed leaves) alike."""
    root = _Node("#root")
    stack = [root]
    for closing, raw_name, value in _TAG.findall(text):
        name = raw_name.upper()
        if closing:
            # Close the aggregate and anything SGML left open inside it; XML leaf closers
            # (</TRNAMT>) match nothing open and are ignored.
            for i in range(len(stack) - 1, 0, -1):
                if stack[i].name == name:
                    del stack[i:]
                    break
            continue
        node = _Node(name, value)
        stack[-1].children.append(node)
        if not value.strip():
            stack.append(node)
    return root


def parse(data: bytes) -> ParseResult:
    if _FORBIDDEN.search(data):
        raise StatementError("unsafe_file", "OFX with a DOCTYPE or ENTITY declaration")
    root = _tree(_decode(data))
    statements = [s for kind in _STATEMENTS for s in root.all(kind)]
    if not statements:
        raise StatementError("no_statement", "no STMTRS/CCSTMTRS in the file")
    accounts: list[ParsedAccount] = []
    rows: list[ParsedRow] = []
    fi = root.find("FI")
    org = fi.get("ORG") if fi is not None else None
    for i, st in enumerate(statements):
        key = str(i)
        cur = currency(st.get("CURDEF"))
        acct = st.find("BANKACCTFROM") or st.find("CCACCTFROM")
        number = acct.get("ACCTID") if acct is not None else None
        kind = "credit_card" if st.name == "CCSTMTRS" else None
        if acct is not None and kind is None:
            kind = _KINDS.get((acct.get("ACCTTYPE") or "").upper())
        tranlist = st.find("BANKTRANLIST")
        ledger, avail = st.find("LEDGERBAL"), st.find("AVAILBAL")
        closing = closing_on = available = None
        if ledger is not None and ledger.get("BALAMT"):
            closing = parse_amount(ledger.get("BALAMT") or "", cur)
            asof = ledger.get("DTASOF")
            closing_on = _date(asof) if asof else None
        if avail is not None and avail.get("BALAMT"):
            available = parse_amount(avail.get("BALAMT") or "", cur)
        start = tranlist.get("DTSTART") if tranlist is not None else None
        end = tranlist.get("DTEND") if tranlist is not None else None
        accounts.append(
            ParsedAccount(
                key=key,
                currency=cur.code,
                number=number,
                name=org,
                kind=kind,
                closing=closing,
                closing_on=closing_on,
                available=available,
                period_from=_date(start) if start else None,
                period_to=_date(end) if end else None,
            )
        )
        for t in tranlist.all("STMTTRN") if tranlist is not None else []:
            amount, posted = t.get("TRNAMT"), t.get("DTPOSTED")
            if amount is None or posted is None:
                raise StatementError("bad_row", "STMTTRN without TRNAMT or DTPOSTED")
            name, memo = t.get("NAME") or "", t.get("MEMO") or ""
            description = name if not memo or memo == name else f"{name} {memo}".strip()
            rows.append(
                ParsedRow(
                    account_key=key,
                    posted_on=_date(posted),
                    # Foreign-currency rows (<CURRENCY>) are still booked in the account's currency.
                    amount=parse_amount(amount, cur),
                    description=description.strip() or (t.get("TRNTYPE") or "").title(),
                    fitid=t.get("FITID"),
                    kind=(t.get("TRNTYPE") or "").lower() or None,
                )
            )
            if len(rows) > MAX_ROWS:
                raise StatementError("too_many_rows")
    statement = ParsedStatement(
        format="ofx",
        parser=VERSION,
        institution=None,
        accounts=tuple(accounts),
        rows=tuple(rows),
    )
    return ParseResult(format="ofx", statement=statement)
