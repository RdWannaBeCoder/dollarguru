"""Bank of Canada Valet parsing, client and the FX refresh/lookup service (spec §4.3)."""

from __future__ import annotations

import json
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path

import httpx
import pytest
from hypothesis import given
from hypothesis import strategies as st

from dollarguru.contexts.platform.application.fx import (
    BACKFILL_START,
    FxRateUnavailableError,
    Revision,
    StoredRate,
    rate_on,
    refresh_boc,
)
from dollarguru.contexts.platform.domain.fx_boc import (
    Observation,
    ValetFormatError,
    parse_observations,
)
from dollarguru.contexts.platform.infrastructure.boc_valet import (
    MAX_BYTES,
    ValetClient,
    ValetUnavailableError,
    decode,
)
from dollarguru.core.currency import CAD, EUR, JPY, USD, Currency, CurrencyRegistry
from dollarguru.core.errors import FxError, MoneyError
from dollarguru.core.fx import FxSource

DATA = Path(__file__).parent / "data"
KNOWN = {"USD", "EUR", "JPY"}


def _doc(name: str = "valet_fx_daily.json") -> object:
    return decode((DATA / name).read_bytes())


# ---------------------------------------------------------------------------- parsing


def test_parses_known_series_and_skips_others() -> None:
    result = parse_observations(_doc(), KNOWN)
    assert [(o.base, o.as_of.isoformat(), str(o.rate)) for o in result.observations[:3]] == [
        ("EUR", "2026-12-09", "1.4512"),
        ("JPY", "2026-12-09", "0.009123"),
        ("USD", "2026-12-09", "1.3705"),
    ]
    assert result.skipped_series == {"FXXAUCAD"}
    # The empty EUR cell on 2026-12-11 is "not available", not an error.
    assert ("EUR", date(2026, 12, 11)) not in {(o.base, o.as_of) for o in result.observations}
    assert len(result.observations) == 8
    assert result.observations[0].source_ref == "boc_valet:FXEURCAD"


def test_weekend_range_has_no_observations() -> None:
    assert parse_observations(_doc("valet_empty.json"), KNOWN).observations == ()


def test_no_value_is_ever_a_float() -> None:
    for o in parse_observations(_doc(), KNOWN).observations:
        assert type(o.rate) is Decimal


def test_float_decoded_payload_is_refused() -> None:
    payload = json.loads('{"observations": [{"d": "2026-12-09", "FXUSDCAD": {"v": 1.37}}]}')
    with pytest.raises(ValetFormatError, match="float"):
        parse_observations(payload, KNOWN)


@pytest.mark.parametrize(
    ("value", "reason"),
    [
        ("abc", "not a number"),
        ("-1.2", "positive"),
        ("0", "positive"),
        ("1.12345678901", "decimals"),
        ("123456789.5", "too large"),
    ],
)
def test_bad_values_are_rejected_one_by_one(value: str, reason: str) -> None:
    payload = {
        "observations": [
            {"d": "2026-12-09", "FXUSDCAD": {"v": value}, "FXEURCAD": {"v": "1.45"}},
        ]
    }
    result = parse_observations(payload, KNOWN)
    assert [o.base for o in result.observations] == ["EUR"]
    assert len(result.rejected) == 1
    assert reason in result.rejected[0]


@pytest.mark.parametrize(
    "payload",
    [[], {"observations": "x"}, {"observations": [{"x": 1}]}, {"observations": [{"d": "12/09"}]}],
)
def test_malformed_documents_raise(payload: object) -> None:
    with pytest.raises(ValetFormatError):
        parse_observations(payload, KNOWN)


@given(
    st.decimals(
        min_value=Decimal("0.0000000001"), max_value=Decimal("99999999"), places=None
    ).filter(lambda d: d.is_finite() and d > 0)
)
def test_published_strings_round_trip_exactly(rate: Decimal) -> None:
    text = format(rate, "f")
    payload = decode(
        json.dumps({"observations": [{"d": "2026-01-02", "FXUSDCAD": {"v": text}}]}).encode()
    )
    result = parse_observations(payload, KNOWN)
    if result.observations:
        assert result.observations[0].rate == Decimal(text)
        assert str(result.observations[0].rate) == str(Decimal(text))
    else:
        assert result.rejected  # too many decimals for NUMERIC(18,10)


# ---------------------------------------------------------------------------- client


def _client(handler: httpx.MockTransport) -> ValetClient:
    http = httpx.AsyncClient(base_url="https://www.bankofcanada.ca/valet/", transport=handler)
    return ValetClient(http, backoff_base=0, jitter=lambda: 0.5)


