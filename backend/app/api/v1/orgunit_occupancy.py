"""DIR-003.6 OU occupancy and admin-coverage impact endpoint (read-only).

Kept apart from the main router so the family stays small and reviewable. Authorization, audit
and HTTP error mapping reuse the main router's OU read helpers; there is no competing path.
"""

from __future__ import annotations

from uuid import UUID

from fastapi import APIRouter, Response

from app.api.v1.router import (
    CurrentUser,
    DbSession,
    get_organization_or_404,
    no_store,
    organizational_unit_http_error,
    require_orgunit_read,
)
from app.connectors.google_workspace_errors import GoogleWorkspaceError
from app.schemas.google_workspace_orgunit import (
    OrganizationalUnitAdminCoverageRead,
    OrganizationalUnitOccupancyRead,
    OrganizationalUnitOccupancyUsersRead,
    OrganizationalUnitReferenceRequest,
    OrganizationalUnitScopedAssignmentRead,
)
from app.services.audit import record_audit_event
from app.services.google_workspace_orgunit_occupancy import GoogleWorkspaceOrgUnitOccupancy

orgunit_occupancy_router = APIRouter()

OCCUPANCY_ACTION = "google_workspace.orgunit.occupancy_viewed"
OCCUPANCY_OBJECT_TYPE = "google_workspace_organizational_unit"


@orgunit_occupancy_router.post(
    "/organizations/{organization_id}/google-workspace/orgunits/occupancy",
    response_model=OrganizationalUnitOccupancyRead,
    tags=["google-workspace"],
)
def get_google_workspace_organizational_unit_occupancy(
    organization_id: UUID,
    payload: OrganizationalUnitReferenceRequest,
    response: Response,
    db: DbSession,
    current_user: CurrentUser,
) -> OrganizationalUnitOccupancyRead:
    no_store(response)
    organization = get_organization_or_404(db, organization_id)
    require_orgunit_read(
        db=db,
        current_user=current_user,
        organization=organization,
        action=OCCUPANCY_ACTION,
    )
    try:
        result = GoogleWorkspaceOrgUnitOccupancy.from_settings(db).read_occupancy(
            actor=current_user,
            organization_id=organization.id,
            org_unit_id=payload.org_unit_id,
        )
    except GoogleWorkspaceError as error:
        record_audit_event(
            db=db,
            actor=current_user,
            action=OCCUPANCY_ACTION,
            object_type=OCCUPANCY_OBJECT_TYPE,
            object_id=organization.id,
            customer_id=organization.customer_id,
            outcome="failure",
            reason=error.code.value,
            metadata={
                "read_only": True,
                **({"google_reason": error.google_reason} if error.google_reason else {}),
            },
        )
        raise organizational_unit_http_error(error) from None

    coverage = result.admin_coverage
    record_audit_event(
        db=db,
        actor=current_user,
        action=OCCUPANCY_ACTION,
        object_type=OCCUPANCY_OBJECT_TYPE,
        object_id=result.org_unit_id,
        customer_id=organization.customer_id,
        metadata={
            "read_only": True,
            "user_count_status": result.users.status,
            "direct_user_count": result.users.direct_user_count,
            "subtree_user_count": result.users.subtree_user_count,
            "excluded_user_count": result.users.excluded_user_count,
            "user_pages_read": result.users.pages_read,
            "child_org_unit_count": result.child_org_unit_count,
            "descendant_org_unit_count": result.descendant_org_unit_count,
            "admin_coverage_status": coverage.status,
            "ou_scoped_assignment_count": len(coverage.assignments),
            "customer_scope_assignment_count": coverage.customer_scope_assignment_count,
            "descendant_scope_assignment_count": coverage.descendant_scope_assignment_count,
            **(
                {"admin_coverage_unavailable_reason": coverage.unavailable_reason}
                if coverage.unavailable_reason
                else {}
            ),
        },
    )
    return OrganizationalUnitOccupancyRead(
        org_unit_id=result.org_unit_id,
        name=result.name,
        path=result.path,
        child_org_unit_count=result.child_org_unit_count,
        descendant_org_unit_count=result.descendant_org_unit_count,
        users=OrganizationalUnitOccupancyUsersRead(**result.users.__dict__),
        admin_coverage=OrganizationalUnitAdminCoverageRead(
            status=coverage.status,
            unavailable_reason=coverage.unavailable_reason,
            assignments=[
                OrganizationalUnitScopedAssignmentRead(**item.__dict__)
                for item in coverage.assignments
            ],
            customer_scope_assignment_count=coverage.customer_scope_assignment_count,
            descendant_scope_assignment_count=coverage.descendant_scope_assignment_count,
        ),
    )
