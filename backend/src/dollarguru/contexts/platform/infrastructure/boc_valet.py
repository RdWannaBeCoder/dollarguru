"""Bank of Canada Valet HTTP client (docs/specs/M0.5.md §4.3).

Keyless and free. The Bank asks clients to cache daily data and to back off on failures, so
there is one request per run, a short timeout, a few retries with jittered exponential backoff,
and a response size cap. The base URL is fixed: this client can reach nothing else.
"""

from __future__ import annotations

import asyncio
import json
import secrets
from collections.abc import Callable
from datetime import date
from decimal import Decimal

import httpx

BASE_URL = "https://www.bankofcanada.ca/valet/"
GROUP = "FX_RATES_DAILY"
MAX_BYTES = 1 << 20  # a full year of the daily group is well under 1 MiB
TIMEOUT = httpx.Timeout(10.0)
RETRIES = 3
_RETRY_STATUS = frozenset({429, 500, 502, 503, 504})


class ValetUnavailableError(RuntimeError):
    """Valet did not answer usefully after the retries."""


def decode(body: bytes) -> object:
    """JSON with every number as Decimal: a rate never passes through a float."""
    return json.loads(body, parse_float=Decimal, parse_int=Decimal)


class ValetClient:
    def __init__(
        self,
        client: httpx.AsyncClient | None = None,
        *,
        backoff_base: float = 1.0,
        jitter: Callable[[], float] | None = None,
    ) -> None:
        self._client = client or httpx.AsyncClient(
            base_url=BASE_URL,
            timeout=TIMEOUT,
            follow_redirects=False,
            headers={"Accept": "application/json", "User-Agent": "dollarguru-fx/1"},
        )
        self._owns_client = client is None
        self._backoff = backoff_base
        # Jitter in [0, 1) only spreads retries; it never affects data.
        self._jitter = jitter or (lambda: secrets.randbelow(1000) / 1000)

    async def aclose(self) -> None:
        if self._owns_client:
            await self._client.aclose()

    async def daily_rates(self, start: date, end: date) -> object:
        """The decoded FX_RATES_DAILY observations from `start` to `end` inclusive."""
        params = {"start_date": start.isoformat(), "end_date": end.isoformat()}
        path = f"observations/group/{GROUP}/json"
        last: str = "no attempt"
        for attempt in range(RETRIES + 1):
            if attempt:
                await asyncio.sleep(self._backoff * (2 ** (attempt - 1)) * (1 + self._jitter()))
            try:
                async with self._client.stream("GET", path, params=params) as resp:
                    if resp.status_code in _RETRY_STATUS:
                        last = f"HTTP {resp.status_code}"
                        continue
                    if resp.status_code != httpx.codes.OK:
                        raise ValetUnavailableError(f"Valet answered HTTP {resp.status_code}")
                    body = bytearray()
                    async for chunk in resp.aiter_bytes():
                        body += chunk
                        if len(body) > MAX_BYTES:
                            raise ValetUnavailableError("Valet response exceeds 1 MiB")
                    return decode(bytes(body))
            except (httpx.TransportError, httpx.TimeoutException) as exc:
                last = type(exc).__name__
        raise ValetUnavailableError(f"Valet unavailable after {RETRIES + 1} attempts ({last})")
