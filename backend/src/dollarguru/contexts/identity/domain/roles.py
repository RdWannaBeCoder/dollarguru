"""Household roles and what each may do (FR-088 groundwork).

The `member_role` enum is owner, adult, viewer, advisor (docs/01 §3). Creating a
household makes an owner; an invitation names the other roles (M1.12). Every write
route asks `require(role, permission)`.
"""

from __future__ import annotations

from enum import StrEnum

from dollarguru.contexts.identity.domain.errors import PermissionDeniedError


class Role(StrEnum):
    OWNER = "owner"
    ADULT = "adult"
    VIEWER = "viewer"
    ADVISOR = "advisor"


class Permission(StrEnum):
    HOUSEHOLD_READ = "household.read"
    HOUSEHOLD_MANAGE = "household.manage"
    PERSONS_MANAGE = "persons.manage"
    CONSENTS_MANAGE_ANY = "consents.manage_any"  # grant or revoke for any person in the household
    AUDIT_READ = "audit.read"  # the household's audit chain in the console (M0.8)
    # Connections and accounts: refresh, repair, disconnect, review duplicates (M1.1).
    ACCOUNTS_MANAGE = "accounts.manage"
    # Categories, notes, tags, transfers, rules and review (M1.8, FR-088).
    TRANSACTIONS_EDIT = "transactions.edit"
    BUDGETS_EDIT = "budgets.edit"  # create and change budgets (M1.9, FR-088)
    # Assign accounts whose owners can't sign in (M1.12). Your own accounts need no permission.
    SHARING_EDIT = "sharing.edit"
    MEMBERS_MANAGE = "members.manage"  # invite, remove, change roles (M1.12, FR-080, FR-088)


_GRANTS: dict[Role, frozenset[Permission]] = {
    Role.OWNER: frozenset(Permission),
    Role.ADULT: frozenset(
        {
            Permission.HOUSEHOLD_READ,
            Permission.ACCOUNTS_MANAGE,
            Permission.TRANSACTIONS_EDIT,
            Permission.BUDGETS_EDIT,
            Permission.SHARING_EDIT,
        }
    ),
    Role.VIEWER: frozenset({Permission.HOUSEHOLD_READ}),
    # Advisors use scoped AccessGrants (Phase 4), not membership permissions.
    Role.ADVISOR: frozenset(),
}


def allows(role: Role, permission: Permission) -> bool:
    return permission in _GRANTS[role]


def require(role: Role | None, permission: Permission) -> None:
    if role is None or not allows(role, permission):
        raise PermissionDeniedError(f"role {role} may not {permission}")
