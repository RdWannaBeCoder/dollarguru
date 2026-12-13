"""The worker process (docs/specs/M0.5.md §4.2).

python -m dollarguru.entrypoints.worker run [--once]       # Procrastinate jobs + periodic tasks
python -m dollarguru.entrypoints.worker dispatch [--once]  # outbox dispatcher (M0.3)
python -m dollarguru.entrypoints.worker purge-auth        # expired challenges, idempotency keys
python -m dollarguru.entrypoints.worker fx-refresh [--since YYYY-MM-DD]   # one FX refresh now

`run` needs DG_DATABASE_URL (dg_app), DG_DATABASE_URL_FX (dg_fx), DG_DATABASE_URL_QUEUE
(dg_queue) and DG_DATABASE_URL_AUTH (dg_auth, for the hourly `identity:purge_auth`). On start it
defers one FX refresh, so a host that slept through the schedule catches up straight away.

The purge task lives here rather than in the identity context because only this process wiring
may open dg_auth (tests/architecture/test_auth_role_confinement.py).
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import datetime as dt
import logging
import sys

import procrastinate
from procrastinate import exceptions as procrastinate_errors

from dollarguru.contexts.identity.infrastructure.auth_lookup import SqlAuthLookup
from dollarguru.contexts.platform.application.outbox import ConsumerRegistry
from dollarguru.contexts.platform.infrastructure import tasks as platform_tasks
from dollarguru.contexts.platform.infrastructure.boc_valet import ValetClient
from dollarguru.contexts.platform.infrastructure.dispatcher import Dispatcher
from dollarguru.contexts.platform.infrastructure.jobs import (
    WorkerResources,
    build_app,
    configure,
    resources,
)
from dollarguru.core.clock import Clock, SystemClock
from dollarguru.db.engine import SessionFactory, make_engine, make_session_factory
from dollarguru.db.settings import DatabaseSettings

# Consumers register here as contexts add them (budgets, recurring, detectors … from M1).
REGISTRY = ConsumerRegistry()

log = logging.getLogger(__name__)

# identity:purge_auth (M0.4 `purge-auth`, scheduled by M0.5). Hourly keeps the tables small;
# expired rows are useless but harmless, so a missed run only delays the cleanup.
identity_tasks = procrastinate.Blueprint()
PURGE_AUTH_TASK = "purge_auth"
PURGE_AUTH_CRON = "7 * * * *"

# Every context's task blueprint, by namespace. Task names are "<namespace>:<task>".
BLUEPRINTS: dict[str, procrastinate.Blueprint] = {
    "platform": platform_tasks.blueprint,
    "identity": identity_tasks,
}

_auth_sessions: SessionFactory | None = None


def configure_auth(sessions: SessionFactory | None) -> None:
    """Set the dg_auth session factory the purge job uses (the worker at start, or a test)."""
    global _auth_sessions  # noqa: PLW0603 - one process-wide pool, set at startup
    _auth_sessions = sessions


async def purge_expired_auth(sessions: SessionFactory, clock: Clock) -> int:
    removed = await SqlAuthLookup(sessions).purge(clock.now())
    log.info("purged %d expired auth rows", removed)
    return removed


@identity_tasks.periodic(cron=PURGE_AUTH_CRON, periodic_id="hourly")
@identity_tasks.task(
    name=PURGE_AUTH_TASK,
    queue="maintenance",
    queueing_lock=PURGE_AUTH_TASK,  # at most one waiting purge
    retry=procrastinate.RetryStrategy(max_attempts=3, exponential_wait=60),
)
async def purge_auth(timestamp: int = 0) -> None:
    """Delete expired sign-in challenges and idempotency keys."""
    del timestamp  # the cutoff is "now", not the scheduled time
    if _auth_sessions is None:
        raise RuntimeError("auth sessions are not configured")
    await purge_expired_auth(_auth_sessions, resources().clock)


def _require(value: str | None, name: str) -> str:
    if not value:
        raise RuntimeError(f"{name} is not set")
    return value


async def _dispatch(once: bool) -> int:
    settings = DatabaseSettings.from_env()
    dispatcher_url = _require(settings.dispatcher_url, "DG_DATABASE_URL_DISPATCHER")
    app_engine = make_engine(settings.app_url)
    dispatcher_engine = make_engine(dispatcher_url, pool_size=1)
    dispatcher = Dispatcher(
        app_sessions=make_session_factory(app_engine),
        dispatcher_sessions=make_session_factory(dispatcher_engine),
        registry=REGISTRY,
    )
    try:
        if once:
            await dispatcher.run_once()
        else:
            await dispatcher.run_forever(dispatcher_url)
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
        await purge_expired_auth(make_session_factory(engine), SystemClock())
    finally:
        await engine.dispose()
    return 0


async def _run(once: bool) -> int:
    settings = DatabaseSettings.from_env()
    fx_url = _require(settings.fx_url, "DG_DATABASE_URL_FX")
    queue_url = _require(settings.queue_url, "DG_DATABASE_URL_QUEUE")
    auth_url = _require(settings.auth_url, "DG_DATABASE_URL_AUTH")
    app_engine = make_engine(settings.app_url)
    fx_engine = make_engine(fx_url, pool_size=1)
    auth_engine = make_engine(auth_url, pool_size=1)
    configure_auth(make_session_factory(auth_engine))
    configure(
        WorkerResources(
            app_sessions=make_session_factory(app_engine),
            fx_sessions=make_session_factory(fx_engine),
            clock=SystemClock(),
        )
    )
    app = build_app(queue_url, BLUEPRINTS)
    try:
        async with app.open_async():
            # A refresh that is already waiting makes this defer a no-op.
            with contextlib.suppress(procrastinate_errors.AlreadyEnqueued):
                await app.configure_task(
                    f"platform:{platform_tasks.FX_TASK}",
                    queueing_lock=platform_tasks.FX_TASK,
                ).defer_async()
            await app.run_worker_async(wait=not once, install_signal_handlers=not once)
    finally:
        configure(None)
        configure_auth(None)
        await app_engine.dispose()
        await fx_engine.dispose()
        await auth_engine.dispose()
    return 0


async def _fx_refresh(since: dt.date | None) -> int:
    settings = DatabaseSettings.from_env()
    app_engine = make_engine(settings.app_url, pool_size=1)
    fx_engine = make_engine(_require(settings.fx_url, "DG_DATABASE_URL_FX"), pool_size=1)
    res = WorkerResources(
        app_sessions=make_session_factory(app_engine),
        fx_sessions=make_session_factory(fx_engine),
        clock=SystemClock(),
    )
    valet = ValetClient()
    try:
        await platform_tasks.run_fx_refresh(res, valet, since=since)
    finally:
        await valet.aclose()
        await app_engine.dispose()
        await fx_engine.dispose()
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="dollarguru-worker")
    sub = parser.add_subparsers(dest="command", required=True)
    run = sub.add_parser("run", help="run background jobs and periodic tasks")
    run.add_argument("--once", action="store_true", help="work until the queues are empty")
    dispatch = sub.add_parser("dispatch", help="run the outbox dispatcher")
    dispatch.add_argument("--once", action="store_true", help="handle one batch and exit")
    sub.add_parser("purge-auth", help="delete expired sign-in challenges and idempotency keys")
    fx = sub.add_parser("fx-refresh", help="fetch missing Bank of Canada rates now")
    fx.add_argument("--since", type=dt.date.fromisoformat, help="refetch from this date")
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO)
    if args.command == "run":
        return asyncio.run(_run(args.once))
    if args.command == "fx-refresh":
        return asyncio.run(_fx_refresh(args.since))
    if args.command == "purge-auth":
        return asyncio.run(_purge_auth())
    return asyncio.run(_dispatch(args.once))


if __name__ == "__main__":
    sys.exit(main())
