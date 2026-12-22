"""DIR-001.5 guarded user-security write endpoints (revoke one connected app, delete one ASP).

Kept apart from the main router and from the DIR-001.4 read endpoint so the family stays small
and reviewable. Authorization is the customer-administrator rule shared with the sibling user
password and status writes (``require_user_status_admin``); a rejected actor is audited and
never reaches the service. Administrator targets additionally need the platform administrator
role, enforced in the service. Every endpoint opts into ``Cache-Control: no-store``.

Audit metadata carries only the user ID, the operation, the item identifier (an OAuth client ID
or an app-password code ID, neither of which is a credential) and states. Key names avoid the
"token"/"password" fragments the audit sanitizer drops, and no token or password material is
ever recorded.
"""

from __future__ import annotations

import hashlib
from typing import Any
from uuid import UUID

from fastapi import APIRouter, HTTPException, Response, status
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.v1.router import (
    USER_STATUS_HTTP_STATUS,
    CurrentSessionBinding,
    CurrentUser,
    DbSession,
    get_organization_or_404,
    no_store,
    require_user_status_admin,
)
from app.connectors.google_workspace_errors import GoogleWorkspaceError, GoogleWorkspaceErrorCode
from app.models import GoogleWorkspaceUserSecurityConfirmation
from app.schemas.google_workspace_user_security_writes import (
    UserSecurityWriteExecuteRequest,
    UserSecurityWritePreviewRead,
    UserSecurityWritePreviewRequest,
    UserSecurityWriteRead,
    UserSecurityWriteReauthenticateRead,
    UserSecurityWriteReauthenticateRequest,
    UserSecurityWriteReconciliationRead,
    UserSecurityWriteReconciliationRequest,
    UserSecurityWriteResolveUnknownRequest,
)
from app.services.audit import record_audit_event
from app.services.google_workspace_mutation_safety import (
    confirmation_token_digest,
    mutation_audit_metadata,
)
from app.services.google_workspace_user_security_writes import (
    GoogleWorkspaceUserSecurityWriteService,
    SecurityWriteAmbiguousError,
)

user_security_writes_router = APIRouter()

PREFIX = "/organizations/{organization_id}/google-workspace/users/security"
OBJECT_TYPE = "google_workspace_user"
ACTION_PREFIX = "google_workspace.user_security"

