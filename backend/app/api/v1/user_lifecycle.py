"""GW-006.3 Directory user lifecycle endpoints: deleted inventory, delete and restore.

Kept apart from the main router so each destructive family stays small and reviewable. The
module reuses the main router's authorization, audit and HTTP helpers; it never introduces a
competing authorization or confirmation path.
"""

from __future__ import annotations

from uuid import UUID

from fastapi import APIRouter, HTTPException, Response, status
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.deps import is_platform_admin
from app.api.v1.router import (
    GOOGLE_USER_LOOKUP_HTTP_STATUS,
    CurrentSessionBinding,
    CurrentUser,
    DbSession,
    get_organization_or_404,
    no_store,
    require_user_status_admin,
)
from app.connectors.google_workspace_errors import GoogleWorkspaceError, GoogleWorkspaceErrorCode
from app.models import GoogleWorkspaceUserUpdateConfirmation, Organization, User
from app.schemas.google_workspace_deleted_users import (
    GoogleWorkspaceDeletedUserListRead,
    GoogleWorkspaceDeletedUserListRequest,
    GoogleWorkspaceDeletedUserRead,
)
from app.schemas.google_workspace_user_delete import (
    UserDeletePreviewRead,
    UserDeletePreviewRequest,
    UserDeleteRead,
    UserDeleteReauthenticateRead,
    UserDeleteReauthenticateRequest,
    UserDeleteReconciliationRead,
    UserDeleteReconciliationRequest,
    UserDeleteRequest,
)
from app.schemas.google_workspace_user_mutation_resolution import (
    UserMutationResolutionRead,
    UserMutationResolutionRequest,
)
from app.schemas.google_workspace_user_undelete import (
    UserUndeletePreviewRead,
    UserUndeletePreviewRequest,
    UserUndeleteRead,
    UserUndeleteReauthenticateRead,
    UserUndeleteReauthenticateRequest,
    UserUndeleteReconciliationRead,
    UserUndeleteReconciliationRequest,
    UserUndeleteRequest,
)
from app.services.audit import record_audit_event
from app.services.google_workspace_deleted_users import GoogleWorkspaceDeletedUsers
from app.services.google_workspace_mutation_safety import (
    confirmation_token_digest,
    mutation_audit_metadata,
)
from app.services.google_workspace_user_delete import (
    GoogleWorkspaceUserDeleteService,
    UserDeleteAmbiguousError,
)
from app.services.google_workspace_user_mutation_resolution import (
    GoogleWorkspaceUserMutationResolutionService,
)
from app.services.google_workspace_user_undelete import (
    GoogleWorkspaceUserUndeleteService,
    UserUndeleteAmbiguousError,
)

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


