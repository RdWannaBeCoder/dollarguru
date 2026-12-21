"""Connectivity background jobs (docs/specs/M1.1.md §6), namespace `connectivity`.

| Task | Schedule | Role |
|---|---|---|
| schedule_syncs | every 5 min | dg_sched reads due connections; defers through dg_queue |
| sync_connection | deferred | dg_app (household from the job), dg_cred for the credential |
| reproject | deferred (finding fix, accepted link suggestion, CLI `reproject`) | dg_app |
| forget_credential | deferred (disconnect): Plaid /item/remove first (M1.3 §3.8) | dg_cred |
| create_link_token | deferred (link session, M1.3 §3.3) | dg_app; dg_cred in update mode |
| complete_link | deferred (link session) | dg_app + dg_cred |

They live in `entrypoints/` because the sync and forget jobs read and delete credentials, and
only process wiring may open dg_cred. Job arguments are ids and the trigger, never payloads.
"""

from __future__ import annotations

import contextlib
import logging
import os
import socket
from dataclasses import dataclass
from datetime import datetime
from uuid import UUID

import procrastinate
from procrastinate import exceptions as procrastinate_errors

from dollarguru.contexts.connectivity.application import imports, linking, sync
from dollarguru.contexts.connectivity.application.import_ports import WorkerTools
from dollarguru.contexts.connectivity.application.link_ports import Linker
from dollarguru.contexts.connectivity.infrastructure.credentials import CredentialStore
from dollarguru.contexts.connectivity.infrastructure.jobs import (
    IMPORT_QUEUE,
    LINK_QUEUE,
    SYNC_QUEUE,
    sync_lock,
)
from dollarguru.contexts.connectivity.infrastructure.scheduler import due_connections
from dollarguru.contexts.platform.infrastructure import ops_store
from dollarguru.db.engine import SessionFactory
from dollarguru.db.session import system_scope
from dollarguru.entrypoints.connectivity import SqlWorkspace

log = logging.getLogger(__name__)

blueprint = procrastinate.Blueprint()

SCHEDULE_TASK = "schedule_syncs"
SCHEDULE_CRON = "*/5 * * * *"
SYNC_TASK = "sync_connection"
REPROJECT_TASK = "reproject"
FORGET_TASK = "forget_credential"
PARSE_IMPORT_TASK = "parse_import"
EXTRACT_IMPORT_TASK = "extract_import"
LINK_TOKEN_TASK = "create_link_token"  # noqa: S105  # nosec B105 - a task name, not a secret
COMPLETE_LINK_TASK = "complete_link"


@dataclass(frozen=True, slots=True)
class ConnectivityRuntime:
    workspace: SqlWorkspace
    credentials: CredentialStore
    sched_sessions: SessionFactory | None
    tools: WorkerTools | None = None
    linker: Linker | None = None  # None: Plaid is not configured (no secret in the vault)


_runtime: ConnectivityRuntime | None = None


def configure(runtime: ConnectivityRuntime | None) -> None:
    global _runtime  # noqa: PLW0603 - one process-wide set of pools, set at startup
    _runtime = runtime


def runtime() -> ConnectivityRuntime:
    if _runtime is None:
        raise RuntimeError("connectivity runtime is not configured")
    return _runtime


@blueprint.task(name=SYNC_TASK, queue=SYNC_QUEUE)
async def sync_connection(household_id: str, connection_id: str, trigger: str) -> None:
    rt = runtime()
    out = await sync.run_sync(
        rt.workspace, rt.credentials, UUID(household_id), UUID(connection_id), trigger
    )
    # Counts and codes only: never descriptions, amounts or provider messages.
    log.info("sync %s %s: %s %s", connection_id, trigger, out.outcome, out.reason or "")


@blueprint.task(name=REPROJECT_TASK, queue=SYNC_QUEUE)
async def reproject(household_id: str, connection_id: str, since: str = "") -> None:
    out = await sync.reproject(
        runtime().workspace,
        UUID(household_id),
        UUID(connection_id),
        datetime.fromisoformat(since) if since else None,
    )
    log.info("reprojected %s: %d raw records", connection_id, out.raw_records)


def _tools() -> WorkerTools:
    tools = runtime().tools
    if tools is None:
        raise RuntimeError("statement import tools are not configured")
    return tools


@blueprint.task(name=PARSE_IMPORT_TASK, queue=IMPORT_QUEUE)
async def parse_import(household_id: str, batch_id: str) -> None:
    out = await imports.parse_batch(
        runtime().workspace, _tools(), UUID(household_id), UUID(batch_id)
    )
    # Ids and outcome codes only: never file names or contents.
    log.info("import %s parse: %s", batch_id, out)


