"""Envelope encryption, household data keys and the encrypted blob store (M1.1 §3.2)."""

from __future__ import annotations

import asyncio
import base64
import dataclasses
import hashlib
from collections.abc import Coroutine
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from uuid import UUID
from zoneinfo import ZoneInfo

import pytest
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from dollarguru.contexts.platform.application.keys import (
    CACHE_TTL,
    CryptoError,
    HouseholdKeys,
    Kek,
    KeyCache,
    KeyPurpose,
    StoredKey,
    row_aad,
)
from dollarguru.contexts.platform.domain import crypto
from dollarguru.contexts.platform.infrastructure.blobs import FileBlobStore
from dollarguru.core.secrets import SecretError, SecretValue

HH = UUID("00000000-0000-4000-8000-000000000001")
OTHER = UUID("00000000-0000-4000-8000-000000000002")
T0 = datetime(2027, 1, 4, 12, tzinfo=UTC)
KEK = bytes(range(32))


class MovingClock:
    def __init__(self) -> None:
        self.at = T0

    def now(self) -> datetime:
        return self.at

    def today(self, tz: ZoneInfo | None = None) -> date:  # pragma: no cover - unused
        return self.at.date()


class MemoryKeyStore:
    def __init__(self, household: UUID = HH) -> None:
        self.hh = household
        self.rows: dict[tuple[UUID, KeyPurpose, int], StoredKey] = {}
        self.gets = 0
        self.steal_next = False

    async def household(self) -> UUID:
        return self.hh

    async def latest(self, purpose: KeyPurpose) -> StoredKey | None:
        mine = [k for (h, p, _), k in self.rows.items() if h == self.hh and p == purpose]
        return max(mine, key=lambda k: k.version, default=None)

    async def get(self, purpose: KeyPurpose, version: int) -> StoredKey | None:
        self.gets += 1
        return self.rows.get((self.hh, purpose, version))

    async def insert(self, key: StoredKey) -> bool:
        if self.steal_next:
            # Simulates another process winning the race with its own key.
            self.steal_next = False
            winner = dataclasses.replace(
                key,
                wrapped=crypto.wrap_key(
                    KEK,
                    crypto.new_key(),
                    household_id=key.household_id,
                    purpose=key.purpose,
                    version=key.version,
                ),
            )
            self.rows[(key.household_id, key.purpose, key.version)] = winner
            return False
        k = (key.household_id, key.purpose, key.version)
        if k in self.rows:
            return False
        self.rows[k] = key
        return True


class Secrets:
    def __init__(self, values: dict[str, str]) -> None:
        self.values = values

    def has(self, name: str) -> bool:
        return name in self.values

    def get(self, name: str) -> SecretValue:
        return SecretValue(self.values[name])


def keys(store: MemoryKeyStore | None = None, clock: MovingClock | None = None) -> HouseholdKeys:
    return HouseholdKeys(store or MemoryKeyStore(), Kek({1: KEK}), KeyCache(clock or MovingClock()))


def run[T](coro: Coroutine[object, object, T]) -> T:
    return asyncio.run(coro)


# --- domain primitives ------------------------------------------------------------------------


def test_wrap_round_trip_and_binding() -> None:
    dek = crypto.new_key()
    w = crypto.wrap_key(KEK, dek, household_id=HH, purpose=KeyPurpose.PAYLOAD, version=1)
    assert crypto.unwrap_key(KEK, w, household_id=HH, purpose=KeyPurpose.PAYLOAD, version=1) == dek
    for hh, purpose, version in [
        (OTHER, KeyPurpose.PAYLOAD, 1),
        (HH, KeyPurpose.CREDENTIAL, 1),
        (HH, KeyPurpose.PAYLOAD, 2),
    ]:
        with pytest.raises(CryptoError):
            crypto.unwrap_key(KEK, w, household_id=hh, purpose=purpose, version=version)
    with pytest.raises(CryptoError):
        crypto.unwrap_key(bytes(32), w, household_id=HH, purpose=KeyPurpose.PAYLOAD, version=1)


def test_unwrap_rejects_wrapped_value_of_wrong_length() -> None:
    nonce = bytes(12)
    short = nonce + AESGCM(KEK).encrypt(nonce, b"short", b"dg-dek|%s|payload|1" % str(HH).encode())
    with pytest.raises(CryptoError):
        crypto.unwrap_key(KEK, short, household_id=HH, purpose=KeyPurpose.PAYLOAD, version=1)


