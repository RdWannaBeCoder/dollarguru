"""SQL side of the change feed (docs/specs/M0.7.md §3), on the app role in the caller's household.

The log (`sync_change`) holds keys only. Rows are read from their tables under RLS, so the feed
can never show more than the caller's own household plus system reference data; a logged key
with no visible row is reported as a delete.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from dollarguru.contexts.platform.domain.sync import ENTITIES


@dataclass(frozen=True, slots=True)
class EntitySql:
    table: str
    keys: tuple[tuple[str, str], ...]  # (column, SQL type), in sort order
    doc: str  # jsonb_build_object(...) arguments: the row shape the app receives
    scope: str = "true"  # extra filter on top of RLS (RLS lets a user see all their households)
    full_filter: str = "true"  # extra filter for full snapshots only


_SQL: dict[str, EntitySql] = {
    "currency": EntitySql(
        "currency",
        (("code", "text"),),
        "'code', code, 'name', name, 'minor_units', minor_units",
    ),
    "institution": EntitySql(
        "institution",
        (("id", "uuid"),),
        "'id', id, 'key', key, 'name', name, 'kind', kind, 'country', country, "
        "'website', website, 'routing', routing",
    ),
    "institution_notice": EntitySql(
        "institution_notice",
        (("id", "uuid"),),
        "'id', id, 'institution_id', institution_id, 'severity', severity, 'title', title, "
        "'body', body, 'starts_at', starts_at, 'ends_at', ends_at",
        full_filter="ends_at IS NULL OR ends_at > now() - interval '30 days'",
    ),
    "category": EntitySql(
        "category",
        (("id", "uuid"),),
        "'id', id, 'key', key, 'name', name, 'group', grp, 'parent_id', parent_id, "
        "'tax_hint', tax_hint, 'system', household_id IS NULL, 'archived', archived",
    ),
    "fx_rate": EntitySql(
        "fx_rate",
        (("base", "text"), ("quote", "text"), ("as_of", "date"), ("source", "text")),
        # numeric as text: rates never pass through a float (CLAUDE.md #1)
        "'base', base, 'quote', quote, 'as_of', as_of, 'rate', rate::text, 'source', source, "
        "'source_ref', source_ref, 'fetched_at', fetched_at",
        # A new device needs recent rates, not the whole history (GET /v1/fx/rates has that).
        full_filter="as_of >= (SELECT max(as_of) - 30 FROM fx_rate)",
    ),
    "household": EntitySql(
        "household",
        (("id", "uuid"),),
        "'id', id, 'name', name, 'base_currency', base_currency, "
        "'home_jurisdiction', home_jurisdiction, 'created_at', created_at",
        scope="id = app_household()",
    ),
    "person": EntitySql(
        "person",
        (("id", "uuid"),),
        "'id', id, 'display_name', display_name, 'birth_date', birth_date, "
        "'relationship', relationship, 'is_tax_filer', is_tax_filer, 'user_id', user_id",
    ),
    "membership": EntitySql(
        "membership",
        (("user_id", "uuid"), ("household_id", "uuid")),
        "'user_id', user_id, 'household_id', household_id, 'role', role, 'created_at', created_at",
        scope="household_id = app_household()",
    ),
    "account": EntitySql(
        "account",
        (("id", "uuid"),),
        "'id', id, 'name', name, 'nickname', nickname, 'kind', kind, 'subtype', subtype, "
        "'registered_plan', registered_plan, 'currency', currency, 'jurisdiction', jurisdiction, "
        "'institution_id', institution_id, 'visibility', visibility, 'is_business', is_business, "
        "'opened_on', opened_on, 'closed_on', closed_on, 'status', status",
    ),
    "account_ownership": EntitySql(
        "account_ownership",
        (("account_id", "uuid"), ("person_id", "uuid")),
        "'account_id', account_id, 'person_id', person_id, 'share_bps', share_bps",
    ),
    "consent": EntitySql(
        "consent",
        (("id", "uuid"),),
        "'id', id, 'person_id', person_id, 'kind', kind, 'scope', scope, "
        "'granted_at', granted_at, 'revoked_at', revoked_at",
    ),
    "connection": EntitySql(
        "connection",
        (("id", "uuid"),),
        # Never credential_ref or the provider cursor.
        "'id', id, 'institution_id', institution_id, 'person_id', person_id, 'adapter', adapter, "
        "'display_name', display_name, 'status', status, 'status_since', status_since, "
        "'last_success_at', last_success_at, 'last_error_code', last_error_code, "
        "'next_sync_at', next_sync_at, 'created_at', created_at",
    ),
    "provider_account_link": EntitySql(
        "provider_account_link",
        (("connection_id", "uuid"), ("external_account_id", "text")),
        "'connection_id', connection_id, 'external_account_id', external_account_id, "
        "'account_id', account_id, 'mask', mask, 'name', name, 'history_from', history_from, "
        "'first_seen_at', first_seen_at, 'unlinked_at', unlinked_at, "
        "'invert_amounts', invert_amounts",
    ),
    "sync_run": EntitySql(
        "sync_run",
        (("id", "uuid"),),
        "'id', id, 'connection_id', connection_id, 'trigger', trigger, 'started_at', started_at, "
        "'finished_at', finished_at, 'outcome', outcome, 'error_code', error_code, "
        "'counts', CASE WHEN connection_id = ANY ((SELECT app_guarded_connections())::uuid[]) "
        "THEN '{}'::jsonb ELSE COALESCE(counts, '{}'::jsonb) END",
        full_filter="started_at > now() - interval '30 days'",
    ),
    "txn": EntitySql(
        "txn",
        (("id", "uuid"),),
        # Amounts are decimal strings (money_doc), never JSON numbers (CLAUDE.md #1).
        "'id', id, 'account_id', account_id, 'connection_id', connection_id, "
        "'posted_on', posted_on, 'authorized_at', authorized_at, 'pending', posted_on IS NULL, "
        "'amount', money_doc(amount_minor, currency), "
        "'original_amount', money_doc(orig_amount_minor, orig_currency), "
        "'fx_rate', fx_rate::text, 'description', COALESCE(description_clean, description_raw), "
        "'description_raw', description_raw, 'merchant_id', merchant_id, 'kind', kind, "
        "'source', source, 'certainty', certainty, 'observed_at', observed_at, "
        "'superseded_by', superseded_by",
        # A voided row (undone import, manual void) leaves the app's cache as a delete.
        scope="voided_at IS NULL",
    ),
    "balance_observation": EntitySql(
        "balance_observation",
        (("id", "uuid"),),
        "'id', id, 'account_id', account_id, 'as_of', as_of, "
        "'current', money_doc(current_minor, currency), "
        "'available', money_doc(available_minor, currency), "
        "'limit', money_doc(limit_minor, currency), 'source', source, 'certainty', certainty",
        scope="voided_at IS NULL",
    ),
    "txn_duplicate_review": EntitySql(
        "txn_duplicate_review",
        (("id", "uuid"),),
        "'id', id, 'txn_id', txn_id, 'duplicate_of_txn_id', duplicate_of_txn_id, "
        "'score', score::text, 'status', status, 'decided_at', decided_at",
    ),
    "data_quality_finding": EntitySql(
        "data_quality_finding",
        (("id", "uuid"),),
        "'id', id, 'account_id', account_id, 'check', check_kind, 'detail', detail, "
        "'status', status, 'fixable', check_kind = 'inverted_sign', "
        "'first_seen_at', first_seen_at, 'last_seen_at', last_seen_at, 'resolved_at', resolved_at",
    ),
    "link_suggestion": EntitySql(
        "link_suggestion",
        (("id", "uuid"),),
        "'id', id, 'connection_id', connection_id, 'external_account_id', external_account_id, "
        "'new_account_id', new_account_id, 'candidate_account_id', candidate_account_id, "
        "'status', status, 'created_at', created_at",
    ),
}
if tuple(_SQL) != ENTITIES:  # import-time wiring check: SQL specs must follow ENTITIES
    raise RuntimeError("sync_store._SQL is out of step with domain.sync.ENTITIES")


def _key_expr(spec: EntitySql) -> str:
    return "jsonb_build_object(" + ", ".join(f"'{c}', {c}::text" for c, _ in spec.keys) + ")"


def _cols(spec: EntitySql) -> str:
    return ", ".join(c for c, _ in spec.keys)


def _recordset_type(spec: EntitySql) -> str:
    return ", ".join(f"{c} {t}" for c, t in spec.keys)


def _by_keys_sql(spec: EntitySql) -> str:
    cols, typed = _cols(spec), _recordset_type(spec)
    return (
        f"SELECT {_key_expr(spec)} AS k, jsonb_build_object({spec.doc}) AS doc "  # noqa: S608  # nosec B608 - constant fragments, bound values
        f"FROM {spec.table} WHERE ({spec.scope}) AND ({cols}) IN "
        f"(SELECT {cols} FROM jsonb_to_recordset(CAST(:keys AS jsonb)) AS x({typed}))"
    )


def _full_sql(spec: EntitySql) -> str:
    cols, typed = _cols(spec), _recordset_type(spec)
    return (
        f"SELECT {_key_expr(spec)} AS k, jsonb_build_object({spec.doc}) AS doc "  # noqa: S608  # nosec B608 - constant fragments, bound values
        f"FROM {spec.table} WHERE ({spec.scope}) AND ({spec.full_filter}) AND "
        f"(CAST(:after AS jsonb) IS NULL OR ({cols}) > "
        f"(SELECT {cols} FROM jsonb_to_record(CAST(:after AS jsonb)) AS x({typed}))) "
        f"ORDER BY {cols} LIMIT :limit"
    )


_BY_KEYS = {name: text(_by_keys_sql(spec)) for name, spec in _SQL.items()}
_FULL = {name: text(_full_sql(spec)) for name, spec in _SQL.items()}

_EPOCH = text(
    "SELECT e.epoch::text || '.' || s.system_identifier::text || '.' || h.sharing_epoch::text "
    # Who sees which account changed: a phone must drop what it has and load again (M1.12 §3.3).
    "FROM sync_epoch e, pg_control_system() s, household h WHERE h.id = app_household()"
)
# xmin: every transaction below it has finished. xmax: no transaction at or above it has started.
# Neither call assigns this read-only request a transaction id.
_HORIZON = text("SELECT compacted_below::text FROM sync_epoch")
_WATERMARKS = text(
    "SELECT pg_snapshot_xmin(s)::text AS xmin, pg_snapshot_xmax(s)::text AS xmax "
    "FROM pg_current_snapshot() AS s"
)
_PENDING = "change_xid >= CAST(:since AS xid8) AND change_xid < CAST(:hi AS xid8)"
_FIRST = text(f"SELECT min(change_xid)::text FROM sync_change WHERE {_PENDING}")  # noqa: S608  # nosec B608 - constant
_BOUNDARY = text(
    f"SELECT change_xid::text FROM sync_change WHERE {_PENDING} "  # noqa: S608  # nosec B608 - constant
    "ORDER BY change_xid OFFSET :limit LIMIT 1"
)
_AFTER = text(
    "SELECT min(change_xid)::text FROM sync_change "
    "WHERE change_xid > CAST(:boundary AS xid8) AND change_xid < CAST(:hi AS xid8)"
)
_CHANGED = text(
    "SELECT DISTINCT entity, entity_key FROM sync_change "
    "WHERE change_xid >= CAST(:since AS xid8) AND change_xid < CAST(:upper AS xid8)"
)


def _int(v: str | None) -> int | None:
    return None if v is None else int(v)


class SqlSyncStore:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def epoch(self) -> str:
        return str((await self._session.execute(_EPOCH)).scalar_one())

    async def horizon(self) -> int:
        return int((await self._session.execute(_HORIZON)).scalar_one())

    async def watermarks(self) -> tuple[int, int]:
        row = (await self._session.execute(_WATERMARKS)).one()
        return int(row.xmin), int(row.xmax)

    async def bounds(
        self, since: int, hi: int, limit: int
    ) -> tuple[int | None, int | None, int | None]:
        p = {"since": str(since), "hi": str(hi)}
        first = _int((await self._session.execute(_FIRST, p)).scalar_one_or_none())
        if first is None:
            return None, None, None
        boundary = _int(
            (await self._session.execute(_BOUNDARY, {**p, "limit": limit})).scalar_one_or_none()
        )
        if boundary is None or boundary > first:
            return first, boundary, None
        after = _int(
            (
                await self._session.execute(_AFTER, {"boundary": str(boundary), "hi": str(hi)})
            ).scalar_one_or_none()
        )
        return first, boundary, after

    async def changed_keys(self, since: int, upper: int) -> dict[str, list[dict[str, str]]]:
        rows = (
            await self._session.execute(_CHANGED, {"since": str(since), "upper": str(upper)})
        ).all()
        out: dict[str, list[dict[str, str]]] = {}
        for entity, key in rows:
            if entity in _SQL:  # entities a newer server version logs are ignored here
                out.setdefault(entity, []).append(key)
        return out

    async def rows_by_keys(
        self, entity: str, keys: list[dict[str, str]]
    ) -> list[tuple[dict[str, str], dict[str, Any]]]:
        result = await self._session.execute(_BY_KEYS[entity], {"keys": json.dumps(keys)})
        return [(r.k, r.doc) for r in result.all()]

    async def full_page(
        self, entity: str, after: dict[str, str] | None, limit: int
    ) -> list[tuple[dict[str, str], dict[str, Any]]]:
        params = {"after": None if after is None else json.dumps(after), "limit": limit}
        result = await self._session.execute(_FULL[entity], params)
        return [(r.k, r.doc) for r in result.all()]
