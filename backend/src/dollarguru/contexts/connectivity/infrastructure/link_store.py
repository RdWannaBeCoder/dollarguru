"""Link sessions, the provider Item count and new provider connections (docs/specs/M1.3.md §3.3)."""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from dollarguru.contexts.connectivity.application.link_ports import (
    LinkAccount,
    LinkDiagnostics,
    LinkEvent,
    LinkSessionRow,
    NewProviderConnection,
    Quota,
)

_COLS = (
    "id, user_id, person_id, adapter, mode, connection_id, status, link_token, "
    "public_token_sealed, institution_ext_id, institution_name, accounts, error_code, "
    "created_at, expires_at, completed_at"
)
_INSERT = text(
    "INSERT INTO link_session (id, household_id, user_id, person_id, adapter, mode, "
    "connection_id, status, expires_at) VALUES (:id, app_household(), :user, :person, "
    ":adapter, :mode, :conn, 'pending', :expires)"
)
_GET = text(f"SELECT {_COLS} FROM link_session WHERE id = :id")  # noqa: S608  # nosec B608 - constant
_GET_LOCK = text(f"SELECT {_COLS} FROM link_session WHERE id = :id FOR UPDATE")  # noqa: S608  # nosec B608 - constant
_READY = text(
    "UPDATE link_session SET status = 'ready', link_token = :token, expires_at = :expires "
    "WHERE id = :id AND status = 'pending'"
)
_COMPLETE = text(
    "UPDATE link_session SET status = 'exchanging', public_token_sealed = :sealed, "
    "institution_ext_id = :inst, institution_name = :name, accounts = CAST(:accounts AS jsonb), "
    "link_token = NULL WHERE id = :id AND status = 'ready'"
)
_FINISH = text(
    "UPDATE link_session SET status = :status, error_code = :code, "
    "connection_id = COALESCE(:conn, connection_id), completed_at = :at, link_token = NULL, "
    "public_token_sealed = NULL WHERE id = :id AND status NOT IN "
    "('done', 'duplicate', 'failed', 'expired', 'exited')"
)
# Diagnostics may arrive after the session ended (Link doesn't order its callbacks), so neither
# statement looks at the status. A later report never erases an earlier value.
_DIAGNOSE = text(
    "UPDATE link_session SET "
    "provider_session_id = COALESCE(:session, provider_session_id), "
    "provider_request_id = COALESCE(:request, provider_request_id), "
    "exit_status = COALESCE(:exit_status, exit_status), "
    "institution_ext_id = COALESCE(institution_ext_id, :inst) WHERE id = :id"
)
_ADD_EVENTS = text(
    "UPDATE link_session SET events = events || CAST(:events AS jsonb) "
    "WHERE id = :id AND jsonb_array_length(events) + :n <= 500"
)
_EXPIRE = text(
    "UPDATE link_session SET status = 'expired', link_token = NULL, public_token_sealed = NULL, "
    "completed_at = :at WHERE expires_at <= :at AND status IN ('pending', 'ready', 'exchanging')"
)
# Finished handshakes are kept a week for the console's outcome counts, then deleted.
_DELETE_OLD = text("DELETE FROM link_session WHERE created_at < :before")
_QUOTA = text(
    "SELECT provider, environment, item_cap, items_created, worker_ready_at FROM provider_quota "
    "WHERE provider = :provider AND environment = :env"
)
_WORKER_READY = text(
    "UPDATE provider_quota SET worker_ready_at = :at, updated_at = now() "
    "WHERE provider = :provider AND environment = :env"
)
_COUNT_ITEM = text(
    "UPDATE provider_quota SET items_created = items_created + 1, updated_at = :at "
    "WHERE provider = :provider AND environment = :env RETURNING items_created"
)
_LIVE_ITEM = text(
    "SELECT id FROM connection WHERE adapter = :adapter AND status <> 'disabled' "
    "AND person_id IS NOT DISTINCT FROM :person "
    "AND provider_meta ->> 'institution_ext_id' = :inst ORDER BY created_at LIMIT 1"
)
_INSTITUTION_BY_PROVIDER = text(
    "SELECT id FROM institution WHERE meta -> 'provider_ids' ->> :adapter = :ext "
    "UNION ALL SELECT id FROM institution WHERE lower(name) = lower(:name) AND country = 'CA' "
    "LIMIT 1"
)
_CREATE_CONN = text(
    "INSERT INTO connection (id, household_id, institution_id, person_id, adapter, display_name, "
    "status, consent_id, provider_item_ref, provider_meta, credential_ref, next_sync_at) "
    "VALUES (:id, app_household(), :inst, :person, :adapter, :name, 'healthy', :consent, "
    ":item_ref, CAST(:meta AS jsonb), :cred_ref, NULL)"
)
# One active account-access consent per person (consent_one_active): a person's second bank
# joins the consent their first one granted.
_CONSENT = text(
    "INSERT INTO consent (id, household_id, person_id, kind, scope, granted_at) VALUES "
    "(:id, app_household(), :person, 'account_access', CAST(:scope AS jsonb), :at) "
    "ON CONFLICT (household_id, person_id, kind, (scope ->> 'document_id')) "
    "WHERE revoked_at IS NULL DO NOTHING"
)
_ACTIVE_CONSENT = text(
    "SELECT id FROM consent WHERE person_id IS NOT DISTINCT FROM :person "
    "AND kind = 'account_access' AND revoked_at IS NULL"
)
# Revoked only when the last live connection under it goes.
_REVOKE_CONSENT = text(
    "UPDATE consent co SET revoked_at = :at FROM connection c "
    "WHERE c.id = :conn AND co.id = c.consent_id AND co.revoked_at IS NULL "
    "AND NOT EXISTS (SELECT 1 FROM connection o WHERE o.consent_id = co.id "
    "AND o.id <> c.id AND o.status <> 'disabled')"
)
_REAUTHED = text(
    "UPDATE connection SET status = 'healthy', status_since = :at, last_error_code = NULL, "
    "first_failure_at = NULL, failure_count = 0 WHERE id = :conn AND status <> 'disabled'"
)
_PERSON_OF_USER = text("SELECT id FROM person WHERE user_id = :user LIMIT 1")


