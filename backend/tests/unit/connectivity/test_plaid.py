"""Plaid gateway, wire format and adapter (docs/specs/M1.3.md §3.2, §3.4, §9).

No network: the gateway runs over an httpx MockTransport, the adapter over support/plaid.py.
"""

from __future__ import annotations

import json
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Any
from uuid import UUID

import httpx
import pytest

from dollarguru.contexts.connectivity.application.link_ports import ProviderLinkError
from dollarguru.contexts.connectivity.domain import plaid as wire
from dollarguru.contexts.connectivity.domain.adapter import (
    AdapterError,
    BalanceFact,
    FetchContext,
    FetchPage,
    RawItem,
    RepairKind,
    TxnFact,
    TxnRemoval,
)
from dollarguru.contexts.connectivity.infrastructure.plaid.adapter import PlaidAdapter
from dollarguru.contexts.connectivity.infrastructure.plaid.gateway import (
    PlaidApiError,
    PlaidEnv,
    PlaidGateway,
    PlaidSettings,
    PlaidTransportError,
)
from dollarguru.contexts.connectivity.infrastructure.plaid.linker import PlaidLinker
from dollarguru.core.secrets import SecretValue
from dollarguru.engines.connection_health import ErrorCode
from support.plaid import FakePlaid, api_error

AS_OF = datetime(2026, 12, 12, 14, 41, tzinfo=UTC)
NEXT_DAY = datetime(2026, 12, 13, 14, 41, tzinfo=UTC)
TOKEN = SecretValue("access-sandbox-fake")
PRODUCT_OF = {
    "get_holdings": "holdings",
    "get_investment_transactions": "activity",
    "get_liabilities": "liabilities",
}
INVESTMENT_CALLS = {"get_holdings", "get_investment_transactions"}


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


def ctx(trigger: str | None = None, as_of: datetime = AS_OF) -> FetchContext:
    return FetchContext(UUID(int=1), UUID(int=2), TOKEN, as_of, trigger=trigger)


async def pages(adapter: PlaidAdapter, c: FetchContext, cursor: str | None) -> list[FetchPage]:
    return [p async for p in adapter.fetch(c, cursor)]


def kinds(ps: list[FetchPage]) -> list[str]:
    return [i.kind for p in ps for i in p.items]


# ======================================================================== gateway (HTTP)


class Recorder:
    def __init__(self, reply: dict[str, Any] | bytes, status: int = 200) -> None:
        self.reply = reply
        self.status = status
        self.requests: list[httpx.Request] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        body = self.reply if isinstance(self.reply, bytes) else json.dumps(self.reply).encode()
        return httpx.Response(
            self.status, content=body, headers={"content-type": "application/json"}
        )

    def body(self, n: int = -1) -> dict[str, Any]:
        return json.loads(self.requests[n].content)


def gateway(rec: Recorder, env: PlaidEnv = PlaidEnv.SANDBOX) -> PlaidGateway:
    settings = PlaidSettings(env, SecretValue("client-id-x"), SecretValue("secret-x"))
    return PlaidGateway(settings, http=httpx.AsyncClient(transport=httpx.MockTransport(rec)))


@pytest.mark.anyio
async def test_amounts_keep_every_digit() -> None:
    raw = (
        b'{"added":[{"transaction_id":"t","amount":12.345678901234567891}],'
        b'"modified":[],"removed":[],"next_cursor":"c","has_more":false,"accounts":[]}'
    )
    rec = Recorder(raw)
    body = await gateway(rec).sync_transactions(TOKEN, None)
    amount = body["added"][0]["amount"]
    assert isinstance(amount, Decimal)
    assert amount == Decimal("12.345678901234567891")
    sent = rec.requests[0]
    assert sent.url.path.endswith("/transactions/sync")
    assert sent.headers["plaid-client-id"] == "client-id-x"
    assert sent.headers["plaid-secret"] == "secret-x"
    assert "cursor" not in rec.body()  # the first call sends no cursor
    assert rec.body()["options"] == {"include_original_description": True}


