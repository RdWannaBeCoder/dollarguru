"""Alembic environment. Migrations are hand-written SQL (docs/specs/M0.3.md §4.2), so there is
no target metadata and autogenerate is not used.

The URL is taken from `config.attributes["url"]` (tests), the SecretStore (prod) or
DG_DATABASE_URL_OWNER (dev).
"""

from __future__ import annotations

import os

from alembic import context
from sqlalchemy import create_engine, pool

from dollarguru.db.settings import DatabaseSettings, sqlalchemy_url

config = context.config


def _url() -> str:
    url = config.attributes.get("url")
    if not url:
        # Prod: the dg_owner password from the SecretStore (M0.6); dev: DG_DATABASE_URL_OWNER.
        url = DatabaseSettings.owner_url_from_env(os.environ)
    return sqlalchemy_url(url)


def run_migrations_offline() -> None:
    context.configure(url=_url(), literal_binds=True, transaction_per_migration=True)
    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    engine = create_engine(_url(), poolclass=pool.NullPool)
    with engine.connect() as connection:
        context.configure(connection=connection, transaction_per_migration=True)
        with context.begin_transaction():
            context.run_migrations()
    engine.dispose()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
