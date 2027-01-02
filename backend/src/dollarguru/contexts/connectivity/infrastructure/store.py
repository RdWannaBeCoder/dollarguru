"""SQL implementation of ConnectivityStore (dg_app, household RLS). Raw SQL, like the rest."""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from datetime import date, datetime
from typing import Any
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from dollarguru.contexts.connectivity.application.ports import (
    ConnectionRow,
    LinkRow,
    NoticeRow,
    RawRow,
    RunRow,
    SuggestionRow,
)
from dollarguru.db import outbox
from dollarguru.engines.connection_health import ConnStatus, HealthState

_CONN_COLS = (
    "c.id, c.household_id, c.institution_id, i.name AS institution_name, "
    "i.country AS institution_country, c.person_id, c.adapter, c.display_name, "
    "c.status::text AS status, c.status_since, c.first_failure_at, c.failure_count, c.cursor, "
    "c.last_success_at, c.last_error_code, c.next_sync_at, "
    "(co.revoked_at IS NOT NULL) AS consent_revoked, (c.credential_ref IS NOT NULL) AS has_cred "
    "FROM connection c LEFT JOIN institution i ON i.id = c.institution_id "
    "LEFT JOIN consent co ON co.id = c.consent_id AND co.household_id = c.household_id "
)
_CONNECTION = text("SELECT " + _CONN_COLS + "WHERE c.id = :id")
_CONNECTION_LOCK = text(
    "SELECT " + _CONN_COLS + "WHERE c.id = :id FOR UPDATE OF c"  # nosec B608 - constant
)
_CONNECTIONS = text("SELECT " + _CONN_COLS + "ORDER BY c.created_at, c.id")  # nosec B608
_START_RUN = text(
    "INSERT INTO sync_run (id, household_id, connection_id, started_at, trigger, cursor_before, "
    "adapter_version) VALUES (:id, app_household(), :conn, :at, :trigger, :cursor, :version)"
)
_FINISH_RUN = text(
    "UPDATE sync_run SET finished_at = :at, outcome = :outcome, counts = CAST(:counts AS jsonb), "
    "cursor_after = :cursor, error_code = :code, error_detail = :detail, "
    "product_results = CAST(:results AS jsonb) WHERE id = :id"
)
_MAY_MANAGE = text(
    "SELECT app_full_view() OR p.user_id IS NULL OR p.user_id = app_user_id() "
    "FROM connection c LEFT JOIN person p ON p.id = c.person_id WHERE c.id = :id"
)
_RUNS = text(
    "SELECT id, connection_id, trigger, started_at, finished_at, outcome, error_code, "
    # How much came in would tell about accounts this person can't see into.
    "CASE WHEN NOT connection_id = ANY (app_guarded_connections()) THEN counts END AS counts "
    "FROM sync_run WHERE connection_id = :conn ORDER BY started_at DESC, id DESC LIMIT :limit"
)
_PRODUCT_RESULTS = text(
    "SELECT DISTINCT ON (r.key) r.key AS product, r.value AS code, s.started_at "
    "FROM sync_run s, jsonb_each_text(s.product_results) r "
    "WHERE s.connection_id = :conn ORDER BY r.key, s.started_at DESC"
)
_RUNNING = text(
    "SELECT DISTINCT connection_id FROM sync_run WHERE finished_at IS NULL "
    "AND started_at > now() - interval '1 hour'"
)
_LAST_STARTED = text(
    "SELECT max(started_at) FROM sync_run WHERE connection_id = :conn AND outcome IS DISTINCT "
    "FROM 'skipped'"
)
_LINKS = text(
    "SELECT connection_id, external_account_id, account_id, mask, invert_amounts, history_from, "
    "unlinked_at, role FROM provider_account_link "
    "WHERE CAST(:conn AS uuid) IS NULL OR connection_id = CAST(:conn AS uuid) "
    "ORDER BY connection_id, external_account_id"
)
_LINK_ADAPTERS = text(
    "SELECT l.account_id, l.mask, c.adapter, (c.status <> 'disabled' AND c.adapter <> 'file') "
    "FROM provider_account_link l "
    "JOIN connection c ON c.id = l.connection_id WHERE l.unlinked_at IS NULL"
)
_SET_ROLE = text(
    "UPDATE provider_account_link SET role = :role "
    "WHERE connection_id = :conn AND external_account_id = :ext AND role <> :role"
)
_DEMOTE_OTHERS = text(
    "UPDATE provider_account_link SET role = 'secondary' WHERE account_id = :account "
    "AND connection_id <> :conn AND unlinked_at IS NULL AND role = 'primary' "
    "RETURNING connection_id"
)
_ADD_LINK = text(
    "INSERT INTO provider_account_link (connection_id, external_account_id, account_id, "
    "household_id, mask, name, history_from, role) VALUES (:conn, :ext, :account, "
    "app_household(), :mask, :name, :history_from, :role) "
    "ON CONFLICT (connection_id, external_account_id) DO NOTHING"
)
_TOUCH_LINK = text(
    "UPDATE provider_account_link SET mask = COALESCE(:mask, mask), name = :name, "
    "history_from = COALESCE(:history_from, history_from) "
    "WHERE connection_id = :conn AND external_account_id = :ext "
    "AND (mask, name, history_from) IS DISTINCT FROM "
    "(COALESCE(:mask, mask), :name, COALESCE(:history_from, history_from))"
)
_RELINK = text(
    "UPDATE provider_account_link SET account_id = :account "
    "WHERE connection_id = :conn AND external_account_id = :ext AND account_id <> :account"
)
_SET_INVERT = text(
    "UPDATE provider_account_link SET invert_amounts = :invert "
    "WHERE account_id = :account AND unlinked_at IS NULL RETURNING connection_id"
)
_UNLINK_ALL = text(
    "UPDATE provider_account_link SET unlinked_at = :at "
    "WHERE connection_id = :conn AND unlinked_at IS NULL"
)
_ADD_SUGGESTION = text(
    "INSERT INTO link_suggestion (id, household_id, connection_id, external_account_id, "
    "new_account_id, candidate_account_id) VALUES (:id, app_household(), :conn, :ext, :new, "
    ":candidate) ON CONFLICT (connection_id, external_account_id, candidate_account_id) "
    "DO NOTHING"
)
_SUGGESTION_COLS = (
    "SELECT id, connection_id, external_account_id, new_account_id, candidate_account_id, "
    "status FROM link_suggestion "
)
_SUGGESTIONS = text(
    _SUGGESTION_COLS + "WHERE status = 'pending' "  # nosec B608 - constant
    "AND (CAST(:conn AS uuid) IS NULL OR connection_id = CAST(:conn AS uuid)) "
    "ORDER BY created_at, id"
)
_SUGGESTION = text(_SUGGESTION_COLS + "WHERE id = :id")  # nosec B608 - constant
_DECIDE_SUGGESTION = text(
    "UPDATE link_suggestion SET status = :status, decided_at = :at "
    "WHERE id = :id AND status = 'pending'"
)
_INSERT_RAW = text(
    "INSERT INTO raw_record (id, household_id, connection_id, sync_run_id, kind, external_id, "
    "payload_enc, payload_hash, key_version, import_batch_id) VALUES (:id, app_household(), "
    ":conn, :run, :kind, :ext, :payload, :hash, :version, :batch) "
    "ON CONFLICT (connection_id, kind, external_id, payload_hash) DO NOTHING"
)
_RAW = text(
    "SELECT id, kind, external_id, payload_enc, key_version, received_at FROM raw_record r "
    "WHERE connection_id = :conn AND (CAST(:after_at AS timestamptz) IS NULL "
    "OR (received_at, id) > (CAST(:after_at AS timestamptz), CAST(:after_id AS uuid))) "
    # An undone import's records stay stored but are never projected again (M1.2 §3.1).
    "AND NOT EXISTS (SELECT 1 FROM import_batch b WHERE b.id = r.import_batch_id "
    "AND b.status = 'undone') "
    "ORDER BY received_at, id LIMIT :limit"
)
_SET_CURSOR = text("UPDATE connection SET cursor = :cursor WHERE id = :id")
_SAVE_HEALTH = text(
    "UPDATE connection SET status = CAST(:status AS conn_status), status_since = :since, "
    "first_failure_at = :first, failure_count = :count, last_success_at = :success, "
    "last_error_code = :code, next_sync_at = :next WHERE id = :id"
)
_SET_NEXT = text("UPDATE connection SET next_sync_at = :next WHERE id = :id")
_ROUTING = text("SELECT routing FROM institution WHERE id = :id")
_NOTICES = text(
    "SELECT id, institution_id, severity::text, title, body, starts_at, ends_at "
    "FROM institution_notice WHERE institution_id = ANY (CAST(:ids AS uuid[])) "
    "AND starts_at <= :at AND (ends_at IS NULL OR ends_at > :at) ORDER BY starts_at DESC, id"
)


