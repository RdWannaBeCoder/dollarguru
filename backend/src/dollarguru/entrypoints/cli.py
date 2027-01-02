"""Developer and operator commands.

python -m dollarguru.entrypoints.cli dev-token --user alex_user [--key-out path.pem]
python -m dollarguru.entrypoints.cli operator grant|revoke --user <uuid> [--note "..."]
python -m dollarguru.entrypoints.cli operator list
python -m dollarguru.entrypoints.cli dev-sync
python -m dollarguru.entrypoints.cli reproject --household <uuid> [--connection <uuid>]
                                           [--adapter <kind>]
python -m dollarguru.entrypoints.cli ledger classify --household <uuid> [--all]
python -m dollarguru.entrypoints.cli ledger coverage --household <uuid>
python -m dollarguru.entrypoints.cli plaid status|set-cap|set-count|institutions|smoke

`operator` (M0.8) runs as the owner role (DG_DATABASE_URL_OWNER): it is the only way to make
someone a console operator, so no web route can (docs/specs/M0.8.md §3.2).

`dev-token` signs a seeded Rivera user in without Apple, on a fresh software device key, and prints
the token pair as JSON. It refuses unless DG_ENV=dev and the Rivera household is loaded, and the
API refuses software keys outside dev (docs/specs/M0.4.md §3.1).

`dev-sync` (M1.1, spec Q8) syncs every aggregator connection of the Rivera household once through
the `fixture` adapter, so `make dev` exercises the real pipeline: raw records, projection, dedupe,
balances and data quality. It refuses unless DG_ENV=dev, and needs DG_KEK_V1_FILE.

`reproject` (M1.1) queues the re-projection job for one connection, or for every connection of the
household (optionally only those of one adapter), after an adapter's parser fix bumps its
`version`. The worker rebuilds the ledger rows from the raw records with the same transaction ids,
so annotations survive (docs/runbooks/connections.md).

`ledger classify` (M1.8) queues categorization of the last 90 days, or of everything with `--all`
(after a rule or reference data change). `ledger coverage` prints how many transactions each step
decided: counts only, so it can be shared (docs/runbooks/categorization.md).

`plaid` (M1.3): see entrypoints/plaid_cli.py and docs/runbooks/plaid.md.
"""

from __future__ import annotations

import argparse
import asyncio
import getpass
import json
import os
import sys
from datetime import timedelta
from pathlib import Path
from typing import Any
from uuid import UUID, uuid5

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec

from dollarguru.contexts.connectivity.application import sync
from dollarguru.contexts.connectivity.infrastructure.credentials import NoCredentials
from dollarguru.contexts.connectivity.infrastructure.fixture_adapter import (
    FixtureAdapter,
    rivera_routes,
)
from dollarguru.contexts.identity.application.sign_in import dev_sign_in
from dollarguru.contexts.identity.domain.errors import IdentityError
from dollarguru.contexts.identity.infrastructure import operators
from dollarguru.contexts.ledger.application import classification
from dollarguru.contexts.ledger.infrastructure.classify_store import SqlClassifyStore
from dollarguru.contexts.ledger.infrastructure.jobs import SqlLedgerJobs
from dollarguru.contexts.platform.infrastructure.jobs import SqlJobQueue
from dollarguru.core.clock import SystemClock
from dollarguru.core.ids import HouseholdId
from dollarguru.db.engine import make_engine, make_session_factory
from dollarguru.db.session import job_scope
from dollarguru.db.settings import DatabaseSettings
from dollarguru.entrypoints import plaid_cli
from dollarguru.entrypoints.connectivity import SqlWorkspace, load_kek, rivera_data
from dollarguru.entrypoints.http.wiring import (
    IdentitySetup,
    build_identity,
    identity_config_from_env,
)
from dollarguru.entrypoints.ledger import ALL_DAYS

SEED = Path(__file__).resolve().parents[4] / "seed" / "rivera_household.yaml"
RECENT = timedelta(days=90)


def seeded_apple_sub(user_key: str, seed: Path = SEED) -> str:
    import yaml  # noqa: PLC0415 - dev-only dependency (the seed tooling), not in the runtime image

    data: dict[str, Any] = yaml.safe_load(seed.read_text(encoding="utf-8"))
    for user in data["users"]:
        if user["key"] == user_key:
            return str(user["apple_sub"])
    known = ", ".join(u["key"] for u in data["users"])
    raise SystemExit(f"unknown seed user {user_key!r}; choose one of: {known}")


