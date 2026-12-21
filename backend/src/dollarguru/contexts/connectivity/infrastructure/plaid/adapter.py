"""The `plaid` source adapter (docs/specs/M1.3.md §3.4).

Fetch order per run: the Item's status and products, then `/transactions/sync` pages, then
investments (holdings and investment transactions) and liabilities, each at most once a day
(investments again on a manual sync). Every yielded page carries the cursor to resume right
after it, including the stage the run had reached, so a crash after page N resumes at N+1
(NFR-034); the run's last page returns the stage to the start.

Plaid's rule for `/transactions/sync`: if a page fails mid-loop with
TRANSACTIONS_SYNC_MUTATION_DURING_PAGINATION, restart from the cursor the loop started with.
Pages already yielded stay committed; the restart re-sends their records, which are upserts
keyed by Plaid's ids, so the ledger ends the same (INV-04 drops exact repeats at ingest).

Plaid repeats its cached balances on every call: a balance whose account and as-of time are
already stored is dropped (Cursor.new_balances), so re-reads store nothing new.
"""

from __future__ import annotations

import logging
from collections.abc import AsyncIterator, Sequence
from dataclasses import replace
from datetime import date, timedelta

from dollarguru.contexts.connectivity.domain import plaid as wire
from dollarguru.contexts.connectivity.domain.adapter import (
    AccountSeen,
    AdapterError,
    Capability,
    FetchContext,
    FetchPage,
    LedgerFact,
    RawItem,
    RepairAction,
    RepairKind,
    default_repair,
)
from dollarguru.contexts.connectivity.infrastructure.plaid.gateway import (
    Gateway,
    Json,
    PlaidApiError,
    PlaidTransportError,
)
from dollarguru.core.secrets import SecretValue
from dollarguru.engines.connection_health import DEFAULT_MIN_REFRESH, ErrorCode

log = logging.getLogger(__name__)

MAX_RESTARTS = 3  # mutation-during-pagination restarts per run before giving up
FIRST_INVESTMENT_HISTORY = timedelta(days=730)  # Plaid returns at most 24 months
INVESTMENT_OVERLAP = timedelta(days=30)  # re-read recent activity: late postings and fixes


def adapter_error(exc: PlaidApiError | PlaidTransportError) -> AdapterError:
    if isinstance(exc, PlaidTransportError):
        return AdapterError(ErrorCode.PROVIDER_ERROR, f"transport {exc}")
    return AdapterError(wire.error_code(exc.error_code, exc.error_type), exc.detail)


