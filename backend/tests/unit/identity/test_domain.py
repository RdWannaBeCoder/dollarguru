"""Identity domain rules: tokens, rotation, roles, households, consents, Apple claims, App Attest
authenticator data (docs/specs/M0.4.md)."""

from __future__ import annotations

import hashlib
import struct
from datetime import UTC, date, datetime, timedelta

import pytest

from dollarguru.contexts.identity.domain import apple, attest, household, roles, tokens
from dollarguru.contexts.identity.domain.errors import (
    ConsentActiveError,
    DeviceAttestationError,
    HouseholdLimitError,
    InvalidCredentialsError,
    InvalidInputError,
    PermissionDeniedError,
    SignupPausedError,
    TokenExpiredError,
)

NOW = datetime(2026, 12, 13, 15, tzinfo=UTC)
POLICY = tokens.SessionPolicy()


class TestTokens:
    def test_round_trip_and_prefix(self) -> None:
        raw = tokens.encode_token(tokens.TokenKind.ACCESS, b"\x01" * 32)
        assert raw.startswith("dga_")
        assert len(raw) == 4 + 43
        assert (
            tokens.parse_token(raw, tokens.TokenKind.ACCESS)
            == hashlib.sha256(raw.encode()).digest()
        )

    def test_entropy_must_be_32_bytes(self) -> None:
        with pytest.raises(InvalidInputError):
            tokens.encode_token(tokens.TokenKind.ACCESS, b"short")

    @pytest.mark.parametrize(
        "raw",
        ["", "dgr_" + "A" * 43, "dga_" + "A" * 42, "dga_" + "!" * 43, "dga_" + "!" * 42 + "A"],
    )
    def test_malformed_tokens_are_refused(self, raw: str) -> None:
        with pytest.raises(InvalidCredentialsError):
            tokens.parse_token(raw, tokens.TokenKind.ACCESS)

    def test_lifetimes_are_capped_by_the_absolute_expiry(self) -> None:
        absolute = NOW + timedelta(minutes=5)
        assert POLICY.access_expiry(NOW, absolute) == absolute
        assert POLICY.refresh_expiry(NOW, absolute) == absolute
        assert POLICY.access_expiry(NOW, NOW + timedelta(days=1)) == NOW + timedelta(minutes=15)
        assert POLICY.console_expiry(NOW) == NOW + timedelta(hours=12)


def stored(**changes: object) -> tokens.StoredRefresh:
    base: dict[str, object] = {
        "refresh_expires_at": NOW + timedelta(days=30),
        "absolute_expires_at": NOW + timedelta(days=180),
        "rotated_at": None,
        "revoked_at": None,
        "child_revoked": False,
    }
    base.update(changes)
    return tokens.StoredRefresh(**base)  # type: ignore[arg-type]


class TestRefreshDecision:
    def test_rotate(self) -> None:
        assert tokens.decide_refresh(stored(), NOW, POLICY) is tokens.RefreshOutcome.ROTATE

    def test_revoked_wins(self) -> None:
        row = stored(revoked_at=NOW, rotated_at=NOW)
        assert tokens.decide_refresh(row, NOW, POLICY) is tokens.RefreshOutcome.REVOKED

    def test_retry_inside_grace(self) -> None:
        row = stored(rotated_at=NOW - timedelta(seconds=5))
        assert tokens.decide_refresh(row, NOW, POLICY) is tokens.RefreshOutcome.RETRY

    def test_reuse_after_grace_or_after_a_superseded_child(self) -> None:
        late = stored(rotated_at=NOW - timedelta(seconds=11))
        assert tokens.decide_refresh(late, NOW, POLICY) is tokens.RefreshOutcome.REUSE
        twice = stored(rotated_at=NOW - timedelta(seconds=1), child_revoked=True)
        assert tokens.decide_refresh(twice, NOW, POLICY) is tokens.RefreshOutcome.REUSE

    def test_expired_idle_and_absolute(self) -> None:
        idle = stored(refresh_expires_at=NOW)
        absolute = stored(absolute_expires_at=NOW - timedelta(seconds=1))
        assert tokens.decide_refresh(idle, NOW, POLICY) is tokens.RefreshOutcome.EXPIRED
        assert tokens.decide_refresh(absolute, NOW, POLICY) is tokens.RefreshOutcome.EXPIRED

    def test_client_data_and_freshness(self) -> None:
        data = tokens.refresh_client_data("dev-1", "dgr_x", NOW)
        digest = hashlib.sha256(b"dgr_x").hexdigest()
        assert data == f"dg-refresh-v1|dev-1|{digest}|2026-12-13T15:00:00+00:00".encode()
        assert tokens.timestamp_fresh(NOW + timedelta(seconds=120), NOW, POLICY)
        assert not tokens.timestamp_fresh(NOW - timedelta(seconds=121), NOW, POLICY)


