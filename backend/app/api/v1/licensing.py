"""LIC-001.1 read-only Google Workspace license inventory endpoints.

Kept apart from the main router so the licensing family stays small and reviewable. It reuses the
main router's authorization, audit and HTTP helpers. Both endpoints are read-only: no license is
assigned, changed or removed here (that is LIC-001.2, see docs/LIC-001_LICENSING.md).
"""

from __future__ import annotations

from typing import Any
from uuid import UUID

from fastapi import APIRouter, HTTPException, Response, status
from sqlalchemy.orm import Session

from app.api.deps import require_customer_connector_operation_access
from app.api.v1.router import (
    GOOGLE_USER_LOOKUP_HTTP_STATUS,
    CurrentUser,
    DbSession,
    get_organization_or_404,
    no_store,
)
from app.connectors.google_workspace_errors import GoogleWorkspaceError, GoogleWorkspaceErrorCode
from app.models import Organization, User
from app.schemas.google_workspace_license import (
    GoogleWorkspaceLicenseProductRead,
    GoogleWorkspaceLicenseSkuRead,
    GoogleWorkspaceLicenseSummaryRead,
    GoogleWorkspaceLicenseSummaryRequest,
    GoogleWorkspaceLicenseUserRead,
    GoogleWorkspaceUserLicenseAssignmentRead,
    GoogleWorkspaceUserLicenseInventoryRead,
    GoogleWorkspaceUserLicenseRequest,
)
from app.services.audit import record_audit_event
from app.services.google_workspace_licensing import GoogleWorkspaceLicensing

licensing_router = APIRouter()

LICENSING_HTTP_STATUS = {
    **GOOGLE_USER_LOOKUP_HTTP_STATUS,
    GoogleWorkspaceErrorCode.LICENSING_SCOPE_NOT_GRANTED: status.HTTP_403_FORBIDDEN,
    GoogleWorkspaceErrorCode.LICENSING_API_NOT_ENABLED: status.HTTP_409_CONFLICT,
    GoogleWorkspaceErrorCode.LICENSING_PRODUCT_UNSUPPORTED: status.HTTP_422_UNPROCESSABLE_CONTENT,
    GoogleWorkspaceErrorCode.GOOGLE_USER_LOOKUP_MISMATCH: status.HTTP_502_BAD_GATEWAY,
    GoogleWorkspaceErrorCode.TENANT_IDENTITY_UNVERIFIED: status.HTTP_409_CONFLICT,
    GoogleWorkspaceErrorCode.TENANT_LIFECYCLE_BLOCKED: status.HTTP_409_CONFLICT,
}


def require_license_read(
    *, db: Session, current_user: User, organization: Organization, action: str, object_type: str
) -> None:
    """Same role model as the other Directory inventories: connector-operation access."""

    try:
        require_customer_connector_operation_access(current_user, organization.customer_id)
    except HTTPException:
        record_audit_event(
            db=db,
            actor=current_user,
            action=action,
            object_type=object_type,
            object_id=organization.id,
            customer_id=organization.customer_id,
            outcome="rejected",
            reason="organization_access_denied",
            metadata={"read_only": True},
        )
        raise


def license_read_failure(
    *,
    db: Session,
    current_user: User,
    organization: Organization,
    action: str,
    object_type: str,
    error: GoogleWorkspaceError,
    metadata: dict[str, Any],
) -> HTTPException:
    record_audit_event(
        db=db,
        actor=current_user,
        action=action,
        object_type=object_type,
        object_id=organization.id,
        customer_id=organization.customer_id,
        outcome="failure",
        reason=error.code.value,
        metadata={
            "read_only": True,
            **metadata,
            **({"google_reason": error.google_reason} if error.google_reason else {}),
        },
    )
    return HTTPException(
        status_code=LICENSING_HTTP_STATUS.get(error.code, status.HTTP_502_BAD_GATEWAY),
        detail={"code": error.code.value, "message": str(error)},
    )


