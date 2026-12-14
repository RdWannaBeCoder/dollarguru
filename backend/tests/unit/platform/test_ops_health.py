"""Health page decisions (docs/specs/M0.8.md §3.4): every panel's thresholds, no database."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta

from dollarguru.contexts.platform.domain.ops_health import (
    HealthSnapshot,
    OpsRun,
    PeriodicTask,
    Status,
    business_days_between,
    evaluate,
    overall,
)

NOW = datetime(2026, 12, 14, 15, 0, tzinfo=UTC)  # a Monday
TODAY = NOW.date()


def snap(**changes: object) -> HealthSnapshot:
    base: dict[str, object] = {
        "server_version": "17.12",
        "revision": "0006_console",
        "expected_revision": "0006_console",
        "worker_heartbeats": [NOW - timedelta(seconds=30)],
        "todo_count": 0,
        "oldest_todo_at": None,
        "failed_24h": 0,
        "periodic": [
            PeriodicTask("identity:purge_auth", timedelta(hours=1), NOW - timedelta(minutes=20))
        ],
        "outbox_unprocessed": 0,
        "outbox_oldest_at": None,
        "fx_latest": date(2026, 12, 11),  # Friday
        "ops_runs": None,
    }
    base.update(changes)
    return HealthSnapshot(**base)  # type: ignore[arg-type]


def by_key(s: HealthSnapshot) -> dict[str, Status]:
    return {c.key: c.status for c in evaluate(s, NOW, TODAY)}


def test_all_green() -> None:
    result = by_key(snap())
    assert {k: v for k, v in result.items() if k != "backup"} == dict.fromkeys(
        ["database", "worker", "queue", "periodic", "outbox", "fx"], Status.OK
    )
    assert result["backup"] is Status.UNKNOWN  # M0.6 not installed


def test_schema_behind_fails() -> None:
    assert by_key(snap(revision="0004_procrastinate"))["database"] is Status.FAIL
    assert by_key(snap(revision=None))["database"] is Status.FAIL


def test_worker_thresholds() -> None:
    assert by_key(snap(worker_heartbeats=[]))["worker"] is Status.FAIL
    assert by_key(snap(worker_heartbeats=[NOW - timedelta(minutes=2)]))["worker"] is Status.OK
    assert by_key(snap(worker_heartbeats=[NOW - timedelta(minutes=3)]))["worker"] is Status.WARN
    assert by_key(snap(worker_heartbeats=[NOW - timedelta(minutes=11)]))["worker"] is Status.FAIL


def test_queue_thresholds() -> None:
    assert (
        by_key(snap(todo_count=3, oldest_todo_at=NOW - timedelta(minutes=5)))["queue"] is Status.OK
    )
    assert (
        by_key(snap(todo_count=3, oldest_todo_at=NOW - timedelta(minutes=20)))["queue"]
        is Status.WARN
    )
    assert (
        by_key(snap(todo_count=3, oldest_todo_at=NOW - timedelta(hours=2)))["queue"] is Status.FAIL
    )
    assert by_key(snap(todo_count=1, oldest_todo_at=NOW + timedelta(hours=2)))["queue"] is Status.OK
    assert by_key(snap(failed_24h=1))["queue"] is Status.WARN


def test_periodic_missed() -> None:
    late = [PeriodicTask("identity:purge_auth", timedelta(hours=1), NOW - timedelta(hours=2))]
    assert by_key(snap(periodic=late))["periodic"] is Status.WARN
    never = [PeriodicTask("identity:purge_auth", timedelta(hours=1), None)]
    assert by_key(snap(periodic=never))["periodic"] is Status.WARN
    assert by_key(snap(periodic=[]))["periodic"] is Status.UNKNOWN


def test_outbox_thresholds() -> None:
    def at(minutes: int) -> Status:
        return by_key(
            snap(outbox_unprocessed=2, outbox_oldest_at=NOW - timedelta(minutes=minutes))
        )["outbox"]

    assert at(4) is Status.OK
    assert at(10) is Status.WARN
    assert at(20) is Status.FAIL


def test_fx_counts_business_days() -> None:
    assert business_days_between(date(2026, 12, 11), date(2026, 12, 14)) == 1  # Fri -> Mon
    assert business_days_between(date(2026, 12, 14), date(2026, 12, 11)) == 0
    assert by_key(snap(fx_latest=date(2026, 12, 10)))["fx"] is Status.WARN
    assert by_key(snap(fx_latest=date(2026, 12, 4)))["fx"] is Status.FAIL
    assert by_key(snap(fx_latest=None))["fx"] is Status.FAIL


def test_backups_and_drills_from_ops_run() -> None:
    ok = OpsRun("backup", "ok", NOW - timedelta(hours=10), NOW - timedelta(hours=9))
    drill = OpsRun("drill", "ok", NOW - timedelta(days=3), NOW - timedelta(days=3))
    result = by_key(snap(ops_runs={"backup": ok, "drill": drill}))
    assert result["backup"] is Status.OK
    assert result["drill"] is Status.OK
    stale = OpsRun("backup", "ok", NOW - timedelta(hours=30), NOW - timedelta(hours=29))
    assert by_key(snap(ops_runs={"backup": stale}))["backup"] is Status.FAIL
    assert by_key(snap(ops_runs={"backup": stale}))["drill"] is Status.WARN  # never run
    failed = OpsRun("backup", "failed", NOW - timedelta(hours=1), NOW)
    assert by_key(snap(ops_runs={"backup": failed}))["backup"] is Status.FAIL
    running = OpsRun("backup", "running", NOW - timedelta(minutes=3), None)
    assert by_key(snap(ops_runs={"backup": running}))["backup"] is Status.OK


def test_overall_takes_the_worst() -> None:
    assert overall(evaluate(snap(revision=None), NOW, TODAY)) is Status.FAIL
    assert overall(evaluate(snap(failed_24h=2), NOW, TODAY)) is Status.WARN
    assert overall(evaluate(snap(), NOW, TODAY)) is Status.UNKNOWN  # backups not set up
    ok = OpsRun("backup", "ok", NOW, NOW)
    every = dict.fromkeys(("backup", "backup_copy", "drill", "deploy", "catch_up"), ok)
    assert overall(evaluate(snap(ops_runs=every), NOW, TODAY)) is Status.OK
    assert overall([]) is Status.OK


def test_age_wording() -> None:
    texts = [
        c.summary for c in evaluate(snap(worker_heartbeats=[NOW - timedelta(days=3)]), NOW, TODAY)
    ]
    assert any("3 days" in t for t in texts)


def test_optional_copy_and_informational_runs() -> None:
    ok = OpsRun("backup", "ok", NOW, NOW)
    result = by_key(snap(ops_runs={"backup": ok, "drill": ok}))
    assert result["backup_copy"] is Status.UNKNOWN  # offsite copy not configured
    assert result["deploy"] is Status.UNKNOWN
    old_copy = OpsRun("backup_copy", "ok", NOW - timedelta(days=4), NOW - timedelta(days=4))
    assert by_key(snap(ops_runs={"backup_copy": old_copy}))["backup_copy"] is Status.FAIL
    bad_deploy = OpsRun("deploy", "failed", NOW - timedelta(hours=1), NOW)
    assert by_key(snap(ops_runs={"deploy": bad_deploy}))["deploy"] is Status.FAIL
    catch_up = OpsRun("catch_up", "ok", NOW - timedelta(hours=1), NOW - timedelta(hours=1))
    assert by_key(snap(ops_runs={"catch_up": catch_up}))["catch_up"] is Status.OK