@pytest.mark.anyio
async def test_client_requests_the_daily_group_for_the_range() -> None:
    seen: list[httpx.Request] = []

    def handle(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, content=(DATA / "valet_fx_daily.json").read_bytes())

    payload = await _client(httpx.MockTransport(handle)).daily_rates(
        date(2026, 12, 9), date(2026, 12, 11)
    )
    assert isinstance(payload, dict)
    assert seen[0].url.path == "/valet/observations/group/FX_RATES_DAILY/json"
    assert dict(seen[0].url.params) == {"start_date": "2026-12-09", "end_date": "2026-12-11"}


@pytest.mark.anyio
async def test_client_retries_server_errors_then_succeeds() -> None:
    answers = iter([httpx.Response(503), httpx.Response(200, json={"observations": []})])
    client = _client(httpx.MockTransport(lambda _r: next(answers)))
    assert await client.daily_rates(date(2026, 1, 1), date(2026, 1, 2)) == {"observations": []}


@pytest.mark.anyio
async def test_client_gives_up_after_retries() -> None:
    def boom(_r: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("down")

    with pytest.raises(ValetUnavailableError, match="ConnectError"):
        await _client(httpx.MockTransport(boom)).daily_rates(date(2026, 1, 1), date(2026, 1, 2))


@pytest.mark.anyio
async def test_client_does_not_retry_client_errors() -> None:
    calls: list[int] = []

    def handle(_r: httpx.Request) -> httpx.Response:
        calls.append(1)
        return httpx.Response(404)

    with pytest.raises(ValetUnavailableError, match="404"):
        await _client(httpx.MockTransport(handle)).daily_rates(date(2026, 1, 1), date(2026, 1, 2))
    assert len(calls) == 1


@pytest.mark.anyio
async def test_client_caps_the_response_size() -> None:
    big = b"[" + b"0," * (MAX_BYTES // 2) + b"0]"
    client = _client(httpx.MockTransport(lambda _r: httpx.Response(200, content=big)))
    with pytest.raises(ValetUnavailableError, match="1 MiB"):
        await client.daily_rates(date(2026, 1, 1), date(2026, 1, 2))


# ---------------------------------------------------------------------------- refresh


@dataclass
class FakeSource:
    docs: dict[date, object] = field(default_factory=dict)
    calls: list[tuple[date, date]] = field(default_factory=list)

    async def daily_rates(self, start: date, end: date) -> object:
        self.calls.append((start, end))
        obs = [
            {"d": d.isoformat(), "FXUSDCAD": {"v": v}}
            for d, v in sorted(self.docs.items())
            if start <= d <= end
        ]
        return {"observations": obs}


@dataclass
class FakeStore:
    rows: dict[tuple[str, date], Decimal] = field(default_factory=dict)

    async def currency_codes(self) -> set[str]:
        return {"CAD", "USD", "EUR"}

    async def last_as_of(self, source: str) -> date | None:
        assert source == "boc_valet"
        return max((d for _b, d in self.rows), default=None)

    async def insert(self, observations: Sequence[Observation]) -> tuple[int, list[Revision]]:
        n, revs = 0, []
        for o in observations:
            key = (o.base, o.as_of)
            if key not in self.rows:
                self.rows[key] = o.rate
                n += 1
            elif self.rows[key] != o.rate:
                revs.append(Revision(o.base, o.as_of, self.rows[key], o.rate))
        return n, revs


@pytest.mark.anyio
async def test_first_run_backfills_from_the_series_start_in_yearly_chunks() -> None:
    source, store = (
        FakeSource({date(2017, 1, 3): "1.3500", date(2026, 12, 11): "1.3712"}),
        FakeStore(),
    )
    report = await refresh_boc(source, store, date(2026, 12, 13))
    assert report.start == BACKFILL_START
    assert report.inserted == 2
    assert len(source.calls) == 10  # 2017-01-03 .. 2026-12-13 in 366-day chunks
    assert all((e - s).days <= 365 for s, e in source.calls)


@pytest.mark.anyio
async def test_catch_up_starts_the_day_after_the_last_rate_and_is_idempotent() -> None:
    store = FakeStore({("USD", date(2026, 12, 9)): Decimal("1.3705")})
    source = FakeSource({date(2026, 12, 10): "1.3698", date(2026, 12, 11): "1.3712"})
    report = await refresh_boc(source, store, date(2026, 12, 13))
    assert source.calls == [(date(2026, 12, 10), date(2026, 12, 13))]
    assert report.inserted == 2
    again = await refresh_boc(source, store, date(2026, 12, 13))
    assert again.inserted == 0
    assert source.calls[-1] == (date(2026, 12, 12), date(2026, 12, 13))


@pytest.mark.anyio
async def test_nothing_to_do_when_up_to_date() -> None:
    store = FakeStore({("USD", date(2026, 12, 13)): Decimal("1.37")})
    source = FakeSource()
    report = await refresh_boc(source, store, date(2026, 12, 13))
    assert report.start is None
    assert source.calls == []


@pytest.mark.anyio
async def test_revised_values_are_reported_not_stored() -> None:
    store = FakeStore({("USD", date(2026, 12, 9)): Decimal("1.3705")})
    source = FakeSource({date(2026, 12, 9): "1.3706"})
    seen: list[list[Revision]] = []

    async def on_revisions(r: list[Revision]) -> None:
        seen.append(r)

    report = await refresh_boc(
        source, store, date(2026, 12, 9), since=date(2026, 12, 9), on_revisions=on_revisions
    )
    assert store.rows[("USD", date(2026, 12, 9))] == Decimal("1.3705")
    assert report.revisions == [
        Revision("USD", date(2026, 12, 9), Decimal("1.3705"), Decimal("1.3706"))
    ]
    assert seen == [report.revisions]


# ---------------------------------------------------------------------------- lookups

REGISTRY = CurrencyRegistry([CAD, USD, EUR, JPY])


@dataclass
class FakeReadStore:
    rows: list[StoredRate]

    async def currencies(self) -> list[Currency]:
        return list(REGISTRY.values())

    async def boc_rates_to_cad(
        self, bases: Sequence[str], start: date, end: date
    ) -> list[StoredRate]:
        return [r for r in self.rows if r.base in bases and start <= r.as_of <= end]


def _row(base: str, day: date, rate: str) -> StoredRate:
    return StoredRate(base, day, Decimal(rate), f"boc_valet:FX{base}CAD")


FRI, SAT, SUN = date(2026, 12, 11), date(2026, 12, 12), date(2026, 12, 13)
STORE = FakeReadStore(
    [
        _row("USD", FRI, "1.3712"),
        _row("EUR", FRI, "1.4530"),
        _row("USD", date(2026, 12, 10), "1.3698"),
    ]
)


@pytest.mark.anyio
async def test_rate_on_a_published_day() -> None:
    ans = await rate_on(STORE, REGISTRY, "USD", "CAD", FRI)
    assert (ans.rate.rate, ans.rate.as_of, ans.rate.source) == (
        Decimal("1.3712"),
        FRI,
        FxSource.BOC_VALET,
    )
    assert ans.source_refs == ("boc_valet:FXUSDCAD",)
    assert not ans.rate.is_derived


@pytest.mark.anyio
async def test_weekend_falls_back_to_the_last_business_day() -> None:
    ans = await rate_on(STORE, REGISTRY, "USD", "CAD", SUN)
    assert ans.rate.as_of == FRI


@pytest.mark.anyio
async def test_stale_rates_are_unavailable() -> None:
    with pytest.raises(FxRateUnavailableError):
        await rate_on(STORE, REGISTRY, "USD", "CAD", FRI + timedelta(days=8))


@pytest.mark.anyio
async def test_cad_to_foreign_is_the_inverse() -> None:
    ans = await rate_on(STORE, REGISTRY, "CAD", "USD", SAT)
    assert ans.rate.rate == (Decimal(1) / Decimal("1.3712")).quantize(Decimal("1E-10"))
    assert ans.rate.is_derived


@pytest.mark.anyio
async def test_cross_rates_go_through_cad_on_a_shared_date() -> None:
    ans = await rate_on(STORE, REGISTRY, "USD", "EUR", SUN)
    assert ans.rate.as_of == FRI  # EUR has no 2026-12-10 rate, so the shared date is Friday
    assert ans.rate.base.code == "USD"
    assert ans.rate.quote.code == "EUR"
    assert ans.source_refs == ("boc_valet:FXUSDCAD", "boc_valet:FXEURCAD")


@pytest.mark.anyio
async def test_same_currency_and_unknown_currency_are_errors() -> None:
    with pytest.raises(FxError):
        await rate_on(STORE, REGISTRY, "USD", "USD", FRI)
    with pytest.raises(MoneyError):
        await rate_on(STORE, REGISTRY, "XXX", "CAD", FRI)
