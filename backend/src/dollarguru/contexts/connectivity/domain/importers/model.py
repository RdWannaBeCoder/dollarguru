"""What every statement parser returns (docs/specs/M1.2.md §3.3)."""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal, InvalidOperation

from dollarguru.core.currency import DEFAULT_CURRENCIES, Currency
from dollarguru.core.money import Money

# Upload limits (§3.10). Checked before parsing and again by the parsers.
MAX_BYTES = 20 * 1024 * 1024
MAX_PAGES = 60
MAX_ROWS = 50_000


class StatementError(ValueError):
    """A file the parser cannot read. `code` is shown to the person; the message is not."""

    def __init__(self, code: str, message: str = "") -> None:
        super().__init__(message or code)
        self.code = code


@dataclass(frozen=True, slots=True)
class ParsedAccount:
    """One account found in a file. `number` is the full account number when the file has one:
    the application turns it into a keyed hash and the last 4 digits, and never stores it."""

    key: str  # file-local key rows refer to
    currency: str
    number: str | None = None
    name: str | None = None
    kind: str | None = None  # an account_kind hint (chequing, savings, credit_card, ...)
    opening: Money | None = None
    closing: Money | None = None
    closing_on: date | None = None
    available: Money | None = None
    period_from: date | None = None
    period_to: date | None = None
    total_debits: Money | None = None
    total_credits: Money | None = None
    registered_plan: str | None = None  # TFSA, RESP, ... when the statement names one
    cash: Money | None = None  # uninvested cash inside an investment account
    balances_in_text: bool | None = None  # Claude extraction of an investment account only
    last4: str | None = None  # kept once `number` has been replaced by its keyed hash

    @property
    def mask(self) -> str | None:
        if self.last4 or (self.number or "").startswith("hmac:"):
            return self.last4
        digits = re.sub(r"\D", "", self.number or "")
        return digits[-4:] if len(digits) >= 4 else None  # noqa: PLR2004 - last four


@dataclass(frozen=True, slots=True)
class ParsedRow:
    account_key: str
    posted_on: date
    amount: Money  # outflows negative
    description: str
    fitid: str | None = None  # the institution's own transaction id (OFX)
    balance_after: Money | None = None
    kind: str | None = None  # provider type hint (OFX TRNTYPE), informational
    confidence: Decimal | None = None  # Claude extraction only
    in_text_layer: bool | None = None  # Claude extraction only
    # On investment accounts: an engines/investment_flows.Activity value. It decides whether the
    # row enters the ledger at all (M1.4 §3.2).
    activity: str | None = None


@dataclass(frozen=True, slots=True)
class ParsedPosition:
    """One holding as printed (M1.4 §3.5). Numbers are copied, never calculated."""

    account_key: str
    name: str
    symbol: str | None = None  # fund code or ticker
    units: Decimal | None = None
    price: Decimal | None = None
    value: Money | None = None
    as_of: date | None = None
    book_cost: Money | None = None
    in_text_layer: bool | None = None  # every number above is printed in the PDF's text


@dataclass(frozen=True, slots=True)
class ParsedGic:
    """A GIC's terms as printed."""

    account_key: str
    name: str
    principal: Money
    rate_pct: Decimal | None = None  # annual, as printed: 4.25 means 4.25%
    issued_on: date | None = None
    matures_on: date | None = None
    compounding: str | None = None
    payout: str | None = None
    redeemable: bool | None = None
    maturity_value: Money | None = None
    in_text_layer: bool | None = None


@dataclass(frozen=True, slots=True)
class ParsedStatement:
    format: str  # ofx | qif | csv | pdf
    parser: str  # e.g. "csv:rbc@1", "template:rbc_chequing@1", "ofx@1"
    institution: str | None  # refdata institution key when the parser knows it
    accounts: tuple[ParsedAccount, ...]
    rows: tuple[ParsedRow, ...]
    date_format: str | None = None
    warnings: tuple[str, ...] = ()
    positions: tuple[ParsedPosition, ...] = ()
    gics: tuple[ParsedGic, ...] = ()


@dataclass(frozen=True, slots=True)
class CsvShape:
    """What the generic column mapper shows the person (their own data, shown back to them)."""

    header: tuple[str, ...] | None
    sample: tuple[tuple[str, ...], ...]
    columns: int
    signature: str


@dataclass(frozen=True, slots=True)
class Needs:
    """Questions the person must answer before the file can be read."""

    date_formats: tuple[str, ...] = ()  # several formats fit: pick one
    mapping: CsvShape | None = None  # unknown CSV layout: map the columns
    unknown_pdf: bool = False  # no template matches: offer Claude extraction


@dataclass(frozen=True, slots=True)
class ParseResult:
    format: str
    statement: ParsedStatement | None = None
    needs: Needs = field(default_factory=Needs)
    signature: str | None = None  # CSV header signature, for saved mappings


_AMOUNT_NOISE = re.compile(r"[\s$,]|CAD|USD", re.IGNORECASE)


def parse_amount(text: str, currency: Currency) -> Money:
    """Read a statement amount: `-1,234.56`, `(12.00)`, `12.00-`, `$4.50`, `4.50 CR`."""
    raw = text.strip()
    negative = False
    if raw.upper().endswith(("CR", "DR")):
        negative = raw.upper().endswith("DR")
        raw = raw[:-2]
    raw = _AMOUNT_NOISE.sub("", raw)
    if raw.startswith("(") and raw.endswith(")"):
        negative, raw = not negative, raw[1:-1]
    if raw.endswith("-"):
        negative, raw = not negative, raw[:-1]
    if raw.startswith("-"):
        negative, raw = not negative, raw[1:]
    if raw.startswith("+"):
        raw = raw[1:]
    try:
        value = Decimal(raw)
    except InvalidOperation as exc:
        raise StatementError("bad_amount", f"not an amount: {text!r}") from exc
    if not value.is_finite():
        raise StatementError("bad_amount", f"not an amount: {text!r}")
    money = Money.of(-value if negative else value, currency)
    return money


def currency(code: str | None, default: str = "CAD") -> Currency:
    try:
        return DEFAULT_CURRENCIES.resolve((code or default).strip().upper())
    except (KeyError, ValueError) as exc:
        raise StatementError("bad_currency", f"unknown currency {code!r}") from exc


def normalize_description(text: str) -> str:
    return " ".join(text.split()).casefold()


def identity_basis(rows: Sequence[ParsedRow], external_accounts: Mapping[str, str]) -> list[str]:
    """Per row, the text a file row's external id is keyed on (§3.5).

    `external_accounts` maps a row's file-local `account_key` to the account's external id (the
    keyed hash of its number, or the ledger account the person picked when the file has no
    number), so the same row from two different files gets the same basis.

    OFX rows use the institution's FITID. Other rows use account, date, amount and description
    plus `n`, the occurrence of an identical row on that day, so two identical coffees on one day
    stay two rows and a later export of the same day gives them the same ids again.
    """
    seen: Counter[str] = Counter()
    out: list[str] = []
    for r in rows:
        account = external_accounts[r.account_key]
        if r.fitid:
            out.append(f"fitid|{account}|{r.fitid}")
            continue
        base = "|".join(
            (
                account,
                r.posted_on.isoformat(),
                str(r.amount.amount_minor),
                r.amount.currency.code,
                normalize_description(r.description),
            )
        )
        out.append(f"row|{base}|{seen[base]}")
        seen[base] += 1
    return out
