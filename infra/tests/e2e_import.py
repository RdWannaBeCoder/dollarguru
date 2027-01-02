"""Stack e2e step (docs/specs/M1.3.md §3.10): a CSV statement import through the real worker.

Run inside the **api** container (`prod exec -T api python - <cmd> ... < this file`), which has
no key-encryption key: the upload is sealed to the worker's published intake key, the parse and
the sync are picked up from the queue by the running worker container, and the result is read
back through the API's own read models. The statement is synthetic (Rivera-style lines).

    upload <household>             -> prints the batch id
    status <household> <batch>     -> prints the batch status
    commit <household> <batch>     -> maps every account to a new one and commits
    count <household> <batch>      -> prints the live transactions on the batch's connection
"""

from __future__ import annotations

import asyncio
import sys
from uuid import UUID

from dollarguru.contexts.connectivity.application import health, imports
from dollarguru.db.engine import make_engine, make_session_factory
from dollarguru.db.settings import DatabaseSettings
from dollarguru.entrypoints.connectivity import SqlWorkspace, build_adapters

CSV = (
    b"Date,Transaction,Name,Memo,Amount\n"
    b"12/13/2026,DEBIT,E2E HYDRO,,-142.17\n"
    b"12/15/2026,DEBIT,E2E GROCER,,-86.40\n"
    b"12/18/2026,CREDIT,E2E PAYROLL,,2450.00\n"
)


async def main(cmd: str, household: UUID, batch: UUID | None) -> str:
    engine = make_engine(DatabaseSettings.load().app_url, pool_size=1)
    ws = SqlWorkspace(make_session_factory(engine), None, build_adapters(), jobs=True)
    try:
        if cmd == "upload":
            row = await imports.upload(ws, household, CSV, actor="system:e2e")
            return str(row.batch_id)
        if batch is None:
            raise SystemExit("this command needs a batch id")
        async with ws.tx(household) as tx:
            b = await tx.imports.batch(batch)
            if b is None:
                raise SystemExit("no such batch")
            keys = [a.key for a in st.accounts] if (st := await imports._statement(tx, b)) else []
        if cmd == "status":
            return b.status
        if cmd == "commit":
            answers = imports.Answers(targets=dict.fromkeys(keys, imports.NEW))
            b = await imports.answer(ws, household, batch, answers, actor="system:e2e")
            b = await imports.commit(ws, household, batch, actor="system:e2e")
            return b.status
        if cmd == "count":
            if b.connection_id is None:
                raise SystemExit("the batch has no connection yet")
            detail = await health.connection_detail(ws, household, b.connection_id)
            total = 0
            for account_id in detail.view.account_ids:
                rows = await health.transactions(
                    ws, household, account_id, before=None, limit=200, include_superseded=False
                )
                total += len(rows)
            return str(total)
        raise SystemExit(f"unknown command {cmd}")
    finally:
        await engine.dispose()


if __name__ == "__main__":
    args = sys.argv[1:]
    out = asyncio.run(
        main(args[0], UUID(args[1]), UUID(args[2]) if len(args) > 2 else None)  # noqa: PLR2004
    )
    sys.stdout.write(out + "\n")
