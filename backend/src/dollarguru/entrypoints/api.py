"""The api process: FastAPI app factory (M0.3 health endpoints; M0.4 identity and households).

Run with any ASGI server, e.g. `uvicorn --factory dollarguru.entrypoints.api:create_app`.
"""

from __future__ import annotations

import os
from collections.abc import AsyncIterator, Mapping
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
from dollarguru.entrypoints.connectivity import SqlWorkspace, build_adapters
from dollarguru.entrypoints.http import (
    activity,
    auth,
    budgets,
    connectivity,
    console,
    console_ui,
    errors,
    households,
    imports,
    ledger,
    linking,
    members,
    redaction,
    reference,
    sharing,
    sync,
)
from dollarguru.entrypoints.http.wiring import (
    IdentityResolver,
    IdentitySetup,
    build_identity,
    identity_config_from_env,
)

API_VERSION = "0.11.0"


class Health(BaseModel):
    status: str


class Readiness(BaseModel):
    status: str
    schema_revision: str


def refuse_several_processes(env: Mapping[str, str]) -> None:
    """The sign-in rate limiter lives in process memory (M0.4), so N processes would allow N times
    the attempts. Until the shared limiter (ADR-020 item 9) exists, run one API process."""
    workers = env.get("WEB_CONCURRENCY", "1")
    if not workers.isdigit() or int(workers) != 1:
        raise RuntimeError(
            "run a single API process: the sign-in rate limiter is per process (ADR-020 item 9)"
        )


def create_app(
    settings: DatabaseSettings | None = None, *, identity: IdentitySetup | None = None
) -> FastAPI:
    """Build the api. Sign-in is enabled when the dg_auth URL and the Apple settings exist."""

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        redaction.install()
        refuse_several_processes(os.environ)
        db = settings or DatabaseSettings.load()
        engine = make_engine(db.app_url)
        app.state.session_factory = make_session_factory(engine)
        # M1.1: no key-encryption key here; the API never decrypts payloads or credentials.
        app.state.connectivity = SqlWorkspace(app.state.session_factory, None, build_adapters())
        auth_engine = make_engine(db.auth_url, pool_size=2) if db.auth_url else None
        # Console operator pages (M0.8): read-only dg_ops and the job-control dg_jobctl roles.
        ops_engine = make_engine(db.ops_url, pool_size=2) if db.ops_url else None
        jobctl_engine = make_engine(db.jobctl_url, pool_size=1) if db.jobctl_url else None
        app.state.ops_sessions = make_session_factory(ops_engine) if ops_engine else None
        app.state.jobctl_sessions = make_session_factory(jobctl_engine) if jobctl_engine else None
        setup = identity
        if setup is None:
            config = identity_config_from_env()
            setup = IdentitySetup(config) if config else None
        if setup is not None and auth_engine is not None:
            deps = build_identity(
                setup,
                app_sessions=app.state.session_factory,
                auth_sessions=make_session_factory(auth_engine),
            )
            app.state.identity = deps
            app.state.principal_resolver = IdentityResolver(deps)
        try:
            yield
        finally:
            await engine.dispose()
            for extra in (auth_engine, ops_engine, jobctl_engine):
                if extra is not None:
                    await extra.dispose()

    app = FastAPI(
        title="DollarGuru API",
        version=API_VERSION,
        description="Personal finance intelligence for Canadian households. Read-only: "
        "DollarGuru never moves money. Errors are `{code, message}`; money is a decimal string.",
        lifespan=lifespan,
    )
    errors.install(app)
    for part in (
        auth,
        households,
        members,
        activity,
        connectivity,
        linking,
        imports,
        ledger,
        sharing,
        budgets,
    ):
        app.include_router(part.router)
    app.include_router(console.api)
    console_ui.install(app)

    app.include_router(reference.router)
    app.include_router(sync.router)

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