PROTECTED_TARGET_CODES = frozenset(
    {
        GoogleWorkspaceErrorCode.GOOGLE_USER_LOOKUP_MISMATCH,
        GoogleWorkspaceErrorCode.GOOGLE_TENANT_MISMATCH,
        GoogleWorkspaceErrorCode.GOOGLE_USER_ADMIN_PROTECTED,
        GoogleWorkspaceErrorCode.GOOGLE_USER_SELF_PROTECTED,
        GoogleWorkspaceErrorCode.GOOGLE_USER_SERVICE_ACCOUNT_PROTECTED,
        GoogleWorkspaceErrorCode.GOOGLE_USER_ARCHIVED,
        GoogleWorkspaceErrorCode.GOOGLE_USER_DELETED,
        GoogleWorkspaceErrorCode.GOOGLE_USER_GUEST_PROTECTED,
    }
)
DELETE_REJECTION_CODES = PROTECTED_TARGET_CODES | frozenset(
    {
        GoogleWorkspaceErrorCode.GOOGLE_USER_DELETE_INPUT_INVALID,
        GoogleWorkspaceErrorCode.GOOGLE_USER_DELETE_STATE_CHANGED,
        GoogleWorkspaceErrorCode.GOOGLE_USER_DELETE_CONFIRMATION_INVALID,
        GoogleWorkspaceErrorCode.GOOGLE_USER_DELETE_CONFIRMATION_EXPIRED,
        GoogleWorkspaceErrorCode.GOOGLE_USER_DELETE_CONFIRMATION_USED,
        GoogleWorkspaceErrorCode.GOOGLE_USER_DELETE_TYPED_CONFIRMATION_INVALID,
        GoogleWorkspaceErrorCode.GOOGLE_USER_DELETE_RECONCILIATION_NOT_AVAILABLE,
    }
)
UNDELETE_REJECTION_CODES = frozenset(
    {
        GoogleWorkspaceErrorCode.GOOGLE_ORGUNIT_DELETE_PENDING,
        GoogleWorkspaceErrorCode.GOOGLE_USER_LOOKUP_MISMATCH,
        GoogleWorkspaceErrorCode.GOOGLE_TENANT_MISMATCH,
        GoogleWorkspaceErrorCode.GOOGLE_ORGUNIT_GUEST_PROTECTED,
        GoogleWorkspaceErrorCode.GOOGLE_ORGUNIT_LOOKUP_MISMATCH,
        GoogleWorkspaceErrorCode.GOOGLE_USER_UNDELETE_INPUT_INVALID,
        GoogleWorkspaceErrorCode.GOOGLE_USER_UNDELETE_NOT_DELETED,
        GoogleWorkspaceErrorCode.GOOGLE_USER_UNDELETE_TARGET_PROTECTED,
        GoogleWorkspaceErrorCode.GOOGLE_USER_UNDELETE_WINDOW_EXPIRED,
        GoogleWorkspaceErrorCode.GOOGLE_USER_UNDELETE_ADDRESS_CONFLICT,
        GoogleWorkspaceErrorCode.GOOGLE_USER_UNDELETE_STATE_CHANGED,
        GoogleWorkspaceErrorCode.GOOGLE_USER_UNDELETE_CONFIRMATION_INVALID,
        GoogleWorkspaceErrorCode.GOOGLE_USER_UNDELETE_CONFIRMATION_EXPIRED,
        GoogleWorkspaceErrorCode.GOOGLE_USER_UNDELETE_CONFIRMATION_USED,
        GoogleWorkspaceErrorCode.GOOGLE_USER_UNDELETE_TYPED_CONFIRMATION_INVALID,
        GoogleWorkspaceErrorCode.GOOGLE_USER_UNDELETE_RECONCILIATION_NOT_AVAILABLE,
        GoogleWorkspaceErrorCode.GOOGLE_USER_UNDELETE_DELETE_UNRESOLVED,
    }
)
REAUTHENTICATION_CODES = frozenset(
    {
        GoogleWorkspaceErrorCode.GOOGLE_USER_DELETE_REAUTHENTICATION_FAILED,
        GoogleWorkspaceErrorCode.GOOGLE_USER_DELETE_REAUTHENTICATION_REQUIRED,
        GoogleWorkspaceErrorCode.GOOGLE_USER_UNDELETE_REAUTHENTICATION_FAILED,
        GoogleWorkspaceErrorCode.GOOGLE_USER_UNDELETE_REAUTHENTICATION_REQUIRED,
    }
)
PRIVILEGE_CODES = frozenset(
    {
        GoogleWorkspaceErrorCode.GOOGLE_USER_DELETE_PRIVILEGE_REQUIRED,
        GoogleWorkspaceErrorCode.GOOGLE_USER_UNDELETE_SUPER_ADMIN_REQUIRED,
        GoogleWorkspaceErrorCode.GOOGLE_USER_UNDELETE_PLATFORM_ADMIN_REQUIRED,
        GoogleWorkspaceErrorCode.GOOGLE_USER_MUTATION_RESOLUTION_PLATFORM_ADMIN_REQUIRED,
        GoogleWorkspaceErrorCode.ORGANIZATION_ACCESS_DENIED,
    }
)
RESOLUTION_REJECTION_CODES = frozenset(
    {
        GoogleWorkspaceErrorCode.GOOGLE_USER_MUTATION_RESOLUTION_NOT_AVAILABLE,
        GoogleWorkspaceErrorCode.GOOGLE_USER_LOOKUP_MISMATCH,
        GoogleWorkspaceErrorCode.GOOGLE_TENANT_MISMATCH,
    }
)
NOT_FOUND_CODES = frozenset(
    {
        GoogleWorkspaceErrorCode.GOOGLE_USER_NOT_FOUND,
        GoogleWorkspaceErrorCode.GOOGLE_ORGUNIT_NOT_FOUND,
    }
)


