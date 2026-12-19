"""Shared, deliberately small guards for GW-006.3 destructive user-lifecycle workflows.

Delete and restore remain separate services with separate reauthentication purposes, separate
confirmation operations, separate typed confirmations and separate endpoints. This module only
holds the invariant-preserving primitives both need so they cannot drift apart:

* WGASuite password reauthentication grants bound to actor, exact bearer session, tenant,
  connector id + configuration revision, immutable target and one operation/purpose;
* verified delegated-administrator privilege evaluation from Google role evidence;
* canonical JSON digests for intent and state fingerprints.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Iterable
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

from sqlalchemy import and_, or_, select, update
from sqlalchemy.orm import Session

from app.api.deps import user_can_admin_customer
from app.connectors.google_workspace_errors import GoogleWorkspaceError, GoogleWorkspaceErrorCode
from app.connectors.google_workspace_recovery import require_google_workspace_recovery_unlocked
from app.core.config import Settings
from app.models import (
    ConnectorConfig,
    GoogleWorkspaceUserUpdateConfirmation,
    Organization,
    User,
    WorkspaceTenantReauthenticationGrant,
)
from app.services.google_workspace_admin_roles import WorkspaceUserRoleAssignmentInventory
from app.services.google_workspace_mutation_safety import (
    CONFIRMATION_LIFETIME,
    aware_utc,
    confirmation_token_digest,
    issue_confirmation,
)

DELETE_REAUTH_PURPOSE = "google_workspace_user_delete"
UNDELETE_REAUTH_PURPOSE = "google_workspace_user_undelete"
# A confirmation that has been ``executing`` for longer than this lease can no longer belong to a
# live request (one Google write with a bounded client timeout), so it is treated like an
# ``unknown`` outcome: reconcilable read-only, never retried.
EXECUTION_LEASE = 2 * CONFIRMATION_LIFETIME


def confirmation_is_unresolved(
    status: str, consumed_at: datetime | None, *, now: datetime | None = None
) -> bool:
    """``unknown``, or ``executing`` past the execution lease (an interrupted request)."""

    if status == "unknown":
        return True
    if status != "executing" or consumed_at is None:
        return False
    return aware_utc(consumed_at) + EXECUTION_LEASE <= aware_utc(now or datetime.now(UTC))


def finalize_unresolved_confirmation(
    db: Session,
    confirmation_id: UUID,
    final_status: str,
    *,
    now: datetime | None = None,
) -> bool:
    """Atomically close an unresolved user-update confirmation after a read-only observation.

    Compare-and-set: only an ``unknown`` row, or an ``executing`` row past the lease, moves to
    ``reconciled`` (target state observed) or ``failed`` (target state not reached). A concurrent
    resolver, or a request that is still within its lease, leaves the row untouched.
    """

    if final_status not in {"reconciled", "failed"}:
        raise ValueError("unresolved confirmations close as reconciled or failed")
    model = GoogleWorkspaceUserUpdateConfirmation
    cutoff = aware_utc(now or datetime.now(UTC)) - EXECUTION_LEASE
    updated_id = db.execute(
        update(model)
        .where(
            model.id == confirmation_id,
            or_(
                model.status == "unknown",
                and_(model.status == "executing", model.consumed_at <= cutoff),
            ),
        )
        .values(status=final_status)
        .returning(model.id)
        .execution_options(synchronize_session=False)
    ).scalar_one_or_none()
    db.commit()
    return updated_id is not None


def canonical_digest(value: dict[str, Any]) -> str:
    return hashlib.sha256(
        json.dumps(value, separators=(",", ":"), sort_keys=True).encode("utf-8")
    ).hexdigest()


def authorize_locally(
    db: Session, settings: Settings, actor: User, organization_id: UUID
) -> Organization:
    """Fail closed on recovery lockdown and customer-admin scope before any Google client."""

    require_google_workspace_recovery_unlocked(settings)
    organization = db.get(Organization, organization_id)
    if organization is None:
        raise GoogleWorkspaceError(GoogleWorkspaceErrorCode.ORGANIZATION_NOT_FOUND)
    if organization.customer_id is None or not user_can_admin_customer(
        actor, organization.customer_id
    ):
        raise GoogleWorkspaceError(GoogleWorkspaceErrorCode.ORGANIZATION_ACCESS_DENIED)
    return organization


def tenant_connector(db: Session, organization_id: UUID) -> ConnectorConfig:
    connector = db.scalar(
        select(ConnectorConfig).where(
            ConnectorConfig.organization_id == organization_id,
            ConnectorConfig.connector_type == "google_workspace",
        )
    )
    if connector is None or not connector.admin_subject_email:
        raise GoogleWorkspaceError(GoogleWorkspaceErrorCode.CONNECTOR_NOT_CONFIGURED)
    return connector


def granted_customer_privileges(
    inventory: WorkspaceUserRoleAssignmentInventory, required: Iterable[str]
) -> tuple[set[str], bool]:
    """Return verified customer-scoped privileges and whether a super-admin role is assigned."""

    required_set = set(required)
    granted: set[str] = set()
    super_admin_role = False
    for assignment in inventory.assignments:
        if assignment.assignment.scope_type != "CUSTOMER" or assignment.role is None:
            continue
        if assignment.role.is_super_admin_role:
            super_admin_role = True
            granted.update(required_set)
        granted.update(privilege.privilege_name for privilege in assignment.role.privileges)
    return granted, super_admin_role


def issue_reauthentication_grant(
    db: Session,
    settings: Settings,
    *,
    actor: User,
    purpose: str,
    operation: str,
    organization: Organization,
    connector: ConnectorConfig,
    target_google_id: str,
    session_binding: str,
) -> tuple[str, datetime]:
    token = issue_confirmation().token
    now = datetime.now(UTC)
    grant = WorkspaceTenantReauthenticationGrant(
        actor_user_id=actor.id,
        purpose=purpose,
        customer_id=organization.customer_id,
        organization_id=organization.id,
        connector_config_id=connector.id,
        connector_config_revision=connector.connection_config_revision,
        target_google_id=target_google_id,
        operation=operation,
        session_binding_digest=session_binding,
        token_digest=confirmation_token_digest(token),
        created_at=now,
        expires_at=now
        + timedelta(minutes=settings.workspace_tenant_removal_reauthentication_minutes),
    )
    db.add(grant)
    db.commit()
    return token, grant.expires_at


def consume_reauthentication_grant(
    db: Session,
    *,
    actor: User,
    purpose: str,
    operation: str,
    organization: Organization,
    connector: ConnectorConfig,
    target_google_id: str,
    token: str,
    session_binding: str,
    error_code: GoogleWorkspaceErrorCode,
) -> WorkspaceTenantReauthenticationGrant:
    """Consume one grant only when every binding matches; a mismatch never reveals which."""

    now = datetime.now(UTC)
    grant = db.scalar(
        select(WorkspaceTenantReauthenticationGrant)
        .where(
            WorkspaceTenantReauthenticationGrant.token_digest == confirmation_token_digest(token)
        )
        .with_for_update()
    )
    if (
        grant is None
        or grant.actor_user_id != actor.id
        or grant.purpose != purpose
        or grant.customer_id != organization.customer_id
        or grant.organization_id != organization.id
        or grant.connector_config_id != connector.id
        or grant.connector_config_revision != connector.connection_config_revision
        or grant.target_google_id != target_google_id
        or grant.operation != operation
        or grant.session_binding_digest != session_binding
        or grant.consumed_at is not None
        or _aware(grant.expires_at) <= now
    ):
        raise GoogleWorkspaceError(error_code)
    grant.consumed_at = now
    return grant


def _aware(value: datetime) -> datetime:
    return value if value.tzinfo is not None else value.replace(tzinfo=UTC)
