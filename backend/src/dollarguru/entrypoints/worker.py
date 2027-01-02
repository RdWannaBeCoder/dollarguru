"""The worker process (docs/specs/M0.5.md §4.2).

python -m dollarguru.entrypoints.worker run [--once]       # Procrastinate jobs + periodic tasks
python -m dollarguru.entrypoints.worker dispatch [--once]  # outbox dispatcher (M0.3)
python -m dollarguru.entrypoints.worker purge-auth        # expired challenges, idempotency keys
python -m dollarguru.entrypoints.worker fx-refresh [--since YYYY-MM-DD]   # one FX refresh now
python -m dollarguru.entrypoints.worker health            # container health check (M0.6)

`run` needs DG_DATABASE_URL (dg_app), DG_DATABASE_URL_FX (dg_fx), DG_DATABASE_URL_QUEUE
(dg_queue), DG_DATABASE_URL_AUTH (dg_auth, for the hourly `identity:purge_auth`) and, from M1.1,
DG_DATABASE_URL_CRED (dg_cred: connection credentials), DG_DATABASE_URL_SCHED (dg_sched: due
connections) and DG_DATABASE_URL_COMPACT (dg_compact: /v1/sync log compaction), plus the
key-encryption key `kek_v1` (vault; DG_KEK_V1_FILE in dev and test). On start it
defers one FX refresh, so a host that slept through the schedule catches up straight away, and
starts the scheduler catch-up loop (M0.6 §4.6) that runs any other missed periodic job once.
In prod the URLs are built from the SecretStore (DatabaseSettings.load).

The purge task lives here rather than in the identity context because only this process wiring
may open dg_auth (tests/architecture/test_auth_role_confinement.py).
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import datetime as dt
import logging
import os
import socket
import sys
from collections.abc import Awaitable, Callable, Mapping

import procrastinate
from procrastinate import exceptions as procrastinate_errors

from dollarguru.contexts.connectivity.infrastructure.plaid.gateway import PlaidGateway
from dollarguru.contexts.identity.infrastructure.auth_lookup import SqlAuthLookup
from dollarguru.contexts.platform.application.outbox import ConsumerRegistry
from dollarguru.contexts.platform.infrastructure import ops_store
from dollarguru.contexts.platform.infrastructure import tasks as platform_tasks
from dollarguru.contexts.platform.infrastructure.boc_valet import ValetClient
from dollarguru.contexts.platform.infrastructure.catch_up import CatchUpLoop
from dollarguru.contexts.platform.infrastructure.dispatcher import Dispatcher
from dollarguru.contexts.platform.infrastructure.heartbeat import StackHeartbeat
from dollarguru.contexts.platform.infrastructure.jobs import (
    WorkerResources,
    build_app,
    configure,
    resources,
)
from dollarguru.core.clock import Clock, SystemClock
from dollarguru.db.engine import SessionFactory, make_engine, make_session_factory
from dollarguru.db.session import system_scope
from dollarguru.db.settings import DatabaseSettings, libpq_url
from dollarguru.entrypoints import connectivity_tasks, ledger_tasks
from dollarguru.entrypoints.connectivity import (
    SqlWorkspace,
    bind_file_source,
    build_adapters,
    credential_store,
    load_kek,
    plaid_gateway,
    plaid_linker,
    publish_intake_key,
    publish_plaid_ready,
    worker_tools,
)
from dollarguru.entrypoints.ledger import categorizer
from dollarguru.secretstore import from_env as secret_store_from_env

# Consumers register here as contexts add them (budgets, recurring, detectors … from M1).
REGISTRY = ConsumerRegistry()
connectivity_tasks.register(REGISTRY)
ledger_tasks.register(REGISTRY)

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
    "connectivity": connectivity_tasks.blueprint,
    "ledger": ledger_tasks.blueprint,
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
    settings = DatabaseSettings.load()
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
    settings = DatabaseSettings.load()
    if settings.auth_url is None:
        raise RuntimeError("DG_DATABASE_URL_AUTH is not set")
    engine = make_engine(settings.auth_url, pool_size=1)
    try:
        await purge_expired_auth(make_session_factory(engine), SystemClock())
    finally:
        await engine.dispose()
    return 0


def host_name() -> str:
    """The host label on ops records: the host profile's DG_HOST_NAME, else the hostname."""
    return os.environ.get("DG_HOST_NAME") or socket.gethostname()


def _heartbeat(app_sessions: SessionFactory) -> StackHeartbeat | None:
    store = secret_store_from_env()
    if store is None or not store.has("heartbeat_stack_url"):
        return None
    return StackHeartbeat(
        store.get("heartbeat_stack_url"),
        api_ready_url=os.environ.get("DG_API_READY_URL", "http://api:8000/readyz"),
        sessions=app_sessions,
    )


def catch_up_recorder(
    app_sessions: SessionFactory,
) -> Callable[[Mapping[str, object]], Awaitable[None]]:
    async def record(detail: Mapping[str, object]) -> None:
        async with system_scope(app_sessions) as session:
            await ops_store.record_finished(session, "catch_up", "ok", host_name(), detail)

    return record