def lifecycle_http_error(
    error: GoogleWorkspaceError,
    rejection_codes: frozenset[GoogleWorkspaceErrorCode],
    *,
    extra_detail: dict[str, object] | None = None,
) -> HTTPException:
    detail: dict[str, object] = {"code": error.code.value, "message": str(error)}
    if extra_detail:
        detail.update(extra_detail)
    if error.code in REAUTHENTICATION_CODES:
        code = status.HTTP_401_UNAUTHORIZED
    elif error.code in PRIVILEGE_CODES:
        code = status.HTTP_403_FORBIDDEN
    elif error.code in rejection_codes:
        code = status.HTTP_409_CONFLICT
    elif error.code in NOT_FOUND_CODES:
        code = status.HTTP_404_NOT_FOUND
    else:
        code = GOOGLE_USER_LOOKUP_HTTP_STATUS.get(error.code, status.HTTP_502_BAD_GATEWAY)
    return HTTPException(status_code=code, detail=detail)


def _reconciliation_outcome(status_value: str) -> str:
    if status_value == "unknown":
        return "unknown"
    if status_value in {"observed_not_deleted", "observed_not_restored"}:
        return "failure"
    return "success"


def _delete_audit_base(reason: str) -> dict[str, object]:
    return {"lifecycle_operation": "user_delete", "reason_category": reason}


@user_lifecycle_router.post(
    "/organizations/{organization_id}/google-workspace/users/delete/reauthenticate",
    response_model=UserDeleteReauthenticateRead,
    tags=["google-workspace"],
)
def reauthenticate_google_workspace_user_delete(
    organization_id: UUID,
    payload: UserDeleteReauthenticateRequest,
    response: Response,
    db: DbSession,
    current_user: CurrentUser,
    session_binding: CurrentSessionBinding,
) -> UserDeleteReauthenticateRead:
    no_store(response)
    organization = get_organization_or_404(db, organization_id)
    action = "google_workspace.user_delete.reauthenticated"
    require_user_status_admin(
        db=db, current_user=current_user, organization=organization, action=action
    )
    try:
        result = GoogleWorkspaceUserDeleteService.from_settings(db).reauthenticate(
            actor=current_user,
            organization_id=organization.id,
            target_google_id=payload.target_google_id,
            password=payload.password.get_secret_value(),
            session_binding=session_binding,
        )
    except GoogleWorkspaceError as error:
        record_audit_event(
            db=db,
            actor=current_user,
            action=action,
            object_type="google_workspace_user",
            object_id=payload.target_google_id,
            customer_id=organization.customer_id,
            outcome="rejected",
            reason=error.code.value,
            metadata=mutation_audit_metadata({"lifecycle_operation": "user_delete"}),
        )
        raise lifecycle_http_error(error, DELETE_REJECTION_CODES) from None
    record_audit_event(
        db=db,
        actor=current_user,
        action=action,
        object_type="google_workspace_user",
        object_id=payload.target_google_id,
        customer_id=organization.customer_id,
        metadata=mutation_audit_metadata(
            {"lifecycle_operation": "user_delete", "recent_reauthentication": True}
        ),
    )
    return UserDeleteReauthenticateRead(**result.__dict__)


@user_lifecycle_router.post(
    "/organizations/{organization_id}/google-workspace/users/delete/preview",
    response_model=UserDeletePreviewRead,
    tags=["google-workspace"],
)
def preview_google_workspace_user_delete(
    organization_id: UUID,
    payload: UserDeletePreviewRequest,
    response: Response,
    db: DbSession,
    current_user: CurrentUser,
    session_binding: CurrentSessionBinding,
) -> UserDeletePreviewRead:
    no_store(response)
    organization = get_organization_or_404(db, organization_id)
    action = "google_workspace.user_delete.previewed"
    require_user_status_admin(
        db=db, current_user=current_user, organization=organization, action=action
    )
    try:
        result = GoogleWorkspaceUserDeleteService.from_settings(db).preview(
            actor=current_user,
            organization_id=organization.id,
            session_binding=session_binding,
            **payload.model_dump(),
        )
    except GoogleWorkspaceError as error:
        record_audit_event(
            db=db,
            actor=current_user,
            action=action,
            object_type="google_workspace_user",
            object_id=payload.target_google_id,
            customer_id=organization.customer_id,
            outcome="rejected" if error.code in DELETE_REJECTION_CODES else "failure",
            reason=error.code.value,
            metadata=mutation_audit_metadata(_delete_audit_base(payload.reason)),
        )
        raise lifecycle_http_error(error, DELETE_REJECTION_CODES) from None
    record_audit_event(
        db=db,
        actor=current_user,
        action=action,
        object_type="google_workspace_user",
        object_id=result.target_google_id,
        customer_id=organization.customer_id,
        metadata=mutation_audit_metadata(
            {
                **_delete_audit_base(result.reason),
                "data_impact_acknowledged": True,
                "recent_reauthentication": True,
            }
        ),
    )
    return UserDeletePreviewRead(**result.__dict__)


