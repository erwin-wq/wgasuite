"""DIR-001.4 read-only user security overview endpoint.

Kept apart from the main router so the family stays small and reviewable. Authorization matches
the exact-user profile lookup (customer administrator). Nothing is written to Google: the service
only issues ``users.get`` plus ``tokens.list``, ``asps.list`` and ``verificationCodes.list``.
Backup verification code values are never returned, logged or audited.
"""

from __future__ import annotations

from uuid import UUID

from fastapi import APIRouter, HTTPException, Response, status

from app.api.deps import require_customer_admin_access
from app.api.v1.router import (
    GOOGLE_USER_LOOKUP_HTTP_STATUS,
    CurrentUser,
    DbSession,
    get_organization_or_404,
    no_store,
)
from app.connectors.google_workspace_credentials import DIRECTORY_USER_SECURITY_SCOPE
from app.connectors.google_workspace_errors import GoogleWorkspaceError, GoogleWorkspaceErrorCode
from app.schemas.google_workspace_user_security import (
    GoogleWorkspaceAppPasswordRead,
    GoogleWorkspaceAppPasswordSectionRead,
    GoogleWorkspaceBackupCodeSectionRead,
    GoogleWorkspaceOAuthTokenRead,
    GoogleWorkspaceOAuthTokenSectionRead,
    GoogleWorkspaceTwoStepVerificationRead,
    GoogleWorkspaceUserSecurityRead,
    GoogleWorkspaceUserSecurityRequest,
    GoogleWorkspaceUserSecurityUserRead,
)
from app.services.audit import record_audit_event
from app.services.google_workspace_user_security import GoogleWorkspaceUserSecurity

user_security_router = APIRouter()

USER_SECURITY_ACTION = "google_workspace.user_security.viewed"
USER_SECURITY_OBJECT_TYPE = "google_workspace_user_security"

USER_SECURITY_HTTP_STATUS = {
    **GOOGLE_USER_LOOKUP_HTTP_STATUS,
    GoogleWorkspaceErrorCode.GOOGLE_USER_LOOKUP_MISMATCH: status.HTTP_502_BAD_GATEWAY,
    GoogleWorkspaceErrorCode.TENANT_IDENTITY_UNVERIFIED: status.HTTP_409_CONFLICT,
    GoogleWorkspaceErrorCode.TENANT_LIFECYCLE_BLOCKED: status.HTTP_409_CONFLICT,
    GoogleWorkspaceErrorCode.ORGANIZATION_ACCESS_DENIED: status.HTTP_403_FORBIDDEN,
}


@user_security_router.post(
    "/organizations/{organization_id}/google-workspace/users/security",
    response_model=GoogleWorkspaceUserSecurityRead,
    tags=["google-workspace"],
)
def get_google_workspace_user_security(
    organization_id: UUID,
    payload: GoogleWorkspaceUserSecurityRequest,
    response: Response,
    db: DbSession,
    current_user: CurrentUser,
) -> GoogleWorkspaceUserSecurityRead:
    no_store(response)
    organization = get_organization_or_404(db, organization_id)
    try:
        require_customer_admin_access(current_user, organization.customer_id)
    except HTTPException:
        record_audit_event(
            db=db,
            actor=current_user,
            action=USER_SECURITY_ACTION,
            object_type=USER_SECURITY_OBJECT_TYPE,
            object_id=organization.id,
            customer_id=organization.customer_id,
            outcome="rejected",
            reason="organization_access_denied",
            metadata={"read_only": True},
        )
        raise

    try:
        result = GoogleWorkspaceUserSecurity.from_settings(db).read(
            actor=current_user,
            organization_id=organization.id,
            user_id=payload.user_id,
        )
    except GoogleWorkspaceError as error:
        record_audit_event(
            db=db,
            actor=current_user,
            action=USER_SECURITY_ACTION,
            object_type=USER_SECURITY_OBJECT_TYPE,
            object_id=organization.id,
            customer_id=organization.customer_id,
            outcome="failure",
            reason=error.code.value,
            metadata={
                "read_only": True,
                **({"google_reason": error.google_reason} if error.google_reason else {}),
            },
        )
        raise HTTPException(
            status_code=USER_SECURITY_HTTP_STATUS.get(error.code, status.HTTP_502_BAD_GATEWAY),
            detail={"code": error.code.value, "message": str(error)},
        ) from None

    # Counts and section states only: no client IDs, app names, scopes or backup code values.
    # Keys avoid "token"/"password" fragments, which the audit sanitizer drops.
    record_audit_event(
        db=db,
        actor=current_user,
        action=USER_SECURITY_ACTION,
        object_type=USER_SECURITY_OBJECT_TYPE,
        object_id=organization.id,
        customer_id=organization.customer_id,
        metadata={
            "read_only": True,
            "two_step_verification_status": result.two_step_verification.status,
            "connected_apps_status": result.oauth_tokens.status,
            "connected_apps_reason": result.oauth_tokens.reason,
            "connected_app_count": len(result.oauth_tokens.items),
            "asps_status": result.app_passwords.status,
            "asps_reason": result.app_passwords.reason,
            "asp_count": len(result.app_passwords.items),
            "backup_codes_status": result.backup_codes.status,
            "backup_codes_reason": result.backup_codes.reason,
            "google_request_count": result.google_request_count,
        },
    )
    two_step = result.two_step_verification
    tokens = result.oauth_tokens
    asps = result.app_passwords
    codes = result.backup_codes
    return GoogleWorkspaceUserSecurityRead(
        user=GoogleWorkspaceUserSecurityUserRead(
            id=result.user.id,
            primary_email=result.user.primary_email,
            display_name=result.user.full_name,
        ),
        two_step_verification=GoogleWorkspaceTwoStepVerificationRead(
            status=two_step.status,
            reason=two_step.reason,
            enrolled=two_step.enrolled,
            enforced=two_step.enforced,
        ),
        oauth_tokens=GoogleWorkspaceOAuthTokenSectionRead(
            status=tokens.status,
            reason=tokens.reason,
            items=[
                GoogleWorkspaceOAuthTokenRead(
                    client_id=item.client_id,
                    display_text=item.display_text,
                    anonymous=item.anonymous,
                    native_app=item.native_app,
                    scopes=list(item.scopes),
                )
                for item in tokens.items
            ],
            truncated=tokens.truncated,
        ),
        app_passwords=GoogleWorkspaceAppPasswordSectionRead(
            status=asps.status,
            reason=asps.reason,
            items=[
                GoogleWorkspaceAppPasswordRead(
                    code_id=item.code_id,
                    name=item.name,
                    creation_time=item.creation_time,
                    last_time_used=item.last_time_used,
                )
                for item in asps.items
            ],
            truncated=asps.truncated,
        ),
        backup_codes=GoogleWorkspaceBackupCodeSectionRead(
            status=codes.status,
            reason=codes.reason,
            available_count=codes.available_count,
        ),
        required_scope=DIRECTORY_USER_SECURITY_SCOPE,
        google_request_count=result.google_request_count,
    )