REAUTHENTICATION_CODES = frozenset(
    {
        GoogleWorkspaceErrorCode.USER_SECURITY_WRITE_REAUTHENTICATION_FAILED,
        GoogleWorkspaceErrorCode.USER_SECURITY_WRITE_REAUTHENTICATION_REQUIRED,
    }
)
REJECTION_CODES = frozenset(
    {
        GoogleWorkspaceErrorCode.USER_SECURITY_WRITE_INPUT_INVALID,
        GoogleWorkspaceErrorCode.USER_SECURITY_WRITE_ITEM_NOT_FOUND,
        GoogleWorkspaceErrorCode.USER_SECURITY_WRITE_TARGET_PROTECTED,
        GoogleWorkspaceErrorCode.USER_SECURITY_WRITE_PRIVILEGE_REQUIRED,
        GoogleWorkspaceErrorCode.USER_SECURITY_WRITE_UNRESOLVED,
        GoogleWorkspaceErrorCode.USER_SECURITY_WRITE_IN_PROGRESS,
        GoogleWorkspaceErrorCode.USER_SECURITY_WRITE_STATE_CHANGED,
        GoogleWorkspaceErrorCode.USER_SECURITY_WRITE_CONFIRMATION_INVALID,
        GoogleWorkspaceErrorCode.USER_SECURITY_WRITE_CONFIRMATION_EXPIRED,
        GoogleWorkspaceErrorCode.USER_SECURITY_WRITE_CONFIRMATION_USED,
        GoogleWorkspaceErrorCode.USER_SECURITY_WRITE_TYPED_CONFIRMATION_INVALID,
        GoogleWorkspaceErrorCode.USER_SECURITY_WRITE_RECONCILIATION_NOT_AVAILABLE,
        GoogleWorkspaceErrorCode.GOOGLE_RESOURCE_ID_INVALID,
        GoogleWorkspaceErrorCode.GOOGLE_USER_ADMIN_PROTECTED,
        GoogleWorkspaceErrorCode.GOOGLE_USER_SELF_PROTECTED,
        GoogleWorkspaceErrorCode.GOOGLE_USER_SERVICE_ACCOUNT_PROTECTED,
        GoogleWorkspaceErrorCode.GOOGLE_USER_GUEST_PROTECTED,
        GoogleWorkspaceErrorCode.GOOGLE_USER_ARCHIVED,
        GoogleWorkspaceErrorCode.GOOGLE_USER_DELETED,
    }
)
USER_SECURITY_WRITE_HTTP_STATUS = {
    **USER_STATUS_HTTP_STATUS,
    GoogleWorkspaceErrorCode.ORGANIZATION_ACCESS_DENIED: status.HTTP_403_FORBIDDEN,
    GoogleWorkspaceErrorCode.RECOVERY_LOCKDOWN: status.HTTP_409_CONFLICT,
    GoogleWorkspaceErrorCode.CUSTOMER_INACTIVE: status.HTTP_409_CONFLICT,
    GoogleWorkspaceErrorCode.TENANT_IDENTITY_UNVERIFIED: status.HTTP_409_CONFLICT,
    GoogleWorkspaceErrorCode.TENANT_LIFECYCLE_BLOCKED: status.HTTP_409_CONFLICT,
    GoogleWorkspaceErrorCode.GOOGLE_USER_LOOKUP_MISMATCH: status.HTTP_502_BAD_GATEWAY,
    GoogleWorkspaceErrorCode.USER_SECURITY_WRITE_INPUT_INVALID: (
        status.HTTP_422_UNPROCESSABLE_CONTENT
    ),
    GoogleWorkspaceErrorCode.USER_SECURITY_WRITE_ITEM_NOT_FOUND: status.HTTP_404_NOT_FOUND,
    GoogleWorkspaceErrorCode.USER_SECURITY_WRITE_TARGET_PROTECTED: status.HTTP_403_FORBIDDEN,
    GoogleWorkspaceErrorCode.USER_SECURITY_WRITE_PRIVILEGE_REQUIRED: status.HTTP_403_FORBIDDEN,
    GoogleWorkspaceErrorCode.USER_SECURITY_WRITE_REJECTED: status.HTTP_409_CONFLICT,
    GoogleWorkspaceErrorCode.USER_SECURITY_WRITE_UNRESOLVED: status.HTTP_409_CONFLICT,
    GoogleWorkspaceErrorCode.USER_SECURITY_WRITE_IN_PROGRESS: status.HTTP_409_CONFLICT,
    GoogleWorkspaceErrorCode.USER_SECURITY_WRITE_STATE_CHANGED: status.HTTP_409_CONFLICT,
    GoogleWorkspaceErrorCode.USER_SECURITY_WRITE_CONFIRMATION_INVALID: (
        status.HTTP_400_BAD_REQUEST
    ),
    GoogleWorkspaceErrorCode.USER_SECURITY_WRITE_CONFIRMATION_EXPIRED: status.HTTP_409_CONFLICT,
    GoogleWorkspaceErrorCode.USER_SECURITY_WRITE_CONFIRMATION_USED: status.HTTP_409_CONFLICT,
    GoogleWorkspaceErrorCode.USER_SECURITY_WRITE_TYPED_CONFIRMATION_INVALID: (
        status.HTTP_422_UNPROCESSABLE_CONTENT
    ),
    GoogleWorkspaceErrorCode.USER_SECURITY_WRITE_RECONCILIATION_NOT_AVAILABLE: (
        status.HTTP_409_CONFLICT
    ),
}