def test_keys_must_be_32_bytes() -> None:
    with pytest.raises(CryptoError):
        crypto.seal(b"short", b"x", b"")
    with pytest.raises(CryptoError):
        crypto.wrap_key(KEK, b"short", household_id=HH, purpose=KeyPurpose.PAYLOAD, version=1)


def test_seal_round_trip_is_bound_to_row_and_randomised() -> None:
    key = crypto.new_key()
    aad = row_aad("raw_record", HH, "r1")
    a = crypto.seal(key, b"payload", aad)
    b = crypto.seal(key, b"payload", aad)
    assert a != b  # fresh nonce every time
    assert a[0] == crypto.SEAL_FORMAT
    assert crypto.open_sealed(key, a, aad) == b"payload"
    with pytest.raises(CryptoError):
        crypto.open_sealed(key, a, row_aad("raw_record", HH, "r2"))
    with pytest.raises(CryptoError):
        crypto.open_sealed(crypto.new_key(), a, aad)
    tampered = a[:-1] + bytes([a[-1] ^ 1])
    with pytest.raises(CryptoError):
        crypto.open_sealed(key, tampered, aad)
    with pytest.raises(CryptoError):
        crypto.open_sealed(key, b"", aad)
    with pytest.raises(CryptoError):
        crypto.open_sealed(key, bytes([9]) + a[1:], aad)
    with pytest.raises(CryptoError):
        crypto.open_sealed(key, bytes([crypto.SEAL_FORMAT]), aad)


def test_keyed_hash_is_stable_keyed_and_not_plain_sha() -> None:
    k1, k2 = crypto.new_key(), crypto.new_key()
    h = crypto.keyed_hash(k1, b"data")
    assert h == crypto.keyed_hash(k1, b"data")
    assert h != crypto.keyed_hash(k2, b"data")
    assert h.startswith("hmac:")
    assert h.removeprefix("hmac:") != hashlib.sha256(b"data").hexdigest()


def test_row_aad_joins_parts() -> None:
    assert row_aad("a", 1, HH) == f"a|1|{HH}".encode()


# --- Kek ----------------------------------------------------------------------------------------


def test_kek_validation_and_versions() -> None:
    with pytest.raises(SecretError):
        Kek({})
    with pytest.raises(SecretError):
        Kek({1: b"short"})
    with pytest.raises(SecretError):
        Kek({0: KEK})
    kek = Kek({1: KEK, 2: bytes(32)})
    assert kek.current == 2
    assert kek.key(1) == KEK
    with pytest.raises(SecretError, match="kek_v3"):
        kek.key(3)
    assert "versions=[1, 2]" in repr(kek)
    assert KEK.hex() not in repr(kek)


def test_kek_from_store_and_base64() -> None:
    b64 = base64.b64encode(KEK).decode()
    kek = Kek.from_store(Secrets({"kek_v1": b64 + "\n", "kek_v3": b64}))
    assert kek.current == 3
    assert Kek.from_base64(b64).key(1) == KEK
    with pytest.raises(SecretError, match="not base64"):
        Kek.from_base64("not base64!")
    with pytest.raises(SecretError):
        Kek.from_store(Secrets({}))


# --- KeyCache -----------------------------------------------------------------------------------


def test_key_cache_expires() -> None:
    clock = MovingClock()
    cache = KeyCache(clock)
    cache.put(HH, KeyPurpose.PAYLOAD, 1, b"k")
    assert cache.get(HH, KeyPurpose.PAYLOAD, 1) == b"k"
    assert cache.get(OTHER, KeyPurpose.PAYLOAD, 1) is None
    clock.at += CACHE_TTL + timedelta(seconds=1)
    assert cache.get(HH, KeyPurpose.PAYLOAD, 1) is None
    cache.put(HH, KeyPurpose.PAYLOAD, 1, b"k")
    cache.clear()
    assert cache.get(HH, KeyPurpose.PAYLOAD, 1) is None


# --- HouseholdKeys ------------------------------------------------------------------------------


def test_cipher_creates_key_on_first_use_and_reuses_it() -> None:
    store = MemoryKeyStore()
    hk = keys(store)
    c1 = run(hk.cipher(KeyPurpose.PAYLOAD))
    c2 = run(hk.cipher(KeyPurpose.PAYLOAD))
    assert c1.version == c2.version == 1
    assert len(store.rows) == 1
    sealed = c1.seal(b"hello", b"aad")
    assert run(hk.open(KeyPurpose.PAYLOAD, 1, sealed, b"aad")) == b"hello"
    assert c1.hash(b"x") == c2.hash(b"x")
    assert repr(c1) == "HouseholdCipher(version=1)"


