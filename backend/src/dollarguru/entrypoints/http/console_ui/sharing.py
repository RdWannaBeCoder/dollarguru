"""Console pages for who sees and owns each account (docs/specs/M1.12.md §3.1, §8).

They call the same service as /v1. Anyone may decide about the accounts they own; an account
whose owners can't sign in is assigned by members with `sharing.edit`.
"""

from __future__ import annotations

from decimal import Decimal, InvalidOperation
from typing import Any
from uuid import UUID

from fastapi import APIRouter, HTTPException, Request, status
from fastapi.responses import HTMLResponse, Response
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.datastructures import FormData

from dollarguru.contexts.ledger.application import sharing
from dollarguru.contexts.ledger.application.accounts import InvalidInputError
from dollarguru.contexts.ledger.infrastructure.sharing_store import SqlSharingStore
from dollarguru.entrypoints.http.console_ui.ledger import LedgerDesk, _act, _base, _session
from dollarguru.entrypoints.http.console_ui.security import User, render
from dollarguru.entrypoints.http.sharing import manages, sharing_desk

router = APIRouter(prefix="/console", include_in_schema=False)

LEVELS = (
    ("shared", "Shared", "Everyone sees the account and its transactions"),
    ("balance_only", "Balance only", "Others see the name, bank and balance, and how the balance "
     "moves from day to day. No transactions"),
    ("private", "Private", "Others don't see that it exists"),
)  # fmt: skip
NAMES = {value: name for value, name, _ in LEVELS}
_PEOPLE = text(
    "SELECT id, display_name, user_id IS NOT NULL AND left_at IS NULL AS signs_in FROM person "
    "WHERE household_id = app_household() ORDER BY user_id IS NULL, display_name, id"
)


async def _options(session: AsyncSession) -> dict[str, Any]:
    people = (await session.execute(_PEOPLE)).all()
    return {
        "levels": LEVELS,
        "level_names": NAMES,
        "people": people,
        "person_names": {p.id: p.display_name for p in people},
        "account_names": await SqlSharingStore(session).account_names(),
    }


def percent(bps: int) -> str:
    return f"{(Decimal(bps) / 100).normalize():f}"


@router.get("/sharing")
async def sharing_page(request: Request, user: User) -> HTMLResponse:
    if user.principal.household_id is None:
        return render("no_household.html", **_base(user, "sharing"))
    async with _session(request, user) as session:
        store = SqlSharingStore(session)
        found, new_level = await store.sharing(), await store.new_account_level()
        options = await _options(session)
    return render(
        "sharing.html", accounts=found, new_level=new_level, percent=percent,
        manages=manages(user.principal.role), **options, **_base(user, "sharing"),
    )  # fmt: skip


@router.get("/accounts/{account_id}/sharing")
async def account_sharing_page(request: Request, user: User, account_id: UUID) -> HTMLResponse:
    if user.principal.household_id is None:
        return render("no_household.html", **_base(user, "sharing"))
    async with _session(request, user) as session:
        found = await SqlSharingStore(session).sharing(account_id)
        options = await _options(session)
    if not found:
        raise HTTPException(
            status.HTTP_404_NOT_FOUND, {"code": "not_found", "message": "no such account"}
        )
    [account] = found
    return render(
        "account_sharing.html",
        a=account,
        shares={o.person_id: percent(o.share_bps) for o in account.owners},
        can_edit_owners=account.owners_editable(manages=manages(user.principal.role)),
        **options,
        **_base(user, "sharing"),
    )


@router.post("/accounts/{account_id}/sharing")
async def set_sharing(request: Request, user: User, account_id: UUID) -> Response:
    async def work(desk: LedgerDesk, form: FormData) -> None:
        await sharing.set_level(sharing_desk(desk), account_id, str(form.get("visibility") or ""))

    back = f"/console/accounts/{account_id}/sharing"
    return await _act(request, user, work, back, own_accounts=True)


def _shares(form: FormData) -> list[tuple[UUID, int]]:
    """Percentages with up to two decimals; an empty field is not an owner."""
    out: list[tuple[UUID, int]] = []
    for name, value in form.multi_items():
        typed = str(value).strip().removesuffix("%").strip()
        if not name.startswith("share_") or not typed:
            continue
        try:
            bps = Decimal(typed) * 100
            person = UUID(name.removeprefix("share_"))
        except InvalidOperation, ValueError:
            raise InvalidInputError("a share is a percentage, such as 50") from None
        if not bps.is_finite() or bps != bps.to_integral_value() or bps < 0:
            raise InvalidInputError("a share is a percentage with at most two decimals")
        if bps:
            out.append((person, int(bps)))
    return out


@router.post("/accounts/{account_id}/owners")
async def set_owners(request: Request, user: User, account_id: UUID) -> Response:
    async def work(desk: LedgerDesk, form: FormData) -> None:
        await sharing.set_owners(
            sharing_desk(desk), account_id, _shares(form), manages=manages(user.principal.role)
        )

    # Someone who gave up a shared account still sees it.
    back = f"/console/accounts/{account_id}/sharing"
    return await _act(request, user, work, back, own_accounts=True)
