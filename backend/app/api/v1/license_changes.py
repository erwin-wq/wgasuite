"""LIC-001.2 guarded single-user license assign / reassign / remove endpoints.

Kept apart from the read-only ``licensing`` router so the write family stays small and reviewable.
Authorization is the customer-administrator rule shared with the other Directory user writes
(``require_user_status_admin``); a rejected actor is audited and never reaches the service. Every
endpoint opts into ``Cache-Control: no-store``. Audit metadata carries only IDs, counts and states.
"""

from __future__ import annotations

from typing import Any
from uuid import UUID

from fastapi import APIRouter, HTTPException, Response, status
from sqlalchemy import select
from sqlalchemy.orm import Session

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
from app.models import GoogleWorkspaceLicenseChangeConfirmation
from app.schemas.google_workspace_license_change import (
    LicenseChangeExecuteRequest,
    LicenseChangePreviewRead,
    LicenseChangePreviewRequest,
    LicenseChangeRead,
    LicenseChangeReauthenticateRead,
    LicenseChangeReauthenticateRequest,
    LicenseChangeReconciliationRead,
    LicenseChangeReconciliationRequest,
    LicenseChangeResolveUnknownRequest,
    LicenseWritableCatalogueRead,
    LicenseWritableProductRead,
    LicenseWritableSkuRead,
)
from app.services.audit import record_audit_event
from app.services.google_workspace_license_changes import (
    GoogleWorkspaceLicenseChangeService,
    LicenseChangeAmbiguousError,
    writable_catalogue,
)
from app.services.google_workspace_mutation_safety import (
    confirmation_token_digest,
    mutation_audit_metadata,
)

license_changes_router = APIRouter()

PREFIX = "/organizations/{organization_id}/google-workspace"
OBJECT_TYPE = "google_workspace_user"

REAUTHENTICATION_CODES = frozenset(
    {
        GoogleWorkspaceErrorCode.LICENSE_CHANGE_REAUTHENTICATION_FAILED,
        GoogleWorkspaceErrorCode.LICENSE_CHANGE_REAUTHENTICATION_REQUIRED,
    }
)
INPUT_CODES = frozenset(
    {
        GoogleWorkspaceErrorCode.LICENSE_CHANGE_INPUT_INVALID,
        GoogleWorkspaceErrorCode.LICENSE_SKU_NOT_WRITABLE,
        GoogleWorkspaceErrorCode.LICENSING_PRODUCT_UNSUPPORTED,
        GoogleWorkspaceErrorCode.GOOGLE_RESOURCE_ID_INVALID,
    }
)
REJECTION_CODES = frozenset(
    {
        GoogleWorkspaceErrorCode.GOOGLE_USER_ADMIN_PROTECTED,
        GoogleWorkspaceErrorCode.GOOGLE_USER_SELF_PROTECTED,
        GoogleWorkspaceErrorCode.GOOGLE_USER_SERVICE_ACCOUNT_PROTECTED,
        GoogleWorkspaceErrorCode.GOOGLE_USER_GUEST_PROTECTED,
        GoogleWorkspaceErrorCode.GOOGLE_USER_ARCHIVED,
        GoogleWorkspaceErrorCode.GOOGLE_USER_DELETED,
        GoogleWorkspaceErrorCode.LICENSE_TARGET_PROTECTED,
        GoogleWorkspaceErrorCode.LICENSE_PRODUCT_NOT_AVAILABLE,
        GoogleWorkspaceErrorCode.LICENSE_ALREADY_ASSIGNED,
        GoogleWorkspaceErrorCode.LICENSE_ASSIGNMENT_NOT_FOUND,
        GoogleWorkspaceErrorCode.LICENSE_SEATS_UNAVAILABLE,
        GoogleWorkspaceErrorCode.LICENSE_CHANGE_REJECTED,
        GoogleWorkspaceErrorCode.LICENSE_CHANGE_UNRESOLVED,
        GoogleWorkspaceErrorCode.LICENSE_CHANGE_STATE_CHANGED,
        GoogleWorkspaceErrorCode.LICENSE_CHANGE_CONFIRMATION_INVALID,
        GoogleWorkspaceErrorCode.LICENSE_CHANGE_CONFIRMATION_EXPIRED,
        GoogleWorkspaceErrorCode.LICENSE_CHANGE_CONFIRMATION_USED,
        GoogleWorkspaceErrorCode.LICENSE_CHANGE_TYPED_CONFIRMATION_INVALID,
        GoogleWorkspaceErrorCode.LICENSE_CHANGE_RECONCILIATION_NOT_AVAILABLE,
    }
)
LICENSE_CHANGE_HTTP_STATUS = {
    **GOOGLE_USER_LOOKUP_HTTP_STATUS,
    GoogleWorkspaceErrorCode.ORGANIZATION_ACCESS_DENIED: status.HTTP_403_FORBIDDEN,
    GoogleWorkspaceErrorCode.RECOVERY_LOCKDOWN: status.HTTP_409_CONFLICT,
    GoogleWorkspaceErrorCode.CUSTOMER_INACTIVE: status.HTTP_409_CONFLICT,
    GoogleWorkspaceErrorCode.LICENSING_SCOPE_NOT_GRANTED: status.HTTP_403_FORBIDDEN,
    GoogleWorkspaceErrorCode.LICENSING_API_NOT_ENABLED: status.HTTP_409_CONFLICT,
    GoogleWorkspaceErrorCode.TENANT_IDENTITY_UNVERIFIED: status.HTTP_409_CONFLICT,
    GoogleWorkspaceErrorCode.TENANT_LIFECYCLE_BLOCKED: status.HTTP_409_CONFLICT,
    GoogleWorkspaceErrorCode.GOOGLE_USER_LOOKUP_MISMATCH: status.HTTP_502_BAD_GATEWAY,
    GoogleWorkspaceErrorCode.LICENSE_STATE_INCOMPLETE: status.HTTP_503_SERVICE_UNAVAILABLE,
}


