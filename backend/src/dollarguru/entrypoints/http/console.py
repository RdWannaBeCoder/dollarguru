"""The web console's sign-in: Sign in with Apple on the web, then passkeys
(docs/specs/M0.4.md §3.3). M0.8 styles these pages; M0.4 makes the flows work end to end."""

from __future__ import annotations

import json
import secrets
from datetime import datetime
from pathlib import Path
from typing import Annotated
from urllib.parse import urlencode
from uuid import UUID

from fastapi import APIRouter, Depends, Form, HTTPException, Request, Response, status
from fastapi.responses import HTMLResponse, RedirectResponse

from dollarguru.contexts.identity.application import passkeys, sessions, sign_in
from dollarguru.contexts.identity.application.sessions import ConsoleToken
from dollarguru.contexts.identity.domain.apple import nonce_for
from dollarguru.db.web import Principal, current_principal
from dollarguru.entrypoints.http.auth import AUTH_ERRORS
from dollarguru.entrypoints.http.deps import LIMIT_SIGN_IN, Identity, UserTx, limit
from dollarguru.entrypoints.http.schemas import ConsoleSession, CredentialIn, PasskeyOut, Problem
from dollarguru.entrypoints.http.wiring import (
    CONSOLE_COOKIE,
    SIWA_STATE_COOKIE,
    check_origin,
    to_resolved,
)

APPLE_AUTHORIZE = "https://appleid.apple.com/auth/authorize"
STATE_TTL_SECONDS = 600
PAGES = Path(__file__).parent / "console_pages"
CSP = (
    "default-src 'none'; script-src 'self'; style-src 'self'; connect-src 'self'; "
    "img-src 'self'; form-action 'self' https://appleid.apple.com; frame-ancestors 'none'; "
    "base-uri 'none'"
)

router = APIRouter(tags=["console"])
api = APIRouter(prefix="/v1/console", tags=["console"])
CurrentPrincipal = Annotated[Principal, Depends(current_principal)]


def _set_console_cookie(response: Response, token: ConsoleToken, now: datetime) -> None:
    response.set_cookie(
        CONSOLE_COOKIE,
        token.token,
        max_age=int((token.expires_at - now).total_seconds()),
        secure=True,
        httponly=True,
        samesite="strict",
        path="/",
    )


def _require_console(principal: Principal) -> None:
    if principal.kind != "console":
        raise HTTPException(
            status.HTTP_403_FORBIDDEN,
            {"code": "console_only", "message": "this route is for the web console"},
        )


def _page(name: str) -> HTMLResponse:
    response = HTMLResponse((PAGES / name).read_text(encoding="utf-8"))
    response.headers["Content-Security-Policy"] = CSP
    response.headers["Cache-Control"] = "no-store"
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["Referrer-Policy"] = "no-referrer"
    return response


# ───────────── pages (not part of the API contract)


@router.get("/console", include_in_schema=False)
async def console_home() -> HTMLResponse:
    return _page("index.html")


@router.get("/console/passkeys", include_in_schema=False)
async def console_passkeys_page() -> HTMLResponse:
    return _page("passkeys.html")


@router.get("/console/console.js", include_in_schema=False)
async def console_js() -> Response:
    return Response(
        (PAGES / "console.js").read_text(encoding="utf-8"),
        media_type="text/javascript",
        headers={"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"},
    )


# ───────────── Sign in with Apple on the web


@api.get("/apple/start", operation_id="consoleAppleStart", responses={302: {}, **AUTH_ERRORS})
async def apple_start(request: Request, deps: Identity) -> RedirectResponse:
    """Redirect to Apple. The `state` is bound to this browser by a short-lived cookie."""
    limit(request, deps, "console_sign_in", LIMIT_SIGN_IN)
    services_id = deps.config.apple_web_services_id
    if not services_id:
        raise HTTPException(
            status.HTTP_503_SERVICE_UNAVAILABLE,
            {"code": "web_sign_in_unavailable", "message": "web sign-in is not configured"},
        )
    state = secrets.token_urlsafe(32)
    issued = await sign_in.issue_challenge(deps, "apple_web_sign_in", binding=state.encode())
    query = urlencode(
        {
            "client_id": services_id,
            "redirect_uri": f"{deps.config.web_origin}/v1/console/apple/callback",
            "response_type": "code id_token",
            "response_mode": "form_post",
            "scope": "name email",
            "state": state,
            "nonce": nonce_for(issued.challenge),
        }
    )
    response = RedirectResponse(f"{APPLE_AUTHORIZE}?{query}", status_code=status.HTTP_302_FOUND)
    # SameSite=None: Apple posts the result back cross-site; the state value itself is the guard.
    response.set_cookie(
        SIWA_STATE_COOKIE, state, max_age=STATE_TTL_SECONDS, secure=True, httponly=True,
        samesite="none", path="/",
    )  # fmt: skip
    return response


