"""The age-encrypted secrets vault (ADR-012, docs/specs/M0.6.md §4.4).

The vault is one file, `secrets.age`: a JSON object `{"version": 1, "secrets": {name: value}}`
encrypted to a single age X25519 identity. The identity never touches the host disk: on macOS it
lives in the Keychain, on Linux in a TPM-sealed systemd credential (or root-only tmpfs), and it
reaches this code on stdin.

`unlock` decrypts in memory and writes each service only the entries the manifest
(`infra/secrets-manifest.yaml`) gives it, into its own folder of the RAM-only `dg-secrets`
volume, files mode 0400 owned by that service's uid.

Nothing here prints a secret. The one exception is `rotation_sql`, which renders an
`ALTER ROLE ... PASSWORD` statement for piping straight into psql (the CLI refuses a terminal).
"""

from __future__ import annotations

import base64
import json
import os
import secrets
import shutil
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Self, cast

import pyrage  # pyright: ignore[reportMissingTypeStubs] - no stubs; typed via _age below
import yaml

from dollarguru.core.secrets import SecretError, check_name

# pyrage ships no type stubs; everything goes through this one untyped handle.
_age: Any = pyrage
AgeIdentity = Any  # pyrage.x25519.Identity

VERSION = 1
MARKER = ".unlocked"

# Database roles whose passwords the vault holds (infra/postgres/roles.sql). `postgres` is the
# cluster superuser, used only over the Postgres container's Unix socket.
DB_ROLES = (
    "dg_owner",
    "dg_app",
    "dg_dispatcher",
    "dg_auth",
    "dg_fx",
    "dg_queue",
    "dg_backup",
    "dg_ops",  # M0.8: console operator pages (read only)
    "dg_jobctl",  # M0.8: console job Retry/Cancel
    "dg_cred",  # M1.1: connection credentials
    "dg_sched",  # M1.1: which connections are due
    "dg_compact",  # M1.1: /v1/sync log cleanup
)


def password_name(role: str) -> str:
    return f"{role}_password"


def generated_defaults() -> dict[str, str]:
    """What `vault init` creates: random database passwords, the KEK and the restic password."""
    values = {password_name(r): secrets.token_hex(24) for r in ("postgres", *DB_ROLES)}
    # Key-encryption key for M1.1's KeyProvider (per-file data keys are wrapped with it).
    values["kek_v1"] = base64.b64encode(secrets.token_bytes(32)).decode()
    # restic repository password; also printed once for the recovery kit.
    values["restic_password"] = secrets.token_urlsafe(32)
    return values


def missing_defaults(vault: Vault) -> dict[str, str]:
    """Generated values a vault made by an older release lacks (e.g. a role added later).

    Only names that are absent: an existing value is never replaced, because the database and
    backups already depend on it.
    """
    return {k: v for k, v in generated_defaults().items() if k not in vault.values}


def parse_identity(text: str) -> AgeIdentity:
    line = text.strip()
    try:
        return _age.x25519.Identity.from_str(line)
    except _age.IdentityError:
        raise SecretError("the vault identity is not a valid age X25519 identity") from None


def new_identity() -> str:
    return str(_age.x25519.Identity.generate())


def recipient_of(identity: AgeIdentity) -> str:
    """The identity's public recipient (`age1...`): safe to show, used as a fingerprint."""
    return str(identity.to_public())


@dataclass(frozen=True, slots=True)
class Vault:
    values: Mapping[str, str] = field(default_factory=lambda: cast(dict[str, str], {}))

    @classmethod
    def decrypt(cls, data: bytes, identity: AgeIdentity) -> Self:
        try:
            plain = _age.decrypt(data, [identity])
        except _age.DecryptError:
            raise SecretError("the vault does not open with this identity") from None
        doc = json.loads(plain)
        if not isinstance(doc, dict) or doc.get("version") != VERSION:  # pyright: ignore[reportUnknownMemberType]
            raise SecretError("unsupported vault format")
        raw = cast(dict[str, Any], doc)["secrets"]
        if not isinstance(raw, dict):
            raise SecretError("unsupported vault format")
        values: dict[str, str] = {}
        for k, v in cast(dict[object, object], raw).items():
            if not isinstance(k, str) or not isinstance(v, str) or not v:
                raise SecretError("vault entries must be non-empty strings")
            values[check_name(k)] = v
        return cls(values)

    def encrypt(self, identity: AgeIdentity) -> bytes:
        doc = {"version": VERSION, "secrets": dict(sorted(self.values.items()))}
        return _age.encrypt(json.dumps(doc).encode(), [identity.to_public()])

    def names(self) -> list[str]:
        return sorted(self.values)

    def with_value(self, name: str, value: str) -> Vault:
        if not value:
            raise SecretError("a secret cannot be empty")
        return Vault({**self.values, check_name(name): value})

    def without(self, name: str) -> Vault:
        if name not in self.values:
            raise SecretError(f"no secret called {name!r}")
        return Vault({k: v for k, v in self.values.items() if k != name})


