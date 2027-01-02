"""The `plaid` source adapter (docs/specs/M1.3.md §3.4).

Fetch order per run: the Item's status and products, then `/transactions/sync` pages, then
`/accounts/get` (every shared account, also those without transactions), then holdings,
investment activity and liabilities. Each of those three is asked for at most once a day,
whatever the answer, and again on a manual sync.
Every yielded page carries the cursor to resume right after it, including the stage the run had
reached, so a crash after page N resumes at N+1 (NFR-034); the run's last page returns the stage
to the start.

Transactions come first in every run, also in one that resumes a later stage. Investments and
liabilities are optional: when Plaid can't serve them the run goes on, leaves a note, and asks
again later (M1.3 §16, M1.4 §3.3). Only an error that needs the person (sign in again) stops the
run.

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
OK = "OK"  # the result code of an optional call that answered
INVESTMENT_OVERLAP = timedelta(days=30)  # re-read recent activity: late postings and fixes


# Errors only the person can clear: these stop the run whichever call reports them.
_NEEDS_PERSON = frozenset(
    {ErrorCode.AUTH_REQUIRED, ErrorCode.MFA_REQUIRED, ErrorCode.CONSENT_REVOKED}
)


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
            # An earlier run may have stopped in a later stage. Transactions are still read first,
            # or a product that keeps failing would keep them from ever arriving.
            resume = state.stage
            if ctx.trigger == "manual":
                await self._refresh(token)
            async for page in self._transactions(ctx, token, state):
                state = wire.Cursor.load(page.cursor)
                yield page
            if resume is not None:
                state = replace(state, stage=resume)
            # Investment and mortgage accounts are not in /transactions/sync, and their own
            # products can fail: list every account the person shared, with its balance.
            accounts = self._accounts(ctx, token, state)
            async for page in self._optional("accounts", accounts, state, state):
                state = wire.Cursor.load(page.cursor)
                yield page
            if state.stage in {"inv", "inv_txn"}:
                async for page in self._investments(ctx, token, products, state):
                    state = wire.Cursor.load(page.cursor)
                    yield page
                state = replace(state, stage="liab", inv_off=0)
            if state.stage == "liab" and self._wants(
                ctx, products, state, "liabilities", state.liab_on
            ):
                liabilities = self._liabilities(ctx, token, state, today)
                async for page in self._optional(
                    "liabilities", liabilities, state, replace(state, liab_on=today, stage="end")
                ):
                    state = wire.Cursor.load(page.cursor)
                    yield page
            if state.stage is not None:  # close the run: the next one starts from the top
                yield FetchPage([], [], replace(state, stage=None, inv_off=0).dump())
        except (PlaidApiError, PlaidTransportError) as exc:
            raise adapter_error(exc) from None

    @staticmethod
    async def _optional(
        product: str, pages: AsyncIterator[FetchPage], state: wire.Cursor, failed: wire.Cursor
    ) -> AsyncIterator[FetchPage]:
        """`pages`, but a failure at Plaid moves on to `failed` instead of ending the run."""
        try:
            async for page in pages:
                state = wire.Cursor.load(page.cursor)
                yield page
        except (PlaidApiError, PlaidTransportError) as exc:
            error = adapter_error(exc)
            if error.code in _NEEDS_PERSON:
                raise
            log.warning("plaid %s not read: %s", product, error.detail)
            # Balances of earlier pages stay recorded as stored.
            failed = replace(failed, bal=state.bal)
            code = exc.error_code if isinstance(exc, PlaidApiError) else "TRANSPORT"
            yield FetchPage(
                [],
                [],
                failed.dump(),
                note=f"{product}: {error.detail}",
                results={product: code or "UNKNOWN"},
            )

    @staticmethod
    def _wants(
        ctx: FetchContext,
        products: frozenset[str],
        state: wire.Cursor,
        product: str,
        asked_on: date | None,
    ) -> bool:
        """Ask for `product` at most once a day, and again on Sync now."""
        needs = "liabilities" if product == "liabilities" else "investments"
        if needs not in products or {needs, product} & set(state.skip):
            return False
        return asked_on != ctx.as_of.date() or ctx.trigger == "manual"

    async def _products(self, token: SecretValue) -> frozenset[str]:
        """The products to ask for; an Item error (login required, ...) stops the run here.

        `consented_products` counts too. Link asks for investments and liabilities as optional
        products: when Plaid can't read one at that moment, it leaves it off the Item, and adds
        it the first time its endpoint answers (plaid.com/docs/link/initializing-products, read
        2027-01-02). Asking only for `products` would never ask (M1.4 §17).
        """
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
        lists = ("products", "billed_products", "consented_products")
        return frozenset(str(n) for name in lists for n in item.get(name) or [])

    async def _refresh(self, token: SecretValue) -> None:
        """Sync now: ask Plaid to fetch new transactions from the bank (Transactions Refresh).

        Without webhooks (Q4) the sync job also defers two follow-up syncs to pick them up.
        A refusal here (rate limit, product not ready) is not worth failing the run for.
        """
        try:
            await self._gateway.refresh_transactions(token)
        except (PlaidApiError, PlaidTransportError) as exc:
            error = adapter_error(exc)
            if error.code in _NEEDS_PERSON:
                raise
            log.info("plaid refresh not done: %s", error.detail)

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
                    # Plaid answers 200 with nothing while it is still collecting a new Item.
                    waiting = body.get("transactions_update_status") == "NOT_READY"
                    note = "transactions: NOT_READY" if waiting else None
                    yield FetchPage(items, accounts, state.dump(), note=note)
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
                    note = "transactions: NOT_READY"
                    yield FetchPage([], [], replace(state, txn=start, stage="inv").dump(), note)
                    return
                raise
        raise AdapterError(ErrorCode.PROVIDER_ERROR, "Plaid kept changing during pagination")

    async def _accounts(
        self, ctx: FetchContext, token: SecretValue, state: wire.Cursor
    ) -> AsyncIterator[FetchPage]:
        body = await self._gateway.get_accounts(token)
        accounts, items, state = _accounts_and_balances(body, ctx, state)
        yield FetchPage(items, accounts, state.dump())

    async def _investments(
        self,
        ctx: FetchContext,
        token: SecretValue,
        products: frozenset[str],
        state: wire.Cursor,
    ) -> AsyncIterator[FetchPage]:
        today = ctx.as_of.date()
        # Holdings and activity are separate products at the bank's side too: one can fail for
        # days while the other works, so neither waits for the other (M1.4 §3.3).
        if state.stage == "inv":
            if self._wants(ctx, products, state, "holdings", state.hold_on):
                tried = replace(state, hold_on=today, stage="inv_txn", inv_off=0)
                holdings = self._holdings(ctx, token, state, tried)
                async for page in self._optional("holdings", holdings, state, tried):
                    state = wire.Cursor.load(page.cursor)
                    yield page
            state = replace(state, stage="inv_txn", inv_off=0)
        # A run that stopped between two pages of activity finishes them first.
        if state.inv_off or self._wants(ctx, products, state, "activity", state.inv_on):
            tried = replace(state, inv_on=today, stage="liab", inv_off=0)
            activity = self._activity(ctx, token, state, tried)
            async for page in self._optional("activity", activity, state, tried):
                yield page

    async def _holdings(
        self, ctx: FetchContext, token: SecretValue, state: wire.Cursor, done: wire.Cursor
    ) -> AsyncIterator[FetchPage]:
        try:
            body = await self._gateway.get_holdings(token)
        except PlaidApiError as exc:
            page = _not_offered(exc, "holdings", state, done)
            if page is None:
                raise
            yield page
            return
        accounts, items, state = _accounts_and_balances(body, ctx, state)
        items.extend(wire.holding_items(body, ctx.as_of))
        cursor = replace(done, bal=state.bal).dump()
        yield FetchPage(items, accounts, cursor, results={"holdings": OK})

    async def _activity(
        self, ctx: FetchContext, token: SecretValue, state: wire.Cursor, done: wire.Cursor
    ) -> AsyncIterator[FetchPage]:
        today = ctx.as_of.date()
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
                # history (no webhook tells us).
                page = _not_offered(exc, "activity", state, done)
                if page is None:
                    raise
                yield page
                return
            batch = wire.activity_items(body, ctx.as_of)
            offset += len(body.get("investment_transactions") or [])
            if not batch or offset >= int(body.get("total_investment_transactions") or 0):
                cursor = replace(done, inv_from=today).dump()
                yield FetchPage(batch, [], cursor, results={"activity": OK})
                return
            state = replace(state, inv_off=offset)
            yield FetchPage(batch, [], state.dump())

    async def _liabilities(
        self, ctx: FetchContext, token: SecretValue, state: wire.Cursor, today: date
    ) -> AsyncIterator[FetchPage]:
        try:
            body = await self._gateway.get_liabilities(token)
        except PlaidApiError as exc:
            if exc.error_code in wire.PRODUCT_MISSING:
                page = _skip(replace(state, stage="end"), "liabilities")
                yield replace(page, results={"liabilities": exc.error_code})
                return
            if exc.error_code == "PRODUCT_NOT_READY":
                return
            raise
        accounts, items, state = _accounts_and_balances(body, ctx, state)
        items.extend(wire.liability_items(body, ctx.as_of))
        cursor = replace(state, liab_on=today, stage="end").dump()
        yield FetchPage(items, accounts, cursor, results={"liabilities": OK})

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


def _not_offered(
    exc: PlaidApiError, product: str, state: wire.Cursor, done: wire.Cursor
) -> FetchPage | None:
    """The page for a refusal that is not a failure; None for a real failure."""
    code = exc.error_code
    if code in wire.PRODUCT_MISSING:
        # "No investment accounts" is true of both calls; any other refusal is this call's own.
        skip = "investments" if code == "NO_INVESTMENT_ACCOUNTS" else product
        page = _skip(done, skip)
    elif code == "PRODUCT_NOT_READY":
        # Still being gathered: not marked as asked, so the next run asks again.
        asked = replace(done, hold_on=state.hold_on, inv_on=state.inv_on)
        page = FetchPage([], [], asked.dump(), note=f"{product}: NOT_READY")
    else:
        return None
    return replace(page, results={product: code})


def _skip(state: wire.Cursor, product: str) -> FetchPage:
    return FetchPage([], [], replace(state, skip=tuple(sorted({*state.skip, product}))).dump())
