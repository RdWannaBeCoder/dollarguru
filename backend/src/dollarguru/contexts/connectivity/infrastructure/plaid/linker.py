"""Plaid's side of a link session (docs/specs/M1.3.md §3.3): link tokens, exchange, removal."""

from __future__ import annotations

from dollarguru.contexts.connectivity.application.link_ports import (
    IssuedToken,
    NewItem,
    ProviderLinkError,
)
from dollarguru.contexts.connectivity.domain import plaid as wire
from dollarguru.contexts.connectivity.infrastructure.plaid.gateway import (
    Gateway,
    PlaidApiError,
    PlaidTransportError,
)
from dollarguru.core.secrets import SecretValue

# Removing an Item that Plaid no longer has is a success for a disconnect.
ALREADY_GONE = frozenset({"ITEM_NOT_FOUND", "INVALID_ACCESS_TOKEN", "ITEM_CONCURRENTLY_DELETED"})


def _error(exc: PlaidApiError | PlaidTransportError) -> ProviderLinkError:
    if isinstance(exc, PlaidTransportError):
        return ProviderLinkError("provider_unreachable")
    code = exc.error_code or exc.error_type or "provider_error"
    if code in ALREADY_GONE:
        return ProviderLinkError("gone")
    return ProviderLinkError(code, item_limit=wire.is_item_limit(exc.error_code, exc.error_type))


class PlaidLinker:
    adapter = "plaid"

    def __init__(self, gateway: Gateway) -> None:
        self._gateway = gateway

    @property
    def environment(self) -> str:
        return self._gateway.env.value

    async def link_token(
        self, client_user_id: str, access_token: SecretValue | None
    ) -> IssuedToken:
        try:
            token = await self._gateway.create_link_token(
                client_user_id=client_user_id, access_token=access_token
            )
        except (PlaidApiError, PlaidTransportError) as exc:
            raise _error(exc) from None
        return IssuedToken(token.token, token.expiration)

    async def exchange(self, public_token: SecretValue) -> NewItem:
        try:
            item = await self._gateway.exchange_public_token(public_token)
        except (PlaidApiError, PlaidTransportError) as exc:
            raise _error(exc) from None
        return NewItem(item.access_token, item.item_id)

    async def remove(self, access_token: SecretValue) -> None:
        try:
            await self._gateway.remove_item(access_token)
        except (PlaidApiError, PlaidTransportError) as exc:
            raise _error(exc) from None