def user_security_write_http_error(
    error: GoogleWorkspaceError, *, extra_detail: dict[str, object] | None = None
) -> HTTPException:
    detail: dict[str, object] = {"code": error.code.value, "message": str(error)}
    if extra_detail:
        detail.update(extra_detail)
    code = (
        status.HTTP_401_UNAUTHORIZED
        if error.code in REAUTHENTICATION_CODES
        else USER_SECURITY_WRITE_HTTP_STATUS.get(error.code, status.HTTP_502_BAD_GATEWAY)
    )
    return HTTPException(status_code=code, detail=detail)


def _outcome_for(error: GoogleWorkspaceError) -> str:
    return "rejected" if error.code in REJECTION_CODES | REAUTHENTICATION_CODES else "failure"


def _google_reason(error: GoogleWorkspaceError) -> dict[str, object]:
    return {"google_reason": error.google_reason} if error.google_reason else {}


def _item_reference(raw_item_key: str) -> str:
    """Truncated SHA-256 of the presented item key; correlates retries without storing it."""

    return hashlib.sha256(raw_item_key.strip().encode()).hexdigest()[:16]


@user_security_writes_router.post(
    f"{PREFIX}/reauthenticate",
    response_model=UserSecurityWriteReauthenticateRead,
    tags=["google-workspace"],
)
def reauthenticate_google_workspace_user_security_write(
    organization_id: UUID,
    payload: UserSecurityWriteReauthenticateRequest,
    response: Response,
    db: DbSession,
    current_user: CurrentUser,
    session_binding: CurrentSessionBinding,
) -> UserSecurityWriteReauthenticateRead:
    no_store(response)
    organization = get_organization_or_404(db, organization_id)
    action = f"{ACTION_PREFIX}.write_reauthenticated"
    require_user_status_admin(
        db=db, current_user=current_user, organization=organization, action=action
    )
    metadata = {"security_operation": payload.operation}
    try:
        result = GoogleWorkspaceUserSecurityWriteService.from_settings(db).reauthenticate(
            actor=current_user,
            organization_id=organization.id,
            user_id=payload.user_id,
            operation=payload.operation,
            password=payload.password.get_secret_value(),
            session_binding=session_binding,
        )
    except GoogleWorkspaceError as error:
        record_audit_event(
            db=db,
            actor=current_user,
            action=action,
            object_type=OBJECT_TYPE,
            object_id=payload.user_id,
            customer_id=organization.customer_id,
            outcome="rejected",
            reason=error.code.value,
            metadata=mutation_audit_metadata(metadata),
        )
        raise user_security_write_http_error(error) from None
    record_audit_event(
        db=db,
        actor=current_user,
        action=action,
        object_type=OBJECT_TYPE,
        object_id=payload.user_id,
        customer_id=organization.customer_id,
        metadata=mutation_audit_metadata({**metadata, "recent_reauthentication": True}),
    )
    return UserSecurityWriteReauthenticateRead(**result.__dict__)


