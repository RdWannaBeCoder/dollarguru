from __future__ import annotations

import io
from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest
from croniter import croniter
from hypothesis import given
from hypothesis import strategies as st

from dollarguru.contexts.platform.domain.ops import (
    BackupManifest,
    OpsError,
    compare_manifest,
    detail_json,
)
from dollarguru.contexts.platform.domain.schedule import (
    PeriodicSpec,
    latest_slot,
    missed_slot,
    wall_clock_gap,
)
from dollarguru.entrypoints.ops import OpsStepError, read_vault_ciphertext

TORONTO = ZoneInfo("America/Toronto")
FX = PeriodicSpec("platform:fx_refresh_boc", "weekday", "15 17 * * 1-5", TORONTO)
HOURLY = PeriodicSpec("identity:purge_auth", "hourly", "7 * * * *", ZoneInfo("UTC"))
CRONS = ["7 * * * *", "15 17 * * 1-5", "*/5 * * * *", "30 3 * * *", "30 4 1 * *", "0 0 * * 0"]


def at(y: int, mo: int, d: int, h: int, mi: int = 0, s: int = 0) -> datetime:
    return datetime(y, mo, d, h, mi, s, tzinfo=TORONTO)


class TestLatestSlot:
    def test_weekday_fx_after_a_weekend(self) -> None:
        monday_morning = at(2026, 12, 14, 8)
        slot = latest_slot(FX, monday_morning)
        assert datetime.fromtimestamp(slot, TORONTO) == at(2026, 12, 11, 17, 15)  # Friday

    def test_exactly_on_a_slot(self) -> None:
        assert latest_slot(FX, at(2026, 12, 14, 17, 15)) == int(
            at(2026, 12, 14, 17, 15).timestamp()
        )

    def test_naive_now_is_refused(self) -> None:
        with pytest.raises(ValueError, match="timezone"):
            latest_slot(FX, datetime(2026, 1, 1))  # noqa: DTZ001

    def test_across_the_dst_change(self) -> None:
        # Clocks went back on 2026-11-01 at 02:00; a daily 03:30 job still lands at 03:30 local.
        spec = PeriodicSpec("t", "p", "30 3 * * *", TORONTO)
        slot = latest_slot(spec, at(2026, 11, 1, 9))
        assert datetime.fromtimestamp(slot, TORONTO) == at(2026, 11, 1, 3, 30)

    @given(
        cron=st.sampled_from(CRONS),
        now=st.datetimes(
            min_value=datetime(2026, 1, 1),  # noqa: DTZ001 - Hypothesis bounds are naive by API
            max_value=datetime(2028, 12, 31),  # noqa: DTZ001
            timezones=st.just(UTC),
        ),
    )
    def test_slot_is_at_or_before_now_and_the_next_is_after(self, cron: str, now: datetime) -> None:
        spec = PeriodicSpec("t", "p", cron, TORONTO)
        slot = latest_slot(spec, now)
        assert slot <= now.timestamp()
        nxt = croniter(cron, datetime.fromtimestamp(slot, TORONTO)).get_next(float)
        assert nxt > now.timestamp() - 1


class TestMissedSlot:
    def test_first_run_on_a_fresh_host(self) -> None:
        now = at(2026, 12, 14, 8)
        assert missed_slot(FX, now, None) == latest_slot(FX, now)

    def test_nothing_missed(self) -> None:
        now = at(2026, 12, 14, 8)
        assert missed_slot(FX, now, latest_slot(FX, now)) is None

    @given(sleep_hours=st.integers(min_value=0, max_value=24 * 14))
    def test_after_any_sleep_exactly_the_latest_slot_once(self, sleep_hours: int) -> None:
        went_to_sleep = at(2026, 12, 4, 22)
        last = latest_slot(HOURLY, went_to_sleep)
        woke = went_to_sleep + timedelta(hours=sleep_hours)
        slot = missed_slot(HOURLY, woke, last)
        if latest_slot(HOURLY, woke) == last:
            assert slot is None
        else:
            assert slot == latest_slot(HOURLY, woke)
            # Once deferred, the same tick or a later one inside the hour defers nothing.
            assert missed_slot(HOURLY, woke + timedelta(minutes=1), slot) in (
                None,
                latest_slot(HOURLY, woke + timedelta(minutes=1)),
            )

    def test_skip_policy(self) -> None:
        spec = PeriodicSpec("platform:heartbeat", "five", "*/5 * * * *", TORONTO, "skip")
        assert missed_slot(spec, at(2026, 12, 14, 8), None) is None


def test_wall_clock_gap() -> None:
    t = at(2026, 12, 14, 8)
    assert wall_clock_gap(t, t + timedelta(seconds=61), 60) is None
    assert wall_clock_gap(t, t + timedelta(hours=8), 60) == pytest.approx(8 * 3600 - 60)


def manifest(**over: object) -> BackupManifest:
    base: dict[str, object] = {
        "created_at": datetime(2026, 12, 13, 8, 30, tzinfo=UTC),
        "alembic_revision": "0005_ops",
        "server_version": "17.6",
        "table_counts": {"txn": 10, "person": 2},
        "audit_heads": {"system": "aa", "hh1": "bb"},
    }
    base.update(over)
    return BackupManifest(**base)  # type: ignore[arg-type]


class TestManifest:
    def test_json_round_trip(self) -> None:
        m = manifest(image="ghcr.io/x@sha256:1", dump_sha256="ff")
        assert BackupManifest.from_json(m.to_json()) == m

    def test_bad_format(self) -> None:
        with pytest.raises(OpsError):
            BackupManifest.from_json('{"format": 2}')
        bad = manifest().to_json().replace('"txn": 10', '"txn": -1')
        with pytest.raises(OpsError):
            BackupManifest.from_json(bad)

    def test_identical(self) -> None:
        m = manifest()
        assert (
            compare_manifest(
                m,
                table_counts={"txn": 10, "person": 2, "new": 0},
                audit_heads={"system": "aa", "hh1": "bb"},
            )
            == []
        )

    def test_differences(self) -> None:
        problems = compare_manifest(
            manifest(),
            table_counts={"txn": 9},
            audit_heads={"system": "aa", "hh1": "zz", "hh2": "cc"},
        )
        text = [f"{p.check}: {p.message}" for p in problems]
        assert "row_counts: person: missing after restore" in text
        assert "row_counts: txn: 9 rows, backup had 10" in text
        assert "audit_heads: audit chain hh1: head differs" in text
        assert "audit_heads: 1 audit chain(s) not in the backup" in text


class TestDetail:
    def test_canonical(self) -> None:
        assert detail_json({"b": 1, "a": [1, 2]}) == '{"a":[1,2],"b":1}'

    def test_refuses_secrets_and_size(self) -> None:
        with pytest.raises(OpsError, match="sensitive"):
            detail_json({"restic_password": "x"})
        with pytest.raises(OpsError, match="larger"):
            detail_json({"x": "y" * 20000})


class TestVaultOnStdin:
    def test_accepts_an_age_file(self) -> None:
        data = b"age-encryption.org/v1\n-> X25519 abc\n---\x00\x01"
        assert read_vault_ciphertext(io.BytesIO(data)) == data

    @pytest.mark.parametrize(
        "data", [b"", b"plaintext secrets", b"age-encryption.org/v1\n" + b"x" * (1 << 20)]
    )
    def test_refuses_anything_else(self, data: bytes) -> None:
        with pytest.raises(OpsStepError):
            read_vault_ciphertext(io.BytesIO(data))
