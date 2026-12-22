"""DIR-002.2 guarded group creation and name/description update endpoints.

Reconciliation and resolve-unknown also serve DIR-002.3 group deletions (``group_delete.py``).

Kept apart from the large ``router`` module so the write family stays small and reviewable.
Authorization is the customer-administrator rule shared with the other group writes
(``require_groups_admin``); a rejected actor is audited and never reaches the service. Every
endpoint opts into ``Cache-Control: no-store``. Audit metadata carries only IDs, addresses, field
names, counts and states: never names, descriptions, tokens or passwords.
"""

from __future__ import annotations

from typing import Any
from uuid import UUID

from fastapi import APIRouter, HTTPException, Response, status
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.v1.router import (
    GROUP_HTTP_STATUS,
    CurrentSessionBinding,
    CurrentUser,
    DbSession,
    get_organization_or_404,
    no_store,
    require_groups_admin,
)
from app.connectors.google_workspace_errors import GoogleWorkspaceError, GoogleWorkspaceErrorCode
from app.models import GoogleWorkspaceGroupChangeConfirmation
from app.schemas.google_workspace_group_change import (
    GroupChangeDomainsRead,
    GroupChangeRead,
    GroupChangeReauthenticateRead,
    GroupChangeReconciliationRead,
    GroupChangeReconciliationRequest,
    GroupChangeResolveUnknownRequest,
    GroupCreateExecuteRequest,
    GroupCreatePreviewRead,
    GroupCreatePreviewRequest,
    GroupCreateReauthenticateRequest,
    GroupUpdateExecuteRequest,
    GroupUpdatePreviewRead,
    GroupUpdatePreviewRequest,
)
from app.services.audit import record_audit_event
from app.services.google_workspace_group_changes import (
    GoogleWorkspaceGroupChangeService,
    GroupChangeAmbiguousError,
)
from app.services.google_workspace_mutation_safety import (
    confirmation_token_digest,
    mutation_audit_metadata,
)

group_changes_router = APIRouter()

PREFIX = "/organizations/{organization_id}/google-workspace/groups"
OBJECT_TYPE = "google_workspace_group"

REAUTHENTICATION_CODES = frozenset(
    {
        GoogleWorkspaceErrorCode.GROUP_CHANGE_REAUTHENTICATION_FAILED,
        GoogleWorkspaceErrorCode.GROUP_CHANGE_REAUTHENTICATION_REQUIRED,
    }
)
INPUT_CODES = frozenset(
    {
        GoogleWorkspaceErrorCode.GROUP_CHANGE_INPUT_INVALID,
        GoogleWorkspaceErrorCode.GROUP_CHANGE_DOMAIN_INVALID,
        GoogleWorkspaceErrorCode.GROUP_CHANGE_DESCRIPTION_CLEAR_UNSUPPORTED,
        GoogleWorkspaceErrorCode.GOOGLE_RESOURCE_ID_INVALID,
    }
)
REJECTION_CODES = frozenset(
    {
        GoogleWorkspaceErrorCode.GOOGLE_GROUP_NOT_FOUND,
        GoogleWorkspaceErrorCode.GOOGLE_GROUP_LOOKUP_MISMATCH,
        GoogleWorkspaceErrorCode.GOOGLE_TENANT_MISMATCH,
        GoogleWorkspaceErrorCode.GROUP_CHANGE_ADDRESS_CONFLICT,
        GoogleWorkspaceErrorCode.GROUP_CHANGE_DELETED_CONFLICT,
        GoogleWorkspaceErrorCode.GROUP_CHANGE_UNCHANGED,
        GoogleWorkspaceErrorCode.GROUP_CHANGE_UNRESOLVED,
        GoogleWorkspaceErrorCode.GROUP_CHANGE_STATE_CHANGED,
        GoogleWorkspaceErrorCode.GROUP_CHANGE_CONFIRMATION_INVALID,
        GoogleWorkspaceErrorCode.GROUP_CHANGE_CONFIRMATION_EXPIRED,
        GoogleWorkspaceErrorCode.GROUP_CHANGE_CONFIRMATION_USED,
        GoogleWorkspaceErrorCode.GROUP_CHANGE_TYPED_CONFIRMATION_INVALID,
        GoogleWorkspaceErrorCode.GROUP_CHANGE_RECONCILIATION_NOT_AVAILABLE,
        GoogleWorkspaceErrorCode.GROUP_CHANGE_RESOLUTION_TOO_EARLY,
        GoogleWorkspaceErrorCode.GROUP_DELETE_REFUSED,
        GoogleWorkspaceErrorCode.GROUP_DELETE_EVIDENCE_UNAVAILABLE,
    }
)


