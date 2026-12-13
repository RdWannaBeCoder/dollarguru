"""Async SQLAlchemy engines on psycopg 3. One engine per process and role."""

from __future__ import annotations

from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from dollarguru.db.settings import sqlalchemy_url

type SessionFactory = async_sessionmaker[AsyncSession]


def make_engine(
    url: str, *, pool_size: int = 5, settings: dict[str, str] | None = None
) -> AsyncEngine:
    """An async engine. `settings` become per-connection GUCs (libpq `options`)."""
    connect_args: dict[str, object] = {}
    if settings:
        connect_args["options"] = " ".join(f"-c {k}={v}" for k, v in sorted(settings.items()))
    # pool_pre_ping: the Mac host sleeps overnight (ADR-021), so idle connections go stale.
    return create_async_engine(
        sqlalchemy_url(url), pool_size=pool_size, pool_pre_ping=True, connect_args=connect_args
    )


def make_session_factory(engine: AsyncEngine) -> SessionFactory:
    return async_sessionmaker(engine, expire_on_commit=False)
