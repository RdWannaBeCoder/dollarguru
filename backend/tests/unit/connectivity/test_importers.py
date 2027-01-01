"""Statement parsers and the Claude draft validator on synthetic Rivera files (M1.2 §9)."""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from typing import Any

import pytest
from hypothesis import given
from hypothesis import strategies as s

from dollarguru.contexts.connectivity.domain.importers import detect, ofx, serialize
from dollarguru.contexts.connectivity.domain.importers.csvfile import ColumnMapping
from dollarguru.contexts.connectivity.domain.importers.model import (
    ParsedAccount,
    ParsedRow,
    ParsedStatement,
    ParseResult,
    StatementError,
    identity_basis,
)
from dollarguru.contexts.documents.domain import statement_draft as sd
from dollarguru.core.currency import CAD
from dollarguru.core.money import Money
from support import statements as st
from support.investment_statements import gic, position

AS_OF = date(2026, 12, 20)


def parse(data: bytes, **options: Any) -> ParseResult:
    return detect.parse(
        data,
        as_of=AS_OF,
        options=detect.Options(**options),
        catalog=detect.Catalog(),  # type: ignore[arg-type]
    )


# ------------------------------------------------------------------ formats


@pytest.mark.parametrize(
    ("data", "kind"),
    [
        (st.rbc_csv(), "csv"),
        (st.tangerine_csv(), "csv"),
        (st.ofx(), "ofx"),
        (st.qif(), "qif"),
        (st.rbc_chequing_pdf(), "pdf"),
        (st.tangerine_chequing_pdf(), "pdf"),
    ],
)
def test_sniff_format(data: bytes, kind: str) -> None:
    assert detect.sniff_format(data) == kind


@pytest.mark.parametrize(
    ("data", "code"),
    [(b"", "empty_file"), (b"   \n", "empty_file"), (b"a,b\x00c\n", "unsupported_format")],
)
def test_sniff_refuses(data: bytes, code: str) -> None:
    with pytest.raises(StatementError) as err:
        detect.sniff_format(data)
    assert err.value.code == code


@pytest.mark.parametrize("decl", [b"<!DOCTYPE ofx>", b'<!ENTITY x SYSTEM "file:///etc/passwd">'])
def test_ofx_with_doctype_or_entity_is_refused(decl: bytes) -> None:
    data = st.ofx()
    data = data.replace(b"<OFX>", decl + b"<OFX>", 1)
    assert ofx.looks_like_ofx(data)
    with pytest.raises(StatementError) as err:
        ofx.parse(data)
    assert err.value.code == "unsafe_file"


def test_the_same_statement_reads_the_same_in_csv_ofx_qif_and_pdf() -> None:
    """Golden: four layouts of one month give the same dated amounts and descriptions."""
    want = [(x.on, Money.of(x.amount, CAD), x.description) for x in st.RIVERA_DECEMBER]
    for data in (
        st.rbc_csv(),
        st.tangerine_csv(),
        st.ofx(),
        st.qif(),
        st.rbc_chequing_pdf(),
        st.tangerine_chequing_pdf(),
        st.tangerine_card_pdf(),
    ):
        result = parse(data)
        assert result.statement is not None, data[:40]
        got = [(r.posted_on, r.amount, r.description) for r in result.statement.rows]
        assert got == want, result.statement.parser


def test_scotiabank_exports_from_your_layouts() -> None:
    want = [(x.on, Money.of(x.amount, CAD)) for x in st.RIVERA_DECEMBER]
    cheq = parse(st.scotia_chequing_csv())
    assert cheq.statement is not None
    assert cheq.statement.parser == "csv:scotiabank@2"
    assert [(r.posted_on, r.amount) for r in cheq.statement.rows] == want
    assert cheq.statement.rows[0].description == "NORTHBANK MORTGAGE PMT Ref 123"
    assert cheq.statement.rows[-1].balance_after == Money.of(st.closing(), CAD)
    assert cheq.statement.warnings == ()

    card = parse(st.scotia_card_csv())
    assert card.statement is not None
    assert card.statement.parser == "csv:scotiabank_card@1"
    # Purchases print positive; "Type of Transaction" gives the direction. Pending is left out.
    assert [(r.posted_on, r.amount) for r in card.statement.rows] == want
    [account] = card.statement.accounts
    assert account.kind == "credit_card"
    assert account.mask == "4242"
    assert card.statement.rows[1].description == "TIM HORTONS #1234 Restaurants (Point of sale)"


