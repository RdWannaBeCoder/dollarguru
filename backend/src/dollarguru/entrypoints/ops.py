"""Backups, restores and the restore drill (docs/specs/M0.6.md §4.7, §4.8). Runs in the ops image.

    ops backup --run-id ID [--tag T]     dump + manifest + vault (stdin) + blobs -> restic
    ops backup-due                       exit 0 if no backup has succeeded today
    ops copy                             offsite copy of the primary repo (when one is configured)
    ops check [--read-data PCT]          restic check of the primary (and offsite) repo
    ops fetch --to DIR [--snapshot ID] [--from primary|offsite] [--source-host H]
    ops manifest --out FILE              the manifest alone (row counts, audit heads, revision)
    ops drill-checks --manifest FILE     checks a restored database against its manifest
    ops record-start KIND / record-finish ID ok|failed [--detail JSON]
    ops record KIND ok|failed [--detail JSON]
    ops ping KIND [--fail]               the outside heartbeat for backup or drill (if configured)
    ops status                           newest run of each kind

Secrets come from the SecretStore (`DG_SECRET_STORE=files`): `dg_backup_password` (dumps and run
records), `dg_app_password` (the drill's isolation probe), `restic_password`, and optionally
`restic_s3_access_key_id` / `restic_s3_secret_access_key` and `heartbeat_<kind>_url`. Passwords
reach pg_dump and restic through their environment or password files, never their argv.

Settings: DG_BACKUP_REPO (primary restic repository, default /backup/restic), DG_BACKUP_OFFSITE_REPO
(e.g. s3:s3.ca-central-1.amazonaws.com/<bucket>/dollarguru; unset = no offsite copy),
DG_BACKUP_WORK (scratch, default /work), DG_BLOBS_DIR (/blobs). `backup` reads the encrypted
vault file on stdin, so this container never needs access to the host's vault folder.
"""

from __future__ import annotations

import argparse
import asyncio
import dataclasses
import hashlib
import json
import logging
import os
import shutil
import socket
import subprocess  # nosec B404 - runs restic with fixed argv lists, no shell
import sys
import uuid
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import BinaryIO, cast

import httpx
from sqlalchemy.ext.asyncio import AsyncEngine

from dollarguru.contexts.platform.domain.ops import (
    KINDS,
    BackupManifest,
    DrillProblem,
    OpsKind,
    OpsStatus,
    compare_manifest,
)
from dollarguru.contexts.platform.infrastructure import ops_store
from dollarguru.core.clock import HOUSEHOLD_TZ_DEFAULT, SystemClock
from dollarguru.core.ids import HouseholdId
from dollarguru.core.secrets import SecretError, SecretStore
from dollarguru.db.engine import SessionFactory, make_engine, make_session_factory
from dollarguru.db.schema import HEAD_REVISION
from dollarguru.db.session import household_scope, system_scope
from dollarguru.db.settings import DatabaseSettings
from dollarguru.secretstore import DEFAULT_DIR
from dollarguru.secretstore import from_env as secret_store_from_env

log = logging.getLogger("dollarguru.ops")

# Retention (docs/02 §6): 7 daily, 8 weekly, 12 monthly. Prune weekly (Sunday) to keep it cheap.
KEEP = ("--keep-daily", "7", "--keep-weekly", "8", "--keep-monthly", "12")
# Household tables probed for isolation in the drill: one per kind of data.
PROBE_TABLES = ("person", "account", "txn", "audit_log")
DUMP_NAME = "db.dump"
RAW_MANIFEST_NAME = "manifest.raw.json"  # written by infra/postgres/dump.sh, same snapshot
MANIFEST_NAME = "manifest.json"
VAULT_NAME = "secrets.age"
SUNDAY = 6


class OpsStepError(RuntimeError):
    """A step failed; the message is safe to log and to store in ops_run.detail."""