def test_purposes_have_separate_keys() -> None:
    hk = keys()
    payload = run(hk.cipher(KeyPurpose.PAYLOAD))
    cred = run(hk.cipher(KeyPurpose.CREDENTIAL))
    sealed = cred.seal(b"secret", b"aad")
    with pytest.raises(CryptoError):
        run(hk.open(KeyPurpose.PAYLOAD, payload.version, sealed, b"aad"))


def test_rotate_keeps_old_versions_readable_and_hash_stable() -> None:
    store = MemoryKeyStore()
    hk = keys(store)
    c1 = run(hk.cipher(KeyPurpose.PAYLOAD))
    old = c1.seal(b"old", b"aad")
    assert run(hk.rotate(KeyPurpose.PAYLOAD)) == 2
    c2 = run(hk.cipher(KeyPurpose.PAYLOAD))
    assert c2.version == 2
    assert run(hk.open(KeyPurpose.PAYLOAD, 1, old, b"aad")) == b"old"
    assert c2.hash(b"same") == c1.hash(b"same")
    assert run(hk.rotate(KeyPurpose.CREDENTIAL)) == 1


def test_missing_version_and_cache_hit_avoid_store() -> None:
    store = MemoryKeyStore()
    clock = MovingClock()
    hk = keys(store, clock)
    run(hk.cipher(KeyPurpose.PAYLOAD))
    before = store.gets
    run(hk.key(KeyPurpose.PAYLOAD, 1))
    assert store.gets == before  # served from cache
    clock.at += CACHE_TTL + timedelta(minutes=1)
    run(hk.key(KeyPurpose.PAYLOAD, 1))
    assert store.gets == before + 1
    with pytest.raises(CryptoError):
        run(hk.key(KeyPurpose.PAYLOAD, 7))


def test_create_race_uses_the_winners_key() -> None:
    store = MemoryKeyStore()
    store.steal_next = True
    hk = keys(store)
    c = run(hk.cipher(KeyPurpose.PAYLOAD))
    sealed = c.seal(b"v", b"aad")
    # A fresh process (empty cache) reads the stored winner and can open it.
    assert run(keys(store).open(KeyPurpose.PAYLOAD, 1, sealed, b"aad")) == b"v"


def test_wrapped_key_copied_to_another_household_does_not_unwrap() -> None:
    store = MemoryKeyStore()
    run(keys(store).cipher(KeyPurpose.PAYLOAD))
    stolen = store.rows[(HH, KeyPurpose.PAYLOAD, 1)]
    other = MemoryKeyStore(OTHER)
    other.rows[(OTHER, KeyPurpose.PAYLOAD, 1)] = dataclasses.replace(stolen, household_id=OTHER)
    with pytest.raises(CryptoError):
        run(keys(other).cipher(KeyPurpose.PAYLOAD))


# --- FileBlobStore ------------------------------------------------------------------------------


def test_blob_round_trip_dedupes_and_deletes(tmp_path: Path) -> None:
    hk = keys()
    blobs = FileBlobStore(tmp_path)
    cipher = run(hk.cipher(KeyPurpose.PAYLOAD))
    ref = blobs.put(HH, cipher, b"%PDF statement")
    again = blobs.put(HH, cipher, b"%PDF statement")
    assert ref == again
    assert ref.size == len(b"%PDF statement")
    files = [p for p in tmp_path.rglob("*") if p.is_file()]
    assert len(files) == 1
    assert b"statement" not in files[0].read_bytes()
    assert files[0].stat().st_mode & 0o777 == 0o600
    assert run(blobs.get(HH, hk, ref.blob_id)) == b"%PDF statement"
    assert blobs.delete(HH, ref.blob_id)
    assert not blobs.delete(HH, ref.blob_id)


def test_blob_moved_to_another_household_does_not_open(tmp_path: Path) -> None:
    hk = keys()
    blobs = FileBlobStore(tmp_path)
    ref = blobs.put(HH, run(hk.cipher(KeyPurpose.PAYLOAD)), b"data")
    src = next(p for p in tmp_path.rglob("*") if p.is_file())
    dest = tmp_path / str(OTHER) / ref.blob_id[:2] / ref.blob_id
    dest.parent.mkdir(parents=True)
    dest.write_bytes(src.read_bytes())
    with pytest.raises(CryptoError):
        run(blobs.get(OTHER, hk, ref.blob_id))


def test_blob_ids_are_validated(tmp_path: Path) -> None:
    blobs = FileBlobStore(tmp_path)
    with pytest.raises(ValueError, match="not a blob id"):
        blobs.delete(HH, "../../etc/passwd")
