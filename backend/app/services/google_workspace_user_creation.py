from __future__ import annotations

import logging
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Literal
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.api.deps import user_can_admin_customer
from app.connectors.google_workspace_client import GoogleWorkspaceClientFactory
from app.connectors.google_workspace_credentials import (
    DIRECTORY_USER_READONLY_SCOPE,
    DIRECTORY_USER_WRITE_SCOPE,
)
from app.connectors.google_workspace_errors import (
    GoogleWorkspaceError,
    GoogleWorkspaceErrorCode,
    map_google_api_error,
)
from app.models import (
    ConnectorConfig,
    GoogleWorkspaceUserCreationConfirmation,
    GoogleWorkspaceUserUpdateConfirmation,
    Organization,
    User,
)
from app.services.google_workspace_address_claims import group_alias_claim_exists
from app.services.google_workspace_domains import GoogleWorkspaceDomains
from app.services.google_workspace_mutation_safety import (
    RECONCILIATION_BACKOFF_SECONDS,
    RECONCILIATION_MAX_WAIT_SECONDS,
    BoundedReconciliationWindow,
    ConfirmationReissueConflict,
    acquire_mutation_claim_lock,
    confirmation_blocks_new_preview,
    confirmation_claim_is_active,
    confirmation_is_expired,
    confirmation_token_digest,
    consume_confirmation,
    finish_confirmation_execution,
    is_ambiguous_mutation_error,
    issue_confirmation,
    orgunit_claim,
    orgunit_delete_is_active,
    reissue_confirmation,
    reject_pending_confirmation,
    set_confirmation_status,
)
from app.services.google_workspace_orgunits import (
    GoogleWorkspaceOrganizationalUnits,
    OrganizationalUnit,
    is_workspace_guests_organizational_unit_or_descendant,
)
from app.services.google_workspace_user_lookup import (
    GoogleWorkspaceUserLookup,
    GoogleWorkspaceUserLookupResult,
)

logger = logging.getLogger(__name__)
CREATED_USER_FIELDS = (
    "id,primaryEmail,customerId,name(fullName,givenName,familyName),orgUnitPath,"
    "changePasswordAtNextLogin,isAdmin,isDelegatedAdmin,isGuestUser"
)
DELETED_USER_FIELDS = "users(id,primaryEmail,customerId,aliases,nonEditableAliases,deletionTime)"


@dataclass(frozen=True)
class UserCreationPreview:
    primary_email: str
    given_name: str
    family_name: str
    domain_name: str
    org_unit_id: str
    org_unit_path: str
    change_password_at_next_login: bool
    domain_verified: bool
    collision_check: Literal["no_directory_user_found"]
    confirmation_token: str
    expires_at: datetime
    effect: str


@dataclass(frozen=True)
class UserCreationResult:
    google_user_id: str
    primary_email: str
    full_name: str | None
    org_unit_path: str
    change_password_at_next_login: bool
    outcome: Literal["created"]
    message: str


@dataclass(frozen=True)
class UserCreationReconciliationResult:
    status: Literal["observed_unattributed", "not_observed", "unknown"]
    primary_email: str
    observed_google_user_id: str | None
    attempts: int
    correlation_id: str
    message: str


class UserCreationError(GoogleWorkspaceError):
    def __init__(
        self,
        code: GoogleWorkspaceErrorCode,
        target_email: str | None = None,
        *,
        retryable: bool = False,
        google_reason: str | None = None,
    ) -> None:
        self.target_email = target_email
        super().__init__(code, retryable=retryable, google_reason=google_reason)


class UserCreationAmbiguousError(UserCreationError):
    def __init__(self, code: GoogleWorkspaceErrorCode, correlation_id: UUID, target_email: str):
        self.correlation_id = str(correlation_id)
        super().__init__(code, target_email)


class UserCreationReconciliationError(UserCreationError):
    def __init__(
        self,
        code: GoogleWorkspaceErrorCode,
        correlation_id: UUID,
        attempts: int,
        target_email: str,
        *,
        retryable: bool = False,
    ) -> None:
        self.correlation_id = str(correlation_id)
        self.attempts = attempts
        super().__init__(code, target_email, retryable=retryable)


