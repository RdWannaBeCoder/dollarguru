"""The worker process. M0.3: the outbox dispatcher only (Procrastinate jobs arrive in M0.5).

python -m dollarguru.entrypoints.worker dispatch [--once]
python -m dollarguru.entrypoints.worker purge-auth   # M0.4: expired challenges and idempotency keys
"""

from __future__ import annotations

import argparse
import asyncio
import logging
import sys

from dollarguru.contexts.identity.infrastructure.auth_lookup import SqlAuthLookup
from dollarguru.contexts.platform.application.outbox import ConsumerRegistry
from dollarguru.contexts.platform.infrastructure.dispatcher import Dispatcher
from dollarguru.core.clock import SystemClock
from dollarguru.db.engine import make_engine, make_session_factory
from dollarguru.db.settings import DatabaseSettings

# Consumers register here as contexts add them (budgets, recurring, detectors … from M1).
REGISTRY = ConsumerRegistry()


async def _dispatch(once: bool) -> int:
    settings = DatabaseSettings.from_env()
    if settings.dispatcher_url is None:
        raise RuntimeError("DG_DATABASE_URL_DISPATCHER is not set")
    app_engine = make_engine(settings.app_url)
    dispatcher_engine = make_engine(settings.dispatcher_url, pool_size=1)
    dispatcher = Dispatcher(
        app_sessions=make_session_factory(app_engine),
        dispatcher_sessions=make_session_factory(dispatcher_engine),
        registry=REGISTRY,
    )
    try:
        if once:
            await dispatcher.run_once()
        else:
            await dispatcher.run_forever(settings.dispatcher_url)
    finally:
        await app_engine.dispose()
        await dispatcher_engine.dispose()
    return 0


async def _purge_auth() -> int:
    """Delete expired sign-in challenges and idempotency keys (M0.5 schedules it)."""
    settings = DatabaseSettings.from_env()
    if settings.auth_url is None:
        raise RuntimeError("DG_DATABASE_URL_AUTH is not set")
    engine = make_engine(settings.auth_url, pool_size=1)
    try:
        removed = await SqlAuthLookup(make_session_factory(engine)).purge(SystemClock().now())
    finally:
        await engine.dispose()
    logging.getLogger(__name__).info("purged %d expired auth rows", removed)
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="dollarguru-worker")
    sub = parser.add_subparsers(dest="command", required=True)
    dispatch = sub.add_parser("dispatch", help="run the outbox dispatcher")
    dispatch.add_argument("--once", action="store_true", help="handle one batch and exit")
    sub.add_parser("purge-auth", help="delete expired sign-in challenges and idempotency keys")
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO)
    if args.command == "purge-auth":
        return asyncio.run(_purge_auth())
    return asyncio.run(_dispatch(args.once))


if __name__ == "__main__":
    sys.exit(main())
