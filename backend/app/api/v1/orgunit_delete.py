"""DIR-003.7 guarded single Organizational Unit delete endpoints.

Kept apart from the main router so the family stays small and reviewable. Authorization is the
customer-administrator rule shared with the other OU writes (``require_orgunit_admin``); a
rejected actor is audited and never reaches the service. Every endpoint, including the read-only
emptiness check, opts into ``Cache-Control: no-store``. Audit metadata carries only the OU ID and
path, per-check statuses and counts, and states; never tokens or passwords.
"""

from __future__ import annotations

from typing import Any
from uuid import UUID

from fastapi import APIRouter, HTTPException, Response, status
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.v1.router import (
    ORGANIZATIONAL_UNIT_HTTP_STATUS,
    CurrentSessionBinding,
    CurrentUser,
    DbSession,
    get_organization_or_404,
    no_store,
    require_orgunit_admin,
)
from app.connectors.google_workspace_errors import GoogleWorkspaceError, GoogleWorkspaceErrorCode
from app.models import GoogleWorkspaceOrgUnitDeleteConfirmation
from app.schemas.google_workspace_orgunit_delete import (
    OrgUnitDeleteCheckRead,
    OrgUnitDeleteCheckRequest,
    OrgUnitDeleteEmptinessCheckRead,
    OrgUnitDeleteExecuteRequest,
    OrgUnitDeletePreviewRead,
    OrgUnitDeletePreviewRequest,
    OrgUnitDeleteRead,
    OrgUnitDeleteReauthenticateRead,
    OrgUnitDeleteReauthenticateRequest,
    OrgUnitDeleteReconciliationRead,
    OrgUnitDeleteReconciliationRequest,
    OrgUnitDeleteResolveUnknownRequest,
)
from app.services.audit import record_audit_event
from app.services.google_workspace_mutation_safety import (
    confirmation_token_digest,
    mutation_audit_metadata,
)
from app.services.google_workspace_orgunit_delete import (
    EmptinessCheck,
    GoogleWorkspaceOrgUnitDeleteService,
    OrgUnitDeleteAmbiguousError,
    OrgUnitDeleteBlockedError,
)

orgunit_delete_router = APIRouter()

PREFIX = "/organizations/{organization_id}/google-workspace/orgunits/delete"
OBJECT_TYPE = "google_workspace_organizational_unit"

