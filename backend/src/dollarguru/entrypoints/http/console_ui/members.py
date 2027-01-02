"""Console pages for members, joining, switching households and activity
(docs/specs/M1.12.md §4, §8).

They call the same services as /v1. Changing who belongs to the household needs a sign-in or a
passkey check in the last few minutes: until then the page shows no forms, and a form sent
anyway leads to the check. The code of a new invitation is only in the answer to the form.
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from typing import Annotated, Any
from uuid import UUID

from fastapi import APIRouter, Query, Request
from fastapi.responses import HTMLResponse, Response
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.datastructures import FormData

from dollarguru.contexts.identity.application import households, sessions
from dollarguru.contexts.identity.application import members as svc
from dollarguru.contexts.identity.application.context import Tx
from dollarguru.contexts.identity.application.households import Actor
from dollarguru.contexts.identity.domain.errors import (
    IdentityError,
    InvalidInputError,
    StepUpRequiredError,
)
from dollarguru.contexts.identity.domain.household import Relationship, clean_name
from dollarguru.contexts.identity.domain.roles import Permission, Role, allows, require
from dollarguru.contexts.ledger.infrastructure.sharing_store import SqlSharingStore
from dollarguru.contexts.platform.infrastructure.ops_read import SqlAuditReader
from dollarguru.db.session import user_scope
from dollarguru.entrypoints.http import activity
from dollarguru.entrypoints.http.console_ui.ledger import _base, _refused, _see, _session
from dollarguru.entrypoints.http.console_ui.security import (
    ConsoleUser,
    RedirectToStepUp,
    User,
    render,
)
from dollarguru.entrypoints.http.console_ui.sharing import NAMES as LEVEL_NAMES
from dollarguru.entrypoints.http.deps import limit
from dollarguru.entrypoints.http.members import JOIN_PER_ADDRESS, check_recent
from dollarguru.entrypoints.http.wiring import make_tx

router = APIRouter(prefix="/console", include_in_schema=False)
PAGE = "/console/members"
ROLES = (
    ("owner", "Owner", "Everything an adult does, and decides who belongs to the household"),
    ("adult", "Adult", "Adds accounts, edits transactions, rules and budgets"),
    ("viewer", "Viewer", "Only looks"),
)
STATUS = {
    "sent": ("Not used yet", ""),
    "waiting": ("Waiting for you", "warn"),
    "confirmed": ("Joined", "ok"),
    "declined": ("Declined", ""),
    "cancelled": ("Cancelled", ""),
    "expired": ("Expired", ""),
}


def _actor(user: ConsoleUser) -> Actor | None:
    p = user.principal
    if p.household_id is None:
        return None
    return Actor(p.user_id, p.household_id, Role(p.role) if p.role else None)


def _recent(user: ConsoleUser) -> bool:
    try:
        check_recent(user.deps, user.principal)
    except StepUpRequiredError:
        return False
    return True


@asynccontextmanager
async def _as_user(request: Request, user: ConsoleUser) -> AsyncIterator[AsyncSession]:
    """Outside any household: what a person may read about themselves."""
    factory = request.app.state.session_factory
    async with user_scope(factory, user.principal.user_id) as session:
        yield session


@router.get("/members")
async def members_page(request: Request, user: User) -> HTMLResponse:
    actor = _actor(user)
    if actor is None:
        return render("no_household.html", **_base(user, "members"))
    manages = actor.role is not None and allows(actor.role, Permission.MEMBERS_MANAGE)
    async with _session(request, user) as session:
        tx = make_tx(session)
        found = await svc.members(tx, actor)
        people = await households.persons(tx, actor)
        sent = await svc.invitations(user.deps, tx, actor) if manages else []
        store = SqlSharingStore(session)
        accounts = await store.sharing() if manages else []
        account_names = await store.account_names() if manages else {}
    signs_in = {m.person_id for m in found.members}
    return render(
        "members.html",
        found=found,
        me=actor.user_id,
        manages=manages,
        recent=_recent(user),
        invites=user.deps.config.invites,
        waiting=[i for i in sent if i.status.value == "waiting"],
        others=[i for i in sent if i.status.value != "waiting"],
        statuses=STATUS,
        roles=ROLES,
        role_names={value: name for value, name, _ in ROLES},
        can_invite=[p for p in people if p.id not in signs_in],
        people={p.id: p.display_name for p in people},
        accounts=accounts,
        account_names=account_names,
        level_names=LEVEL_NAMES,
        **_base(user, "members"),
    )


async def _act(
    request: Request,
    user: ConsoleUser,
    work: Callable[[Tx, Actor, FormData], Awaitable[Response | None]],
    *,
    recent: bool = False,
    sure: bool = False,
    owner: bool = True,
) -> Response:
    """One change to who belongs. `recent`: only after a recent check that it is you; `sure`:
    only with the box ticked, as it can't be undone here; `owner`: only for owners."""
    actor = _actor(user)
    if actor is None:
        return _see("/console")
    form = await request.form()
    try:
        if owner:
            require(actor.role, Permission.MEMBERS_MANAGE)
        if recent and not _recent(user):
            raise RedirectToStepUp(PAGE)
        if sure and not form.get("sure"):
            raise InvalidInputError("tick the box to say that you are sure")
        async with _session(request, user) as session:
            answer = await work(make_tx(session), actor, form)
    except IdentityError as exc:
        return _refused(user, str(exc), PAGE, exc.status)
    return answer or _see(PAGE)


