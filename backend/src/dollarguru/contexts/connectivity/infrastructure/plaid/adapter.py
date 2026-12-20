"""The `plaid` source adapter (docs/specs/M1.3.md §3.4).

Fetch order per run: the Item's status and products, then `/transactions/sync` pages, then
investments (holdings and investment transactions) when the Item has them, then liabilities at
most once a day. Each yielded page carries the cursor to resume after it.

Plaid's rule for `/transactions/sync`: if a page fails mid-loop (notably with
TRANSACTIONS_SYNC_MUTATION_DURING_PAGINATION), restart from the cursor the loop *started* with.
So intermediate pages commit that starting cursor and only the last page (has_more false)
commits Plaid's new cursor. A crash mid-loop re-fetches from the start; the re-sent records are
exact duplicates and are dropped at ingest (INV-04).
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
        try:
            products = await self._products(token)
            if ctx.trigger == "manual":
                await self._refresh(token)
            async for page in self._transactions(ctx, token, state):
                state = wire.Cursor.load(page.cursor)
                yield page
            if "investments" in products and "investments" not in state.skip:
                async for page in self._investments(ctx, token, state):
                    state = wire.Cursor.load(page.cursor)
                    yield page
            if "liabilities" in products and "liabilities" not in state.skip:
                today = ctx.as_of.date()
                if state.liab_on != today:
                    async for page in self._liabilities(ctx, token, state, today):
                        state = wire.Cursor.load(page.cursor)
                        yield page
        except (PlaidApiError, PlaidTransportError) as exc:
            raise adapter_error(exc) from None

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
            pages: list[FetchPage] = []
            try:
                while True:
                    body = await self._gateway.sync_transactions(token, cursor)
                    accounts, items = _accounts_and_balances(body, ctx)
                    items.extend(wire.txn_items(body, ctx.as_of))
                    cursor = str(body.get("next_cursor") or "") or cursor
                    done = not body.get("has_more")
                    # Intermediate pages commit the loop's start cursor (module docstring).
                    resume = replace(state, txn=cursor if done else start).dump()
                    pages.append(FetchPage(items, accounts, resume))
                    if done:
                        break
            except PlaidApiError as exc:
                if exc.error_code == wire.MUTATION_DURING_PAGINATION and attempt < MAX_RESTARTS:
                    log.info("plaid sync restarted after a mutation during pagination")
                    continue
                if exc.error_code == "PRODUCT_NOT_READY":
                    # The Item was created seconds ago: keep the cursor, and a follow-up or the
                    # next scheduled sync gets the history. Not a failure the person must see.
                    log.info("plaid transactions not ready yet")
                    return
                raise
            for page in pages:
                yield page
            return

    async def _investments(
        self, ctx: FetchContext, token: SecretValue, state: wire.Cursor
    ) -> AsyncIterator[FetchPage]:
        today = ctx.as_of.date()
        try:
            holdings = await self._gateway.get_holdings(token)
        except PlaidApiError as exc:
            if exc.error_code in wire.PRODUCT_MISSING:
                yield _skip(state, "investments")
                return
            if exc.error_code == "PRODUCT_NOT_READY":
                return  # try again next run
            raise
        accounts, items = _accounts_and_balances(holdings, ctx)
        items.extend(wire.holding_items(holdings, ctx.as_of))
        yield FetchPage(items, accounts, state.dump())
        start = (
            state.inv_from - INVESTMENT_OVERLAP
            if state.inv_from
            else today - FIRST_INVESTMENT_HISTORY
        )
        offset = 0
        while True:
            try:
                body = await self._gateway.get_investment_transactions(token, start, today, offset)
            except PlaidApiError as exc:
                # Teams created after 2026-11-18 get PRODUCT_NOT_READY here until Plaid has the
                # history (no webhook tells us); inv_from stays put, so the next run asks again.
                if exc.error_code == "PRODUCT_NOT_READY":
                    return
                raise
            batch = wire.activity_items(body, ctx.as_of)
            offset += len(body.get("investment_transactions") or [])
            done = not batch or offset >= int(body.get("total_investment_transactions") or 0)
            resume = replace(state, inv_from=today if done else state.inv_from)
            yield FetchPage(batch, [], resume.dump())
            if done:
                return

    async def _liabilities(
        self, ctx: FetchContext, token: SecretValue, state: wire.Cursor, today: date
    ) -> AsyncIterator[FetchPage]:
        try:
            body = await self._gateway.get_liabilities(token)
        except PlaidApiError as exc:
            if exc.error_code in wire.PRODUCT_MISSING:
                yield _skip(state, "liabilities")
                return
            if exc.error_code == "PRODUCT_NOT_READY":
                return
            raise
        accounts, items = _accounts_and_balances(body, ctx)
        items.extend(wire.liability_items(body, ctx.as_of))
        yield FetchPage(items, accounts, replace(state, liab_on=today).dump())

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
    body: Json, ctx: FetchContext
) -> tuple[list[AccountSeen], list[RawItem]]:
    accounts: list[AccountSeen] = []
    items: list[RawItem] = []
    for a in body.get("accounts") or []:
        seen = wire.account_seen(a)
        if seen is not None:
            accounts.append(seen)
        balance = wire.balance_item(a, ctx.as_of)
        if balance is not None:
            items.append(balance)
    return accounts, items


def _skip(state: wire.Cursor, product: str) -> FetchPage:
    return FetchPage([], [], replace(state, skip=tuple(sorted({*state.skip, product}))).dump())