def group_change_http_error(
    error: GoogleWorkspaceError, *, extra_detail: dict[str, object] | None = None
) -> HTTPException:
    detail: dict[str, object] = {"code": error.code.value, "message": str(error)}
    if extra_detail:
        detail.update(extra_detail)
    if error.code in REAUTHENTICATION_CODES:
        code = status.HTTP_401_UNAUTHORIZED
    elif error.code in INPUT_CODES:
        code = status.HTTP_422_UNPROCESSABLE_CONTENT
    elif error.code == GoogleWorkspaceErrorCode.GOOGLE_GROUP_NOT_FOUND:
        code = status.HTTP_404_NOT_FOUND
    elif error.code in REJECTION_CODES:
        code = status.HTTP_409_CONFLICT
    else:
        code = GROUP_HTTP_STATUS.get(error.code, status.HTTP_502_BAD_GATEWAY)
    return HTTPException(status_code=code, detail=detail)


def _outcome_for(error: GoogleWorkspaceError) -> str:
    return "rejected" if error.code in REJECTION_CODES | INPUT_CODES else "failure"


def _create_metadata(payload: Any) -> dict[str, object]:
    # The address is the operation's target; the name and description are not audited.
    return {
        "group_operation": "group_create",
        "group_email": str(payload.email).strip().casefold()[:254],
        "description_provided": bool(payload.description and payload.description.strip()),
    }


def _update_metadata(payload: Any) -> dict[str, object]:
    return {
        "group_operation": "group_update",
        "name_requested": payload.name is not None,
        "description_requested": payload.description is not None,
    }


@group_changes_router.get(
    f"{PREFIX}/changes/domains",
    response_model=GroupChangeDomainsRead,
    tags=["google-workspace"],
)
def read_google_workspace_group_change_domains(
    organization_id: UUID,
    response: Response,
    db: DbSession,
    current_user: CurrentUser,
) -> GroupChangeDomainsRead:
    """Verified domains and domain aliases on which a group may be created (read-only)."""

    no_store(response)
    organization = get_organization_or_404(db, organization_id)
    action = "google_workspace.group_change.domains_viewed"
    require_groups_admin(db=db, current_user=current_user, organization=organization, action=action)
    try:
        result = GoogleWorkspaceGroupChangeService.from_settings(db).eligible_domains(
            actor=current_user, organization_id=organization.id
        )
    except GoogleWorkspaceError as error:
        raise group_change_http_error(error) from None
    return GroupChangeDomainsRead(eligible_domains=result.eligible_domains)


