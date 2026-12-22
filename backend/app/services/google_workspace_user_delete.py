"""GW-006.3 guarded deletion of one eligible standard Directory user.

Contract: customer-administrator scope, recent WGASuite reauthentication bound to the exact
session/tenant/connector revision/target, verified ``USERS_DELETE`` privilege evidence, the shared
protected-standard-user policy, an explicit data-impact acknowledgement, a typed confirmation, a
digest-only single-use confirmation and exactly one ``users.delete`` with retries disabled.
Ambiguous results stay ``unknown`` and are only observed through bounded read-only reconciliation.
"""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Literal
from uuid import UUID

from googleapiclient.errors import HttpError
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.connectors.google_workspace_credentials import DIRECTORY_USER_WRITE_SCOPE
from app.connectors.google_workspace_errors import (
    GoogleWorkspaceError,
    GoogleWorkspaceErrorCode,
    map_google_api_error,
)
from app.core.config import Settings, get_settings
from app.models import (
    ConnectorConfig,
    GoogleWorkspaceUserUpdateConfirmation,
    Organization,
    User,
    WorkspaceTenantReauthenticationGrant,
)
from app.services.google_workspace_deleted_users import (
    RESTORE_WINDOW_NOTICE,
    GoogleWorkspaceDeletedUsers,
)
from app.services.google_workspace_mutation_safety import (
    RECONCILIATION_REQUEST_TIMEOUT_SECONDS,
    BoundedReconciliationWindow,
    ConfirmationReissueConflict,
    acquire_mutation_claim_lock,
    confirmation_blocks_new_preview,
    confirmation_is_expired,
    confirmation_token_digest,
    conflicting_user_mutation_exists,
    consume_confirmation,
    is_ambiguous_mutation_error,
    issue_confirmation,
    reissue_confirmation,
    set_confirmation_status,
)
from app.services.google_workspace_privilege_preflight import require_customer_privileges
from app.services.google_workspace_user_lifecycle import (
    DELETE_REAUTH_PURPOSE,
    authorize_locally,
    canonical_digest,
    confirmation_is_unresolved,
    consume_reauthentication_grant,
    finalize_unresolved_confirmation,
    issue_reauthentication_grant,
)
from app.services.google_workspace_user_lookup import GoogleWorkspaceUserLookupResult
from app.services.google_workspace_user_update import GoogleWorkspaceUserUpdateService
from app.services.passwords import verify_password

logger = logging.getLogger(__name__)
OPERATION = "user_delete"
DeleteReason = Literal[
    "offboarding", "duplicate_account", "security_incident", "test_account_cleanup"
]
REASONS = frozenset(
    {"offboarding", "duplicate_account", "security_incident", "test_account_cleanup"}
)
REQUIRED_PRIVILEGES = frozenset({"USERS_DELETE", "USERS_RETRIEVE"})
DELETE_IMPACT_WARNINGS = (
    "Google deletes the account and its sign-in. Gmail, Calendar and other service data owned by "
    "the user can be deleted with it.",
    "Drive files and other content the user owns are not transferred by WGASuite. Transfer or "
    "export required data before deleting; data transfer is an operator-owned prerequisite.",
    "Aliases and direct group memberships of the account are removed, and an assigned license can "
    "be released or reassigned by Google.",
    "Shared resources, delegated mailboxes, calendars and third-party apps that depend on this "
    "account can stop working.",
    RESTORE_WINDOW_NOTICE,
)


@dataclass(frozen=True)
class UserDeleteReauthenticationResult:
    reauthentication_token: str
    expires_at: datetime


@dataclass(frozen=True)
class UserDeletePreview:
    target_google_id: str
    primary_email: str
    full_name: str | None
    org_unit_path: str | None
    suspended: bool
    alias_count: int
    last_login_time: datetime | None
    reason: DeleteReason
    typed_confirmation: str
    confirmation_token: str
    expires_at: datetime
    effect: str
    impact_warnings: list[str] = field(default_factory=lambda: list(DELETE_IMPACT_WARNINGS))


