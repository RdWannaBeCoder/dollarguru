"""What the people in a household changed (FR-090, docs/specs/M1.12.md §5.3).

Read from the household's audit chain, so it starts with everything already recorded and can't
say anything else than the audit log does. An entry about something this person can't see is left
out. Only the actions named here are shown: a new one has to be given words first.
"""

from __future__ import annotations

from datetime import datetime
from typing import Annotated

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from dollarguru.contexts.identity.domain.roles import Permission, require
from dollarguru.contexts.platform.application.ops import ActivityPage
from dollarguru.contexts.platform.infrastructure.ops_read import SqlAuditReader
from dollarguru.db.web import household_session
from dollarguru.entrypoints.http.deps import HouseholdActor
from dollarguru.entrypoints.http.households import ERRORS

router = APIRouter(prefix="/v1", tags=["members"])
PAGE = 50

LEDGER_ACTIONS = {
    "categorize": "Changed a category",
    "annotate": "Changed a note, tag or flag",
    "bulk_categorize": "Changed a category for several",
    "review": "Decided in Review",
    "undo": "Undid a change",
    "link_transfer": "Linked a transfer",
    "confirm_transfer": "Confirmed a transfer",
    "unlink_transfer": "Said it is not a transfer",
    "create_rule": "Made a rule",
    "change_rule": "Changed a rule",
    "accept_rule": "Accepted a proposed rule",
    "dismiss_rule": "Dismissed a proposed rule",
    "order_rules": "Changed the order of rules",
    "create_category": "Added a category",
    "change_category": "Changed a category's name or visibility",
    "exclude_from_ai": "Kept an account away from Claude",
    "include_in_ai": "Let Claude see an account again",
    "set_visibility": "Changed who sees an account",
    "set_owners": "Changed who owns an account",
}
ACTIONS = {
    "household.created": "Created the household",
    "household.renamed": "Renamed the household",
    "person.created": "Added a person",
    "person.updated": "Changed a person's details",
    "invitation.created": "Invited someone",
    "invitation.claimed": "Entered an invitation code",
    "invitation.declined": "Turned away someone who asked to join",
    "invitation.cancelled": "Cancelled an invitation",
    "member.joined": "Let someone into the household",
    "member.role_changed": "Changed someone's role",
    "member.left": "Left the household",
    "member.removed": "Removed someone from the household",
    "consent.granted": "Gave a consent",
    "consent.revoked": "Withdrew a consent",
    "account.update": "Changed an account",
    "account.confirm_type": "Confirmed an account's type",
    "account.balance_snapshot": "Entered a balance",
    "connection.disconnect": "Disconnected a bank",
    "link.complete": "Connected a bank",
    "import.commit": "Imported a statement",
    "import.undo": "Undid an import",
    "txn.create_manual": "Added a transaction by hand",
    "txn.correct_manual": "Corrected a transaction added by hand",
    "txn.void_manual": "Removed a transaction added by hand",
    "budget.created": "Created a budget",
    "budget.plan_changed": "Changed a budget's plan",
    "budget.updated": "Changed a budget's settings",
    "budget.transaction_added": "Counted a transaction in a budget",
    "budget.transaction_removed": "Left a transaction out of a budget",
    "budget.transaction_reset": "Took back a choice about a budget",
    **{f"ledger.{action}": words for action, words in LEDGER_ACTIONS.items()},
}


class ActivityEntryOut(BaseModel):
    id: str
    at: datetime
    by: str | None = Field(description="null when DollarGuru did it")
    action: str = Field(description="A code; new ones can appear. Show `summary`")
    summary: str
    subject: str | None = Field(description="Whom or what it was about, when it has a name")


class ActivityOut(BaseModel):
    entries: list[ActivityEntryOut]
    next_cursor: str | None

    @classmethod
    def of(cls, page: ActivityPage) -> ActivityOut:
        return cls(
            entries=[
                ActivityEntryOut(
                    id=str(e.id),
                    at=e.at,
                    by=e.by,
                    action=e.action,
                    summary=ACTIONS[e.action],
                    subject=e.subject,
                )
                for e in page.entries
            ],
            next_cursor=str(page.next_before) if page.next_before else None,
        )


@router.get("/activity", operation_id="listActivity", responses=ERRORS)
async def list_activity(
    session: Annotated[AsyncSession, Depends(household_session)],
    actor: HouseholdActor,
    cursor: Annotated[str | None, Query(pattern=r"^[0-9]{1,18}$")] = None,
) -> ActivityOut:
    """What members changed, newest first. Entries about accounts you can't see are left out."""
    require(actor.role, Permission.HOUSEHOLD_READ)
    page = await SqlAuditReader(session).activity(
        list(ACTIONS), before=int(cursor) if cursor else None, limit=PAGE
    )
    return ActivityOut.of(page)