@group_changes_router.post(
    f"{PREFIX}/create/reauthenticate",
    response_model=GroupChangeReauthenticateRead,
    tags=["google-workspace"],
)
def reauthenticate_google_workspace_group_create(
    organization_id: UUID,
    payload: GroupCreateReauthenticateRequest,
    response: Response,
    db: DbSession,
    current_user: CurrentUser,
    session_binding: CurrentSessionBinding,
) -> GroupChangeReauthenticateRead:
    no_store(response)
    organization = get_organization_or_404(db, organization_id)
    action = "google_workspace.group_change.create_reauthenticated"
    require_groups_admin(db=db, current_user=current_user, organization=organization, action=action)
    try:
        result = GoogleWorkspaceGroupChangeService.from_settings(db).reauthenticate_create(
            actor=current_user,
            organization_id=organization.id,
            email=payload.email,
            name=payload.name,
            description=payload.description,
            password=payload.password.get_secret_value(),
            session_binding=session_binding,
        )
    except GoogleWorkspaceError as error:
        record_audit_event(
            db=db,
            actor=current_user,
            action=action,
            object_type=OBJECT_TYPE,
            object_id=organization.id,
            customer_id=organization.customer_id,
            outcome="rejected",
            reason=error.code.value,
            metadata=mutation_audit_metadata(_create_metadata(payload)),
        )
        raise group_change_http_error(error) from None
    record_audit_event(
        db=db,
        actor=current_user,
        action=action,
        object_type=OBJECT_TYPE,
        object_id=organization.id,
        customer_id=organization.customer_id,
        metadata=mutation_audit_metadata(
            {**_create_metadata(payload), "recent_reauthentication": True}
        ),
    )
    return GroupChangeReauthenticateRead(**result.__dict__)


@group_changes_router.post(
    f"{PREFIX}/create/preview",
    response_model=GroupCreatePreviewRead,
    tags=["google-workspace"],
)
def preview_google_workspace_group_create(
    organization_id: UUID,
    payload: GroupCreatePreviewRequest,
    response: Response,
    db: DbSession,
    current_user: CurrentUser,
    session_binding: CurrentSessionBinding,
) -> GroupCreatePreviewRead:
    no_store(response)
    organization = get_organization_or_404(db, organization_id)
    action = "google_workspace.group_change.create_previewed"
    require_groups_admin(db=db, current_user=current_user, organization=organization, action=action)
    try:
        result = GoogleWorkspaceGroupChangeService.from_settings(db).preview_create(
            actor=current_user,
            organization_id=organization.id,
            email=payload.email,
            name=payload.name,
            description=payload.description,
            reauthentication_token=payload.reauthentication_token,
            session_binding=session_binding,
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
            metadata=mutation_audit_metadata(_create_metadata(payload)),
        )
        raise group_change_http_error(error) from None
    record_audit_event(
        db=db,
        actor=current_user,
        action=action,
        object_type=OBJECT_TYPE,
        object_id=organization.id,
        customer_id=organization.customer_id,
        metadata=mutation_audit_metadata(
            {**_create_metadata(payload), "recent_reauthentication": True, "address_free": True}
        ),
    )
    return GroupCreatePreviewRead(**result.__dict__)


@group_changes_router.post(
    f"{PREFIX}/create/execute",
    response_model=GroupChangeRead,
    tags=["google-workspace"],
)
def execute_google_workspace_group_create(
    organization_id: UUID,
    payload: GroupCreateExecuteRequest,
    response: Response,
    db: DbSession,
    current_user: CurrentUser,
    session_binding: CurrentSessionBinding,
) -> GroupChangeRead:
    no_store(response)
    organization = get_organization_or_404(db, organization_id)
    action = "google_workspace.group_change.created"
    require_groups_admin(db=db, current_user=current_user, organization=organization, action=action)
    try:
        result = GoogleWorkspaceGroupChangeService.from_settings(db).execute_create(
            actor=current_user,
            organization_id=organization.id,
            confirmation_token=payload.confirmation_token,
            email=payload.email,
            name=payload.name,
            description=payload.description,
            typed_confirmation=payload.typed_confirmation,
            session_binding=session_binding,
        )
    except GoogleWorkspaceError as error:
        _record_execute_failure(
            db, current_user, organization, action, payload, error, _create_metadata(payload)
        )
        raise group_change_http_error(error, extra_detail=_ambiguous_detail(error)) from None
    _record_execute_success(
        db, current_user, organization, action, result, _create_metadata(payload)
    )
    return GroupChangeRead(**result.__dict__)