def test_pdf_template_reads_opening_and_closing() -> None:
    result = parse(st.rbc_chequing_pdf())
    assert result.statement is not None
    [account] = result.statement.accounts
    assert account.opening == Money.of(st.OPENING, CAD)
    assert account.closing == Money.of(st.closing(), CAD)


def test_tangerine_chequing_signs_amounts_from_the_running_balance() -> None:
    """The Amount column is unsigned; opening and closing come from the table's own rows."""
    result = parse(st.tangerine_chequing_pdf())
    assert result.statement is not None
    assert result.statement.parser == "template:tangerine_chequing@1"
    assert result.statement.warnings == ()
    [account] = result.statement.accounts
    assert (account.kind, account.period_from, account.period_to) == (
        "chequing",
        date(2026, 12, 1),
        date(2026, 12, 31),
    )
    assert account.opening == Money.of(st.OPENING, CAD)
    assert account.closing == Money.of(st.closing(), CAD)
    assert result.statement.rows[-1].balance_after == account.closing


def test_tangerine_card_reads_a_liability_and_skips_totals() -> None:
    previous = Decimal("812.40")
    result = parse(st.tangerine_card_pdf(previous=previous))
    assert result.statement is not None
    assert result.statement.parser == "template:tangerine_credit_card@1"
    [account] = result.statement.accounts
    assert account.kind == "credit_card"
    owed = previous - sum((x.amount for x in st.RIVERA_DECEMBER), Decimal(0))
    assert account.opening == Money.of(-previous, CAD)
    assert account.closing == Money.of(-owed, CAD)
    # "Total purchases $9.99" sits in the table with no date: not a row.
    assert len(result.statement.rows) == len(st.RIVERA_DECEMBER)


def test_card_period_without_a_start_year_spans_new_year() -> None:
    lines = (
        st.Line(date(2026, 12, 20), "COFFEE", Decimal("-4.50")),
        st.Line(date(2027, 1, 5), "GROCER", Decimal("-20.00")),
    )
    result = parse(st.tangerine_card_pdf(lines, period="Dec. 9 to Jan. 8, 2027"))
    assert result.statement is not None
    [account] = result.statement.accounts
    assert (account.period_from, account.period_to) == (date(2026, 12, 9), date(2027, 1, 8))
    assert [r.posted_on for r in result.statement.rows] == [date(2026, 12, 20), date(2027, 1, 5)]


def test_unknown_pdf_asks_for_claude() -> None:
    result = parse(st.unknown_pdf())
    assert result.statement is None
    assert result.needs.unknown_pdf


def test_unknown_csv_asks_for_a_mapping_then_reads_with_it() -> None:
    data = b"When,What,How much\n2026-12-03,TIM HORTONS,-4.50\n2026-12-04,PAYROLL,3200.00\n"
    result = parse(data)
    assert result.statement is None
    assert result.needs.mapping is not None
    assert result.needs.mapping.header == ("When", "What", "How much")
    mapped = parse(data, mapping=ColumnMapping(date=0, description=(1,), amounts=((2, "CAD"),)))
    assert mapped.statement is not None
    assert [r.amount for r in mapped.statement.rows] == [
        Money.of(Decimal("-4.50"), CAD),
        Money.of(Decimal("3200.00"), CAD),
    ]


