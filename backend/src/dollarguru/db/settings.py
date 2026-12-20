"""Database connection settings, read from the environment.

DG_DATABASE_URL is the app role (dg_app), DG_DATABASE_URL_OWNER the migration role (dg_owner),
DG_DATABASE_URL_DISPATCHER the outbox dispatcher (dg_dispatcher), DG_DATABASE_URL_AUTH the
sign-in lookups (dg_auth, M0.4), DG_DATABASE_URL_FX the FX writer (dg_fx, M0.5) and
DG_DATABASE_URL_QUEUE the job-queue connection (dg_queue, M0.5) and DG_DATABASE_URL_OPS the
console's read-only operator view (dg_ops, M0.8);
DG_DATABASE_URL_JOBCTL the console's job retry/cancel role (dg_jobctl, M0.8);
DG_DATABASE_URL_CRED, _SCHED and _COMPACT the worker's connection-credential, scheduler and
sync-log-cleanup roles (dg_cred, dg_sched, dg_compact, M1.1). Plain `postgresql://`
URLs are accepted and pointed at the psycopg 3 driver.

In prod (M0.6) there are no URL variables: `DatabaseSettings.load()` sees DG_SECRET_STORE, reads
each role's password from the `SecretStore` (`<role>_password`) and builds the URLs from
DG_DB_HOST, DG_DB_PORT and DG_DB_NAME. A role whose password this service was not given is left
out, so a process can only open the connections its secrets folder allows (docs/specs/M0.6.md
§4.4). Prod refuses to start if any DG_DATABASE_URL* variable is also set.
"""

from __future__ import annotations

import os
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Self
from urllib.parse import quote

from dollarguru.core.secrets import SecretStore
from dollarguru.secretstore import from_env as secret_store_from_env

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
    backup_url: str | None = None
    ops_url: str | None = None
    jobctl_url: str | None = None
    cred_url: str | None = None
    sched_url: str | None = None
    compact_url: str | None = None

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
            backup_url=env.get("DG_DATABASE_URL_BACKUP"),
            ops_url=env.get("DG_DATABASE_URL_OPS"),
            jobctl_url=env.get("DG_DATABASE_URL_JOBCTL"),
            cred_url=env.get("DG_DATABASE_URL_CRED"),
            sched_url=env.get("DG_DATABASE_URL_SCHED"),
            compact_url=env.get("DG_DATABASE_URL_COMPACT"),
        )

    @classmethod
    def from_secrets(cls, store: SecretStore, env: Mapping[str, str] | None = None) -> Self:
        env = os.environ if env is None else env
        stray = sorted(k for k in env if k.startswith("DG_DATABASE_URL"))
        if stray:
            raise RuntimeError(
                f"{', '.join(stray)} must not be set when secrets come from DG_SECRET_STORE"
            )
        host = env.get("DG_DB_HOST", "postgres")
        port = env.get("DG_DB_PORT", "5432")
        name = env.get("DG_DB_NAME", "dollarguru")

        def url(role: str) -> str | None:
            secret = f"{role}_password"
            if not store.has(secret):
                return None
            password = quote(store.get(secret).reveal(), safe="")
            return f"postgresql://{role}:{password}@{host}:{port}/{name}"

        app_url = url("dg_app")
        owner_url = url("dg_owner")
        backup_url = url("dg_backup")
        main = app_url or owner_url or backup_url
        if main is None:
            raise RuntimeError("this service was given no database password")
        return cls(
            app_url=main,
            owner_url=owner_url,
            dispatcher_url=url("dg_dispatcher"),
            auth_url=url("dg_auth"),
            fx_url=url("dg_fx"),
            queue_url=url("dg_queue"),
            backup_url=backup_url,
            ops_url=url("dg_ops"),
            jobctl_url=url("dg_jobctl"),
            cred_url=url("dg_cred"),
            sched_url=url("dg_sched"),
            compact_url=url("dg_compact"),
        )

    @staticmethod
    def owner_url_from_env(env: Mapping[str, str] | None = None) -> str:
        """The migration role's URL alone: from the SecretStore, else DG_DATABASE_URL_OWNER."""
        env = os.environ if env is None else env
        store = secret_store_from_env(env)
        url = (
            DatabaseSettings.from_secrets(store, env).owner_url
            if store is not None
            else env.get("DG_DATABASE_URL_OWNER")
        )
        if not url:
            raise RuntimeError("no dg_owner credentials (DG_DATABASE_URL_OWNER or the vault)")
        return url

    @classmethod
    def load(cls, env: Mapping[str, str] | None = None) -> Self:
        """From the SecretStore when DG_SECRET_STORE is set (prod), else from the URL variables."""
        env = os.environ if env is None else env
        store = secret_store_from_env(env)
        if store is None:
            return cls.from_env(env)
        return cls.from_secrets(store, env)