class TestRoles:
    def test_owner_may_do_everything(self) -> None:
        for permission in roles.Permission:
            assert roles.allows(roles.Role.OWNER, permission)

    @pytest.mark.parametrize("role", [roles.Role.ADULT, roles.Role.VIEWER])
    def test_members_read_but_do_not_manage(self, role: roles.Role) -> None:
        assert roles.allows(role, roles.Permission.HOUSEHOLD_READ)
        with pytest.raises(PermissionDeniedError):
            roles.require(role, roles.Permission.PERSONS_MANAGE)

    def test_advisors_and_non_members_get_nothing(self) -> None:
        with pytest.raises(PermissionDeniedError):
            roles.require(roles.Role.ADVISOR, roles.Permission.HOUSEHOLD_READ)
        with pytest.raises(PermissionDeniedError):
            roles.require(None, roles.Permission.HOUSEHOLD_READ)

    def test_require_passes_for_a_granted_permission(self) -> None:
        roles.require(roles.Role.OWNER, roles.Permission.PERSONS_MANAGE)


class TestHousehold:
    def test_names_are_trimmed_and_bounded(self) -> None:
        assert household.clean_name("  Rivera   household ") == "Rivera household"
        for bad in ("   ", "x" * 201):
            with pytest.raises(InvalidInputError):
                household.clean_name(bad)

    def test_birth_dates(self) -> None:
        today = date(2026, 12, 13)
        assert household.check_birth_date(None, today) is None
        assert household.check_birth_date(date(2015, 1, 1), today) == date(2015, 1, 1)
        for bad in (date(1899, 12, 31), date(2026, 12, 14)):
            with pytest.raises(InvalidInputError):
                household.check_birth_date(bad, today)

    def test_creation_limits(self) -> None:
        household.check_can_create_household(household.SignupMode.OPEN, 2, 3)
        with pytest.raises(HouseholdLimitError):
            household.check_can_create_household(household.SignupMode.OPEN, 3, 3)
        with pytest.raises(SignupPausedError):
            household.check_can_create_household(household.SignupMode.PAUSED, 0, 3)

    def test_one_active_consent_per_person_and_kind(self) -> None:
        kind = household.ConsentKind.AI_ACCESS
        active = [household.ActiveConsent("p1", kind)]
        household.check_can_grant(kind, "p2", active)
        household.check_can_grant(household.ConsentKind.AI_MEMORY, "p1", active)
        with pytest.raises(ConsentActiveError):
            household.check_can_grant(kind, "p1", active)
        with pytest.raises(InvalidInputError):
            household.check_can_grant(household.ConsentKind.ADVISOR_SHARE, "p1", [])


def claims(**changes: object) -> dict[str, object]:
    base: dict[str, object] = {
        "iat": int(NOW.timestamp()),
        "exp": int((NOW + timedelta(minutes=10)).timestamp()),
        "nonce": apple.nonce_for(b"challenge"),
        "sub": "000000.abc.0001",
        "email": "x@privaterelay.appleid.com",
        "email_verified": True,
        "is_private_email": "true",
    }
    base.update(changes)
    return base


