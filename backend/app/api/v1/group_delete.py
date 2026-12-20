"""DIR-002.3 guarded deletion of one Google group.

Kept apart from the DIR-002.2 create/update module; reconciliation and resolve-unknown of an
unknown deletion use the shared ``groups/changes/reconcile`` and ``groups/changes/resolve-unknown``
endpoints. Authorization is the customer-administrator rule shared with the other group writes
(``require_groups_admin``); a rejected actor is audited and never reaches the service. Every
endpoint opts into ``Cache-Control: no-store``. Audit metadata carries only IDs, addresses,
counts, refusal codes and states: never names, descriptions, tokens or passwords.
"""

from __future__ import annotations

from typing import Any
from uuid import UUID

from fastapi import APIRouter, Response
from sqlalchemy.orm import Session

from app.api.v1.group_changes import (
    OBJECT_TYPE,
    PREFIX,
    _ambiguous_detail,
    _outcome_for,
    _record_execute_failure,
    group_change_http_error,
)
from app.api.v1.router import (
    CurrentSessionBinding,
    CurrentUser,
    DbSession,
    get_organization_or_404,
    no_store,
    require_groups_admin,
)
from app.connectors.google_workspace_errors import GoogleWorkspaceError
from app.schemas.google_workspace_group_change import (
    GroupChangeReauthenticateRead,
    GroupDeleteCheckRead,
    GroupDeleteCheckRequest,
    GroupDeleteEvidenceRead,
    GroupDeleteExecuteRequest,
    GroupDeletePreviewRead,
    GroupDeletePreviewRequest,
    GroupDeleteRead,
    GroupDeleteReauthenticateRequest,
)
from app.services.audit import record_audit_event
from app.services.google_workspace_group_delete import (
    GoogleWorkspaceGroupDeleteService,
    GroupDeleteEvidence,
)
from app.services.google_workspace_mutation_safety import mutation_audit_metadata

group_delete_router = APIRouter()

DELETE_PREFIX = f"{PREFIX}/delete"


def _evidence_read(evidence: GroupDeleteEvidence) -> GroupDeleteEvidenceRead:
    return GroupDeleteEvidenceRead(
        group_google_id=evidence.group_google_id,
        primary_email=evidence.primary_email,
        name=evidence.name,
        aliases=list(evidence.aliases),
        non_editable_aliases=list(evidence.non_editable_aliases),
        direct_member_count=evidence.direct_member_count,
        owner_count=evidence.owner_count,
        manager_count=evidence.manager_count,
        nested_group_count=evidence.nested_group_count,
        admin_role_assignment_count=evidence.admin_role_assignment_count,
        admin_role_names=list(evidence.admin_role_names),
        parent_group_count=evidence.parent_group_count,
        parent_groups=[parent.__dict__ for parent in evidence.parent_groups],
        refusals=[refusal.__dict__ for refusal in evidence.refusals],
        deletable=evidence.deletable,
    )


def _evidence_metadata(evidence: GroupDeleteEvidence) -> dict[str, object]:
    return {
        "group_email": evidence.primary_email,
        "direct_member_count": evidence.direct_member_count,
        "owner_count": evidence.owner_count,
        "alias_count": len(evidence.aliases) + len(evidence.non_editable_aliases),
        "admin_role_assignment_count": evidence.admin_role_assignment_count,
        "parent_group_count": evidence.parent_group_count,
        "refusal_codes": sorted(refusal.code for refusal in evidence.refusals),
        "deletable": evidence.deletable,
    }


def _base_metadata(group_google_id: str) -> dict[str, object]:
    return {"group_operation": "group_delete", "group_google_id": group_google_id[:255]}


def _record_rejection(
    db: Session,
    current_user: Any,
    organization: Any,
    action: str,
    group_google_id: str,
    error: GoogleWorkspaceError,
) -> None:
    record_audit_event(
        db=db,
        actor=current_user,
        action=action,
        object_type=OBJECT_TYPE,
        object_id=group_google_id,
        customer_id=organization.customer_id,
        outcome=_outcome_for(error),
        reason=error.code.value,
        metadata=mutation_audit_metadata(_base_metadata(group_google_id)),
    )


@group_delete_router.post(
    f"{DELETE_PREFIX}/check", response_model=GroupDeleteCheckRead, tags=["google-workspace"]
)
def check_google_workspace_group_delete(
    organization_id: UUID,
    payload: GroupDeleteCheckRequest,
    response: Response,
    db: DbSession,
    current_user: CurrentUser,
) -> GroupDeleteCheckRead:
    """Read-only deletion evidence for one group; stores nothing and approves nothing."""

    no_store(response)
    organization = get_organization_or_404(db, organization_id)
    action = "google_workspace.group_change.delete_checked"
    require_groups_admin(db=db, current_user=current_user, organization=organization, action=action)
    try:
        result = GoogleWorkspaceGroupDeleteService.from_settings(db).check_delete(
            actor=current_user,
            organization_id=organization.id,
            group_google_id=payload.group_google_id,
        )
    except GoogleWorkspaceError as error:
        _record_rejection(db, current_user, organization, action, payload.group_google_id, error)
        raise group_change_http_error(error) from None
    record_audit_event(
        db=db,
        actor=current_user,
        action=action,
        object_type=OBJECT_TYPE,
        object_id=result.evidence.group_google_id,
        customer_id=organization.customer_id,
        metadata=mutation_audit_metadata(
            {**_base_metadata(payload.group_google_id), **_evidence_metadata(result.evidence)}
        ),
    )
    return GroupDeleteCheckRead(
        evidence=_evidence_read(result.evidence),
        typed_confirmation=result.typed_confirmation,
        known_limitations=result.known_limitations,
    )