@dataclass(frozen=True, slots=True)
class OpsConfig:
    repo: str
    offsite_repo: str | None
    work: Path
    stage: Path
    blobs: Path
    secret_dir: Path
    host: str
    image: str

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> OpsConfig:
        env = os.environ if env is None else env
        return cls(
            repo=env.get("DG_BACKUP_REPO", "/backup/restic"),
            offsite_repo=env.get("DG_BACKUP_OFFSITE_REPO") or None,
            work=Path(env.get("DG_BACKUP_WORK", "/work")),
            stage=Path(env.get("DG_BACKUP_STAGE", "/stage")),
            blobs=Path(env.get("DG_BLOBS_DIR", "/blobs")),
            secret_dir=Path(env.get("DG_SECRET_DIR", DEFAULT_DIR)),
            host=env.get("DG_HOST_NAME") or socket.gethostname(),
            image=env.get("DG_IMAGE", ""),
        )


def _store() -> SecretStore:
    store = secret_store_from_env()
    if store is None:
        raise OpsStepError("ops needs DG_SECRET_STORE (files in prod, dev in development)")
    return store


def _run(argv: Sequence[str], env: Mapping[str, str], *, capture: bool = False) -> str:
    """Run a tool with a fixed argv. Its stderr is kept out of our logs (it may echo paths)."""
    result = subprocess.run(  # noqa: S603  # nosec B603 - fixed tool argv, no shell
        list(argv),
        env={**os.environ, **env},
        check=False,
        capture_output=True,
        text=True,
    )
    if result.returncode != 0:
        tail = result.stderr.strip().splitlines()[-1:] if result.stderr else []
        raise OpsStepError(f"{argv[0]} {argv[1] if len(argv) > 1 else ''} failed: {' '.join(tail)}")
    return result.stdout if capture else ""


# ---------------------------------------------------------------------------- restic


class Restic:
    def __init__(self, cfg: OpsConfig, store: SecretStore) -> None:
        self._cfg = cfg
        self._store = store
        self._password_file = str(cfg.secret_dir / "restic_password")
        if not store.has("restic_password"):
            raise OpsStepError("restic_password is not in this service's secrets")

    def _env(self, repo: str) -> dict[str, str]:
        env = {"RESTIC_REPOSITORY": repo, "RESTIC_PASSWORD_FILE": self._password_file}
        if repo.startswith("s3:"):
            for name, var in (
                ("restic_s3_access_key_id", "AWS_ACCESS_KEY_ID"),
                ("restic_s3_secret_access_key", "AWS_SECRET_ACCESS_KEY"),
            ):
                env[var] = self._store.get(name).reveal()
            env["AWS_DEFAULT_REGION"] = "ca-central-1"
        return env

    def run(self, repo: str, *args: str, capture: bool = False) -> str:
        return _run(["restic", *args], self._env(repo), capture=capture)

    def exists(self, repo: str) -> bool:
        try:
            self.run(repo, "cat", "config", capture=True)
        except OpsStepError:
            return False
        return True

    def ensure_primary(self) -> None:
        if not self.exists(self._cfg.repo):
            self.run(self._cfg.repo, "init")

    def ensure_copy_target(self, repo: str) -> None:
        if not self.exists(repo):
            # Same chunker parameters as the primary, so copies deduplicate.
            self.run(
                repo,
                "init",
                "--from-repo",
                self._cfg.repo,
                "--from-password-file",
                self._password_file,
                "--copy-chunker-params",
            )

    def copy_to(self, repo: str) -> None:
        self.ensure_copy_target(repo)
        self.run(
            repo,
            "copy",
            "--from-repo",
            self._cfg.repo,
            "--from-password-file",
            self._password_file,
        )


# ---------------------------------------------------------------------------- database


def _settings(store: SecretStore) -> DatabaseSettings:
    return DatabaseSettings.from_secrets(store)


def _backup_engines(
    store: SecretStore,
) -> tuple[SessionFactory, SessionFactory, list[AsyncEngine]]:
    """dg_backup read-only sessions, and read-write ones for run records."""
    url = _settings(store).backup_url
    if url is None:
        raise OpsStepError("dg_backup_password is not in this service's secrets")
    ro = make_engine(url, pool_size=1)
    rw = make_engine(url, pool_size=1, settings={"default_transaction_read_only": "off"})
    return make_session_factory(ro), make_session_factory(rw), [ro, rw]


