"""Household data keys and the ciphers built on them (docs/specs/M1.1.md §3.2).

Other contexts encrypt through this module (they may not import platform.domain):

    keys = HouseholdKeys(store, kek, cache)          # store: one household-scoped session
    cipher = await keys.cipher(KeyPurpose.PAYLOAD)
    blob = cipher.seal(b"...", aad)                  # version byte inside the key ring row

The household comes from the store's session scope, never from an argument. A data key is
created the first time a household needs one. Unwrapped keys are cached in process memory for at
most `CACHE_TTL` and are never logged or written anywhere.
"""

from __future__ import annotations

import base64
import binascii
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Protocol
from uuid import UUID

from dollarguru.contexts.platform.domain.crypto import (
    CryptoError,
    KeyPurpose,
    intake_private_key,
    intake_public_key,
    keyed_hash,
    new_key,
    open_intake,
    open_sealed,
    row_aad,
    seal,
    seal_to,
    unwrap_key,
    wrap_key,
)
from dollarguru.core.clock import Clock
from dollarguru.core.secrets import SecretError, SecretStore

__all__ = [
    "CryptoError",
    "HouseholdCipher",
    "HouseholdKeys",
    "IntakeOpener",
    "Kek",
    "KeyCache",
    "KeyPurpose",
    "StoredKey",
    "intake_seal",
    "row_aad",
]

CACHE_TTL = timedelta(minutes=10)
# The idempotency hash always uses the household's first payload key, so a re-sent payload hashes
# the same before and after a data-key rotation.
HASH_KEY_VERSION = 1


@dataclass(frozen=True, slots=True)
class StoredKey:
    household_id: UUID
    purpose: KeyPurpose
    version: int
    kek_version: int
    wrapped: bytes


class DataKeyStore(Protocol):
    async def household(self) -> UUID: ...
    async def latest(self, purpose: KeyPurpose) -> StoredKey | None: ...
    async def get(self, purpose: KeyPurpose, version: int) -> StoredKey | None: ...
    async def insert(self, key: StoredKey) -> bool:
        """Insert unless (household, purpose, version) exists; True when this call inserted."""
        ...


class Kek:
    """The vault's key-encryption keys by version (`kek_v1`, `kek_v2`, ...). Never printed."""

    __slots__ = ("_keys",)

    def __init__(self, keys: Mapping[int, bytes]) -> None:
        if not keys:
            raise SecretError("no key-encryption key configured")
        for v, k in keys.items():
            if v < 1 or len(k) != 32:  # noqa: PLR2004 - AES-256
                raise SecretError("a key-encryption key must be 32 bytes, versions from 1")
        self._keys = dict(keys)

    @property
    def current(self) -> int:
        return max(self._keys)

    def key(self, version: int) -> bytes:
        try:
            return self._keys[version]
        except KeyError:
            raise SecretError(f"kek_v{version} is not available") from None

    def __repr__(self) -> str:
        return f"Kek(versions={sorted(self._keys)})"

    @classmethod
    def from_store(cls, store: SecretStore, max_version: int = 9) -> Kek:
        keys: dict[int, bytes] = {}
        for v in range(1, max_version + 1):
            name = f"kek_v{v}"
            if store.has(name):
                keys[v] = _decode(store.get(name).reveal(), name)
        return cls(keys)

    @classmethod
    def from_base64(cls, value: str) -> Kek:
        return cls({1: _decode(value, "kek_v1")})


def _decode(value: str, name: str) -> bytes:
    try:
        return base64.b64decode(value.strip(), validate=True)
    except binascii.Error, ValueError:
        raise SecretError(f"{name} is not base64") from None


@dataclass(slots=True)
class KeyCache:
    """Unwrapped data keys by (household, purpose, version), each for at most CACHE_TTL."""

    clock: Clock
    _entries: dict[tuple[UUID, KeyPurpose, int], tuple[datetime, bytes]] = field(
        default_factory=dict[tuple[UUID, KeyPurpose, int], tuple[datetime, bytes]]
    )

    def get(self, household: UUID, purpose: KeyPurpose, version: int) -> bytes | None:
        hit = self._entries.get((household, purpose, version))
        if hit is None or self.clock.now() - hit[0] > CACHE_TTL:
            self._entries.pop((household, purpose, version), None)
            return None
        return hit[1]

    def put(self, household: UUID, purpose: KeyPurpose, version: int, key: bytes) -> None:
        self._entries[(household, purpose, version)] = (self.clock.now(), key)

    def clear(self) -> None:
        self._entries.clear()