class PlaidAdapter:
    kind = "plaid"
    version = wire.PLAID_VERSION
    capabilities = frozenset(
        {Capability.TXNS, Capability.BALANCES, Capability.HOLDINGS, Capability.LIABILITY_DETAILS}
    )
    min_refresh = DEFAULT_MIN_REFRESH

    def __init__(self, gateway: Gateway | None) -> None:
        self._gateway_or_none = gateway

    @property
    def _gateway(self) -> Gateway:
        if self._gateway_or_none is None:
            # The API process registers the adapter without Plaid's secret (M1.3 Q3).
            raise AdapterError(ErrorCode.INTERNAL, "Plaid is not configured in this process")
        return self._gateway_or_none

    # -------------------------------------------------------------- SourceAdapter

    async def fetch(self, ctx: FetchContext, cursor: str | None) -> AsyncIterator[FetchPage]:
        if ctx.credential is None:
            raise AdapterError(ErrorCode.AUTH_REQUIRED, "no Plaid access token stored")
        token = ctx.credential
        state = wire.Cursor.load(cursor)
        today = ctx.as_of.date()
        try:
            products = await self._products(token)
            if state.stage is None:
                if ctx.trigger == "manual":
                    await self._refresh(token)
                async for page in self._transactions(ctx, token, state):
                    state = wire.Cursor.load(page.cursor)
                    yield page
            if state.stage == "inv" and not self._wants_investments(ctx, products, state):
                state = replace(state, stage="liab")
            if state.stage in {"inv", "inv_txn"}:
                async for page in self._investments(ctx, token, state):
                    state = wire.Cursor.load(page.cursor)
                    yield page
            if state.stage == "liab" and (
                "liabilities" in products
                and "liabilities" not in state.skip
                and state.liab_on != today
            ):
                async for page in self._liabilities(ctx, token, state, today):
                    state = wire.Cursor.load(page.cursor)
                    yield page
            if state.stage is not None:  # close the run: the next one starts from the top
                yield FetchPage([], [], replace(state, stage=None, inv_off=0).dump())
        except (PlaidApiError, PlaidTransportError) as exc:
            raise adapter_error(exc) from None

    @staticmethod
    def _wants_investments(ctx: FetchContext, products: frozenset[str], state: wire.Cursor) -> bool:
        if "investments" not in products or "investments" in state.skip:
            return False
        return state.inv_on != ctx.as_of.date() or ctx.trigger == "manual"

    async def _products(self, token: SecretValue) -> frozenset[str]:
        """The Item's products; an Item error (login required, ...) stops the run here."""
        body = await self._gateway.get_item(token)
        item: Json = body.get("item") or {}
        error = item.get("error")
        if isinstance(error, dict) and error.get("error_code"):
            raise PlaidApiError(
                status=None,
                error_type=str(error.get("error_type") or ""),
                error_code=str(error.get("error_code")),
                request_id=str(body.get("request_id") or "") or None,
            )
        names = [*(item.get("products") or []), *(item.get("billed_products") or [])]
        return frozenset(str(n) for n in names)

    async def _refresh(self, token: SecretValue) -> None:
        """Sync now: ask Plaid to fetch new transactions from the bank (Transactions Refresh).

        Without webhooks (Q4) the sync job also defers two follow-up syncs to pick them up.
        A refusal here (rate limit, product not ready) is not worth failing the run for.
        """
        try:
            await self._gateway.refresh_transactions(token)
        except PlaidApiError as exc:
            code = wire.error_code(exc.error_code, exc.error_type)
            if code in {ErrorCode.AUTH_REQUIRED, ErrorCode.MFA_REQUIRED, ErrorCode.CONSENT_REVOKED}:
                raise
            log.info("plaid refresh not done: %s", exc.error_code)

    async def _transactions(
        self, ctx: FetchContext, token: SecretValue, state: wire.Cursor
    ) -> AsyncIterator[FetchPage]:
        start = state.txn
        for attempt in range(MAX_RESTARTS + 1):
            cursor = start
            try:
                while True:
                    body = await self._gateway.sync_transactions(token, cursor)
                    accounts, items, state = _accounts_and_balances(body, ctx, state)
                    items.extend(wire.txn_items(body, ctx.as_of))
                    cursor = str(body.get("next_cursor") or "") or cursor
                    done = not body.get("has_more")
                    state = replace(state, txn=cursor, stage="inv" if done else None)
                    yield FetchPage(items, accounts, state.dump())
                    if done:
                        return
            except PlaidApiError as exc:
                if exc.error_code == wire.MUTATION_DURING_PAGINATION and attempt < MAX_RESTARTS:
                    log.info("plaid sync restarted after a mutation during pagination")
                    continue
                if exc.error_code == "PRODUCT_NOT_READY":
                    # The Item was created seconds ago: keep the cursor, and a follow-up or the
                    # next scheduled sync gets the history. Not a failure the person must see.
                    log.info("plaid transactions not ready yet")
                    yield FetchPage([], [], replace(state, txn=start, stage="inv").dump())
                    return
                raise
        raise AdapterError(ErrorCode.PROVIDER_ERROR, "Plaid kept changing during pagination")

    async def _investments(
        self, ctx: FetchContext, token: SecretValue, state: wire.Cursor
    ) -> AsyncIterator[FetchPage]:
        today = ctx.as_of.date()
        if state.stage == "inv":
            try:
                holdings = await self._gateway.get_holdings(token)
            except PlaidApiError as exc:
                if exc.error_code in wire.PRODUCT_MISSING:
                    yield _skip(replace(state, stage="liab"), "investments")
                    return
                if exc.error_code == "PRODUCT_NOT_READY":
                    yield FetchPage([], [], replace(state, stage="liab").dump())  # next run
                    return
                raise
            accounts, items, state = _accounts_and_balances(holdings, ctx, state)
            items.extend(wire.holding_items(holdings, ctx.as_of))
            state = replace(state, stage="inv_txn", inv_off=0)
            yield FetchPage(items, accounts, state.dump())
        start = (
            state.inv_from - INVESTMENT_OVERLAP
            if state.inv_from
            else today - FIRST_INVESTMENT_HISTORY
        )
        offset = state.inv_off
        while True:
            try:
                body = await self._gateway.get_investment_transactions(token, start, today, offset)
            except PlaidApiError as exc:
                # Teams created after 2026-11-18 get PRODUCT_NOT_READY here until Plaid has the
                # history (no webhook tells us); inv_from and inv_on stay, so the next run asks.
                if exc.error_code == "PRODUCT_NOT_READY":
                    yield FetchPage([], [], replace(state, stage="liab", inv_off=0).dump())
                    return
                raise
            batch = wire.activity_items(body, ctx.as_of)
            offset += len(body.get("investment_transactions") or [])
            done = not batch or offset >= int(body.get("total_investment_transactions") or 0)
            if done:
                state = replace(state, stage="liab", inv_off=0, inv_from=today, inv_on=today)
            else:
                state = replace(state, inv_off=offset)
            yield FetchPage(batch, [], state.dump())
            if done:
                return

    async def _liabilities(
        self, ctx: FetchContext, token: SecretValue, state: wire.Cursor, today: date
    ) -> AsyncIterator[FetchPage]:
        try:
            body = await self._gateway.get_liabilities(token)
        except PlaidApiError as exc:
            if exc.error_code in wire.PRODUCT_MISSING:
                yield _skip(replace(state, stage="end"), "liabilities")
                return
            if exc.error_code == "PRODUCT_NOT_READY":
                return
            raise
        accounts, items, state = _accounts_and_balances(body, ctx, state)
        items.extend(wire.liability_items(body, ctx.as_of))
        yield FetchPage(items, accounts, replace(state, liab_on=today, stage="end").dump())

    def repair(self, error: ErrorCode | None) -> RepairAction:
        match error:
            case ErrorCode.AUTH_REQUIRED | ErrorCode.MFA_REQUIRED:
                return RepairAction(
                    RepairKind.RELINK,
                    "Sign in to your bank again in Plaid to resume syncing.",
                    {"adapter": "plaid", "mode": "update"},
                )
            case ErrorCode.CONSENT_REVOKED:
                # The Item is gone at Plaid: update mode can't revive it, a new link would
                # use another Item of the free plan, so the statement route comes first.
                return RepairAction(
                    RepairKind.IMPORT_FALLBACK,
                    "Access to this bank was withdrawn. Import a statement, or connect it again.",
                    {"adapter": "plaid", "mode": "create"},
                )
            case _:
                return default_repair(error)

    def project(self, item: RawItem) -> Sequence[LedgerFact]:
        return wire.project(item)


def _accounts_and_balances(
    body: Json, ctx: FetchContext, state: wire.Cursor
) -> tuple[list[AccountSeen], list[RawItem], wire.Cursor]:
    accounts: list[AccountSeen] = []
    items: list[RawItem] = []
    for a in body.get("accounts") or []:
        seen = wire.account_seen(a)
        if seen is not None:
            accounts.append(seen)
        balance = wire.balance_item(a, ctx.as_of)
        if balance is not None:
            items.append(balance)
    kept, state = state.new_balances(items)
    return accounts, kept, state


def _skip(state: wire.Cursor, product: str) -> FetchPage:
    return FetchPage([], [], replace(state, skip=tuple(sorted({*state.skip, product}))).dump())
