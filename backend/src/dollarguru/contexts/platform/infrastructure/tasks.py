"""Background jobs of the platform context (docs/specs/M0.5.md §4.2, §4.3).

Registered on the worker's app under the namespace `platform`, e.g. `platform:fx_refresh_boc`.
"""

from __future__ import annotations

import logging
from datetime import date

import procrastinate

from dollarguru.contexts.platform.application.audit import record
from dollarguru.contexts.platform.application.fx import RefreshReport, Revision, refresh_boc
from dollarguru.contexts.platform.domain.audit import AuditEntry
from dollarguru.contexts.platform.domain.schedule import CatchUp
from dollarguru.contexts.platform.infrastructure.audit_store import SqlAuditStore
from dollarguru.contexts.platform.infrastructure.boc_valet import ValetClient
from dollarguru.contexts.platform.infrastructure.fx_store import SqlFxWriteStore
from dollarguru.contexts.platform.infrastructure.jobs import WorkerResources, resources
from dollarguru.contexts.platform.infrastructure.sync_compaction import compact
from dollarguru.core.clock import HOUSEHOLD_TZ_DEFAULT
from dollarguru.db.session import system_scope

log = logging.getLogger(__name__)

blueprint = procrastinate.Blueprint()

FX_QUEUE = "fx"
FX_TASK = "fx_refresh_boc"
# BoC publishes by 16:30 ET; 17:15 leaves room for its processing delay. Weekdays only.
FX_CRON = "15 17 * * 1-5"

# M0.6 §11 Q6: every 5 minutes, ping the outside heartbeat if the API and database are healthy.
# A late heartbeat is meaningless, so catch-up skips it (CATCH_UP_POLICIES).
HEARTBEAT_TASK = "heartbeat"
HEARTBEAT_CRON = "*/5 * * * *"
CATCH_UP_POLICIES: dict[str, CatchUp] = {f"platform:{HEARTBEAT_TASK}": "skip"}


async def run_fx_refresh(
    res: WorkerResources, valet: ValetClient, *, since: date | None = None
) -> RefreshReport:
    """One FX refresh: insert missing BoC rates as dg_fx; audit any revised values as dg_app."""

    async def audit_revisions(revisions: list[Revision]) -> None:
        log.warning(
            "Bank of Canada revised %d published rate(s); stored values kept", len(revisions)
        )
        async with system_scope(res.app_sessions) as session:
            await record(
                SqlAuditStore(session),
                AuditEntry(
                    actor="system:fx_refresh_boc",
                    action="fx.revision_ignored",
                    target_kind="fx_rate",
                    meta={
                        "revisions": [
                            {
                                "base": r.base,
                                "as_of": r.as_of.isoformat(),
                                "stored": str(r.stored),
                                "published": str(r.published),
                            }
                            for r in revisions[:20]
                        ],
                        "count": len(revisions),
                    },
                ),
            )

    today = res.clock.today(HOUSEHOLD_TZ_DEFAULT)
    async with system_scope(res.fx_sessions) as session:
        report = await refresh_boc(
            valet, SqlFxWriteStore(session), today, since=since, on_revisions=audit_revisions
        )
    log.info(
        "fx refresh %s..%s: %d inserted, %d unchanged, %d revised, %d rejected, skipped %s",
        report.start,
        report.end,
        report.inserted,
        report.unchanged,
        len(report.revisions),
        len(report.rejected),
        sorted(report.skipped_series),
    )
    return report


@blueprint.periodic(cron=FX_CRON, periodic_id="weekday", tzinfo=HOUSEHOLD_TZ_DEFAULT)
@blueprint.task(
    name=FX_TASK,
    queue=FX_QUEUE,
    queueing_lock=FX_TASK,  # at most one waiting refresh; extra defers are refused
    retry=procrastinate.RetryStrategy(max_attempts=5, exponential_wait=60),
)
async def fx_refresh_boc(timestamp: int = 0) -> None:
    """Fetch missing Bank of Canada daily rates (periodic, and once at worker start)."""
    del timestamp  # the job works out what is missing from data, not from the schedule
    valet = ValetClient()
    try:
        await run_fx_refresh(resources(), valet)
    finally:
        await valet.aclose()


@blueprint.periodic(cron=HEARTBEAT_CRON, periodic_id="five_minutes", tzinfo=HOUSEHOLD_TZ_DEFAULT)
@blueprint.task(name=HEARTBEAT_TASK, queue="maintenance", queueing_lock=HEARTBEAT_TASK)
async def heartbeat(timestamp: int = 0) -> None:
    """Tell the outside heartbeat service the stack is up (no-op when none is configured)."""
    del timestamp
    beat = resources().heartbeat
    if beat is not None:
        await beat()


# M1.1 §3.12: daily at 03:30 Toronto, when nobody is syncing a phone.
COMPACT_TASK = "compact_sync_log"
COMPACT_CRON = "30 3 * * *"


@blueprint.periodic(cron=COMPACT_CRON, periodic_id="daily", tzinfo=HOUSEHOLD_TZ_DEFAULT)
@blueprint.task(name=COMPACT_TASK, queue="maintenance", queueing_lock=COMPACT_TASK)
async def compact_sync_log(timestamp: int = 0) -> None:
    """Delete /v1/sync change-log rows older than 30 days and move the resync horizon."""
    del timestamp
    res = resources()
    if res.compact_sessions is None:
        log.warning("sync log compaction skipped: DG_DATABASE_URL_COMPACT is not set")
        return
    async with system_scope(res.compact_sessions) as session:
        done = await compact(session, res.clock.now())
    log.info("compacted %d sync log rows; horizon %d", done.deleted, done.horizon)
