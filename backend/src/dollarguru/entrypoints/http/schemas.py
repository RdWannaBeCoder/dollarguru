"""Request and response models of the identity API. Binary values travel as base64url."""

from __future__ import annotations

import base64
import binascii
from datetime import date, datetime
from typing import Annotated, Literal
from uuid import UUID

from pydantic import BaseModel, BeforeValidator, ConfigDict, Field, PlainSerializer

from dollarguru.contexts.identity.application.households import ClaudeConsent, Me
from dollarguru.contexts.identity.application.ports import (
    ConsentView,
    DeviceView,
    HouseholdView,
    PasskeyView,
    PersonView,
)
from dollarguru.contexts.identity.domain.errors import InvalidInputError
from dollarguru.contexts.identity.domain.household import ConsentKind, Relationship


def b64url_decode(value: object) -> bytes:
    if isinstance(value, bytes):
        return value
    if not isinstance(value, str):
        raise ValueError("expected a base64url string")
    try:
        return base64.urlsafe_b64decode(value + "=" * (-len(value) % 4))
    except binascii.Error, ValueError:
        raise ValueError("not base64url") from None


def b64url_encode(value: bytes) -> str:
    return base64.urlsafe_b64encode(value).rstrip(b"=").decode("ascii")


B64 = Annotated[
    bytes,
    BeforeValidator(b64url_decode),
    PlainSerializer(b64url_encode, return_type=str),
    Field(json_schema_extra={"type": "string", "format": "base64url"}),
]


