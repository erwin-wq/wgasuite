"""Customer-admin resolution of a stuck user change (status, OU move, profile, rename, alias).

One read-only observation by correlation ID; see
``app/services/google_workspace_user_change_resolution.py`` for what it may conclude. Delete,
restore and password rows keep their platform-administrator endpoint in ``user_lifecycle.py``.
"""

from __future__ import annotations

from uuid import UUID

from fastapi import APIRouter, HTTPException, Response, status

from app.api.v1.router import (
    USER_STATUS_HTTP_STATUS,
    CurrentUser,
    DbSession,
    get_organization_or_404,
    no_store,
    require_user_status_admin,
)
from app.connectors.google_workspace_errors import GoogleWorkspaceError, GoogleWorkspaceErrorCode
from app.schemas.google_workspace_user_change_resolution import (
    UserChangeResolutionRead,
    UserChangeResolveUnknownRequest,
)
from app.services.audit import record_audit_event
from app.services.google_workspace_mutation_safety import mutation_audit_metadata
from app.services.google_workspace_user_change_resolution import (
    GoogleWorkspaceUserChangeResolutionService,
)

user_change_resolution_router = APIRouter()

ACTION = "google_workspace.user_change.unknown_resolved"
OBJECT_TYPE = "google_workspace_user"
REJECTION_HTTP_STATUS = {
    GoogleWorkspaceErrorCode.USER_CHANGE_RESOLUTION_NOT_AVAILABLE: status.HTTP_409_CONFLICT,
    GoogleWorkspaceErrorCode.USER_CHANGE_RESOLUTION_IN_PROGRESS: status.HTTP_409_CONFLICT,
    GoogleWorkspaceErrorCode.USER_CHANGE_RESOLUTION_TOO_EARLY: status.HTTP_409_CONFLICT,
    GoogleWorkspaceErrorCode.USER_CHANGE_RESOLUTION_CONNECTION_CHANGED: status.HTTP_409_CONFLICT,
    GoogleWorkspaceErrorCode.USER_CHANGE_RESOLUTION_PRIVILEGE_REQUIRED: status.HTTP_403_FORBIDDEN,
    GoogleWorkspaceErrorCode.GOOGLE_TENANT_MISMATCH: status.HTTP_409_CONFLICT,
    GoogleWorkspaceErrorCode.ORGANIZATION_ACCESS_DENIED: status.HTTP_403_FORBIDDEN,
    GoogleWorkspaceErrorCode.RECOVERY_LOCKDOWN: status.HTTP_409_CONFLICT,
    GoogleWorkspaceErrorCode.CUSTOMER_INACTIVE: status.HTTP_409_CONFLICT,
    GoogleWorkspaceErrorCode.TENANT_IDENTITY_UNVERIFIED: status.HTTP_409_CONFLICT,
    GoogleWorkspaceErrorCode.TENANT_LIFECYCLE_BLOCKED: status.HTTP_409_CONFLICT,
}
# Only an observed requested state is a success; where the evidence says nothing about whether the
# change was ever applied, the audited outcome stays "unknown" although the row is closed.
RESOLUTION_AUDIT_OUTCOME = {
    "observed_unattributed": "success",
    "observed_not_applied": "failure",
    "observed_not_visible": "unknown",
    "acknowledged_not_comparable": "unknown",
}
HTTP_STATUS = {**USER_STATUS_HTTP_STATUS, **REJECTION_HTTP_STATUS}


@user_change_resolution_router.post(
    "/organizations/{organization_id}/google-workspace/users/changes/resolve-unknown",
    response_model=UserChangeResolutionRead,
    tags=["google-workspace"],
)
def resolve_google_workspace_user_change_unknown(
    organization_id: UUID,
    payload: UserChangeResolveUnknownRequest,
    response: Response,
    db: DbSession,
    current_user: CurrentUser,
) -> UserChangeResolutionRead:
    no_store(response)
    organization = get_organization_or_404(db, organization_id)
    require_user_status_admin(
        db=db, current_user=current_user, organization=organization, action=ACTION
    )
    try:
        result = GoogleWorkspaceUserChangeResolutionService.from_settings(db).resolve_unknown(
            actor=current_user,
            organization_id=organization.id,
            correlation_id=payload.correlation_id,
            typed_acknowledgement=payload.typed_acknowledgement,
        )
    except GoogleWorkspaceError as error:
        record_audit_event(
            db=db,
            actor=current_user,
            action=ACTION,
            object_type=OBJECT_TYPE,
            object_id=payload.correlation_id,
            customer_id=organization.customer_id,
            outcome="rejected" if error.code in REJECTION_HTTP_STATUS else "failure",
            reason=error.code.value,
            metadata=mutation_audit_metadata({"correlation_id": str(payload.correlation_id)}),
        )
        raise HTTPException(
            status_code=HTTP_STATUS.get(error.code, status.HTTP_502_BAD_GATEWAY),
            detail={"code": error.code.value, "message": str(error)},
        ) from None
    record_audit_event(
        db=db,
        actor=current_user,
        action=ACTION,
        object_type=OBJECT_TYPE,
        object_id=result.target_google_id,
        customer_id=organization.customer_id,
        outcome=RESOLUTION_AUDIT_OUTCOME[result.status],
        reason=result.status,
        metadata=mutation_audit_metadata(
            {
                "operation": result.operation,
                "correlation_id": result.correlation_id,
                "previous_state": result.previous_status,
                "observed_state": result.observed_state,
                "final_state": result.status,
                "resolved_by_original_actor": result.resolved_by_original_actor,
            }
        ),
    )
    return UserChangeResolutionRead(**result.__dict__)
