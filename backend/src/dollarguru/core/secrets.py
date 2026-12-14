"""Secrets: the `SecretStore` port and a value type that refuses to leak (CLAUDE.md #7).

Every secret the backend uses (database passwords, provider keys, the key-encryption key) is read
through a `SecretStore`. Adapters live in `dollarguru.secretstore` (files in prod, a dev folder
in development, AWS Secrets Manager in M0.9); see docs/specs/M0.6.md §4.4.

`SecretValue` keeps the plain text out of `repr`, `str`, f-strings, logging and pickles, so a
secret that ends up in an exception, a log line or a traceback shows as `SecretValue('***')`.
Code that really needs the value calls `reveal()`, which is easy to grep for.
"""

from __future__ import annotations

import re
from typing import NoReturn, Protocol

from dollarguru.core.errors import DomainError

# Names are file names in the adapters, so keep them to a safe alphabet.
_NAME = re.compile(r"^[a-z][a-z0-9_]{0,63}$")


class SecretError(DomainError):
    """A secret name is invalid, or a secret is missing or empty."""


def check_name(name: str) -> str:
    if not _NAME.fullmatch(name):
        raise SecretError(f"invalid secret name {name!r}: use lower-case letters, digits and _")
    return name


class SecretValue:
    """A secret string. Its text is only available through `reveal()`."""

    __slots__ = ("__value",)

    def __init__(self, value: str) -> None:
        if not value:
            raise SecretError("a secret cannot be empty")
        self.__value = value

    def reveal(self) -> str:
        return self.__value

    def __repr__(self) -> str:
        return "SecretValue('***')"

    __str__ = __repr__

    def __format__(self, format_spec: str) -> str:
        return repr(self)

    def __eq__(self, other: object) -> bool:
        return isinstance(other, SecretValue) and other.reveal() == self.__value

    def __hash__(self) -> int:
        return hash(self.__value)

    def __reduce__(self) -> NoReturn:
        raise TypeError("SecretValue cannot be pickled")


class SecretStore(Protocol):
    """Read-only access to named secrets."""

    def get(self, name: str) -> SecretValue:
        """The secret called `name`; raises `SecretError` if it is missing."""
        ...

    def has(self, name: str) -> bool:
        """Whether the secret exists (it is not read)."""
        ...