async def _configure_connectivity(
    app_sessions: SessionFactory,
    cred_sessions: SessionFactory,
    sched_sessions: SessionFactory,
    plaid: PlaidGateway | None,
) -> None:
    kek = load_kek()
    workspace = SqlWorkspace(app_sessions, kek, build_adapters(plaid=plaid), jobs=True)
    bind_file_source(workspace)
    tools = worker_tools(kek)
    await publish_intake_key(app_sessions, tools.opener)
    await publish_plaid_ready(app_sessions, plaid, SystemClock().now())
    connectivity_tasks.configure(
        connectivity_tasks.ConnectivityRuntime(
            workspace,
            credential_store(cred_sessions, workspace),
            sched_sessions,
            tools,
            linker=plaid_linker(plaid),
        )
    )


async def _run(once: bool) -> int:
    settings = DatabaseSettings.load()
    fx_url = _require(settings.fx_url, "DG_DATABASE_URL_FX")
    queue_url = _require(settings.queue_url, "DG_DATABASE_URL_QUEUE")
    auth_url = _require(settings.auth_url, "DG_DATABASE_URL_AUTH")
    cred_url = _require(settings.cred_url, "DG_DATABASE_URL_CRED")
    sched_url = _require(settings.sched_url, "DG_DATABASE_URL_SCHED")
    compact_url = _require(settings.compact_url, "DG_DATABASE_URL_COMPACT")
    # Only the worker holds Plaid's secret (M1.3 Q3); None until secrets-set plaid_*.
    plaid = plaid_gateway()
    app_engine = make_engine(settings.app_url)
    fx_engine = make_engine(fx_url, pool_size=1)
    auth_engine = make_engine(auth_url, pool_size=1)
    cred_engine = make_engine(cred_url, pool_size=2)
    sched_engine = make_engine(sched_url, pool_size=1)
    compact_engine = make_engine(compact_url, pool_size=1)
    engines = (app_engine, fx_engine, auth_engine, cred_engine, sched_engine, compact_engine)
    app_sessions = make_session_factory(app_engine)
    configure_auth(make_session_factory(auth_engine))
    configure(
        WorkerResources(
            app_sessions=app_sessions,
            fx_sessions=make_session_factory(fx_engine),
            clock=SystemClock(),
            heartbeat=_heartbeat(app_sessions),
            compact_sessions=make_session_factory(compact_engine),
        )
    )
    await _configure_connectivity(
        app_sessions,
        make_session_factory(cred_engine),
        make_session_factory(sched_engine),
        plaid,
    )
    ledger_tasks.configure(categorizer())
    app = build_app(queue_url, BLUEPRINTS)
    catch_up = CatchUpLoop(
        app,
        SystemClock(),
        policies=platform_tasks.CATCH_UP_POLICIES,
        record=catch_up_recorder(app_sessions),
    )
    try:
        async with app.open_async():
            # A refresh that is already waiting makes this defer a no-op.
            with contextlib.suppress(procrastinate_errors.AlreadyEnqueued):
                await app.configure_task(
                    f"platform:{platform_tasks.FX_TASK}",
                    queueing_lock=platform_tasks.FX_TASK,
                ).defer_async()
            if once:
                await catch_up.tick()
                await app.run_worker_async(wait=False, install_signal_handlers=False)
            else:
                loop = asyncio.create_task(catch_up.run_forever(), name="catch-up")
                try:
                    await app.run_worker_async(wait=True, install_signal_handlers=True)
                finally:
                    loop.cancel()
                    with contextlib.suppress(asyncio.CancelledError):
                        await loop
    finally:
        configure(None)
        configure_auth(None)
        connectivity_tasks.configure(None)
        ledger_tasks.configure(None)
        if plaid is not None:
            await plaid.aclose()
        for engine in engines:
            await engine.dispose()
    return 0


async def _fx_refresh(since: dt.date | None) -> int:
    settings = DatabaseSettings.load()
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


HEALTHY_WITHIN = "2 minutes"


def _health() -> int:
    """Exit 0 if a worker heartbeat in procrastinate_workers is fresh (the compose health check)."""
    settings = DatabaseSettings.load()
    queue_url = _require(settings.queue_url, "DG_DATABASE_URL_QUEUE")
    import psycopg  # noqa: PLC0415 - only the health check needs a plain sync connection

    with psycopg.connect(libpq_url(queue_url), connect_timeout=5) as conn:
        row = conn.execute(
            "SELECT count(*) FROM procrastinate_workers "
            "WHERE last_heartbeat > now() - %s::interval",
            (HEALTHY_WITHIN,),
        ).fetchone()
    return 0 if row is not None and row[0] > 0 else 1


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="dollarguru-worker")
    sub = parser.add_subparsers(dest="command", required=True)
    run = sub.add_parser("run", help="run background jobs and periodic tasks")
    run.add_argument("--once", action="store_true", help="work until the queues are empty")
    dispatch = sub.add_parser("dispatch", help="run the outbox dispatcher")
    dispatch.add_argument("--once", action="store_true", help="handle one batch and exit")
    sub.add_parser("purge-auth", help="delete expired sign-in challenges and idempotency keys")
    sub.add_parser("health", help="exit 0 if a worker heartbeat is fresh")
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
    if args.command == "health":
        return _health()
    return asyncio.run(_dispatch(args.once))


if __name__ == "__main__":
    sys.exit(main())