def test_ambiguous_qif_dates_ask_for_the_format() -> None:
    early = tuple(st.Line(date(2026, 11, d), "STORE", Decimal("-3.00")) for d in (2, 5, 9))
    result = parse(st.qif(early, dmy=True))
    assert result.statement is None
    assert len(result.needs.date_formats) > 1
    chosen = parse(st.qif(early, dmy=True), date_format="DD/MM/YYYY")
    assert chosen.statement is not None
    assert chosen.statement.rows[0].posted_on == date(2026, 11, 2)


# ------------------------------------------------------------------ identities


def test_identical_rows_on_one_day_get_distinct_stable_ids() -> None:
    result = parse(st.rbc_csv())
    assert result.statement is not None
    accounts = {a.key: "acct" for a in result.statement.accounts}
    ids = identity_basis(result.statement.rows, accounts)
    assert len(set(ids)) == len(ids)  # the two identical coffees stay two rows
    # A later export of the same days gives the same ids again.
    longer = parse(st.rbc_csv((*st.RIVERA_DECEMBER, st.Line(date(2026, 12, 18), "X", Decimal(1)))))
    assert longer.statement is not None
    assert identity_basis(longer.statement.rows, accounts)[: len(ids)] == ids


def test_ofx_rows_key_on_fitid() -> None:
    result = parse(st.ofx())
    assert result.statement is not None
    ids = identity_basis(result.statement.rows, {"0": "acct"})
    assert all(i.startswith("fitid|acct|") for i in ids)


# ------------------------------------------------------------------ serialize and redact


def test_result_round_trips_and_redacts_the_account_number() -> None:
    result = parse(st.rbc_csv(account="07777-1234567"))
    assert result.statement is not None
    redacted = serialize.redact(result.statement, lambda n: "hmac:" + "ab" * 32)
    serialize.require_redacted(redacted)
    [a] = redacted.accounts
    assert a.number == "hmac:" + "ab" * 32
    assert a.mask == "4567"
    with pytest.raises(StatementError):
        serialize.require_redacted(result.statement)
    again = serialize.redact(redacted, lambda n: pytest.fail("hashed twice"))
    assert again == redacted
    back = serialize.result_from_json(
        serialize.result_to_json(
            ParseResult(result.format, redacted, result.needs, result.signature)
        )
    )
    assert back.statement == redacted
    text = str(serialize.result_to_json(ParseResult(result.format, redacted)))
    assert "1234567" not in text


def test_needs_round_trip() -> None:
    result = parse(b"When,What,How much\n2026-12-03,TIM HORTONS,-4.50\n")
    assert serialize.result_from_json(serialize.result_to_json(result)) == result


_amounts = s.decimals(min_value=Decimal("-99999.99"), max_value=Decimal("99999.99"), places=2)
_rows = s.builds(
    ParsedRow,
    account_key=s.just("0"),
    posted_on=s.dates(date(2000, 1, 1), date(2030, 12, 31)),
    amount=_amounts.map(lambda d: Money.of(d, CAD)),
    description=s.text(min_size=1, max_size=60),
    fitid=s.none() | s.text(min_size=1, max_size=20),
    balance_after=s.none() | _amounts.map(lambda d: Money.of(d, CAD)),
    kind=s.none() | s.sampled_from(["DEBIT", "CREDIT"]),
    confidence=s.none() | s.decimals(min_value=0, max_value=1, places=2),
    in_text_layer=s.none() | s.booleans(),
)


@given(rows=s.lists(_rows, max_size=8))
def test_statement_json_round_trip(rows: list[ParsedRow]) -> None:
    stmt = ParsedStatement(
        format="csv",
        parser="csv:generic@1",
        institution=None,
        accounts=(ParsedAccount(key="0", currency="CAD", number="hmac:" + "0" * 64, last4="1234"),),
        rows=tuple(rows),
        warnings=("w",),
    )
    assert serialize.statement_from_json(serialize.statement_to_json(stmt)) == stmt


# ------------------------------------------------------------------ Claude drafts


