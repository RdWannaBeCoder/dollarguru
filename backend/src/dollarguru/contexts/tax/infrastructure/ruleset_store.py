"""SQL side of rulesets: the `rule_set_version` table (migration 0001_core).

Inserts and activation run as dg_owner (`refdata rulesets`); the app role only reads.
"""

from __future__ import annotations

import uuid
from typing import Any

from sqlalchemy import bindparam, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.ext.asyncio import AsyncSession

from dollarguru.contexts.tax.application.rulesets import StoredRuleset
from dollarguru.contexts.tax.domain.ruleset import ParsedRuleset

# Stable ids, so the same version has the same id on every host.
_NAMESPACE = uuid.UUID("19ecad9b-192e-465a-80ff-fe2ffae2aba8")

_FIND = text(
    "SELECT jurisdiction, tax_year, version, content_hash, content, "
    "activated_at IS NOT NULL AS active FROM rule_set_version "
    "WHERE jurisdiction = :j AND tax_year = :y AND version = :v"
)
_INSERT = text(
    "INSERT INTO rule_set_version (id, jurisdiction, tax_year, version, effective_from, "
    "content_hash, content, source_citations) VALUES (:id, :j, :y, :v, :effective_from, "
    ":content_hash, :content, :citations)"
).bindparams(bindparam("content", type_=JSONB), bindparam("citations", type_=JSONB))
_ACTIVATE = text(
    "UPDATE rule_set_version SET activated_at = now() "
    "WHERE jurisdiction = :j AND tax_year = :y AND version = :v RETURNING id"
)
# The most recently activated version wins; activating an older one rolls back to it.
_ACTIVE = text(
    "SELECT jurisdiction, tax_year, version, content_hash, content, "
    "activated_at IS NOT NULL AS active FROM rule_set_version "
    "WHERE jurisdiction = :j AND tax_year = :y AND activated_at IS NOT NULL "
    "ORDER BY activated_at DESC, version DESC LIMIT 1"
)


def ruleset_id(jurisdiction: str, tax_year: int, version: str) -> uuid.UUID:
    return uuid.uuid5(_NAMESPACE, f"{jurisdiction}:{tax_year}:{version}")


def _stored(row: Any) -> StoredRuleset:
    return StoredRuleset(
        row.jurisdiction, row.tax_year, row.version, row.content_hash, row.content, row.active
    )


class SqlRulesetStore:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def find(self, jurisdiction: str, tax_year: int, version: str) -> StoredRuleset | None:
        row = (
            await self._session.execute(_FIND, {"j": jurisdiction, "y": tax_year, "v": version})
        ).one_or_none()
        return None if row is None else _stored(row)

    async def insert(self, parsed: ParsedRuleset) -> None:
        m = parsed.meta
        await self._session.execute(
            _INSERT,
            {
                "id": ruleset_id(m.jurisdiction, m.tax_year, m.version),
                "j": m.jurisdiction,
                "y": m.tax_year,
                "v": m.version,
                "effective_from": m.effective_from,
                "content_hash": parsed.content_hash,
                "content": parsed.content,
                "citations": parsed.citations,
            },
        )

    async def activate(self, jurisdiction: str, tax_year: int, version: str) -> bool:
        result = await self._session.execute(
            _ACTIVATE, {"j": jurisdiction, "y": tax_year, "v": version}
        )
        return result.scalar_one_or_none() is not None

    async def active(self, jurisdiction: str, tax_year: int) -> StoredRuleset | None:
        row = (
            await self._session.execute(_ACTIVE, {"j": jurisdiction, "y": tax_year})
        ).one_or_none()
        return None if row is None else _stored(row)
