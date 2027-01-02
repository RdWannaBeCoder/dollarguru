"""Ports the identity application layer needs; infrastructure implements them.

Two database roles are involved (docs/specs/M0.4.md §4.3): `AuthLookup` runs as `dg_auth` and
answers only the questions asked before a user is known; `IdentityRepository` runs as `dg_app`
inside a user or household scope, under normal row-level security.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date, datetime
from typing import Protocol
from uuid import UUID

from dollarguru.contexts.identity.domain.attest import KeyKind
from dollarguru.contexts.identity.domain.household import ConsentKind, Relationship
from dollarguru.contexts.identity.domain.roles import Role

# ───────────── rows


@dataclass(frozen=True, slots=True)
class Challenge:
    id: UUID
    purpose: str
    user_id: UUID | None


@dataclass(frozen=True, slots=True)
class UserRef:
    id: UUID
    disabled: bool


@dataclass(frozen=True, slots=True)
class ResolvedSession:
    session_id: UUID
    user_id: UUID
    household_id: UUID | None
    role: Role | None
    kind: str
    device_id: UUID | None
    step_up_at: datetime | None
    last_seen_at: datetime
    passkey_at: datetime | None = None  # console: last passkey assertion (M0.8 ops step-up)


@dataclass(frozen=True, slots=True)
class RefreshRow:
    session_id: UUID
    user_id: UUID
    family_id: UUID
    household_id: UUID | None
    device_id: UUID
    refresh_expires_at: datetime
    absolute_expires_at: datetime
    rotated_at: datetime | None
    revoked_at: datetime | None
    child_id: UUID | None
    child_revoked: bool
    user_disabled: bool
    device_public_key: bytes
    device_key_kind: KeyKind
    device_sign_count: int
    device_revoked: bool


@dataclass(frozen=True, slots=True)
class PasskeyRow:
    id: UUID
    user_id: UUID
    credential_id: bytes
    public_key: bytes
    sign_count: int
    revoked: bool


@dataclass(frozen=True, slots=True)
class NewSession:
    id: UUID
    user_id: UUID
    kind: str
    device_id: UUID | None
    household_id: UUID | None
    family_id: UUID
    parent_id: UUID | None
    access_hash: bytes
    access_expires_at: datetime
    refresh_hash: bytes | None
    refresh_expires_at: datetime | None
    absolute_expires_at: datetime
    step_up_at: datetime | None
    now: datetime
    passkey_at: datetime | None = None


@dataclass(frozen=True, slots=True)
class NewDevice:
    id: UUID
    user_id: UUID
    key_id: bytes
    public_key: bytes
    key_kind: KeyKind
    sign_count: int
    name: str
    platform: str
    now: datetime


@dataclass(frozen=True, slots=True)
class DeviceView:
    id: UUID
    name: str
    platform: str
    key_kind: KeyKind
    created_at: datetime
    last_seen_at: datetime
    revoked_at: datetime | None


@dataclass(frozen=True, slots=True)
class UserView:
    id: UUID
    email: str | None
    display_name: str | None
    locale: str


@dataclass(frozen=True, slots=True)
class MembershipView:
    household_id: UUID
    household_name: str
    role: Role


@dataclass(frozen=True, slots=True)
class HouseholdView:
    id: UUID
    name: str
    base_currency: str
    home_jurisdiction: str
    created_at: datetime


@dataclass(frozen=True, slots=True)
class PersonView:
    id: UUID
    display_name: str
    birth_date: date | None
    relationship: Relationship
    is_tax_filer: bool
    user_id: UUID | None
    left_at: datetime | None = None  # once a member, no longer (M1.12)


@dataclass(frozen=True, slots=True)
class ConsentView:
    id: UUID
    person_id: UUID | None
    kind: ConsentKind
    granted_at: datetime
    revoked_at: datetime | None


@dataclass(frozen=True, slots=True)
class PasskeyView:
    id: UUID
    name: str
    created_at: datetime
    last_used_at: datetime | None
    backed_up: bool


@dataclass(frozen=True, slots=True)
class NewPasskey:
    id: UUID
    user_id: UUID
    credential_id: bytes
    public_key: bytes
    sign_count: int
    transports: tuple[str, ...]
    aaguid: UUID | None
    backed_up: bool
    name: str
    now: datetime


@dataclass(frozen=True, slots=True)
class AttestedKey:
    public_key: bytes  # SubjectPublicKeyInfo DER
    kind: KeyKind
    sign_count: int


@dataclass(frozen=True, slots=True)
class VerifiedPasskey:
    credential_id: bytes
    public_key: bytes
    sign_count: int
    aaguid: UUID | None
    backed_up: bool
    transports: tuple[str, ...]


# ───────────── verifiers


class AppleTokenVerifier(Protocol):
    async def verify(self, identity_token: str, audiences: frozenset[str]) -> Mapping[str, object]:
        """Check signature (RS256, Apple's JWKS), issuer and audience; return the claims.

        Raises InvalidCredentialsError. Time-based claims and the nonce are checked by the caller.
        """
        ...


class AppAttestVerifier(Protocol):
    def verify_attestation(
        self, attestation: bytes, *, key_id: bytes, challenge: bytes, now: datetime
    ) -> AttestedKey: ...

    def verify_assertion(
        self, assertion: bytes, *, client_data: bytes, public_key: bytes, previous_counter: int
    ) -> int:
        """Return the assertion's counter after checking signature, app id and increase."""
        ...

    def verify_software_signature(
        self, signature: bytes, *, client_data: bytes, public_key: bytes
    ) -> None:
        """Simulator devices (DG_ENV=dev only): plain ECDSA P-256 over the client data."""
        ...


class PasskeyVerifier(Protocol):
    def registration_options(
        self,
        *,
        challenge: bytes,
        user_id: UUID,
        user_name: str,
        display_name: str,
        exclude: list[bytes],
    ) -> dict[str, object]: ...

    def verify_registration(
        self, credential: Mapping[str, object], *, challenge: bytes
    ) -> VerifiedPasskey: ...

    def authentication_options(self, *, challenge: bytes) -> dict[str, object]: ...

    def verify_authentication(
        self,
        credential: Mapping[str, object],
        *,
        challenge: bytes,
        public_key: bytes,
        sign_count: int,
    ) -> int:
        """Return the new sign count. Raises InvalidCredentialsError, or SignCountRegressedError."""
        ...

    def challenge_of(self, credential: Mapping[str, object]) -> bytes:
        """The challenge inside the response's clientDataJSON (verified later)."""
        ...

    def credential_id_of(self, credential: Mapping[str, object]) -> bytes: ...


class RateLimiter(Protocol):
    def hit(self, key: str, *, limit: int, now: datetime) -> None:
        """Count one attempt for `key`; raise RateLimitedError past `limit` per window."""
        ...


# ───────────── persistence


@dataclass(frozen=True, slots=True)
class CodeRef:
    """What an entered code points to, before the person belongs to the household."""

    invitation_id: UUID
    household_id: UUID


@dataclass(frozen=True, slots=True)
class InvitationRow:
    id: UUID
    household_id: UUID
    household_name: str
    role: Role
    person_id: UUID | None
    display_name: str
    relationship: Relationship
    invited_by: UUID
    invited_by_name: str
    created_at: datetime
    expires_at: datetime
    claimed_by: UUID | None
    claimed_at: datetime | None
    match_number: str | None
    outcome: str | None


@dataclass(frozen=True, slots=True)
class NewInvitation:
    row: InvitationRow
    code_hash: bytes


@dataclass(frozen=True, slots=True)
class MemberRow:
    user_id: UUID
    person_id: UUID | None
    display_name: str
    role: Role
    joined_at: datetime


@dataclass(frozen=True, slots=True)
class LeftRow:
    person_id: UUID
    display_name: str
    left_at: datetime


@dataclass(frozen=True, slots=True)
class WithdrawnConsent:
    id: UUID
    kind: str
    person_id: UUID


class PeopleRepository(Protocol):
    """Members and invitations (M1.12), as dg_app in the caller's scope."""

    async def members(self) -> list[MemberRow]: ...
    async def lock_members(self) -> dict[UUID, Role]:
        """Everyone's role, held until the transaction ends."""
        ...

    async def left(self) -> list[LeftRow]: ...
    async def set_role(self, user_id: UUID, role: Role) -> None: ...
    async def end_membership(self, user_id: UUID, now: datetime) -> list[WithdrawnConsent]:
        """Access, consents and open invitations of this person end; their place stays."""
        ...

    async def place_of(self, user_id: UUID) -> UUID | None:
        """The person this login is, or was, in the household."""
        ...

    async def take_place(self, person_id: UUID, user_id: UUID) -> None: ...
    async def household_empty(self) -> bool: ...
    async def delete_household(self) -> None: ...

    async def add_invitation(self, new: NewInvitation) -> None: ...
    async def invitations(self) -> list[InvitationRow]:
        """The household's, newest first."""
        ...

    async def invitation(self, invitation_id: UUID) -> InvitationRow | None:
        """Locked until the transaction ends."""
        ...

    async def my_requests(self, user_id: UUID) -> list[InvitationRow]:
        """Invitations this login entered the code of, in any household."""
        ...

    async def claim(
        self,
        invitation_id: UUID,
        *,
        user_id: UUID,
        match_number: str,
        now: datetime,
        expires_at: datetime,
    ) -> None: ...

    async def close_invitation(
        self, invitation_id: UUID, *, outcome: str, by: UUID, now: datetime
    ) -> None: ...


class AuthLookup(Protocol):
    """Runs as dg_auth: the only questions asked before a user is known."""

    async def issue_challenge(
        self,
        *,
        id: UUID,
        purpose: str,
        challenge_hash: bytes,
        binding_hash: bytes | None,
        user_id: UUID | None,
        now: datetime,
        expires_at: datetime,
    ) -> None: ...

    async def consume_challenge(
        self, *, purpose: str, challenge_hash: bytes, binding_hash: bytes | None, now: datetime
    ) -> Challenge | None:
        """Atomically mark an unexpired, unconsumed challenge as used and return it."""
        ...

    async def user_by_apple_sub(self, sub: str) -> UserRef | None: ...

    async def resolve(
        self, access_hash: bytes, *, kind: str, now: datetime
    ) -> ResolvedSession | None:
        """A live session for this token: not rotated, revoked or expired; user and device ok."""
        ...

    async def touch(self, session_id: UUID, now: datetime) -> None: ...

    async def refresh_row(self, refresh_hash: bytes) -> RefreshRow | None: ...

    async def passkey(self, credential_id: bytes) -> PasskeyRow | None: ...

    async def invitation_by_code(
        self, code_hash: bytes, *, user_id: UUID, now: datetime
    ) -> CodeRef | None:
        """An open invitation nobody else has claimed."""
        ...

    async def purge(self, now: datetime) -> int:
        """Delete expired challenges and idempotency keys; return how many rows went."""
        ...


class IdentityRepository(PeopleRepository, Protocol):
    """Runs as dg_app inside a scope opened by the caller."""

    # console (M0.8)
    async def mark_passkey_step_up(self, session_id: UUID, now: datetime) -> None: ...

    async def is_operator(self, user_id: UUID) -> bool: ...

    # users
    async def create_user(
        self,
        *,
        id: UUID,
        apple_sub: str,
        email: str | None,
        display_name: str | None,
        now: datetime,
    ) -> bool:
        """Insert the user; False if a user with this Apple subject already exists."""
        ...

    async def user(self, user_id: UUID) -> UserView: ...
    async def fill_user_profile(
        self, user_id: UUID, *, email: str | None, display_name: str | None
    ) -> None:
        """Set email/display name only where they are still empty (Apple sends them once)."""
        ...

    # devices and sessions
    async def add_device(self, device: NewDevice) -> None: ...
    async def devices(self) -> list[DeviceView]: ...
    async def revoke_device(self, device_id: UUID, *, reason: str, now: datetime) -> bool:
        """Revoke the device and every live session on it; False if it was not active."""
        ...

    async def advance_device_counter(self, device_id: UUID, counter: int, now: datetime) -> bool:
        """Store a higher counter; False if another request already stored this or a higher one."""
        ...

    async def add_session(self, session: NewSession) -> None: ...
    async def lock_session(self, session_id: UUID) -> tuple[datetime | None, datetime | None]:
        """Lock the row; return (rotated_at, revoked_at)."""
        ...

    async def mark_rotated(self, session_id: UUID, now: datetime) -> None: ...
    async def revoke_session(self, session_id: UUID, *, reason: str, now: datetime) -> None: ...
    async def revoke_family(self, family_id: UUID, *, reason: str, now: datetime) -> int: ...
    async def select_household(self, session_id: UUID, household_id: UUID | None) -> None: ...

    # households
    async def memberships(self, user_id: UUID) -> list[MembershipView]: ...
    async def create_household(
        self, *, id: UUID, name: str, base_currency: str, home_jurisdiction: str, now: datetime
    ) -> None: ...
    async def add_membership(
        self, *, user_id: UUID, household_id: UUID, role: Role, now: datetime
    ) -> None: ...
    async def household(self) -> HouseholdView: ...
    async def rename_household(self, name: str) -> None: ...

    # persons
    async def add_person(
        self,
        *,
        id: UUID,
        household_id: UUID,
        display_name: str,
        birth_date: date | None,
        relationship: Relationship,
        is_tax_filer: bool,
        user_id: UUID | None,
    ) -> None: ...
    async def persons(self) -> list[PersonView]: ...
    async def person(self, person_id: UUID) -> PersonView | None: ...
    async def update_person(
        self,
        person_id: UUID,
        *,
        display_name: str,
        birth_date: date | None,
        is_tax_filer: bool,
    ) -> None: ...

    # consents
    async def consents(self) -> list[ConsentView]: ...
    async def consent(self, consent_id: UUID) -> ConsentView | None: ...
    async def add_consent(
        self,
        *,
        id: UUID,
        household_id: UUID,
        person_id: UUID | None,
        kind: ConsentKind,
        now: datetime,
    ) -> None: ...
    async def revoke_consent(self, consent_id: UUID, now: datetime) -> bool: ...

    # passkeys
    async def passkeys(self) -> list[PasskeyView]: ...
    async def passkey_credential_ids(self) -> list[bytes]: ...
    async def add_passkey(self, passkey: NewPasskey) -> None: ...
    async def use_passkey(self, passkey_id: UUID, sign_count: int, now: datetime) -> None: ...
    async def revoke_passkey(self, passkey_id: UUID, *, reason: str, now: datetime) -> bool: ...


class Recorder(Protocol):
    """Audit and outbox writes in the caller's transaction (platform audit, db outbox)."""

    async def audit(
        self,
        *,
        actor: str,
        action: str,
        target_kind: str | None = None,
        target_id: str | None = None,
        meta: Mapping[str, object] | None = None,
    ) -> None: ...

    async def event(
        self, *, aggregate: str, aggregate_id: UUID | None, type: str, payload: Mapping[str, object]
    ) -> None: ...