def _rowcount(result: Any) -> int:
    return int(result.rowcount)


def _connection(r: Any) -> ConnectionRow:
    return ConnectionRow(
        connection_id=r.id,
        household_id=r.household_id,
        institution_id=r.institution_id,
        institution_name=r.institution_name,
        institution_country=r.institution_country.strip() if r.institution_country else None,
        person_id=r.person_id,
        adapter=r.adapter,
        display_name=r.display_name,
        status=ConnStatus(r.status),
        status_since=r.status_since,
        first_failure_at=r.first_failure_at,
        failure_count=int(r.failure_count),
        cursor=r.cursor,
        last_success_at=r.last_success_at,
        last_error_code=r.last_error_code,
        next_sync_at=r.next_sync_at,
        consent_revoked=bool(r.consent_revoked),
        has_credential_ref=bool(r.has_cred),
    )


class SqlConnectivityStore:
    def __init__(self, session: AsyncSession) -> None:
        self._s = session

    async def connection(self, connection_id: UUID, *, lock: bool = False) -> ConnectionRow | None:
        row = (
            await self._s.execute(_CONNECTION_LOCK if lock else _CONNECTION, {"id": connection_id})
        ).first()
        return None if row is None else _connection(row)

    async def may_manage(self, connection_id: UUID) -> bool:
        return bool((await self._s.execute(_MAY_MANAGE, {"id": connection_id})).scalar())

    async def connections(self) -> list[ConnectionRow]:
        return [_connection(r) for r in (await self._s.execute(_CONNECTIONS)).all()]

    async def start_run(
        self,
        run_id: UUID,
        connection_id: UUID,
        trigger: str,
        cursor_before: str | None,
        adapter_version: str,
        at: datetime,
    ) -> None:
        await self._s.execute(
            _START_RUN,
            {
                "id": run_id,
                "conn": connection_id,
                "at": at,
                "trigger": trigger,
                "cursor": cursor_before,
                "version": adapter_version,
            },
        )

    async def finish_run(
        self,
        run_id: UUID,
        *,
        outcome: str,
        counts: Mapping[str, int],
        cursor_after: str | None,
        error_code: str | None,
        error_detail: str | None,
        at: datetime,
        results: Mapping[str, str] | None = None,
    ) -> None:
        await self._s.execute(
            _FINISH_RUN,
            {
                "id": run_id,
                "at": at,
                "outcome": outcome,
                "counts": json.dumps(dict(counts), sort_keys=True),
                "cursor": cursor_after,
                "code": error_code,
                "detail": error_detail,
                "results": json.dumps(dict(results), sort_keys=True) if results else None,
            },
        )

    async def product_results(self, connection_id: UUID) -> dict[str, tuple[str, datetime]]:
        rows = (await self._s.execute(_PRODUCT_RESULTS, {"conn": connection_id})).all()
        return {r.product: (r.code, r.started_at) for r in rows}

    async def runs(self, connection_id: UUID, limit: int) -> list[RunRow]:
        rows = (await self._s.execute(_RUNS, {"conn": connection_id, "limit": limit})).all()
        return [
            RunRow(
                r.id,
                r.connection_id,
                r.trigger,
                r.started_at,
                r.finished_at,
                r.outcome,
                r.error_code,
                {str(k): int(v) for k, v in (r.counts or {}).items()},
            )
            for r in rows
        ]

    async def running(self) -> frozenset[UUID]:
        return frozenset(r[0] for r in (await self._s.execute(_RUNNING)).all())

    async def last_started(self, connection_id: UUID) -> datetime | None:
        return (await self._s.execute(_LAST_STARTED, {"conn": connection_id})).scalar_one()

    async def links(self, connection_id: UUID | None = None) -> list[LinkRow]:
        rows = (await self._s.execute(_LINKS, {"conn": connection_id})).all()
        return [
            LinkRow(
                r.connection_id,
                r.external_account_id,
                r.account_id,
                r.mask,
                bool(r.invert_amounts),
                r.history_from,
                r.unlinked_at,
                r.role,
            )
            for r in rows
        ]

    async def link_adapters(self) -> list[tuple[UUID, str | None, str, bool]]:
        rows = (await self._s.execute(_LINK_ADAPTERS)).all()
        return [(r[0], r[1], r[2], bool(r[3])) for r in rows]

    async def set_role(self, connection_id: UUID, external_account_id: str, role: str) -> bool:
        result = await self._s.execute(
            _SET_ROLE, {"conn": connection_id, "ext": external_account_id, "role": role}
        )
        return int(getattr(result, "rowcount", 0)) == 1

    async def demote_others(self, account_id: UUID, connection_id: UUID) -> list[UUID]:
        rows = (
            await self._s.execute(_DEMOTE_OTHERS, {"account": account_id, "conn": connection_id})
        ).all()
        return sorted({r[0] for r in rows}, key=str)

    async def add_link(
        self,
        connection_id: UUID,
        external_account_id: str,
        account_id: UUID,
        *,
        mask: str | None,
        name: str,
        history_from: date | None,
        role: str = "primary",
    ) -> None:
        await self._s.execute(
            _ADD_LINK,
            {
                "conn": connection_id,
                "ext": external_account_id,
                "account": account_id,
                "mask": mask,
                "name": name,
                "history_from": history_from,
                "role": role,
            },
        )

    async def touch_link(
        self,
        connection_id: UUID,
        external_account_id: str,
        *,
        mask: str | None,
        name: str,
        history_from: date | None,
    ) -> None:
        await self._s.execute(
            _TOUCH_LINK,
            {
                "conn": connection_id,
                "ext": external_account_id,
                "mask": mask,
                "name": name,
                "history_from": history_from,
            },
        )

    async def relink(self, connection_id: UUID, external_account_id: str, account_id: UUID) -> bool:
        result = await self._s.execute(
            _RELINK, {"conn": connection_id, "ext": external_account_id, "account": account_id}
        )
        return _rowcount(result) == 1

    async def set_invert(self, account_id: UUID, invert: bool) -> list[UUID]:
        rows = (await self._s.execute(_SET_INVERT, {"account": account_id, "invert": invert})).all()
        return sorted({r[0] for r in rows}, key=str)

    async def unlink_all(self, connection_id: UUID, at: datetime) -> int:
        return _rowcount(await self._s.execute(_UNLINK_ALL, {"conn": connection_id, "at": at}))

    async def add_suggestion(
        self,
        suggestion_id: UUID,
        connection_id: UUID,
        external_account_id: str,
        new_account_id: UUID,
        candidate_account_id: UUID,
    ) -> bool:
        result = await self._s.execute(
            _ADD_SUGGESTION,
            {
                "id": suggestion_id,
                "conn": connection_id,
                "ext": external_account_id,
                "new": new_account_id,
                "candidate": candidate_account_id,
            },
        )
        return _rowcount(result) == 1

    async def suggestions(self, connection_id: UUID | None = None) -> list[SuggestionRow]:
        rows = (await self._s.execute(_SUGGESTIONS, {"conn": connection_id})).all()
        return [_suggestion(r) for r in rows]

    async def suggestion(self, suggestion_id: UUID) -> SuggestionRow | None:
        row = (await self._s.execute(_SUGGESTION, {"id": suggestion_id})).first()
        return None if row is None else _suggestion(row)

    async def decide_suggestion(self, suggestion_id: UUID, status: str, at: datetime) -> bool:
        result = await self._s.execute(
            _DECIDE_SUGGESTION, {"id": suggestion_id, "status": status, "at": at}
        )
        return _rowcount(result) == 1

    async def insert_raw(  # noqa: PLR0913 - one column each, the last keyword-only
        self,
        raw_id: UUID,
        connection_id: UUID,
        run_id: UUID | None,
        kind: str,
        external_id: str,
        payload_enc: bytes,
        payload_hash: str,
        key_version: int,
        *,
        import_batch_id: UUID | None = None,
    ) -> bool:
        result = await self._s.execute(
            _INSERT_RAW,
            {
                "id": raw_id,
                "conn": connection_id,
                "run": run_id,
                "kind": kind,
                "ext": external_id,
                "payload": payload_enc,
                "hash": payload_hash,
                "version": key_version,
                "batch": import_batch_id,
            },
        )
        return _rowcount(result) == 1

    async def raw_records(
        self, connection_id: UUID, after: tuple[datetime, UUID] | None, limit: int
    ) -> list[RawRow]:
        rows = (
            await self._s.execute(
                _RAW,
                {
                    "conn": connection_id,
                    "after_at": after[0] if after else None,
                    "after_id": after[1] if after else None,
                    "limit": limit,
                },
            )
        ).all()
        return [
            RawRow(r.id, r.kind, r.external_id, bytes(r.payload_enc), r.key_version, r.received_at)
            for r in rows
        ]

    async def set_cursor(self, connection_id: UUID, cursor: str | None) -> None:
        await self._s.execute(_SET_CURSOR, {"id": connection_id, "cursor": cursor})

    async def save_health(
        self,
        connection_id: UUID,
        state: HealthState,
        *,
        last_success_at: datetime | None,
        last_error_code: str | None,
        next_sync_at: datetime | None,
    ) -> None:
        await self._s.execute(
            _SAVE_HEALTH,
            {
                "id": connection_id,
                "status": state.status.value,
                "since": state.status_since,
                "first": state.first_failure_at,
                "count": state.failure_count,
                "success": last_success_at,
                "code": last_error_code,
                "next": next_sync_at,
            },
        )

    async def set_next_sync(self, connection_id: UUID, at: datetime | None) -> None:
        await self._s.execute(_SET_NEXT, {"id": connection_id, "next": at})

    async def institution_routing(self, institution_id: UUID) -> list[str]:
        value = (await self._s.execute(_ROUTING, {"id": institution_id})).scalar_one_or_none()
        return [str(r) for r in value] if isinstance(value, list) else []

    async def notices(self, institution_ids: Sequence[UUID], at: datetime) -> list[NoticeRow]:
        if not institution_ids:
            return []
        rows = (
            await self._s.execute(_NOTICES, {"ids": [str(i) for i in institution_ids], "at": at})
        ).all()
        return [NoticeRow(r[0], r[1], r[2], r[3], r[4], r[5], r[6]) for r in rows]

    async def emit(self, type: str, aggregate_id: UUID, payload: Mapping[str, object]) -> None:
        await outbox.emit(
            self._s, aggregate="connection", aggregate_id=aggregate_id, type=type, payload=payload
        )


def _suggestion(r: Any) -> SuggestionRow:
    return SuggestionRow(
        r.id,
        r.connection_id,
        r.external_account_id,
        r.new_account_id,
        r.candidate_account_id,
        r.status,
    )
