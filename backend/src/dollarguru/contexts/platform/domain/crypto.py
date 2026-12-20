"""Envelope encryption for raw payloads, blobs and connection credentials (ADR-012, M1.1 §3.2).

- Each household has random 256-bit **data keys** (DEKs), one series per *purpose* (`payload`,
  `credential`), so a leak of one purpose does not expose the other.
- A DEK is stored only **wrapped** by the vault's key-encryption key (`kek_v<N>`) with AES-256-GCM.
  The associated data binds the wrapped key to its household, purpose and version, so a wrapped
  key copied to another household's row does not unwrap.
- Payloads are sealed with ChaCha20-Poly1305 under the DEK, with associated data naming the row
  they belong to, so a ciphertext moved onto another row fails to open.
- `keyed_hash` replaces a plain SHA-256 for idempotency hashes: a plain hash of a short payload
  could be confirmed by guessing from a database dump, a keyed one cannot.

Deleting a household's data keys makes every one of its payloads, blobs and credentials
unreadable, in backups too (crypto-shred, M1.16).
"""

from __future__ import annotations

import hashlib
import hmac
import os
from enum import StrEnum
from uuid import UUID

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM, ChaCha20Poly1305
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

KEY_BYTES = 32
NONCE_BYTES = 12
SEAL_FORMAT = 1  # first byte of every sealed value; lets the format change later


class KeyPurpose(StrEnum):
    PAYLOAD = "payload"
    CREDENTIAL = "credential"


class CryptoError(Exception):
    """A value did not decrypt: wrong key, wrong row, or tampered bytes. Never says which."""


def new_key() -> bytes:
    return os.urandom(KEY_BYTES)


def _check_key(key: bytes) -> None:
    if len(key) != KEY_BYTES:
        raise CryptoError("keys are 32 bytes")


def _wrap_aad(household_id: UUID, purpose: KeyPurpose, version: int) -> bytes:
    return f"dg-dek|{household_id}|{purpose.value}|{version}".encode()


def wrap_key(
    kek: bytes, dek: bytes, *, household_id: UUID, purpose: KeyPurpose, version: int
) -> bytes:
    _check_key(kek)
    _check_key(dek)
    nonce = os.urandom(NONCE_BYTES)
    return nonce + AESGCM(kek).encrypt(nonce, dek, _wrap_aad(household_id, purpose, version))


def unwrap_key(
    kek: bytes, wrapped: bytes, *, household_id: UUID, purpose: KeyPurpose, version: int
) -> bytes:
    _check_key(kek)
    nonce, body = wrapped[:NONCE_BYTES], wrapped[NONCE_BYTES:]
    try:
        dek = AESGCM(kek).decrypt(nonce, body, _wrap_aad(household_id, purpose, version))
    except InvalidTag, ValueError:
        raise CryptoError("data key does not unwrap") from None
    _check_key(dek)
    return dek


def seal(key: bytes, plaintext: bytes, aad: bytes) -> bytes:
    _check_key(key)
    nonce = os.urandom(NONCE_BYTES)
    return bytes([SEAL_FORMAT]) + nonce + ChaCha20Poly1305(key).encrypt(nonce, plaintext, aad)


def open_sealed(key: bytes, sealed: bytes, aad: bytes) -> bytes:
    _check_key(key)
    if not sealed or sealed[0] != SEAL_FORMAT:
        raise CryptoError("unknown sealed format")
    nonce, body = sealed[1 : 1 + NONCE_BYTES], sealed[1 + NONCE_BYTES :]
    try:
        return ChaCha20Poly1305(key).decrypt(nonce, body, aad)
    except InvalidTag, ValueError:
        raise CryptoError("value does not decrypt") from None


def _hash_key(key: bytes) -> bytes:
    _check_key(key)
    return HKDF(
        algorithm=hashes.SHA256(), length=KEY_BYTES, salt=None, info=b"dg-keyed-hash/1"
    ).derive(key)