def _draft(**over: Any) -> dict[str, Any]:
    account: dict[str, Any] = {
        "key": "a",
        "name": "Everyday",
        "kind": "chequing",
        "currency": "CAD",
        "last4": "4321",
        "opening_balance": "10.00",
        "closing_balance": "5.50",
        "period_from": "2026-12-01",
        "period_to": "2026-12-31",
    }
    row: dict[str, Any] = {
        "account": "a",
        "date": "2026-12-03",
        "description": " COFFEE  shop ",
        "amount": "-4.50",
        "balance_after": "5.50",
        "confidence": 0.934,
        "activity": "none",
    }
    account |= {"plan": "none", "cash_balance": ""}
    base: dict[str, Any] = {
        "institution": "Lakeshore",
        "unreadable": False,
        "accounts": [account],
        "rows": [row],
        "positions": [],
        "gics": [],
    }
    for k, v in over.items():
        if k.startswith("account_"):
            account[k.removeprefix("account_")] = v
        elif k.startswith("row_"):
            row[k.removeprefix("row_")] = v
        else:
            base[k] = v
    return base


def _nullable(schema: Any) -> int:
    if isinstance(schema, list):
        return sum(_nullable(x) for x in schema)
    if not isinstance(schema, dict):
        return 0
    return isinstance(schema.get("type"), list) + sum(_nullable(x) for x in schema.values())


def test_the_schema_stays_within_claudes_limits() -> None:
    # Above 16 nullable or 24 optional fields Claude refuses the request (Claude 5.5 models).
    assert _nullable(sd.SCHEMA) <= 16
    for name in ("accounts", "rows", "positions", "gics"):
        item = sd.SCHEMA["properties"][name]["items"]
        assert set(item["required"]) == set(item["properties"])


def test_draft_reads_positions_and_gics() -> None:
    d = sd.parse_draft(_draft(positions=[position(book_cost="")], gics=[gic()]))
    [p], [g] = d.positions, d.gics
    assert (p.units, p.price, p.value, p.as_of, p.book_cost) == (
        Decimal("100.123"),
        Decimal("12.3456"),
        Decimal("1236.08"),
        None,
        None,
    )
    assert (g.principal, g.rate_percent, g.redeemable, g.payout, g.maturity_value) == (
        Decimal("5000.00"),
        Decimal("4.25"),
        False,
        "at_maturity",
        None,
    )


def test_draft_parses_a_good_answer() -> None:
    d = sd.parse_draft(_draft())
    assert d.institution == "Lakeshore"
    assert not d.unreadable
    assert d.accounts[0].opening == Decimal("10.00")
    [row] = d.rows
    assert row.description == "COFFEE shop"
    assert row.amount == Decimal("-4.50")
    assert row.confidence == Decimal("0.93")


@pytest.mark.parametrize(
    ("over", "code"),
    [
        ({"extra": 1}, "bad_shape"),
        ({"accounts": {}}, "bad_shape"),
        ({"unreadable": "no"}, "bad_shape"),
        ({"account_currency": "cad"}, "bad_currency"),
        ({"account_last4": "12345"}, "bad_last4"),
        ({"account_kind": "yacht"}, "bad_kind"),
        ({"account_key": ""}, "bad_account"),
        ({"account_opening_balance": 10.0}, "bad_balance"),
        ({"account_period_from": "Dec 1"}, "bad_period"),
        ({"account_period_to": 20261231}, "bad_period"),
        ({"row_account": "zz"}, "unknown_account"),
        ({"row_confidence": True}, "bad_confidence"),
        ({"row_confidence": 1.5}, "bad_confidence"),
        ({"row_amount": "1,234.00"}, "bad_amount"),
        ({"row_date": None}, "bad_date"),
        ({"row_description": "  "}, "bad_description"),
        ({"row_activity": "yolo"}, "bad_activity"),
        ({"account_plan": None}, "bad_plan"),
        ({"positions": {}}, "bad_shape"),
        ({"positions": ["x"]}, "bad_shape"),
        ({"positions": [position(account="zz")]}, "unknown_account"),
        ({"positions": [position(units=12.5)]}, "bad_position"),
        ({"positions": [position(price="1,2")]}, "bad_position"),
        ({"positions": [position()] * 501}, "too_many_rows"),
        ({"gics": [gic(principal="")]}, "bad_gic"),
        ({"gics": [gic(redeemable="maybe")]}, "bad_gic"),
        ({"gics": [gic(maturity_date="2028")]}, "bad_gic"),
    ],
)
def test_draft_refuses_bad_answers(over: dict[str, object], code: str) -> None:
    data = _draft(**over) if "extra" not in over else {**_draft(), "extra": 1}
    with pytest.raises(sd.DraftError) as err:
        sd.parse_draft(data)
    assert err.value.code == code