@group_changes_router.post(
    f"{PREFIX}/update/preview",
    response_model=GroupUpdatePreviewRead,
    tags=["google-workspace"],
)
def preview_google_workspace_group_update(
    organization_id: UUID,
    payload: GroupUpdatePreviewRequest,
    response: Response,
    db: DbSession,
    current_user: CurrentUser,
    session_binding: CurrentSessionBinding,
) -> GroupUpdatePreviewRead:
    no_store(response)
    organization = get_organization_or_404(db, organization_id)
    action = "google_workspace.group_change.update_previewed"
    require_groups_admin(db=db, current_user=current_user, organization=organization, action=action)
    try:
        result = GoogleWorkspaceGroupChangeService.from_settings(db).preview_update(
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
            object_id=payload.group_google_id,
            customer_id=organization.customer_id,
            outcome=_outcome_for(error),
            reason=error.code.value,
            metadata=mutation_audit_metadata(_update_metadata(payload)),
        )
        raise group_change_http_error(error) from None
    record_audit_event(
        db=db,
        actor=current_user,
        action=action,
        object_type=OBJECT_TYPE,
        object_id=result.group_google_id,
        customer_id=organization.customer_id,
        metadata=mutation_audit_metadata(
            {
                **_update_metadata(payload),
                "group_email": result.primary_email,
                "changed_fields": list(result.changed_fields),
                "impact_acknowledged": True,
            }
        ),
    )
    return GroupUpdatePreviewRead(**result.__dict__)


@group_changes_router.post(
    f"{PREFIX}/update/execute",
    response_model=GroupChangeRead,
    tags=["google-workspace"],
)
def execute_google_workspace_group_update(
    organization_id: UUID,
    payload: GroupUpdateExecuteRequest,
    response: Response,
    db: DbSession,
    current_user: CurrentUser,
    session_binding: CurrentSessionBinding,
) -> GroupChangeRead:
    no_store(response)
    organization = get_organization_or_404(db, organization_id)
    action = "google_workspace.group_change.updated"
    require_groups_admin(db=db, current_user=current_user, organization=organization, action=action)
    try:
        result = GoogleWorkspaceGroupChangeService.from_settings(db).execute_update(
            actor=current_user,
            organization_id=organization.id,
            session_binding=session_binding,
            **payload.model_dump(),
        )
    except GoogleWorkspaceError as error:
        _record_execute_failure(
            db, current_user, organization, action, payload, error, _update_metadata(payload)
        )
        raise group_change_http_error(error, extra_detail=_ambiguous_detail(error)) from None
    _record_execute_success(
        db, current_user, organization, action, result, _update_metadata(payload)
    )
    return GroupChangeRead(**result.__dict__)


@group_changes_router.post(
    f"{PREFIX}/changes/reconcile",
    response_model=GroupChangeReconciliationRead,
    tags=["google-workspace"],
)
def reconcile_google_workspace_group_change(
    organization_id: UUID,
    payload: GroupChangeReconciliationRequest,
    response: Response,
    db: DbSession,
    current_user: CurrentUser,
) -> GroupChangeReconciliationRead:
    no_store(response)
    organization = get_organization_or_404(db, organization_id)
    action = "google_workspace.group_change.reconciled"
    require_groups_admin(db=db, current_user=current_user, organization=organization, action=action)
    try:
        result = GoogleWorkspaceGroupChangeService.from_settings(db).reconcile(
            actor=current_user,
            organization_id=organization.id,
            confirmation_token=payload.confirmation_token,
        )
    except GoogleWorkspaceError as error:
        record_audit_event(
            db=db,
            actor=current_user,
            action=action,
            object_type="google_workspace_group_change",
            object_id=organization.id,
            customer_id=organization.customer_id,
            outcome=_outcome_for(error),
            reason=error.code.value,
        )
        raise group_change_http_error(error) from None
    _record_reconciliation(db, current_user, organization, action, result)
    return GroupChangeReconciliationRead(**result.__dict__)


