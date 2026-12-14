"""Sessions: issuing token pairs, resolving them, refresh rotation, sign-out and revocation
(docs/specs/M0.4.md §4.2)."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from uuid import UUID

from dollarguru.contexts.identity.application.context import IdentityDeps, Tx
from dollarguru.contexts.identity.application.ports import (
    DeviceView,
    NewSession,
    RefreshRow,
    ResolvedSession,
)
from dollarguru.contexts.identity.domain.attest import KeyKind
from dollarguru.contexts.identity.domain.errors import (
    AuthenticationError,
    DeviceAttestationError,
    InvalidCredentialsError,
    NotFoundError,
    RefreshReusedError,
    TokenExpiredError,
)
from dollarguru.contexts.identity.domain.tokens import (
    TOKEN_BYTES,
    RefreshOutcome,
    StoredRefresh,
    TokenKind,
    decide_refresh,
    encode_token,
    parse_token,
    refresh_client_data,
    timestamp_fresh,
)

TOUCH_EVERY_SECONDS = 60


@dataclass(frozen=True, slots=True)
class TokenPair:
    access_token: str
    access_expires_at: datetime
    refresh_token: str
    refresh_expires_at: datetime
    session_id: UUID


@dataclass(frozen=True, slots=True)
class ConsoleToken:
    token: str
    expires_at: datetime
    session_id: UUID


def _new_token(deps: IdentityDeps, kind: TokenKind) -> str:
    return encode_token(kind, deps.random_bytes(TOKEN_BYTES))


async def issue_app_session(
    deps: IdentityDeps,
    tx: Tx,
    *,
    user_id: UUID,
    device_id: UUID,
    household_id: UUID | None,
    family_id: UUID | None = None,
    parent_id: UUID | None = None,
    absolute_expires_at: datetime | None = None,
) -> TokenPair:
    now = deps.clock.now()
    policy = deps.config.policy
    absolute = absolute_expires_at or now + policy.refresh_absolute_ttl
    access, refresh = _new_token(deps, TokenKind.ACCESS), _new_token(deps, TokenKind.REFRESH)
    session_id = deps.ids.new()
    access_exp = policy.access_expiry(now, absolute)
    refresh_exp = policy.refresh_expiry(now, absolute)
    await tx.repo.add_session(
        NewSession(
            id=session_id,
            user_id=user_id,
            kind="app",
            device_id=device_id,
            household_id=household_id,
            family_id=family_id or session_id,
            parent_id=parent_id,
            access_hash=parse_token(access, TokenKind.ACCESS),
            access_expires_at=access_exp,
            refresh_hash=parse_token(refresh, TokenKind.REFRESH),
            refresh_expires_at=refresh_exp,
            absolute_expires_at=absolute,
            step_up_at=None,
            now=now,
        )
    )
    return TokenPair(access, access_exp, refresh, refresh_exp, session_id)


async def issue_console_session(
    deps: IdentityDeps,
    tx: Tx,
    *,
    user_id: UUID,
    household_id: UUID | None,
    via_passkey: bool = False,
) -> ConsoleToken:
    now = deps.clock.now()
    token = _new_token(deps, TokenKind.CONSOLE)
    session_id = deps.ids.new()
    expires = deps.config.policy.console_expiry(now)
    await tx.repo.add_session(
        NewSession(
            id=session_id,
            user_id=user_id,
            kind="console",
            device_id=None,
            household_id=household_id,
            family_id=session_id,
            parent_id=None,
            access_hash=parse_token(token, TokenKind.CONSOLE),
            access_expires_at=expires,
            refresh_hash=None,
            refresh_expires_at=None,
            absolute_expires_at=expires,
            step_up_at=now,  # a console session always starts from a fresh sign-in
            now=now,
            passkey_at=now if via_passkey else None,
        )
    )
    return ConsoleToken(token, expires, session_id)


async def default_household(tx: Tx, user_id: UUID) -> UUID | None:
    """With exactly one membership, sessions select it; otherwise the user picks."""
    memberships = await tx.repo.memberships(user_id)
    return memberships[0].household_id if len(memberships) == 1 else None


async def resolve(deps: IdentityDeps, raw: str, kind: TokenKind) -> ResolvedSession | None:
    """The live session behind a bearer token or console cookie, or None."""
    try:
        digest = parse_token(raw, kind)
    except InvalidCredentialsError:
        return None
    now = deps.clock.now()
    found = await deps.lookup.resolve(
        digest, kind="console" if kind is TokenKind.CONSOLE else "app", now=now
    )
    if found is None:
        return None
    if kind is TokenKind.CONSOLE and now - found.last_seen_at > deps.config.policy.console_idle_ttl:
        return None
    if (now - found.last_seen_at).total_seconds() >= TOUCH_EVERY_SECONDS:
        await deps.lookup.touch(found.session_id, now)
    return found


def _check_possession(
    deps: IdentityDeps, row: RefreshRow, *, refresh_token: str, timestamp: datetime, proof: bytes
) -> int | None:
    """Verify the device's signature over this refresh. Returns the new App Attest counter."""
    now = deps.clock.now()
    if not timestamp_fresh(timestamp, now, deps.config.policy):
        raise InvalidCredentialsError("refresh timestamp is outside the allowed window")
    client_data = refresh_client_data(str(row.device_id), refresh_token, timestamp)
    if row.device_key_kind is KeyKind.SOFTWARE:
        if not deps.config.is_dev:
            raise DeviceAttestationError("software device keys are accepted only in dev")
        deps.attest.verify_software_signature(
            proof, client_data=client_data, public_key=row.device_public_key
        )
        return None
    return deps.attest.verify_assertion(
        proof,
        client_data=client_data,
        public_key=row.device_public_key,
        previous_counter=row.device_sign_count,
    )


