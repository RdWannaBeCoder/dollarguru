"""Console health checks (docs/specs/M0.8.md §3.4): pure decisions over a snapshot.

The infrastructure layer reads the snapshot as the read-only `dg_ops` role; this module only
decides green / amber / red and why, so every threshold is unit tested without a database.
Thresholds are operational settings, not rulesets: none of them is a statutory number.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from enum import StrEnum


class Status(StrEnum):
    OK = "ok"
    WARN = "warn"
    FAIL = "fail"
    UNKNOWN = "unknown"


@dataclass(frozen=True, slots=True)
class HealthPolicy:
    worker_warn: timedelta = timedelta(minutes=2)
    worker_fail: timedelta = timedelta(minutes=10)
    queue_oldest_warn: timedelta = timedelta(minutes=15)
    queue_oldest_fail: timedelta = timedelta(hours=1)
    outbox_warn: timedelta = timedelta(minutes=5)
    outbox_fail: timedelta = timedelta(minutes=15)
    fx_warn_business_days: int = 2  # BoC Valet publishes once per business day
    fx_fail_business_days: int = 5
    backup_fail: timedelta = timedelta(hours=26)  # nightly, with slack for a late wake
    drill_fail: timedelta = timedelta(days=35)  # monthly
    copy_fail: timedelta = timedelta(days=3)  # M0.6 alerts when the offsite copy is 3 days old
    periodic_grace: float = 1.5  # an interval and a half without a run is a miss


@dataclass(frozen=True, slots=True)
class PeriodicTask:
    name: str
    interval: timedelta
    last_run: datetime | None


@dataclass(frozen=True, slots=True)
class OpsRun:
    kind: str
    status: str  # running | ok | failed (M0.6 ops_run)
    started_at: datetime
    finished_at: datetime | None


@dataclass(frozen=True, slots=True)
class HealthSnapshot:
    server_version: str
    revision: str | None
    expected_revision: str
    worker_heartbeats: Sequence[datetime]
    todo_count: int
    oldest_todo_at: datetime | None
    failed_24h: int
    periodic: Sequence[PeriodicTask]
    outbox_unprocessed: int
    outbox_oldest_at: datetime | None
    fx_latest: date | None
    # None when M0.6's ops_run table does not exist yet; else the latest run of each kind.
    ops_runs: Mapping[str, OpsRun] | None = field(default=None)


@dataclass(frozen=True, slots=True)
class Check:
    key: str
    title: str
    status: Status
    summary: str


_MINUTE, _HOUR, _DAY = 60, 3600, 86400
_SATURDAY = 5


def _age(now: datetime, then: datetime) -> str:
    seconds = max(0, int((now - then).total_seconds()))
    if seconds < 2 * _MINUTE:
        return f"{seconds} s"
    if seconds < 2 * _HOUR:
        return f"{seconds // _MINUTE} min"
    if seconds < 2 * _DAY:
        return f"{seconds // _HOUR} h"
    return f"{seconds // _DAY} days"


def business_days_between(earlier: date, later: date) -> int:
    """Mon-Fri days after `earlier` up to and including `later` (holidays not excluded)."""
    if later <= earlier:
        return 0
    days = 0
    d = earlier
    while d < later:
        d += timedelta(days=1)
        if d.weekday() < _SATURDAY:
            days += 1
    return days


def _database(s: HealthSnapshot) -> Check:
    if s.revision != s.expected_revision:
        return Check(
            "database", "Database", Status.FAIL,
            f"schema at {s.revision or 'none'}, this build expects {s.expected_revision}",
        )  # fmt: skip
    return Check("database", "Database", Status.OK, f"PostgreSQL {s.server_version}, {s.revision}")


def _worker(s: HealthSnapshot, now: datetime, p: HealthPolicy) -> Check:
    if not s.worker_heartbeats:
        return Check("worker", "Worker", Status.FAIL, "no worker has ever reported")
    latest = max(s.worker_heartbeats)
    fresh = sum(1 for h in s.worker_heartbeats if now - h <= p.worker_warn)
    age = now - latest
    status = (
        Status.OK if age <= p.worker_warn else Status.WARN if age <= p.worker_fail else Status.FAIL
    )
    return Check(
        "worker", "Worker", status, f"{fresh} live, last heartbeat {_age(now, latest)} ago"
    )


def _queue(s: HealthSnapshot, now: datetime, p: HealthPolicy) -> Check:
    status = Status.OK
    parts = [f"{s.todo_count} waiting", f"{s.failed_24h} failed in 24 h"]
    if s.oldest_todo_at is not None and s.oldest_todo_at < now:
        age = now - s.oldest_todo_at
        parts.insert(1, f"oldest due {_age(now, s.oldest_todo_at)} ago")
        if age > p.queue_oldest_fail:
            status = Status.FAIL
        elif age > p.queue_oldest_warn:
            status = Status.WARN
    if s.failed_24h and status is Status.OK:
        status = Status.WARN
    return Check("queue", "Job queue", status, ", ".join(parts))


def _periodic(s: HealthSnapshot, now: datetime, p: HealthPolicy) -> Check:
    if not s.periodic:
        return Check("periodic", "Periodic tasks", Status.UNKNOWN, "none registered")
    missed = [
        t.name
        for t in s.periodic
        if t.last_run is None or now - t.last_run > t.interval * p.periodic_grace
    ]
    if missed:
        return Check(
            "periodic", "Periodic tasks", Status.WARN, "overdue: " + ", ".join(sorted(missed))
        )
    return Check("periodic", "Periodic tasks", Status.OK, f"{len(s.periodic)} on schedule")


def _outbox(s: HealthSnapshot, now: datetime, p: HealthPolicy) -> Check:
    if s.outbox_unprocessed == 0 or s.outbox_oldest_at is None:
        return Check("outbox", "Outbox", Status.OK, "no backlog")
    age = now - s.outbox_oldest_at
    status = (
        Status.OK if age <= p.outbox_warn else Status.WARN if age <= p.outbox_fail else Status.FAIL
    )
    return Check(
        "outbox", "Outbox", status,
        f"{s.outbox_unprocessed} waiting, oldest {_age(now, s.outbox_oldest_at)}",
    )  # fmt: skip


def _fx(s: HealthSnapshot, today: date, p: HealthPolicy) -> Check:
    if s.fx_latest is None:
        return Check("fx", "Exchange rates", Status.FAIL, "no Bank of Canada rates loaded")
    behind = business_days_between(s.fx_latest, today)
    status = (
        Status.OK
        if behind < p.fx_warn_business_days
        else Status.WARN
        if behind < p.fx_fail_business_days
        else Status.FAIL
    )
    return Check(
        "fx", "Exchange rates", status,
        f"latest {s.fx_latest.isoformat()}, {behind} business day(s) behind",
    )  # fmt: skip


def _run(
    runs: Mapping[str, OpsRun], kind: str, title: str, now: datetime, limit: timedelta
) -> Check:
    run = runs.get(kind)
    if run is None:
        return Check(kind, title, Status.WARN, "never run")
    when = run.finished_at or run.started_at
    if run.status == "failed":
        return Check(kind, title, Status.FAIL, f"last run failed {_age(now, when)} ago")
    if run.status == "running":
        return Check(kind, title, Status.OK, f"running since {_age(now, run.started_at)}")
    status = Status.OK if now - when <= limit else Status.FAIL
    return Check(kind, title, status, f"last ok {_age(now, when)} ago")


def _optional_run(
    runs: Mapping[str, OpsRun], kind: str, title: str, now: datetime, limit: timedelta
) -> Check:
    """The offsite copy is optional (M0.6): never run means not configured, not a warning."""
    if kind not in runs:
        return Check(kind, title, Status.UNKNOWN, "not configured")
    return _run(runs, kind, title, now, limit)


def _info_run(runs: Mapping[str, OpsRun], kind: str, title: str, now: datetime) -> Check:
    """Deploys and catch-ups have no schedule: show the last one; only a failure is red."""
    run = runs.get(kind)
    if run is None:
        return Check(kind, title, Status.UNKNOWN, "none recorded")
    when = run.finished_at or run.started_at
    status = Status.FAIL if run.status == "failed" else Status.OK
    return Check(kind, title, status, f"{run.status} {_age(now, when)} ago")


def evaluate(
    s: HealthSnapshot, now: datetime, today: date, policy: HealthPolicy | None = None
) -> list[Check]:
    """Every panel of the health page, in display order."""
    p = policy or HealthPolicy()
    checks = [
        _database(s),
        _worker(s, now, p),
        _queue(s, now, p),
        _periodic(s, now, p),
        _outbox(s, now, p),
        _fx(s, today, p),
    ]
    if s.ops_runs is None:
        checks.append(
            Check("backup", "Backups and drills", Status.UNKNOWN, "not set up on this host yet")
        )
    else:
        checks.append(_run(s.ops_runs, "backup", "Backup", now, p.backup_fail))
        checks.append(_optional_run(s.ops_runs, "backup_copy", "Offsite copy", now, p.copy_fail))
        checks.append(_run(s.ops_runs, "drill", "Restore drill", now, p.drill_fail))
        checks.append(_info_run(s.ops_runs, "deploy", "Last deploy", now))
        checks.append(_info_run(s.ops_runs, "catch_up", "Last catch-up after sleep", now))
    return checks


def overall(checks: Sequence[Check]) -> Status:
    order = [Status.FAIL, Status.WARN, Status.UNKNOWN, Status.OK]
    for status in order:
        if any(c.status is status for c in checks):
            return status
    return Status.OK