@pytest.mark.anyio
async def test_link_token_asks_only_for_read_products() -> None:
    rec = Recorder({"link_token": "link-x", "expiration": "2026-12-12T18:41:00Z"})
    token = await gateway(rec).create_link_token(client_user_id="u" * 40)
    assert token.token == "link-x"
    sent = rec.body()
    assert sent["products"] == ["transactions"]
    assert sent["optional_products"] == ["investments", "liabilities"]
    assert sent["country_codes"] == ["CA"]
    assert sent["transactions"] == {"days_requested": 730}
    assert "webhook" not in sent
    assert "auth" not in json.dumps(sent["products"] + sent["optional_products"])
    update = await gateway(rec).create_link_token(client_user_id="u", access_token=TOKEN)
    assert update.token == "link-x"
    assert "products" not in rec.body()
    assert rec.body()["access_token"] == TOKEN.reveal()


@pytest.mark.anyio
async def test_investment_transactions_are_decoded_from_the_raw_body() -> None:
    rec = Recorder(
        b'{"investment_transactions":[{"investment_transaction_id":"i","amount":301.123456789012345}],'
        b'"securities":[],"accounts":[],"total_investment_transactions":1,"request_id":"r",'
        b'"item":{"item_id":"x"}}'
    )
    body = await gateway(rec).get_investment_transactions(
        TOKEN, date(2025, 1, 1), date(2026, 12, 12), 0
    )
    assert body["investment_transactions"][0]["amount"] == Decimal("301.123456789012345")
    assert rec.body()["options"] == {"count": 500, "offset": 0}


@pytest.mark.anyio
async def test_errors_are_reduced_to_codes() -> None:
    rec = Recorder(
        {
            "error_type": "ITEM_ERROR",
            "error_code": "ITEM_LOGIN_REQUIRED",
            "error_message": "the login details of this item have changed",
            "display_message": None,
            "request_id": "rid",
        },
        status=400,
    )
    with pytest.raises(PlaidApiError) as caught:
        await gateway(rec).get_item(TOKEN)
    err = caught.value
    assert (err.status, err.error_type, err.error_code, err.request_id) == (
        400,
        "ITEM_ERROR",
        "ITEM_LOGIN_REQUIRED",
        "rid",
    )
    assert "login details" not in str(err)  # Plaid's message is never kept