async def _dev_token(user_key: str, key_out: Path | None) -> dict[str, str]:
    if os.environ.get("DG_ENV") != "dev":
        raise SystemExit("dev-token runs only with DG_ENV=dev")
    config = identity_config_from_env()
    if config is None:
        raise SystemExit(
            "sign-in is not configured: set DG_APPLE_TEAM_ID, DG_APPLE_BUNDLE_ID, DG_WEB_ORIGIN"
        )
    db = DatabaseSettings.load()
    if db.auth_url is None:
        raise SystemExit("DG_DATABASE_URL_AUTH is not set")
    key = ec.generate_private_key(ec.SECP256R1())
    public = key.public_key().public_bytes(
        serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo
    )
    app_engine = make_engine(db.app_url, pool_size=1)
    auth_engine = make_engine(db.auth_url, pool_size=1)
    try:
        deps = build_identity(
            IdentitySetup(config),
            app_sessions=make_session_factory(app_engine),
            auth_sessions=make_session_factory(auth_engine),
        )
        signed = await dev_sign_in(deps, apple_sub=seeded_apple_sub(user_key), public_key=public)
    except IdentityError as exc:
        raise SystemExit(f"dev-token refused: {exc}") from None
    finally:
        await app_engine.dispose()
        await auth_engine.dispose()
    if key_out is not None:
        pem = key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
        fd = os.open(key_out, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "wb") as fh:
            fh.write(pem)
    t = signed.tokens
    return {
        "user_id": str(signed.user_id),
        "device_id": str(signed.device_id),
        "access_token": t.access_token,
        "access_expires_at": t.access_expires_at.isoformat(),
        "refresh_token": t.refresh_token,
        "refresh_expires_at": t.refresh_expires_at.isoformat(),
    }


async def _operator(action: str, user: UUID | None, note: str | None) -> str:
    db = DatabaseSettings.from_env({**os.environ, "DG_DATABASE_URL": "postgresql://unused"})
    if db.owner_url is None:
        raise SystemExit("DG_DATABASE_URL_OWNER is not set (operator commands run as dg_owner)")
    engine = make_engine(db.owner_url, pool_size=1)
    by = f"cli:{getpass.getuser()}"[:200]
    now = SystemClock().now()
    try:
        async with make_session_factory(engine)() as session, session.begin():
            if action == "list":
                grants = await operators.list_grants(session)
                return json.dumps(
                    [{"user_id": str(g.user_id), "granted_at": g.granted_at.isoformat(),
                      "granted_by": g.granted_by, "note": g.note,
                      "revoked_at": g.revoked_at.isoformat() if g.revoked_at else None}
                     for g in grants], indent=2,
                )  # fmt: skip
            if user is None:
                raise SystemExit("--user is required")
            if action == "grant":
                try:
                    changed = await operators.grant(
                        session, user_id=user, by=by, note=note, now=now
                    )
                except LookupError:
                    raise SystemExit("no user with that id") from None
                return "granted" if changed else "already an operator"
            changed = await operators.revoke(session, user_id=user, by=by, now=now)
            return "revoked" if changed else "not an operator"
    finally:
        await engine.dispose()


DEV_SYNC_ADAPTERS = ("plaid", "flinks")


async def _dev_sync() -> list[dict[str, object]]:
    if os.environ.get("DG_ENV") != "dev":
        raise SystemExit("dev-sync runs only with DG_ENV=dev")
    data = rivera_data()
    base = UUID(str(data["meta"]["id_namespace"]))
    household = uuid5(base, f"household:{data['household']['key']}")
    targets = [
        (str(c["key"]), uuid5(base, f"connection:{c['key']}"))
        for c in data["connections"]
        if c["adapter"] in DEV_SYNC_ADAPTERS
    ]
    fixture = FixtureAdapter(data, rivera_routes(data, variants=(None,)))
    db = DatabaseSettings.from_env()
    engine = make_engine(db.app_url, pool_size=2)
    ws = SqlWorkspace(
        make_session_factory(engine),
        load_kek(),
        dict.fromkeys(DEV_SYNC_ADAPTERS, fixture),
        jobs=True,
    )
    out: list[dict[str, object]] = []
    try:
        for key, connection in targets:
            r = await sync.run_sync(ws, NoCredentials(), household, connection, "manual")
            out.append({"connection": key, "outcome": r.outcome, "reason": r.reason, **r.counts})
    finally:
        await engine.dispose()
    return out