async def _dispose(engines: list[AsyncEngine]) -> None:
    for e in engines:
        await e.dispose()


async def build_manifest(sessions: SessionFactory, image: str) -> BackupManifest:
    async with system_scope(sessions) as s:
        counts = await ops_store.table_counts(s)
    async with system_scope(sessions) as s:
        heads = await ops_store.audit_heads(s)
    async with system_scope(sessions) as s:
        revision = await ops_store.schema_revision(s)
        version = await ops_store.server_version(s)
    return BackupManifest(
        created_at=SystemClock().now(),
        alembic_revision=revision,
        server_version=version,
        table_counts=counts,
        audit_heads=heads,
        image=image,
    )


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


# ---------------------------------------------------------------------------- heartbeat


def ping(store: SecretStore, kind: str, *, fail: bool) -> None:
    name = f"heartbeat_{kind}_url"
    if not store.has(name):
        return
    url = store.get(name).reveal().rstrip("/") + ("/fail" if fail else "")
    try:
        httpx.post(url, content=b"", timeout=10.0)
    except httpx.HTTPError:
        log.warning("heartbeat ping for %s failed", kind)  # never log the URL


# ---------------------------------------------------------------------------- commands


AGE_HEADER = b"age-encryption.org/v1\n"
MAX_VAULT_BYTES = 1 << 20


def read_vault_ciphertext(stream: BinaryIO) -> bytes:
    """The host pipes `secrets.age` in; it is already age-encrypted, so it is stored as is."""
    data = stream.read(MAX_VAULT_BYTES + 1)
    if not data.startswith(AGE_HEADER) or len(data) > MAX_VAULT_BYTES:
        raise OpsStepError("stdin is not an age-encrypted vault file")
    return data


async def cmd_backup(cfg: OpsConfig, run_id: str, tag: str, vault: bytes) -> int:
    """Finish the backup run `run_id` after `dg-dump` wrote the dump and its raw manifest."""
    store = _store()
    _, rw, engines = _backup_engines(store)
    rid = uuid.UUID(run_id)
    try:
        try:
            detail = _backup(cfg, store, tag, vault)
        except (OpsStepError, SecretError, OSError, ValueError) as exc:
            async with system_scope(rw) as s:
                await ops_store.finish_run(s, rid, "failed", {"error": str(exc)[:500]})
            ping(store, "backup", fail=True)
            log.error("backup failed: %s", exc)
            return 1
        async with system_scope(rw) as s:
            await ops_store.finish_run(s, rid, "ok", detail)
        copied = await _offsite(cfg, store, rw)
        ping(store, "backup", fail=not copied)
        return 0 if copied else 1
    finally:
        await _dispose(engines)


async def cmd_backup_due(cfg: OpsConfig) -> int:
    """Exit 0 if no backup has succeeded today (household time zone), 1 if one has."""
    del cfg
    store = _store()
    ro, _, engines = _backup_engines(store)
    try:
        start = datetime.now(HOUSEHOLD_TZ_DEFAULT).replace(hour=0, minute=0, second=0)
        async with system_scope(ro) as s:
            done = await ops_store.last_ok(s, "backup", start.astimezone(UTC))
    finally:
        await _dispose(engines)
    return 1 if done else 0


