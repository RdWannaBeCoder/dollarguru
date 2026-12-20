"""The vault CLI (docs/specs/M0.6.md §4.4), run in the `vault` container or a one-off app container.

The age identity always arrives on **stdin** (first line), never in argv or the environment, so
it does not show up in `ps`, shell history or `docker inspect`. Host scripts read it from the
macOS Keychain or a systemd credential and pipe it in.

    vault keygen                                  # a new identity on stdout (for the Keychain)
    vault init      --vault F                     # stdin: identity. Prints the recovery kit once
    vault list      --vault F                     # stdin: identity. Names only
    vault fingerprint                             # stdin: identity. Its public age1... recipient
    vault set NAME  --vault F                     # stdin: identity, then the value
    vault unset NAME --vault F                    # stdin: identity
    vault check     --vault F --manifest M        # stdin: identity. Required entries present?
    vault unlock    --vault F --manifest M --out D [--service S ...]
    vault rotate-db-password ROLE --vault F       # stdin: identity. SQL for psql on stdout (no TTY)
    vault rekey     --vault F                     # stdin: old identity, then the new one
    vault hold      --dir D                       # keeps the RAM-only secrets volume mounted

There is deliberately no command that prints one stored secret.
"""

from __future__ import annotations

import argparse
import secrets
import signal
import sys
import threading
from pathlib import Path
from typing import TextIO

from dollarguru.core.secrets import SecretError
from dollarguru.secretstore.vault import (
    DB_ROLES,
    MARKER,
    AgeIdentity,
    Manifest,
    Vault,
    generated_defaults,
    missing_defaults,
    new_identity,
    parse_identity,
    password_name,
    read_vault,
    recipient_of,
    rotation_sql,
    unlock,
    write_vault,
)

DEFAULT_VAULT = "/vault/secrets.age"
DEFAULT_MANIFEST = "/etc/dollarguru/secrets-manifest.yaml"


def _read_lines(stdin: TextIO, count: int) -> list[str]:
    lines = [stdin.readline() for _ in range(count)]
    if any(not line.strip() for line in lines):
        raise SecretError(f"expected {count} non-empty line(s) on stdin")
    return [line.strip() for line in lines]


def _cmd_init(args: argparse.Namespace, stdin: TextIO, out: TextIO) -> int:
    path = Path(args.vault)
    if path.exists():
        raise SecretError(f"a vault already exists at {path}; use `vault set` or `vault rekey`")
    [identity_text] = _read_lines(stdin, 1)
    identity = parse_identity(identity_text)
    vault = Vault(generated_defaults())
    write_vault(path, vault, identity)
    out.write(
        "DollarGuru recovery kit. Store both lines in your password manager now; they are not\n"
        "shown again. Without them, backups cannot be restored.\n"
        f"  vault identity:  {identity_text}\n"
        f"  restic password: {vault.values['restic_password']}\n"
        f"Vault created at {path} for recipient {recipient_of(identity)} "
        f"with {len(vault.values)} entries.\n"
    )
    return 0


def _open(args: argparse.Namespace, stdin: TextIO) -> tuple[Vault, Path, str]:
    [identity_text] = _read_lines(stdin, 1)
    path = Path(args.vault)
    return read_vault(path, parse_identity(identity_text)), path, identity_text


def main(
    argv: list[str] | None = None, stdin: TextIO | None = None, out: TextIO | None = None
) -> int:
    in_ = sys.stdin if stdin is None else stdin
    out_ = sys.stdout if out is None else out
    parser = argparse.ArgumentParser(prog="dollarguru-vault")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("keygen")
    sub.add_parser("fingerprint")
    for name in (
        "init",
        "list",
        "check",
        "unlock",
        "rekey",
        "set",
        "unset",
        "rotate-db-password",
        "add-missing",
    ):
        p = sub.add_parser(name)
        p.add_argument("--vault", default=DEFAULT_VAULT)
        if name in ("check", "unlock"):
            p.add_argument("--manifest", default=DEFAULT_MANIFEST)
        if name == "unlock":
            p.add_argument("--out", required=True)
            p.add_argument("--service", action="append")
        if name in ("set", "unset"):
            p.add_argument("name")
        if name == "rotate-db-password":
            p.add_argument("role", choices=DB_ROLES)
    hold = sub.add_parser("hold")
    hold.add_argument("--dir", required=True)
    args = parser.parse_args(argv)
    try:
        return _dispatch(args, in_, out_)
    except SecretError as exc:
        sys.stderr.write(f"vault: {exc}\n")
        return 2