@licensing_router.post(
    "/organizations/{organization_id}/google-workspace/licenses/summary",
    response_model=GoogleWorkspaceLicenseSummaryRead,
    tags=["google-workspace"],
)
def summarize_google_workspace_licenses(
    organization_id: UUID,
    payload: GoogleWorkspaceLicenseSummaryRequest,
    response: Response,
    db: DbSession,
    current_user: CurrentUser,
) -> GoogleWorkspaceLicenseSummaryRead:
    no_store(response)
    organization = get_organization_or_404(db, organization_id)
    action = "google_workspace.license_inventory.listed"
    object_type = "google_workspace_license_inventory"
    require_license_read(
        db=db,
        current_user=current_user,
        organization=organization,
        action=action,
        object_type=object_type,
    )
    requested = {"product_filter_count": len(set(payload.product_ids))}
    try:
        result = GoogleWorkspaceLicensing.from_settings(db).summarize(
            actor=current_user,
            organization_id=organization.id,
            product_ids=payload.product_ids,
        )
    except GoogleWorkspaceError as error:
        raise license_read_failure(
            db=db,
            current_user=current_user,
            organization=organization,
            action=action,
            object_type=object_type,
            error=error,
            metadata=requested,
        ) from None

    total = sum(product.assigned_count or 0 for product in result.products)
    available = sum(
        product.availability in {"available", "incomplete"} for product in result.products
    )
    not_available = sum(product.availability == "not_available" for product in result.products)
    record_audit_event(
        db=db,
        actor=current_user,
        action=action,
        object_type=object_type,
        object_id=organization.id,
        customer_id=organization.customer_id,
        metadata={
            "read_only": True,
            **requested,
            "product_count": len(result.products),
            "available_product_count": available,
            "not_available_product_count": not_available,
            "incomplete": result.incomplete,
            "total_assigned_count": total,
            "google_request_count": result.google_request_count,
        },
    )
    return GoogleWorkspaceLicenseSummaryRead(
        products=[
            GoogleWorkspaceLicenseProductRead(
                product_id=product.product_id,
                product_name=product.product_name,
                availability=product.availability,
                unavailable_reason=product.unavailable_reason,
                assigned_count=product.assigned_count,
                skus=[GoogleWorkspaceLicenseSkuRead(**sku.__dict__) for sku in product.skus],
            )
            for product in result.products
        ],
        incomplete=result.incomplete,
        total_assigned_count=total,
        available_product_count=available,
        google_request_count=result.google_request_count,
    )


@licensing_router.post(
    "/organizations/{organization_id}/google-workspace/users/licenses/list",
    response_model=GoogleWorkspaceUserLicenseInventoryRead,
    tags=["google-workspace"],
)
def list_google_workspace_user_licenses(
    organization_id: UUID,
    payload: GoogleWorkspaceUserLicenseRequest,
    response: Response,
    db: DbSession,
    current_user: CurrentUser,
) -> GoogleWorkspaceUserLicenseInventoryRead:
    no_store(response)
    organization = get_organization_or_404(db, organization_id)
    action = "google_workspace.user_licenses.listed"
    object_type = "google_workspace_user_licenses"
    require_license_read(
        db=db,
        current_user=current_user,
        organization=organization,
        action=action,
        object_type=object_type,
    )
    requested = {"product_filter_count": len(set(payload.product_ids))}
    try:
        result = GoogleWorkspaceLicensing.from_settings(db).list_user_licenses(
            actor=current_user,
            organization_id=organization.id,
            user_id=payload.user_id,
            product_ids=payload.product_ids,
        )
    except GoogleWorkspaceError as error:
        raise license_read_failure(
            db=db,
            current_user=current_user,
            organization=organization,
            action=action,
            object_type=object_type,
            error=error,
            metadata=requested,
        ) from None

    record_audit_event(
        db=db,
        actor=current_user,
        action=action,
        object_type=object_type,
        object_id=organization.id,
        customer_id=organization.customer_id,
        metadata={
            "read_only": True,
            **requested,
            "assignment_count": len(result.assignments),
            "unavailable_product_count": len(result.unavailable_product_ids),
            "checked_product_count": result.checked_product_count,
            "incomplete": result.incomplete,
            "google_request_count": result.google_request_count,
        },
    )
    return GoogleWorkspaceUserLicenseInventoryRead(
        user=GoogleWorkspaceLicenseUserRead(
            id=result.user.id,
            primary_email=result.user.primary_email,
            display_name=result.user.full_name,
        ),
        assignments=[
            GoogleWorkspaceUserLicenseAssignmentRead(**assignment.__dict__)
            for assignment in result.assignments
        ],
        unavailable_product_ids=list(result.unavailable_product_ids),
        incomplete=result.incomplete,
        unchecked_sku_count=result.unchecked_sku_count,
        checked_product_count=result.checked_product_count,
        google_request_count=result.google_request_count,
    )
