"""Read-only resolution of a stuck user change by correlation ID (customer administrator).

A suspend, reactivate, OU move, profile update, rename or user-alias change whose Google outcome
is ``unknown`` (or whose request died while ``executing``) keeps the whole user locked for every
other user workflow. The token-bound reconcile of the original actor only covers part of that:
it needs the in-memory token, and for status and move it stops after five minutes. A new preview
of the same change does not help either once Google did apply it ("already suspended").

This service closes such a row after one fresh read-only observation, for any customer
administrator of the tenant, without the token and regardless of the confirmation window. It
never sends a Google write, never retries and never claims that WGASuite caused what it observed.

What an observation concludes:

* requested state visible -> ``reconciled`` (``observed_unattributed``), at any age: a late write
  could only set the same state again;
* previous state -> ``failed`` (``observed_not_applied``); another state, or the user no longer
  exists -> ``failed`` (``observed_not_visible``: the change may have been applied earlier and
  overtaken since, so "not applied" is not claimed). Both only once ``EXECUTION_LEASE`` has
  passed since the write was submitted; until then Google may still apply it ("too early");
* profile update whose user record changed since the preview -> ``reconciled``
  (``acknowledged_not_comparable``) after the same age: only a digest of the requested values is
  stored, so WGASuite says that it cannot compare them.

"The user no longer exists" is only believed from a delegated administrator of the same Google
customer who may read all users; a restricted or foreign administrator proves nothing.

Delete, restore and password rows stay with the platform-administrator resolver in
``google_workspace_user_mutation_resolution``.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Literal
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.connectors.google_workspace_errors import GoogleWorkspaceError, GoogleWorkspaceErrorCode
from app.core.config import Settings, get_settings
from app.models import (
    GoogleWorkspaceUserOrgUnitConfirmation,
    GoogleWorkspaceUserStatusConfirmation,
    GoogleWorkspaceUserUpdateConfirmation,
    User,
)
from app.services.google_workspace_mutation_safety import (
    conclude_unresolved_confirmation,
    confirmation_is_unresolved,
    execution_lease_expired,
)
from app.services.google_workspace_privilege_preflight import (
    UserRoleAssignmentReader,
    require_customer_privileges,
)
from app.services.google_workspace_user_alias import GoogleWorkspaceUserAliasService
from app.services.google_workspace_user_lifecycle import authorize_locally, tenant_connector
from app.services.google_workspace_user_lookup import (
    GoogleWorkspaceUserLookup,
    GoogleWorkspaceUserLookupResult,
)
from app.services.google_workspace_user_update import GoogleWorkspaceUserUpdateService

TYPED_ACKNOWLEDGEMENT = "ACKNOWLEDGE UNKNOWN"
USER_READ_PRIVILEGES = frozenset({"USERS_RETRIEVE"})
UPDATE_OPERATIONS = (
    "profile_update",
    "primary_email_rename",
    "user_alias_add",
    "user_alias_remove",
)

UserChangeOperation = Literal[
    "suspend",
    "reactivate",
    "user_orgunit_move",
    "profile_update",
    "primary_email_rename",
    "user_alias_add",
    "user_alias_remove",
]
ObservedState = Literal[
    "requested_state", "previous_state", "other_state", "user_absent", "not_comparable"
]
ResolutionStatus = Literal[
    "observed_unattributed",
    "observed_not_applied",
    "observed_not_visible",
    "acknowledged_not_comparable",
]


@dataclass(frozen=True)
class UserChangeResolutionResult:
    correlation_id: str
    operation: UserChangeOperation
    target_google_id: str
    target_primary_email: str
    status: ResolutionStatus
    observed_state: ObservedState
    previous_status: Literal["unknown", "executing"]
    resolved_by_original_actor: bool
    message: str


@dataclass(frozen=True)
class _Observation:
    state: ObservedState
    # What Google shows, as a clause that completes "Google now shows ...".
    shown: str


class GoogleWorkspaceUserChangeResolutionService:
    def __init__(
        self,
        db: Session,
        settings: Settings,
        user_lookup: GoogleWorkspaceUserLookup,
        admin_roles: UserRoleAssignmentReader | None,
        update_service: GoogleWorkspaceUserUpdateService,
        alias_service: GoogleWorkspaceUserAliasService,
    ) -> None:
        self.db = db
        self.settings = settings
        self.user_lookup = user_lookup
        self.admin_roles = admin_roles
        self.update_service = update_service
        self.alias_service = alias_service

    @classmethod
    def from_settings(cls, db: Session) -> GoogleWorkspaceUserChangeResolutionService:
        alias_service = GoogleWorkspaceUserAliasService.from_settings(db)
        update_service = alias_service.update_service
        return cls(
            db,
            get_settings(),
            update_service.user_lookup,
            update_service.admin_roles,
            update_service,
            alias_service,
        )

    def resolve_unknown(
        self,
        *,
        actor: User,
        organization_id: UUID,
        correlation_id: UUID,
        typed_acknowledgement: str,
    ) -> UserChangeResolutionResult:
        """Any customer administrator: close one unresolved user change after one fresh read."""

        organization = authorize_locally(self.db, self.settings, actor, organization_id)
        if typed_acknowledgement != TYPED_ACKNOWLEDGEMENT:
            raise GoogleWorkspaceError(
                GoogleWorkspaceErrorCode.USER_CHANGE_RESOLUTION_NOT_AVAILABLE
            )
        found = self._find(organization_id, correlation_id)
        if found is None or found[1].status not in {"unknown", "executing"}:
            raise GoogleWorkspaceError(
                GoogleWorkspaceErrorCode.USER_CHANGE_RESOLUTION_NOT_AVAILABLE
            )
        model, confirmation = found
        if not confirmation_is_unresolved(confirmation.status, confirmation.consumed_at):
            raise GoogleWorkspaceError(
                GoogleWorkspaceErrorCode.USER_CHANGE_RESOLUTION_IN_PROGRESS
            )
        # Bind the conclusion to the attempt read and checked here.
        attempt_digest = confirmation.token_digest
        previous: Literal["unknown", "executing"] = (
            "unknown" if confirmation.status == "unknown" else "executing"
        )
        # Same connector record, not the same revision: a configuration change must not strand
        # an unknown outcome.
        connector = tenant_connector(self.db, organization_id)
        if (
            organization.customer_id != confirmation.customer_id
            or connector.id != confirmation.connector_config_id
        ):
            raise GoogleWorkspaceError(
                GoogleWorkspaceErrorCode.USER_CHANGE_RESOLUTION_CONNECTION_CHANGED
            )
        observation = self._observe(actor, organization_id, confirmation)
        settled = execution_lease_expired(confirmation.consumed_at or confirmation.expires_at)
        if observation.state != "requested_state" and not settled:
            raise GoogleWorkspaceError(GoogleWorkspaceErrorCode.USER_CHANGE_RESOLUTION_TOO_EARLY)
        status, message = self._conclusion(observation)
        result = UserChangeResolutionResult(
            correlation_id=str(confirmation.id),
            operation=self._operation(confirmation),
            target_google_id=confirmation.target_google_id,
            target_primary_email=self._email(confirmation),
            status=status,
            observed_state=observation.state,
            previous_status=previous,
            resolved_by_original_actor=confirmation.actor_user_id == actor.id,
            message=message,
        )
        # Compare-and-set: a concurrent reconcile or resolution, or a new preview that re-issued
        # the row, wins and this call reports that nothing was resolved.
        if not conclude_unresolved_confirmation(
            self.db,
            model,
            confirmation.id,
            "failed"
            if status in {"observed_not_applied", "observed_not_visible"}
            else "reconciled",
            token_digest=attempt_digest,
        ):
            raise GoogleWorkspaceError(
                GoogleWorkspaceErrorCode.USER_CHANGE_RESOLUTION_NOT_AVAILABLE
            )
        return result

    def _find(self, organization_id: UUID, correlation_id: UUID) -> tuple[type[Any], Any] | None:
        models: tuple[type[Any], ...] = (
            GoogleWorkspaceUserStatusConfirmation,
            GoogleWorkspaceUserOrgUnitConfirmation,
            GoogleWorkspaceUserUpdateConfirmation,
        )
        for model in models:
            statement = select(model).where(
                model.id == correlation_id, model.organization_id == organization_id
            )
            if model is GoogleWorkspaceUserUpdateConfirmation:
                statement = statement.where(model.operation.in_(UPDATE_OPERATIONS))
            row = self.db.scalar(statement)
            if row is not None:
                return model, row
        return None

    @staticmethod
    def _operation(confirmation: Any) -> UserChangeOperation:
        if isinstance(confirmation, GoogleWorkspaceUserOrgUnitConfirmation):
            return "user_orgunit_move"
        return confirmation.operation

    @staticmethod
    def _email(confirmation: Any) -> str:
        if isinstance(confirmation, GoogleWorkspaceUserUpdateConfirmation):
            return confirmation.expected_primary_email
        return confirmation.target_primary_email

    # Observation (read-only) ----------------------------------------------------------------

    def _observe(self, actor: User, organization_id: UUID, confirmation: Any) -> _Observation:
        """Compare what Google shows now with the approved change; any other error raises.

        Deliberately no eligibility policy: a user who became an administrator or was archived in
        the meantime must still be observable, or the row could never be closed.
        """

        try:
            user = self.user_lookup.lookup_by_id(
                actor=actor,
                organization_id=organization_id,
                user_id=confirmation.target_google_id,
            )
        except GoogleWorkspaceError as error:
            if error.code != GoogleWorkspaceErrorCode.GOOGLE_USER_NOT_FOUND:
                raise
            self._require_absence_proof(actor, organization_id, confirmation)
            return _Observation("user_absent", "no active user with this ID")
        if user.customer_id != confirmation.google_customer_id:
            raise GoogleWorkspaceError(GoogleWorkspaceErrorCode.GOOGLE_TENANT_MISMATCH)
        if user.deletion_time is not None:
            return _Observation("user_absent", "no active user with this ID")
        if isinstance(confirmation, GoogleWorkspaceUserStatusConfirmation):
            return _Observation(
                "requested_state"
                if user.suspended == confirmation.requested_suspended
                else "previous_state",
                "the user as suspended" if user.suspended else "the user as active",
            )
        if isinstance(confirmation, GoogleWorkspaceUserOrgUnitConfirmation):
            return self._compare(
                user.org_unit_path,
                confirmation.destination_path,
                confirmation.expected_source_path,
                "the user in",
            )
        return self._observe_update(actor, organization_id, confirmation, user)

    def _observe_update(
        self,
        actor: User,
        organization_id: UUID,
        confirmation: GoogleWorkspaceUserUpdateConfirmation,
        user: GoogleWorkspaceUserLookupResult,
    ) -> _Observation:
        if confirmation.operation == "primary_email_rename":
            return self._compare(
                user.primary_email.casefold(),
                confirmation.destination_email_key,
                confirmation.expected_primary_email.casefold(),
                "the primary address",
            )
        if confirmation.operation == "profile_update":
            raw = self.update_service._read_raw(actor, organization_id, user.id)
            if self.update_service._state_fingerprint(raw) == confirmation.state_fingerprint:
                return _Observation("previous_state", "the user record exactly as it was before")
            return _Observation("not_comparable", "a user record that changed since the review")
        aliases = self.alias_service._read_editable_aliases(
            actor, organization_id, user, verify_projection=False
        )
        present = confirmation.destination_email_key in aliases
        return _Observation(
            "requested_state"
            if present == (confirmation.operation == "user_alias_add")
            else "previous_state",
            "the alias on this user" if present else "no such editable alias on this user",
        )

    @staticmethod
    def _compare(
        observed: str | None, requested: str | None, previous: str, noun: str
    ) -> _Observation:
        if not observed or not requested:
            raise GoogleWorkspaceError(GoogleWorkspaceErrorCode.GOOGLE_API_ERROR)
        state: ObservedState = (
            "requested_state"
            if observed == requested
            else "previous_state"
            if observed == previous
            else "other_state"
        )
        return _Observation(state, f"{noun} {observed}")

    def _require_absence_proof(
        self, actor: User, organization_id: UUID, confirmation: Any
    ) -> None:
        connector = tenant_connector(self.db, organization_id)
        assert connector.admin_subject_email is not None
        administrator = self.user_lookup.lookup(
            actor=actor, organization_id=organization_id, email=connector.admin_subject_email
        )
        if administrator.customer_id != confirmation.google_customer_id:
            raise GoogleWorkspaceError(GoogleWorkspaceErrorCode.GOOGLE_TENANT_MISMATCH)
        require_customer_privileges(
            self.admin_roles,
            actor=actor,
            organization_id=organization_id,
            administrator_id=administrator.id,
            required=USER_READ_PRIVILEGES,
            error_code=GoogleWorkspaceErrorCode.USER_CHANGE_RESOLUTION_PRIVILEGE_REQUIRED,
        )

    @staticmethod
    def _conclusion(observation: _Observation) -> tuple[ResolutionStatus, str]:
        shown = f"Google now shows {observation.shown}"
        if observation.state == "requested_state":
            return "observed_unattributed", (
                f"{shown}, which is the requested state, but the uncertain request cannot be "
                "conclusively attributed to WGASuite. The change is closed; nothing was sent "
                "again."
            )
        if observation.state == "not_comparable":
            return "acknowledged_not_comparable", (
                f"{shown}. WGASuite does not store the requested values, so it cannot tell "
                "whether this change was applied. The change is closed; check the profile before "
                "a new update."
            )
        if observation.state in {"other_state", "user_absent"}:
            return "observed_not_visible", (
                f"{shown}. The requested state is not visible now; it may have been applied "
                "earlier. The change is closed; nothing was sent again. Start a new review if it "
                "is still needed."
            )
        return "observed_not_applied", (
            f"{shown}, which is not the requested state. The uncertain change is recorded as not "
            "applied; nothing was sent again. Start a new review if it is still needed."
        )
