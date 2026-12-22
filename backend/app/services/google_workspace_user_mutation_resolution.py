"""Privileged, read-only resolution of a stuck user-lifecycle confirmation (GW-006.3 review fix).

Delete, restore and password reset/change-required share the per-target
``google_workspace_user_update_confirmations`` row. An ``unknown`` outcome (or an ``executing``
row past the execution lease) keeps that target exclusive, and normally only the original actor,
holding the in-memory confirmation token, can reconcile it. If that actor is gone, the target would
stay blocked indefinitely.

This service lets a WGASuite ``platform_admin`` close such a row by its correlation ID (the
confirmation ID returned with every ambiguous result), within the tenant they are authorized for,
without the token:

* delete: one fresh read-only observation (``users.get`` + exact deleted-user lookup); not active
  -> ``reconciled``, still active -> ``failed``;
* restore: the same observation; active -> ``reconciled``, otherwise -> ``failed``;
* password reset / change-required: no observation is attempted (a reset is not observable through
  Directory data and the requested flag is only stored as a digest); the row is closed as an
  acknowledged unknown (``reconciled``), exactly like the password family's own acknowledgement.

It never sends a Google write, never retries the original request and never claims causation. The
password service itself is not modified.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.deps import is_platform_admin
from app.connectors.google_workspace_errors import GoogleWorkspaceError, GoogleWorkspaceErrorCode
from app.core.config import Settings, get_settings
from app.models import GoogleWorkspaceUserUpdateConfirmation, User
from app.services.google_workspace_user_delete import GoogleWorkspaceUserDeleteService
from app.services.google_workspace_user_lifecycle import (
    authorize_locally,
    confirmation_is_unresolved,
    finalize_unresolved_confirmation,
)
from app.services.google_workspace_user_undelete import GoogleWorkspaceUserUndeleteService

RESOLVABLE_OPERATIONS = (
    "user_delete",
    "user_undelete",
    "password_reset",
    "password_change_required",
)
TYPED_ACKNOWLEDGEMENT = "ACKNOWLEDGE UNKNOWN"
ResolvableOperation = Literal[
    "user_delete", "user_undelete", "password_reset", "password_change_required"
]
Resolution = Literal[
    "observed_target_state", "observed_not_applied", "acknowledged_without_observation"
]


@dataclass(frozen=True)
class UserMutationResolutionResult:
    correlation_id: str
    operation: ResolvableOperation
    target_google_id: str
    previous_status: Literal["unknown", "executing"]
    observed_state: Literal["deleted", "active", "not_found"] | None
    final_status: Literal["reconciled", "failed"]
    resolution: Resolution
    resolved_by_original_actor: bool
    message: str


class GoogleWorkspaceUserMutationResolutionService:
    def __init__(
        self,
        db: Session,
        settings: Settings,
        delete_service: GoogleWorkspaceUserDeleteService,
        undelete_service: GoogleWorkspaceUserUndeleteService,
    ) -> None:
        self.db = db
        self.settings = settings
        self.delete_service = delete_service
        self.undelete_service = undelete_service

    @classmethod
    def from_settings(cls, db: Session) -> GoogleWorkspaceUserMutationResolutionService:
        return cls(
            db,
            get_settings(),
            GoogleWorkspaceUserDeleteService.from_settings(db),
            GoogleWorkspaceUserUndeleteService.from_settings(db),
        )

    def resolve(
        self,
        *,
        actor: User,
        organization_id: UUID,
        correlation_id: UUID,
        typed_acknowledgement: str,
    ) -> UserMutationResolutionResult:
        # Tenant scope (customer-admin access, recovery lockdown) first, then the highest role.
        authorize_locally(self.db, self.settings, actor, organization_id)
        if not is_platform_admin(actor):
            raise GoogleWorkspaceError(
                GoogleWorkspaceErrorCode.GOOGLE_USER_MUTATION_RESOLUTION_PLATFORM_ADMIN_REQUIRED
            )
        if typed_acknowledgement != TYPED_ACKNOWLEDGEMENT:
            raise GoogleWorkspaceError(
                GoogleWorkspaceErrorCode.GOOGLE_USER_MUTATION_RESOLUTION_NOT_AVAILABLE
            )
        confirmation = self.db.scalar(
            select(GoogleWorkspaceUserUpdateConfirmation).where(
                GoogleWorkspaceUserUpdateConfirmation.id == correlation_id,
                GoogleWorkspaceUserUpdateConfirmation.organization_id == organization_id,
                GoogleWorkspaceUserUpdateConfirmation.operation.in_(RESOLVABLE_OPERATIONS),
            )
        )
        if confirmation is None or not confirmation_is_unresolved(
            confirmation.status, confirmation.consumed_at
        ):
            raise GoogleWorkspaceError(
                GoogleWorkspaceErrorCode.GOOGLE_USER_MUTATION_RESOLUTION_NOT_AVAILABLE
            )
        # The attempt this resolution concludes: the update below only applies to this exact
        # attempt, so a newer preview that re-issued the row is never closed by this call.
        attempt_digest = confirmation.token_digest
        previous_status: Literal["unknown", "executing"] = (
            "unknown" if confirmation.status == "unknown" else "executing"
        )
        operation: ResolvableOperation = confirmation.operation  # type: ignore[assignment]
        observed: Literal["deleted", "active", "not_found"] | None = None
        if operation == "user_delete":
            observed = self.delete_service.observe(actor, organization_id, confirmation)
            reached = observed != "active"
        elif operation == "user_undelete":
            observed, _ = self.undelete_service.observe(actor, organization_id, confirmation)
            reached = observed == "active"
        else:
            reached = True
        final_status: Literal["reconciled", "failed"] = "reconciled" if reached else "failed"
        # Compare-and-set: a concurrent reconcile/resolution, or a row that changed meanwhile,
        # wins and this call reports that nothing was resolved.
        if not finalize_unresolved_confirmation(
            self.db, confirmation.id, final_status, token_digest=attempt_digest
        ):
            raise GoogleWorkspaceError(
                GoogleWorkspaceErrorCode.GOOGLE_USER_MUTATION_RESOLUTION_NOT_AVAILABLE
            )
        resolution: Resolution
        if observed is None:
            resolution = "acknowledged_without_observation"
            message = (
                "The unresolved password change was closed without observing or claiming success. "
                "Any later change requires new authorization, reauthentication and confirmation."
            )
        elif reached:
            resolution = "observed_target_state"
            message = (
                "Google now shows the requested account state, but the original request cannot be "
                "conclusively attributed to WGASuite. The confirmation is closed as reconciled."
            )
        else:
            resolution = "observed_not_applied"
            message = (
                "Google does not show the requested account state. The confirmation is closed as "
                "failed and nothing was retried; start a new review if the change is still needed."
            )
        return UserMutationResolutionResult(
            correlation_id=str(confirmation.id),
            operation=operation,
            target_google_id=confirmation.target_google_id,
            previous_status=previous_status,
            observed_state=observed,
            final_status=final_status,
            resolution=resolution,
            resolved_by_original_actor=confirmation.actor_user_id == actor.id,
            message=message,
        )