@user_lifecycle_router.post(
    "/organizations/{organization_id}/google-workspace/users/delete",
    response_model=UserDeleteRead,
    tags=["google-workspace"],
)
def delete_google_workspace_user(
    organization_id: UUID,
    payload: UserDeleteRequest,
    response: Response,
    db: DbSession,
    current_user: CurrentUser,
    session_binding: CurrentSessionBinding,
) -> UserDeleteRead:
    no_store(response)
    organization = get_organization_or_404(db, organization_id)
    action = "google_workspace.user.deleted"
    require_user_status_admin(
        db=db, current_user=current_user, organization=organization, action=action
    )
    try:
        result = GoogleWorkspaceUserDeleteService.from_settings(db).execute(
            actor=current_user,
            organization_id=organization.id,
            session_binding=session_binding,
            **payload.model_dump(),
        )
    except GoogleWorkspaceError as error:
        confirmation = _confirmation_for_token(db, organization.id, payload.confirmation_token)
        ambiguous = isinstance(error, UserDeleteAmbiguousError)
        detail = (
            {"correlation_id": error.correlation_id, "reconciliation_available": True}
            if isinstance(error, UserDeleteAmbiguousError)
            else None
        )
        record_audit_event(
            db=db,
            actor=current_user,
            action=action,
            object_type="google_workspace_user",
            object_id=confirmation.target_google_id if confirmation else organization.id,
            customer_id=organization.customer_id,
            outcome="unknown" if ambiguous else "failure",
            reason=error.code.value,
            metadata=mutation_audit_metadata(
                {
                    **_delete_audit_base(payload.reason),
                    "confirmation_consumed": bool(
                        confirmation is not None and confirmation.consumed_at is not None
                    ),
                    **(detail or {}),
                }
            ),
        )
        raise lifecycle_http_error(
            error, DELETE_REJECTION_CODES, extra_detail=detail
        ) from None
    record_audit_event(
        db=db,
        actor=current_user,
        action=action,
        object_type="google_workspace_user",
        object_id=result.target_google_id,
        customer_id=organization.customer_id,
        metadata=mutation_audit_metadata(
            {
                **_delete_audit_base(payload.reason),
                "outcome": result.outcome,
                "confirmation_consumed": True,
            }
        ),
    )
    return UserDeleteRead(**result.__dict__)


@user_lifecycle_router.post(
    "/organizations/{organization_id}/google-workspace/users/delete/reconcile",
    response_model=UserDeleteReconciliationRead,
    tags=["google-workspace"],
)
def reconcile_google_workspace_user_delete(
    organization_id: UUID,
    payload: UserDeleteReconciliationRequest,
    response: Response,
    db: DbSession,
    current_user: CurrentUser,
) -> UserDeleteReconciliationRead:
    no_store(response)
    organization = get_organization_or_404(db, organization_id)
    action = "google_workspace.user_delete.reconciled"
    require_user_status_admin(
        db=db, current_user=current_user, organization=organization, action=action
    )
    try:
        result = GoogleWorkspaceUserDeleteService.from_settings(db).reconcile(
            actor=current_user, organization_id=organization.id, **payload.model_dump()
        )
    except GoogleWorkspaceError as error:
        raise lifecycle_http_error(error, DELETE_REJECTION_CODES) from None
    record_audit_event(
        db=db,
        actor=current_user,
        action=action,
        object_type="google_workspace_user",
        object_id=result.target_google_id,
        customer_id=organization.customer_id,
        outcome=_reconciliation_outcome(result.status),
        reason=result.status,
        metadata=mutation_audit_metadata(
            {
                "lifecycle_operation": "user_delete",
                "correlation_id": result.correlation_id,
                "reconciliation_attempts": result.attempts,
                "observed_state": result.observed_state,
                "final_state": result.status,
            }
        ),
    )
    return UserDeleteReconciliationRead(**result.__dict__)