@dataclass(frozen=True, slots=True)
class HouseholdCipher:
    """Seal and open values with one household's data key."""

    version: int
    _key: bytes = field(repr=False)
    _hash_key: bytes = field(repr=False)

    def seal(self, plaintext: bytes, aad: bytes) -> bytes:
        return seal(self._key, plaintext, aad)

    def hash(self, data: bytes) -> str:
        return keyed_hash(self._hash_key, data)


class HouseholdKeys:
    def __init__(self, store: DataKeyStore, kek: Kek, cache: KeyCache) -> None:
        self._store = store
        self._kek = kek
        self._cache = cache

    async def cipher(self, purpose: KeyPurpose) -> HouseholdCipher:
        """The current key for `purpose`, created on first use."""
        stored = await self._store.latest(purpose)
        if stored is None:
            stored = await self._create(purpose, 1)
        key = await self._unwrap(stored)
        hash_key = (
            key if stored.version == HASH_KEY_VERSION else await self.key(purpose, HASH_KEY_VERSION)
        )
        return HouseholdCipher(stored.version, key, hash_key)

    async def key(self, purpose: KeyPurpose, version: int) -> bytes:
        cached = self._cache.get(await self._store.household(), purpose, version)
        if cached is not None:
            return cached
        stored = await self._store.get(purpose, version)
        if stored is None:
            raise CryptoError("no such data key")
        return await self._unwrap(stored)

    async def open(self, purpose: KeyPurpose, version: int, sealed: bytes, aad: bytes) -> bytes:
        return open_sealed(await self.key(purpose, version), sealed, aad)

    async def rotate(self, purpose: KeyPurpose) -> int:
        """Start a new data key version; old versions stay readable."""
        current = await self._store.latest(purpose)
        stored = await self._create(purpose, 1 if current is None else current.version + 1)
        return stored.version

    async def _create(self, purpose: KeyPurpose, version: int) -> StoredKey:
        household = await self._store.household()
        dek = new_key()
        candidate = StoredKey(
            household,
            purpose,
            version,
            self._kek.current,
            wrap_key(
                self._kek.key(self._kek.current),
                dek,
                household_id=household,
                purpose=purpose,
                version=version,
            ),
        )
        if await self._store.insert(candidate):
            return candidate
        # Another process created it first: use theirs.
        winner = await self._store.get(purpose, version)
        if winner is None:  # pragma: no cover - insert refused but no row: RLS misconfigured
            raise CryptoError("data key could not be created")
        return winner

    async def _unwrap(self, stored: StoredKey) -> bytes:
        cached = self._cache.get(stored.household_id, stored.purpose, stored.version)
        if cached is not None:
            return cached
        dek = unwrap_key(
            self._kek.key(stored.kek_version),
            stored.wrapped,
            household_id=stored.household_id,
            purpose=stored.purpose,
            version=stored.version,
        )
        self._cache.put(stored.household_id, stored.purpose, stored.version, dek)
        return dek


INTAKE_KEY_VERSION = 1


def intake_seal(public_key: bytes, data: bytes, aad: bytes) -> bytes:
    """API side: seal an upload so that only the worker can open it (M1.2 §3.2)."""
    return seal_to(public_key, data, aad)


class IntakeOpener:
    """Worker side: the intake key pair, derived from the current KEK. Never printed."""

    __slots__ = ("_private", "public_key", "version")

    def __init__(self, kek: Kek) -> None:
        self.version = INTAKE_KEY_VERSION
        self._private = intake_private_key(kek.key(INTAKE_KEY_VERSION))
        self.public_key = intake_public_key(self._private)

    def open(self, sealed: bytes, aad: bytes) -> bytes:
        return open_intake(self._private, sealed, aad)

    def __repr__(self) -> str:
        return f"IntakeOpener(version={self.version})"