@blueprint.task(name=EXTRACT_IMPORT_TASK, queue=IMPORT_QUEUE)
async def extract_import(household_id: str, batch_id: str) -> None:
    out = await imports.extract_batch(
        runtime().workspace, _tools(), UUID(household_id), UUID(batch_id)
    )
    log.info("import %s claude extraction: %s", batch_id, out)


@blueprint.task(
    name=FORGET_TASK,
    queue=SYNC_QUEUE,
    retry=procrastinate.RetryStrategy(max_attempts=5, exponential_wait=60),
)
async def forget_credential(household_id: str, connection_id: str) -> None:
    """Disconnect: drop the Item at the provider, forget the token, withdraw the consent."""
    rt = runtime()
    hh, conn_id = UUID(household_id), UUID(connection_id)
    async with rt.workspace.tx(hh) as tx:
        conn = await tx.store.connection(conn_id)
    adapter = conn.adapter if conn else ""
    out = await linking.remove_at_provider(rt.linker, rt.credentials, hh, conn_id, adapter)
    async with rt.workspace.tx(hh) as tx:
        await tx.linking.revoke_consent(conn_id, rt.workspace.clock.now())
    log.info("credential of %s %s", connection_id, out)


def _linker() -> Linker:
    linker = runtime().linker
    if linker is None:
        raise RuntimeError("Plaid is not configured (plaid_client_id / plaid_secret)")
    return linker


@blueprint.task(name=LINK_TOKEN_TASK, queue=LINK_QUEUE)
async def create_link_token(household_id: str, session_id: str) -> None:
    rt = runtime()
    if rt.linker is None:
        out = await linking.fail_unconfigured(rt.workspace, UUID(household_id), UUID(session_id))
    else:
        out = await linking.issue_token(
            rt.workspace, rt.linker, rt.credentials, UUID(household_id), UUID(session_id)
        )
    log.info("link session %s token: %s", session_id, out)


@blueprint.task(name=COMPLETE_LINK_TASK, queue=LINK_QUEUE)
async def complete_link(household_id: str, session_id: str) -> None:
    rt = runtime()
    out = await linking.finish_link(
        rt.workspace,
        _linker(),
        rt.credentials,
        _tools().opener,
        UUID(household_id),
        UUID(session_id),
    )
    # Outcome codes only: never the institution, accounts or tokens.
    log.info("link session %s: %s", session_id, out)


@blueprint.periodic(cron=SCHEDULE_CRON, periodic_id="five_minutes")
@blueprint.task(
    name=SCHEDULE_TASK, queue="maintenance", queueing_lock=SCHEDULE_TASK, pass_context=True
)
async def schedule_syncs(context: procrastinate.JobContext, timestamp: int = 0) -> None:
    """Queue a scheduled sync for every due connection (FR-003)."""
    del timestamp
    rt = runtime()
    if rt.sched_sessions is None:
        log.warning("sync scheduling skipped: DG_DATABASE_URL_SCHED is not set")
        return
    now = rt.workspace.clock.now()
    async with system_scope(rt.sched_sessions) as session:
        due = await due_connections(session, now)
    app = context.app
    queued = 0
    for household_id, connection_id in due:
        # A run already waiting for this connection makes the defer a no-op.
        with contextlib.suppress(procrastinate_errors.AlreadyEnqueued):
            await app.configure_task(
                f"connectivity:{SYNC_TASK}",
                queueing_lock=sync_lock(connection_id),
                lock=f"connection:{connection_id}",
            ).defer_async(
                household_id=str(household_id),
                connection_id=str(connection_id),
                trigger="scheduled",
            )
            queued += 1
    log.info("scheduled %d of %d due connections", queued, len(due))


PURGE_TASK = "purge_files"
PURGE_CRON = "10 4 * * *"  # 04:10 server time, after the nightly backup


@blueprint.periodic(cron=PURGE_CRON, periodic_id="daily_purge")
@blueprint.task(name=PURGE_TASK, queue="maintenance", queueing_lock=PURGE_TASK)
async def purge_files(timestamp: int = 0) -> None:
    """Delete files no row points at any more (docs/specs/M1.3.md §3.10): sealed blobs of
    deleted documents and uploads that will never be parsed, older than a day. Households come
    from the blob volume's directory names, so no cross-household database read is needed."""
    del timestamp
    rt = runtime()
    ws = rt.workspace
    blobs = intakes = households = 0
    for household_id in imports.purge_households(ws):
        counts = await imports.purge_orphans(ws, household_id)
        blobs += counts.blobs
        intakes += counts.intakes
        households += 1
    async with system_scope(ws.sessions) as session:
        await ops_store.record_finished(
            session,
            "purge",
            "ok",
            os.environ.get("DG_HOST_NAME") or socket.gethostname(),
            {"households": households, "blobs": blobs, "intakes": intakes},
        )
    log.info("purged %d blobs and %d uploads in %d households", blobs, intakes, households)
