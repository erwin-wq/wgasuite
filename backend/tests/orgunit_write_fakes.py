"""Shared fakes for the DIR-003.5 hardened Organizational Unit write tests."""

from __future__ import annotations

from typing import Any, Literal

from app.services.google_workspace_admin_roles import (
    WorkspaceAdminPrincipal,
    WorkspaceAdminRole,
    WorkspaceRoleAssignment,
    WorkspaceRolePrivilege,
    WorkspaceUserRoleAssignment,
    WorkspaceUserRoleAssignmentInventory,
)
from app.services.google_workspace_user_lookup import GoogleWorkspaceUserLookupResult

SESSION = "a" * 64
OTHER_SESSION = "b" * 64


def _subject(user_id: str) -> GoogleWorkspaceUserLookupResult:
    return GoogleWorkspaceUserLookupResult(
        id=user_id,
        customer_id="C-google-1",
        full_name="Admin",
        primary_email="admin@example.com",
        aliases=[],
        non_editable_aliases=[],
        suspended=False,
        archived=False,
        org_unit_path="/",
        is_mailbox_setup=True,
        matched_by="primary_email",
        is_super_admin=False,
        is_delegated_admin=True,
        is_guest_user=False,
    )


def role_assignment(
    user_id: str,
    *,
    privileges: tuple[str, ...] = (),
    super_admin: bool = False,
    scope_type: Literal["CUSTOMER", "ORG_UNIT", "UNKNOWN"] = "CUSTOMER",
) -> WorkspaceUserRoleAssignment:
    role = WorkspaceAdminRole(
        role_id="role-1",
        name="Super Admin" if super_admin else "Delegated OU administrator",
        description=None,
        is_system_role=super_admin,
        is_super_admin_role=super_admin,
        privileges=tuple(WorkspaceRolePrivilege("directory", name) for name in privileges),
    )
    return WorkspaceUserRoleAssignment(
        assignment=WorkspaceRoleAssignment(
            assignment_id="assignment-1",
            role_id=role.role_id,
            assigned_to=user_id,
            assignee_type="USER",
            scope_type=scope_type,
            org_unit_id="id:scoped" if scope_type == "ORG_UNIT" else None,
            condition=None,
        ),
        role=role,
        provenance="DIRECT",
        principal=WorkspaceAdminPrincipal(
            outcome="verified",
            identity_type="USER",
            principal_id=user_id,
            primary_email="admin@example.com",
        ),
    )


class FakeAdminRoles:
    """Returns configurable role evidence for the delegated subject; super admin by default."""

    def __init__(self, admin_id: str = "admin-1") -> None:
        self.admin_id = admin_id
        self.assignments: tuple[WorkspaceUserRoleAssignment, ...] = (
            role_assignment(admin_id, super_admin=True),
        )
        self.calls: list[dict[str, Any]] = []

    def grant(
        self,
        *privileges: str,
        scope_type: Literal["CUSTOMER", "ORG_UNIT", "UNKNOWN"] = "CUSTOMER",
    ) -> None:
        self.assignments = (
            role_assignment(self.admin_id, privileges=privileges, scope_type=scope_type),
        )

    def list_user_assignments(self, **kwargs: Any) -> WorkspaceUserRoleAssignmentInventory:
        self.calls.append(kwargs)
        assert kwargs["user_id"] == self.admin_id
        return WorkspaceUserRoleAssignmentInventory(_subject(self.admin_id), self.assignments)