def _backup(cfg: OpsConfig, store: SecretStore, tag: str, vault: bytes) -> dict[str, object]:
    dumped = cfg.work / "dollarguru"
    dump = dumped / DUMP_NAME
    raw = dumped / RAW_MANIFEST_NAME
    if not dump.is_file() or not raw.is_file():
        raise OpsStepError("no dump to back up (dg-dump did not run or failed)")
    manifest = dataclasses.replace(
        BackupManifest.from_json(raw.read_text(encoding="utf-8")),
        image=cfg.image,
        dump_sha256=_sha256(dump),
    )
    meta = cfg.stage / "meta"
    if meta.exists():
        shutil.rmtree(meta)
    (meta / "vault").mkdir(parents=True, mode=0o700)
    (meta / MANIFEST_NAME).write_text(manifest.to_json(), encoding="utf-8")
    (meta / "vault" / VAULT_NAME).write_bytes(vault)
    restic = Restic(cfg, store)
    restic.ensure_primary()
    paths = [str(dumped), str(meta)] + ([str(cfg.blobs)] if cfg.blobs.exists() else [])
    out = restic.run(
        cfg.repo,
        "backup",
        "--json",
        "--host",
        cfg.host,
        "--tag",
        "dollarguru",
        "--tag",
        tag,
        *paths,
        capture=True,
    )
    snapshot = _snapshot_id(out)
    restic.run(cfg.repo, "forget", "--host", cfg.host, *KEEP)
    if datetime.now(HOUSEHOLD_TZ_DEFAULT).weekday() == SUNDAY:
        restic.run(cfg.repo, "prune")
    return {
        "snapshot": snapshot,
        "dump_bytes": dump.stat().st_size,
        "tables": len(manifest.table_counts),
        "revision": manifest.alembic_revision,
        "tag": tag,
    }


def _snapshot_id(restic_json: str) -> str:
    for line in reversed(restic_json.splitlines()):
        try:
            msg = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(msg, dict) and msg.get("message_type") == "summary":  # pyright: ignore[reportUnknownMemberType]
            return str(cast(dict[str, object], msg).get("snapshot_id", ""))
    return ""


async def _offsite(cfg: OpsConfig, store: SecretStore, rw: SessionFactory) -> bool:
    if cfg.offsite_repo is None:
        return True
    async with system_scope(rw) as s:
        run_id = await ops_store.start_run(s, "backup_copy", cfg.host, {"target": "offsite"})
    try:
        Restic(cfg, store).copy_to(cfg.offsite_repo)
    except (OpsStepError, SecretError) as exc:
        async with system_scope(rw) as s:
            await ops_store.finish_run(s, run_id, "failed", {"error": str(exc)[:500]})
        log.error("offsite copy failed: %s", exc)
        return False
    async with system_scope(rw) as s:
        await ops_store.finish_run(s, run_id, "ok", {})
    return True


async def cmd_copy(cfg: OpsConfig) -> int:
    store = _store()
    _, rw, engines = _backup_engines(store)
    try:
        return 0 if await _offsite(cfg, store, rw) else 1
    finally:
        await _dispose(engines)


def cmd_check(cfg: OpsConfig, read_data: str | None) -> int:
    restic = Restic(cfg, _store())
    extra = [f"--read-data-subset={read_data}"] if read_data else []
    for repo in [cfg.repo, *([cfg.offsite_repo] if cfg.offsite_repo else [])]:
        restic.run(repo, "check", *extra)
    return 0


def cmd_fetch(cfg: OpsConfig, to: Path, snapshot: str, source: str, host: str | None) -> int:
    """Restore a snapshot's files (dump, manifest, vault copy, blobs) under `to`.

    `host` picks whose backups to read: this host's by default, the old host's when moving.
    """
    repo = cfg.offsite_repo if source == "offsite" else cfg.repo
    if repo is None:
        raise OpsStepError("no offsite repository is configured")
    for child in to.iterdir() if to.exists() else ():
        if child.is_dir():
            shutil.rmtree(child)
        else:
            child.unlink()
    to.mkdir(parents=True, exist_ok=True)
    Restic(cfg, _store()).run(
        repo, "restore", snapshot, "--host", host or cfg.host, "--target", str(to)
    )
    return 0


