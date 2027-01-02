"""Builds the identity services for the api process from settings (docs/specs/M0.4.md §4)."""

from __future__ import annotations

import os
import secrets
from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from datetime import datetime
from urllib.parse import urlsplit
from uuid import UUID

from cryptography import x509
from fastapi import HTTPException, Request, status
from sqlalchemy.ext.asyncio import AsyncSession

from dollarguru.contexts.identity.application import sessions
from dollarguru.contexts.identity.application.context import (
    Environment,
    IdentityConfig,
    IdentityDeps,
    Tx,
)
from dollarguru.contexts.identity.application.ports import AppleTokenVerifier, ResolvedSession
from dollarguru.contexts.identity.domain.household import SignupMode
from dollarguru.contexts.identity.domain.roles import Role
from dollarguru.contexts.identity.domain.tokens import TokenKind
from dollarguru.contexts.identity.infrastructure.app_attest import AppAttest
from dollarguru.contexts.identity.infrastructure.apple_jwks import (
    AppleIdentityTokenVerifier,
    AppleJwks,
)
from dollarguru.contexts.identity.infrastructure.auth_lookup import SqlAuthLookup
from dollarguru.contexts.identity.infrastructure.passkeys import Passkeys
from dollarguru.contexts.identity.infrastructure.rate_limit import InMemoryRateLimiter
from dollarguru.contexts.identity.infrastructure.repository import SqlScopes, tx_for
from dollarguru.contexts.platform.application.audit import record
from dollarguru.contexts.platform.domain.audit import AuditEntry
from dollarguru.contexts.platform.infrastructure.audit_store import SqlAuditStore
from dollarguru.core.clock import Clock, SystemClock
from dollarguru.core.ids import HouseholdId, IdGenerator, SystemIdGenerator, UserId
from dollarguru.db.engine import SessionFactory
from dollarguru.db.outbox import emit
from dollarguru.db.web import Principal

CONSOLE_COOKIE = "__Host-dg_console"
SIWA_STATE_COOKIE = "__Host-dg_siwa_state"
_SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})


class SqlRecorder:
    """Audit (platform) and outbox (db) writes in the caller's transaction."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def audit(
        self,
        *,
        actor: str,
        action: str,
        target_kind: str | None = None,
        target_id: str | None = None,
        meta: Mapping[str, object] | None = None,
    ) -> None:
        entry = AuditEntry(actor, action, target_kind, target_id, meta=dict(meta or {}))
        await record(SqlAuditStore(self._session), entry)

    async def event(
        self, *, aggregate: str, aggregate_id: UUID | None, type: str, payload: Mapping[str, object]
    ) -> None:
        await emit(
            self._session,
            aggregate=aggregate,
            aggregate_id=aggregate_id,
            type=type,
            payload=payload,
        )


def make_tx(session: AsyncSession) -> Tx:
    return tx_for(session, SqlRecorder)


def identity_config_from_env(env: Mapping[str, str] | None = None) -> IdentityConfig | None:
    """None when sign-in is not configured (no Apple team id): auth routes then answer 503."""
    env = os.environ if env is None else env
    team, bundle, origin = (
        env.get("DG_APPLE_TEAM_ID"),
        env.get("DG_APPLE_BUNDLE_ID"),
        env.get("DG_WEB_ORIGIN"),
    )
    if not (team and bundle and origin):
        return None
    host = urlsplit(origin).hostname
    if urlsplit(origin).scheme != "https" or not host:
        raise RuntimeError("DG_WEB_ORIGIN must be an https:// origin")
    return IdentityConfig(
        apple_team_id=team,
        apple_bundle_id=bundle,
        web_origin=origin.rstrip("/"),
        webauthn_rp_id=env.get("DG_WEBAUTHN_RP_ID", host),
        apple_web_services_id=env.get("DG_APPLE_WEB_SERVICES_ID") or None,
        environment=Environment(env.get("DG_ENV", "prod")),
        signup=SignupMode(env.get("DG_SIGNUP", "open")),
        max_owned_households=int(env.get("DG_MAX_OWNED_HOUSEHOLDS", "3")),
        invites=env.get("DG_INVITES", "off") == "on",
    )


@dataclass(frozen=True, slots=True)
class IdentitySetup:
    """What the api needs to run sign-in. Tests replace the clock, Apple keys and attest root."""

    config: IdentityConfig
    clock: Clock = field(default_factory=SystemClock)
    ids: IdGenerator = field(default_factory=SystemIdGenerator)
    apple: AppleTokenVerifier | None = None
    attest_root: x509.Certificate | None = None


def build_identity(
    setup: IdentitySetup, *, app_sessions: SessionFactory, auth_sessions: SessionFactory
) -> IdentityDeps:
    config = setup.config
    clock = setup.clock
    apple = setup.apple or AppleIdentityTokenVerifier(AppleJwks(clock.now))
    return IdentityDeps(
        config=config,
        clock=clock,
        ids=setup.ids,
        lookup=SqlAuthLookup(auth_sessions),
        scopes=SqlScopes(app_sessions, SqlRecorder),
        apple=apple,
        attest=AppAttest(
            app_id=config.app_id, allow_development=config.is_dev, root=setup.attest_root
        ),
        passkeys=Passkeys(rp_id=config.webauthn_rp_id, origin=config.web_origin),
        limiter=InMemoryRateLimiter(),
        random_bytes=secrets.token_bytes,
    )


def with_config(setup: IdentitySetup, **changes: object) -> IdentitySetup:
    return replace(setup, config=replace(setup.config, **changes))  # type: ignore[arg-type]


def to_principal(found: ResolvedSession) -> Principal:
    return Principal(
        user_id=UserId(found.user_id),
        household_id=HouseholdId(found.household_id) if found.household_id else None,
        role=found.role.value if found.role else None,
        session_id=found.session_id,
        kind=found.kind,
        device_id=found.device_id,
        step_up_at=found.step_up_at,
        passkey_at=found.passkey_at,
    )


def to_resolved(principal: Principal, now: datetime) -> ResolvedSession:
    if principal.session_id is None:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, {"code": "authentication_failed"})
    return ResolvedSession(
        session_id=principal.session_id,
        user_id=principal.user_id,
        household_id=principal.household_id,
        role=Role(principal.role) if principal.role else None,
        kind=principal.kind,
        device_id=principal.device_id,
        step_up_at=principal.step_up_at,
        last_seen_at=now,
        passkey_at=principal.passkey_at,
    )


class IdentityResolver:
    """The api's PrincipalResolver: a bearer token, or the console cookie (with an Origin check)."""

    def __init__(self, deps: IdentityDeps) -> None:
        self._deps = deps

    async def __call__(self, request: Request) -> Principal | None:
        header = request.headers.get("authorization", "")
        scheme, _, token = header.partition(" ")
        if scheme.lower() == "bearer" and token:
            found = await sessions.resolve(self._deps, token.strip(), TokenKind.ACCESS)
            return to_principal(found) if found else None
        cookie = request.cookies.get(CONSOLE_COOKIE)
        if cookie:
            if request.method not in _SAFE_METHODS:
                check_origin(request, self._deps.config.web_origin)
            found = await sessions.resolve(self._deps, cookie, TokenKind.CONSOLE)
            return to_principal(found) if found else None
        return None


def check_origin(request: Request, expected: str) -> None:
    """CSRF: a cookie-authenticated write must come from the console's own origin."""
    if request.headers.get("origin", "").rstrip("/") != expected:
        raise HTTPException(
            status.HTTP_403_FORBIDDEN, {"code": "bad_origin", "message": "cross-origin request"}
        )
