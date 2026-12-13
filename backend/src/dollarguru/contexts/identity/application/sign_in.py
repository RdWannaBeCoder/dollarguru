"""Sign in with Apple, from the iPhone app (with an App Attest device key) and from the web
console (docs/specs/M0.4.md §3.1, §3.3)."""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from datetime import datetime
from uuid import UUID

from dollarguru.contexts.identity.application.context import IdentityDeps, Tx
from dollarguru.contexts.identity.application.ports import NewDevice
from dollarguru.contexts.identity.application.sessions import (
    ConsoleToken,
    TokenPair,
    default_household,
    issue_app_session,
    issue_console_session,
)
from dollarguru.contexts.identity.domain.apple import (
    AppleIdentity,
    check_identity_claims,
    nonce_for,
)
from dollarguru.contexts.identity.domain.attest import KeyKind
from dollarguru.contexts.identity.domain.errors import (
    AuthenticationError,
    DeviceAttestationError,
    InvalidCredentialsError,
    NotFoundError,
    PermissionDeniedError,
)
from dollarguru.contexts.identity.domain.household import clean_name

CHALLENGE_BYTES = 32


@dataclass(frozen=True, slots=True)
class IssuedChallenge:
    challenge: bytes
    expires_at: datetime


@dataclass(frozen=True, slots=True)
class DeviceRegistration:
    key_id: bytes
    attestation: bytes | None  # None only for a software (simulator) key in dev
    public_key: bytes | None  # software keys only: SubjectPublicKeyInfo DER
    name: str
    platform: str


@dataclass(frozen=True, slots=True)
class AppSignIn:
    tokens: TokenPair
    user_id: UUID
    device_id: UUID
    created_user: bool


async def issue_challenge(
    deps: IdentityDeps,
    purpose: str,
    *,
    user_id: UUID | None = None,
    binding: bytes | None = None,
) -> IssuedChallenge:
    challenge = deps.random_bytes(CHALLENGE_BYTES)
    now = deps.clock.now()
    expires = now + deps.config.policy.challenge_ttl
    await deps.lookup.issue_challenge(
        id=deps.ids.new(),
        purpose=purpose,
        challenge_hash=hashlib.sha256(challenge).digest(),
        binding_hash=hashlib.sha256(binding).digest() if binding is not None else None,
        user_id=user_id,
        now=now,
        expires_at=expires,
    )
    return IssuedChallenge(challenge, expires)


def _display_name(given: str | None, family: str | None) -> str | None:
    parts = [p for p in (given, family) if p and p.strip()]
    return clean_name(" ".join(parts), "name") if parts else None


async def _find_or_create_user(
    deps: IdentityDeps, identity: AppleIdentity, display_name: str | None
) -> tuple[UUID, bool]:
    existing = await deps.lookup.user_by_apple_sub(identity.sub)
    if existing is not None:
        if existing.disabled:
            raise AuthenticationError("user is disabled")
        async with deps.scopes.user(existing.id) as tx:
            await tx.repo.fill_user_profile(
                existing.id, email=identity.email, display_name=display_name
            )
        return existing.id, False
    user_id = deps.ids.new()
    async with deps.scopes.user(user_id) as tx:
        created = await tx.repo.create_user(
            id=user_id,
            apple_sub=identity.sub,
            email=identity.email,
            display_name=display_name,
            now=deps.clock.now(),
        )
        if created:
            await tx.record.audit(
                actor=f"user:{user_id}",
                action="auth.user_created",
                target_kind="app_user",
                target_id=str(user_id),
                meta={"method": "apple"},
            )
    if created:
        return user_id, True
    # Two first sign-ins raced and the other one created the user.
    again = await deps.lookup.user_by_apple_sub(identity.sub)
    if again is None or again.disabled:
        raise AuthenticationError("user could not be created")
    return again.id, False


def _attest_device(
    deps: IdentityDeps, device: DeviceRegistration, challenge: bytes
) -> tuple[bytes, KeyKind, int]:
    if device.attestation is not None:
        key = deps.attest.verify_attestation(
            device.attestation, key_id=device.key_id, challenge=challenge, now=deps.clock.now()
        )
        if key.kind is KeyKind.DEVELOPMENT and not deps.config.is_dev:
            raise DeviceAttestationError("development attestations are accepted only in dev")
        return key.public_key, key.kind, key.sign_count
    if not deps.config.is_dev or device.public_key is None:
        raise DeviceAttestationError("an App Attest attestation is required")
    if hashlib.sha256(device.public_key).digest() != device.key_id:
        raise DeviceAttestationError("software key id must be sha256 of the public key")
    return device.public_key, KeyKind.SOFTWARE, 0