async def drill_problems(
    manifest: BackupManifest, backup: SessionFactory, app: SessionFactory
) -> list[DrillProblem]:
    problems: list[DrillProblem] = []
    async with system_scope(backup) as s:
        revision = await ops_store.schema_revision(s)
    if revision != HEAD_REVISION:
        problems.append(
            DrillProblem("schema", f"revision {revision}, this image expects {HEAD_REVISION}")
        )
    async with system_scope(backup) as s:
        counts = await ops_store.table_counts(s)
    async with system_scope(backup) as s:
        heads = await ops_store.audit_heads(s)
    problems += compare_manifest(manifest, table_counts=counts, audit_heads=heads)
    for check in (
        ops_store.audit_chain_problems,
        ops_store.rls_catalogue_problems,
        ops_store.inv01_problems,
        ops_store.reference_problems,
    ):
        async with system_scope(backup) as s:
            problems += await check(s)
    problems += await _isolation_problems(backup, app)
    return problems


async def _isolation_problems(backup: SessionFactory, app: SessionFactory) -> list[DrillProblem]:
    """As dg_app, each household sees exactly its own rows; with no household set, a session
    sees only household-less rows (the system audit chain)."""
    problems: list[DrillProblem] = []
    for table in PROBE_TABLES:
        async with system_scope(backup) as s:
            per_household = await ops_store.household_row_counts(s, table)
        async with system_scope(app) as s:
            unscoped = await ops_store.visible_rows(s, table)
        households = [h for h in per_household if h is not None][:3]
        system_rows = per_household.get(None, 0)
        if unscoped != system_rows:
            problems.append(DrillProblem("isolation", f"{table}: unscoped session sees rows"))
        for hh in households:
            async with household_scope(app, HouseholdId(hh)) as s:
                seen = await ops_store.visible_rows(s, table)
            expected = per_household[hh]
            if seen != expected:
                problems.append(
                    DrillProblem("isolation", f"{table}: household sees {seen}, owns {expected}")
                )
    return problems


async def cmd_drill_checks(manifest_path: Path) -> int:
    store = _store()
    settings = _settings(store)
    if settings.backup_url is None or store.has("dg_app_password") is False:
        raise OpsStepError("the drill needs dg_backup and dg_app passwords")
    manifest = BackupManifest.from_json(manifest_path.read_text(encoding="utf-8"))
    backup_engine = make_engine(settings.backup_url, pool_size=1)
    app_engine = make_engine(settings.app_url, pool_size=1)
    try:
        problems = await drill_problems(
            manifest, make_session_factory(backup_engine), make_session_factory(app_engine)
        )
    finally:
        await backup_engine.dispose()
        await app_engine.dispose()
    report = {
        "ok": not problems,
        "backup_created_at": manifest.created_at.isoformat(),
        "tables": len(manifest.table_counts),
        "problems": [f"{p.check}: {p.message}" for p in problems[:50]],
    }
    sys.stdout.write(json.dumps(report, indent=2) + "\n")
    return 0 if not problems else 1


async def cmd_manifest(cfg: OpsConfig, out: Path) -> int:
    store = _store()
    ro, _, engines = _backup_engines(store)
    try:
        out.write_text((await build_manifest(ro, cfg.image)).to_json(), encoding="utf-8")
    finally:
        await _dispose(engines)
    return 0


async def cmd_record(
    cfg: OpsConfig,
    action: str,
    kind: str | None,
    status: str | None,
    run_id: str | None,
    detail: Mapping[str, object],
) -> int:
    store = _store()
    _, rw, engines = _backup_engines(store)
    try:
        async with system_scope(rw) as s:
            if action == "start":
                rid = await ops_store.start_run(s, cast(OpsKind, kind), cfg.host, detail)
                sys.stdout.write(f"{rid}\n")
            elif action == "finish":
                await ops_store.finish_run(
                    s, uuid.UUID(str(run_id)), cast(OpsStatus, status), detail
                )
            else:
                await ops_store.record_finished(
                    s, cast(OpsKind, kind), cast(OpsStatus, status), cfg.host, detail
                )
    finally:
        await _dispose(engines)
    if action != "start" and kind in ("drill", "backup"):
        ping(store, str(kind), fail=status != "ok")
    return 0