async def _reproject(household: UUID, connection: UUID | None, adapter: str | None) -> list[str]:
    db = DatabaseSettings.load()  # the vault in the worker container, the URL variable elsewhere
    engine = make_engine(db.app_url, pool_size=1)
    ws = SqlWorkspace(make_session_factory(engine), None, {}, jobs=True)
    queued: list[str] = []
    try:
        async with ws.tx(household) as tx:
            conns = [
                c.connection_id
                for c in await tx.store.connections()
                if (connection is None or c.connection_id == connection)
                and (adapter is None or c.adapter == adapter)
            ]
            if connection is not None and not conns:
                raise SystemExit("no such connection in that household")
            for cid in conns:
                job = await tx.jobs.reproject(household, cid)
                queued.append(f"{cid}: {'queued' if job is not None else 'already queued'}")
    finally:
        await engine.dispose()
    return queued


async def _ledger(action: str, household: UUID, everything: bool) -> list[str]:
    engine = make_engine(DatabaseSettings.load().app_url, pool_size=1)
    try:
        async with job_scope(make_session_factory(engine), HouseholdId(household)) as session:
            if action == "coverage":
                return (await classification.coverage(SqlClassifyStore(session))).lines()
            today = SystemClock().now().date()
            span = ALL_DAYS if everything else (today - RECENT, today)
            job = await SqlLedgerJobs(session, SqlJobQueue(session)).classify(household, span)
            return [f"classification {'queued' if job is not None else 'already queued'}"]
    finally:
        await engine.dispose()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="dollarguru")
    sub = parser.add_subparsers(dest="command", required=True)
    dev = sub.add_parser("dev-token", help="dev only: tokens for a seeded Rivera user")
    dev.add_argument("--user", default="alex_user", help="a users[].key in the Rivera seed")
    dev.add_argument("--key-out", type=Path, help="write the device private key here (to refresh)")
    op = sub.add_parser("operator", help="grant, revoke or list console operators (owner role)")
    op.add_argument("action", choices=["grant", "revoke", "list"])
    op.add_argument("--user", type=UUID, help="the app_user id")
    op.add_argument("--note", help="why (kept with the grant)")
    sub.add_parser("dev-sync", help="dev only: sync Rivera's connections from the fixture adapter")
    rp = sub.add_parser("reproject", help="queue re-projection of a household's connections")
    rp.add_argument("--household", type=UUID, required=True)
    rp.add_argument("--connection", type=UUID, help="only this connection")
    rp.add_argument("--adapter", help="only connections of this adapter kind (e.g. plaid)")
    lg = sub.add_parser("ledger", help="queue categorization, or count what decided categories")
    lg.add_argument("action", choices=["classify", "coverage"])
    lg.add_argument("--household", type=UUID, required=True)
    lg.add_argument("--all", action="store_true", help="classify every day, not the last 90")
    plaid_cli.add_parser(sub)
    args = parser.parse_args(argv)
    if args.command == "plaid":
        sys.stdout.write(asyncio.run(plaid_cli.run(args)) + "\n")
        return 0
    if args.command == "ledger":
        lines = asyncio.run(_ledger(args.action, args.household, args.all))
        sys.stdout.write("\n".join(lines) + "\n")
        return 0
    if args.command == "reproject":
        lines = asyncio.run(_reproject(args.household, args.connection, args.adapter))
        sys.stdout.write("\n".join(lines or ["no connections matched"]) + "\n")
        return 0
    if args.command == "dev-sync":
        sys.stdout.write(json.dumps(asyncio.run(_dev_sync()), indent=2) + "\n")
        return 0
    if args.command == "operator":
        sys.stdout.write(asyncio.run(_operator(args.action, args.user, args.note)) + "\n")
        return 0
    result = asyncio.run(_dev_token(args.user, args.key_out))
    sys.stdout.write(json.dumps(result, indent=2) + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
