"""GW-006.3 Directory user lifecycle endpoints: deleted inventory, delete and restore.

Kept apart from the main router so each destructive family stays small and reviewable. The
module reuses the main router's authorization, audit and HTTP helpers; it never introduces a
competing authorization or confirmation path.
"""

from __future__ import annotations

from uuid import UUID

from fastapi import APIRouter, HTTPException, Response, status

from app.api.v1.router import (
    GOOGLE_USER_LOOKUP_HTTP_STATUS,
    CurrentUser,
    DbSession,
    get_organization_or_404,
    no_store,
    require_user_status_admin,
)
from app.connectors.google_workspace_errors import GoogleWorkspaceError
from app.schemas.google_workspace_deleted_users import (
    GoogleWorkspaceDeletedUserListRead,
    GoogleWorkspaceDeletedUserListRequest,
    GoogleWorkspaceDeletedUserRead,
)
from app.services.audit import record_audit_event
from app.services.google_workspace_deleted_users import GoogleWorkspaceDeletedUsers

user_lifecycle_router = APIRouter()


@user_lifecycle_router.post(
    "/organizations/{organization_id}/google-workspace/users/deleted/list",
    response_model=GoogleWorkspaceDeletedUserListRead,
    tags=["google-workspace"],
)
def list_google_workspace_deleted_users(
    organization_id: UUID,
    payload: GoogleWorkspaceDeletedUserListRequest,
    response: Response,
    db: DbSession,
    current_user: CurrentUser,
) -> GoogleWorkspaceDeletedUserListRead:
    no_store(response)
    organization = get_organization_or_404(db, organization_id)
    action = "google_workspace.deleted_users.listed"
    require_user_status_admin(
        db=db, current_user=current_user, organization=organization, action=action
    )
    try:
        result = GoogleWorkspaceDeletedUsers.from_settings(db).list_deleted_users(
            actor=current_user,
            organization_id=organization.id,
            page_size=payload.page_size,
            page_token=payload.page_token,
        )
    except GoogleWorkspaceError as error:
        record_audit_event(
            db=db,
            actor=current_user,
            action=action,
            object_type="organization",
            object_id=organization.id,
            customer_id=organization.customer_id,
            outcome="failure",
            reason=error.code.value,
            metadata={"page_requested": bool(payload.page_token)},
        )
        raise HTTPException(
            status_code=GOOGLE_USER_LOOKUP_HTTP_STATUS.get(
                error.code, status.HTTP_502_BAD_GATEWAY
            ),
            detail={"code": error.code.value, "message": str(error)},
        ) from None
    record_audit_event(
        db=db,
        actor=current_user,
        action=action,
        object_type="organization",
        object_id=organization.id,
        customer_id=organization.customer_id,
        metadata={
            "result_count": len(result.users),
            "has_next_page": bool(result.next_page_token),
            "page_requested": bool(payload.page_token),
            "page_size": payload.page_size,
        },
    )
    return GoogleWorkspaceDeletedUserListRead(
        users=[GoogleWorkspaceDeletedUserRead(**user.__dict__) for user in result.users],
        next_page_token=result.next_page_token,
        restore_window_notice=result.restore_window_notice,
    )
