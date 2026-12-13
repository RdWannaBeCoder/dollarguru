"""Test doubles for sign-in: a fake Apple, a fake App Attest CA and a software passkey.

Everything is generated locally; no test touches Apple or the network. Keys are fresh per run
and never used anywhere real.
"""

from __future__ import annotations

import base64
import hashlib
import json
import struct
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

import cbor2
import jwt
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec, rsa
from cryptography.x509.oid import NameOID
from jwt.algorithms import RSAAlgorithm

from dollarguru.contexts.identity.domain.apple import APPLE_ISSUER, nonce_for
from dollarguru.contexts.identity.domain.attest import (
    AAGUID_DEVELOPMENT,
    AAGUID_PRODUCTION,
    app_id_hash,
)
from dollarguru.contexts.identity.domain.tokens import refresh_client_data

TEAM_ID = "TEAMID1234"
BUNDLE_ID = "app.dollarguru.ios"
WEB_SERVICES_ID = "app.dollarguru.web"
ORIGIN = "https://dg.test"
RP_ID = "dg.test"
T0 = datetime(2026, 12, 13, 15, 0, tzinfo=UTC)


def b64u(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def unb64u(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


class MutableClock:
    """A clock tests move by hand."""

    def __init__(self, at: datetime = T0) -> None:
        self.at = at

    def now(self) -> datetime:
        return self.at

    def today(self, tz: Any = None) -> Any:
        return self.at.date()

    def advance(self, **delta: float) -> None:
        self.at += timedelta(**delta)


# ───────────── Apple identity tokens


class FakeApple:
    """Signs identity tokens like Apple does (RS256, `kid` from a JWKS) with a local key."""

    def __init__(self) -> None:
        self.key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        self.kid = "test-kid-1"
        self.fetches = 0

    def jwks(self) -> dict[str, object]:
        public = json.loads(RSAAlgorithm.to_jwk(self.key.public_key()))
        return {"keys": [{**public, "kid": self.kid, "alg": "RS256", "use": "sig"}]}

    async def fetch(self, _url: str) -> dict[str, object]:
        self.fetches += 1
        return self.jwks()

    def token(
        self,
        *,
        sub: str,
        challenge: bytes | None = None,
        nonce: str | None = None,
        aud: str = BUNDLE_ID,
        iat: datetime = T0,
        lifetime: timedelta = timedelta(minutes=10),
        email: str | None = None,
        kid: str | None = None,
        **overrides: object,
    ) -> str:
        claims: dict[str, object] = {
            "iss": APPLE_ISSUER,
            "aud": aud,
            "sub": sub,
            "iat": int(iat.timestamp()),
            "exp": int((iat + lifetime).timestamp()),
            "nonce": nonce if nonce is not None else nonce_for(challenge or b""),
            "nonce_supported": True,
        }
        if email:
            claims.update(email=email, email_verified="true", is_private_email="false")
        claims.update(overrides)
        return jwt.encode(claims, self.key, algorithm="RS256", headers={"kid": kid or self.kid})


# ───────────── App Attest


def _name(cn: str) -> x509.Name:
    return x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, cn)])


@dataclass
class FakeAttestCA:
    """A root and intermediate standing in for Apple's App Attest CA."""

    root_key: ec.EllipticCurvePrivateKey = field(
        default_factory=lambda: ec.generate_private_key(ec.SECP384R1())
    )
    int_key: ec.EllipticCurvePrivateKey = field(
        default_factory=lambda: ec.generate_private_key(ec.SECP384R1())
    )

    def __post_init__(self) -> None:
        start, end = T0 - timedelta(days=365), T0 + timedelta(days=3650)
        self.root = (
            x509.CertificateBuilder()
            .subject_name(_name("Test App Attestation Root CA"))
            .issuer_name(_name("Test App Attestation Root CA"))
            .public_key(self.root_key.public_key())
            .serial_number(1)
            .not_valid_before(start)
            .not_valid_after(end)
            .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
            .sign(self.root_key, hashes.SHA384())
        )
        self.intermediate = (
            x509.CertificateBuilder()
            .subject_name(_name("Test App Attestation CA 1"))
            .issuer_name(self.root.subject)
            .public_key(self.int_key.public_key())
            .serial_number(2)
            .not_valid_before(start)
            .not_valid_after(end)
            .add_extension(x509.BasicConstraints(ca=True, path_length=0), critical=True)
            .sign(self.root_key, hashes.SHA384())
        )