@group_changes_router.post(
    f"{PREFIX}/changes/resolve-unknown",
    response_model=GroupChangeReconciliationRead,
    tags=["google-workspace"],
)
def resolve_google_workspace_group_change_unknown(
    organization_id: UUID,
    payload: GroupChangeResolveUnknownRequest,
    response: Response,
    db: DbSession,
    current_user: CurrentUser,
) -> GroupChangeReconciliationRead:
    """Customer-admin escape for an unknown/stale group change, by correlation ID."""

    no_store(response)
    organization = get_organization_or_404(db, organization_id)
    action = "google_workspace.group_change.unknown_resolved"
    require_groups_admin(db=db, current_user=current_user, organization=organization, action=action)
    try:
        result = GoogleWorkspaceGroupChangeService.from_settings(db).resolve_unknown(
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
            object_type="google_workspace_group_change",
            object_id=payload.correlation_id,
            customer_id=organization.customer_id,
            outcome=_outcome_for(error),
            reason=error.code.value,
            metadata=mutation_audit_metadata({"correlation_id": str(payload.correlation_id)}),
        )
        raise group_change_http_error(error) from None
    _record_reconciliation(db, current_user, organization, action, result)
    return GroupChangeReconciliationRead(**result.__dict__)


def _ambiguous_detail(error: GoogleWorkspaceError) -> dict[str, object] | None:
    if isinstance(error, GroupChangeAmbiguousError):
        return {"correlation_id": error.correlation_id, "reconciliation_available": True}
    return None


def _record_execute_failure(
    db: Session,
    current_user: Any,
    organization: Any,
    action: str,
    payload: Any,
    error: GoogleWorkspaceError,
    metadata: dict[str, object],
) -> None:
    confirmation = db.scalar(
        select(GoogleWorkspaceGroupChangeConfirmation).where(
            GoogleWorkspaceGroupChangeConfirmation.organization_id == organization.id,
            GoogleWorkspaceGroupChangeConfirmation.token_digest
            == confirmation_token_digest(payload.confirmation_token),
        )
    )
    ambiguous = isinstance(error, GroupChangeAmbiguousError)
    record_audit_event(
        db=db,
        actor=current_user,
        action=action,
        object_type=OBJECT_TYPE,
        object_id=(
            confirmation.group_google_id
            if confirmation is not None and confirmation.group_google_id
            else organization.id
        ),
        customer_id=organization.customer_id,
        outcome="unknown" if ambiguous else _outcome_for(error),
        reason=error.code.value,
        metadata=mutation_audit_metadata(
            {
                **metadata,
                "confirmation_consumed": bool(
                    confirmation is not None and confirmation.consumed_at is not None
                ),
                **(_ambiguous_detail(error) or {}),
            }
        ),
    )


def _record_execute_success(
    db: Session,
    current_user: Any,
    organization: Any,
    action: str,
    result: Any,
    metadata: dict[str, object],
) -> None:
    record_audit_event(
        db=db,
        actor=current_user,
        action=action,
        object_type=OBJECT_TYPE,
        object_id=result.group_google_id,
        customer_id=organization.customer_id,
        metadata=mutation_audit_metadata(
            {
                **metadata,
                "group_email": result.primary_email,
                "outcome": result.outcome,
                "confirmation_consumed": True,
            }
        ),
    )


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
        object_id=result.group_google_id or result.correlation_id,
        customer_id=organization.customer_id,
        outcome=outcome,
        reason=result.status,
        metadata=mutation_audit_metadata(
            {
                "group_operation": result.operation,
                "group_email": result.primary_email,
                "correlation_id": result.correlation_id,
                "reconciliation_attempts": result.attempts,
                "previous_state": result.previous_status,
                "final_state": result.status,
                "resolved_by_original_actor": result.resolved_by_original_actor,
            }
        ),
    )
