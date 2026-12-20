"""Audit service: the one way any context records an audited action (NFR-006).

Call `record` inside the same household scope and transaction as the change it describes, so
the audit row commits or rolls back with it.
"""

from __future__ import annotations

from typing import Protocol

from dollarguru.contexts.platform.domain.audit import AuditEntry, ChainCheck, ChainRow, check_chain


class AuditStore(Protocol):
    async def append(self, entry: AuditEntry) -> int:
        """Insert the entry into the current scope's chain and return its id."""
        ...

    async def chain(self) -> list[ChainRow]:
        """The current scope's chain in id order, with recomputed hashes."""
        ...


async def record(store: AuditStore, entry: AuditEntry) -> int:
    return await store.append(entry)


async def verify(store: AuditStore) -> ChainCheck:
    """Recompute the current scope's chain and report the first broken link, if any."""
    return check_chain(await store.chain())


__all__ = ["AuditEntry", "AuditStore", "ChainCheck", "ChainRow", "record", "verify"]