def _role(form: FormData) -> Role:
    value = str(form.get("role") or "")
    if value not in {name for name, _, _ in ROLES}:
        raise InvalidInputError("a role is owner, adult or viewer")
    return Role(value)


def _invited(form: FormData) -> svc.InviteRequest:
    """Someone already listed, or a name and a relationship."""
    who = str(form.get("who") or "")
    if who != "new":
        try:
            return svc.InviteRequest(_role(form), UUID(who), None, None)
        except ValueError:
            raise InvalidInputError("choose who you invite") from None
    name, relationship = str(form.get("display_name") or "").strip(), form.get("relationship")
    if relationship not in {"partner", "child", "other"}:
        raise InvalidInputError("relationship is partner, child or other")
    return svc.InviteRequest(
        _role(form), None, clean_name(name, "name"), Relationship(str(relationship))
    )


@router.post("/members/invite")
async def invite(request: Request, user: User) -> Response:
    async def work(tx: Tx, actor: Actor, form: FormData) -> Response:
        made, code = await svc.invite(user.deps, tx, actor, _invited(form))
        return render("invited.html", i=made.row, code=code, **_base(user, "members"))

    return await _act(request, user, work, recent=True)


@router.post("/members/invitations/{invitation_id}/cancel")
async def cancel(request: Request, user: User, invitation_id: UUID) -> Response:
    async def work(tx: Tx, actor: Actor, form: FormData) -> None:
        await svc.cancel(user.deps, tx, actor, invitation_id)

    return await _act(request, user, work)


@router.post("/members/invitations/{invitation_id}/confirm")
async def confirm(request: Request, user: User, invitation_id: UUID) -> Response:
    async def work(tx: Tx, actor: Actor, form: FormData) -> None:
        number = str(form.get("match_number") or "")
        await svc.confirm(user.deps, tx, actor, invitation_id, match_number=number)

    return await _act(request, user, work, recent=True)


@router.post("/members/invitations/{invitation_id}/decline")
async def decline(request: Request, user: User, invitation_id: UUID) -> Response:
    async def work(tx: Tx, actor: Actor, form: FormData) -> None:
        await svc.decline(user.deps, tx, actor, invitation_id)

    return await _act(request, user, work)


@router.post("/members/delete-household")
async def delete_household(request: Request, user: User) -> Response:
    async def work(tx: Tx, actor: Actor, form: FormData) -> Response:
        await svc.delete_household(tx, actor)
        return _see("/console")

    return await _act(request, user, work, recent=True, sure=True)


@router.post("/members/{user_id}/role")
async def change_role(request: Request, user: User, user_id: UUID) -> Response:
    async def work(tx: Tx, actor: Actor, form: FormData) -> None:
        await svc.change_role(tx, actor, user_id, _role(form))

    return await _act(request, user, work, recent=True)


@router.post("/members/{user_id}/remove")
async def remove(request: Request, user: User, user_id: UUID) -> Response:
    """Remove someone, or leave."""
    me = user_id == user.principal.user_id

    async def work(tx: Tx, actor: Actor, form: FormData) -> Response | None:
        await svc.remove(user.deps, tx, actor, user_id)
        return _see("/console") if me else None

    return await _act(request, user, work, recent=True, sure=True, owner=not me)


# ───────────── joining, and which household this browser works in


@router.get("/join")
async def join_page(request: Request, user: User) -> HTMLResponse:
    async with _as_user(request, user) as session:
        asked = await svc.my_requests(user.deps, make_tx(session), user.principal.user_id)
    return render(
        "join.html",
        asked=asked,
        statuses={**STATUS, "waiting": ("Waiting for them", "warn")},
        role_names={value: name for value, name, _ in ROLES},
        **_base(user, "join"),
    )


@router.post("/join")
async def join(request: Request, user: User) -> Response:
    code = str((await request.form()).get("code") or "")[:64]
    try:
        limit(request, user.deps, "join", JOIN_PER_ADDRESS)
        await svc.join(user.deps, user_id=user.principal.user_id, code=code)
    except IdentityError as exc:
        return _refused(user, str(exc), "/console/join", exc.status)
    return _see("/console/join")


@router.post("/household/select")
async def select_household(request: Request, user: User) -> Response:
    p = user.principal
    try:
        try:
            chosen = UUID(str((await request.form()).get("household_id") or ""))
        except ValueError:
            raise InvalidInputError("choose a household") from None
        if p.session_id is None:  # a signed-in console always has one
            raise InvalidInputError("sign in again")
        async with _as_user(request, user) as session:
            await sessions.select_household(
                make_tx(session), user_id=p.user_id, session_id=p.session_id, household_id=chosen
            )
    except IdentityError as exc:
        return _refused(user, str(exc), "/console", exc.status)
    return _see("/console")


# ───────────── activity


@router.get("/household/activity")
async def household_activity(
    request: Request,
    user: User,
    before: Annotated[int | None, Query(ge=1, lt=10**18)] = None,
) -> HTMLResponse:
    """What members changed. Entries about accounts this person can't see are left out."""
    if user.principal.household_id is None:
        return render("no_household.html", **_base(user, "members"))
    context: dict[str, Any] = _base(user, "members")
    async with _session(request, user) as session:
        page = await SqlAuditReader(session).activity(
            list(activity.ACTIONS), before=before, limit=activity.PAGE
        )
    return render("household_activity.html", page=page, words=activity.ACTIONS, **context)
