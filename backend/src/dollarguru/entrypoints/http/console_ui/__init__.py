"""The web console (M0.8): server-rendered Jinja2 + HTMX pages behind passkeys."""

from __future__ import annotations

from fastapi import FastAPI, Request
from fastapi.responses import RedirectResponse, Response

from dollarguru.entrypoints.http.console_ui import (
    budgets,
    connectivity,
    imports,
    ledger,
    members,
    ops,
    pages,
    sharing,
)
from dollarguru.entrypoints.http.console_ui.security import (
    RedirectToSignIn,
    RedirectToStepUp,
    sign_in_url,
    step_up_url,
)


def _redirect(request: Request, location: str) -> Response:
    # htmx follows HX-Redirect; a plain browser request follows 303.
    if request.headers.get("hx-request") == "true":
        return Response(status_code=204, headers={"HX-Redirect": location})
    return RedirectResponse(location, status_code=303)


async def _to_sign_in(request: Request, exc: Exception) -> Response:
    if not isinstance(exc, RedirectToSignIn):
        raise TypeError(type(exc).__name__)
    return _redirect(request, sign_in_url(exc.next_path))


async def _to_step_up(request: Request, exc: Exception) -> Response:
    if not isinstance(exc, RedirectToStepUp):
        raise TypeError(type(exc).__name__)
    return _redirect(request, step_up_url(exc.next_path))


def install(app: FastAPI) -> None:
    app.add_exception_handler(RedirectToSignIn, _to_sign_in)
    app.add_exception_handler(RedirectToStepUp, _to_step_up)
    app.include_router(pages.router)
    app.include_router(ops.router)
    app.include_router(connectivity.router)
    app.include_router(imports.router)
    app.include_router(ledger.router)
    app.include_router(budgets.router)
    app.include_router(sharing.router)
    app.include_router(members.router)
