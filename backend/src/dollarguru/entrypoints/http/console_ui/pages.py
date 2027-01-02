"""Console pages for every signed-in user: home, sign-in, step-up, passkeys, devices, the
household forms and the household audit viewer (docs/specs/M0.8.md §3.1, §3.6, §3.7).

Household pages act in the console session's current household, as `dg_app` in that
household's scope, so RLS and the M0.4 role rules decide what is visible and allowed.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from datetime import date
from typing import Annotated, Any, Literal
from uuid import UUID

from fastapi import APIRouter, HTTPException, Query, Request, status
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from pydantic import BaseModel
from pydantic import Field as PydanticField

from dollarguru.contexts.identity.application import households as svc
from dollarguru.contexts.identity.application import passkeys, sessions
from dollarguru.contexts.identity.application.context import Tx
from dollarguru.contexts.identity.application.households import Actor
from dollarguru.contexts.identity.domain.errors import IdentityError
from dollarguru.contexts.identity.domain.household import ConsentKind, Relationship
from dollarguru.contexts.identity.domain.roles import Permission, Role, allows
from dollarguru.contexts.platform.application.audit import verify
from dollarguru.contexts.platform.application.ops import AuditFilter
from dollarguru.contexts.platform.infrastructure.audit_store import SqlAuditStore
from dollarguru.contexts.platform.infrastructure.ops_read import SqlAuditReader
from dollarguru.core.ids import HouseholdId, UserId
from dollarguru.db.engine import SessionFactory
from dollarguru.db.idempotency import (
    IdempotencyKeyInvalidError,
    IdempotencyKeyMismatchError,
    request_hash,
    run_once,
)
from dollarguru.db.session import household_scope, user_scope
from dollarguru.entrypoints.http.console_ui.forms import Field, FormSpec, FormState, parse
from dollarguru.entrypoints.http.console_ui.security import (
    STATIC,
    ConsoleUser,
    User,
    render,
    safe_next,
)
from dollarguru.entrypoints.http.wiring import CONSOLE_COOKIE, make_tx, to_resolved

router = APIRouter(prefix="/console", include_in_schema=False)

# ───────────── static files (fixed names only: no path from the request reaches the disk)

_STATIC = {
    "htmx.min.js": "text/javascript",
    "passkeys.js": "text/javascript",
    "console.css": "text/css",
}


@router.get("/static/{name}")
async def static_file(name: str) -> Response:
    media = _STATIC.get(name)
    if media is None:
        return Response(status_code=status.HTTP_404_NOT_FOUND)
    return Response(
        (STATIC / name).read_bytes(),
        media_type=media,
        headers={"Cache-Control": "no-cache", "X-Content-Type-Options": "nosniff"},
    )


# ───────────── forms


class RenameIn(BaseModel):
    name: str = PydanticField(min_length=1, max_length=200)


class PersonIn(BaseModel):
    display_name: str = PydanticField(min_length=1, max_length=200)
    birth_date: date | None = None
    relationship: Literal["partner", "child", "other"]
    is_tax_filer: bool = False


class ConsentIn(BaseModel):
    person_id: UUID | None = None
    kind: Literal["account_access", "ai_access", "ai_memory", "email_ingest", "llm_categorization"]


RENAME = FormSpec(
    "rename", "Household name", "/console/household/rename", "Save", RenameIn,
    [Field("name", "Name", required=True, max_length=200)],
)  # fmt: skip
PERSON = FormSpec(
    "person", "Add a person", "/console/persons", "Add person", PersonIn,
    [
        Field("display_name", "Name", required=True, max_length=200),
        Field("birth_date", "Birth date", kind="date", help="Optional. Used for age-based rules."),
        Field("relationship", "Relationship", kind="select", required=True,
              choices=[("partner", "Partner"), ("child", "Child"), ("other", "Other")]),
        Field("is_tax_filer", "Files a tax return", kind="checkbox"),
    ],
)  # fmt: skip
_CONSENT_KINDS = [
    ("account_access", "Account access"),
    ("ai_access", "Guru may read this data"),
    ("ai_memory", "Guru may remember facts"),
    ("email_ingest", "Read forwarded bank emails"),
    ("llm_categorization", "Claude may suggest categories (for yourself only)"),
]


def consent_spec(people: list[tuple[str, str]]) -> FormSpec:
    return FormSpec(
        "consent", "Grant a consent", "/console/consents", "Grant", ConsentIn,
        [
            Field("person_id", "For", kind="select",
                  choices=[("", "The whole household"), *people]),
            Field("kind", "Consent", kind="select", required=True, choices=_CONSENT_KINDS),
        ],
    )  # fmt: skip


def _actor(user: ConsoleUser) -> Actor | None:
    p = user.principal
    if p.household_id is None:
        return None
    return Actor(p.user_id, p.household_id, Role(p.role) if p.role else None)


def _factory(request: Request) -> SessionFactory:
    factory: SessionFactory = request.app.state.session_factory
    return factory


def _base(user: ConsoleUser, active: str) -> dict[str, Any]:
    return {"csrf": user.csrf, "is_operator": user.is_operator, "active": active}


# ───────────── sign-in, step-up, sign-out, home


@router.get("/sign-in")
async def sign_in_page(next: Annotated[str | None, Query(max_length=300)] = None) -> HTMLResponse:
    return render("sign_in.html", next=safe_next(next), active="sign-in")


@router.get("/step-up")
async def step_up_page(
    user: User,
    next: Annotated[str | None, Query(max_length=300)] = None,
) -> HTMLResponse:
    return render("step_up.html", next=safe_next(next), **_base(user, "step-up"))


@router.post("/sign-out")
async def sign_out(user: User) -> RedirectResponse:
    deps = user.deps
    await sessions.sign_out(
        deps, user_id=user.principal.user_id, session=to_resolved(user.principal, deps.clock.now())
    )
    response = RedirectResponse("/console/sign-in", status_code=status.HTTP_303_SEE_OTHER)
    response.delete_cookie(CONSOLE_COOKIE, path="/", secure=True, httponly=True, samesite="strict")
    return response


@router.get("")
async def home(request: Request, user: User) -> HTMLResponse:
    async with user_scope(_factory(request), user.principal.user_id) as session:
        me = await svc.me(
            make_tx(session),
            user_id=user.principal.user_id,
            current_household_id=user.principal.household_id,
        )
    current = next(
        (m for m in me.memberships if m.household_id == user.principal.household_id), None
    )
    return render("home.html", me=me, current=current, **_base(user, "home"))


# ───────────── passkeys and devices


@router.get("/passkeys")
async def passkeys_page(request: Request, user: User) -> HTMLResponse:
    async with user_scope(_factory(request), user.principal.user_id) as session:
        listed = await passkeys.list_passkeys(make_tx(session))
    fresh = (
        user.principal.step_up_at is not None
        and user.deps.clock.now() - user.principal.step_up_at <= user.deps.config.policy.step_up_ttl
    )
    return render("passkeys.html", passkeys=listed, can_add=fresh, **_base(user, "passkeys"))


@router.post("/passkeys/{passkey_id}/remove")
async def remove_passkey(request: Request, user: User, passkey_id: UUID) -> RedirectResponse:
    async with user_scope(_factory(request), user.principal.user_id) as session:
        await passkeys.remove_passkey(
            user.deps, make_tx(session), user_id=user.principal.user_id, passkey_id=passkey_id
        )
    return RedirectResponse("/console/passkeys", status_code=status.HTTP_303_SEE_OTHER)


@router.get("/devices")
async def devices_page(request: Request, user: User) -> HTMLResponse:
    async with user_scope(_factory(request), user.principal.user_id) as session:
        listed = await sessions.list_devices(make_tx(session))
    return render("devices.html", devices=listed, **_base(user, "devices"))


@router.post("/devices/{device_id}/revoke")
async def revoke_device(request: Request, user: User, device_id: UUID) -> RedirectResponse:
    async with user_scope(_factory(request), user.principal.user_id) as session:
        await sessions.revoke_device(
            user.deps, make_tx(session), user_id=user.principal.user_id, device_id=device_id
        )
    return RedirectResponse("/console/devices", status_code=status.HTTP_303_SEE_OTHER)


# ───────────── household settings, persons and consents


async def _household_page(
    request: Request,
    user: ConsoleUser,
    *,
    forms: dict[str, FormState] | None = None,
    status_code: int = 200,
) -> HTMLResponse:
    actor = _actor(user)
    if actor is None:
        return render("no_household.html", **_base(user, "household"))
    async with household_scope(
        _factory(request), HouseholdId(actor.household_id), user_id=UserId(actor.user_id)
    ) as session:
        tx = make_tx(session)
        household = await svc.household(tx, actor)
        people = await svc.persons(tx, actor)
        consents = await svc.consents(tx, actor)
    names = {p.id: p.display_name for p in people}
    forms = forms or {}
    can_manage = actor.role is not None and allows(actor.role, Permission.HOUSEHOLD_MANAGE)
    return render(
        "household.html",
        status_code=status_code,
        household=household,
        people=people,
        consents=consents,
        names=names,
        can_manage=can_manage,
        rename=forms.get("rename") or FormState(RENAME, {"name": household.name}),
        person=forms.get("person") or FormState(PERSON),
        consent=forms.get("consent")
        or FormState(consent_spec([(str(p.id), p.display_name) for p in people])),
        **_base(user, "household"),
    )


async def _submit(
    request: Request,
    user: ConsoleUser,
    spec: FormSpec,
    action: Callable[[Tx, Actor, BaseModel], Awaitable[None]],
) -> Response:
    """Validate, run once per idempotency key, then redirect (or re-render with errors)."""
    actor = _actor(user)
    if actor is None:
        return RedirectResponse("/console/household", status_code=status.HTTP_303_SEE_OTHER)
    form = await request.form()
    model, state = parse(spec, form)
    if model is None:
        return await _household_page(
            request, user, forms={spec.id: state}, status_code=status.HTTP_422_UNPROCESSABLE_CONTENT
        )
    try:
        async with household_scope(
            _factory(request), HouseholdId(actor.household_id), user_id=UserId(actor.user_id)
        ) as session:
            tx = make_tx(session)

            async def handler() -> object:
                await action(tx, actor, model)
                return {"ok": True}

            await run_once(
                session,
                user_id=UserId(actor.user_id),
                key=state.idempotency_key,
                fingerprint=request_hash("POST", spec.action, model.model_dump(mode="json")),
                now=user.deps.clock.now(),
                status_code=200,
                handler=handler,
            )
    except (IdentityError, IdempotencyKeyInvalidError, IdempotencyKeyMismatchError) as exc:
        failed = FormState(spec, state.values, message=str(exc))
        return await _household_page(
            request, user, forms={spec.id: failed}, status_code=status.HTTP_409_CONFLICT
        )
    return RedirectResponse("/console/household", status_code=status.HTTP_303_SEE_OTHER)


@router.get("/household")
async def household_page(request: Request, user: User) -> HTMLResponse:
    return await _household_page(request, user)


@router.post("/household/rename")
async def rename(request: Request, user: User) -> Response:
    async def act(tx: Tx, actor: Actor, model: BaseModel) -> None:
        if not isinstance(model, RenameIn):
            raise TypeError(type(model).__name__)
        await svc.rename_household(tx, actor, model.name)

    return await _submit(request, user, RENAME, act)


@router.post("/persons")
async def add_person(request: Request, user: User) -> Response:
    async def act(tx: Tx, actor: Actor, model: BaseModel) -> None:
        if not isinstance(model, PersonIn):
            raise TypeError(type(model).__name__)
        await svc.add_person(
            user.deps, tx, actor,
            display_name=model.display_name, birth_date=model.birth_date,
            relationship=Relationship(model.relationship), is_tax_filer=model.is_tax_filer,
        )  # fmt: skip

    return await _submit(request, user, PERSON, act)


@router.post("/consents")
async def grant_consent(request: Request, user: User) -> Response:
    async def act(tx: Tx, actor: Actor, model: BaseModel) -> None:
        if not isinstance(model, ConsentIn):
            raise TypeError(type(model).__name__)
        await svc.grant_consent(
            user.deps, tx, actor, person_id=model.person_id, kind=ConsentKind(model.kind)
        )

    return await _submit(request, user, consent_spec([]), act)


@router.post("/consents/{consent_id}/revoke")
async def revoke_consent(request: Request, user: User, consent_id: UUID) -> Response:
    actor = _actor(user)
    if actor is not None:
        try:
            async with household_scope(
                _factory(request), HouseholdId(actor.household_id), user_id=UserId(actor.user_id)
            ) as session:
                await svc.revoke_consent(user.deps, make_tx(session), actor, consent_id)
        except IdentityError as exc:
            failed = FormState(consent_spec([]), message=str(exc))
            return await _household_page(
                request, user, forms={"consent": failed}, status_code=status.HTTP_409_CONFLICT
            )
    return RedirectResponse("/console/household", status_code=status.HTTP_303_SEE_OTHER)


# ───────────── household audit (owners only)


def _audit_filter(
    action: str | None, actor: str | None, target_kind: str | None, before: int | None
) -> AuditFilter:
    return AuditFilter(
        action=action or None,
        actor=actor or None,
        target_kind=target_kind or None,
        before_id=before,
    )


def _require_audit(user: ConsoleUser) -> Actor:
    actor = _actor(user)
    if actor is None or actor.role is None or not allows(actor.role, Permission.AUDIT_READ):
        raise HTTPException(
            status.HTTP_403_FORBIDDEN,
            {"code": "forbidden", "message": "only household owners can read the audit log"},
        )
    return actor


@router.get("/audit")
async def household_audit(
    request: Request,
    user: User,
    action: Annotated[str | None, Query(max_length=100)] = None,
    actor: Annotated[str | None, Query(max_length=100)] = None,
    target_kind: Annotated[str | None, Query(max_length=100)] = None,
    before: Annotated[int | None, Query(ge=1)] = None,
) -> HTMLResponse:
    who = _require_audit(user)
    flt = _audit_filter(action, actor, target_kind, before)
    async with household_scope(
        _factory(request), HouseholdId(who.household_id), user_id=UserId(who.user_id)
    ) as session:
        page = await SqlAuditReader(session).household_page(flt)
    return render(
        "audit.html", page=page, flt=flt, scope="household", verify_url="/console/audit/verify",
        base_url="/console/audit", **_base(user, "audit"),
    )  # fmt: skip


@router.post("/audit/verify")
async def household_audit_verify(request: Request, user: User) -> HTMLResponse:
    who = _require_audit(user)
    async with household_scope(
        _factory(request), HouseholdId(who.household_id), user_id=UserId(who.user_id)
    ) as session:
        check = await verify(SqlAuditStore(session))
    return render("fragments/chain.html", check=check, checked_at=user.deps.clock.now())
