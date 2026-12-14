"""The development adapter: generated dev passwords in `infra/.secrets/` (`make dev-secrets`).

It refuses to exist unless DG_ENV=dev, so a prod process can never be pointed at dev secrets.
Dev files are named `<role>_password` like the prod vault entries.
"""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path

from dollarguru.core.secrets import SecretError, SecretValue
from dollarguru.secretstore.files import FileSecretStore


class DevSecretStore:
    def __init__(self, folder: Path, env: Mapping[str, str]) -> None:
        if env.get("DG_ENV") != "dev":
            raise SecretError("the dev secret store is only allowed when DG_ENV=dev")
        self._files = FileSecretStore(folder)

    def has(self, name: str) -> bool:
        return self._files.has(name)

    def get(self, name: str) -> SecretValue:
        return self._files.get(name)
