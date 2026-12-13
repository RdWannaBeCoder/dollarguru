"""The api process: FastAPI app factory (M0.3: health endpoints and the household session).

Run with any ASGI server, e.g. `uvicorn --factory dollarguru.entrypoints.api:create_app`.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Annotated

from fastapi import Depends, FastAPI, HTTPException, status
from pydantic import BaseModel
from sqlalchemy import text

from dollarguru.db.engine import SessionFactory, make_engine, make_session_factory
from dollarguru.db.schema import HEAD_REVISION
from dollarguru.db.session import system_scope
from dollarguru.db.settings import DatabaseSettings
from dollarguru.db.web import session_factory

API_VERSION = "0.1.0"


class Health(BaseModel):
    status: str


class Readiness(BaseModel):
    status: str
    schema_revision: str


def create_app(settings: DatabaseSettings | None = None) -> FastAPI:
    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        db = settings or DatabaseSettings.from_env()
        engine = make_engine(db.app_url)
        app.state.session_factory = make_session_factory(engine)
        try:
            yield
        finally:
            await engine.dispose()

    app = FastAPI(
        title="DollarGuru API",
        version=API_VERSION,
        description="Personal finance intelligence for Canadian households. Read-only: "
        "DollarGuru never moves money.",
        lifespan=lifespan,
    )

    @app.get("/healthz", tags=["ops"], operation_id="healthz")
    async def healthz() -> Health:
        """The process is up."""
        return Health(status="ok")

    @app.get(
        "/readyz",
        tags=["ops"],
        operation_id="readyz",
        responses={503: {"description": "Database unreachable or schema not at head"}},
    )
    async def readyz(factory: Annotated[SessionFactory, Depends(session_factory)]) -> Readiness:
        """The database is reachable and migrated to the revision this build expects."""
        try:
            async with system_scope(factory) as session:
                revision = (
                    await session.execute(text("SELECT version_num FROM alembic_version"))
                ).scalar_one_or_none()
        except Exception as exc:
            raise HTTPException(
                status.HTTP_503_SERVICE_UNAVAILABLE, "database unavailable"
            ) from exc
        if revision != HEAD_REVISION:
            raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "schema not at head")
        return Readiness(status="ready", schema_revision=revision)

    return app