class GoogleWorkspaceUserCreationService:
    """Create one standard user through a tenant-bound, password-safe confirmation."""

    def __init__(
        self,
        db: Session,
        client_factory: GoogleWorkspaceClientFactory,
        user_lookup: GoogleWorkspaceUserLookup,
        domains: GoogleWorkspaceDomains,
        orgunits: GoogleWorkspaceOrganizationalUnits,
    ) -> None:
        self.db = db
        self.client_factory = client_factory
        self.user_lookup = user_lookup
        self.domains = domains
        self.orgunits = orgunits

    @classmethod
    def from_settings(cls, db: Session) -> GoogleWorkspaceUserCreationService:
        factory = GoogleWorkspaceClientFactory.from_settings(db)
        lookup = GoogleWorkspaceUserLookup(factory)
        return cls(
            db,
            factory,
            lookup,
            GoogleWorkspaceDomains(db, factory, lookup),
            GoogleWorkspaceOrganizationalUnits(db, factory, lookup),
        )

    def preview_creation(
        self,
        *,
        actor: User,
        organization_id: UUID,
        given_name: str,
        family_name: str,
        primary_email: str,
        domain_name: str,
        org_unit_id: str,
        change_password_at_next_login: bool,
    ) -> UserCreationPreview:
        given, family, email, domain = self._normalize_input(
            given_name, family_name, primary_email, domain_name, change_password_at_next_login
        )
        # Check durable local claims after tenant authorization but before credential resolution
        # or remote calls. An unresolved address must not be resubmitted merely because its
        # operator token expired.
        self._authorized_organization_connector(actor, organization_id)
        acquire_mutation_claim_lock(self.db, organization_id, f"address:{email}")
        rename_claim = self.db.scalar(
            select(GoogleWorkspaceUserUpdateConfirmation).where(
                GoogleWorkspaceUserUpdateConfirmation.organization_id == organization_id,
                GoogleWorkspaceUserUpdateConfirmation.destination_email_key == email,
            )
        )
        if (
            rename_claim is not None
            and confirmation_claim_is_active(rename_claim.status, rename_claim.expires_at)
        ) or group_alias_claim_exists(self.db, organization_id=organization_id, address=email):
            raise UserCreationError(
                GoogleWorkspaceErrorCode.GOOGLE_USER_CREATE_ADDRESS_CONFLICT, email
            )
        statement = select(GoogleWorkspaceUserCreationConfirmation).where(
            GoogleWorkspaceUserCreationConfirmation.organization_id == organization_id,
            GoogleWorkspaceUserCreationConfirmation.target_email_key == email,
        )
        confirmation = self.db.scalar(statement)
        if confirmation is not None and self._confirmation_blocks_new_preview(confirmation):
            raise UserCreationError(
                GoogleWorkspaceErrorCode.GOOGLE_USER_CREATE_CONFIRMATION_USED, email
            )
        organization, connector, google_customer_id, orgunit = self._resolve_context(
            actor, organization_id, domain, org_unit_id
        )
        if email.rsplit("@", 1)[1] != domain:
            raise UserCreationError(
                GoogleWorkspaceErrorCode.GOOGLE_USER_CREATE_DOMAIN_INVALID, email
            )
        self._ensure_address_available(actor, organization_id, google_customer_id, email)
        # Cross-workflow OU claim (lock order: address < orgunit): no new user in an OU whose
        # delete is pending or unresolved.
        acquire_mutation_claim_lock(self.db, organization_id, orgunit_claim(orgunit.id))
        if orgunit_delete_is_active(
            self.db, organization_id=organization_id, org_unit_id=orgunit.id
        ):
            raise UserCreationError(GoogleWorkspaceErrorCode.GOOGLE_ORGUNIT_DELETE_PENDING, email)

        grant = issue_confirmation()
        values = {
            "customer_id": organization.customer_id,
            "connector_config_id": connector.id,
            "connector_config_revision": connector.connection_config_revision,
            "actor_user_id": actor.id,
            "google_customer_id": google_customer_id,
            "target_primary_email": email,
            "given_name": given,
            "family_name": family,
            "domain_name": domain,
            "org_unit_id": orgunit.id,
            "org_unit_path": orgunit.path,
            "change_password_at_next_login": True,
            "token_digest": grant.token_digest,
            "status": "pending",
            "expires_at": grant.expires_at,
            "consumed_at": None,
            "created_google_user_id": None,
        }
        try:
            if confirmation is None:
                confirmation = GoogleWorkspaceUserCreationConfirmation(
                    organization_id=organization_id, target_email_key=email, **values
                )
                self.db.add(confirmation)
            else:
                reissue_confirmation(
                    self.db, GoogleWorkspaceUserCreationConfirmation, confirmation, values
                )
            self.db.commit()
        except (IntegrityError, ConfirmationReissueConflict):
            self.db.rollback()
            raise UserCreationError(
                GoogleWorkspaceErrorCode.GOOGLE_USER_CREATE_CONFIRMATION_USED, email
            ) from None

        return UserCreationPreview(
            primary_email=email,
            given_name=given,
            family_name=family,
            domain_name=domain,
            org_unit_id=orgunit.id,
            org_unit_path=orgunit.path,
            change_password_at_next_login=True,
            domain_verified=True,
            collision_check="no_directory_user_found",
            confirmation_token=grant.token,
            expires_at=grant.expires_at,
            effect=(
                "Google Workspace will create one standard user. Tenant policy may automatically "
                "assign licenses, services, or billing; WGASuite does not assign them explicitly."
            ),
        )

    def execute_creation(
        self,
        *,
        actor: User,
        organization_id: UUID,
        confirmation_token: str,
        initial_password: str,
    ) -> UserCreationResult:
        digest = confirmation_token_digest(confirmation_token)
        confirmation = self.db.scalar(
            select(GoogleWorkspaceUserCreationConfirmation).where(
                GoogleWorkspaceUserCreationConfirmation.token_digest == digest,
                GoogleWorkspaceUserCreationConfirmation.organization_id == organization_id,
                GoogleWorkspaceUserCreationConfirmation.actor_user_id == actor.id,
            )
        )
        if confirmation is None:
            raise UserCreationError(
                GoogleWorkspaceErrorCode.GOOGLE_USER_CREATE_CONFIRMATION_INVALID
            )
        if confirmation.status != "pending":
            raise UserCreationError(
                GoogleWorkspaceErrorCode.GOOGLE_USER_CREATE_CONFIRMATION_USED,
                confirmation.target_primary_email,
            )
        if confirmation_is_expired(confirmation.expires_at):
            set_confirmation_status(
                self.db,
                GoogleWorkspaceUserCreationConfirmation,
                confirmation.id,
                "expired",
                token_digest=digest,
            )
            raise UserCreationError(
                GoogleWorkspaceErrorCode.GOOGLE_USER_CREATE_CONFIRMATION_EXPIRED,
                confirmation.target_primary_email,
            )
        self._validate_password(initial_password)
        try:
            organization, connector, google_customer_id, orgunit = self._resolve_context(
                actor,
                organization_id,
                confirmation.domain_name,
                confirmation.org_unit_id,
            )
            self._ensure_address_available(
                actor, organization_id, google_customer_id, confirmation.target_primary_email
            )
        except GoogleWorkspaceError:
            set_confirmation_status(
                self.db,
                GoogleWorkspaceUserCreationConfirmation,
                confirmation.id,
                "rejected",
                token_digest=digest,
            )
            raise
        if (
            organization.customer_id != confirmation.customer_id
            or connector.id != confirmation.connector_config_id
            or connector.connection_config_revision != confirmation.connector_config_revision
            or google_customer_id != confirmation.google_customer_id
            or orgunit.id != confirmation.org_unit_id
            or orgunit.path != confirmation.org_unit_path
        ):
            set_confirmation_status(
                self.db,
                GoogleWorkspaceUserCreationConfirmation,
                confirmation.id,
                "rejected",
                token_digest=digest,
            )
            raise UserCreationError(
                GoogleWorkspaceErrorCode.GOOGLE_USER_CREATE_STATE_CHANGED,
                confirmation.target_primary_email,
            )
        acquire_mutation_claim_lock(
            self.db, organization_id, f"address:{confirmation.target_email_key}"
        )
        acquire_mutation_claim_lock(self.db, organization_id, orgunit_claim(orgunit.id))
        if orgunit_delete_is_active(
            self.db, organization_id=organization_id, org_unit_id=orgunit.id
        ):
            reject_pending_confirmation(
                self.db,
                GoogleWorkspaceUserCreationConfirmation,
                confirmation.id,
                "rejected",
                token_digest=digest,
            )
            raise UserCreationError(
                GoogleWorkspaceErrorCode.GOOGLE_ORGUNIT_DELETE_PENDING,
                confirmation.target_primary_email,
            )
        if not consume_confirmation(
            self.db,
            GoogleWorkspaceUserCreationConfirmation,
            confirmation_id=confirmation.id,
            token_digest=digest,
        ):
            raise UserCreationError(
                GoogleWorkspaceErrorCode.GOOGLE_USER_CREATE_CONFIRMATION_USED,
                confirmation.target_primary_email,
            )
        try:
            response = self._write_user(actor, organization_id, confirmation, initial_password)
        except GoogleWorkspaceError as error:
            outcome = "unknown" if is_ambiguous_mutation_error(error) else "failed"
            set_confirmation_status(
                self.db,
                GoogleWorkspaceUserCreationConfirmation,
                confirmation.id,
                outcome,
                token_digest=digest,
            )
            if outcome == "unknown":
                raise UserCreationAmbiguousError(
                    error.code, confirmation.id, confirmation.target_primary_email
                ) from None
            raise UserCreationError(
                error.code,
                confirmation.target_primary_email,
                retryable=error.retryable,
                google_reason=error.google_reason,
            ) from None
        try:
            google_user_id = self._validate_insert_response(response, confirmation)
        except UserCreationAmbiguousError:
            set_confirmation_status(
                self.db,
                GoogleWorkspaceUserCreationConfirmation,
                confirmation.id,
                "unknown",
                token_digest=digest,
            )
            raise
        try:
            verified = self.user_lookup.lookup_by_id(
                actor=actor, organization_id=organization_id, user_id=google_user_id
            )
        except GoogleWorkspaceError:
            set_confirmation_status(
                self.db,
                GoogleWorkspaceUserCreationConfirmation,
                confirmation.id,
                "unknown",
                token_digest=digest,
            )
            raise UserCreationAmbiguousError(
                GoogleWorkspaceErrorCode.GOOGLE_API_ERROR,
                confirmation.id,
                confirmation.target_primary_email,
            ) from None
        if not self._matches_verified_user(verified, confirmation):
            set_confirmation_status(
                self.db,
                GoogleWorkspaceUserCreationConfirmation,
                confirmation.id,
                "unknown",
                token_digest=digest,
            )
            raise UserCreationAmbiguousError(
                GoogleWorkspaceErrorCode.GOOGLE_API_ERROR,
                confirmation.id,
                confirmation.target_primary_email,
            )
        finish_confirmation_execution(
            self.db,
            GoogleWorkspaceUserCreationConfirmation,
            confirmation.id,
            "succeeded",
            token_digest=digest,
            values={"created_google_user_id": verified.id},
        )
        return UserCreationResult(
            google_user_id=verified.id,
            primary_email=verified.primary_email,
            full_name=verified.full_name,
            org_unit_path=verified.org_unit_path or confirmation.org_unit_path,
            change_password_at_next_login=True,
            outcome="created",
            message=f"{verified.primary_email} was created and independently verified.",
        )

    def _resolve_context(
        self, actor: User, organization_id: UUID, domain_name: str, org_unit_id: str
    ) -> tuple[Organization, ConnectorConfig, str, OrganizationalUnit]:
        organization, connector = self._authorized_organization_connector(actor, organization_id)
        administrator = self.user_lookup.lookup(
            actor=actor, organization_id=organization_id, email=connector.admin_subject_email
        )
        if administrator.is_super_admin is not True:
            raise UserCreationError(GoogleWorkspaceErrorCode.GOOGLE_USER_CREATE_ADMIN_REQUIRED)
        inventory = self.domains.list_inventory(actor=actor, organization_id=organization_id)
        normalized_domain = domain_name.strip().casefold()
        domain = next(
            (item for item in inventory.domains if item.name.casefold() == normalized_domain), None
        )
        if (
            domain is None
            or domain.verified is not True
            or domain.kind not in {"primary", "secondary"}
        ):
            raise UserCreationError(GoogleWorkspaceErrorCode.GOOGLE_USER_CREATE_DOMAIN_INVALID)
        orgunit = self.orgunits.get_organizational_unit(
            actor=actor, organization_id=organization_id, org_unit_id=org_unit_id
        )
        if is_workspace_guests_organizational_unit_or_descendant(orgunit):
            raise UserCreationError(GoogleWorkspaceErrorCode.GOOGLE_USER_CREATE_ORGUNIT_INVALID)
        return organization, connector, administrator.customer_id, orgunit

    def _authorized_organization_connector(
        self, actor: User, organization_id: UUID
    ) -> tuple[Organization, ConnectorConfig]:
        organization = self.db.get(Organization, organization_id)
        if organization is None:
            raise GoogleWorkspaceError(GoogleWorkspaceErrorCode.ORGANIZATION_NOT_FOUND)
        if organization.customer_id is None or not user_can_admin_customer(
            actor, organization.customer_id
        ):
            raise GoogleWorkspaceError(GoogleWorkspaceErrorCode.ORGANIZATION_ACCESS_DENIED)
        connector = self.db.scalar(
            select(ConnectorConfig).where(
                ConnectorConfig.organization_id == organization_id,
                ConnectorConfig.connector_type == "google_workspace",
            )
        )
        if connector is None or not connector.admin_subject_email:
            raise GoogleWorkspaceError(GoogleWorkspaceErrorCode.CONNECTOR_NOT_CONFIGURED)
        return organization, connector

    def _ensure_address_available(
        self, actor: User, organization_id: UUID, google_customer_id: str, email: str
    ) -> None:
        try:
            self.user_lookup.lookup(actor=actor, organization_id=organization_id, email=email)
        except GoogleWorkspaceError as error:
            if error.code != GoogleWorkspaceErrorCode.GOOGLE_USER_NOT_FOUND:
                raise
        else:
            raise UserCreationError(
                GoogleWorkspaceErrorCode.GOOGLE_USER_CREATE_ADDRESS_CONFLICT, email
            )
        self._ensure_no_deleted_user(actor, organization_id, google_customer_id, email)

    def _ensure_no_deleted_user(
        self, actor: User, organization_id: UUID, google_customer_id: str, email: str
    ) -> None:
        client: Any | None = None
        try:
            client = self.client_factory.for_directory_users(
                actor=actor,
                organization_id=organization_id,
                scopes=(DIRECTORY_USER_READONLY_SCOPE,),
            )
            response = (
                client.users()
                .list(
                    customer=google_customer_id,
                    showDeleted="true",
                    query=f"email='{email}'",
                    maxResults=2,
                    fields=DELETED_USER_FIELDS,
                )
                .execute(num_retries=0)
            )
            users = response.get("users", []) if isinstance(response, dict) else None
            if not isinstance(users, list):
                raise GoogleWorkspaceError(GoogleWorkspaceErrorCode.GOOGLE_API_ERROR)
            for value in users:
                if not isinstance(value, dict) or value.get("customerId") != google_customer_id:
                    raise GoogleWorkspaceError(GoogleWorkspaceErrorCode.GOOGLE_TENANT_MISMATCH)
                addresses = [
                    value.get("primaryEmail"),
                    *value.get("aliases", []),
                    *value.get("nonEditableAliases", []),
                ]
                if any(isinstance(item, str) and item.casefold() == email for item in addresses):
                    raise UserCreationError(
                        GoogleWorkspaceErrorCode.GOOGLE_USER_CREATE_DELETED_CONFLICT, email
                    )
        except GoogleWorkspaceError:
            raise
        except Exception as error:
            raise map_google_api_error(error) from None
        finally:
            self._close_client(client, organization_id)

    def _write_user(
        self,
        actor: User,
        organization_id: UUID,
        confirmation: GoogleWorkspaceUserCreationConfirmation,
        initial_password: str,
    ) -> Any:
        client: Any | None = None
        try:
            client = self.client_factory.for_directory_users(
                actor=actor,
                organization_id=organization_id,
                scopes=(DIRECTORY_USER_WRITE_SCOPE,),
            )
            body = {
                "primaryEmail": confirmation.target_primary_email,
                "name": {
                    "givenName": confirmation.given_name,
                    "familyName": confirmation.family_name,
                },
                "password": initial_password,
                "changePasswordAtNextLogin": True,
                "orgUnitPath": confirmation.org_unit_path,
            }
            return (
                client.users()
                .insert(
                    body=body,
                    resolveConflictAccount=False,
                    fields=CREATED_USER_FIELDS,
                )
                .execute(num_retries=0)
            )
        except GoogleWorkspaceError:
            raise
        except Exception as error:
            raise map_google_api_error(error) from None
        finally:
            self._close_client(client, organization_id)

    @staticmethod
    def _confirmation_blocks_new_preview(
        confirmation: GoogleWorkspaceUserCreationConfirmation,
    ) -> bool:
        # A submitted or uncertain create must remain a durable address claim even after the
        # five-minute operator token expires. Only a definitive failure/rejection/expiry may be
        # replaced. This prevents a second users.insert while an earlier outcome is unresolved.
        if confirmation.status in {"executing", "succeeded", "unknown", "reconciled"}:
            return True
        return confirmation_blocks_new_preview(confirmation.status, confirmation.expires_at)

    @staticmethod
    def _normalize_input(
        given_name: str,
        family_name: str,
        primary_email: str,
        domain_name: str,
        change_password_at_next_login: bool,
    ) -> tuple[str, str, str, str]:
        given = given_name.strip()
        family = family_name.strip()
        email = primary_email.strip().casefold()
        domain = domain_name.strip().casefold()
        if not given or not family or len(given) > 60 or len(family) > 60:
            raise UserCreationError(GoogleWorkspaceErrorCode.GOOGLE_USER_CREATE_INPUT_INVALID)
        if any(ord(character) < 32 for character in given + family):
            raise UserCreationError(GoogleWorkspaceErrorCode.GOOGLE_USER_CREATE_INPUT_INVALID)
        if not change_password_at_next_login:
            raise UserCreationError(GoogleWorkspaceErrorCode.GOOGLE_USER_CREATE_INPUT_INVALID)
        return given, family, email, domain

    @staticmethod
    def _validate_password(password: str) -> None:
        if not isinstance(password, str) or not 8 <= len(password) <= 100:
            raise UserCreationError(GoogleWorkspaceErrorCode.GOOGLE_USER_CREATE_PASSWORD_INVALID)
        if any(ord(character) < 32 or ord(character) > 126 for character in password):
            raise UserCreationError(GoogleWorkspaceErrorCode.GOOGLE_USER_CREATE_PASSWORD_INVALID)

    @staticmethod
    def _validate_insert_response(
        response: Any, confirmation: GoogleWorkspaceUserCreationConfirmation
    ) -> str:
        if not isinstance(response, dict):
            raise UserCreationAmbiguousError(
                GoogleWorkspaceErrorCode.GOOGLE_API_ERROR,
                confirmation.id,
                confirmation.target_primary_email,
            )
        google_id = response.get("id")
        if (
            not isinstance(google_id, str)
            or response.get("customerId") != confirmation.google_customer_id
            or not isinstance(response.get("primaryEmail"), str)
            or response["primaryEmail"].casefold() != confirmation.target_email_key
        ):
            raise UserCreationAmbiguousError(
                GoogleWorkspaceErrorCode.GOOGLE_API_ERROR,
                confirmation.id,
                confirmation.target_primary_email,
            )
        return google_id

    @staticmethod
    def _matches_verified_user(
        user: GoogleWorkspaceUserLookupResult,
        confirmation: GoogleWorkspaceUserCreationConfirmation,
    ) -> bool:
        profile = user.profile
        return (
            user.customer_id == confirmation.google_customer_id
            and user.primary_email.casefold() == confirmation.target_email_key
            and user.org_unit_path == confirmation.org_unit_path
            and user.is_super_admin is False
            and user.is_delegated_admin is False
            and user.is_guest_user is False
            and profile is not None
            and profile.first_name.value == confirmation.given_name
            and profile.last_name.value == confirmation.family_name
            and profile.password_change_required.value is True
        )

    @staticmethod
    def _close_client(client: Any | None, organization_id: UUID) -> None:
        if client is None:
            return
        close = getattr(client, "close", None)
        if callable(close):
            try:
                close()
            except Exception:
                logger.warning(
                    "Closing Google user-creation client failed organization_id=%s",
                    organization_id,
                )