def keyed_hash(key: bytes, data: bytes) -> str:
    """HMAC-SHA256 under a key derived from `key` (never the encryption key itself)."""
    return "hmac:" + hmac.new(_hash_key(key), data, hashlib.sha256).hexdigest()


def row_aad(*parts: object) -> bytes:
    """Associated data naming the row a sealed value belongs to: parts joined with `|`."""
    return "|".join(str(p) for p in parts).encode()


# ───────────── intake sealing (M1.2 §3.2 as built). The API process holds no KEK, so it cannot
# seal an upload under a household data key. It seals it instead to the worker's X25519 *intake*
# public key (an ECIES-style sealed box: an ephemeral key pair per upload, X25519, HKDF-SHA256,
# ChaCha20-Poly1305). Only the worker derives the private key, from the KEK, so the API can write
# uploads but never read one back.

INTAKE_FORMAT = 1
_INTAKE_INFO = b"dg-intake-key/1"


def intake_private_key(kek: bytes) -> bytes:
    """The raw X25519 private key derived from a KEK (deterministic: no new secret to store)."""
    _check_key(kek)
    return HKDF(algorithm=hashes.SHA256(), length=KEY_BYTES, salt=None, info=_INTAKE_INFO).derive(
        kek
    )


def intake_public_key(private: bytes) -> bytes:
    from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey  # noqa: PLC0415
    from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat  # noqa: PLC0415

    return (
        X25519PrivateKey.from_private_bytes(private)
        .public_key()
        .public_bytes(Encoding.Raw, PublicFormat.Raw)
    )


def _intake_key(shared: bytes, ephemeral: bytes, recipient: bytes) -> bytes:
    return HKDF(
        algorithm=hashes.SHA256(),
        length=KEY_BYTES,
        salt=ephemeral + recipient,
        info=b"dg-intake-seal/1",
    ).derive(shared)


def seal_to(public: bytes, plaintext: bytes, aad: bytes) -> bytes:
    """Seal for the holder of `public`'s private key: format ‖ ephemeral public ‖ nonce ‖ ct."""
    from cryptography.hazmat.primitives.asymmetric.x25519 import (  # noqa: PLC0415
        X25519PrivateKey,
        X25519PublicKey,
    )
    from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat  # noqa: PLC0415

    if len(public) != KEY_BYTES:
        raise CryptoError("an intake public key is 32 bytes")
    ephemeral = X25519PrivateKey.generate()
    eph_pub = ephemeral.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw)
    key = _intake_key(
        ephemeral.exchange(X25519PublicKey.from_public_bytes(public)), eph_pub, public
    )
    nonce = os.urandom(NONCE_BYTES)
    return (
        bytes([INTAKE_FORMAT])
        + eph_pub
        + nonce
        + ChaCha20Poly1305(key).encrypt(nonce, plaintext, aad)
    )


def open_intake(private: bytes, sealed: bytes, aad: bytes) -> bytes:
    from cryptography.hazmat.primitives.asymmetric.x25519 import (  # noqa: PLC0415
        X25519PrivateKey,
        X25519PublicKey,
    )

    if len(sealed) < 1 + KEY_BYTES + NONCE_BYTES or sealed[0] != INTAKE_FORMAT:
        raise CryptoError("unknown intake format")
    eph_pub = sealed[1 : 1 + KEY_BYTES]
    nonce = sealed[1 + KEY_BYTES : 1 + KEY_BYTES + NONCE_BYTES]
    body = sealed[1 + KEY_BYTES + NONCE_BYTES :]
    priv = X25519PrivateKey.from_private_bytes(private)
    try:
        shared = priv.exchange(X25519PublicKey.from_public_bytes(eph_pub))
        key = _intake_key(shared, eph_pub, intake_public_key(private))
        return ChaCha20Poly1305(key).decrypt(nonce, body, aad)
    except InvalidTag, ValueError:
        raise CryptoError("value does not decrypt") from None