def license_change_http_error(
    error: GoogleWorkspaceError, *, extra_detail: dict[str, object] | None = None
) -> HTTPException:
    detail: dict[str, object] = {"code": error.code.value, "message": str(error)}
    if extra_detail:
        detail.update(extra_detail)
    if error.code in REAUTHENTICATION_CODES:
        code = status.HTTP_401_UNAUTHORIZED
    elif error.code in INPUT_CODES:
        code = status.HTTP_422_UNPROCESSABLE_CONTENT
    elif error.code in REJECTION_CODES:
        code = status.HTTP_409_CONFLICT
    else:
        code = LICENSE_CHANGE_HTTP_STATUS.get(error.code, status.HTTP_502_BAD_GATEWAY)
    return HTTPException(status_code=code, detail=detail)


def _intent_metadata(payload: Any) -> dict[str, object]:
    return {
        "license_operation": payload.operation,
        "product_id": payload.product_id,
        "sku_id": payload.sku_id,
        "new_sku_id": payload.new_sku_id,
    }


def _outcome_for(error: GoogleWorkspaceError) -> str:
    return "rejected" if error.code in REJECTION_CODES | INPUT_CODES else "failure"


@license_changes_router.get(
    f"{PREFIX}/licenses/changes/catalogue",
    response_model=LicenseWritableCatalogueRead,
    tags=["google-workspace"],
)
def read_google_workspace_license_change_catalogue(
    organization_id: UUID,
    response: Response,
    db: DbSession,
    current_user: CurrentUser,
) -> LicenseWritableCatalogueRead:
    """The reviewed, writable product/SKU subset. Static; no Google request."""

    no_store(response)
    organization = get_organization_or_404(db, organization_id)
    require_user_status_admin(
        db=db,
        current_user=current_user,
        organization=organization,
        action="google_workspace.license_change_catalogue.read",
    )
    return LicenseWritableCatalogueRead(
        products=[
            LicenseWritableProductRead(
                product_id=product.product_id,
                product_name=product.product_name,
                skus=[LicenseWritableSkuRead(**sku.__dict__) for sku in product.skus],
            )
            for product in writable_catalogue()
        ]
    )