async def sign_in_app(
    deps: IdentityDeps,
    *,
    identity_token: str,
    challenge: bytes,
    device: DeviceRegistration,
    given_name: str | None,
    family_name: str | None,
) -> AppSignIn:
    """The iPhone flow: verify Apple's token and the device key, then issue a token pair."""
    claims = await deps.apple.verify(identity_token, deps.config.app_audiences)
    now = deps.clock.now()
    identity = check_identity_claims(claims, now=now, expected_nonce=nonce_for(challenge))
    # Consume before attesting, so a challenge is single-use whatever happens next.
    consumed = await deps.lookup.consume_challenge(
        purpose="apple_sign_in",
        challenge_hash=hashlib.sha256(challenge).digest(),
        binding_hash=None,
        now=now,
    )
    if consumed is None:
        raise InvalidCredentialsError("challenge is unknown, expired or already used")
    public_key, kind, counter = _attest_device(deps, device, challenge)
    user_id, created = await _find_or_create_user(
        deps, identity, _display_name(given_name, family_name)
    )
    async with deps.scopes.user(user_id) as tx:
        device_id = deps.ids.new()
        await tx.repo.add_device(
            NewDevice(
                id=device_id,
                user_id=user_id,
                key_id=device.key_id,
                public_key=public_key,
                key_kind=kind,
                sign_count=counter,
                name=clean_name(device.name, "device name")[:100],
                platform=clean_name(device.platform, "platform")[:50],
                now=now,
            )
        )
        tokens = await issue_app_session(
            deps,
            tx,
            user_id=user_id,
            device_id=device_id,
            household_id=await default_household(tx, user_id),
        )
        await _audit_sign_in(tx, user_id, method="apple_app", device_id=device_id, kind=kind)
    return AppSignIn(tokens, user_id, device_id, created)


async def sign_in_web(
    deps: IdentityDeps,
    *,
    identity_token: str,
    state: str,
    state_cookie: str | None,
    given_name: str | None,
    family_name: str | None,
) -> ConsoleToken:
    """The console flow: Apple posts the identity token back with the state we issued."""
    if not deps.config.web_audiences:
        raise AuthenticationError("web sign-in is not configured")
    if state_cookie is None or state != state_cookie:
        raise InvalidCredentialsError("sign-in state does not match")
    claims = await deps.apple.verify(identity_token, deps.config.web_audiences)
    nonce = claims.get("nonce")
    if not isinstance(nonce, str) or len(nonce) != 64:  # noqa: PLR2004 - hex sha256
        raise InvalidCredentialsError("identity token has no nonce")
    try:
        challenge_hash = bytes.fromhex(nonce)
    except ValueError:
        raise InvalidCredentialsError("identity token nonce is not hex") from None
    now = deps.clock.now()
    identity = check_identity_claims(claims, now=now, expected_nonce=nonce)
    consumed = await deps.lookup.consume_challenge(
        purpose="apple_web_sign_in",
        challenge_hash=challenge_hash,
        binding_hash=hashlib.sha256(state.encode()).digest(),
        now=now,
    )
    if consumed is None:
        raise InvalidCredentialsError("challenge is unknown, expired or already used")
    user_id, _ = await _find_or_create_user(deps, identity, _display_name(given_name, family_name))
    async with deps.scopes.user(user_id) as tx:
        token = await issue_console_session(
            deps, tx, user_id=user_id, household_id=await default_household(tx, user_id)
        )
        await _audit_sign_in(tx, user_id, method="apple_web", device_id=None, kind=None)
    return token


async def dev_sign_in(deps: IdentityDeps, *, apple_sub: str, public_key: bytes) -> AppSignIn:
    """`cli dev-token`: sign an existing seeded user in on a software device, without Apple.

    Only when DG_ENV=dev. Never creates a user, so it works only once the Rivera seed is loaded.
    """
    if not deps.config.is_dev:
        raise PermissionDeniedError("dev tokens exist only when DG_ENV=dev")
    user = await deps.lookup.user_by_apple_sub(apple_sub)
    if user is None or user.disabled:
        raise NotFoundError("no such seeded user; load the Rivera household first (make dev)")
    now = deps.clock.now()
    async with deps.scopes.user(user.id) as tx:
        device_id = deps.ids.new()
        await tx.repo.add_device(
            NewDevice(
                id=device_id,
                user_id=user.id,
                key_id=hashlib.sha256(public_key).digest(),
                public_key=public_key,
                key_kind=KeyKind.SOFTWARE,
                sign_count=0,
                name="dev-token",
                platform="cli",
                now=now,
            )
        )
        tokens = await issue_app_session(
            deps, tx, user_id=user.id, device_id=device_id,
            household_id=await default_household(tx, user.id),
        )  # fmt: skip
        await _audit_sign_in(
            tx, user.id, method="dev_token", device_id=device_id, kind=KeyKind.SOFTWARE
        )
    return AppSignIn(tokens, user.id, device_id, created_user=False)


async def _audit_sign_in(
    tx: Tx, user_id: UUID, *, method: str, device_id: UUID | None, kind: KeyKind | None
) -> None:
    meta: dict[str, object] = {"method": method}
    if device_id is not None:
        meta["device_id"] = str(device_id)
    if kind is not None:
        meta["key_kind"] = kind.value
    await tx.record.audit(
        actor=f"user:{user_id}",
        action="auth.signed_in",
        target_kind="app_user",
        target_id=str(user_id),
        meta=meta,
    )
