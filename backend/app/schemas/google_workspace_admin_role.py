from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field


class GoogleWorkspaceAdminResourceReferenceRequest(BaseModel):
    id: str = Field(min_length=1, max_length=30, pattern=r"^[0-9]+$")


class GoogleWorkspaceUserAdminRoleRequest(BaseModel):
    user_id: str = Field(min_length=1, max_length=30, pattern=r"^[0-9]+$")


class GoogleWorkspaceRolePrivilegeRead(BaseModel):
    service_id: str
    privilege_name: str


class GoogleWorkspaceAdminRoleRead(BaseModel):
    role_id: str
    name: str
    description: str | None
    is_system_role: bool
    is_super_admin_role: bool
    privileges: list[GoogleWorkspaceRolePrivilegeRead]


class GoogleWorkspaceRoleAssignmentRead(BaseModel):
    assignment_id: str
    role_id: str
    assigned_to: str
    assignee_type: Literal["USER", "GROUP", "SERVICE_ACCOUNT", "UNKNOWN"]
    scope_type: Literal["CUSTOMER", "ORG_UNIT", "UNKNOWN"]
    org_unit_id: str | None
    condition: str | None
    expires_at: datetime | None = None
    expired: bool = False
    org_unit_path: str | None = None
    org_unit_resolution: Literal["not_applicable", "resolved", "unknown", "unavailable"] = (
        "not_applicable"
    )


class GoogleWorkspaceAdminRoleInventoryRead(BaseModel):
    roles: list[GoogleWorkspaceAdminRoleRead]
    assignments: list[GoogleWorkspaceRoleAssignmentRead]
    role_count: int
    assignment_count: int
    direct_assignments_only: bool = True
    effective_permissions_included: bool = False
    read_only: bool = True


class GoogleWorkspaceAdminRoleDetailRead(BaseModel):
    role: GoogleWorkspaceAdminRoleRead
    read_only: bool = True


class GoogleWorkspaceRoleAssignmentDetailRead(BaseModel):
    assignment: GoogleWorkspaceRoleAssignmentRead
    direct_assignment: bool = True
    effective_permissions_included: bool = False
    read_only: bool = True


class GoogleWorkspaceAdminPrincipalRead(BaseModel):
    outcome: Literal[
        "verified",
        "unsupported",
        "unresolved",
        "ambiguous",
        "lookup_unavailable",
    ]
    identity_type: Literal["USER", "GROUP", "SERVICE_ACCOUNT", "UNKNOWN"]
    principal_id: str
    primary_email: str | None = None
    display_name: str | None = None
    account_status: Literal["ACTIVE", "SUSPENDED", "ARCHIVED", "DELETED"] | None = None
    reason: str | None = None


class GoogleWorkspaceRoleAssignmentPrincipalRead(BaseModel):
    assignment: GoogleWorkspaceRoleAssignmentRead
    principal: GoogleWorkspaceAdminPrincipalRead
    direct_assignment: bool = True
    effective_permissions_included: bool = False
    read_only: bool = True


class GoogleWorkspaceAdminAssignmentUserRead(BaseModel):
    id: str
    primary_email: str
    display_name: str | None = None
    account_status: Literal["ACTIVE", "SUSPENDED", "ARCHIVED", "DELETED"]


class GoogleWorkspaceUserRoleAssignmentRead(BaseModel):
    assignment: GoogleWorkspaceRoleAssignmentRead
    role: GoogleWorkspaceAdminRoleRead | None = None
    provenance: Literal["DIRECT", "GROUP_DERIVED", "UNKNOWN"]
    principal: GoogleWorkspaceAdminPrincipalRead


class GoogleWorkspaceUserRoleAssignmentInventoryRead(BaseModel):
    user: GoogleWorkspaceAdminAssignmentUserRead
    assignments: list[GoogleWorkspaceUserRoleAssignmentRead]
    assignment_count: int
    direct_count: int
    group_derived_count: int
    unknown_count: int
    google_reported_indirect_included: bool = True
    effective_permissions_included: bool = False
    read_only: bool = True


class GoogleWorkspacePrivilegeRead(BaseModel):
    service_id: str
    service_name: str | None = None
    privilege_name: str
    is_ou_scopable: bool
    parent_privilege_name: str | None = None
    depth: int


class GoogleWorkspacePrivilegeCatalogRead(BaseModel):
    privileges: list[GoogleWorkspacePrivilegeRead]
    privilege_count: int
    service_count: int
    read_only: bool = True