async def cmd_status() -> int:
    store = _store()
    ro, _, engines = _backup_engines(store)
    try:
        async with system_scope(ro) as s:
            runs = await ops_store.last_runs(s)
    finally:
        await _dispose(engines)
    now = datetime.now(UTC)
    for r in runs:
        age = now - r.started_at
        sys.stdout.write(
            f"{r.kind:12} {r.status:8} {r.started_at:%Y-%m-%d %H:%M} UTC "
            f"({_ago(age)} ago) on {r.host}\n"
        )
    return 0


def _ago(delta: timedelta) -> str:
    hours = int(delta.total_seconds() // 3600)
    return f"{hours // 24}d" if hours >= 48 else f"{hours}h"  # noqa: PLR2004


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="dollarguru-ops")
    sub = parser.add_subparsers(dest="command", required=True)
    b = sub.add_parser("backup")
    b.add_argument("--run-id", required=True, help="from `record-start backup`")
    b.add_argument("--tag", default="nightly")
    sub.add_parser("backup-due", help="exit 0 if no backup succeeded today")
    sub.add_parser("copy")
    c = sub.add_parser("check")
    c.add_argument("--read-data", help="e.g. 5%%")
    f = sub.add_parser("fetch")
    f.add_argument("--to", required=True, type=Path)
    f.add_argument("--snapshot", default="latest")
    f.add_argument("--from", dest="source", choices=("primary", "offsite"), default="primary")
    f.add_argument("--source-host", help="read another host's backups (host migration)")
    m = sub.add_parser("manifest")
    m.add_argument("--out", required=True, type=Path)
    d = sub.add_parser("drill-checks")
    d.add_argument("--manifest", required=True, type=Path)
    rs = sub.add_parser("record-start")
    rs.add_argument("kind", choices=KINDS)
    rs.add_argument("--detail", default="{}")
    rf = sub.add_parser("record-finish")
    rf.add_argument("run_id")
    rf.add_argument("status", choices=("ok", "failed"))
    rf.add_argument("--detail", default="{}")
    rf.add_argument("--kind", choices=KINDS, help="also ping this kind's heartbeat")
    r = sub.add_parser("record")
    r.add_argument("kind", choices=KINDS)
    r.add_argument("status", choices=("ok", "failed"))
    r.add_argument("--detail", default="{}")
    p = sub.add_parser("ping")
    p.add_argument("kind", choices=("backup", "drill"))
    p.add_argument("--fail", action="store_true")
    sub.add_parser("status")
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    cfg = OpsConfig.from_env()
    try:
        return _dispatch(args, cfg)
    except (OpsStepError, SecretError) as exc:
        log.error("%s", exc)
        return 1


def _dispatch(args: argparse.Namespace, cfg: OpsConfig) -> int:  # noqa: PLR0911 - one per command
    cmd: str = args.command
    if cmd == "backup":
        vault = read_vault_ciphertext(sys.stdin.buffer)
        return asyncio.run(cmd_backup(cfg, args.run_id, args.tag, vault))
    if cmd == "backup-due":
        return asyncio.run(cmd_backup_due(cfg))
    if cmd == "copy":
        return asyncio.run(cmd_copy(cfg))
    if cmd == "check":
        return cmd_check(cfg, args.read_data)
    if cmd == "fetch":
        return cmd_fetch(cfg, args.to, args.snapshot, args.source, args.source_host)
    if cmd == "manifest":
        return asyncio.run(cmd_manifest(cfg, args.out))
    if cmd == "drill-checks":
        return asyncio.run(cmd_drill_checks(args.manifest))
    if cmd == "ping":
        ping(_store(), args.kind, fail=args.fail)
        return 0
    if cmd == "status":
        return asyncio.run(cmd_status())
    detail = cast(dict[str, object], json.loads(args.detail))
    if cmd == "record-start":
        return asyncio.run(cmd_record(cfg, "start", args.kind, None, None, detail))
    if cmd == "record-finish":
        return asyncio.run(cmd_record(cfg, "finish", args.kind, args.status, args.run_id, detail))
    return asyncio.run(cmd_record(cfg, "record", args.kind, args.status, None, detail))


if __name__ == "__main__":
    sys.exit(main())
