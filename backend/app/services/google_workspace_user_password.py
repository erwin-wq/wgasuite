from __future__ import annotations

import hashlib
import json
import logging
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any, Literal
from uuid import UUID

from googleapiclient.errors import HttpError
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.api.deps import user_can_admin_customer
from app.connectors.google_workspace_credentials import DIRECTORY_USER_WRITE_SCOPE
from app.connectors.google_workspace_errors import (
    GoogleWorkspaceError,
    GoogleWorkspaceErrorCode,
    map_google_api_error,
)
from app.connectors.google_workspace_recovery import require_google_workspace_recovery_unlocked
from app.core.config import Settings, get_settings
from app.models import (
    ConnectorConfig,
    GoogleWorkspaceUserUpdateConfirmation,
    Organization,
    User,
    WorkspaceTenantReauthenticationGrant,
)
from app.schemas.google_workspace_user_password import PasswordOperation, PasswordReason
from app.services.google_workspace_mutation_safety import (
    EXECUTION_LEASE,
    BoundedReconciliationWindow,
    ConfirmationReissueConflict,
    acquire_mutation_claim_lock,
    aware_utc,
    confirmation_is_expired,
    confirmation_is_unresolved,
    confirmation_token_digest,
    conflicting_user_mutation_exists,
    consume_confirmation,
    is_ambiguous_mutation_error,
    issue_confirmation,
    mark_confirmation_reconciled,
    reissue_confirmation,
    set_confirmation_status,
    transition_confirmation_status,
)
from app.services.google_workspace_privilege_preflight import require_customer_privileges
from app.services.google_workspace_user_lookup import GoogleWorkspaceUserLookupResult
from app.services.google_workspace_user_update import GoogleWorkspaceUserUpdateService
from app.services.passwords import verify_password

logger = logging.getLogger(__name__)
REAUTH_PURPOSE = "google_workspace_password_mutation"
EXTERNAL_SSO_LIMITATION = (
    "This setting does not necessarily affect users who sign in through an external identity "
    "provider. WGASuite does not change passwords in third-party identity providers."
)
REASONS = frozenset(
    {"user_requested", "suspected_compromise", "account_recovery", "security_policy"}
)


@dataclass(frozen=True)
class PasswordReauthenticationResult:
    reauthentication_token: str
    expires_at: datetime


@dataclass(frozen=True)
class PasswordPreview:
    operation: PasswordOperation
    target_google_id: str
    primary_email: str
    current_change_password_at_next_login: bool
    proposed_change_password_at_next_login: bool
    reason: PasswordReason
    typed_confirmation: str
    confirmation_token: str
    expires_at: datetime
    effect: str
    external_sso_limitation: str = EXTERNAL_SSO_LIMITATION


@dataclass(frozen=True)
class PasswordMutationResult:
    operation: PasswordOperation
    target_google_id: str
    primary_email: str
    change_password_at_next_login: bool
    outcome: Literal["updated"]
    message: str


@dataclass(frozen=True)
class PasswordReconciliationResult:
    operation: PasswordOperation
    status: Literal["observed_unattributed", "unknown"]
    target_google_id: str
    observed_change_password_at_next_login: bool | None
    attempts: int
    correlation_id: str
    message: str


@dataclass(frozen=True)
class PasswordUnknownResolutionResult:
    operation: Literal["password_reset"]
    status: Literal["acknowledged_unknown"]
    target_google_id: str
    message: str


class UserPasswordAmbiguousError(GoogleWorkspaceError):
    def __init__(self, code: GoogleWorkspaceErrorCode, correlation_id: UUID):
        self.correlation_id = str(correlation_id)
        super().__init__(code)