@user_security_writes_router.post(
    f"{PREFIX}/preview", response_model=UserSecurityWritePreviewRead, tags=["google-workspace"]
)
def preview_google_workspace_user_security_write(
    organization_id: UUID,
    payload: UserSecurityWritePreviewRequest,
    response: Response,
    db: DbSession,
    current_user: CurrentUser,
    session_binding: CurrentSessionBinding,
) -> UserSecurityWritePreviewRead:
    no_store(response)
    organization = get_organization_or_404(db, organization_id)
    action = f"{ACTION_PREFIX}.write_previewed"
    require_user_status_admin(
        db=db, current_user=current_user, organization=organization, action=action
    )
    # Never audit the raw input: an admin may paste a secret by mistake. Only a short, one-way
    # reference is kept on failure; the success audit below records the key Google listed.
    metadata = {
        "security_operation": payload.operation,
        "item_ref": _item_reference(payload.item_key),
    }
    try:
        result = GoogleWorkspaceUserSecurityWriteService.from_settings(db).preview(
            actor=current_user,
            organization_id=organization.id,
            user_id=payload.user_id,
            operation=payload.operation,
            item_key=payload.item_key,
            reauthentication_token=payload.reauthentication_token,
            session_binding=session_binding,
        )
    except GoogleWorkspaceError as error:
        record_audit_event(
            db=db,
            actor=current_user,
            action=action,
            object_type=OBJECT_TYPE,
            object_id=payload.user_id,
            customer_id=organization.customer_id,
            outcome=_outcome_for(error),
            reason=error.code.value,
            metadata=mutation_audit_metadata({**metadata, **_google_reason(error)}),
        )
        raise user_security_write_http_error(error) from None
    record_audit_event(
        db=db,
        actor=current_user,
        action=action,
        object_type=OBJECT_TYPE,
        object_id=result.user_id,
        customer_id=organization.customer_id,
        metadata=mutation_audit_metadata(
            {
                "security_operation": result.operation,
                "item_id": result.item_key,
                "recent_reauthentication": True,
            }
        ),
    )
    return UserSecurityWritePreviewRead(
        **{
            **result.__dict__,
            "scopes": list(result.scopes),
            "impact_warnings": list(result.impact_warnings),
        }
    )


@user_security_writes_router.post(
    f"{PREFIX}/execute", response_model=UserSecurityWriteRead, tags=["google-workspace"]
)
def execute_google_workspace_user_security_write(
    organization_id: UUID,
    payload: UserSecurityWriteExecuteRequest,
    response: Response,
    db: DbSession,
    current_user: CurrentUser,
    session_binding: CurrentSessionBinding,
) -> UserSecurityWriteRead:
    no_store(response)
    organization = get_organization_or_404(db, organization_id)
    action = f"{ACTION_PREFIX}.write_executed"
    require_user_status_admin(
        db=db, current_user=current_user, organization=organization, action=action
    )
    try:
        result = GoogleWorkspaceUserSecurityWriteService.from_settings(db).execute(
            actor=current_user,
            organization_id=organization.id,
            confirmation_token=payload.confirmation_token,
            typed_confirmation=payload.typed_confirmation,
            session_binding=session_binding,
        )
    except GoogleWorkspaceError as error:
        confirmation = _confirmation_for_token(db, organization.id, payload.confirmation_token)
        ambiguous = isinstance(error, SecurityWriteAmbiguousError)
        detail = (
            {"correlation_id": error.correlation_id, "reconciliation_available": True}
            if isinstance(error, SecurityWriteAmbiguousError)
            else None
        )
        record_audit_event(
            db=db,
            actor=current_user,
            action=action,
            object_type=OBJECT_TYPE,
            object_id=confirmation.target_google_id if confirmation else organization.id,
            customer_id=organization.customer_id,
            outcome="unknown" if ambiguous else _outcome_for(error),
            reason=error.code.value,
            metadata=mutation_audit_metadata(
                {
                    **(
                        {
                            "security_operation": confirmation.operation,
                            "item_id": confirmation.item_key,
                        }
                        if confirmation is not None
                        else {}
                    ),
                    "confirmation_consumed": bool(
                        confirmation is not None and confirmation.consumed_at is not None
                    ),
                    **_google_reason(error),
                    **(detail or {}),
                }
            ),
        )
        raise user_security_write_http_error(error, extra_detail=detail) from None
    record_audit_event(
        db=db,
        actor=current_user,
        action=action,
        object_type=OBJECT_TYPE,
        object_id=result.user_id,
        customer_id=organization.customer_id,
        metadata=mutation_audit_metadata(
            {
                "security_operation": result.operation,
                "item_id": result.item_key,
                "outcome": result.outcome,
                "confirmation_consumed": True,
            }
        ),
    )
    return UserSecurityWriteRead(**result.__dict__)


