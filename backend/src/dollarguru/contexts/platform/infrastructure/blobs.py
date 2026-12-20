"""`BlobStore` over the `blobs` volume (docs/specs/M1.1.md §3.2; volume created by M0.6).

Each blob is sealed with the household's `payload` data key before it touches the disk, under a
name derived from a keyed hash of its content, so the file names reveal nothing and storing the
same file twice keeps one copy. Layout: `<root>/<household>/<id[:2]>/<id>`. First used by M1.2's
statement uploads; M1.1 ships it with tests.
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass
from pathlib import Path
from uuid import UUID

from dollarguru.contexts.platform.application.keys import (
    HouseholdCipher,
    HouseholdKeys,
    KeyPurpose,
    row_aad,
)

_ID = re.compile(r"^[0-9a-f]{64}$")


@dataclass(frozen=True, slots=True)
class BlobRef:
    blob_id: str
    key_version: int
    size: int


class FileBlobStore:
    def __init__(self, root: Path) -> None:
        self._root = root

    def _path(self, household_id: UUID, blob_id: str) -> Path:
        if not _ID.match(blob_id):
            raise ValueError("not a blob id")
        return self._root / str(household_id) / blob_id[:2] / blob_id

    def put(self, household_id: UUID, cipher: HouseholdCipher, data: bytes) -> BlobRef:
        blob_id = cipher.hash(data).removeprefix("hmac:")
        path = self._path(household_id, blob_id)
        if not path.exists():
            path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
            sealed = cipher.seal(data, row_aad("blob", household_id, blob_id))
            tmp = path.with_suffix(".tmp")
            fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            with os.fdopen(fd, "wb") as fh:
                fh.write(bytes([cipher.version]) + sealed)
                fh.flush()
                os.fsync(fh.fileno())
            tmp.replace(path)
        return BlobRef(blob_id, cipher.version, len(data))

    async def get(self, household_id: UUID, keys: HouseholdKeys, blob_id: str) -> bytes:
        raw = self._path(household_id, blob_id).read_bytes()
        version, sealed = raw[0], raw[1:]
        return await keys.open(
            KeyPurpose.PAYLOAD, version, sealed, row_aad("blob", household_id, blob_id)
        )

    def delete(self, household_id: UUID, blob_id: str) -> bool:
        path = self._path(household_id, blob_id)
        if not path.exists():
            return False
        path.unlink()
        return True
