"""Load reference data and rulesets as the owner role (docs/specs/M0.5.md §4.4, §4.6).

python -m dollarguru.entrypoints.refdata load                    # currencies, institutions, …
python -m dollarguru.entrypoints.refdata rulesets                # store new ruleset versions
python -m dollarguru.entrypoints.refdata activate-ruleset CA 2026 2026.1

Needs DG_DATABASE_URL_OWNER (in prod: the dg_owner password from the SecretStore).
Run after `make migrate` on every deploy; both loads are idempotent.
Activate a ruleset version only after its golden tests pass (ADR-011).
"""

from __future__ import annotations

import argparse
import asyncio
import sys

from dollarguru.contexts.platform.application import refdata
from dollarguru.contexts.platform.domain.refdata import LoadReport
from dollarguru.contexts.platform.infrastructure.audit_store import SqlAuditStore
from dollarguru.contexts.platform.infrastructure.refdata_store import SqlRefdataStore
from dollarguru.contexts.tax.application import rulesets
from dollarguru.contexts.tax.infrastructure.ruleset_store import SqlRulesetStore
from dollarguru.db.engine import make_engine, make_session_factory
from dollarguru.db.session import system_scope
from dollarguru.db.settings import DatabaseSettings


def _owner_url() -> str:
    try:
        return DatabaseSettings.owner_url_from_env()
    except RuntimeError as exc:
        raise SystemExit(str(exc)) from None


async def load_refdata(owner_url: str) -> LoadReport:
    bundle, sha256 = refdata.read_files()
    engine = make_engine(owner_url, pool_size=1)
    try:
        async with system_scope(make_session_factory(engine)) as session:
            return await refdata.load(
                SqlRefdataStore(session), SqlAuditStore(session), bundle, sha256
            )
    finally:
        await engine.dispose()


async def load_rulesets(owner_url: str) -> list[str]:
    parsed = rulesets.read_packaged()
    engine = make_engine(owner_url, pool_size=1)
    try:
        async with system_scope(make_session_factory(engine)) as session:
            return await rulesets.load(SqlRulesetStore(session), parsed)
    finally:
        await engine.dispose()


async def activate_ruleset(owner_url: str, jurisdiction: str, year: int, version: str) -> None:
    engine = make_engine(owner_url, pool_size=1)
    try:
        async with system_scope(make_session_factory(engine)) as session:
            await rulesets.activate(SqlRulesetStore(session), jurisdiction, year, version)
    finally:
        await engine.dispose()


def _say(line: str) -> None:
    sys.stdout.write(line + "\n")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="dollarguru-refdata")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("load", help="load currencies, institutions, categories and merchants")
    sub.add_parser("rulesets", help="store new ruleset versions")
    act = sub.add_parser("activate-ruleset", help="make a stored ruleset version active")
    act.add_argument("jurisdiction")
    act.add_argument("tax_year", type=int)
    act.add_argument("version")
    args = parser.parse_args(argv)
    url = _owner_url()
    if args.command == "load":
        report = asyncio.run(load_refdata(url))
        _say(
            f"refdata {report.content_hash[:12]}: inserted {dict(report.inserted)}, "
            f"updated {dict(report.updated)}, archived {dict(report.archived)}"
        )
    elif args.command == "rulesets":
        added = asyncio.run(load_rulesets(url))
        _say("rulesets: " + (", ".join(added) if added else "nothing new"))
    else:
        asyncio.run(activate_ruleset(url, args.jurisdiction, args.tax_year, args.version))
        _say(f"activated {args.jurisdiction} {args.tax_year} {args.version}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
