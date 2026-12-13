"""Database connection settings, read from the environment.

DG_DATABASE_URL is the app role (dg_app), DG_DATABASE_URL_OWNER the migration role (dg_owner),
DG_DATABASE_URL_DISPATCHER the outbox dispatcher (dg_dispatcher), DG_DATABASE_URL_AUTH the
sign-in lookups (dg_auth, M0.4), DG_DATABASE_URL_FX the FX writer (dg_fx, M0.5) and
DG_DATABASE_URL_QUEUE the job-queue connection (dg_queue, M0.5) and DG_DATABASE_URL_OPS the
console's read-only operator view (dg_ops, M0.8);
DG_DATABASE_URL_JOBCTL the console's job retry/cancel role (dg_jobctl, M0.8). Plain `postgresql://`
URLs are accepted and pointed at the psycopg 3 driver.
"""

from __future__ import annotations

import os
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Self

_DRIVER_PREFIX = "postgresql+psycopg://"


def sqlalchemy_url(url: str) -> str:
    """Return `url` with the psycopg 3 driver selected."""
    for prefix in ("postgresql+psycopg://", "postgresql://", "postgres://"):
        if url.startswith(prefix):
            return _DRIVER_PREFIX + url.removeprefix(prefix)
    raise ValueError("database URL must start with postgresql://")


def libpq_url(url: str) -> str:
    """Return `url` in the form psycopg.connect() expects (no SQLAlchemy driver suffix)."""
    return "postgresql://" + sqlalchemy_url(url).removeprefix(_DRIVER_PREFIX)


@dataclass(frozen=True, slots=True)
class DatabaseSettings:
    app_url: str
    owner_url: str | None = None
    dispatcher_url: str | None = None
    auth_url: str | None = None
    fx_url: str | None = None
    queue_url: str | None = None
    ops_url: str | None = None
    jobctl_url: str | None = None

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> Self:
        env = os.environ if env is None else env
        try:
            app_url = env["DG_DATABASE_URL"]
        except KeyError:
            raise RuntimeError("DG_DATABASE_URL is not set") from None
        return cls(
            app_url=app_url,
            owner_url=env.get("DG_DATABASE_URL_OWNER"),
            dispatcher_url=env.get("DG_DATABASE_URL_DISPATCHER"),
            auth_url=env.get("DG_DATABASE_URL_AUTH"),
            fx_url=env.get("DG_DATABASE_URL_FX"),
            queue_url=env.get("DG_DATABASE_URL_QUEUE"),
            ops_url=env.get("DG_DATABASE_URL_OPS"),
            jobctl_url=env.get("DG_DATABASE_URL_JOBCTL"),
        )