class TestAppleClaims:
    def test_valid_claims(self) -> None:
        identity = apple.check_identity_claims(
            claims(), now=NOW, expected_nonce=apple.nonce_for(b"challenge")
        )
        assert identity.sub == "000000.abc.0001"
        assert identity.email_verified
        assert identity.is_private_email

    def test_email_is_optional(self) -> None:
        identity = apple.check_identity_claims(
            claims(email="", email_verified="false"),
            now=NOW,
            expected_nonce=apple.nonce_for(b"challenge"),
        )
        assert identity.email is None
        assert not identity.email_verified

    @pytest.mark.parametrize(
        ("changes", "error"),
        [
            ({"exp": int((NOW - timedelta(minutes=2)).timestamp())}, TokenExpiredError),
            ({"iat": int((NOW + timedelta(minutes=5)).timestamp())}, InvalidCredentialsError),
            ({"iat": int((NOW - timedelta(hours=1)).timestamp())}, InvalidCredentialsError),
            ({"iat": "yesterday"}, InvalidCredentialsError),
            ({"exp": True}, InvalidCredentialsError),
            ({"nonce": "other"}, InvalidCredentialsError),
            ({"sub": ""}, InvalidCredentialsError),
        ],
    )
    def test_bad_claims(self, changes: dict[str, object], error: type[Exception]) -> None:
        with pytest.raises(error):
            apple.check_identity_claims(
                claims(**changes), now=NOW, expected_nonce=apple.nonce_for(b"challenge")
            )


APP_ID = attest.app_id_hash("TEAM", "app.dollarguru.ios")
KEY_ID = b"\x07" * 32


def auth_data(
    *, counter: int = 0, aaguid: bytes = attest.AAGUID_PRODUCTION, cred: bytes = KEY_ID
) -> bytes:
    return (
        APP_ID + b"\x40" + struct.pack(">I", counter) + aaguid + struct.pack(">H", len(cred)) + cred
    )


class TestAttestData:
    def test_production_and_development(self) -> None:
        parsed = attest.parse_authenticator_data(auth_data(), attested=True)
        assert (
            attest.check_attested_data(
                parsed, app_id=APP_ID, key_id=KEY_ID, allow_development=False
            )
            is attest.KeyKind.PRODUCTION
        )
        dev = attest.parse_authenticator_data(
            auth_data(aaguid=attest.AAGUID_DEVELOPMENT), attested=True
        )
        assert (
            attest.check_attested_data(dev, app_id=APP_ID, key_id=KEY_ID, allow_development=True)
            is attest.KeyKind.DEVELOPMENT
        )
        with pytest.raises(DeviceAttestationError):
            attest.check_attested_data(dev, app_id=APP_ID, key_id=KEY_ID, allow_development=False)

    @pytest.mark.parametrize(
        ("data", "app_id"),
        [
            (auth_data(counter=1), APP_ID),
            (auth_data(cred=b"\x08" * 32), APP_ID),
            (auth_data(), b"\x00" * 32),
        ],
    )
    def test_refused(self, data: bytes, app_id: bytes) -> None:
        parsed = attest.parse_authenticator_data(data, attested=True)
        with pytest.raises(DeviceAttestationError):
            attest.check_attested_data(parsed, app_id=app_id, key_id=KEY_ID, allow_development=True)

    @pytest.mark.parametrize("data", [b"short", APP_ID + b"\x40" + b"\x00" * 4, auth_data()[:-5]])
    def test_truncated(self, data: bytes) -> None:
        with pytest.raises(DeviceAttestationError):
            attest.parse_authenticator_data(data, attested=True)

    def test_assertion_counter_must_increase(self) -> None:
        data = attest.parse_authenticator_data(
            APP_ID + b"\x00" + struct.pack(">I", 5), attested=False
        )
        assert data.aaguid is None
        assert attest.check_assertion_data(data, app_id=APP_ID, previous_counter=4) == 5
        with pytest.raises(DeviceAttestationError):
            attest.check_assertion_data(data, app_id=APP_ID, previous_counter=5)
        with pytest.raises(DeviceAttestationError):
            attest.check_assertion_data(data, app_id=b"\x00" * 32, previous_counter=0)
