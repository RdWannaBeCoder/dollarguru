"""A read-only gateway over the official Plaid SDK (docs/specs/M1.3.md §3.2).

Why a gateway and not the SDK directly:

* **INV-10.** `AsyncPlaid` also exposes Transfer, Payment Initiation, Wallet and Auth. This class
  exposes only the read-only calls DollarGuru makes, and the money-movement checker bans the
  other sub-clients in any module that imports `plaid` (tools/money_movement_denylist.toml).
* **No floats for money (CLAUDE.md #1).** The SDK's response models type amounts as `float`.
  Every call goes through `with_raw_response`, and the body is parsed here with
  `parse_float=Decimal`; the SDK's models are never read.
* **Secrets.** The client id and secret arrive as `SecretValue`s from the `SecretStore` and
  live only in the worker process (Q3). Request and response bodies are never logged; errors
  carry Plaid's error type, code and request id only.
"""

from __future__ import annotations

import json
from collections.abc import Awaitable, Callable, Mapping, Sequence
from contextvars import ContextVar
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from enum import StrEnum
from typing import Any, Protocol

import httpx
from plaid import AsyncPlaid
from plaid.core.api_error import ApiError
from plaid.environment import PlaidEnvironment
from plaid.requests.transactions_sync_request_options import TransactionsSyncRequestOptionsParams

from dollarguru.core.secrets import SecretValue

CLIENT_NAME = "DollarGuru"  # what Link shows; at most 30 characters
COUNTRY_CODES = ("CA",)
# Transactions is required; investments and liabilities come when the institution offers them
# (Plaid's Canadian Liabilities coverage is "limited"). Never auth, transfer, payment_initiation
# or signal: INV-10, enforced by tools/check_money_movement.py on this list.
LINK_PRODUCTS = ("transactions",)
LINK_OPTIONAL_PRODUCTS = ("investments", "liabilities")
DAYS_REQUESTED = 730  # FR-004: the most history Plaid will fetch for a new Item
SYNC_PAGE = 500  # /transactions/sync maximum
INVESTMENT_PAGE = 500  # /investments/transactions/get maximum
TIMEOUT = httpx.Timeout(30.0, connect=10.0)
# Investments and liabilities: Plaid can read the bank during the call, and says the first one
# after linking may take one to two minutes (plaid.com/docs/investments, checked 2026-12-29).
SLOW_TIMEOUT_S = 150.0

type Json = dict[str, Any]


class PlaidEnv(StrEnum):
    SANDBOX = "sandbox"
    PRODUCTION = "production"

    @property
    def base_url(self) -> str:
        return (
            PlaidEnvironment.SANDBOX.value
            if self is PlaidEnv.SANDBOX
            else PlaidEnvironment.PRODUCTION.value
        )


@dataclass(frozen=True, slots=True)
class PlaidSettings:
    env: PlaidEnv
    client_id: SecretValue
    secret: SecretValue


class PlaidApiError(Exception):
    """A Plaid error response, reduced to what may be stored and logged."""

    def __init__(
        self,
        *,
        status: int | None,
        error_type: str | None,
        error_code: str | None,
        request_id: str | None,
    ) -> None:
        self.status = status
        self.error_type = error_type
        self.error_code = error_code
        self.request_id = request_id
        super().__init__(self.detail)

    @property
    def detail(self) -> str:
        # Never Plaid's error_message or display_message: they can quote account details.
        parts = [f"status={self.status}", f"type={self.error_type}", f"code={self.error_code}"]
        if self.request_id:
            parts.append(f"request_id={self.request_id}")
        return " ".join(parts)


class PlaidTransportError(Exception):
    """Plaid could not be reached (network error or timeout)."""


@dataclass(frozen=True, slots=True)
class LinkToken:
    token: str
    expiration: datetime


@dataclass(frozen=True, slots=True)
class ExchangedItem:
    access_token: SecretValue
    item_id: str


class Gateway(Protocol):
    """What the adapter and the link service use; tests replace it with a fake."""

    @property
    def env(self) -> PlaidEnv: ...
    async def create_link_token(
        self, *, client_user_id: str, access_token: SecretValue | None = None
    ) -> LinkToken: ...
    async def exchange_public_token(self, public_token: SecretValue) -> ExchangedItem: ...
    async def get_item(self, access_token: SecretValue) -> Json: ...
    async def remove_item(self, access_token: SecretValue) -> None: ...
    async def get_accounts(self, access_token: SecretValue) -> Json: ...
    async def sync_transactions(self, access_token: SecretValue, cursor: str | None) -> Json: ...
    async def refresh_transactions(self, access_token: SecretValue) -> None: ...
    async def get_holdings(self, access_token: SecretValue) -> Json: ...
    async def get_investment_transactions(
        self, access_token: SecretValue, start: date, end: date, offset: int
    ) -> Json: ...
    async def get_liabilities(self, access_token: SecretValue) -> Json: ...