def test_draft_shape_errors() -> None:
    with pytest.raises(sd.DraftError, match="bad_shape"):
        sd.parse_draft({**_draft(), "accounts": ["x"]})
    with pytest.raises(sd.DraftError, match="bad_shape"):
        sd.parse_draft({**_draft(), "rows": ["x"]})
    two = _draft()
    two["accounts"] = [*two["accounts"], *two["accounts"]]  # type: ignore[misc]
    with pytest.raises(sd.DraftError, match="duplicate_account"):
        sd.parse_draft(two)
    many = _draft()
    many["rows"] = many["rows"] * (sd.MAX_ROWS + 1)  # type: ignore[operator]
    with pytest.raises(sd.DraftError, match="too_many_rows"):
        sd.parse_draft(many)


def test_text_layer_amounts() -> None:
    printed = sd.text_amounts("Opening 1,234.56  fee 4.50 on 2026-12-03 ref 0007")
    assert Decimal("1234.56") in printed
    assert Decimal("4.50") in printed
    assert sd.missing_from_text([Decimal("-4.50"), Decimal("777.77")], printed) == [1]


def test_cost_uses_the_dearest_price_for_an_unknown_model() -> None:
    prices = {"a": sd.Price(4, 20), "b": sd.Price(8, 40)}
    assert sd.cost_micros(prices, "a", 1000, 100) == 4000 + 2000
    assert sd.cost_micros(prices, "zzz", 1000, 100) == 8000 + 4000


def test_pdf_wrapped_tail_joins_the_row_above() -> None:
    """A description-only line followed by a dated row is the tail of the row before it."""
    import io  # noqa: PLC0415

    from reportlab.pdfgen import canvas  # noqa: PLC0415

    buf = io.BytesIO()
    c = canvas.Canvas(buf, pagesize=(612, 792))
    c.drawString(45, 740, "Your RBC personal banking account statement")
    c.drawString(45, 725, "FromDecember1,2026toDecember31,2026")
    c.drawString(45, 710, "Openingbalance $10.00  Closingbalance $3205.50")
    for x, label in ((45, "Date"), (90, "Description"), (319, "Withdrawals($)"),
                     (424, "Deposits($)"), (554, "Balance($)")):  # fmt: skip
        c.drawString(x, 680, label)
    c.drawString(45, 665, "01Dec")
    c.drawString(90, 665, "COFFEE")
    c.drawRightString(370, 665, "4.50")
    c.drawRightString(600, 665, "5.50")
    c.drawString(90, 653, "SHOP #12")
    c.drawString(45, 641, "03Dec")
    c.drawString(90, 641, "PAYROLL")
    c.drawRightString(470, 641, "3,200.00")
    c.drawRightString(600, 641, "3,205.50")
    c.drawString(90, 629, "Closingbalance")
    c.save()
    result = parse(buf.getvalue())
    assert result.statement is not None
    rows = [(r.posted_on.day, r.description, r.amount) for r in result.statement.rows]
    assert rows == [
        (1, "COFFEE SHOP #12", Money.of(Decimal("-4.50"), CAD)),
        (3, "PAYROLL", Money.of(Decimal("3200.00"), CAD)),
    ]