@dataclass(frozen=True)
class UserDeleteResult:
    target_google_id: str
    primary_email: str
    outcome: Literal["deleted"]
    message: str


@dataclass(frozen=True)
class UserDeleteReconciliationResult:
    status: Literal["observed_deleted_unattributed", "observed_not_deleted", "unknown"]
    target_google_id: str
    observed_state: Literal["deleted", "active", "not_found"] | None
    attempts: int
    correlation_id: str
    message: str


class UserDeleteAmbiguousError(GoogleWorkspaceError):
    def __init__(self, code: GoogleWorkspaceErrorCode, correlation_id: UUID):
        self.correlation_id = str(correlation_id)
        super().__init__(code)


class GoogleWorkspaceUserDeleteService:
    """Guard the deletion of one protected-policy-eligible standard user by immutable ID."""

    def __init__(
        self,
        db: Session,
        user_updates: GoogleWorkspaceUserUpdateService,
        deleted_users: GoogleWorkspaceDeletedUsers,
        settings: Settings,
        reconciliation_window: BoundedReconciliationWindow | None = None,
    ) -> None:
        self.db = db
        self.user_updates = user_updates
        self.deleted_users = deleted_users
        self.settings = settings
        self.reconciliation_window = reconciliation_window

    @classmethod
    def from_settings(cls, db: Session) -> GoogleWorkspaceUserDeleteService:
        updates = GoogleWorkspaceUserUpdateService.from_settings(db)
        deleted = GoogleWorkspaceDeletedUsers(db, updates.client_factory, updates.user_lookup)
        return cls(db, updates, deleted, get_settings())

    def reauthenticate(
        self,
        *,
        actor: User,
        organization_id: UUID,
        target_google_id: str,
        password: str,
        session_binding: str,
    ) -> UserDeleteReauthenticationResult:
        authorize_locally(self.db, self.settings, actor, organization_id)
        if not verify_password(password, actor.hashed_password):
            raise GoogleWorkspaceError(
                GoogleWorkspaceErrorCode.GOOGLE_USER_DELETE_REAUTHENTICATION_FAILED
            )
        organization, connector, target = self._resolve(actor, organization_id, target_google_id)
        token, expires_at = issue_reauthentication_grant(
            self.db,
            self.settings,
            actor=actor,
            purpose=DELETE_REAUTH_PURPOSE,
            operation=OPERATION,
            organization=organization,
            connector=connector,
            target_google_id=target.id,
            session_binding=session_binding,
        )
        return UserDeleteReauthenticationResult(token, expires_at)

    def preview(
        self,
        *,
        actor: User,
        organization_id: UUID,
        target_google_id: str,
        reason: DeleteReason,
        data_impact_acknowledged: bool,
        reauthentication_token: str,
        session_binding: str,
    ) -> UserDeletePreview:
        self._validate_intent(reason, data_impact_acknowledged)
        organization, connector, target = self._resolve(actor, organization_id, target_google_id)
        acquire_mutation_claim_lock(self.db, organization_id, f"user:{target.id}")
        if conflicting_user_mutation_exists(
            self.db, organization_id=organization_id, target_google_id=target.id
        ):
            raise GoogleWorkspaceError(
                GoogleWorkspaceErrorCode.GOOGLE_USER_DELETE_CONFIRMATION_USED
            )
        existing = self.db.scalar(
            select(GoogleWorkspaceUserUpdateConfirmation).where(
                GoogleWorkspaceUserUpdateConfirmation.organization_id == organization_id,
                GoogleWorkspaceUserUpdateConfirmation.target_google_id == target.id,
            )
        )
        if existing is not None and (
            existing.status in {"executing", "unknown"}
            or confirmation_blocks_new_preview(existing.status, existing.expires_at)
        ):
            raise GoogleWorkspaceError(
                GoogleWorkspaceErrorCode.GOOGLE_USER_DELETE_CONFIRMATION_USED
            )
        grant = consume_reauthentication_grant(
            self.db,
            actor=actor,
            purpose=DELETE_REAUTH_PURPOSE,
            operation=OPERATION,
            organization=organization,
            connector=connector,
            target_google_id=target.id,
            token=reauthentication_token,
            session_binding=session_binding,
            error_code=GoogleWorkspaceErrorCode.GOOGLE_USER_DELETE_REAUTHENTICATION_REQUIRED,
        )
        confirmation_grant = issue_confirmation()
        values: dict[str, Any] = {
            "customer_id": organization.customer_id,
            "connector_config_id": connector.id,
            "connector_config_revision": connector.connection_config_revision,
            "actor_user_id": actor.id,
            "reauthentication_grant_id": grant.id,
            "google_customer_id": target.customer_id,
            "expected_primary_email": target.primary_email,
            "destination_email_key": None,
            "operation": OPERATION,
            "changed_fields": json.dumps(["account"], separators=(",", ":")),
            "requested_changes_digest": canonical_digest(
                self._intent(reason, data_impact_acknowledged)
            ),
            "state_fingerprint": self._state_fingerprint(target),
            "token_digest": confirmation_grant.token_digest,
            "status": "pending",
            "expires_at": confirmation_grant.expires_at,
            "consumed_at": None,
        }
        try:
            if existing is None:
                existing = GoogleWorkspaceUserUpdateConfirmation(
                    organization_id=organization_id, target_google_id=target.id, **values
                )
                self.db.add(existing)
            else:
                reissue_confirmation(
                    self.db, GoogleWorkspaceUserUpdateConfirmation, existing, values
                )
            self.db.commit()
        except (IntegrityError, ConfirmationReissueConflict):
            self.db.rollback()
            raise GoogleWorkspaceError(
                GoogleWorkspaceErrorCode.GOOGLE_USER_DELETE_CONFIRMATION_USED
            ) from None
        return UserDeletePreview(
            target_google_id=target.id,
            primary_email=target.primary_email,
            full_name=target.full_name,
            org_unit_path=target.org_unit_path,
            suspended=target.suspended,
            alias_count=len(target.aliases),
            last_login_time=target.last_login_time,
            reason=reason,
            typed_confirmation=self.typed_confirmation(target.primary_email),
            confirmation_token=confirmation_grant.token,
            expires_at=confirmation_grant.expires_at,
            effect=(
                "Delete this Google Workspace account with one users.delete request. WGASuite "
                "does not retry, transfer data or restore automatically."
            ),
        )

    def execute(
        self,
        *,
        actor: User,
        organization_id: UUID,
        confirmation_token: str,
        typed_confirmation: str,
        reason: DeleteReason,
        data_impact_acknowledged: bool,
        session_binding: str,
    ) -> UserDeleteResult:
        self._validate_intent(reason, data_impact_acknowledged)
        digest = confirmation_token_digest(confirmation_token)
        confirmation = self._pending_confirmation(
            actor, organization_id, confirmation_token, reason, data_impact_acknowledged
        )
        organization, connector, target = self._resolve(
            actor, organization_id, confirmation.target_google_id
        )
        self._validate_bound_state(
            confirmation, organization, connector, target, session_binding, digest
        )
        if typed_confirmation.strip().casefold() != self.typed_confirmation(
            target.primary_email
        ).casefold():
            raise GoogleWorkspaceError(
                GoogleWorkspaceErrorCode.GOOGLE_USER_DELETE_TYPED_CONFIRMATION_INVALID
            )
        if not consume_confirmation(
            self.db,
            GoogleWorkspaceUserUpdateConfirmation,
            confirmation_id=confirmation.id,
            token_digest=digest,
        ):
            raise GoogleWorkspaceError(
                GoogleWorkspaceErrorCode.GOOGLE_USER_DELETE_CONFIRMATION_USED
            )
        try:
            self._write(actor, organization_id, target.id)
        except GoogleWorkspaceError as error:
            if is_ambiguous_mutation_error(error):
                self._status(confirmation.id, "unknown", digest)
                raise UserDeleteAmbiguousError(error.code, confirmation.id) from None
            self._status(confirmation.id, "failed", digest)
            raise
        self._status(confirmation.id, "succeeded", digest)
        return UserDeleteResult(
            target_google_id=target.id,
            primary_email=target.primary_email,
            outcome="deleted",
            message=(
                "Google accepted the deletion request. Only a super administrator can restore the "
                "account, within Google's restore window; a restore returns the account, not "
                "necessarily all of its data or services."
            ),
        )

    def reconcile(
        self,
        *,
        actor: User,
        organization_id: UUID,
        confirmation_token: str,
        reason: DeleteReason,
        data_impact_acknowledged: bool,
    ) -> UserDeleteReconciliationResult:
        authorize_locally(self.db, self.settings, actor, organization_id)
        digest = confirmation_token_digest(confirmation_token)
        confirmation = self.db.scalar(
            select(GoogleWorkspaceUserUpdateConfirmation).where(
                GoogleWorkspaceUserUpdateConfirmation.token_digest == digest,
                GoogleWorkspaceUserUpdateConfirmation.organization_id == organization_id,
                GoogleWorkspaceUserUpdateConfirmation.actor_user_id == actor.id,
                GoogleWorkspaceUserUpdateConfirmation.operation == OPERATION,
            )
        )
        if (
            confirmation is None
            or not confirmation_is_unresolved(confirmation.status, confirmation.consumed_at)
            or confirmation.requested_changes_digest
            != canonical_digest(self._intent(reason, data_impact_acknowledged))
        ):
            raise GoogleWorkspaceError(
                GoogleWorkspaceErrorCode.GOOGLE_USER_DELETE_RECONCILIATION_NOT_AVAILABLE
            )
        window = self.reconciliation_window or BoundedReconciliationWindow()
        attempts = 0
        observed: Literal["deleted", "active", "not_found"] | None = None
        for attempt in window.attempts():
            attempts = attempt.number
            observed = self.observe(actor, organization_id, confirmation)
            if observed != "active":
                break
        if observed is None:
            return UserDeleteReconciliationResult(
                status="unknown",
                target_google_id=confirmation.target_google_id,
                observed_state=None,
                attempts=attempts,
                correlation_id=str(confirmation.id),
                message=(
                    "No observation was possible. The outcome remains unknown; do not retry "
                    "automatically."
                ),
            )
        # Conclusive, never a retry: deleted/not found closes the confirmation as reconciled; an
        # account that stayed active for the whole bounded window closes it as failed, so the
        # target is no longer blocked and any new deletion needs a fresh review.
        reached = observed != "active"
        if not finalize_unresolved_confirmation(
            self.db, confirmation.id, "reconciled" if reached else "failed", token_digest=digest
        ):
            raise GoogleWorkspaceError(
                GoogleWorkspaceErrorCode.GOOGLE_USER_DELETE_RECONCILIATION_NOT_AVAILABLE
            )
        if reached:
            return UserDeleteReconciliationResult(
                status="observed_deleted_unattributed",
                target_google_id=confirmation.target_google_id,
                observed_state=observed,
                attempts=attempts,
                correlation_id=str(confirmation.id),
                message=(
                    "The account is no longer active in Google Workspace, but the timed-out "
                    "request cannot be conclusively attributed to WGASuite."
                ),
            )
        return UserDeleteReconciliationResult(
            status="observed_not_deleted",
            target_google_id=confirmation.target_google_id,
            observed_state=observed,
            attempts=attempts,
            correlation_id=str(confirmation.id),
            message=(
                "The account is still active, so the deletion was not applied as far as WGASuite "
                "can observe. The confirmation is closed as failed and was not retried; review "
                "the account again if it must still be deleted."
            ),
        )

    @staticmethod
    def typed_confirmation(primary_email: str) -> str:
        return f"DELETE {primary_email}"

    def _resolve(
        self, actor: User, organization_id: UUID, target_google_id: str
    ) -> tuple[Organization, ConnectorConfig, GoogleWorkspaceUserLookupResult]:
        authorize_locally(self.db, self.settings, actor, organization_id)
        # Shared protected-standard-user policy: super/delegated admins, any admin-role holder,
        # the delegated admin subject, the acting WGASuite administrator, the connector service
        # identity, guests, archived and already deleted users are never eligible.
        organization, connector, target = self.user_updates.resolve_mutable_target(
            actor, organization_id, target_google_id
        )
        assert connector.admin_subject_email is not None
        administrator = self.user_updates.user_lookup.lookup(
            actor=actor, organization_id=organization_id, email=connector.admin_subject_email
        )
        require_customer_privileges(
            self.user_updates.admin_roles,
            actor=actor,
            organization_id=organization_id,
            administrator_id=administrator.id,
            required=REQUIRED_PRIVILEGES,
            error_code=GoogleWorkspaceErrorCode.GOOGLE_USER_DELETE_PRIVILEGE_REQUIRED,
        )
        return organization, connector, target

    def _pending_confirmation(
        self,
        actor: User,
        organization_id: UUID,
        token: str,
        reason: DeleteReason,
        data_impact_acknowledged: bool,
    ) -> GoogleWorkspaceUserUpdateConfirmation:
        confirmation = self.db.scalar(
            select(GoogleWorkspaceUserUpdateConfirmation).where(
                GoogleWorkspaceUserUpdateConfirmation.token_digest
                == confirmation_token_digest(token),
                GoogleWorkspaceUserUpdateConfirmation.organization_id == organization_id,
                GoogleWorkspaceUserUpdateConfirmation.actor_user_id == actor.id,
                GoogleWorkspaceUserUpdateConfirmation.operation == OPERATION,
            )
        )
        if confirmation is None or confirmation.requested_changes_digest != canonical_digest(
            self._intent(reason, data_impact_acknowledged)
        ):
            raise GoogleWorkspaceError(
                GoogleWorkspaceErrorCode.GOOGLE_USER_DELETE_CONFIRMATION_INVALID
            )
        if confirmation.status != "pending":
            raise GoogleWorkspaceError(
                GoogleWorkspaceErrorCode.GOOGLE_USER_DELETE_CONFIRMATION_USED
            )
        if confirmation_is_expired(confirmation.expires_at):
            self._status(confirmation.id, "expired", confirmation_token_digest(token))
            raise GoogleWorkspaceError(
                GoogleWorkspaceErrorCode.GOOGLE_USER_DELETE_CONFIRMATION_EXPIRED
            )
        return confirmation

    def _validate_bound_state(
        self,
        confirmation: GoogleWorkspaceUserUpdateConfirmation,
        organization: Organization,
        connector: ConnectorConfig,
        target: GoogleWorkspaceUserLookupResult,
        session_binding: str,
        token_digest: str,
    ) -> None:
        grant = (
            self.db.get(
                WorkspaceTenantReauthenticationGrant, confirmation.reauthentication_grant_id
            )
            if confirmation.reauthentication_grant_id
            else None
        )
        if (
            organization.customer_id != confirmation.customer_id
            or connector.id != confirmation.connector_config_id
            or connector.connection_config_revision != confirmation.connector_config_revision
            or target.id != confirmation.target_google_id
            or target.customer_id != confirmation.google_customer_id
            or target.primary_email.casefold() != confirmation.expected_primary_email.casefold()
            or self._state_fingerprint(target) != confirmation.state_fingerprint
            or grant is None
            or grant.purpose != DELETE_REAUTH_PURPOSE
            or grant.operation != OPERATION
            or grant.session_binding_digest != session_binding
        ):
            self._status(confirmation.id, "rejected", token_digest)
            raise GoogleWorkspaceError(GoogleWorkspaceErrorCode.GOOGLE_USER_DELETE_STATE_CHANGED)

    def _write(self, actor: User, organization_id: UUID, user_id: str) -> None:
        client: Any | None = None
        try:
            client = self.user_updates.client_factory.for_directory_users(
                actor=actor,
                organization_id=organization_id,
                scopes=(DIRECTORY_USER_WRITE_SCOPE,),
            )
            client.users().delete(userKey=user_id).execute(num_retries=0)
        except HttpError as error:
            if error.resp.status == 404:
                raise GoogleWorkspaceError(GoogleWorkspaceErrorCode.GOOGLE_USER_NOT_FOUND) from None
            raise map_google_api_error(error) from None
        except GoogleWorkspaceError:
            raise
        except Exception as error:
            raise map_google_api_error(error) from None
        finally:
            _close(client, organization_id)

    def observe(
        self,
        actor: User,
        organization_id: UUID,
        confirmation: GoogleWorkspaceUserUpdateConfirmation,
    ) -> Literal["deleted", "active", "not_found"]:
        try:
            active = self.user_updates.user_lookup.lookup_by_id(
                actor=actor, organization_id=organization_id, user_id=confirmation.target_google_id
            )
        except GoogleWorkspaceError as error:
            if error.code != GoogleWorkspaceErrorCode.GOOGLE_USER_NOT_FOUND:
                raise
        else:
            if active.deletion_time is None:
                return "active"
        deleted = self.deleted_users.find_deleted_user(
            actor=actor,
            organization_id=organization_id,
            google_customer_id=confirmation.google_customer_id,
            user_id=confirmation.target_google_id,
            primary_email=confirmation.expected_primary_email,
            request_timeout_seconds=RECONCILIATION_REQUEST_TIMEOUT_SECONDS,
        )
        return "deleted" if deleted is not None else "not_found"

    @staticmethod
    def _state_fingerprint(target: GoogleWorkspaceUserLookupResult) -> str:
        return canonical_digest(
            {
                "id": target.id,
                "customer_id": target.customer_id,
                "primary_email": target.primary_email.casefold(),
                "aliases": sorted(value.casefold() for value in target.aliases),
                "suspended": target.suspended,
                "archived": target.archived,
                "deleted": target.deletion_time.isoformat() if target.deletion_time else None,
                "guest": target.is_guest_user,
                "super_admin": target.is_super_admin,
                "delegated_admin": target.is_delegated_admin,
                "org_unit_path": target.org_unit_path,
            }
        )

    @staticmethod
    def _intent(reason: str, data_impact_acknowledged: bool) -> dict[str, Any]:
        return {
            "operation": OPERATION,
            "reason": reason,
            "data_impact_acknowledged": data_impact_acknowledged,
        }

    @staticmethod
    def _validate_intent(reason: str, data_impact_acknowledged: bool) -> None:
        if reason not in REASONS or data_impact_acknowledged is not True:
            raise GoogleWorkspaceError(GoogleWorkspaceErrorCode.GOOGLE_USER_DELETE_INPUT_INVALID)

    def _status(self, confirmation_id: UUID, status: str, token_digest: str) -> bool:
        return set_confirmation_status(
            self.db,
            GoogleWorkspaceUserUpdateConfirmation,
            confirmation_id,
            status,  # type: ignore[arg-type]
            token_digest=token_digest,
        )


def _close(client: Any | None, organization_id: UUID) -> None:
    if client is None:
        return
    close = getattr(client, "close", None)
    if callable(close):
        try:
            close()
        except Exception:
            logger.warning(
                "Closing user-lifecycle write client failed organization_id=%s", organization_id
            )