REAUTHENTICATION_CODES = frozenset(
    {
        GoogleWorkspaceErrorCode.GOOGLE_ORGUNIT_DELETE_REAUTHENTICATION_FAILED,
        GoogleWorkspaceErrorCode.GOOGLE_ORGUNIT_DELETE_REAUTHENTICATION_REQUIRED,
    }
)
REJECTION_CODES = frozenset(
    {
        GoogleWorkspaceErrorCode.GOOGLE_ORGUNIT_DELETE_TARGET_PROTECTED,
        GoogleWorkspaceErrorCode.GOOGLE_ORGUNIT_DELETE_NOT_EMPTY,
        GoogleWorkspaceErrorCode.GOOGLE_ORGUNIT_DELETE_EMPTINESS_UNPROVEN,
        GoogleWorkspaceErrorCode.GOOGLE_ORGUNIT_DELETE_PRIVILEGE_REQUIRED,
        GoogleWorkspaceErrorCode.GOOGLE_ORGUNIT_DELETE_IN_PROGRESS,
        GoogleWorkspaceErrorCode.GOOGLE_ORGUNIT_DELETE_UNRESOLVED,
        GoogleWorkspaceErrorCode.GOOGLE_ORGUNIT_DELETE_STATE_CHANGED,
        GoogleWorkspaceErrorCode.GOOGLE_ORGUNIT_DELETE_CONFIRMATION_INVALID,
        GoogleWorkspaceErrorCode.GOOGLE_ORGUNIT_DELETE_CONFIRMATION_EXPIRED,
        GoogleWorkspaceErrorCode.GOOGLE_ORGUNIT_DELETE_CONFIRMATION_USED,
        GoogleWorkspaceErrorCode.GOOGLE_ORGUNIT_DELETE_TYPED_CONFIRMATION_INVALID,
        GoogleWorkspaceErrorCode.GOOGLE_ORGUNIT_DELETE_RECONCILIATION_NOT_AVAILABLE,
        GoogleWorkspaceErrorCode.GOOGLE_RESOURCE_ID_INVALID,
    }
)
ORGUNIT_DELETE_HTTP_STATUS = {
    **ORGANIZATIONAL_UNIT_HTTP_STATUS,
    GoogleWorkspaceErrorCode.ORGANIZATION_ACCESS_DENIED: status.HTTP_403_FORBIDDEN,
    GoogleWorkspaceErrorCode.RECOVERY_LOCKDOWN: status.HTTP_409_CONFLICT,
    GoogleWorkspaceErrorCode.CUSTOMER_INACTIVE: status.HTTP_409_CONFLICT,
    GoogleWorkspaceErrorCode.TENANT_IDENTITY_UNVERIFIED: status.HTTP_409_CONFLICT,
    GoogleWorkspaceErrorCode.TENANT_LIFECYCLE_BLOCKED: status.HTTP_409_CONFLICT,
    GoogleWorkspaceErrorCode.GOOGLE_ORGUNIT_DELETE_TARGET_PROTECTED: status.HTTP_409_CONFLICT,
    GoogleWorkspaceErrorCode.GOOGLE_ORGUNIT_DELETE_NOT_EMPTY: status.HTTP_409_CONFLICT,
    GoogleWorkspaceErrorCode.GOOGLE_ORGUNIT_DELETE_EMPTINESS_UNPROVEN: status.HTTP_409_CONFLICT,
    GoogleWorkspaceErrorCode.GOOGLE_ORGUNIT_DELETE_PRIVILEGE_REQUIRED: status.HTTP_403_FORBIDDEN,
    GoogleWorkspaceErrorCode.GOOGLE_ORGUNIT_DELETE_REJECTED: status.HTTP_409_CONFLICT,
    GoogleWorkspaceErrorCode.GOOGLE_ORGUNIT_DELETE_IN_PROGRESS: status.HTTP_409_CONFLICT,
    GoogleWorkspaceErrorCode.GOOGLE_ORGUNIT_DELETE_UNRESOLVED: status.HTTP_409_CONFLICT,
    GoogleWorkspaceErrorCode.GOOGLE_ORGUNIT_DELETE_STATE_CHANGED: status.HTTP_409_CONFLICT,
    GoogleWorkspaceErrorCode.GOOGLE_ORGUNIT_DELETE_CONFIRMATION_INVALID: (
        status.HTTP_400_BAD_REQUEST
    ),
    GoogleWorkspaceErrorCode.GOOGLE_ORGUNIT_DELETE_CONFIRMATION_EXPIRED: status.HTTP_409_CONFLICT,
    GoogleWorkspaceErrorCode.GOOGLE_ORGUNIT_DELETE_CONFIRMATION_USED: status.HTTP_409_CONFLICT,
    GoogleWorkspaceErrorCode.GOOGLE_ORGUNIT_DELETE_TYPED_CONFIRMATION_INVALID: (
        status.HTTP_422_UNPROCESSABLE_CONTENT
    ),
    GoogleWorkspaceErrorCode.GOOGLE_ORGUNIT_DELETE_RECONCILIATION_NOT_AVAILABLE: (
        status.HTTP_409_CONFLICT
    ),
}


def orgunit_delete_http_error(
    error: GoogleWorkspaceError, *, extra_detail: dict[str, object] | None = None
) -> HTTPException:
    detail: dict[str, object] = {"code": error.code.value, "message": str(error)}
    if isinstance(error, OrgUnitDeleteBlockedError):
        detail["checks"] = [_check_read(check).model_dump() for check in error.check.checks]
    if extra_detail:
        detail.update(extra_detail)
    code = (
        status.HTTP_401_UNAUTHORIZED
        if error.code in REAUTHENTICATION_CODES
        else ORGUNIT_DELETE_HTTP_STATUS.get(error.code, status.HTTP_502_BAD_GATEWAY)
    )
    return HTTPException(status_code=code, detail=detail)