def read_vault(path: Path, identity: AgeIdentity) -> Vault:
    try:
        data = path.read_bytes()
    except FileNotFoundError:
        raise SecretError(f"no vault at {path}") from None
    return Vault.decrypt(data, identity)


def write_vault(path: Path, vault: Vault, identity: AgeIdentity) -> None:
    """Atomically replace the vault file (mode 0600); the previous file is kept as `.prev`."""
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    tmp = path.with_suffix(".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "wb") as fh:
        fh.write(vault.encrypt(identity))
        fh.flush()
        os.fsync(fh.fileno())
    if path.exists():
        shutil.copy2(path, path.with_suffix(".prev"))
    tmp.replace(path)


# ------------------------------------------------------------------------------ manifest


@dataclass(frozen=True, slots=True)
class ServiceSecrets:
    service: str
    uid: int
    required: tuple[str, ...]
    optional: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class Manifest:
    services: tuple[ServiceSecrets, ...]

    @classmethod
    def load(cls, path: Path) -> Self:
        return cls.parse(yaml.safe_load(path.read_text(encoding="utf-8")))

    @classmethod
    def parse(cls, doc: object) -> Self:
        if not isinstance(doc, dict) or "services" not in doc:
            raise SecretError("secrets manifest needs a 'services' mapping")
        services_raw = cast(dict[str, Any], doc)["services"]
        if not isinstance(services_raw, dict):
            raise SecretError("secrets manifest needs a 'services' mapping")
        out: list[ServiceSecrets] = []
        for name, spec_raw in cast(dict[str, Any], services_raw).items():
            if not isinstance(spec_raw, dict):
                raise SecretError(f"service {name!r}: expected a mapping")
            spec = cast(dict[str, Any], spec_raw)
            uid = spec.get("uid")
            if not isinstance(uid, int) or isinstance(uid, bool) or uid < 0:
                raise SecretError(f"service {name!r}: uid must be a non-negative integer")
            required = tuple(
                check_name(str(n)) for n in cast(list[object], spec.get("secrets", []))
            )
            optional = tuple(
                check_name(str(n)) for n in cast(list[object], spec.get("optional", []))
            )
            if set(required) & set(optional):
                raise SecretError(f"service {name!r}: a secret is both required and optional")
            out.append(ServiceSecrets(check_name(name), uid, required, optional))
        return cls(tuple(out))

    def service(self, name: str) -> ServiceSecrets:
        for s in self.services:
            if s.service == name:
                return s
        raise SecretError(f"no service {name!r} in the secrets manifest")


def _write_file(path: Path, value: str, uid: int | None) -> None:
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o400)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        fh.write(value)
    if uid is not None:
        os.chown(path, uid, uid)


def unlock(
    vault: Vault,
    manifest: Manifest,
    out_dir: Path,
    *,
    services: Iterable[str] | None = None,
    chown: bool | None = None,
) -> dict[str, list[str]]:
    """Write each service's folder under `out_dir`; return the names written per service.

    Every required entry must be in the vault, or nothing is written. Folders are updated in
    place (each file replaced by rename, stale files removed), never swapped: running containers
    bind-mount their folder, so replacing the folder itself would leave them a deleted directory.
    `chown` defaults to "running as root" (the vault container); tests run unprivileged.
    """
    chown = (os.geteuid() == 0) if chown is None else chown
    wanted = manifest.services if services is None else tuple(manifest.service(s) for s in services)
    missing = sorted({n for s in wanted for n in s.required if n not in vault.values})
    if missing:
        raise SecretError(f"the vault is missing required secrets: {', '.join(missing)}")
    written: dict[str, list[str]] = {}
    for svc in wanted:
        names = [*svc.required, *(n for n in svc.optional if n in vault.values)]
        folder = out_dir / svc.service
        folder.mkdir(mode=0o700, exist_ok=True)
        folder.chmod(0o700)
        for n in names:
            tmp = folder / f".{n}.tmp"
            tmp.unlink(missing_ok=True)
            _write_file(tmp, vault.values[n], svc.uid if chown else None)
            tmp.replace(folder / n)
        for stale in set(os.listdir(folder)) - set(names):
            (folder / stale).unlink()
        folder.chmod(0o500)
        if chown:
            os.chown(folder, svc.uid, svc.uid)
        written[svc.service] = names
    (out_dir / MARKER).write_text("unlocked\n", encoding="utf-8")
    return written


def rotation_sql(role: str, password: str) -> str:
    """`ALTER ROLE` for psql's stdin. Roles and passwords are ours (hex), quoted anyway."""
    if role not in DB_ROLES:
        raise SecretError(f"{role!r} is not a DollarGuru database role")
    quoted = password.replace("'", "''")
    return f"ALTER ROLE {role} PASSWORD '{quoted}';\n"