@api.post(
    "/apple/callback",
    operation_id="consoleAppleCallback",
    include_in_schema=False,  # Apple's form post, not part of the client contract
)
async def apple_callback(
    request: Request,
    deps: Identity,
    id_token: Annotated[str, Form(max_length=8192)],
    state: Annotated[str, Form(max_length=200)],
    user: Annotated[str | None, Form(max_length=2000)] = None,
) -> RedirectResponse:
    limit(request, deps, "console_sign_in", LIMIT_SIGN_IN)
    given, family = _apple_user_name(user)
    token = await sign_in.sign_in_web(
        deps,
        identity_token=id_token,
        state=state,
        state_cookie=request.cookies.get(SIWA_STATE_COOKIE),
        given_name=given,
        family_name=family,
    )
    response = RedirectResponse("/console", status_code=status.HTTP_303_SEE_OTHER)
    _set_console_cookie(response, token, deps.clock.now())
    response.delete_cookie(SIWA_STATE_COOKIE, path="/", secure=True, httponly=True, samesite="none")
    return response


def _apple_user_name(raw: str | None) -> tuple[str | None, str | None]:
    """Apple posts `user={"name":{"firstName":..,"lastName":..}}` on the first sign-in only."""
    if not raw:
        return None, None
    try:
        name = json.loads(raw).get("name") or {}
    except ValueError, AttributeError:
        return None, None
    first, last = name.get("firstName"), name.get("lastName")
    return (
        first[:100] if isinstance(first, str) else None,
        last[:100] if isinstance(last, str) else None,
    )


# ───────────── passkey login


def _origin(request: Request, deps: Identity) -> None:
    check_origin(request, deps.config.web_origin)


@api.post("/auth/options", operation_id="consolePasskeyLoginOptions", responses=AUTH_ERRORS)
async def login_options(request: Request, deps: Identity) -> dict[str, object]:
    """WebAuthn request options for a discoverable-credential (username-less) login."""
    _origin(request, deps)
    limit(request, deps, "console_sign_in", LIMIT_SIGN_IN * 3)
    return await passkeys.login_options(deps)


@api.post("/auth/verify", operation_id="consolePasskeyLogin", responses=AUTH_ERRORS)
async def login_verify(
    body: CredentialIn, request: Request, response: Response, deps: Identity
) -> ConsoleSession:
    """Check the passkey assertion and start a console session (cookie)."""
    _origin(request, deps)
    limit(request, deps, "console_sign_in", LIMIT_SIGN_IN)
    token = await passkeys.login(deps, body.credential)
    _set_console_cookie(response, token, deps.clock.now())
    return ConsoleSession(expires_at=token.expires_at)


@api.post(
    "/sign-out",
    operation_id="consoleSignOut",
    status_code=status.HTTP_204_NO_CONTENT,
    responses=AUTH_ERRORS,
)
async def console_sign_out(principal: CurrentPrincipal, deps: Identity) -> Response:
    _require_console(principal)
    await sessions.sign_out(
        deps, user_id=principal.user_id, session=to_resolved(principal, deps.clock.now())
    )
    response = Response(status_code=status.HTTP_204_NO_CONTENT)
    response.delete_cookie(CONSOLE_COOKIE, path="/", secure=True, httponly=True, samesite="strict")
    return response


# ───────────── passkey management (console session; adding one needs a fresh sign-in)


@api.post(
    "/passkeys/options",
    operation_id="consolePasskeyRegistrationOptions",
    responses={**AUTH_ERRORS, 403: {"model": Problem}},
)
async def enrol_options(
    principal: CurrentPrincipal, tx: UserTx, deps: Identity
) -> dict[str, object]:
    """WebAuthn creation options. Only within 5 minutes of signing in to the console."""
    _require_console(principal)
    return await passkeys.enrol_options(deps, tx, to_resolved(principal, deps.clock.now()))


@api.post(
    "/passkeys/verify",
    operation_id="consolePasskeyRegister",
    status_code=status.HTTP_201_CREATED,
    responses={**AUTH_ERRORS, 403: {"model": Problem}},
)
async def enrol(
    body: CredentialIn, principal: CurrentPrincipal, tx: UserTx, deps: Identity
) -> PasskeyOut:
    """Store a new passkey after checking the attestation response."""
    _require_console(principal)
    created = await passkeys.enrol(
        deps, tx, to_resolved(principal, deps.clock.now()), body.credential, body.name or "Passkey"
    )
    return PasskeyOut.of(created)


@api.get("/passkeys", operation_id="consoleListPasskeys", responses=AUTH_ERRORS)
async def list_passkeys(principal: CurrentPrincipal, tx: UserTx) -> list[PasskeyOut]:
    _require_console(principal)
    return [PasskeyOut.of(p) for p in await passkeys.list_passkeys(tx)]


@api.delete(
    "/passkeys/{passkey_id}",
    operation_id="consoleRemovePasskey",
    status_code=status.HTTP_204_NO_CONTENT,
    responses={**AUTH_ERRORS, 404: {"model": Problem}},
)
async def remove_passkey(
    passkey_id: UUID, principal: CurrentPrincipal, tx: UserTx, deps: Identity
) -> Response:
    _require_console(principal)
    await passkeys.remove_passkey(deps, tx, user_id=principal.user_id, passkey_id=passkey_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)