class GoogleWorkspaceUserPasswordService:
    """Guard password operations without retaining password material."""

    def __init__(
        self,
        db: Session,
        user_updates: GoogleWorkspaceUserUpdateService,
        settings: Settings,
    ) -> None:
        self.db = db
        self.user_updates = user_updates
        self.settings = settings

    @classmethod
    def from_settings(cls, db: Session) -> GoogleWorkspaceUserPasswordService:
        return cls(db, GoogleWorkspaceUserUpdateService.from_settings(db), get_settings())

    def reauthenticate(
        self,
        *,
        actor: User,
        organization_id: UUID,
        target_google_id: str,
        operation: PasswordOperation,
        password: str,
        session_binding: str,
    ) -> PasswordReauthenticationResult:
        organization = self._authorize_locally(actor, organization_id)
        if not verify_password(password, actor.hashed_password):
            raise GoogleWorkspaceError(
                GoogleWorkspaceErrorCode.GOOGLE_USER_PASSWORD_REAUTHENTICATION_FAILED
            )
        _, connector, target = self._resolve_and_authorize_privileges(
            actor, organization_id, target_google_id, operation
        )
        token = issue_confirmation().token
        now = datetime.now(UTC)
        grant = WorkspaceTenantReauthenticationGrant(
            actor_user_id=actor.id,
            purpose=REAUTH_PURPOSE,
            customer_id=organization.customer_id,
            organization_id=organization.id,
            connector_config_id=connector.id,
            connector_config_revision=connector.connection_config_revision,
            target_google_id=target.id,
            operation=operation,
            session_binding_digest=session_binding,
            token_digest=confirmation_token_digest(token),
            created_at=now,
            expires_at=now
            + timedelta(minutes=self.settings.workspace_tenant_removal_reauthentication_minutes),
        )
        self.db.add(grant)
        self.db.commit()
        return PasswordReauthenticationResult(token, grant.expires_at)

    def preview(
        self,
        *,
        actor: User,
        organization_id: UUID,
        target_google_id: str,
        operation: PasswordOperation,
        reason: PasswordReason,
        change_password_at_next_login: bool,
        reauthentication_token: str,
        session_binding: str,
    ) -> PasswordPreview:
        self._validate_reason(reason)
        organization, connector, target = self._resolve_and_authorize_privileges(
            actor, organization_id, target_google_id, operation
        )
        current = self._current_flag(target)
        if operation == "password_change_required" and current == change_password_at_next_login:
            raise GoogleWorkspaceError(GoogleWorkspaceErrorCode.GOOGLE_USER_PASSWORD_UNCHANGED)
        acquire_mutation_claim_lock(self.db, organization_id, f"user:{target.id}")
        if conflicting_user_mutation_exists(
            self.db, organization_id=organization_id, target_google_id=target.id
        ):
            raise GoogleWorkspaceError(
                GoogleWorkspaceErrorCode.GOOGLE_USER_PASSWORD_CONFIRMATION_USED
            )
        existing = self.db.scalar(
            select(GoogleWorkspaceUserUpdateConfirmation).where(
                GoogleWorkspaceUserUpdateConfirmation.organization_id == organization_id,
                GoogleWorkspaceUserUpdateConfirmation.target_google_id == target.id,
            )
        )
        if existing is not None and existing.status in {"executing", "unknown"}:
            raise GoogleWorkspaceError(
                GoogleWorkspaceErrorCode.GOOGLE_USER_PASSWORD_CONFIRMATION_USED
            )
        grant = self._consume_reauthentication(
            actor=actor,
            organization=organization,
            connector=connector,
            target_google_id=target.id,
            operation=operation,
            token=reauthentication_token,
            session_binding=session_binding,
        )
        intent = self._intent(reason, change_password_at_next_login)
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
            "operation": operation,
            "changed_fields": json.dumps(
                ["password", "change_password_at_next_login"]
                if operation == "password_reset"
                else ["change_password_at_next_login"],
                separators=(",", ":"),
            ),
            "requested_changes_digest": self._digest(intent),
            "state_fingerprint": self._state_fingerprint(target, current),
            "token_digest": confirmation_grant.token_digest,
            "status": "pending",
            "expires_at": confirmation_grant.expires_at,
            "consumed_at": None,
        }
        try:
            if existing is None:
                existing = GoogleWorkspaceUserUpdateConfirmation(
                    organization_id=organization_id,
                    target_google_id=target.id,
                    **values,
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
                GoogleWorkspaceErrorCode.GOOGLE_USER_PASSWORD_CONFIRMATION_USED
            ) from None
        typed = (
            f"RESET {target.primary_email}"
            if operation == "password_reset"
            else target.primary_email
        )
        return PasswordPreview(
            operation=operation,
            target_google_id=target.id,
            primary_email=target.primary_email,
            current_change_password_at_next_login=current,
            proposed_change_password_at_next_login=change_password_at_next_login,
            reason=reason,
            typed_confirmation=typed,
            confirmation_token=confirmation_grant.token,
            expires_at=confirmation_grant.expires_at,
            effect=(
                "Replace the Google password and set the next-login requirement. "
                "Existing sessions are not revoked."
                if operation == "password_reset"
                else "Change only the next-login password-change requirement. "
                "The password is not reset."
            ),
        )

    def execute_reset(
        self,
        *,
        actor: User,
        organization_id: UUID,
        confirmation_token: str,
        typed_confirmation: str,
        reason: PasswordReason,
        change_password_at_next_login: bool,
        new_password: str,
        session_binding: str,
    ) -> PasswordMutationResult:
        self._validate_password(new_password)
        return self._execute(
            actor=actor,
            organization_id=organization_id,
            operation="password_reset",
            confirmation_token=confirmation_token,
            typed_confirmation=typed_confirmation,
            reason=reason,
            change_password_at_next_login=change_password_at_next_login,
            session_binding=session_binding,
            password=new_password,
        )

    def execute_setting(
        self,
        *,
        actor: User,
        organization_id: UUID,
        confirmation_token: str,
        typed_confirmation: str,
        reason: PasswordReason,
        change_password_at_next_login: bool,
        session_binding: str,
    ) -> PasswordMutationResult:
        return self._execute(
            actor=actor,
            organization_id=organization_id,
            operation="password_change_required",
            confirmation_token=confirmation_token,
            typed_confirmation=typed_confirmation,
            reason=reason,
            change_password_at_next_login=change_password_at_next_login,
            session_binding=session_binding,
            password=None,
        )

    def _execute(
        self,
        *,
        actor: User,
        organization_id: UUID,
        operation: PasswordOperation,
        confirmation_token: str,
        typed_confirmation: str,
        reason: PasswordReason,
        change_password_at_next_login: bool,
        session_binding: str,
        password: str | None,
    ) -> PasswordMutationResult:
        self._validate_reason(reason)
        intent = self._intent(reason, change_password_at_next_login)
        digest = confirmation_token_digest(confirmation_token)
        confirmation = self._confirmation(
            actor, organization_id, operation, confirmation_token, intent
        )
        organization, connector, target = self._resolve_and_authorize_privileges(
            actor, organization_id, confirmation.target_google_id, operation
        )
        current = self._current_flag(target)
        self._validate_bound_state(
            confirmation, organization, connector, target, current, session_binding, digest
        )
        expected = (
            f"RESET {target.primary_email}"
            if operation == "password_reset"
            else target.primary_email
        )
        if typed_confirmation.strip().casefold() != expected.casefold():
            raise GoogleWorkspaceError(
                GoogleWorkspaceErrorCode.GOOGLE_USER_PASSWORD_TYPED_CONFIRMATION_INVALID
            )
        if not consume_confirmation(
            self.db,
            GoogleWorkspaceUserUpdateConfirmation,
            confirmation_id=confirmation.id,
            token_digest=digest,
        ):
            raise GoogleWorkspaceError(
                GoogleWorkspaceErrorCode.GOOGLE_USER_PASSWORD_CONFIRMATION_USED
            )
        payload: dict[str, Any] = {"changePasswordAtNextLogin": change_password_at_next_login}
        if operation == "password_reset":
            assert password is not None
            payload = {"password": password, **payload}
        try:
            response = self._write(actor, organization_id, target.id, payload)
            self._validate_response(response, confirmation, change_password_at_next_login)
        except GoogleWorkspaceError as error:
            if is_ambiguous_mutation_error(error):
                self._status(confirmation.id, "unknown", digest)
                raise UserPasswordAmbiguousError(error.code, confirmation.id) from None
            self._status(confirmation.id, "failed", digest)
            raise
        self._status(confirmation.id, "succeeded", digest)
        return PasswordMutationResult(
            operation=operation,
            target_google_id=target.id,
            primary_email=target.primary_email,
            change_password_at_next_login=change_password_at_next_login,
            outcome="updated",
            message=(
                "Google accepted the password reset. The password value was not retained."
                if operation == "password_reset"
                else "Google accepted the next-login password-change setting."
            ),
        )

    def reconcile(
        self,
        *,
        actor: User,
        organization_id: UUID,
        confirmation_token: str,
        reason: PasswordReason,
        change_password_at_next_login: bool,
    ) -> PasswordReconciliationResult:
        digest = confirmation_token_digest(confirmation_token)
        confirmation = self._unknown_confirmation(
            actor, organization_id, confirmation_token, reason, change_password_at_next_login
        )
        # A row left in ``executing`` past the execution lease (for example after a worker crash
        # mid-write) has an unknown outcome. Move this attempt to ``unknown`` atomically so it
        # can be acknowledged or reconciled instead of blocking the target indefinitely.
        self._mark_executing_unknown(confirmation.id, digest)
        if confirmation.operation == "password_reset":
            return PasswordReconciliationResult(
                operation="password_reset",
                status="unknown",
                target_google_id=confirmation.target_google_id,
                observed_change_password_at_next_login=None,
                attempts=0,
                correlation_id=str(confirmation.id),
                message=(
                    "Password-reset success cannot be established through read-only "
                    "Directory data. "
                    "Do not retry automatically or authenticate as the target user."
                ),
            )
        attempts = 0
        observed: bool | None = None
        for attempt in BoundedReconciliationWindow().attempts():
            attempts = attempt.number
            _, _, target = self._resolve_and_authorize_privileges(
                actor,
                organization_id,
                confirmation.target_google_id,
                "password_change_required",
            )
            observed = self._current_flag(target)
            if observed == change_password_at_next_login:
                if not mark_confirmation_reconciled(
                    self.db,
                    GoogleWorkspaceUserUpdateConfirmation,
                    confirmation.id,
                    token_digest=digest,
                ):
                    # Another request finalized or changed the row; do not claim a result.
                    return PasswordReconciliationResult(
                        operation="password_change_required",
                        status="unknown",
                        target_google_id=confirmation.target_google_id,
                        observed_change_password_at_next_login=observed,
                        attempts=attempts,
                        correlation_id=str(confirmation.id),
                        message=(
                            "The confirmation is no longer awaiting reconciliation. "
                            "Do not retry automatically."
                        ),
                    )
                return PasswordReconciliationResult(
                    operation="password_change_required",
                    status="observed_unattributed",
                    target_google_id=confirmation.target_google_id,
                    observed_change_password_at_next_login=observed,
                    attempts=attempts,
                    correlation_id=str(confirmation.id),
                    message=(
                        "The requested setting is visible, but the timed-out write cannot be "
                        "conclusively attributed to WGASuite."
                    ),
                )
        return PasswordReconciliationResult(
            operation="password_change_required",
            status="unknown",
            target_google_id=confirmation.target_google_id,
            observed_change_password_at_next_login=observed,
            attempts=attempts,
            correlation_id=str(confirmation.id),
            message="The requested setting was not observed. Do not retry automatically.",
        )

    def acknowledge_unknown_reset(
        self,
        *,
        actor: User,
        organization_id: UUID,
        confirmation_token: str,
    ) -> PasswordUnknownResolutionResult:
        digest = confirmation_token_digest(confirmation_token)
        confirmation = self.db.scalar(
            select(GoogleWorkspaceUserUpdateConfirmation).where(
                GoogleWorkspaceUserUpdateConfirmation.token_digest == digest,
                GoogleWorkspaceUserUpdateConfirmation.organization_id == organization_id,
                GoogleWorkspaceUserUpdateConfirmation.actor_user_id == actor.id,
                GoogleWorkspaceUserUpdateConfirmation.operation == "password_reset",
                GoogleWorkspaceUserUpdateConfirmation.status == "unknown",
            )
        )
        if confirmation is None:
            raise GoogleWorkspaceError(
                GoogleWorkspaceErrorCode.GOOGLE_USER_PASSWORD_RECONCILIATION_NOT_AVAILABLE
            )
        self._authorize_locally(actor, organization_id)
        if not mark_confirmation_reconciled(
            self.db, GoogleWorkspaceUserUpdateConfirmation, confirmation.id, token_digest=digest
        ):
            raise GoogleWorkspaceError(
                GoogleWorkspaceErrorCode.GOOGLE_USER_PASSWORD_RECONCILIATION_NOT_AVAILABLE
            )
        return PasswordUnknownResolutionResult(
            operation="password_reset",
            status="acknowledged_unknown",
            target_google_id=confirmation.target_google_id,
            message=(
                "The unknown outcome was acknowledged without claiming success. Any later reset "
                "requires new authorization, reauthentication and confirmation."
            ),
        )

    def _authorize_locally(self, actor: User, organization_id: UUID) -> Organization:
        require_google_workspace_recovery_unlocked(self.settings)
        organization = self.db.get(Organization, organization_id)
        if organization is None:
            raise GoogleWorkspaceError(GoogleWorkspaceErrorCode.ORGANIZATION_NOT_FOUND)
        if organization.customer_id is None or not user_can_admin_customer(
            actor, organization.customer_id
        ):
            raise GoogleWorkspaceError(GoogleWorkspaceErrorCode.ORGANIZATION_ACCESS_DENIED)
        return organization

    def _resolve_and_authorize_privileges(
        self,
        actor: User,
        organization_id: UUID,
        target_google_id: str,
        operation: PasswordOperation,
    ) -> tuple[Organization, ConnectorConfig, GoogleWorkspaceUserLookupResult]:
        self._authorize_locally(actor, organization_id)
        organization, connector, target = self.user_updates.resolve_mutable_target(
            actor, organization_id, target_google_id
        )
        if target.suspended is not False:
            raise GoogleWorkspaceError(
                GoogleWorkspaceErrorCode.GOOGLE_USER_PASSWORD_STATE_UNAVAILABLE
            )
        assert connector.admin_subject_email is not None
        administrator = self.user_updates.user_lookup.lookup(
            actor=actor,
            organization_id=organization_id,
            email=connector.admin_subject_email,
        )
        required = {
            "USERS_FORCE_PASSWORD_CHANGE",
            "USERS_RETRIEVE",
            "ORGANIZATION_UNITS_RETRIEVE",
        }
        if operation == "password_reset":
            required.add("USERS_RESET_PASSWORD")
        require_customer_privileges(
            self.user_updates.admin_roles,
            actor=actor,
            organization_id=organization_id,
            administrator_id=administrator.id,
            required=required,
            error_code=GoogleWorkspaceErrorCode.GOOGLE_USER_PASSWORD_PRIVILEGE_REQUIRED,
        )
        return organization, connector, target

    def _consume_reauthentication(
        self,
        *,
        actor: User,
        organization: Organization,
        connector: ConnectorConfig,
        target_google_id: str,
        operation: PasswordOperation,
        token: str,
        session_binding: str,
    ) -> WorkspaceTenantReauthenticationGrant:
        now = datetime.now(UTC)
        grant = self.db.scalar(
            select(WorkspaceTenantReauthenticationGrant)
            .where(
                WorkspaceTenantReauthenticationGrant.token_digest
                == confirmation_token_digest(token)
            )
            .with_for_update()
        )
        if (
            grant is None
            or grant.actor_user_id != actor.id
            or grant.purpose != REAUTH_PURPOSE
            or grant.customer_id != organization.customer_id
            or grant.organization_id != organization.id
            or grant.connector_config_id != connector.id
            or grant.connector_config_revision != connector.connection_config_revision
            or grant.target_google_id != target_google_id
            or grant.operation != operation
            or grant.session_binding_digest != session_binding
            or grant.consumed_at is not None
            or self._aware(grant.expires_at) <= now
        ):
            raise GoogleWorkspaceError(
                GoogleWorkspaceErrorCode.GOOGLE_USER_PASSWORD_REAUTHENTICATION_REQUIRED
            )
        grant.consumed_at = now
        return grant

    def _confirmation(
        self,
        actor: User,
        organization_id: UUID,
        operation: PasswordOperation,
        token: str,
        intent: dict[str, Any],
    ) -> GoogleWorkspaceUserUpdateConfirmation:
        confirmation = self.db.scalar(
            select(GoogleWorkspaceUserUpdateConfirmation).where(
                GoogleWorkspaceUserUpdateConfirmation.token_digest
                == confirmation_token_digest(token),
                GoogleWorkspaceUserUpdateConfirmation.organization_id == organization_id,
                GoogleWorkspaceUserUpdateConfirmation.actor_user_id == actor.id,
                GoogleWorkspaceUserUpdateConfirmation.operation == operation,
            )
        )
        if confirmation is None or confirmation.requested_changes_digest != self._digest(intent):
            raise GoogleWorkspaceError(
                GoogleWorkspaceErrorCode.GOOGLE_USER_PASSWORD_CONFIRMATION_INVALID
            )
        if confirmation.status != "pending":
            raise GoogleWorkspaceError(
                GoogleWorkspaceErrorCode.GOOGLE_USER_PASSWORD_CONFIRMATION_USED
            )
        if confirmation_is_expired(confirmation.expires_at):
            self._status(confirmation.id, "expired", confirmation_token_digest(token))
            raise GoogleWorkspaceError(
                GoogleWorkspaceErrorCode.GOOGLE_USER_PASSWORD_CONFIRMATION_EXPIRED
            )
        return confirmation

    def _unknown_confirmation(
        self,
        actor: User,
        organization_id: UUID,
        token: str,
        reason: PasswordReason,
        flag: bool,
    ) -> GoogleWorkspaceUserUpdateConfirmation:
        confirmation = self.db.scalar(
            select(GoogleWorkspaceUserUpdateConfirmation).where(
                GoogleWorkspaceUserUpdateConfirmation.token_digest
                == confirmation_token_digest(token),
                GoogleWorkspaceUserUpdateConfirmation.organization_id == organization_id,
                GoogleWorkspaceUserUpdateConfirmation.actor_user_id == actor.id,
            )
        )
        if (
            confirmation is None
            or confirmation.operation not in {"password_reset", "password_change_required"}
            # ``unknown``, or ``executing`` past the execution lease: a request still inside
            # its lease may be live and must not be turned into an unknown outcome.
            or not confirmation_is_unresolved(confirmation.status, confirmation.consumed_at)
            or confirmation.requested_changes_digest != self._digest(self._intent(reason, flag))
        ):
            raise GoogleWorkspaceError(
                GoogleWorkspaceErrorCode.GOOGLE_USER_PASSWORD_RECONCILIATION_NOT_AVAILABLE
            )
        return confirmation

    def _mark_executing_unknown(self, confirmation_id: UUID, token_digest: str) -> None:
        # Bound to this attempt and to the execution lease; a no-op for an ``unknown`` row, a
        # live request, a concluded row or a later attempt that re-issued the row.
        model = GoogleWorkspaceUserUpdateConfirmation
        transition_confirmation_status(
            self.db,
            model,
            confirmation_id,
            token_digest=token_digest,
            expected=("executing",),
            status="unknown",
            extra_conditions=(
                model.consumed_at <= aware_utc(datetime.now(UTC)) - EXECUTION_LEASE,
            ),
        )

    def _validate_bound_state(
        self,
        confirmation: GoogleWorkspaceUserUpdateConfirmation,
        organization: Organization,
        connector: ConnectorConfig,
        target: GoogleWorkspaceUserLookupResult,
        current: bool,
        session_binding: str,
        token_digest: str,
    ) -> None:
        grant = (
            self.db.get(
                WorkspaceTenantReauthenticationGrant,
                confirmation.reauthentication_grant_id,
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
            or self._state_fingerprint(target, current) != confirmation.state_fingerprint
            or grant is None
            or grant.session_binding_digest != session_binding
        ):
            self._status(confirmation.id, "rejected", token_digest)
            raise GoogleWorkspaceError(GoogleWorkspaceErrorCode.GOOGLE_USER_PASSWORD_STATE_CHANGED)

    def _write(
        self, actor: User, organization_id: UUID, user_id: str, payload: dict[str, Any]
    ) -> dict[str, Any]:
        client: Any | None = None
        try:
            client = self.user_updates.client_factory.for_directory_users(
                actor=actor,
                organization_id=organization_id,
                scopes=(DIRECTORY_USER_WRITE_SCOPE,),
            )
            response = (
                client.users()
                .update(
                    userKey=user_id,
                    body=payload,
                    fields="id,customerId,changePasswordAtNextLogin",
                )
                .execute(num_retries=0)
            )
            if not isinstance(response, dict):
                raise GoogleWorkspaceError(GoogleWorkspaceErrorCode.GOOGLE_API_ERROR)
            return response
        except HttpError as error:
            if error.resp.status == 400:
                raise GoogleWorkspaceError(
                    GoogleWorkspaceErrorCode.GOOGLE_USER_PASSWORD_POLICY_REJECTED
                ) from None
            raise map_google_api_error(error) from None
        except GoogleWorkspaceError:
            raise
        except Exception as error:
            raise map_google_api_error(error) from None
        finally:
            self._close(client, organization_id)

    @staticmethod
    def _validate_response(
        response: dict[str, Any],
        confirmation: GoogleWorkspaceUserUpdateConfirmation,
        expected_flag: bool,
    ) -> None:
        observed_flag = response.get("changePasswordAtNextLogin")
        if (
            response.get("id") != confirmation.target_google_id
            or response.get("customerId") != confirmation.google_customer_id
            or (observed_flag is not None and observed_flag is not expected_flag)
        ):
            raise GoogleWorkspaceError(GoogleWorkspaceErrorCode.GOOGLE_SERVICE_UNAVAILABLE)

    @staticmethod
    def _current_flag(target: GoogleWorkspaceUserLookupResult) -> bool:
        profile = target.profile
        if (
            profile is None
            or profile.password_change_required.status != "available"
            or not isinstance(profile.password_change_required.value, bool)
        ):
            raise GoogleWorkspaceError(
                GoogleWorkspaceErrorCode.GOOGLE_USER_PASSWORD_STATE_UNAVAILABLE
            )
        return profile.password_change_required.value

    @staticmethod
    def _state_fingerprint(target: GoogleWorkspaceUserLookupResult, flag: bool) -> str:
        state = {
            "id": target.id,
            "customer_id": target.customer_id,
            "primary_email": target.primary_email.casefold(),
            "suspended": target.suspended,
            "archived": target.archived,
            "deleted": target.deletion_time.isoformat() if target.deletion_time else None,
            "guest": target.is_guest_user,
            "super_admin": target.is_super_admin,
            "delegated_admin": target.is_delegated_admin,
            "change_password_at_next_login": flag,
        }
        return GoogleWorkspaceUserPasswordService._digest(state)

    @staticmethod
    def _intent(reason: PasswordReason, flag: bool) -> dict[str, Any]:
        return {"reason": reason, "change_password_at_next_login": flag}

    @staticmethod
    def _digest(value: dict[str, Any]) -> str:
        return hashlib.sha256(
            json.dumps(value, separators=(",", ":"), sort_keys=True).encode("utf-8")
        ).hexdigest()

    @staticmethod
    def _validate_reason(reason: str) -> None:
        if reason not in REASONS:
            raise GoogleWorkspaceError(GoogleWorkspaceErrorCode.GOOGLE_USER_PASSWORD_INPUT_INVALID)

    @staticmethod
    def _validate_password(password: str) -> None:
        if not isinstance(password, str) or not 8 <= len(password) <= 100:
            raise GoogleWorkspaceError(GoogleWorkspaceErrorCode.GOOGLE_USER_PASSWORD_INPUT_INVALID)
        if any(ord(character) < 32 or ord(character) > 126 for character in password):
            raise GoogleWorkspaceError(GoogleWorkspaceErrorCode.GOOGLE_USER_PASSWORD_INPUT_INVALID)

    def _status(self, confirmation_id: UUID, status: str, token_digest: str) -> bool:
        return set_confirmation_status(
            self.db,
            GoogleWorkspaceUserUpdateConfirmation,
            confirmation_id,
            status,  # type: ignore[arg-type]
            token_digest=token_digest,
        )

    @staticmethod
    def _aware(value: datetime) -> datetime:
        return value if value.tzinfo is not None else value.replace(tzinfo=UTC)

    @staticmethod
    def _close(client: Any | None, organization_id: UUID) -> None:
        if client is None:
            return
        close = getattr(client, "close", None)
        if callable(close):
            try:
                close()
            except Exception:
                logger.warning(
                    "Closing password-operation client failed organization_id=%s",
                    organization_id,
                )