def _undelete_audit_base(reason: str) -> dict[str, object]:
    return {"lifecycle_operation": "user_undelete", "reason_category": reason}


def require_platform_admin_for_tenant(
    *,
    db: Session,
    current_user: User,
    organization: Organization,
    action: str,
    code: GoogleWorkspaceErrorCode,
) -> None:
    """Tenant access (customer-admin rule) *and* the highest WGASuite role."""

    require_user_status_admin(
        db=db, current_user=current_user, organization=organization, action=action
    )
    if is_platform_admin(current_user):
        return
    record_audit_event(
        db=db,
        actor=current_user,
        action=action,
        object_type="google_workspace_user",
        object_id=organization.id,
        customer_id=organization.customer_id,
        outcome="rejected",
        reason=code.value,
    )
    raise HTTPException(
        status_code=status.HTTP_403_FORBIDDEN,
        detail={"code": code.value, "message": str(GoogleWorkspaceError(code))},
    )


def require_restore_admin(
    *, db: Session, current_user: User, organization: Organization, action: str
) -> None:
    """Restore needs tenant access *and* the highest WGASuite role (owner decision 2026-12-19).

    Applied to every restore endpoint, including the read-only reconcile: reconciliation is only
    available on a confirmation the same actor created, so the stricter role costs nothing and
    keeps one consistent authorization rule for the whole restore family.
    """

    require_platform_admin_for_tenant(
        db=db,
        current_user=current_user,
        organization=organization,
        action=action,
        code=GoogleWorkspaceErrorCode.GOOGLE_USER_UNDELETE_PLATFORM_ADMIN_REQUIRED,
    )


@user_lifecycle_router.post(
    "/organizations/{organization_id}/google-workspace/users/undelete/reauthenticate",
    response_model=UserUndeleteReauthenticateRead,
    tags=["google-workspace"],
)
def reauthenticate_google_workspace_user_undelete(
    organization_id: UUID,
    payload: UserUndeleteReauthenticateRequest,
    response: Response,
    db: DbSession,
    current_user: CurrentUser,
    session_binding: CurrentSessionBinding,
) -> UserUndeleteReauthenticateRead:
    no_store(response)
    organization = get_organization_or_404(db, organization_id)
    action = "google_workspace.user_undelete.reauthenticated"
    require_restore_admin(
        db=db, current_user=current_user, organization=organization, action=action
    )
    try:
        result = GoogleWorkspaceUserUndeleteService.from_settings(db).reauthenticate(
            actor=current_user,
            organization_id=organization.id,
            target_google_id=payload.target_google_id,
            primary_email=payload.primary_email,
            password=payload.password.get_secret_value(),
            session_binding=session_binding,
        )
    except GoogleWorkspaceError as error:
        record_audit_event(
            db=db,
            actor=current_user,
            action=action,
            object_type="google_workspace_user",
            object_id=payload.target_google_id,
            customer_id=organization.customer_id,
            outcome="rejected",
            reason=error.code.value,
            metadata=mutation_audit_metadata({"lifecycle_operation": "user_undelete"}),
        )
        raise lifecycle_http_error(error, UNDELETE_REJECTION_CODES) from None
    record_audit_event(
        db=db,
        actor=current_user,
        action=action,
        object_type="google_workspace_user",
        object_id=payload.target_google_id,
        customer_id=organization.customer_id,
        metadata=mutation_audit_metadata(
            {"lifecycle_operation": "user_undelete", "recent_reauthentication": True}
        ),
    )
    return UserUndeleteReauthenticateRead(**result.__dict__)


