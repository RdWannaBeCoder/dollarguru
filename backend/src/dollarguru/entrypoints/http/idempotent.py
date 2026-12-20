"""`Idempotency-Key` handling shared by the write routers (M0.4 §4; ADR-015)."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from datetime import datetime
from typing import Annotated

from fastapi import Header, HTTPException, Request, status
from fastapi.responses import JSONResponse
from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession

from dollarguru.db.idempotency import (
    IdempotencyKeyInvalidError,
    IdempotencyKeyMismatchError,
    request_hash,
    run_once,
)
from dollarguru.db.web import Principal

IdempotencyKey = Annotated[
    str | None,
    Header(
        alias="Idempotency-Key",
        description="Retry-safe key (8-200 chars); a retry returns the first response",
    ),
]


async def respond_once(
    session: AsyncSession,
    request: Request,
    principal: Principal,
    key: str | None,
    body: BaseModel | None,
    status_code: int,
    handler: Callable[[], Awaitable[BaseModel]],
    now: datetime,
) -> JSONResponse:
    """Run `handler` once per key inside `session`'s transaction; a retry replays its answer."""

    async def run() -> object:
        return (await handler()).model_dump(mode="json")

    try:
        replay = await run_once(
            session,
            user_id=principal.user_id,
            key=key,
            fingerprint=request_hash(
                request.method, request.url.path, body.model_dump(mode="json") if body else None
            ),
            now=now,
            status_code=status_code,
            handler=run,
        )
    except (IdempotencyKeyInvalidError, IdempotencyKeyMismatchError) as exc:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_CONTENT,
            {"code": "idempotency_key_invalid", "message": str(exc)},
        ) from None
    return JSONResponse(replay.body, status_code=replay.status_code)
