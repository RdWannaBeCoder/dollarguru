"""SecretStore adapters and the age-encrypted vault (docs/specs/M0.6.md §4.4).

- `files`: one file per secret under a folder (prod: `/run/dg-secrets`, a RAM-only volume).
- `dev`: the generated dev passwords under `infra/.secrets/`; refuses unless DG_ENV=dev.
- `vault`: the age-encrypted vault file and its unlock into per-service folders.

`from_env()` picks the adapter from DG_SECRET_STORE. Like `db/`, this package imports only core.
"""

from __future__ import annotations

import os
from collections.abc import Mapping
from pathlib import Path

from dollarguru.core.secrets import SecretError, SecretStore
from dollarguru.secretstore.dev import DevSecretStore
from dollarguru.secretstore.files import FileSecretStore

DEFAULT_DIR = "/run/dg-secrets"


def from_env(env: Mapping[str, str] | None = None) -> SecretStore | None:
    """The configured store, or None when DG_SECRET_STORE is unset (dev and tests use env URLs)."""
    env = os.environ if env is None else env
    kind = env.get("DG_SECRET_STORE", "")
    if not kind:
        return None
    if kind == "files":
        return FileSecretStore(Path(env.get("DG_SECRET_DIR", DEFAULT_DIR)))
    if kind == "dev":
        return DevSecretStore(Path(env.get("DG_SECRET_DIR", "infra/.secrets")), env)
    raise SecretError(f"unknown DG_SECRET_STORE {kind!r} (expected files or dev)")


__all__ = ["DevSecretStore", "FileSecretStore", "from_env"]
