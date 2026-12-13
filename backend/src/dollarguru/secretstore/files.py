"""Secrets as files, one per name (the prod adapter).

In prod the folder is this service's read-only slice of the `dg-secrets` tmpfs volume, written
by `vault unlock` (docs/specs/M0.6.md §4.4). Files are read on every `get`, so a re-unlock (a
rotated password) is picked up by the next connection without a restart.
"""

from __future__ import annotations

from pathlib import Path

from dollarguru.core.secrets import SecretError, SecretValue, check_name

MAX_BYTES = 64 * 1024


class FileSecretStore:
    def __init__(self, folder: Path) -> None:
        self._folder = folder

    def _path(self, name: str) -> Path:
        return self._folder / check_name(name)

    def has(self, name: str) -> bool:
        return self._path(name).is_file()

    def get(self, name: str) -> SecretValue:
        path = self._path(name)
        try:
            with path.open("rb") as fh:
                data = fh.read(MAX_BYTES + 1)
        except FileNotFoundError:
            raise SecretError(f"secret {name!r} is not available to this service") from None
        if len(data) > MAX_BYTES:
            raise SecretError(f"secret {name!r} is larger than {MAX_BYTES} bytes")
        text = data.decode("utf-8").rstrip("\n")
        if not text:
            raise SecretError(f"secret {name!r} is empty")
        return SecretValue(text)