@user_lifecycle_router.post(
    "/organizations/{organization_id}/google-workspace/users/undelete/preview",
    response_model=UserUndeletePreviewRead,
    tags=["google-workspace"],
)
def preview_google_workspace_user_undelete(
    organization_id: UUID,
    payload: UserUndeletePreviewRequest,
    response: Response,
    db: DbSession,
    current_user: CurrentUser,
    session_binding: CurrentSessionBinding,
) -> UserUndeletePreviewRead:
    no_store(response)
    organization = get_organization_or_404(db, organization_id)
    action = "google_workspace.user_undelete.previewed"
    require_restore_admin(
        db=db, current_user=current_user, organization=organization, action=action
    )
    try:
        result = GoogleWorkspaceUserUndeleteService.from_settings(db).preview(
            actor=current_user,
            organization_id=organization.id,
            session_binding=session_binding,
            **payload.model_dump(),
        )
    except GoogleWorkspaceError as error:
        record_audit_event(
            db=db,
            actor=current_user,
            action=action,
            object_type="google_workspace_user",
            object_id=payload.target_google_id,
            customer_id=organization.customer_id,
            outcome="rejected" if error.code in UNDELETE_REJECTION_CODES else "failure",
            reason=error.code.value,
            metadata=mutation_audit_metadata(_undelete_audit_base(payload.reason)),
        )
        raise lifecycle_http_error(error, UNDELETE_REJECTION_CODES) from None
    record_audit_event(
        db=db,
        actor=current_user,
        action=action,
        object_type="google_workspace_user",
        object_id=result.target_google_id,
        customer_id=organization.customer_id,
        metadata=mutation_audit_metadata(
            {
                **_undelete_audit_base(result.reason),
                "former_administrator": result.former_administrator,
                "org_unit_id": result.org_unit_id,
                "restore_limits_acknowledged": True,
                "recent_reauthentication": True,
                "replaced_completed_delete": result.replaced_completed_delete,
            }
        ),
    )
    return UserUndeletePreviewRead(**result.__dict__)


@user_lifecycle_router.post(
    "/organizations/{organization_id}/google-workspace/users/undelete",
    response_model=UserUndeleteRead,
    tags=["google-workspace"],
)
def undelete_google_workspace_user(
    organization_id: UUID,
    payload: UserUndeleteRequest,
    response: Response,
    db: DbSession,
    current_user: CurrentUser,
    session_binding: CurrentSessionBinding,
) -> UserUndeleteRead:
    no_store(response)
    organization = get_organization_or_404(db, organization_id)
    action = "google_workspace.user.undeleted"
    require_restore_admin(
        db=db, current_user=current_user, organization=organization, action=action
    )
    try:
        result = GoogleWorkspaceUserUndeleteService.from_settings(db).execute(
            actor=current_user,
            organization_id=organization.id,
            session_binding=session_binding,
            **payload.model_dump(),
        )
    except GoogleWorkspaceError as error:
        confirmation = _confirmation_for_token(db, organization.id, payload.confirmation_token)
        ambiguous = isinstance(error, UserUndeleteAmbiguousError)
        detail = (
            {"correlation_id": error.correlation_id, "reconciliation_available": True}
            if isinstance(error, UserUndeleteAmbiguousError)
            else None
        )
        record_audit_event(
            db=db,
            actor=current_user,
            action=action,
            object_type="google_workspace_user",
            object_id=confirmation.target_google_id if confirmation else organization.id,
            customer_id=organization.customer_id,
            outcome="unknown" if ambiguous else "failure",
            reason=error.code.value,
            metadata=mutation_audit_metadata(
                {
                    **_undelete_audit_base(payload.reason),
                    "org_unit_id": payload.org_unit_id,
                    "confirmation_consumed": bool(
                        confirmation is not None and confirmation.consumed_at is not None
                    ),
                    **(detail or {}),
                }
            ),
        )
        raise lifecycle_http_error(
            error, UNDELETE_REJECTION_CODES, extra_detail=detail
        ) from None
    record_audit_event(
        db=db,
        actor=current_user,
        action=action,
        object_type="google_workspace_user",
        object_id=result.target_google_id,
        customer_id=organization.customer_id,
        metadata=mutation_audit_metadata(
            {
                **_undelete_audit_base(payload.reason),
                "former_administrator": result.former_administrator,
                "org_unit_id": payload.org_unit_id,
                "outcome": result.outcome,
                "confirmation_consumed": True,
            }
        ),
    )
    return UserUndeleteRead(**result.__dict__)


