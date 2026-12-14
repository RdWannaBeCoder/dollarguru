"""The outside "stack is up" heartbeat (docs/specs/M0.6.md §11 Q6).

With FileVault on, a power cut leaves the stack stopped until someone logs in, and nothing on the
Mac can report that. So the worker pings a Healthchecks.io check every 5 minutes while the API
answers `/readyz` and the database answers; when the pings stop, the service emails (or pushes
through ntfy). A ping carries no body and no data: only the fact that it happened.

The ping URL is a secret (anyone with it could fake "up"), read from the SecretStore entry
`heartbeat_stack_url`. Without it the heartbeat does nothing.
"""

from __future__ import annotations

import logging

import httpx
from sqlalchemy import text

from dollarguru.core.secrets import SecretValue
from dollarguru.db.engine import SessionFactory
from dollarguru.db.session import system_scope

log = logging.getLogger(__name__)
TIMEOUT = httpx.Timeout(10.0)


class StackHeartbeat:
    def __init__(
        self,
        ping_url: SecretValue,
        *,
        api_ready_url: str,
        sessions: SessionFactory,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self._ping = ping_url
        self._ready = api_ready_url
        self._sessions = sessions
        self._transport = transport

    async def _healthy(self, client: httpx.AsyncClient) -> str | None:
        """None when healthy, else a short reason (never sent anywhere)."""
        try:
            async with system_scope(self._sessions) as session:
                await session.execute(text("SELECT 1"))
        except Exception:
            return "database"
        try:
            resp = await client.get(self._ready)
        except httpx.HTTPError:
            return "api unreachable"
        return None if resp.status_code == httpx.codes.OK else f"api {resp.status_code}"

    async def __call__(self) -> None:
        async with httpx.AsyncClient(timeout=TIMEOUT, transport=self._transport) as client:
            problem = await self._healthy(client)
            url = self._ping.reveal().rstrip("/")
            if problem is not None:
                log.warning("stack unhealthy (%s); reporting failure to the heartbeat", problem)
                url += "/fail"
            try:
                await client.post(url, content=b"")
            except httpx.HTTPError:
                # The heartbeat service being down is not our outage; never log the URL.
                log.warning("heartbeat ping failed")