def _check_read(check: EmptinessCheck) -> OrgUnitDeleteEmptinessCheckRead:
    return OrgUnitDeleteEmptinessCheckRead(**check.__dict__)


def _checks_metadata(checks: tuple[EmptinessCheck, ...]) -> dict[str, object]:
    metadata: dict[str, object] = {}
    for check in checks:
        metadata[f"{check.key}_status"] = check.status
        metadata[f"{check.key}_count"] = check.count
        if check.unverifiable_reason:
            metadata[f"{check.key}_unverifiable_reason"] = check.unverifiable_reason
    return metadata


def _outcome_for(error: GoogleWorkspaceError) -> str:
    return "rejected" if error.code in REJECTION_CODES | REAUTHENTICATION_CODES else "failure"


def _failure_metadata(error: GoogleWorkspaceError) -> dict[str, object]:
    metadata: dict[str, object] = {}
    if error.google_reason:
        metadata["google_reason"] = error.google_reason
    if isinstance(error, OrgUnitDeleteBlockedError):
        metadata.update(_checks_metadata(error.check.checks))
    return metadata


@orgunit_delete_router.post(
    f"{PREFIX}/check", response_model=OrgUnitDeleteCheckRead, tags=["google-workspace"]
)
def check_google_workspace_organizational_unit_delete(
    organization_id: UUID,
    payload: OrgUnitDeleteCheckRequest,
    response: Response,
    db: DbSession,
    current_user: CurrentUser,
) -> OrgUnitDeleteCheckRead:
    """Read-only emptiness evidence for one OU. Issues no confirmation and writes nothing."""

    no_store(response)
    organization = get_organization_or_404(db, organization_id)
    action = "google_workspace.orgunit.delete_checked"
    require_orgunit_admin(
        db=db, current_user=current_user, organization=organization, action=action
    )
    try:
        result = GoogleWorkspaceOrgUnitDeleteService.from_settings(db).check(
            actor=current_user, organization_id=organization.id, org_unit_id=payload.org_unit_id
        )
    except GoogleWorkspaceError as error:
        record_audit_event(
            db=db,
            actor=current_user,
            action=action,
            object_type=OBJECT_TYPE,
            object_id=payload.org_unit_id,
            customer_id=organization.customer_id,
            outcome=_outcome_for(error),
            reason=error.code.value,
            metadata=mutation_audit_metadata({"read_only": True, **_failure_metadata(error)}),
        )
        raise orgunit_delete_http_error(error) from None
    record_audit_event(
        db=db,
        actor=current_user,
        action=action,
        object_type=OBJECT_TYPE,
        object_id=result.org_unit_id,
        customer_id=organization.customer_id,
        metadata=mutation_audit_metadata(
            {
                "read_only": True,
                "path": result.path,
                "deletable": result.deletable,
                **_checks_metadata(result.checks),
            }
        ),
    )
    return OrgUnitDeleteCheckRead(
        **{**result.__dict__, "checks": [_check_read(check) for check in result.checks]}
    )


@orgunit_delete_router.post(
    f"{PREFIX}/reauthenticate",
    response_model=OrgUnitDeleteReauthenticateRead,
    tags=["google-workspace"],
)
def reauthenticate_google_workspace_organizational_unit_delete(
    organization_id: UUID,
    payload: OrgUnitDeleteReauthenticateRequest,
    response: Response,
    db: DbSession,
    current_user: CurrentUser,
    session_binding: CurrentSessionBinding,
) -> OrgUnitDeleteReauthenticateRead:
    no_store(response)
    organization = get_organization_or_404(db, organization_id)
    action = "google_workspace.orgunit.delete_reauthenticated"
    require_orgunit_admin(
        db=db, current_user=current_user, organization=organization, action=action
    )
    try:
        result = GoogleWorkspaceOrgUnitDeleteService.from_settings(db).reauthenticate(
            actor=current_user,
            organization_id=organization.id,
            org_unit_id=payload.org_unit_id,
            password=payload.password.get_secret_value(),
            session_binding=session_binding,
        )
    except GoogleWorkspaceError as error:
        record_audit_event(
            db=db,
            actor=current_user,
            action=action,
            object_type=OBJECT_TYPE,
            object_id=payload.org_unit_id,
            customer_id=organization.customer_id,
            outcome="rejected",
            reason=error.code.value,
        )
        raise orgunit_delete_http_error(error) from None
    record_audit_event(
        db=db,
        actor=current_user,
        action=action,
        object_type=OBJECT_TYPE,
        object_id=payload.org_unit_id,
        customer_id=organization.customer_id,
        metadata=mutation_audit_metadata({"recent_reauthentication": True}),
    )
    return OrgUnitDeleteReauthenticateRead(**result.__dict__)