@user_security_writes_router.post(
    f"{PREFIX}/reconcile",
    response_model=UserSecurityWriteReconciliationRead,
    tags=["google-workspace"],
)
def reconcile_google_workspace_user_security_write(
    organization_id: UUID,
    payload: UserSecurityWriteReconciliationRequest,
    response: Response,
    db: DbSession,
    current_user: CurrentUser,
) -> UserSecurityWriteReconciliationRead:
    no_store(response)
    organization = get_organization_or_404(db, organization_id)
    action = f"{ACTION_PREFIX}.write_reconciled"
    require_user_status_admin(
        db=db, current_user=current_user, organization=organization, action=action
    )
    try:
        result = GoogleWorkspaceUserSecurityWriteService.from_settings(db).reconcile(
            actor=current_user,
            organization_id=organization.id,
            confirmation_token=payload.confirmation_token,
        )
    except GoogleWorkspaceError as error:
        record_audit_event(
            db=db,
            actor=current_user,
            action=action,
            object_type=OBJECT_TYPE,
            object_id=organization.id,
            customer_id=organization.customer_id,
            outcome=_outcome_for(error),
            reason=error.code.value,
        )
        raise user_security_write_http_error(error) from None
    _record_reconciliation(db, current_user, organization, action, result)
    return UserSecurityWriteReconciliationRead(**result.__dict__)


@user_security_writes_router.post(
    f"{PREFIX}/resolve-unknown",
    response_model=UserSecurityWriteReconciliationRead,
    tags=["google-workspace"],
)
def resolve_google_workspace_user_security_write_unknown(
    organization_id: UUID,
    payload: UserSecurityWriteResolveUnknownRequest,
    response: Response,
    db: DbSession,
    current_user: CurrentUser,
) -> UserSecurityWriteReconciliationRead:
    """Customer-admin escape for an unknown/stale user-security write, by correlation ID."""

    no_store(response)
    organization = get_organization_or_404(db, organization_id)
    action = f"{ACTION_PREFIX}.write_resolved"
    require_user_status_admin(
        db=db, current_user=current_user, organization=organization, action=action
    )
    try:
        result = GoogleWorkspaceUserSecurityWriteService.from_settings(db).resolve_unknown(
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
            object_type=OBJECT_TYPE,
            object_id=payload.correlation_id,
            customer_id=organization.customer_id,
            outcome=_outcome_for(error),
            reason=error.code.value,
            metadata=mutation_audit_metadata({"correlation_id": str(payload.correlation_id)}),
        )
        raise user_security_write_http_error(error) from None
    _record_reconciliation(db, current_user, organization, action, result)
    return UserSecurityWriteReconciliationRead(**result.__dict__)


def _record_reconciliation(
    db: Session, current_user: Any, organization: Any, action: str, result: Any
) -> None:
    outcome = {"unknown": "unknown", "observed_present": "failure"}.get(result.status, "success")
    record_audit_event(
        db=db,
        actor=current_user,
        action=action,
        object_type=OBJECT_TYPE,
        object_id=result.user_id,
        customer_id=organization.customer_id,
        outcome=outcome,
        reason=result.status,
        metadata=mutation_audit_metadata(
            {
                "security_operation": result.operation,
                "item_id": result.item_key,
                "correlation_id": result.correlation_id,
                "reconciliation_attempts": result.attempts,
                "previous_state": result.previous_status,
                "final_state": result.status,
                "resolved_by_original_actor": result.resolved_by_original_actor,
            }
        ),
    )


def _confirmation_for_token(
    db: Session, organization_id: UUID, token: str
) -> GoogleWorkspaceUserSecurityConfirmation | None:
    return db.scalar(
        select(GoogleWorkspaceUserSecurityConfirmation).where(
            GoogleWorkspaceUserSecurityConfirmation.organization_id == organization_id,
            GoogleWorkspaceUserSecurityConfirmation.token_digest
            == confirmation_token_digest(token),
        )
    )