def decode(body: bytes) -> Json:
    """Plaid JSON with every number that has a fraction as `Decimal` (never `float`)."""
    data = json.loads(body, parse_float=Decimal)
    if not isinstance(data, dict):
        raise PlaidApiError(
            status=None, error_type="BAD_RESPONSE", error_code=None, request_id=None
        )
    return data  # pyright: ignore[reportUnknownVariableType]


def _api_error(exc: ApiError) -> PlaidApiError:
    body: object = exc.body
    return PlaidApiError(
        status=exc.status_code,
        error_type=_field(body, "error_type"),
        error_code=_field(body, "error_code"),
        request_id=_field(body, "request_id"),
    )


def _field(body: object, name: str) -> str | None:
    """A field of Plaid's error body, whether the SDK gave a model or a plain mapping."""
    value: object = body.get(name) if isinstance(body, Mapping) else getattr(body, name, None)  # pyright: ignore[reportUnknownMemberType]
    value = getattr(value, "value", value)  # an enum member
    return value if isinstance(value, str) and value else None


class _Raw(Protocol):
    @property
    def response(self) -> httpx.Response: ...


# The SDK answers /investments/transactions/get with a pager built from its float-typed models
# and no raw response. A response hook on our own httpx client keeps the body for the call in
# flight (a ContextVar: concurrent calls in other tasks never see each other's bodies), so the
# gateway still decodes the JSON itself with Decimal amounts.
_CAPTURED: ContextVar[list[httpx.Response] | None] = ContextVar("plaid_captured", default=None)


async def _capture(response: httpx.Response) -> None:
    box = _CAPTURED.get()
    if box is not None:
        await response.aread()
        box.append(response)