@user_lifecycle_router.post(
    "/organizations/{organization_id}/google-workspace/users/undelete/reconcile",
    response_model=UserUndeleteReconciliationRead,
    tags=["google-workspace"],
)
def reconcile_google_workspace_user_undelete(
    organization_id: UUID,
    payload: UserUndeleteReconciliationRequest,
    response: Response,
    db: DbSession,
    current_user: CurrentUser,
) -> UserUndeleteReconciliationRead:
    no_store(response)
    organization = get_organization_or_404(db, organization_id)
    action = "google_workspace.user_undelete.reconciled"
    require_restore_admin(
        db=db, current_user=current_user, organization=organization, action=action
    )
    try:
        result = GoogleWorkspaceUserUndeleteService.from_settings(db).reconcile(
            actor=current_user, organization_id=organization.id, **payload.model_dump()
        )
    except GoogleWorkspaceError as error:
        raise lifecycle_http_error(error, UNDELETE_REJECTION_CODES) from None
    record_audit_event(
        db=db,
        actor=current_user,
        action=action,
        object_type="google_workspace_user",
        object_id=result.target_google_id,
        customer_id=organization.customer_id,
        outcome=_reconciliation_outcome(result.status),
        reason=result.status,
        metadata=mutation_audit_metadata(
            {
                "lifecycle_operation": "user_undelete",
                "correlation_id": result.correlation_id,
                "reconciliation_attempts": result.attempts,
                "observed_state": result.observed_state,
                "final_state": result.status,
            }
        ),
    )
    return UserUndeleteReconciliationRead(**result.__dict__)


@user_lifecycle_router.post(
    "/organizations/{organization_id}/google-workspace/users/unresolved-changes/resolve",
    response_model=UserMutationResolutionRead,
    tags=["google-workspace"],
)
def resolve_google_workspace_user_unresolved_change(
    organization_id: UUID,
    payload: UserMutationResolutionRequest,
    response: Response,
    db: DbSession,
    current_user: CurrentUser,
) -> UserMutationResolutionRead:
    """Platform-admin escape for an unknown/stale delete, restore or password confirmation."""

    no_store(response)
    organization = get_organization_or_404(db, organization_id)
    action = "google_workspace.user_change.resolved"
    require_platform_admin_for_tenant(
        db=db,
        current_user=current_user,
        organization=organization,
        action=action,
        code=GoogleWorkspaceErrorCode.GOOGLE_USER_MUTATION_RESOLUTION_PLATFORM_ADMIN_REQUIRED,
    )
    try:
        result = GoogleWorkspaceUserMutationResolutionService.from_settings(db).resolve(
            actor=current_user,
            organization_id=organization.id,
            correlation_id=payload.correlation_id,
            typed_acknowledgement=payload.typed_acknowledgement,
        )
    except GoogleWorkspaceError as error:
        record_audit_event(
            db=db,
            actor=current_user,
            action=action,
            object_type="google_workspace_user_change",
            object_id=payload.correlation_id,
            customer_id=organization.customer_id,
            outcome="rejected" if error.code in RESOLUTION_REJECTION_CODES else "failure",
            reason=error.code.value,
            metadata=mutation_audit_metadata({"correlation_id": str(payload.correlation_id)}),
        )
        raise lifecycle_http_error(error, RESOLUTION_REJECTION_CODES) from None
    record_audit_event(
        db=db,
        actor=current_user,
        action=action,
        object_type="google_workspace_user",
        object_id=result.target_google_id,
        customer_id=organization.customer_id,
        reason=result.final_status,
        metadata=mutation_audit_metadata(
            {
                "lifecycle_operation": result.operation,
                "correlation_id": result.correlation_id,
                "previous_state": result.previous_status,
                "observed_state": result.observed_state,
                "final_state": result.final_status,
                "resolution": result.resolution,
                "resolved_by_original_actor": result.resolved_by_original_actor,
            }
        ),
    )
    return UserMutationResolutionRead(**result.__dict__)


def _confirmation_for_token(
    db: Session, organization_id: UUID, token: str
) -> GoogleWorkspaceUserUpdateConfirmation | None:
    return db.scalar(
        select(GoogleWorkspaceUserUpdateConfirmation).where(
            GoogleWorkspaceUserUpdateConfirmation.organization_id == organization_id,
            GoogleWorkspaceUserUpdateConfirmation.token_digest
            == confirmation_token_digest(token),
        )
    )