@orgunit_delete_router.post(
    f"{PREFIX}/preview", response_model=OrgUnitDeletePreviewRead, tags=["google-workspace"]
)
def preview_google_workspace_organizational_unit_delete(
    organization_id: UUID,
    payload: OrgUnitDeletePreviewRequest,
    response: Response,
    db: DbSession,
    current_user: CurrentUser,
    session_binding: CurrentSessionBinding,
) -> OrgUnitDeletePreviewRead:
    no_store(response)
    organization = get_organization_or_404(db, organization_id)
    action = "google_workspace.orgunit.delete_previewed"
    require_orgunit_admin(
        db=db, current_user=current_user, organization=organization, action=action
    )
    try:
        result = GoogleWorkspaceOrgUnitDeleteService.from_settings(db).preview(
            actor=current_user,
            organization_id=organization.id,
            org_unit_id=payload.org_unit_id,
            reauthentication_token=payload.reauthentication_token,
            session_binding=session_binding,
        )
    except GoogleWorkspaceError as error:
        record_audit_event(
            db=db,
            actor=current_user,
            action=action,
            object_type=OBJECT_TYPE,
            object_id=payload.org_unit_id,
            customer_id=organization.customer_id,
            outcome=_outcome_for(error),
            reason=error.code.value,
            metadata=mutation_audit_metadata(_failure_metadata(error) or None),
        )
        raise orgunit_delete_http_error(error) from None
    record_audit_event(
        db=db,
        actor=current_user,
        action=action,
        object_type=OBJECT_TYPE,
        object_id=result.org_unit_id,
        customer_id=organization.customer_id,
        metadata=mutation_audit_metadata(
            {
                "path": result.path,
                "recent_reauthentication": True,
                **_checks_metadata(result.checks),
            }
        ),
    )
    return OrgUnitDeletePreviewRead(
        **{**result.__dict__, "checks": [_check_read(check) for check in result.checks]}
    )


@orgunit_delete_router.post(
    f"{PREFIX}/execute", response_model=OrgUnitDeleteRead, tags=["google-workspace"]
)
def execute_google_workspace_organizational_unit_delete(
    organization_id: UUID,
    payload: OrgUnitDeleteExecuteRequest,
    response: Response,
    db: DbSession,
    current_user: CurrentUser,
    session_binding: CurrentSessionBinding,
) -> OrgUnitDeleteRead:
    no_store(response)
    organization = get_organization_or_404(db, organization_id)
    action = "google_workspace.orgunit.deleted"
    require_orgunit_admin(
        db=db, current_user=current_user, organization=organization, action=action
    )
    try:
        result = GoogleWorkspaceOrgUnitDeleteService.from_settings(db).execute(
            actor=current_user,
            organization_id=organization.id,
            confirmation_token=payload.confirmation_token,
            typed_confirmation=payload.typed_confirmation,
            session_binding=session_binding,
        )
    except GoogleWorkspaceError as error:
        confirmation = _confirmation_for_token(db, organization.id, payload.confirmation_token)
        ambiguous = isinstance(error, OrgUnitDeleteAmbiguousError)
        detail = (
            {"correlation_id": error.correlation_id, "reconciliation_available": True}
            if isinstance(error, OrgUnitDeleteAmbiguousError)
            else None
        )
        record_audit_event(
            db=db,
            actor=current_user,
            action=action,
            object_type=OBJECT_TYPE,
            object_id=confirmation.target_org_unit_id if confirmation else organization.id,
            customer_id=organization.customer_id,
            outcome="unknown" if ambiguous else _outcome_for(error),
            reason=error.code.value,
            metadata=mutation_audit_metadata(
                {
                    "confirmation_consumed": bool(
                        confirmation is not None and confirmation.consumed_at is not None
                    ),
                    **_failure_metadata(error),
                    **(detail or {}),
                }
            ),
        )
        raise orgunit_delete_http_error(error, extra_detail=detail) from None
    record_audit_event(
        db=db,
        actor=current_user,
        action=action,
        object_type=OBJECT_TYPE,
        object_id=result.org_unit_id,
        customer_id=organization.customer_id,
        metadata=mutation_audit_metadata(
            {"path": result.path, "outcome": result.outcome, "confirmation_consumed": True}
        ),
    )
    return OrgUnitDeleteRead(**result.__dict__)