@license_changes_router.post(
    f"{PREFIX}/users/licenses/changes/reauthenticate",
    response_model=LicenseChangeReauthenticateRead,
    tags=["google-workspace"],
)
def reauthenticate_google_workspace_license_change(
    organization_id: UUID,
    payload: LicenseChangeReauthenticateRequest,
    response: Response,
    db: DbSession,
    current_user: CurrentUser,
    session_binding: CurrentSessionBinding,
) -> LicenseChangeReauthenticateRead:
    no_store(response)
    organization = get_organization_or_404(db, organization_id)
    action = "google_workspace.license_change.reauthenticated"
    require_user_status_admin(
        db=db, current_user=current_user, organization=organization, action=action
    )
    try:
        result = GoogleWorkspaceLicenseChangeService.from_settings(db).reauthenticate(
            actor=current_user,
            organization_id=organization.id,
            target_google_id=payload.target_google_id,
            operation=payload.operation,
            product_id=payload.product_id,
            sku_id=payload.sku_id,
            new_sku_id=payload.new_sku_id,
            password=payload.password.get_secret_value(),
            session_binding=session_binding,
        )
    except GoogleWorkspaceError as error:
        record_audit_event(
            db=db,
            actor=current_user,
            action=action,
            object_type=OBJECT_TYPE,
            object_id=payload.target_google_id,
            customer_id=organization.customer_id,
            outcome="rejected",
            reason=error.code.value,
            metadata=mutation_audit_metadata(_intent_metadata(payload)),
        )
        raise license_change_http_error(error) from None
    record_audit_event(
        db=db,
        actor=current_user,
        action=action,
        object_type=OBJECT_TYPE,
        object_id=payload.target_google_id,
        customer_id=organization.customer_id,
        metadata=mutation_audit_metadata(
            {**_intent_metadata(payload), "recent_reauthentication": True}
        ),
    )
    return LicenseChangeReauthenticateRead(**result.__dict__)


@license_changes_router.post(
    f"{PREFIX}/users/licenses/changes/preview",
    response_model=LicenseChangePreviewRead,
    tags=["google-workspace"],
)
def preview_google_workspace_license_change(
    organization_id: UUID,
    payload: LicenseChangePreviewRequest,
    response: Response,
    db: DbSession,
    current_user: CurrentUser,
    session_binding: CurrentSessionBinding,
) -> LicenseChangePreviewRead:
    no_store(response)
    organization = get_organization_or_404(db, organization_id)
    action = "google_workspace.license_change.previewed"
    require_user_status_admin(
        db=db, current_user=current_user, organization=organization, action=action
    )
    try:
        result = GoogleWorkspaceLicenseChangeService.from_settings(db).preview(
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
            object_type=OBJECT_TYPE,
            object_id=payload.target_google_id,
            customer_id=organization.customer_id,
            outcome=_outcome_for(error),
            reason=error.code.value,
            metadata=mutation_audit_metadata(_intent_metadata(payload)),
        )
        raise license_change_http_error(error) from None
    record_audit_event(
        db=db,
        actor=current_user,
        action=action,
        object_type=OBJECT_TYPE,
        object_id=result.target_google_id,
        customer_id=organization.customer_id,
        metadata=mutation_audit_metadata(
            {
                **_intent_metadata(payload),
                "impact_acknowledged": True,
                "recent_reauthentication": result.requires_reauthentication,
                "current_sku_count": len(result.current_sku_ids),
            }
        ),
    )
    return LicenseChangePreviewRead(**result.__dict__)


@license_changes_router.post(
    f"{PREFIX}/users/licenses/changes/execute",
    response_model=LicenseChangeRead,
    tags=["google-workspace"],
)
def execute_google_workspace_license_change(
    organization_id: UUID,
    payload: LicenseChangeExecuteRequest,
    response: Response,
    db: DbSession,
    current_user: CurrentUser,
    session_binding: CurrentSessionBinding,
) -> LicenseChangeRead:
    no_store(response)
    organization = get_organization_or_404(db, organization_id)
    action = "google_workspace.license_change.executed"
    require_user_status_admin(
        db=db, current_user=current_user, organization=organization, action=action
    )
    try:
        result = GoogleWorkspaceLicenseChangeService.from_settings(db).execute(
            actor=current_user,
            organization_id=organization.id,
            session_binding=session_binding,
            **payload.model_dump(),
        )
    except GoogleWorkspaceError as error:
        confirmation = _confirmation_for_token(db, organization.id, payload.confirmation_token)
        ambiguous = isinstance(error, LicenseChangeAmbiguousError)
        detail = (
            {"correlation_id": error.correlation_id, "reconciliation_available": True}
            if isinstance(error, LicenseChangeAmbiguousError)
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
                    **_intent_metadata(payload),
                    "confirmation_consumed": bool(
                        confirmation is not None and confirmation.consumed_at is not None
                    ),
                    **(detail or {}),
                }
            ),
        )
        raise license_change_http_error(error, extra_detail=detail) from None
    record_audit_event(
        db=db,
        actor=current_user,
        action=action,
        object_type=OBJECT_TYPE,
        object_id=result.target_google_id,
        customer_id=organization.customer_id,
        metadata=mutation_audit_metadata(
            {
                **_intent_metadata(payload),
                "outcome": result.outcome,
                "confirmation_consumed": True,
            }
        ),
    )
    return LicenseChangeRead(**result.__dict__)