class FakeDevice:
    """An iPhone with an App Attest key: produces attestations and assertions."""

    def __init__(self, ca: FakeAttestCA, *, team_id: str = TEAM_ID, bundle_id: str = BUNDLE_ID):
        self.ca = ca
        self.key = ec.generate_private_key(ec.SECP256R1())
        point = self.key.public_key().public_bytes(
            serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint
        )
        self.key_id = hashlib.sha256(point).digest()
        self.app_id = app_id_hash(team_id, bundle_id)
        self.counter = 0

    def attestation(
        self,
        challenge: bytes,
        *,
        aaguid: bytes = AAGUID_PRODUCTION,
        counter: int = 0,
        nonce_challenge: bytes | None = None,
        issuer: FakeAttestCA | None = None,
        app_id: bytes | None = None,
    ) -> bytes:
        auth_data = (
            (app_id or self.app_id)
            + b"\x40"
            + struct.pack(">I", counter)
            + aaguid
            + struct.pack(">H", len(self.key_id))
            + self.key_id
            + b"\xa0"  # stand-in for the COSE key; App Attest servers read the certificate's key
        )
        client_hash = hashlib.sha256(nonce_challenge or challenge).digest()
        nonce = hashlib.sha256(auth_data + client_hash).digest()
        ca = issuer or self.ca
        cred_cert = (
            x509.CertificateBuilder()
            .subject_name(_name("device"))
            .issuer_name(ca.intermediate.subject)
            .public_key(self.key.public_key())
            .serial_number(x509.random_serial_number())
            .not_valid_before(T0 - timedelta(days=1))
            .not_valid_after(T0 + timedelta(days=30))
            .add_extension(
                x509.UnrecognizedExtension(
                    x509.ObjectIdentifier("1.2.840.113635.100.8.2"),
                    b"\x30\x24\xa1\x22\x04\x20" + nonce,
                ),
                critical=False,
            )
            .sign(ca.int_key, hashes.SHA256())
        )
        return cbor2.dumps(
            {
                "fmt": "apple-appattest",
                "attStmt": {
                    "x5c": [
                        cred_cert.public_bytes(serialization.Encoding.DER),
                        ca.intermediate.public_bytes(serialization.Encoding.DER),
                    ],
                    "receipt": b"",
                },
                "authData": auth_data,
            }
        )

    def assertion(self, client_data: bytes, *, counter: int | None = None) -> bytes:
        self.counter = self.counter + 1 if counter is None else counter
        auth_data = self.app_id + b"\x00" + struct.pack(">I", self.counter)
        nonce = hashlib.sha256(auth_data + hashlib.sha256(client_data).digest()).digest()
        signature = self.key.sign(nonce, ec.ECDSA(hashes.SHA256()))
        return cbor2.dumps({"signature": signature, "authenticatorData": auth_data})

    def refresh_assertion(
        self, device_id: str, refresh_token: str, at: datetime, *, counter: int | None = None
    ) -> bytes:
        return self.assertion(refresh_client_data(device_id, refresh_token, at), counter=counter)


AAGUIDS = {"production": AAGUID_PRODUCTION, "development": AAGUID_DEVELOPMENT}


# ───────────── WebAuthn


class SoftPasskey:
    """A platform authenticator in software: ES256, user verified, discoverable."""

    def __init__(self, *, rp_id: str = RP_ID, origin: str = ORIGIN) -> None:
        self.key = ec.generate_private_key(ec.SECP256R1())
        self.credential_id = hashlib.sha256(
            self.key.public_key().public_bytes(
                serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint
            )
        ).digest()[:16]
        self.rp_id = rp_id
        self.origin = origin
        self.sign_count = 0
        self.user_handle: bytes | None = None

    def _cose(self) -> bytes:
        numbers = self.key.public_key().public_numbers()
        return cbor2.dumps(
            {
                1: 2,
                3: -7,
                -1: 1,
                -2: numbers.x.to_bytes(32, "big"),
                -3: numbers.y.to_bytes(32, "big"),
            }
        )

    def _client_data(self, kind: str, challenge: str, origin: str | None) -> bytes:
        return json.dumps(
            {"type": kind, "challenge": challenge, "origin": origin or self.origin,
             "crossOrigin": False}
        ).encode()  # fmt: skip

    def create(
        self, options: dict[str, Any], *, origin: str | None = None, uv: bool = True
    ) -> dict[str, Any]:
        self.user_handle = unb64u(options["user"]["id"])
        flags = 0x01 | (0x04 if uv else 0) | 0x40
        auth_data = (
            hashlib.sha256(self.rp_id.encode()).digest()
            + bytes([flags])
            + struct.pack(">I", self.sign_count)
            + b"\x00" * 16
            + struct.pack(">H", len(self.credential_id))
            + self.credential_id
            + self._cose()
        )
        attestation = cbor2.dumps({"fmt": "none", "attStmt": {}, "authData": auth_data})
        return {
            "id": b64u(self.credential_id),
            "rawId": b64u(self.credential_id),
            "type": "public-key",
            "clientExtensionResults": {},
            "response": {
                "clientDataJSON": b64u(
                    self._client_data("webauthn.create", options["challenge"], origin)
                ),
                "attestationObject": b64u(attestation),
                "transports": ["internal", "hybrid"],
            },
        }

    def get(
        self,
        options: dict[str, Any],
        *,
        origin: str | None = None,
        uv: bool = True,
        sign_count: int | None = None,
    ) -> dict[str, Any]:
        self.sign_count = self.sign_count + 1 if sign_count is None else sign_count
        flags = 0x01 | (0x04 if uv else 0)
        auth_data = (
            hashlib.sha256(self.rp_id.encode()).digest()
            + bytes([flags])
            + struct.pack(">I", self.sign_count)
        )
        client_data = self._client_data("webauthn.get", options["challenge"], origin)
        signature = self.key.sign(
            auth_data + hashlib.sha256(client_data).digest(), ec.ECDSA(hashes.SHA256())
        )
        return {
            "id": b64u(self.credential_id),
            "rawId": b64u(self.credential_id),
            "type": "public-key",
            "clientExtensionResults": {},
            "response": {
                "clientDataJSON": b64u(client_data),
                "authenticatorData": b64u(auth_data),
                "signature": b64u(signature),
                "userHandle": b64u(self.user_handle or b"user"),
            },
        }
