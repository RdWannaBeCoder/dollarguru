"""One problem shape for every error: `{"code": ..., "message": ...}`.

Authentication failures always say the same thing to the client, so a response never reveals
whether a user, device or token exists; the specific reason goes to the log (already redacted).
"""

from __future__ import annotations

import logging
from typing import cast

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse

from dollarguru.contexts.identity.domain.errors import AuthenticationError, IdentityError

log = logging.getLogger("dollarguru.auth")


def _problem(
    status_code: int, code: str, message: str, headers: dict[str, str] | None = None
) -> JSONResponse:
    return JSONResponse(
        {"code": code, "message": message}, status_code=status_code, headers=headers
    )


async def identity_error(_: Request, exc: Exception) -> JSONResponse:
    if not isinstance(exc, IdentityError):  # registered for IdentityError only
        raise exc
    if isinstance(exc, AuthenticationError):
        log.info("authentication refused: %s (%s)", exc.code, exc)
        message = (
            "sign in again"
            if exc.code in {"token_expired", "refresh_reused"}
            else ("authentication failed")
        )
        return _problem(exc.status, exc.code, message, {"WWW-Authenticate": "Bearer"})
    return _problem(exc.status, exc.code, str(exc))


async def http_error(_: Request, exc: Exception) -> JSONResponse:
    if not isinstance(exc, HTTPException):  # registered for HTTPException only
        raise exc
    detail: object = exc.detail
    if isinstance(detail, dict) and "code" in detail:
        fields = cast("dict[str, object]", detail)
        code = str(fields["code"])
        message = str(fields.get("message", code))
    else:
        code, message = "http_error", str(detail)
    return _problem(exc.status_code, code, message, dict(exc.headers or {}))


def install(app: FastAPI) -> None:
    app.add_exception_handler(IdentityError, identity_error)
    app.add_exception_handler(HTTPException, http_error)
