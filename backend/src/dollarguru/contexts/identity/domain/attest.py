"""App Attest authenticator-data rules (Apple: "Validating apps that connect to your server").

Parsing and the checks that need no cryptography live here; certificate chains and signatures
are verified in infrastructure/app_attest.py.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from enum import StrEnum

from dollarguru.contexts.identity.domain.errors import DeviceAttestationError

AAGUID_PRODUCTION = b"appattest" + b"\x00" * 7
AAGUID_DEVELOPMENT = b"appattestdevelop"
_HEADER = 37  # rpIdHash (32) + flags (1) + counter (4)


class KeyKind(StrEnum):
    PRODUCTION = "production"
    DEVELOPMENT = "development"
    SOFTWARE = "software"  # simulator only, DG_ENV=dev


@dataclass(frozen=True, slots=True)
class AuthenticatorData:
    rp_id_hash: bytes
    flags: int
    counter: int
    aaguid: bytes | None
    credential_id: bytes | None


def parse_authenticator_data(data: bytes, *, attested: bool) -> AuthenticatorData:
    if len(data) < _HEADER:
        raise DeviceAttestationError("authenticator data is too short")
    rp_id_hash, flags, counter = data[:32], data[32], int.from_bytes(data[33:37], "big")
    if not attested:
        return AuthenticatorData(rp_id_hash, flags, counter, None, None)
    if len(data) < _HEADER + 18:
        raise DeviceAttestationError("authenticator data has no attested credential")
    aaguid = data[37:53]
    length = int.from_bytes(data[53:55], "big")
    credential_id = data[55 : 55 + length]
    if len(credential_id) != length:
        raise DeviceAttestationError("authenticator data credential id is truncated")
    return AuthenticatorData(rp_id_hash, flags, counter, aaguid, credential_id)


def app_id_hash(team_id: str, bundle_id: str) -> bytes:
    return hashlib.sha256(f"{team_id}.{bundle_id}".encode()).digest()


def check_attested_data(
    auth: AuthenticatorData, *, app_id: bytes, key_id: bytes, allow_development: bool
) -> KeyKind:
    if auth.rp_id_hash != app_id:
        raise DeviceAttestationError("attestation is for another app")
    if auth.counter != 0:
        raise DeviceAttestationError("a new attestation must have counter 0")
    if auth.credential_id != key_id:
        raise DeviceAttestationError("attestation credential id is not the key id")
    if auth.aaguid == AAGUID_PRODUCTION:
        return KeyKind.PRODUCTION
    if auth.aaguid == AAGUID_DEVELOPMENT and allow_development:
        return KeyKind.DEVELOPMENT
    raise DeviceAttestationError("attestation environment is not accepted here")


def check_assertion_data(auth: AuthenticatorData, *, app_id: bytes, previous_counter: int) -> int:
    if auth.rp_id_hash != app_id:
        raise DeviceAttestationError("assertion is for another app")
    if auth.counter <= previous_counter:
        raise DeviceAttestationError("assertion counter did not increase")
    return auth.counter