def _accounts(value: Any) -> tuple[LinkAccount, ...]:
    items: list[Any] = value if isinstance(value, list) else json.loads(value or "[]")
    return tuple(
        LinkAccount(
            external_id=str(a["id"]),
            name=str(a.get("name") or ""),
            mask=a.get("mask"),
            type=a.get("type"),
            subtype=a.get("subtype"),
        )
        for a in items
    )


def _row(r: Any) -> LinkSessionRow:
    return LinkSessionRow(
        session_id=r.id,
        user_id=r.user_id,
        person_id=r.person_id,
        adapter=r.adapter,
        mode=r.mode,
        connection_id=r.connection_id,
        status=r.status,
        link_token=r.link_token,
        public_token_sealed=bytes(r.public_token_sealed) if r.public_token_sealed else None,
        institution_ext_id=r.institution_ext_id,
        institution_name=r.institution_name,
        accounts=_accounts(r.accounts),
        error_code=r.error_code,
        created_at=r.created_at,
        expires_at=r.expires_at,
        completed_at=r.completed_at,
    )


def _rowcount(result: object) -> int:
    return int(getattr(result, "rowcount", 0))


class SqlLinkStore:
    def __init__(self, session: AsyncSession) -> None:
        self._s = session

    async def create(
        self,
        session_id: UUID,
        *,
        user_id: UUID,
        person_id: UUID | None,
        adapter: str,
        mode: str,
        connection_id: UUID | None,
        expires_at: datetime,
    ) -> None:
        await self._s.execute(
            _INSERT,
            {
                "id": session_id,
                "user": user_id,
                "person": person_id,
                "adapter": adapter,
                "mode": mode,
                "conn": connection_id,
                "expires": expires_at,
            },
        )

    async def get(self, session_id: UUID, *, lock: bool = False) -> LinkSessionRow | None:
        row = (await self._s.execute(_GET_LOCK if lock else _GET, {"id": session_id})).first()
        return None if row is None else _row(row)

    async def ready(self, session_id: UUID, token: str, expires_at: datetime) -> bool:
        result = await self._s.execute(
            _READY, {"id": session_id, "token": token, "expires": expires_at}
        )
        return _rowcount(result) == 1

    async def complete(
        self,
        session_id: UUID,
        *,
        sealed: bytes,
        institution_ext_id: str | None,
        institution_name: str | None,
        accounts: Sequence[LinkAccount],
    ) -> bool:
        payload = [
            {
                "id": a.external_id,
                "name": a.name,
                "mask": a.mask,
                "type": a.type,
                "subtype": a.subtype,
            }
            for a in accounts
        ]
        result = await self._s.execute(
            _COMPLETE,
            {
                "id": session_id,
                "sealed": sealed,
                "inst": institution_ext_id,
                "name": institution_name,
                "accounts": json.dumps(payload),
            },
        )
        return _rowcount(result) == 1

    async def finish(
        self,
        session_id: UUID,
        status: str,
        at: datetime,
        *,
        error_code: str | None = None,
        connection_id: UUID | None = None,
    ) -> bool:
        result = await self._s.execute(
            _FINISH,
            {
                "id": session_id,
                "status": status,
                "code": error_code,
                "conn": connection_id,
                "at": at,
            },
        )
        return _rowcount(result) == 1

    async def diagnose(self, session_id: UUID, found: LinkDiagnostics) -> None:
        await self._s.execute(
            _DIAGNOSE,
            {
                "id": session_id,
                "session": found.provider_session_id,
                "request": found.provider_request_id,
                "exit_status": found.exit_status,
                "inst": found.institution_ext_id,
            },
        )

    async def add_events(self, session_id: UUID, events: Sequence[LinkEvent]) -> bool:
        """False when the session already holds as many events as it may (nothing is added)."""
        payload = [
            {
                "name": e.name,
                "at": e.at.astimezone(UTC).isoformat(),
                "view": e.view,
                "error_code": e.error_code,
                "mfa_type": e.mfa_type,
            }
            for e in events
        ]
        result = await self._s.execute(
            _ADD_EVENTS, {"id": session_id, "events": json.dumps(payload), "n": len(payload)}
        )
        return _rowcount(result) == 1

    async def expire(self, at: datetime, keep_after: datetime) -> int:
        expired = _rowcount(await self._s.execute(_EXPIRE, {"at": at}))
        await self._s.execute(_DELETE_OLD, {"before": keep_after})
        return expired

    async def quota(self, provider: str, environment: str) -> Quota | None:
        row = (await self._s.execute(_QUOTA, {"provider": provider, "env": environment})).first()
        if row is None:
            return None
        return Quota(
            row.provider,
            row.environment,
            int(row.item_cap),
            int(row.items_created),
            worker_ready=row.worker_ready_at is not None,
        )

    async def set_worker_ready(self, provider: str, environment: str, at: datetime | None) -> None:
        """System scope (provider_quota has no household): the worker's startup announcement."""
        await self._s.execute(_WORKER_READY, {"provider": provider, "env": environment, "at": at})

    async def count_item(self, provider: str, environment: str, at: datetime) -> int | None:
        row = (
            await self._s.execute(_COUNT_ITEM, {"provider": provider, "env": environment, "at": at})
        ).first()
        return None if row is None else int(row[0])

    async def live_item(
        self, adapter: str, person_id: UUID | None, institution_ext_id: str
    ) -> UUID | None:
        row = (
            await self._s.execute(
                _LIVE_ITEM, {"adapter": adapter, "person": person_id, "inst": institution_ext_id}
            )
        ).first()
        return None if row is None else row[0]

    async def institution_for(
        self, adapter: str, ext_id: str | None, name: str | None
    ) -> UUID | None:
        row = (
            await self._s.execute(
                _INSTITUTION_BY_PROVIDER,
                {"adapter": adapter, "ext": ext_id or "", "name": name or ""},
            )
        ).first()
        return None if row is None else row[0]

    async def person_of_user(self, user_id: UUID) -> UUID | None:
        row = (await self._s.execute(_PERSON_OF_USER, {"user": user_id})).first()
        return None if row is None else row[0]

    async def create_connection(self, new: NewProviderConnection) -> UUID:
        """Returns the consent the connection is filed under (new, or the person's active one)."""
        await self._s.execute(
            _CONSENT,
            {
                "id": new.consent_id,
                "person": new.person_id,
                "scope": json.dumps(dict(new.consent_scope), sort_keys=True),
                "at": new.at,
            },
        )
        consent = (await self._s.execute(_ACTIVE_CONSENT, {"person": new.person_id})).scalar_one()
        await self._s.execute(
            _CREATE_CONN,
            {
                "id": new.connection_id,
                "inst": new.institution_id,
                "person": new.person_id,
                "adapter": new.adapter,
                "name": new.display_name,
                "consent": consent,
                "item_ref": new.item_ref,
                "meta": json.dumps(dict(new.meta), sort_keys=True),
                # An opaque reference: the sealed token itself lives in dg_cred's table.
                "cred_ref": f"credstore://connection/{new.connection_id}",
            },
        )
        return UUID(str(consent))

    async def revoke_consent(self, connection_id: UUID, at: datetime) -> bool:
        return (
            _rowcount(await self._s.execute(_REVOKE_CONSENT, {"conn": connection_id, "at": at}))
            == 1
        )

    async def mark_reauthed(self, connection_id: UUID, at: datetime) -> bool:
        return _rowcount(await self._s.execute(_REAUTHED, {"conn": connection_id, "at": at})) == 1


def meta_json(meta: Mapping[str, object]) -> str:
    return json.dumps(dict(meta), sort_keys=True)