class Model(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class Problem(Model):
    code: str
    message: str


# ───────────── auth


class ChallengeRequest(Model):
    purpose: Literal["apple_sign_in"] = "apple_sign_in"


class ChallengeResponse(Model):
    challenge: B64 = Field(description="Pass sha256(challenge) to Apple as the nonce, hex-encoded")
    expires_at: datetime


class DeviceIn(Model):
    key_id: B64 = Field(description="App Attest key id (sha256 of the key)")
    attestation: B64 | None = Field(
        None, description="attestKey() result; omitted only for a simulator key in dev"
    )
    public_key: B64 | None = Field(default=None, description="Simulator only: P-256 SPKI DER")
    name: str = Field(min_length=1, max_length=100)
    platform: str = Field(min_length=1, max_length=50)


class AppleSignInRequest(Model):
    identity_token: str = Field(min_length=20, max_length=8192)
    challenge: B64
    device: DeviceIn
    given_name: str | None = Field(default=None, max_length=100)
    family_name: str | None = Field(default=None, max_length=100)


class RefreshRequest(Model):
    refresh_token: str = Field(min_length=10, max_length=100)
    device_id: UUID
    timestamp: datetime
    assertion: B64 = Field(description="App Attest assertion over the refresh client data")


class UserOut(Model):
    id: UUID
    email: str | None
    display_name: str | None
    locale: str


class MembershipOut(Model):
    household_id: UUID
    household_name: str
    role: str


class MeOut(Model):
    user: UserOut
    memberships: list[MembershipOut]
    current_household_id: UUID | None
    next: Literal["create_or_join_household", "select_household"] | None

    @classmethod
    def of(cls, me: Me) -> MeOut:
        u = me.user
        return cls(
            user=UserOut(id=u.id, email=u.email, display_name=u.display_name, locale=u.locale),
            memberships=[
                MembershipOut(
                    household_id=m.household_id, household_name=m.household_name, role=m.role.value
                )
                for m in me.memberships
            ],
            current_household_id=me.current_household_id,
            next=me.next_step,  # pyright: ignore[reportArgumentType]
        )


class TokenResponse(Model):
    token_type: Literal["Bearer"] = "Bearer"  # noqa: S105 - the scheme name, not a secret
    access_token: str
    access_expires_at: datetime
    refresh_token: str
    refresh_expires_at: datetime
    device_id: UUID | None = None
    me: MeOut | None = None


class SelectHouseholdRequest(Model):
    household_id: UUID


class DeviceOut(Model):
    id: UUID
    name: str
    platform: str
    key_kind: str
    created_at: datetime
    last_seen_at: datetime
    revoked_at: datetime | None

    @classmethod
    def of(cls, d: DeviceView) -> DeviceOut:
        return cls(
            id=d.id,
            name=d.name,
            platform=d.platform,
            key_kind=d.key_kind.value,
            created_at=d.created_at,
            last_seen_at=d.last_seen_at,
            revoked_at=d.revoked_at,
        )


# ───────────── households


class MeIn(Model):
    display_name: str | None = Field(default=None, min_length=1, max_length=200)
    birth_date: date | None = None


class HouseholdCreate(Model):
    name: str = Field(min_length=1, max_length=200)
    base_currency: str = Field("CAD", pattern="^[A-Z]{3}$")
    home_jurisdiction: str = Field("CA-ON", pattern="^[A-Z]{2}-[A-Z]{2}$")
    me: MeIn = Field(default_factory=MeIn)


class HouseholdPatch(Model):
    name: str = Field(min_length=1, max_length=200)


class HouseholdOut(Model):
    id: UUID
    name: str
    base_currency: str
    home_jurisdiction: str
    created_at: datetime

    @classmethod
    def of(cls, h: HouseholdView) -> HouseholdOut:
        return cls(
            id=h.id,
            name=h.name,
            base_currency=h.base_currency,
            home_jurisdiction=h.home_jurisdiction,
            created_at=h.created_at,
        )


class PersonCreate(Model):
    display_name: str = Field(min_length=1, max_length=200)
    birth_date: date | None = None
    relationship: Literal["partner", "child", "other"]
    is_tax_filer: bool = False


class PersonPatch(Model):
    """Only the fields sent change. Send `birth_date: null` to clear it."""

    display_name: str | None = Field(default=None, min_length=1, max_length=200)
    birth_date: date | None = None
    is_tax_filer: bool | None = None


class PersonOut(Model):
    id: UUID
    display_name: str
    birth_date: date | None
    relationship: Relationship
    is_tax_filer: bool
    user_id: UUID | None

    @classmethod
    def of(cls, p: PersonView) -> PersonOut:
        return cls(
            id=p.id,
            display_name=p.display_name,
            birth_date=p.birth_date,
            relationship=p.relationship,
            is_tax_filer=p.is_tax_filer,
            user_id=p.user_id,
        )


class ConsentCreate(Model):
    person_id: UUID | None = None
    kind: Literal["account_access", "ai_access", "ai_memory", "email_ingest"]


class ConsentOut(Model):
    id: UUID
    person_id: UUID | None
    # A closed list since 0.2.0, so a client may fail on a value it doesn't know. Consent kinds
    # added later get their own endpoints instead.
    kind: Literal["account_access", "ai_access", "ai_memory", "email_ingest", "advisor_share"]
    granted_at: datetime
    revoked_at: datetime | None

    @classmethod
    def of(cls, c: ConsentView) -> ConsentOut:
        if c.kind is ConsentKind.LLM_CATEGORIZATION:
            raise InvalidInputError("use /v1/consents/claude-categories for this consent")
        return cls(
            id=c.id,
            person_id=c.person_id,
            kind=c.kind.value,
            granted_at=c.granted_at,
            revoked_at=c.revoked_at,
        )


class ClaudeConsentIn(Model):
    agreed: bool


class ClaudeConsentPerson(Model):
    person_id: UUID
    display_name: str
    agreed_at: datetime | None


class ClaudeConsentOut(Model):
    """Who agreed that Claude may be asked about shop names nothing else recognizes."""

    agreed: bool = Field(description="Whether the caller agreed")
    everyone_agreed: bool = Field(
        description="Everyone with a sign-in agreed. Until then, only accounts whose owners all "
        "agreed are included"
    )
    people: list[ClaudeConsentPerson] = Field(description="Everyone with a sign-in")

    @classmethod
    def of(cls, people: list[ClaudeConsent]) -> ClaudeConsentOut:
        return cls(
            agreed=any(p.is_caller and p.agreed_at is not None for p in people),
            everyone_agreed=bool(people) and all(p.agreed_at is not None for p in people),
            people=[
                ClaudeConsentPerson(
                    person_id=p.person_id, display_name=p.display_name, agreed_at=p.agreed_at
                )
                for p in people
            ],
        )


# ───────────── console


class CredentialIn(Model):
    """A PublicKeyCredential serialised with base64url fields (the WebAuthn JSON form)."""

    model_config = ConfigDict(extra="forbid", frozen=True)
    credential: dict[str, object]
    name: str | None = Field(default=None, min_length=1, max_length=100)


class PasskeyOut(Model):
    id: UUID
    name: str
    created_at: datetime
    last_used_at: datetime | None
    backed_up: bool

    @classmethod
    def of(cls, p: PasskeyView) -> PasskeyOut:
        return cls(
            id=p.id,
            name=p.name,
            created_at=p.created_at,
            last_used_at=p.last_used_at,
            backed_up=p.backed_up,
        )


class ConsoleSession(Model):
    expires_at: datetime
