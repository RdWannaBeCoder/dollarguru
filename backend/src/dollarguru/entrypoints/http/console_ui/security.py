"""Console rendering and guards (docs/specs/M0.8.md §3.2, §3.8).

- Jinja2 with autoescape on every template; the security headers on every page.
- CSRF: on top of M0.4's SameSite=Strict cookie and `Origin` check, every console write carries
  a token derived from the session cookie (`sha256("dg-console-csrf:" + cookie)`). The cookie is
  HttpOnly, so another site can neither read it nor compute the token. No server secret needed.
- Guards: a console session; for ops pages, an active operator grant (checked per request) and
  a passkey assertion in the last 15 minutes.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Annotated, Any
from urllib.parse import quote

from fastapi import Depends, HTTPException, Request, status
from fastapi.responses import HTMLResponse
from jinja2 import Environment, FileSystemLoader, select_autoescape

from dollarguru.contexts.identity.application import passkeys
from dollarguru.contexts.identity.application.context import IdentityDeps
from dollarguru.db.engine import SessionFactory
from dollarguru.db.session import user_scope
from dollarguru.db.web import Principal, PrincipalResolver
from dollarguru.entrypoints.http.wiring import CONSOLE_COOKIE, check_origin, make_tx, to_resolved

HERE = Path(__file__).parent
STATIC = HERE / "static"
HTMX_FILE = "htmx.min.js"
# Pinned: a test checks the vendored file against these (static/README.md).
HTMX_SHA256 = "d6fdc75f204e6bdefa99b69bf1e6d4ac69b8a364f77929f45c13476b4000f717"
HTMX_SRI = "sha384-2OatzQy1H+Zd/IIrjr1TcuDGqLXeHhbooAyJY1KdQMKnr4LZ22k31GBLdYKHmVjg"
CSRF_HEADER = "X-CSRF-Token"
CSRF_FIELD = "csrf_token"
CSP = (
    "default-src 'none'; script-src 'self'; style-src 'self'; connect-src 'self'; "
    "img-src 'self'; form-action 'self' https://appleid.apple.com; frame-ancestors 'none'; "
    "base-uri 'none'"
)
SECURITY_HEADERS = {
    "Content-Security-Policy": CSP,
    "Cache-Control": "no-store",
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
    "Permissions-Policy": "camera=(), microphone=(), geolocation=(), payment=()",
    "Cross-Origin-Opener-Policy": "same-origin",
}

templates = Environment(
    loader=FileSystemLoader(HERE / "templates"),
    autoescape=select_autoescape(default=True, default_for_string=True),
    trim_blocks=True,
    lstrip_blocks=True,
)


def _dt(value: datetime | None) -> str:
    return value.astimezone(UTC).strftime("%Y-%m-%d %H:%M UTC") if value else ""


templates.filters["dt"] = _dt


def render(name: str, *, status_code: int = 200, **context: Any) -> HTMLResponse:
    context.setdefault("htmx_sri", HTMX_SRI)
    html = templates.get_template(name).render(**context)
    return HTMLResponse(html, status_code=status_code, headers=SECURITY_HEADERS)


def csrf_token_for(cookie: str) -> str:
    digest = hashlib.sha256(b"dg-console-csrf:" + cookie.encode("ascii", "replace")).digest()
    return base64.urlsafe_b64encode(digest).decode().rstrip("=")


async def check_csrf(request: Request, web_origin: str) -> None:
    """Origin check plus the session-bound token, header (htmx) or form field (plain forms)."""
    check_origin(request, web_origin)
    cookie = request.cookies.get(CONSOLE_COOKIE, "")
    sent = request.headers.get(CSRF_HEADER)
    if sent is None and request.headers.get("content-type", "").startswith(
        ("application/x-www-form-urlencoded", "multipart/form-data")
    ):
        value = (await request.form()).get(CSRF_FIELD)
        sent = value if isinstance(value, str) else None
    if not cookie or not sent or not hmac.compare_digest(sent, csrf_token_for(cookie)):
        raise HTTPException(
            status.HTTP_403_FORBIDDEN, {"code": "bad_csrf", "message": "reload the page"}
        )


class RedirectToSignIn(Exception):  # noqa: N818 - a control-flow signal, not an error
    def __init__(self, next_path: str) -> None:
        self.next_path = next_path


class RedirectToStepUp(Exception):  # noqa: N818 - a control-flow signal, not an error
    def __init__(self, next_path: str) -> None:
        self.next_path = next_path


def safe_next(value: str | None) -> str:
    """Only console paths on this origin: no open redirects."""
    if value and value.startswith("/console") and "//" not in value and "\\" not in value:
        return value
    return "/console"


def sign_in_url(next_path: str) -> str:
    return f"/console/sign-in?next={quote(safe_next(next_path))}"


def step_up_url(next_path: str) -> str:
    return f"/console/step-up?next={quote(safe_next(next_path))}"


def identity_deps(request: Request) -> IdentityDeps:
    deps: IdentityDeps | None = getattr(request.app.state, "identity", None)
    if deps is None:
        raise HTTPException(
            status.HTTP_503_SERVICE_UNAVAILABLE,
            {"code": "sign_in_unavailable", "message": "sign-in is not configured on this server"},
        )
    return deps


@dataclass(frozen=True, slots=True)
class ConsoleUser:
    principal: Principal
    deps: IdentityDeps
    csrf: str
    is_operator: bool


async def _principal(request: Request) -> Principal | None:
    resolver: PrincipalResolver | None = getattr(request.app.state, "principal_resolver", None)
    principal = await resolver(request) if resolver is not None else None
    if principal is None or principal.kind != "console":
        return None
    return principal


async def console_user(request: Request) -> ConsoleUser:
    """A signed-in console user; pages redirect to sign-in instead of answering 401."""
    deps = identity_deps(request)
    principal = await _principal(request)
    if principal is None:
        raise RedirectToSignIn(request.url.path)
    if request.method not in {"GET", "HEAD"}:
        await check_csrf(request, deps.config.web_origin)
    factory: SessionFactory = request.app.state.session_factory
    async with user_scope(factory, principal.user_id) as session:
        is_operator = await make_tx(session).repo.is_operator(principal.user_id)
    return ConsoleUser(
        principal=principal,
        deps=deps,
        csrf=csrf_token_for(request.cookies.get(CONSOLE_COOKIE, "")),
        is_operator=is_operator,
    )


async def operator_user(
    request: Request, user: Annotated[ConsoleUser, Depends(console_user)]
) -> ConsoleUser:
    """Ops pages: an operator who confirmed with a passkey in the last 15 minutes."""
    if not user.is_operator:
        raise HTTPException(
            status.HTTP_403_FORBIDDEN,
            {"code": "operator_only", "message": "this page is for operators"},
        )
    resolved = to_resolved(user.principal, user.deps.clock.now())
    if not passkeys.ops_step_up_fresh(user.deps, resolved):
        if request.method in {"GET", "HEAD"}:
            raise RedirectToStepUp(str(request.url.path))
        raise HTTPException(
            status.HTTP_403_FORBIDDEN,
            {"code": "step_up_required", "message": "confirm with your passkey again"},
        )
    return user


User = Annotated[ConsoleUser, Depends(console_user)]
Operator = Annotated[ConsoleUser, Depends(operator_user)]
