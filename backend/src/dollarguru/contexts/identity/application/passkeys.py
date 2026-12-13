"""Console passkeys (WebAuthn): login, enrolment from a fresh session, listing and removal
(docs/specs/M0.4.md §3.3)."""

from __future__ import annotations

import hashlib
from collections.abc import Mapping
from uuid import UUID

from dollarguru.contexts.identity.application.context import IdentityDeps, Tx
from dollarguru.contexts.identity.application.ports import NewPasskey, PasskeyView, ResolvedSession
from dollarguru.contexts.identity.application.sessions import (
    ConsoleToken,
    default_household,
    issue_console_session,
)
from dollarguru.contexts.identity.application.sign_in import issue_challenge
from dollarguru.contexts.identity.domain.errors import (
    InvalidCredentialsError,
    NotFoundError,
    SignCountRegressedError,
    StepUpRequiredError,
)
from dollarguru.contexts.identity.domain.household import clean_name


async def login_options(deps: IdentityDeps) -> dict[str, object]:
    issued = await issue_challenge(deps, "webauthn_login")
    return deps.passkeys.authentication_options(challenge=issued.challenge)


async def login(deps: IdentityDeps, credential: Mapping[str, object]) -> ConsoleToken:
    challenge = deps.passkeys.challenge_of(credential)
    now = deps.clock.now()
    consumed = await deps.lookup.consume_challenge(
        purpose="webauthn_login",
        challenge_hash=hashlib.sha256(challenge).digest(),
        binding_hash=None,
        now=now,
    )
    if consumed is None:
        raise InvalidCredentialsError("challenge is unknown, expired or already used")
    stored = await deps.lookup.passkey(deps.passkeys.credential_id_of(credential))
    if stored is None or stored.revoked:
        raise InvalidCredentialsError("unknown passkey")
    try:
        count = deps.passkeys.verify_authentication(
            credential,
            challenge=challenge,
            public_key=stored.public_key,
            sign_count=stored.sign_count,
        )
    except SignCountRegressedError:
        async with deps.scopes.user(stored.user_id) as tx:
            await tx.repo.revoke_passkey(stored.id, reason="sign_count_regressed", now=now)
            await tx.record.audit(
                actor=f"user:{stored.user_id}",
                action="auth.passkey_revoked",
                target_kind="webauthn_credential",
                target_id=str(stored.id),
                meta={"reason": "sign_count_regressed"},
            )
        raise
    async with deps.scopes.user(stored.user_id) as tx:
        await tx.repo.use_passkey(stored.id, count, now)
        token = await issue_console_session(
            deps,
            tx,
            user_id=stored.user_id,
            household_id=await default_household(tx, stored.user_id),
        )
        await tx.record.audit(
            actor=f"user:{stored.user_id}",
            action="auth.signed_in",
            target_kind="app_user",
            target_id=str(stored.user_id),
            meta={"method": "passkey", "passkey_id": str(stored.id)},
        )
    return token


def _require_step_up(deps: IdentityDeps, session: ResolvedSession) -> None:
    if session.kind != "console" or session.step_up_at is None:
        raise StepUpRequiredError("passkeys are added from the web console")
    if deps.clock.now() - session.step_up_at > deps.config.policy.step_up_ttl:
        raise StepUpRequiredError("sign in again to add a passkey")


async def enrol_options(deps: IdentityDeps, tx: Tx, session: ResolvedSession) -> dict[str, object]:
    _require_step_up(deps, session)
    user = await tx.repo.user(session.user_id)
    issued = await issue_challenge(deps, "webauthn_register", user_id=session.user_id)
    label = user.display_name or user.email or "DollarGuru user"
    return deps.passkeys.registration_options(
        challenge=issued.challenge,
        user_id=session.user_id,
        user_name=user.email or label,
        display_name=label,
        exclude=await tx.repo.passkey_credential_ids(),
    )


async def enrol(
    deps: IdentityDeps,
    tx: Tx,
    session: ResolvedSession,
    credential: Mapping[str, object],
    name: str,
) -> PasskeyView:
    _require_step_up(deps, session)
    challenge = deps.passkeys.challenge_of(credential)
    now = deps.clock.now()
    consumed = await deps.lookup.consume_challenge(
        purpose="webauthn_register",
        challenge_hash=hashlib.sha256(challenge).digest(),
        binding_hash=None,
        now=now,
    )
    if consumed is None or consumed.user_id != session.user_id:
        raise InvalidCredentialsError("challenge is unknown, expired, used or someone else's")
    verified = deps.passkeys.verify_registration(credential, challenge=challenge)
    passkey_id = deps.ids.new()
    await tx.repo.add_passkey(
        NewPasskey(
            id=passkey_id,
            user_id=session.user_id,
            credential_id=verified.credential_id,
            public_key=verified.public_key,
            sign_count=verified.sign_count,
            transports=verified.transports,
            aaguid=verified.aaguid,
            backed_up=verified.backed_up,
            name=clean_name(name, "name")[:100],
            now=now,
        )
    )
    await tx.record.audit(
        actor=f"user:{session.user_id}",
        action="auth.passkey_added",
        target_kind="webauthn_credential",
        target_id=str(passkey_id),
    )
    return next(p for p in await tx.repo.passkeys() if p.id == passkey_id)


async def list_passkeys(tx: Tx) -> list[PasskeyView]:
    return await tx.repo.passkeys()


async def remove_passkey(deps: IdentityDeps, tx: Tx, *, user_id: UUID, passkey_id: UUID) -> None:
    if not await tx.repo.revoke_passkey(passkey_id, reason="removed_by_user", now=deps.clock.now()):
        raise NotFoundError("no such passkey")
    await tx.record.audit(
        actor=f"user:{user_id}",
        action="auth.passkey_revoked",
        target_kind="webauthn_credential",
        target_id=str(passkey_id),
        meta={"reason": "removed_by_user"},
    )
