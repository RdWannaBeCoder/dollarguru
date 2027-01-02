"""`cli plaid ...`: the Item budget, institution lookup and a Sandbox smoke test (M1.3).

    plaid status                              Item counts per environment (owner role)
    plaid set-cap --env production --cap 10   the cap the app warns against (a paid plan later)
    plaid set-count --env production --count N   match the Plaid Dashboard if the count drifts
    plaid institutions "lakeshore"            Plaid's Canadian institutions by name (worker keys)
    plaid investments --household ID          what Plaid returns for investments: codes, counts
    plaid smoke [--institution ins_43]        Sandbox only: link a test bank, sync, remove it

`set-cap`/`set-count` run as the owner role (DG_DATABASE_URL_OWNER), the only role that may change
the cap. `institutions` and `smoke` read Plaid's keys from the vault, so run them where the worker
runs (`infra/scripts/prod.sh exec worker ...` on the server, or a dev shell with Sandbox keys).
`investments` reads stored records only (it needs the worker's key, not Plaid's) and prints no
account names, amounts or numbers, so its output is safe to share.
`smoke` writes nothing to the database and refuses anything but DG_PLAID_ENV=sandbox.
"""

from __future__ import annotations

import argparse
import json
import os
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

from sqlalchemy import text

from dollarguru.contexts.connectivity.application import plaid_report
from dollarguru.contexts.connectivity.domain.adapter import FetchContext
from dollarguru.contexts.connectivity.infrastructure.plaid.adapter import PlaidAdapter
from dollarguru.contexts.connectivity.infrastructure.plaid.gateway import PlaidEnv, PlaidGateway
from dollarguru.db.engine import make_engine, make_session_factory
from dollarguru.db.settings import DatabaseSettings
from dollarguru.entrypoints.connectivity import SqlWorkspace, load_kek, plaid_gateway

SANDBOX_CANADA = "ins_43"  # Tartan-Dominion Bank of Canada, Plaid's Canadian test bank

_STATUS = text(
    "SELECT environment, item_cap, items_created, worker_ready_at FROM provider_quota "
    "WHERE provider = 'plaid' ORDER BY environment"
)
_SET = {
    "cap": text(
        "UPDATE provider_quota SET item_cap = :n, updated_at = now() "
        "WHERE provider = 'plaid' AND environment = :env"
    ),
    "count": text(
        "UPDATE provider_quota SET items_created = :n, updated_at = now() "
        "WHERE provider = 'plaid' AND environment = :env"
    ),
}


def add_parser(sub: Any) -> None:
    p = sub.add_parser("plaid", help="Plaid Item budget, institutions and Sandbox smoke test")
    actions = p.add_subparsers(dest="plaid_command", required=True)
    actions.add_parser("status", help="Item counts per environment")
    for field in ("cap", "count"):
        s = actions.add_parser(f"set-{field}", help=f"set the Item {field} (owner role)")
        s.add_argument("--env", choices=[e.value for e in PlaidEnv], required=True)
        s.add_argument(f"--{field}", type=int, required=True, dest="n")
    inst = actions.add_parser("institutions", help="search Plaid's Canadian institutions")
    inst.add_argument("query")
    report = actions.add_parser("investments", help="result codes and counts, safe to share")
    report.add_argument("--household", type=UUID, required=True)
    smoke = actions.add_parser("smoke", help="Sandbox only: link a test bank, sync, remove")
    smoke.add_argument("--institution", default=SANDBOX_CANADA)


def _owner_url() -> str:
    url = os.environ.get("DG_DATABASE_URL_OWNER")
    if not url:
        raise SystemExit("DG_DATABASE_URL_OWNER is not set (the owner role changes the budget)")
    return url


async def _budget(command: str, env: str | None, n: int | None) -> list[dict[str, object]]:
    engine = make_engine(_owner_url(), pool_size=1)
    try:
        async with engine.begin() as conn:
            if command != "status":
                if n is None or n < 0:
                    raise SystemExit("the number must be 0 or more")
                field = command.removeprefix("set-")
                if (await conn.execute(_SET[field], {"n": n, "env": env})).rowcount != 1:
                    raise SystemExit(f"no Plaid row for environment {env!r}")
            rows = (await conn.execute(_STATUS)).all()
    finally:
        await engine.dispose()
    return [
        {
            "environment": r.environment,
            "items_created": int(r.items_created),
            "item_cap": int(r.item_cap),
            "worker_ready_at": r.worker_ready_at.isoformat() if r.worker_ready_at else None,
        }
        for r in rows
    ]


def _gateway() -> PlaidGateway:
    gw = plaid_gateway()
    if gw is None:
        raise SystemExit("no plaid_client_id / plaid_secret in the vault (make secrets-set)")
    return gw


async def _institutions(query: str) -> list[dict[str, object]]:
    gw = _gateway()
    try:
        found = await gw.search_institutions(query)
    finally:
        await gw.aclose()
    return [
        {
            "id": i.get("institution_id"),
            "name": i.get("name"),
            "products": sorted(i.get("products") or []),
            "oauth": bool(i.get("oauth")),
        }
        for i in found
    ]


async def _investments(household: UUID) -> list[dict[str, object]]:
    engine = make_engine(DatabaseSettings.load().app_url, pool_size=1)
    try:
        ws = SqlWorkspace(make_session_factory(engine), load_kek(), {}, jobs=True)
        return await plaid_report.investments(ws, household)
    finally:
        await engine.dispose()


async def _smoke(institution: str) -> dict[str, object]:
    """Link a Plaid Sandbox test bank, run the adapter over it, remove the Item. No DB writes."""
    gw = _gateway()
    if gw.env is not PlaidEnv.SANDBOX:
        await gw.aclose()
        raise SystemExit("smoke runs only with DG_PLAID_ENV=sandbox")
    report: dict[str, object] = {"institution": institution}
    try:
        public = await gw.sandbox_public_token(institution)
        item = await gw.exchange_public_token(public)
        ctx = FetchContext(UUID(int=0), UUID(int=0), item.access_token, datetime.now(UTC))
        counts: dict[str, int] = {}
        pages = 0
        try:
            async for page in PlaidAdapter(gw).fetch(ctx, None):
                pages += 1
                for raw in page.items:
                    counts[raw.kind] = counts.get(raw.kind, 0) + 1
        finally:
            await gw.remove_item(item.access_token)
        report |= {"pages": pages, "raw_records": counts, "item_removed": True}
    finally:
        await gw.aclose()
    return report


async def run(args: argparse.Namespace) -> str:
    command: str = args.plaid_command
    if command in {"status", "set-cap", "set-count"}:
        out: object = await _budget(command, getattr(args, "env", None), getattr(args, "n", None))
    elif command == "institutions":
        out = await _institutions(args.query)
    elif command == "investments":
        out = await _investments(args.household)
    else:
        out = await _smoke(args.institution)
    return json.dumps(out, indent=2)