@orgunit_delete_router.post(
    f"{PREFIX}/reconcile",
    response_model=OrgUnitDeleteReconciliationRead,
    tags=["google-workspace"],
)
def reconcile_google_workspace_organizational_unit_delete(
    organization_id: UUID,
    payload: OrgUnitDeleteReconciliationRequest,
    response: Response,
    db: DbSession,
    current_user: CurrentUser,
) -> OrgUnitDeleteReconciliationRead:
    no_store(response)
    organization = get_organization_or_404(db, organization_id)
    action = "google_workspace.orgunit.delete_reconciled"
    require_orgunit_admin(
        db=db, current_user=current_user, organization=organization, action=action
    )
    try:
        result = GoogleWorkspaceOrgUnitDeleteService.from_settings(db).reconcile(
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
        raise orgunit_delete_http_error(error) from None
    _record_reconciliation(db, current_user, organization, action, result)
    return OrgUnitDeleteReconciliationRead(**result.__dict__)


@orgunit_delete_router.post(
    f"{PREFIX}/resolve-unknown",
    response_model=OrgUnitDeleteReconciliationRead,
    tags=["google-workspace"],
)
def resolve_google_workspace_organizational_unit_delete_unknown(
    organization_id: UUID,
    payload: OrgUnitDeleteResolveUnknownRequest,
    response: Response,
    db: DbSession,
    current_user: CurrentUser,
) -> OrgUnitDeleteReconciliationRead:
    """Customer-admin escape for an unknown/stale OU delete, by correlation ID."""

    no_store(response)
    organization = get_organization_or_404(db, organization_id)
    action = "google_workspace.orgunit.delete_resolved"
    require_orgunit_admin(
        db=db, current_user=current_user, organization=organization, action=action
    )
    try:
        result = GoogleWorkspaceOrgUnitDeleteService.from_settings(db).resolve_unknown(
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
        raise orgunit_delete_http_error(error) from None
    _record_reconciliation(db, current_user, organization, action, result)
    return OrgUnitDeleteReconciliationRead(**result.__dict__)


def _record_reconciliation(
    db: Session, current_user: Any, organization: Any, action: str, result: Any
) -> None:
    outcome = {"unknown": "unknown", "observed_present": "failure"}.get(result.status, "success")
    record_audit_event(
        db=db,
        actor=current_user,
        action=action,
        object_type=OBJECT_TYPE,
        object_id=result.org_unit_id,
        customer_id=organization.customer_id,
        outcome=outcome,
        reason=result.status,
        metadata=mutation_audit_metadata(
            {
                "path": result.path,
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
) -> GoogleWorkspaceOrgUnitDeleteConfirmation | None:
    return db.scalar(
        select(GoogleWorkspaceOrgUnitDeleteConfirmation).where(
            GoogleWorkspaceOrgUnitDeleteConfirmation.organization_id == organization_id,
            GoogleWorkspaceOrgUnitDeleteConfirmation.token_digest
            == confirmation_token_digest(token),
        )
    )
