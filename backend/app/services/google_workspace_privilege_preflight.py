"""Shared, read-only Google privilege preflight for guarded Workspace mutations.

Every guarded write family that requires verified delegated-administrator privileges evaluates
the same evidence: the direct and group-derived role assignments of the connector's delegated
subject as returned by ``GoogleWorkspaceAdminRoles.list_user_assignments``. Only CUSTOMER-scoped
assignments with a resolved role count; an assigned super-administrator role implies every
required privilege. Organizational-unit-scoped assignments are deliberately ignored, because
they cannot prove authority over the whole customer and the guarded flows do not model the
OU coverage of a delegated role. The check fails closed: missing role evidence is a missing
privilege.

This module performs no Google write and holds no family-specific policy; callers pass the
privilege set and the typed error code of their own workflow.
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import Protocol
from uuid import UUID

from app.connectors.google_workspace_errors import GoogleWorkspaceError, GoogleWorkspaceErrorCode
from app.models import User
from app.services.google_workspace_admin_roles import WorkspaceUserRoleAssignmentInventory

# Google Admin SDK ``privilegeName`` values used by the guarded Organizational Unit writes.
ORGUNIT_CREATE_PRIVILEGES = frozenset({"ORGANIZATION_UNITS_CREATE", "ORGANIZATION_UNITS_RETRIEVE"})
ORGUNIT_UPDATE_PRIVILEGES = frozenset({"ORGANIZATION_UNITS_UPDATE", "ORGANIZATION_UNITS_RETRIEVE"})
USER_ORGUNIT_MOVE_PRIVILEGES = frozenset(
    {"USERS_UPDATE", "USERS_RETRIEVE", "ORGANIZATION_UNITS_RETRIEVE"}
)


class UserRoleAssignmentReader(Protocol):
    def list_user_assignments(
        self, *, actor: User, organization_id: UUID, user_id: str
    ) -> WorkspaceUserRoleAssignmentInventory: ...


def granted_customer_privileges(
    inventory: WorkspaceUserRoleAssignmentInventory, required: Iterable[str]
) -> tuple[set[str], bool]:
    """Return verified customer-scoped privileges and whether a super-admin role is assigned."""

    required_set = set(required)
    granted: set[str] = set()
    super_admin_role = False
    for assignment in inventory.assignments:
        if assignment.assignment.scope_type != "CUSTOMER" or assignment.role is None:
            continue
        if assignment.role.is_super_admin_role:
            super_admin_role = True
            granted.update(required_set)
        granted.update(privilege.privilege_name for privilege in assignment.role.privileges)
    return granted, super_admin_role


def require_customer_privileges(
    admin_roles: UserRoleAssignmentReader | None,
    *,
    actor: User,
    organization_id: UUID,
    administrator_id: str,
    required: Iterable[str],
    error_code: GoogleWorkspaceErrorCode,
) -> None:
    """Fail closed unless the delegated subject holds every required customer privilege.

    ``administrator_id`` must be the immutable Google user ID of the connector's delegated
    subject, already resolved by the caller inside the verified customer. A missing role reader
    is treated as missing evidence.
    """

    required_set = frozenset(required)
    if admin_roles is None or not required_set:
        raise GoogleWorkspaceError(error_code)
    inventory = admin_roles.list_user_assignments(
        actor=actor, organization_id=organization_id, user_id=administrator_id
    )
    granted, _ = granted_customer_privileges(inventory, required_set)
    if not required_set.issubset(granted):
        raise GoogleWorkspaceError(error_code)


def require_customer_super_admin(
    admin_roles: UserRoleAssignmentReader | None,
    *,
    actor: User,
    organization_id: UUID,
    administrator_id: str,
    error_code: GoogleWorkspaceErrorCode,
) -> None:
    """Fail closed unless the delegated subject holds a CUSTOMER-scoped super-admin role.

    Used where a delegated role is not enough evidence: Directory list calls only return the
    users and devices a delegated administrator can see, so a restricted role could make a
    non-empty Organizational Unit look empty (DIR-003.7 OU delete).
    """

    if admin_roles is None:
        raise GoogleWorkspaceError(error_code)
    inventory = admin_roles.list_user_assignments(
        actor=actor, organization_id=organization_id, user_id=administrator_id
    )
    _, super_admin_role = granted_customer_privileges(inventory, ())
    if not super_admin_role:
        raise GoogleWorkspaceError(error_code)