@pytest.mark.anyio
async def test_transport_failure() -> None:
    def boom(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("down", request=request)

    settings = PlaidSettings(PlaidEnv.SANDBOX, SecretValue("c"), SecretValue("s"))
    gw = PlaidGateway(settings, http=httpx.AsyncClient(transport=httpx.MockTransport(boom)))
    with pytest.raises(PlaidTransportError):
        await gw.get_liabilities(TOKEN)


@pytest.mark.anyio
async def test_sandbox_endpoints_are_refused_in_production() -> None:
    rec = Recorder({"public_token": "public-sandbox-x"})
    with pytest.raises(PermissionError):
        await gateway(rec, PlaidEnv.PRODUCTION).sandbox_public_token("ins_1")
    assert rec.requests == []


@pytest.mark.anyio
async def test_accounts_and_slow_calls() -> None:
    rec = Recorder({"accounts": [], "item": {"item_id": "x"}, "request_id": "r"})
    gw = gateway(rec)
    await gw.get_accounts(TOKEN)
    # The free, cached endpoint: never /accounts/balance/get, which is paid and asks the bank.
    assert rec.requests[0].url.path == "/accounts/get"
    rec.reply = {"accounts": [], "holdings": [], "securities": [], "liabilities": {}}
    await gw.get_holdings(TOKEN)
    await gw.get_liabilities(TOKEN)
    rec.reply = {"accounts": [], "investment_transactions": [], "total_investment_transactions": 0}
    await gw.get_investment_transactions(TOKEN, date(2025, 1, 1), date(2026, 12, 12), 0)
    # Plaid reads the bank during the first of these calls: one to two minutes.
    assert [r.extensions["timeout"]["read"] for r in rec.requests[1:]] == [150, 150, 150]


# ======================================================================== wire format (pure)


def test_cursor_round_trip() -> None:
    c = wire.Cursor(
        txn="cur-9",
        stage="inv_txn",
        inv_from=date(2026, 12, 1),
        inv_off=500,
        inv_on=date(2026, 12, 12),
        hold_on=date(2026, 12, 11),
        liab_on=date(2026, 12, 11),
        bal={"a": "2026-12-12T14:00:00+00:00"},
        skip=("liabilities",),
    )
    assert wire.Cursor.load(c.dump()) == c
    assert wire.Cursor.load(None) == wire.Cursor()
    assert wire.Cursor.load('{"stage": "bogus"}').stage is None


def test_error_codes() -> None:
    assert wire.error_code("ITEM_LOGIN_REQUIRED", "ITEM_ERROR") is ErrorCode.AUTH_REQUIRED
    assert wire.error_code("X", "RATE_LIMIT_EXCEEDED") is ErrorCode.RATE_LIMITED
    assert wire.error_code("NO_ACCOUNTS", "ITEM_ERROR") is ErrorCode.BAD_DATA
    assert wire.error_code(None, None) is ErrorCode.PROVIDER_ERROR
    assert wire.is_item_limit("TRIAL_CONNECTION_LIMIT", "RATE_LIMIT_EXCEEDED")
    assert not wire.is_item_limit("ITEM_LOGIN_REQUIRED", "ITEM_ERROR")


def _raw(kind: str, payload: dict[str, Any]) -> RawItem:
    return RawItem(kind, "x", payload, AS_OF)


def test_project_signs_money_out_negative_and_owed_balances_negative() -> None:
    txn = _raw(
        "txn",
        {
            "transaction_id": "t1",
            "account_id": "a",
            "amount": "86.40",
            "iso_currency_code": "CAD",
            "date": "2026-12-01",
            "name": "FRESHCO",
            "merchant_name": None,
            "pending": False,
        },
    )
    (fact,) = wire.project(txn)
    assert isinstance(fact, TxnFact)
    assert fact.amount.amount_minor == -8640
    assert fact.posted_on == date(2026, 12, 1)
    assert fact.description == "FRESHCO"
    pending = _raw("txn", {**txn.payload, "pending": True, "merchant_name": "FreshCo"})
    (p,) = wire.project(pending)
    assert isinstance(p, TxnFact)
    assert p.posted_on is None
    assert p.description == "FreshCo"
    # What categorization reads travels beside the description that duplicate detection uses.
    assert (p.bank_description, p.provider_merchant, p.provider_category) == (
        "FRESHCO",
        "FreshCo",
        None,
    )
    rich = _raw(
        "txn",
        {
            **txn.payload,
            "original_description": "FRESHCO #4412 OTTAWA ON",
            "personal_finance_category": {
                "detailed": "FOOD_AND_DRINK_GROCERIES",
                "confidence_level": "HIGH",
            },
        },
    )
    (r,) = wire.project(rich)
    assert isinstance(r, TxnFact)
    assert r.description == "FRESHCO"
    assert r.bank_description == "FRESHCO #4412 OTTAWA ON"
    assert (r.provider_category, r.provider_confidence) == ("FOOD_AND_DRINK_GROCERIES", "HIGH")
    removed = _raw("txn", {"removed": True, "transaction_id": "t1", "account_id": "a"})
    assert wire.project(removed) == [TxnRemoval("a", "t1")]
    card = _raw(
        "balance",
        {
            "account_id": "cc",
            "type": "credit",
            "subtype": "credit card",
            "as_of": "2026-12-12T14:00:00+00:00",
            "balances": {
                "current": "845.12",
                "available": "4154.88",
                "limit": "5000.00",
                "iso_currency_code": "CAD",
            },
        },
    )
    (bal,) = wire.project(card)
    assert isinstance(bal, BalanceFact)
    assert bal.current.amount_minor == -84512
    assert bal.limit is not None
    assert bal.limit.amount_minor == 500000
    assert wire.project(_raw("holding", {"account_id": "a"})) == []


def test_unknown_currency_or_missing_fields_project_nothing() -> None:
    assert wire.project(_raw("txn", {"transaction_id": "t", "account_id": "a"})) == []
    assert wire.project(_raw("txn", {"account_id": "a"})) == []
    assert wire.project(_raw("balance", {"account_id": "a", "balances": {}})) == []


# ======================================================================== adapter


@pytest.mark.anyio
async def test_full_run_then_nothing_new() -> None:
    fake = FakePlaid()
    adapter = PlaidAdapter(fake)
    first = await pages(adapter, ctx(), None)
    assert kinds(first).count("txn") == 9  # 7 added, 1 modified, 1 removed
    assert {"holding", "activity", "liability"} <= set(kinds(first))
    end = wire.Cursor.load(first[-1].cursor)
    assert (end.stage, end.txn, end.inv_on, end.liab_on) == (
        None,
        "cur-3",
        AS_OF.date(),
        AS_OF.date(),
    )
    # The next run the same hour: one empty sync, cached balances dropped, nothing else today.
    fake.calls.clear()
    again = await pages(adapter, ctx(), first[-1].cursor)
    assert kinds(again) == []
    assert [c[0] for c in fake.calls] == ["get_item", "sync_transactions", "get_accounts"]


@pytest.mark.anyio
async def test_manual_sync_asks_plaid_to_refresh_and_rereads_investments() -> None:
    fake = FakePlaid()
    adapter = PlaidAdapter(fake)
    done = (await pages(adapter, ctx(), None))[-1].cursor
    fake.calls.clear()
    await pages(adapter, ctx("manual"), done)
    names = [c[0] for c in fake.calls]
    assert "refresh_transactions" in names
    assert "get_holdings" in names
    assert "get_liabilities" in names


@pytest.mark.anyio
async def test_refresh_refusal_does_not_fail_the_run() -> None:
    fake = FakePlaid(errors={"refresh_transactions": api_error("TRANSACTIONS_REFRESH_LIMIT")})
    assert await pages(PlaidAdapter(fake), ctx("manual"), None)
    fake = FakePlaid(errors={"refresh_transactions": PlaidTransportError("ReadTimeout")})
    assert await pages(PlaidAdapter(fake), ctx("manual"), None)


@pytest.mark.anyio
async def test_mutation_during_pagination_restarts_from_the_loop_start() -> None:
    fake = FakePlaid(errors={"sync_transactions:cur-1": api_error(wire.MUTATION_DURING_PAGINATION)})
    ps = await pages(PlaidAdapter(fake), ctx(), None)
    syncs = [c[1] for c in fake.calls if c[0] == "sync_transactions"]
    assert syncs == [None, "cur-1", None, "cur-1", "cur-2"]
    assert wire.Cursor.load(ps[-1].cursor).txn == "cur-3"


@pytest.mark.anyio
async def test_endless_mutations_fail_the_run() -> None:
    class Always(FakePlaid):
        async def sync_transactions(self, access_token: SecretValue, cursor: str | None) -> Any:
            raise api_error(wire.MUTATION_DURING_PAGINATION)

    with pytest.raises(AdapterError) as caught:
        await pages(PlaidAdapter(Always()), ctx(), None)
    assert caught.value.code is ErrorCode.PROVIDER_ERROR


@pytest.mark.anyio
async def test_item_error_stops_the_run_with_our_code() -> None:
    fake = FakePlaid(item_error={"error_type": "ITEM_ERROR", "error_code": "ITEM_LOGIN_REQUIRED"})
    with pytest.raises(AdapterError) as caught:
        await pages(PlaidAdapter(fake), ctx(), None)
    assert caught.value.code is ErrorCode.AUTH_REQUIRED


@pytest.mark.anyio
async def test_not_ready_is_quiet_and_retried_later() -> None:
    fake = FakePlaid(
        errors={
            "sync_transactions:None": api_error("PRODUCT_NOT_READY"),
            "get_investment_transactions": api_error("PRODUCT_NOT_READY"),
        }
    )
    ps = await pages(PlaidAdapter(fake), ctx("link"), None)
    end = wire.Cursor.load(ps[-1].cursor)
    assert end.txn is None  # no history yet: the follow-up sync starts from the top
    assert end.inv_on is None
    assert end.inv_from is None
    assert end.stage is None


@pytest.mark.anyio
@pytest.mark.parametrize(
    "failing", ["get_holdings", "get_investment_transactions", "get_liabilities"]
)
async def test_optional_product_failure_does_not_block_the_run(failing: str) -> None:
    # 2026-12-29, first real bank: /liabilities/get answered 500 after 30 s, past our timeout.
    fake = FakePlaid(errors={failing: PlaidTransportError("ReadTimeout")})
    adapter = PlaidAdapter(fake)
    ps = await pages(adapter, ctx("link"), None)
    end = wire.Cursor.load(ps[-1].cursor)
    assert (end.stage, end.txn, end.skip) == (None, "cur-3", ())
    assert [p.note for p in ps if p.note] == [f"{PRODUCT_OF[failing]}: transport ReadTimeout"]
    # Asked again the next day, after the transactions (M1.4 §3.3). A failing call can take
    # minutes, so not on every sync of the day.
    fake.calls.clear()
    await pages(adapter, ctx("followup"), ps[-1].cursor)
    assert failing not in [c[0] for c in fake.calls]
    fake.calls.clear()
    await pages(adapter, ctx("followup", NEXT_DAY), ps[-1].cursor)
    names = [c[0] for c in fake.calls]
    assert names[:2] == ["get_item", "sync_transactions"]
    assert failing in names


@pytest.mark.anyio
async def test_investment_and_mortgage_accounts_arrive_without_their_products() -> None:
    # /transactions/sync lists only accounts with transactions; the products that would bring
    # the others can fail for days.
    class BankingOnly(FakePlaid):
        async def sync_transactions(self, access_token: SecretValue, cursor: str | None) -> Any:
            body = await super().sync_transactions(access_token, cursor)
            banking = [a for a in body["accounts"] if a["type"] in {"depository", "credit"}]
            return {**body, "accounts": banking}

    fake = BankingOnly(
        errors={
            "get_holdings": api_error("INTERNAL_SERVER_ERROR"),
            "get_liabilities": api_error("INTERNAL_SERVER_ERROR"),
        }
    )
    ps = await pages(PlaidAdapter(fake), ctx("link"), None)
    seen = {a.external_account_id: a.kind for p in ps for a in p.accounts}
    assert seen["pl-acc-tfsa"] == "investment"
    assert seen["pl-acc-mtg"] == "mortgage"
    balances = [str(i.payload["account_id"]) for p in ps for i in p.items if i.kind == "balance"]
    assert sorted(balances) == ["pl-acc-cc", "pl-acc-chq", "pl-acc-mtg", "pl-acc-tfsa"]


@pytest.mark.anyio
async def test_accounts_failure_keeps_the_stage() -> None:
    fake = FakePlaid(errors={"get_accounts": api_error("INTERNAL_SERVER_ERROR")})
    start = wire.Cursor(stage="inv_txn", inv_off=2).dump()
    ps = await pages(PlaidAdapter(fake), ctx(), start)
    offsets = [c[1][2] for c in fake.calls if c[0] == "get_investment_transactions"]
    assert offsets[0] == 2
    assert next(p.note for p in ps if p.note).startswith("accounts: ")


@pytest.mark.anyio
async def test_optional_product_sign_in_error_still_stops_the_run() -> None:
    fake = FakePlaid(errors={"get_liabilities": api_error("ITEM_LOGIN_REQUIRED")})
    with pytest.raises(AdapterError) as caught:
        await pages(PlaidAdapter(fake), ctx(), None)
    assert caught.value.code is ErrorCode.AUTH_REQUIRED


@pytest.mark.anyio
@pytest.mark.parametrize("stage", ["inv", "inv_txn", "liab", "end"])
async def test_a_run_resumed_mid_way_still_reads_transactions_first(stage: str) -> None:
    fake = FakePlaid()
    ps = await pages(PlaidAdapter(fake), ctx(), wire.Cursor(stage=stage, inv_off=2).dump())
    names = [c[0] for c in fake.calls]
    assert names[:2] == ["get_item", "sync_transactions"]
    assert ("get_holdings" in names) == (stage == "inv")
    offsets = [c[1][2] for c in fake.calls if c[0] == "get_investment_transactions"]
    assert offsets[:1] == {"inv": [0], "inv_txn": [2]}.get(stage, [])
    end = wire.Cursor.load(ps[-1].cursor)
    assert (end.stage, end.txn) == (None, "cur-3")


@pytest.mark.anyio
async def test_transactions_still_being_gathered_are_noted() -> None:
    class Gathering(FakePlaid):
        async def sync_transactions(self, access_token: SecretValue, cursor: str | None) -> Any:
            return {
                "accounts": [],
                "added": [],
                "modified": [],
                "removed": [],
                "next_cursor": "",
                "has_more": False,
                "transactions_update_status": "NOT_READY",
            }

    ps = await pages(PlaidAdapter(Gathering(products=["transactions"])), ctx("link"), None)
    assert [p.note for p in ps if p.note] == ["transactions: NOT_READY"]
    assert wire.Cursor.load(ps[-1].cursor).txn is None


@pytest.mark.anyio
async def test_missing_products_are_skipped_for_good() -> None:
    fake = FakePlaid(
        errors={
            "get_holdings": api_error("NO_INVESTMENT_ACCOUNTS"),
            "get_liabilities": api_error("NO_LIABILITY_ACCOUNTS"),
        }
    )
    adapter = PlaidAdapter(fake)
    ps = await pages(adapter, ctx(), None)
    assert wire.Cursor.load(ps[-1].cursor).skip == ("investments", "liabilities")
    fake.calls.clear()
    await pages(adapter, ctx("manual", datetime(2026, 12, 13, 9, tzinfo=UTC)), ps[-1].cursor)
    assert not {"get_holdings", "get_liabilities"} & {c[0] for c in fake.calls}


# ------------------------------------------------------------ investments (M1.4 §3.3)


def results(ps: list[FetchPage]) -> dict[str, str]:
    return {k: v for p in ps for k, v in (p.results or {}).items()}


def asked(fake: FakePlaid) -> list[str]:
    return [c[0] for c in fake.calls if c[0] in INVESTMENT_CALLS]


@pytest.mark.anyio
async def test_failing_holdings_do_not_hide_the_activity() -> None:
    # Scotiabank, December 2026: the holdings call answers 500 on every try.
    fake = FakePlaid(errors={"get_holdings": api_error("INTERNAL_SERVER_ERROR", status=500)})
    adapter = PlaidAdapter(fake)
    ps = await pages(adapter, ctx(), None)
    assert (kinds(ps).count("holding"), kinds(ps).count("activity")) == (0, 3)
    got = results(ps)
    assert (got["holdings"], got["activity"]) == ("INTERNAL_SERVER_ERROR", "OK")
    # Once a day for the scheduled runs, again when the person taps Sync now.
    fake.calls.clear()
    again = await pages(adapter, ctx("scheduled"), ps[-1].cursor)
    assert asked(fake) == []
    await pages(adapter, ctx("manual"), again[-1].cursor)
    assert set(asked(fake)) == INVESTMENT_CALLS


@pytest.mark.anyio
async def test_products_left_off_the_item_are_asked_for_when_consented() -> None:
    # Scotiabank, January 2027: linked while Plaid could not read investments, so the Item lists
    # only transactions, and every one of these calls answers 500.
    optional = [*INVESTMENT_CALLS, "get_liabilities"]
    fake = FakePlaid(
        products=["transactions"],
        consented=["identity", "investments", "liabilities", "transactions"],
        errors={m: api_error("INTERNAL_SERVER_ERROR", status=500) for m in optional},
    )
    adapter = PlaidAdapter(fake)
    ps = await pages(adapter, ctx(), None)
    assert results(ps) == dict.fromkeys(PRODUCT_OF.values(), "INTERNAL_SERVER_ERROR")
    later = await pages(adapter, ctx("scheduled", NEXT_DAY), ps[-1].cursor)  # Plaid recovered
    assert results(later) == dict.fromkeys(PRODUCT_OF.values(), "OK")
    fake = FakePlaid(products=["transactions"], consented=["transactions"])
    assert results(await pages(PlaidAdapter(fake), ctx(), None)) == {}


@pytest.mark.anyio
async def test_failing_activity_keeps_the_holdings_and_its_start_date() -> None:
    fake = FakePlaid(errors={"get_investment_transactions": PlaidTransportError("ReadTimeout")})
    adapter = PlaidAdapter(fake)
    ps = await pages(adapter, ctx(), None)
    assert kinds(ps).count("holding") == 2
    assert results(ps)["activity"] == "TRANSPORT"
    assert wire.Cursor.load(ps[-1].cursor).inv_from is None
    fake.calls.clear()
    await pages(adapter, ctx("scheduled", NEXT_DAY), ps[-1].cursor)
    [first, *_] = [c[1] for c in fake.calls if c[0] == "get_investment_transactions"]
    assert first[0] < date(2025, 1, 1)  # still the whole two years, nothing skipped


@pytest.mark.anyio
async def test_activity_failing_between_two_pages_is_read_again_in_full() -> None:
    class SecondPageFails(FakePlaid):
        async def get_investment_transactions(
            self, access_token: SecretValue, start: date, end: date, offset: int
        ) -> Any:
            if offset and "once" not in self.errors:
                self.errors["once"] = PlaidTransportError("ReadTimeout")
                raise PlaidTransportError("ReadTimeout")
            return await super().get_investment_transactions(access_token, start, end, offset)

    fake = SecondPageFails()
    adapter = PlaidAdapter(fake)
    ps = await pages(adapter, ctx(), None)
    assert kinds(ps).count("activity") == 2
    end = wire.Cursor.load(ps[-1].cursor)
    assert (end.stage, end.inv_off, end.inv_from) == (None, 0, None)
    more = await pages(adapter, ctx("scheduled", NEXT_DAY), ps[-1].cursor)
    assert kinds(more).count("activity") == 3


@pytest.mark.anyio
async def test_both_investment_calls_failing_still_reads_the_rest() -> None:
    fake = FakePlaid(
        errors={m: api_error("INTERNAL_SERVER_ERROR", status=500) for m in INVESTMENT_CALLS}
    )
    ps = await pages(PlaidAdapter(fake), ctx(), None)
    assert kinds(ps).count("txn") == 9
    assert kinds(ps).count("liability") > 0
    assert len([p.note for p in ps if p.note]) == 2


@pytest.mark.anyio
@pytest.mark.parametrize("method", sorted(INVESTMENT_CALLS))
async def test_investments_not_ready_are_asked_again_by_the_next_run(method: str) -> None:
    fake = FakePlaid(errors={method: api_error("PRODUCT_NOT_READY")})
    adapter = PlaidAdapter(fake)
    ps = await pages(adapter, ctx("link"), None)
    assert [p.note for p in ps if p.note] == [f"{PRODUCT_OF[method]}: NOT_READY"]
    fake.calls.clear()
    await pages(adapter, ctx("followup"), ps[-1].cursor)
    assert set(asked(fake)) == {method}


@pytest.mark.anyio
async def test_a_bank_without_one_investment_call_keeps_the_other() -> None:
    fake = FakePlaid(errors={"get_holdings": api_error("PRODUCTS_NOT_SUPPORTED")})
    adapter = PlaidAdapter(fake)
    ps = await pages(adapter, ctx(), None)
    assert wire.Cursor.load(ps[-1].cursor).skip == ("holdings",)
    fake.calls.clear()
    await pages(adapter, ctx("manual", NEXT_DAY), ps[-1].cursor)
    assert set(asked(fake)) == {"get_investment_transactions"}


@pytest.mark.anyio
async def test_every_crash_point_resumes_without_asking_holdings_twice() -> None:
    whole = await pages(PlaidAdapter(FakePlaid()), ctx(), None)
    want = {(i.kind, i.external_id) for p in whole for i in p.items}
    for n in range(1, len(whole)):
        fake = FakePlaid()
        rest = await pages(PlaidAdapter(fake), ctx(), whole[n - 1].cursor)
        got = {(i.kind, i.external_id) for p in [*whole[:n], *rest] for i in p.items}
        assert got == want
        had_holdings = "holding" in kinds(whole[:n])
        assert ("get_holdings" in asked(fake)) == (not had_holdings)


def _activity(**over: Any) -> RawItem:
    return _raw(
        "activity",
        {"activity": INVESTMENT | over, "security": {}},
    )


INVESTMENT: dict[str, Any] = {
    "investment_transaction_id": "i1",
    "account_id": "a",
    "amount": "250.00",
    "iso_currency_code": "CAD",
    "date": "2026-12-01",
    "name": "CONTRIBUTION",
    "type": "buy",
    "subtype": "contribution",
}


def test_a_contribution_that_buys_a_fund_is_money_in() -> None:
    # Plaid signs this row like a purchase: positive, money out of the account's cash.
    (fact,) = wire.project(_activity())
    assert isinstance(fact, TxnFact)
    assert (fact.amount.amount_minor, fact.kind, fact.external_id) == (
        25000,
        "transfer",
        "investment:i1",
    )
    assert (fact.provider_category, fact.provider_confidence) == (
        "INVESTMENT_CONTRIBUTION",
        "VERY_HIGH",
    )
    (out,) = wire.project(_activity(type="cash", subtype="withdrawal"))
    assert isinstance(out, TxnFact)
    assert out.amount.amount_minor == -25000


def test_a_purchase_sent_as_three_rows_books_only_the_cash_that_arrived() -> None:
    """What Tangerine's funds send, signs included: deposit, cash spent, purchase (M1.4 §16)."""
    cash, fund, moved = (
        {"type": "cash"},
        {"type": "etf"},
        {"type": "transfer", "subtype": "transfer"},
    )
    rows = [
        (moved | {"name": "Deposit - Cash account"}, "250.00", cash),
        (moved | {"name": "Cash out - Cash account"}, "-250.00", cash),
        ({"type": "buy", "subtype": "buy", "name": "Purchase"}, "250.00", fund),
        (moved | {"name": "Deposit reversal - Cash account"}, "-40.00", cash),
    ]
    facts = [
        fact
        for n, (over, amount, security) in enumerate(rows)
        for fact in wire.project(
            _raw(
                "activity",
                {
                    "activity": INVESTMENT
                    | over
                    | {"amount": amount, "investment_transaction_id": f"t{n}"},
                    "security": security,
                },
            )
        )
    ]
    booked = [
        (f.external_id, f.amount.amount_minor, f.provider_category)
        for f in facts
        if isinstance(f, TxnFact)
    ]
    assert booked == [
        ("investment:t0", 25000, "INVESTMENT_CONTRIBUTION"),
        ("investment:t3", -4000, "INVESTMENT_WITHDRAWAL"),
    ]


@pytest.mark.parametrize(
    "over",
    [
        {"subtype": "buy"},
        {"type": "cash", "subtype": "dividend"},
        {"type": "cash", "subtype": "something new"},
        {"amount": "0"},
        {"amount": None},
        {"iso_currency_code": None},
        {"date": None},
    ],
)
def test_activity_inside_the_account_projects_nothing(over: dict[str, Any]) -> None:
    assert wire.project(_activity(**over)) == []


@pytest.mark.anyio
async def test_item_without_optional_products() -> None:
    fake = FakePlaid(products=["transactions"])
    ps = await pages(PlaidAdapter(fake), ctx(), None)
    assert set(kinds(ps)) == {"balance", "txn"}


@pytest.mark.anyio
async def test_no_gateway_or_no_token() -> None:
    with pytest.raises(AdapterError) as no_gw:
        await pages(PlaidAdapter(None), ctx(), None)
    assert no_gw.value.code is ErrorCode.INTERNAL
    bare = FetchContext(UUID(int=1), UUID(int=2), None, AS_OF)
    with pytest.raises(AdapterError) as no_token:
        await pages(PlaidAdapter(FakePlaid()), bare, None)
    assert no_token.value.code is ErrorCode.AUTH_REQUIRED


def test_repair_advice() -> None:
    adapter = PlaidAdapter(None)
    relink = adapter.repair(ErrorCode.AUTH_REQUIRED)
    assert relink.kind is RepairKind.RELINK
    assert relink.params == {"adapter": "plaid", "mode": "update"}
    revoked = adapter.repair(ErrorCode.CONSENT_REVOKED)
    assert revoked.kind is RepairKind.IMPORT_FALLBACK
    assert adapter.repair(ErrorCode.PROVIDER_ERROR).kind is not RepairKind.RELINK


# ======================================================================== linker


@pytest.mark.anyio
async def test_linker_maps_errors() -> None:
    fake = FakePlaid(
        errors={
            "exchange_public_token": api_error(
                "TRIAL_CONNECTION_LIMIT", "RATE_LIMIT_EXCEEDED", 429
            ),
            "remove_item": api_error("ITEM_NOT_FOUND", "INVALID_INPUT"),
        }
    )
    linker = PlaidLinker(fake)
    assert linker.environment == "sandbox"
    with pytest.raises(ProviderLinkError) as caught:
        await linker.exchange(SecretValue("public-sandbox-x"))
    assert caught.value.item_limit
    with pytest.raises(ProviderLinkError) as gone:
        await linker.remove(TOKEN)
    assert gone.value.code == "gone"
    issued = await linker.link_token("u", None)
    assert issued.token == "link-sandbox-fake"


def test_alternative_routes() -> None:
    from dollarguru.contexts.connectivity.application.health import (  # noqa: PLC0415
        alternative_routes,
    )
    from dollarguru.engines.connection_health import ConnStatus  # noqa: PLC0415

    broken = alternative_routes("plaid", ["plaid", "file"], ConnStatus.NEEDS_REAUTH)
    assert [(r.adapter, r.action) for r in broken] == [("file", "import_statement")]
    healthy_file = alternative_routes("file", ["flinks", "plaid"], ConnStatus.HEALTHY)
    assert [r.action for r in healthy_file] == ["connect_plaid"]
    assert [r.action for r in alternative_routes("plaid", [], ConnStatus.BROKEN)] == [
        "import_statement"
    ]
    ordered = alternative_routes("flinks", ["plaid", "file"], ConnStatus.BROKEN)
    assert [r.adapter for r in ordered] == ["file", "plaid"]