@license_changes_router.post(
    f"{PREFIX}/users/licenses/changes/reconcile",
    response_model=LicenseChangeReconciliationRead,
    tags=["google-workspace"],
)
def reconcile_google_workspace_license_change(
    organization_id: UUID,
    payload: LicenseChangeReconciliationRequest,
    response: Response,
    db: DbSession,
    current_user: CurrentUser,
) -> LicenseChangeReconciliationRead:
    no_store(response)
    organization = get_organization_or_404(db, organization_id)
    action = "google_workspace.license_change.reconciled"
    require_user_status_admin(
        db=db, current_user=current_user, organization=organization, action=action
    )
    try:
        result = GoogleWorkspaceLicenseChangeService.from_settings(db).reconcile(
            actor=current_user,
            organization_id=organization.id,
            confirmation_token=payload.confirmation_token,
        )
    except GoogleWorkspaceError as error:
        record_audit_event(
            db=db,
            actor=current_user,
            action=action,
            object_type="google_workspace_license_change",
            object_id=organization.id,
            customer_id=organization.customer_id,
            outcome=_outcome_for(error),
            reason=error.code.value,
        )
        raise license_change_http_error(error) from None
    _record_reconciliation(db, current_user, organization, action, result)
    return LicenseChangeReconciliationRead(**result.__dict__)


@license_changes_router.post(
    f"{PREFIX}/users/licenses/changes/resolve-unknown",
    response_model=LicenseChangeReconciliationRead,
    tags=["google-workspace"],
)
def resolve_google_workspace_license_change_unknown(
    organization_id: UUID,
    payload: LicenseChangeResolveUnknownRequest,
    response: Response,
    db: DbSession,
    current_user: CurrentUser,
) -> LicenseChangeReconciliationRead:
    """Customer-admin escape for an unknown/stale license change, by correlation ID."""

    no_store(response)
    organization = get_organization_or_404(db, organization_id)
    action = "google_workspace.license_change.resolved"
    require_user_status_admin(
        db=db, current_user=current_user, organization=organization, action=action
    )
    try:
        result = GoogleWorkspaceLicenseChangeService.from_settings(db).resolve_unknown(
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
            object_type="google_workspace_license_change",
            object_id=payload.correlation_id,
            customer_id=organization.customer_id,
            outcome=_outcome_for(error),
            reason=error.code.value,
            metadata=mutation_audit_metadata({"correlation_id": str(payload.correlation_id)}),
        )
        raise license_change_http_error(error) from None
    _record_reconciliation(db, current_user, organization, action, result)
    return LicenseChangeReconciliationRead(**result.__dict__)


def _record_reconciliation(
    db: Session, current_user: Any, organization: Any, action: str, result: Any
) -> None:
    outcome = {
        "unknown": "unknown",
        "observed_not_applied": "failure",
    }.get(result.status, "success")
    record_audit_event(
        db=db,
        actor=current_user,
        action=action,
        object_type=OBJECT_TYPE,
        object_id=result.target_google_id,
        customer_id=organization.customer_id,
        outcome=outcome,
        reason=result.status,
        metadata=mutation_audit_metadata(
            {
                "license_operation": result.operation,
                "product_id": result.product_id,
                "sku_id": result.sku_id,
                "new_sku_id": result.new_sku_id,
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
) -> GoogleWorkspaceLicenseChangeConfirmation | None:
    return db.scalar(
        select(GoogleWorkspaceLicenseChangeConfirmation).where(
            GoogleWorkspaceLicenseChangeConfirmation.organization_id == organization_id,
            GoogleWorkspaceLicenseChangeConfirmation.token_digest
            == confirmation_token_digest(token),
        )
    )
