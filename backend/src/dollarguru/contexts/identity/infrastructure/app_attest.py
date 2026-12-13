"""App Attest verification (Apple: "Validating apps that connect to your server").

Attestation: the certificate chain must end at Apple's App Attest root (pinned, shipped in
certs/), the nonce extension must equal sha256(authData || sha256(challenge)), the key id must
be the hash of the credential certificate's public key, and the authenticator data must be for
this app with counter 0. Assertion: ECDSA P-256 over sha256(authData || sha256(clientData)),
for this app, with a counter higher than the last one stored. Everything is checked offline.
"""

from __future__ import annotations

import hashlib
from datetime import datetime
from pathlib import Path
from typing import Any

import cbor2
from cryptography import x509
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec

from dollarguru.contexts.identity.application.ports import AttestedKey
from dollarguru.contexts.identity.domain.attest import (
    check_assertion_data,
    check_attested_data,
    parse_authenticator_data,
)
from dollarguru.contexts.identity.domain.errors import DeviceAttestationError

APPLE_ROOT_PEM = Path(__file__).parent / "certs" / "apple_app_attestation_root_ca.pem"
NONCE_OID = x509.ObjectIdentifier("1.2.840.113635.100.8.2")
_CHAIN_LENGTH = 2  # credential certificate + Apple intermediate
_NONCE_PREFIX_LEN = 6  # SEQUENCE { [1] { OCTET STRING (32) } } header bytes in Apple's encoding


def apple_root() -> x509.Certificate:
    return x509.load_pem_x509_certificate(APPLE_ROOT_PEM.read_bytes())


def _decode(data: bytes) -> dict[str, Any]:
    try:
        value = cbor2.loads(data)
    except cbor2.CBORDecodeError, ValueError, TypeError:
        raise DeviceAttestationError("not a CBOR object") from None
    if not isinstance(value, dict):
        raise DeviceAttestationError("not a CBOR map")
    return value  # pyright: ignore[reportUnknownVariableType]


def _verify_issued_by(child: x509.Certificate, issuer: x509.Certificate, now: datetime) -> None:
    if not child.not_valid_before_utc <= now <= child.not_valid_after_utc:
        raise DeviceAttestationError("certificate is outside its validity period")
    try:
        child.verify_directly_issued_by(issuer)
    except ValueError, TypeError, InvalidSignature:
        raise DeviceAttestationError("certificate chain does not verify") from None


def _nonce_from(cert: x509.Certificate) -> bytes:
    try:
        ext = cert.extensions.get_extension_for_oid(NONCE_OID).value
    except x509.ExtensionNotFound:
        raise DeviceAttestationError("credential certificate has no nonce") from None
    raw: bytes = ext.value  # pyright: ignore[reportAttributeAccessIssue] - UnrecognizedExtension
    # DER: 30 24 A1 22 04 20 <32 bytes>
    if len(raw) != _NONCE_PREFIX_LEN + 32 or raw[:_NONCE_PREFIX_LEN] != b"\x30\x24\xa1\x22\x04\x20":
        raise DeviceAttestationError("credential certificate nonce is malformed")
    return raw[_NONCE_PREFIX_LEN:]


def _uncompressed_point(key: ec.EllipticCurvePublicKey) -> bytes:
    return key.public_bytes(
        serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint
    )


class AppAttest:
    def __init__(
        self, *, app_id: bytes, allow_development: bool, root: x509.Certificate | None = None
    ) -> None:
        self._app_id = app_id
        self._allow_development = allow_development
        self._root = root or apple_root()

    def verify_attestation(
        self, attestation: bytes, *, key_id: bytes, challenge: bytes, now: datetime
    ) -> AttestedKey:
        obj = _decode(attestation)
        stmt = obj.get("attStmt")
        auth_data = obj.get("authData")
        if (
            obj.get("fmt") != "apple-appattest"
            or not isinstance(stmt, dict)
            or not isinstance(auth_data, bytes)
        ):
            raise DeviceAttestationError("not an App Attest attestation")
        chain = stmt.get("x5c")  # pyright: ignore[reportUnknownMemberType, reportUnknownVariableType]
        if (
            not isinstance(chain, list)
            or len(chain) != _CHAIN_LENGTH
            or not all(isinstance(c, bytes) for c in chain)
        ):  # pyright: ignore[reportUnknownArgumentType, reportUnknownVariableType]
            raise DeviceAttestationError("attestation needs a two-certificate chain")
        try:
            cred_cert, intermediate = (x509.load_der_x509_certificate(c) for c in chain)  # pyright: ignore[reportUnknownArgumentType, reportUnknownVariableType]
        except ValueError:
            raise DeviceAttestationError("attestation certificate is malformed") from None
        _verify_issued_by(intermediate, self._root, now)
        _verify_issued_by(cred_cert, intermediate, now)

        client_data_hash = hashlib.sha256(challenge).digest()
        if _nonce_from(cred_cert) != hashlib.sha256(auth_data + client_data_hash).digest():
            raise DeviceAttestationError("attestation nonce does not match the challenge")
        public = cred_cert.public_key()
        if not isinstance(public, ec.EllipticCurvePublicKey) or public.curve.name != "secp256r1":
            raise DeviceAttestationError("credential key must be P-256")
        if hashlib.sha256(_uncompressed_point(public)).digest() != key_id:
            raise DeviceAttestationError("key id is not the hash of the attested key")
        kind = check_attested_data(
            parse_authenticator_data(auth_data, attested=True),
            app_id=self._app_id,
            key_id=key_id,
            allow_development=self._allow_development,
        )
        spki = public.public_bytes(
            serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo
        )
        return AttestedKey(public_key=spki, kind=kind, sign_count=0)

    def verify_assertion(
        self, assertion: bytes, *, client_data: bytes, public_key: bytes, previous_counter: int
    ) -> int:
        obj = _decode(assertion)
        signature, auth_data = obj.get("signature"), obj.get("authenticatorData")
        if not isinstance(signature, bytes) or not isinstance(auth_data, bytes):
            raise DeviceAttestationError("not an App Attest assertion")
        nonce = hashlib.sha256(auth_data + hashlib.sha256(client_data).digest()).digest()
        _verify_ecdsa(public_key, signature, nonce)
        return check_assertion_data(
            parse_authenticator_data(auth_data, attested=False),
            app_id=self._app_id,
            previous_counter=previous_counter,
        )

    def verify_software_signature(
        self, signature: bytes, *, client_data: bytes, public_key: bytes
    ) -> None:
        _verify_ecdsa(public_key, signature, client_data)


def _verify_ecdsa(spki: bytes, signature: bytes, message: bytes) -> None:
    try:
        key = serialization.load_der_public_key(spki)
    except ValueError:
        raise DeviceAttestationError("stored device key is unreadable") from None
    if not isinstance(key, ec.EllipticCurvePublicKey):
        raise DeviceAttestationError("device key must be EC")
    try:
        key.verify(signature, message, ec.ECDSA(hashes.SHA256()))
    except InvalidSignature:
        raise DeviceAttestationError("device signature does not verify") from None
