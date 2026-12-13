from __future__ import annotations

import uuid
from datetime import UTC, date, datetime, timedelta, timezone

import pytest

from dollarguru.core.clock import (
    HOUSEHOLD_TZ_DEFAULT,
    FixedClock,
    SteppingClock,
    SystemClock,
    ensure_utc,
    epoch_millis,
)
from dollarguru.core.errors import NaiveDatetimeError
from dollarguru.core.ids import SystemIdGenerator
from support.ids import SeededIdGenerator

# 03:30 UTC on Dec 12 is still Dec 11 in Toronto.
LATE_EVENING = datetime(2026, 12, 12, 3, 30, tzinfo=UTC)


class TestClocks:
    def test_system_clock_is_utc_aware(self) -> None:
        clock = SystemClock()
        now = clock.now()
        assert now.tzinfo is UTC
        assert clock.today(HOUSEHOLD_TZ_DEFAULT) in {
            (now - timedelta(days=1)).date(),
            now.date(),
            (now + timedelta(days=1)).date(),
        }

    def test_today_uses_household_zone(self) -> None:
        clock = FixedClock(LATE_EVENING)
        assert clock.now() == LATE_EVENING
        assert clock.today() == date(2026, 12, 11)

    def test_fixed_clock_normalises_offsets(self) -> None:
        clock = FixedClock(datetime(2026, 12, 11, 22, 30, tzinfo=timezone(timedelta(hours=-5))))
        assert clock.now() == LATE_EVENING
        assert clock.now().tzinfo is UTC

    def test_naive_is_rejected(self) -> None:
        with pytest.raises(NaiveDatetimeError):
            FixedClock(datetime(2026, 1, 1))  # noqa: DTZ001
        with pytest.raises(NaiveDatetimeError):
            ensure_utc(datetime(2026, 1, 1), "x")  # noqa: DTZ001

    def test_stepping_clock(self) -> None:
        clock = SteppingClock(LATE_EVENING, timedelta(hours=1))
        assert clock.today() == date(2026, 12, 11)
        assert clock.now() == LATE_EVENING
        assert clock.now() == LATE_EVENING + timedelta(hours=1)
        with pytest.raises(ValueError, match="negative"):
            SteppingClock(LATE_EVENING, timedelta(seconds=-1))

    def test_epoch_millis(self) -> None:
        assert epoch_millis(datetime(1970, 1, 1, 0, 0, 1, 1500, tzinfo=UTC)) == 1001


def assert_v7(value: uuid.UUID) -> None:
    assert value.version == 7
    assert value.variant == uuid.RFC_4122


class TestIds:
    def test_system_generator_makes_v7(self) -> None:
        gen = SystemIdGenerator()
        a, b = gen.new(), gen.new()
        assert_v7(a)
        assert a < b

    def test_seeded_generator_is_reproducible(self) -> None:
        def ids(seed: int) -> list[uuid.UUID]:
            gen = SeededIdGenerator(seed, SteppingClock(LATE_EVENING, timedelta(milliseconds=3)))
            return [gen.new() for _ in range(5)]

        assert ids(7) == ids(7)
        assert ids(7) != ids(8)

    def test_seeded_ids_embed_the_clock_and_sort(self) -> None:
        gen = SeededIdGenerator(1, FixedClock(LATE_EVENING))
        made = [gen.new() for _ in range(5000)]  # same millisecond: counter, then overflow
        for value in made:
            assert_v7(value)
        assert made == sorted(made)
        assert len(set(made)) == len(made)
        assert made[0].int >> 80 == epoch_millis(LATE_EVENING)

    def test_seeded_ids_stay_sorted_when_the_clock_goes_back(self) -> None:
        gen = SeededIdGenerator(1, FixedClock(LATE_EVENING))
        first = gen.new()
        gen2_clock = FixedClock(LATE_EVENING - timedelta(seconds=1))
        gen._clock = gen2_clock  # simulate a clock step backwards
        assert gen.new() > first

    def test_out_of_range_clock(self) -> None:
        gen = SeededIdGenerator(1, FixedClock(datetime(1969, 12, 31, tzinfo=UTC)))
        with pytest.raises(ValueError, match="range"):
            gen.new()