async def refresh(
    deps: IdentityDeps,
    *,
    refresh_token: str,
    device_id: UUID,
    timestamp: datetime,
    proof: bytes,
) -> TokenPair:
    digest = parse_token(refresh_token, TokenKind.REFRESH)
    row = await deps.lookup.refresh_row(digest)
    if row is None or row.device_id != device_id:
        raise InvalidCredentialsError("unknown refresh token")
    if row.user_disabled or row.device_revoked:
        raise AuthenticationError("user or device is disabled")
    now = deps.clock.now()
    policy = deps.config.policy
    outcome = decide_refresh(
        StoredRefresh(
            row.refresh_expires_at,
            row.absolute_expires_at,
            row.rotated_at,
            row.revoked_at,
            row.child_revoked,
        ),
        now,
        policy,
    )
    if outcome is RefreshOutcome.REVOKED:
        raise AuthenticationError("session was revoked")
    if outcome is RefreshOutcome.EXPIRED:
        raise TokenExpiredError("refresh token expired")
    if outcome is RefreshOutcome.REUSE:
        await _revoke_family_for_reuse(deps, row, now)
        raise RefreshReusedError("refresh token was already used")
    try:
        counter = _check_possession(
            deps, row, refresh_token=refresh_token, timestamp=timestamp, proof=proof
        )
    except DeviceAttestationError:
        await _revoke_device(deps, row, reason="assertion_failed")
        raise

    async with deps.scopes.user(row.user_id) as tx:
        rotated_at, revoked_at = await tx.repo.lock_session(row.session_id)
        if revoked_at is not None:
            raise AuthenticationError("session was revoked")
        if counter is not None and not await tx.repo.advance_device_counter(
            row.device_id, counter, now
        ):
            raise InvalidCredentialsError("assertion counter was already used")
        if rotated_at is None:
            await tx.repo.mark_rotated(row.session_id, now)
        elif outcome is RefreshOutcome.RETRY and row.child_id is not None:
            # Lost response: the pair issued a moment ago never reached the app.
            await tx.repo.revoke_session(row.child_id, reason="superseded", now=now)
        else:  # a concurrent refresh rotated it between lookup and lock
            raise InvalidCredentialsError("refresh token was rotated concurrently")
        return await issue_app_session(
            deps,
            tx,
            user_id=row.user_id,
            device_id=row.device_id,
            household_id=row.household_id,
            family_id=row.family_id,
            parent_id=row.session_id,
            absolute_expires_at=row.absolute_expires_at,
        )


async def _revoke_family_for_reuse(deps: IdentityDeps, row: RefreshRow, now: datetime) -> None:
    async with deps.scopes.user(row.user_id) as tx:
        count = await tx.repo.revoke_family(row.family_id, reason="refresh_reuse", now=now)
        await tx.record.audit(
            actor=f"user:{row.user_id}",
            action="auth.refresh_reuse",
            target_kind="auth_session_family",
            target_id=str(row.family_id),
            meta={"sessions_revoked": count, "device_id": str(row.device_id)},
        )


async def _revoke_device(deps: IdentityDeps, row: RefreshRow, *, reason: str) -> None:
    async with deps.scopes.user(row.user_id) as tx:
        await tx.repo.revoke_device(row.device_id, reason=reason, now=deps.clock.now())
        await tx.record.audit(
            actor=f"user:{row.user_id}",
            action="auth.device_revoked",
            target_kind="auth_device",
            target_id=str(row.device_id),
            meta={"reason": reason},
        )


async def sign_out(deps: IdentityDeps, *, user_id: UUID, session: ResolvedSession) -> None:
    now = deps.clock.now()
    async with deps.scopes.user(user_id) as tx:
        if session.kind == "app" and session.device_id is not None:
            await tx.repo.revoke_device(session.device_id, reason="signed_out", now=now)
        else:
            await tx.repo.revoke_session(session.session_id, reason="signed_out", now=now)
        await tx.record.audit(
            actor=f"user:{user_id}",
            action="auth.signed_out",
            target_kind="auth_session",
            target_id=str(session.session_id),
            meta={"kind": session.kind},
        )


async def list_devices(tx: Tx) -> list[DeviceView]:
    return await tx.repo.devices()


async def revoke_device(deps: IdentityDeps, tx: Tx, *, user_id: UUID, device_id: UUID) -> None:
    if not await tx.repo.revoke_device(device_id, reason="revoked_by_user", now=deps.clock.now()):
        raise NotFoundError("no such active device")
    await tx.record.audit(
        actor=f"user:{user_id}",
        action="auth.device_revoked",
        target_kind="auth_device",
        target_id=str(device_id),
        meta={"reason": "revoked_by_user"},
    )


async def select_household(tx: Tx, *, user_id: UUID, session_id: UUID, household_id: UUID) -> None:
    if household_id not in {m.household_id for m in await tx.repo.memberships(user_id)}:
        raise NotFoundError("not a member of that household")
    await tx.repo.select_household(session_id, household_id)