def _dispatch(args: argparse.Namespace, stdin: TextIO, out: TextIO) -> int:  # noqa: PLR0911, PLR0912 - one branch per command
    cmd: str = args.command
    if cmd == "keygen":
        out.write(new_identity() + "\n")
        return 0
    if cmd == "fingerprint":
        [identity_text] = _read_lines(stdin, 1)
        out.write(recipient_of(parse_identity(identity_text)) + "\n")
        return 0
    if cmd == "init":
        return _cmd_init(args, stdin, out)
    if cmd == "rekey":
        old_text, new_text = _read_lines(stdin, 2)
        path = Path(args.vault)
        vault = read_vault(path, parse_identity(old_text))
        new = parse_identity(new_text)
        write_vault(path, vault, new)
        out.write(f"vault re-encrypted for {recipient_of(new)}\n")
        return 0
    if cmd == "hold":
        return _hold(Path(args.dir))
    vault, path, identity_text = _open(args, stdin)
    identity = parse_identity(identity_text)
    if cmd == "list":
        out.write("".join(f"{n}\n" for n in vault.names()))
        return 0
    if cmd == "set":
        value = stdin.read().rstrip("\n")
        write_vault(path, vault.with_value(args.name, value), identity)
        out.write(f"set {args.name}\n")
        return 0
    if cmd == "add-missing":
        return _add_missing(vault, path, identity, out)
    if cmd == "unset":
        write_vault(path, vault.without(args.name), identity)
        out.write(f"removed {args.name}\n")
        return 0
    if cmd == "check":
        manifest = Manifest.load(Path(args.manifest))
        missing = sorted(
            {n for s in manifest.services for n in s.required if n not in vault.values}
        )
        if missing:
            out.write("missing: " + ", ".join(missing) + "\n")
            return 1
        out.write(f"ok: {len(vault.values)} entries, every required secret present\n")
        return 0
    if cmd == "unlock":
        written = unlock(
            vault, Manifest.load(Path(args.manifest)), Path(args.out), services=args.service
        )
        out.write("".join(f"{svc}: {len(names)} secret(s)\n" for svc, names in written.items()))
        return 0
    # rotate-db-password
    if out.isatty():
        raise SecretError("rotate-db-password writes SQL with the new password: pipe it to psql")
    new_password = secrets.token_hex(24)
    write_vault(path, vault.with_value(password_name(args.role), new_password), identity)
    out.write(rotation_sql(args.role, new_password))
    return 0


def _add_missing(vault: Vault, path: Path, identity: AgeIdentity, out: TextIO) -> int:
    """Generate any default entry a newer release expects (new DB roles, kek_v1); names only."""
    added = missing_defaults(vault)
    if added:
        updated = vault
        for name, value in added.items():
            updated = updated.with_value(name, value)
        write_vault(path, updated, identity)
    out.write("".join(f"added {n}\n" for n in sorted(added)) or "nothing to add\n")
    return 0


def _hold(folder: Path) -> int:
    """Keep the tmpfs secrets volume mounted (Docker unmounts it, wiping it, when unused)."""
    folder.mkdir(parents=True, exist_ok=True)
    stop = threading.Event()
    signal.signal(signal.SIGTERM, lambda *_: stop.set())
    signal.signal(signal.SIGINT, lambda *_: stop.set())
    sys.stdout.write(f"holding {folder}; unlocked: {(folder / MARKER).exists()}\n")
    sys.stdout.flush()
    stop.wait()
    return 0


if __name__ == "__main__":
    sys.exit(main())