@group_delete_router.post(
    f"{DELETE_PREFIX}/reauthenticate",
    response_model=GroupChangeReauthenticateRead,
    tags=["google-workspace"],
)
def reauthenticate_google_workspace_group_delete(
    organization_id: UUID,
    payload: GroupDeleteReauthenticateRequest,
    response: Response,
    db: DbSession,
    current_user: CurrentUser,
    session_binding: CurrentSessionBinding,
) -> GroupChangeReauthenticateRead:
    no_store(response)
    organization = get_organization_or_404(db, organization_id)
    action = "google_workspace.group_change.delete_reauthenticated"
    require_groups_admin(db=db, current_user=current_user, organization=organization, action=action)
    try:
        result = GoogleWorkspaceGroupDeleteService.from_settings(db).reauthenticate_delete(
            actor=current_user,
            organization_id=organization.id,
            group_google_id=payload.group_google_id,
            password=payload.password.get_secret_value(),
            session_binding=session_binding,
        )
    except GoogleWorkspaceError as error:
        record_audit_event(
            db=db,
            actor=current_user,
            action=action,
            object_type=OBJECT_TYPE,
            object_id=payload.group_google_id,
            customer_id=organization.customer_id,
            outcome="rejected",
            reason=error.code.value,
            metadata=mutation_audit_metadata(_base_metadata(payload.group_google_id)),
        )
        raise group_change_http_error(error) from None
    record_audit_event(
        db=db,
        actor=current_user,
        action=action,
        object_type=OBJECT_TYPE,
        object_id=payload.group_google_id,
        customer_id=organization.customer_id,
        metadata=mutation_audit_metadata(
            {**_base_metadata(payload.group_google_id), "recent_reauthentication": True}
        ),
    )
    return GroupChangeReauthenticateRead(**result.__dict__)


@group_delete_router.post(
    f"{DELETE_PREFIX}/preview", response_model=GroupDeletePreviewRead, tags=["google-workspace"]
)
def preview_google_workspace_group_delete(
    organization_id: UUID,
    payload: GroupDeletePreviewRequest,
    response: Response,
    db: DbSession,
    current_user: CurrentUser,
    session_binding: CurrentSessionBinding,
) -> GroupDeletePreviewRead:
    no_store(response)
    organization = get_organization_or_404(db, organization_id)
    action = "google_workspace.group_change.delete_previewed"
    require_groups_admin(db=db, current_user=current_user, organization=organization, action=action)
    try:
        result = GoogleWorkspaceGroupDeleteService.from_settings(db).preview_delete(
            actor=current_user,
            organization_id=organization.id,
            group_google_id=payload.group_google_id,
            reauthentication_token=payload.reauthentication_token,
            session_binding=session_binding,
        )
    except GoogleWorkspaceError as error:
        _record_rejection(db, current_user, organization, action, payload.group_google_id, error)
        raise group_change_http_error(error) from None
    record_audit_event(
        db=db,
        actor=current_user,
        action=action,
        object_type=OBJECT_TYPE,
        object_id=result.evidence.group_google_id,
        customer_id=organization.customer_id,
        metadata=mutation_audit_metadata(
            {
                **_base_metadata(payload.group_google_id),
                **_evidence_metadata(result.evidence),
                "recent_reauthentication": True,
            }
        ),
    )
    return GroupDeletePreviewRead(
        evidence=_evidence_read(result.evidence),
        typed_confirmation=result.typed_confirmation,
        confirmation_token=result.confirmation_token,
        expires_at=result.expires_at,
        effect=result.effect,
        known_limitations=result.known_limitations,
    )


@group_delete_router.post(
    f"{DELETE_PREFIX}/execute", response_model=GroupDeleteRead, tags=["google-workspace"]
)
def execute_google_workspace_group_delete(
    organization_id: UUID,
    payload: GroupDeleteExecuteRequest,
    response: Response,
    db: DbSession,
    current_user: CurrentUser,
    session_binding: CurrentSessionBinding,
) -> GroupDeleteRead:
    no_store(response)
    organization = get_organization_or_404(db, organization_id)
    action = "google_workspace.group_change.deleted"
    require_groups_admin(db=db, current_user=current_user, organization=organization, action=action)
    try:
        result = GoogleWorkspaceGroupDeleteService.from_settings(db).execute_delete(
            actor=current_user,
            organization_id=organization.id,
            group_google_id=payload.group_google_id,
            confirmation_token=payload.confirmation_token,
            typed_confirmation=payload.typed_confirmation,
            session_binding=session_binding,
        )
    except GoogleWorkspaceError as error:
        _record_execute_failure(
            db,
            current_user,
            organization,
            action,
            payload,
            error,
            _base_metadata(payload.group_google_id),
        )
        raise group_change_http_error(error, extra_detail=_ambiguous_detail(error)) from None
    record_audit_event(
        db=db,
        actor=current_user,
        action=action,
        object_type=OBJECT_TYPE,
        object_id=result.group_google_id,
        customer_id=organization.customer_id,
        metadata=mutation_audit_metadata(
            {
                **_base_metadata(payload.group_google_id),
                "group_email": result.primary_email,
                "outcome": result.outcome,
                "confirmation_consumed": True,
            }
        ),
    )
    return GroupDeleteRead(**result.__dict__)