class PlaidGateway:
    """The Plaid calls DollarGuru makes, and only those."""

    def __init__(
        self,
        settings: PlaidSettings,
        *,
        http: httpx.AsyncClient | None = None,
    ) -> None:
        self._settings = settings
        self._http = http or httpx.AsyncClient(timeout=TIMEOUT, follow_redirects=False)
        self._http.event_hooks.setdefault("response", []).append(_capture)
        self._client = AsyncPlaid(
            base_url=settings.env.base_url,
            client_id=settings.client_id.reveal(),
            secret=settings.secret.reveal(),
            httpx_client=self._http,
            max_retries=0,  # retries are the sync job's (backoff per ErrorCode, M1.1 §3.4)
        )

    @property
    def env(self) -> PlaidEnv:
        return self._settings.env

    async def _call(self, call: Callable[[], Awaitable[_Raw]]) -> Json:
        try:
            raw = await call()
        except ApiError as exc:
            raise _api_error(exc) from None
        except httpx.HTTPError as exc:
            raise PlaidTransportError(type(exc).__name__) from None
        return decode(raw.response.content)

    async def _call_captured(self, call: Callable[[], Awaitable[object]]) -> Json:
        """For SDK methods that return a pager: decode the body the hook kept."""
        box: list[httpx.Response] = []
        token = _CAPTURED.set(box)
        try:
            await call()
        except ApiError as exc:
            raise _api_error(exc) from None
        except httpx.HTTPError as exc:
            raise PlaidTransportError(type(exc).__name__) from None
        finally:
            _CAPTURED.reset(token)
        if len(box) != 1:  # the pager fetches lazily; exactly one request is ours
            raise PlaidTransportError(f"expected one response, saw {len(box)}")
        return decode(box[0].content)

    # ---------------------------------------------------------------- Link and Items

    async def create_link_token(
        self, *, client_user_id: str, access_token: SecretValue | None = None
    ) -> LinkToken:
        """A new Item, or update mode for an existing one when `access_token` is given."""
        link = self._client.link.with_raw_response
        if access_token is None:
            body = await self._call(
                lambda: link.create_token(
                    client_name=CLIENT_NAME,
                    language="en",
                    country_codes=list(COUNTRY_CODES),
                    user={"client_user_id": client_user_id},
                    products=list(LINK_PRODUCTS),
                    optional_products=list(LINK_OPTIONAL_PRODUCTS),
                    transactions={"days_requested": DAYS_REQUESTED},
                )
            )
        else:
            # Update mode: no products (the Item keeps its own), same Item and access token.
            body = await self._call(
                lambda: link.create_token(
                    client_name=CLIENT_NAME,
                    language="en",
                    country_codes=list(COUNTRY_CODES),
                    user={"client_user_id": client_user_id},
                    access_token=access_token.reveal(),
                )
            )
        return LinkToken(
            token=str(body["link_token"]),
            expiration=datetime.fromisoformat(str(body["expiration"])),
        )

    async def exchange_public_token(self, public_token: SecretValue) -> ExchangedItem:
        item = self._client.item.with_raw_response
        body = await self._call(
            lambda: item.exchange_public_token(public_token=public_token.reveal())
        )
        return ExchangedItem(SecretValue(str(body["access_token"])), str(body["item_id"]))

    async def get_item(self, access_token: SecretValue) -> Json:
        item = self._client.item.with_raw_response
        return await self._call(lambda: item.get(access_token=access_token.reveal()))

    async def remove_item(self, access_token: SecretValue) -> None:
        item = self._client.item.with_raw_response
        await self._call(lambda: item.remove(access_token=access_token.reveal()))

    # ---------------------------------------------------------------- data

    async def get_accounts(self, access_token: SecretValue) -> Json:
        """Every account of the Item with its cached balance (free; does not ask the bank)."""
        accounts = self._client.accounts.with_raw_response
        return await self._call(lambda: accounts.get(access_token=access_token.reveal()))

    async def sync_transactions(self, access_token: SecretValue, cursor: str | None) -> Json:
        txns = self._client.transactions.with_raw_response
        # Rules read the bank's own wording, which Plaid leaves out by default (M1.8 §3.2).
        options: TransactionsSyncRequestOptionsParams = {"include_original_description": True}
        if cursor is None:
            return await self._call(
                lambda: txns.sync(
                    access_token=access_token.reveal(), count=SYNC_PAGE, options=options
                )
            )
        return await self._call(
            lambda: txns.sync(
                access_token=access_token.reveal(), cursor=cursor, count=SYNC_PAGE, options=options
            )
        )

    async def refresh_transactions(self, access_token: SecretValue) -> None:
        txns = self._client.transactions.with_raw_response
        await self._call(lambda: txns.refresh(access_token=access_token.reveal()))

    async def get_holdings(self, access_token: SecretValue) -> Json:
        inv = self._client.investments.with_raw_response
        return await self._call(
            lambda: inv.get_holdings(
                access_token=access_token.reveal(), request_options={"timeout": SLOW_TIMEOUT_S}
            )
        )

    async def get_investment_transactions(
        self, access_token: SecretValue, start: date, end: date, offset: int
    ) -> Json:
        inv = self._client.investments
        return await self._call_captured(
            lambda: inv.get_transactions(
                access_token=access_token.reveal(),
                start_date=start,
                end_date=end,
                options={"count": INVESTMENT_PAGE, "offset": offset},
                request_options={"timeout": SLOW_TIMEOUT_S},
            )
        )

    async def get_liabilities(self, access_token: SecretValue) -> Json:
        liab = self._client.liabilities.with_raw_response
        return await self._call(
            lambda: liab.get(
                access_token=access_token.reveal(), request_options={"timeout": SLOW_TIMEOUT_S}
            )
        )

    # ---------------------------------------------------------------- institutions (refdata)

    async def search_institutions(self, query: str) -> Sequence[Json]:
        inst = self._client.institutions.with_raw_response
        body = await self._call(
            lambda: inst.search(
                query=query,
                country_codes=list(COUNTRY_CODES),
                options={"include_optional_metadata": False},
            )
        )
        return [i for i in body.get("institutions", []) if isinstance(i, dict)]

    # ---------------------------------------------------------------- Sandbox only

    async def sandbox_public_token(self, institution_id: str) -> SecretValue:
        """Plaid Sandbox's shortcut past Link (`cli plaid smoke`). Refused in production."""
        if self._settings.env is not PlaidEnv.SANDBOX:
            raise PermissionError("Sandbox endpoints are refused outside DG_PLAID_ENV=sandbox")
        sandbox = self._client.sandbox.with_raw_response
        body = await self._call(
            lambda: sandbox.create_public_token(
                institution_id=institution_id,
                initial_products=list(LINK_PRODUCTS),
                options={"transactions": {"days_requested": DAYS_REQUESTED}},
            )
        )
        return SecretValue(str(body["public_token"]))

    async def aclose(self) -> None:
        await self._http.aclose()