class GoogleWorkspaceUserCreationReconciliationService:
    def __init__(
        self,
        db: Session,
        service: GoogleWorkspaceUserCreationService,
        *,
        poll_delays: Sequence[float] = RECONCILIATION_BACKOFF_SECONDS,
        max_wait_seconds: float = RECONCILIATION_MAX_WAIT_SECONDS,
        sleeper: Callable[[float], None] = time.sleep,
        monotonic: Callable[[], float] = time.monotonic,
    ) -> None:
        self.db = db
        self.service = service
        self.poll_delays = tuple(poll_delays)
        self.max_wait_seconds = max_wait_seconds
        self.sleeper = sleeper
        self.monotonic = monotonic

    @classmethod
    def from_settings(cls, db: Session) -> GoogleWorkspaceUserCreationReconciliationService:
        return cls(db, GoogleWorkspaceUserCreationService.from_settings(db))

    def reconcile_creation(
        self, *, actor: User, organization_id: UUID, confirmation_token: str
    ) -> UserCreationReconciliationResult:
        confirmation = self.db.scalar(
            select(GoogleWorkspaceUserCreationConfirmation).where(
                GoogleWorkspaceUserCreationConfirmation.token_digest
                == confirmation_token_digest(confirmation_token),
                GoogleWorkspaceUserCreationConfirmation.organization_id == organization_id,
                GoogleWorkspaceUserCreationConfirmation.actor_user_id == actor.id,
            )
        )
        if confirmation is None:
            raise UserCreationError(
                GoogleWorkspaceErrorCode.GOOGLE_USER_CREATE_RECONCILIATION_NOT_AVAILABLE
            )
        if confirmation_is_expired(confirmation.expires_at):
            raise UserCreationReconciliationError(
                GoogleWorkspaceErrorCode.GOOGLE_USER_CREATE_RECONCILIATION_EXPIRED,
                confirmation.id,
                0,
                confirmation.target_primary_email,
            )
        if confirmation.status not in {"unknown", "executing"}:
            raise UserCreationReconciliationError(
                GoogleWorkspaceErrorCode.GOOGLE_USER_CREATE_RECONCILIATION_NOT_AVAILABLE,
                confirmation.id,
                0,
                confirmation.target_primary_email,
            )
        organization = self.db.get(Organization, organization_id)
        if (
            organization is None
            or organization.customer_id != confirmation.customer_id
            or not user_can_admin_customer(actor, confirmation.customer_id)
        ):
            raise UserCreationReconciliationError(
                GoogleWorkspaceErrorCode.ORGANIZATION_ACCESS_DENIED,
                confirmation.id,
                0,
                confirmation.target_primary_email,
            )
        attempts = 0
        window = BoundedReconciliationWindow(
            poll_delays=self.poll_delays,
            max_wait_seconds=self.max_wait_seconds,
            sleeper=self.sleeper,
            monotonic=self.monotonic,
        )
        for attempt in window.attempts():
            attempts = attempt.number
            try:
                observed = self.service.user_lookup.lookup(
                    actor=actor,
                    organization_id=organization_id,
                    email=confirmation.target_primary_email,
                )
            except GoogleWorkspaceError as error:
                if error.code == GoogleWorkspaceErrorCode.GOOGLE_USER_NOT_FOUND:
                    continue
                if error.retryable and attempts < len(self.poll_delays):
                    continue
                raise UserCreationReconciliationError(
                    error.code,
                    confirmation.id,
                    attempts,
                    confirmation.target_primary_email,
                    retryable=error.retryable,
                ) from None
            if not self.service._matches_verified_user(observed, confirmation):
                return self._result(confirmation, "unknown", None, attempts)
            return self._result(confirmation, "observed_unattributed", observed.id, attempts)
        return self._result(confirmation, "not_observed", None, attempts)

    @staticmethod
    def _result(
        confirmation: GoogleWorkspaceUserCreationConfirmation,
        status: Literal["observed_unattributed", "not_observed", "unknown"],
        observed_google_user_id: str | None,
        attempts: int,
    ) -> UserCreationReconciliationResult:
        messages = {
            "observed_unattributed": (
                "A matching account now exists, but a timed-out creation cannot be conclusively "
                "attributed to this request. Do not retry; review the account manually."
            ),
            "not_observed": (
                "No matching account was observed during bounded reconciliation. The original "
                "write outcome remains unknown; do not retry automatically."
            ),
            "unknown": (
                "An account exists at the address but does not match the approved creation "
                "fields. The outcome remains unknown and requires operator review."
            ),
        }
        return UserCreationReconciliationResult(
            status=status,
            primary_email=confirmation.target_primary_email,
            observed_google_user_id=observed_google_user_id,
            attempts=attempts,
            correlation_id=str(confirmation.id),
            message=messages[status],
        )
