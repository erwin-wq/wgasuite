"""GW-006.3 guarded restore (undelete) of one deleted Directory user.

Contract: the highest WGASuite role (``platform_admin``, owner decision 2026-12-19) with access to
the tenant, a delegated administrator that Google reports
as a super administrator (both the user record and the role-assignment inventory must agree),
recent WGASuite reauthentication with a restore-only purpose bound to the exact session, tenant,
connector revision and immutable target, the deleted record resolved by immutable ID inside the
estimated restore window, an unclaimed and unused last primary address, a verified non-guest
target organizational unit, an explicit restore-limits acknowledgement, a typed confirmation, a
digest-only single-use confirmation and exactly one ``users.undelete`` with retries disabled.

Former administrators may be restored (owner decision 2026-12-19). Their former role, or an
unknown admin flag, is surfaced as an explicit warning that administrator privileges can return
with the account; the restore itself stays limited to a Google super administrator.

A successful restore is reported as Google accepting the request for the *account*. WGASuite never
claims that mail, Drive, licenses, aliases, group memberships or app access were fully restored.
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

from app.api.deps import is_platform_admin
from app.connectors.google_workspace_credentials import (
    DIRECTORY_GROUP_READONLY_SCOPE,
    DIRECTORY_USER_WRITE_SCOPE,
)
from app.connectors.google_workspace_errors import (
    GoogleWorkspaceError,
    GoogleWorkspaceErrorCode,
    map_google_api_error,
)
from app.core.config import Settings, get_settings
from app.models import (
    ConnectorConfig,
    GoogleWorkspaceGroupAliasConfirmation,
    GoogleWorkspaceUserCreationConfirmation,
    GoogleWorkspaceUserUpdateConfirmation,
    Organization,
    User,
    WorkspaceTenantReauthenticationGrant,
)
from app.services.google_workspace_address_claims import group_creation_claim_exists
from app.services.google_workspace_deleted_users import (
    RESTORE_WINDOW_NOTICE,
    GoogleWorkspaceDeletedUser,
    GoogleWorkspaceDeletedUsers,
)
from app.services.google_workspace_mutation_safety import (
    RECONCILIATION_REQUEST_TIMEOUT_SECONDS,
    BoundedReconciliationWindow,
    ConfirmationReissueConflict,
    acquire_mutation_claim_lock,
    confirmation_blocks_new_preview,
    confirmation_claim_is_active,
    confirmation_is_expired,
    confirmation_token_digest,
    conflicting_user_mutation_exists,
    consume_confirmation,
    is_ambiguous_mutation_error,
    issue_confirmation,
    orgunit_claim,
    orgunit_delete_is_active,
    reissue_confirmation,
    set_confirmation_status,
)
from app.services.google_workspace_orgunits import (
    ORGUNIT_ID_PATTERN,
    GoogleWorkspaceOrganizationalUnits,
    OrganizationalUnit,
    is_workspace_guests_organizational_unit_or_descendant,
)
from app.services.google_workspace_user_lifecycle import (
    UNDELETE_REAUTH_PURPOSE,
    authorize_locally,
    canonical_digest,
    confirmation_is_unresolved,
    consume_reauthentication_grant,
    finalize_unresolved_confirmation,
    granted_customer_privileges,
    issue_reauthentication_grant,
    tenant_connector,
)
from app.services.google_workspace_user_update import GoogleWorkspaceUserUpdateService
from app.services.passwords import verify_password

logger = logging.getLogger(__name__)
OPERATION = "user_undelete"
COMPLETED_STATUSES = frozenset({"succeeded", "reconciled"})
UndeleteReason = Literal[
    "deleted_in_error", "offboarding_reversed", "security_review_cleared", "business_request"
]
REASONS = frozenset(
    {"deleted_in_error", "offboarding_reversed", "security_review_cleared", "business_request"}
)
RESTORE_LIMIT_WARNINGS = (
    "Google restores the account itself into the selected organizational unit. WGASuite does not "
    "claim that mail, Drive, calendars, licenses, aliases, group memberships or app access are "
    "fully restored.",
    "Data that was transferred, exported and removed, or already purged by Google is not "
    "returned. Verify mail, files, license and group memberships in Google Workspace afterwards.",
    "Review the restored account's sign-in status, password and recovery settings before handing "
    "it back to its owner.",
    RESTORE_WINDOW_NOTICE,
)
FormerAdministrator = Literal["none", "super_admin", "delegated_admin", "unknown"]
FORMER_ADMIN_WARNINGS: dict[str, str] = {
    "super_admin": (
        "This account was a super administrator when it was deleted. Its super-administrator "
        "privileges can return with the account; review its admin roles immediately after the "
        "restore."
    ),
    "delegated_admin": (
        "This account was a delegated administrator when it was deleted. Its administrator role "
        "assignments can return with the account; review them immediately after the restore."
    ),
    "unknown": (
        "Google did not report whether this account was an administrator. Treat it as a possible "
        "administrator: privileges can return with the account; review its admin roles "
        "immediately after the restore."
    ),
}


def former_administrator(deleted: GoogleWorkspaceDeletedUser) -> FormerAdministrator:
    """Classify the deleted record's admin flags; unknown flags are never assumed safe."""

    if deleted.was_super_admin is True:
        return "super_admin"
    if deleted.was_delegated_admin is True:
        return "delegated_admin"
    if deleted.was_super_admin is False and deleted.was_delegated_admin is False:
        return "none"
    return "unknown"


@dataclass(frozen=True)
class UserUndeleteReauthenticationResult:
    reauthentication_token: str
    expires_at: datetime


@dataclass(frozen=True)
class UserUndeletePreview:
    target_google_id: str
    primary_email: str
    full_name: str | None
    previous_org_unit_path: str | None
    deletion_time: datetime
    restore_window_ends_at: datetime
    org_unit_id: str
    org_unit_path: str
    reason: UndeleteReason
    typed_confirmation: str
    confirmation_token: str
    expires_at: datetime
    effect: str
    former_administrator: FormerAdministrator = "none"
    restore_warnings: list[str] = field(default_factory=lambda: list(RESTORE_LIMIT_WARNINGS))
    replaced_completed_delete: bool = False


@dataclass(frozen=True)
class UserUndeleteResult:
    target_google_id: str
    primary_email: str
    org_unit_path: str
    outcome: Literal["restore_accepted"]
    message: str
    former_administrator: FormerAdministrator = "none"


@dataclass(frozen=True)
class UserUndeleteReconciliationResult:
    status: Literal["observed_active_unattributed", "observed_not_restored", "unknown"]
    target_google_id: str
    observed_state: Literal["active", "deleted", "not_found"] | None
    observed_org_unit_path: str | None
    attempts: int
    correlation_id: str
    message: str


class UserUndeleteAmbiguousError(GoogleWorkspaceError):
    def __init__(self, code: GoogleWorkspaceErrorCode, correlation_id: UUID):
        self.correlation_id = str(correlation_id)
        super().__init__(code)


@dataclass(frozen=True)
class _ResolvedRestore:
    organization: Organization
    connector: ConnectorConfig
    google_customer_id: str
    deleted: GoogleWorkspaceDeletedUser
    org_unit: OrganizationalUnit | None


class GoogleWorkspaceUserUndeleteService:
    """Guard the restore of one deleted, non-administrator user by immutable ID."""

    def __init__(
        self,
        db: Session,
        user_updates: GoogleWorkspaceUserUpdateService,
        deleted_users: GoogleWorkspaceDeletedUsers,
        orgunits: GoogleWorkspaceOrganizationalUnits,
        settings: Settings,
        reconciliation_window: BoundedReconciliationWindow | None = None,
    ) -> None:
        self.db = db
        self.user_updates = user_updates
        self.deleted_users = deleted_users
        self.orgunits = orgunits
        self.settings = settings
        self.reconciliation_window = reconciliation_window

    @classmethod
    def from_settings(cls, db: Session) -> GoogleWorkspaceUserUndeleteService:
        updates = GoogleWorkspaceUserUpdateService.from_settings(db)
        deleted = GoogleWorkspaceDeletedUsers(db, updates.client_factory, updates.user_lookup)
        orgunits = GoogleWorkspaceOrganizationalUnits(
            db, updates.client_factory, updates.user_lookup
        )
        return cls(db, updates, deleted, orgunits, get_settings())

    def reauthenticate(
        self,
        *,
        actor: User,
        organization_id: UUID,
        target_google_id: str,
        primary_email: str,
        password: str,
        session_binding: str,
    ) -> UserUndeleteReauthenticationResult:
        self._authorize(actor, organization_id)
        if not verify_password(password, actor.hashed_password):
            raise GoogleWorkspaceError(
                GoogleWorkspaceErrorCode.GOOGLE_USER_UNDELETE_REAUTHENTICATION_FAILED
            )
        resolved = self._resolve(actor, organization_id, target_google_id, primary_email, None)
        token, expires_at = issue_reauthentication_grant(
            self.db,
            self.settings,
            actor=actor,
            purpose=UNDELETE_REAUTH_PURPOSE,
            operation=OPERATION,
            organization=resolved.organization,
            connector=resolved.connector,
            target_google_id=resolved.deleted.id,
            session_binding=session_binding,
        )
        return UserUndeleteReauthenticationResult(token, expires_at)

    def preview(
        self,
        *,
        actor: User,
        organization_id: UUID,
        target_google_id: str,
        primary_email: str,
        org_unit_id: str,
        reason: UndeleteReason,
        restore_limits_acknowledged: bool,
        reauthentication_token: str,
        session_binding: str,
    ) -> UserUndeletePreview:
        self._validate_intent(reason, org_unit_id, restore_limits_acknowledged)
        resolved = self._resolve(
            actor, organization_id, target_google_id, primary_email, org_unit_id
        )
        deleted, unit = resolved.deleted, resolved.org_unit
        assert unit is not None
        acquire_mutation_claim_lock(self.db, organization_id, f"user:{deleted.id}")
        acquire_mutation_claim_lock(
            self.db, organization_id, f"address:{deleted.primary_email.casefold()}"
        )
        # Cross-workflow OU claim (lock order: user < address < orgunit): no restore into an OU
        # whose delete is pending or unresolved.
        acquire_mutation_claim_lock(self.db, organization_id, orgunit_claim(unit.id))
        if orgunit_delete_is_active(self.db, organization_id=organization_id, org_unit_id=unit.id):
            raise GoogleWorkspaceError(GoogleWorkspaceErrorCode.GOOGLE_ORGUNIT_DELETE_PENDING)
        existing = self.db.scalar(
            select(GoogleWorkspaceUserUpdateConfirmation).where(
                GoogleWorkspaceUserUpdateConfirmation.organization_id == organization_id,
                GoogleWorkspaceUserUpdateConfirmation.target_google_id == deleted.id,
            )
        )
        # Delete and restore share the per-target row. A *completed* delete (Google accepted it,
        # or reconciliation observed it) is final; its evidence lives in the audit log
        # (``google_workspace.user.deleted`` / ``...user_delete.reconciled``), so a restore preview
        # may replace the row instead of waiting out the delete's confirmation lifetime. A delete
        # that is still pending, executing or unknown keeps blocking with a dedicated code.
        replaces_completed_delete = (
            existing is not None
            and existing.operation == "user_delete"
            and existing.status in COMPLETED_STATUSES
        )
        if (
            existing is not None
            and existing.operation == "user_delete"
            and confirmation_claim_is_active(existing.status, existing.expires_at)
            and not replaces_completed_delete
        ):
            raise GoogleWorkspaceError(
                GoogleWorkspaceErrorCode.GOOGLE_USER_UNDELETE_DELETE_UNRESOLVED
            )
        if conflicting_user_mutation_exists(
            self.db,
            organization_id=organization_id,
            target_google_id=deleted.id,
            ignore_confirmation_id=existing.id
            if existing is not None and replaces_completed_delete
            else None,
            # A token/app-password delete has no ordering interaction with a restore, and an
            # unresolved one on a deleted user can only be reconciled after the restore.
            include_user_security=False,
        ):
            raise GoogleWorkspaceError(
                GoogleWorkspaceErrorCode.GOOGLE_USER_UNDELETE_CONFIRMATION_USED
            )
        self._ensure_address_unclaimed(organization_id, deleted.primary_email)
        if (
            existing is not None
            and not replaces_completed_delete
            and (
                existing.status in {"executing", "unknown"}
                or confirmation_blocks_new_preview(existing.status, existing.expires_at)
            )
        ):
            raise GoogleWorkspaceError(
                GoogleWorkspaceErrorCode.GOOGLE_USER_UNDELETE_CONFIRMATION_USED
            )
        grant = consume_reauthentication_grant(
            self.db,
            actor=actor,
            purpose=UNDELETE_REAUTH_PURPOSE,
            operation=OPERATION,
            organization=resolved.organization,
            connector=resolved.connector,
            target_google_id=deleted.id,
            token=reauthentication_token,
            session_binding=session_binding,
            error_code=GoogleWorkspaceErrorCode.GOOGLE_USER_UNDELETE_REAUTHENTICATION_REQUIRED,
        )
        confirmation_grant = issue_confirmation()
        values: dict[str, Any] = {
            "customer_id": resolved.organization.customer_id,
            "connector_config_id": resolved.connector.id,
            "connector_config_revision": resolved.connector.connection_config_revision,
            "actor_user_id": actor.id,
            "reauthentication_grant_id": grant.id,
            "google_customer_id": resolved.google_customer_id,
            "expected_primary_email": deleted.primary_email,
            "destination_email_key": None,
            "operation": OPERATION,
            "changed_fields": json.dumps(["account", "org_unit"], separators=(",", ":")),
            "requested_changes_digest": canonical_digest(
                self._intent(reason, org_unit_id, restore_limits_acknowledged)
            ),
            "state_fingerprint": self._state_fingerprint(resolved),
            "token_digest": confirmation_grant.token_digest,
            "status": "pending",
            "expires_at": confirmation_grant.expires_at,
            "consumed_at": None,
        }
        try:
            if existing is None:
                existing = GoogleWorkspaceUserUpdateConfirmation(
                    organization_id=organization_id, target_google_id=deleted.id, **values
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
                GoogleWorkspaceErrorCode.GOOGLE_USER_UNDELETE_CONFIRMATION_USED
            ) from None
        assert deleted.deletion_time is not None and deleted.restore_window_ends_at is not None
        former = former_administrator(deleted)
        warnings = list(RESTORE_LIMIT_WARNINGS)
        if former != "none":
            warnings.insert(0, FORMER_ADMIN_WARNINGS[former])
        return UserUndeletePreview(
            target_google_id=deleted.id,
            primary_email=deleted.primary_email,
            full_name=deleted.full_name,
            previous_org_unit_path=deleted.org_unit_path,
            deletion_time=deleted.deletion_time,
            restore_window_ends_at=deleted.restore_window_ends_at,
            org_unit_id=unit.id,
            org_unit_path=unit.path,
            reason=reason,
            typed_confirmation=self.typed_confirmation(deleted.primary_email),
            confirmation_token=confirmation_grant.token,
            expires_at=confirmation_grant.expires_at,
            effect=(
                f"Ask Google to restore this account into {unit.path} with one users.undelete "
                "request. WGASuite does not retry and does not restore or transfer data."
            ),
            former_administrator=former,
            restore_warnings=warnings,
            replaced_completed_delete=replaces_completed_delete,
        )

    def execute(
        self,
        *,
        actor: User,
        organization_id: UUID,
        confirmation_token: str,
        typed_confirmation: str,
        reason: UndeleteReason,
        org_unit_id: str,
        restore_limits_acknowledged: bool,
        session_binding: str,
    ) -> UserUndeleteResult:
        self._authorize(actor, organization_id)
        self._validate_intent(reason, org_unit_id, restore_limits_acknowledged)
        digest = confirmation_token_digest(confirmation_token)
        confirmation = self._pending_confirmation(
            actor,
            organization_id,
            confirmation_token,
            reason,
            org_unit_id,
            restore_limits_acknowledged,
        )
        try:
            resolved = self._resolve(
                actor,
                organization_id,
                confirmation.target_google_id,
                confirmation.expected_primary_email,
                org_unit_id,
            )
            self._ensure_address_unclaimed(organization_id, confirmation.expected_primary_email)
        except GoogleWorkspaceError as error:
            # The bound deleted record or its address no longer qualifies: the approval is dead.
            if error.code in STATE_DEPENDENT_CODES:
                self._status(confirmation.id, "rejected", digest)
                raise GoogleWorkspaceError(
                    GoogleWorkspaceErrorCode.GOOGLE_USER_UNDELETE_STATE_CHANGED
                ) from None
            raise
        self._validate_bound_state(confirmation, resolved, session_binding, digest)
        unit = resolved.org_unit
        assert unit is not None
        if typed_confirmation.strip().casefold() != self.typed_confirmation(
            resolved.deleted.primary_email
        ).casefold():
            raise GoogleWorkspaceError(
                GoogleWorkspaceErrorCode.GOOGLE_USER_UNDELETE_TYPED_CONFIRMATION_INVALID
            )
        acquire_mutation_claim_lock(self.db, organization_id, f"user:{resolved.deleted.id}")
        acquire_mutation_claim_lock(
            self.db, organization_id, f"address:{resolved.deleted.primary_email.casefold()}"
        )
        acquire_mutation_claim_lock(self.db, organization_id, orgunit_claim(unit.id))
        if orgunit_delete_is_active(self.db, organization_id=organization_id, org_unit_id=unit.id):
            self._status(confirmation.id, "rejected", digest)
            raise GoogleWorkspaceError(GoogleWorkspaceErrorCode.GOOGLE_ORGUNIT_DELETE_PENDING)
        if not consume_confirmation(
            self.db,
            GoogleWorkspaceUserUpdateConfirmation,
            confirmation_id=confirmation.id,
            token_digest=digest,
        ):
            raise GoogleWorkspaceError(
                GoogleWorkspaceErrorCode.GOOGLE_USER_UNDELETE_CONFIRMATION_USED
            )
        try:
            self._write(actor, organization_id, resolved.deleted.id, unit.path)
        except GoogleWorkspaceError as error:
            if is_ambiguous_mutation_error(error):
                self._status(confirmation.id, "unknown", digest)
                raise UserUndeleteAmbiguousError(error.code, confirmation.id) from None
            self._status(confirmation.id, "failed", digest)
            raise
        self._status(confirmation.id, "succeeded", digest)
        return UserUndeleteResult(
            target_google_id=resolved.deleted.id,
            primary_email=resolved.deleted.primary_email,
            org_unit_path=unit.path,
            outcome="restore_accepted",
            message=(
                "Google accepted the restore request for the account. This does not mean that "
                "all data, licenses, aliases or group memberships were restored; verify them in "
                "Google Workspace."
            ),
            former_administrator=former_administrator(resolved.deleted),
        )

    def reconcile(
        self,
        *,
        actor: User,
        organization_id: UUID,
        confirmation_token: str,
        reason: UndeleteReason,
        org_unit_id: str,
        restore_limits_acknowledged: bool,
    ) -> UserUndeleteReconciliationResult:
        self._authorize(actor, organization_id)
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
            != canonical_digest(self._intent(reason, org_unit_id, restore_limits_acknowledged))
        ):
            raise GoogleWorkspaceError(
                GoogleWorkspaceErrorCode.GOOGLE_USER_UNDELETE_RECONCILIATION_NOT_AVAILABLE
            )
        window = self.reconciliation_window or BoundedReconciliationWindow()
        attempts = 0
        observed: Literal["active", "deleted", "not_found"] | None = None
        observed_path: str | None = None
        for attempt in window.attempts():
            attempts = attempt.number
            observed, observed_path = self.observe(actor, organization_id, confirmation)
            if observed == "active":
                break
        if observed is None:
            return UserUndeleteReconciliationResult(
                status="unknown",
                target_google_id=confirmation.target_google_id,
                observed_state=None,
                observed_org_unit_path=None,
                attempts=attempts,
                correlation_id=str(confirmation.id),
                message=(
                    "No observation was possible. The outcome remains unknown; do not retry "
                    "automatically."
                ),
            )
        # Conclusive, never a retry: an active account closes the confirmation as reconciled; an
        # account that stayed deleted (or is no longer listed) for the whole bounded window closes
        # it as failed, so the target is no longer blocked and a new restore needs a fresh review.
        restored = observed == "active"
        if not finalize_unresolved_confirmation(
            self.db, confirmation.id, "reconciled" if restored else "failed", token_digest=digest
        ):
            raise GoogleWorkspaceError(
                GoogleWorkspaceErrorCode.GOOGLE_USER_UNDELETE_RECONCILIATION_NOT_AVAILABLE
            )
        if restored:
            return UserUndeleteReconciliationResult(
                status="observed_active_unattributed",
                target_google_id=confirmation.target_google_id,
                observed_state=observed,
                observed_org_unit_path=observed_path,
                attempts=attempts,
                correlation_id=str(confirmation.id),
                message=(
                    "The account is active again, but the timed-out request cannot be "
                    "conclusively attributed to WGASuite. Verify its organizational unit, data, "
                    "licenses and group memberships in Google Workspace."
                ),
            )
        return UserUndeleteReconciliationResult(
            status="observed_not_restored",
            target_google_id=confirmation.target_google_id,
            observed_state=observed,
            observed_org_unit_path=None,
            attempts=attempts,
            correlation_id=str(confirmation.id),
            message=(
                "The account is not active, so the restore was not applied as far as WGASuite "
                "can observe. The confirmation is closed as failed and was not retried; review "
                "the account again if it must still be restored."
            ),
        )

    @staticmethod
    def typed_confirmation(primary_email: str) -> str:
        return f"RESTORE {primary_email}"

    def _resolve(
        self,
        actor: User,
        organization_id: UUID,
        target_google_id: str,
        primary_email: str,
        org_unit_id: str | None,
    ) -> _ResolvedRestore:
        organization = self._authorize(actor, organization_id)
        connector = tenant_connector(self.db, organization_id)
        assert connector.admin_subject_email is not None
        lookup = self.user_updates.user_lookup
        administrator = lookup.lookup(
            actor=actor, organization_id=organization_id, email=connector.admin_subject_email
        )
        # Google only lets a super administrator restore users. Require both the user record and
        # the role-assignment inventory to say so, and fail closed on any disagreement.
        inventory = self.user_updates.admin_roles.list_user_assignments(
            actor=actor, organization_id=organization_id, user_id=administrator.id
        )
        _, super_admin_role = granted_customer_privileges(inventory, ())
        if administrator.is_super_admin is not True or not super_admin_role:
            raise GoogleWorkspaceError(
                GoogleWorkspaceErrorCode.GOOGLE_USER_UNDELETE_SUPER_ADMIN_REQUIRED
            )
        deleted = self.deleted_users.find_deleted_user(
            actor=actor,
            organization_id=organization_id,
            google_customer_id=administrator.customer_id,
            user_id=target_google_id,
            primary_email=primary_email,
        )
        if deleted is None:
            raise GoogleWorkspaceError(GoogleWorkspaceErrorCode.GOOGLE_USER_UNDELETE_NOT_DELETED)
        protected_identities = {
            actor.email.casefold(),
            connector.admin_subject_email.casefold(),
            administrator.primary_email.casefold(),
        }
        if connector.service_account_email:
            protected_identities.add(connector.service_account_email.casefold())
        # Former administrators are restorable (owner decision 2026-12-19) with an explicit
        # privilege warning; the identities WGASuite itself depends on never are.
        if (
            deleted.id == administrator.id
            or deleted.primary_email.casefold() in protected_identities
        ):
            raise GoogleWorkspaceError(
                GoogleWorkspaceErrorCode.GOOGLE_USER_UNDELETE_TARGET_PROTECTED
            )
        if (
            deleted.deletion_time is None
            or deleted.restore_window_ends_at is None
            or deleted.within_estimated_restore_window is not True
        ):
            raise GoogleWorkspaceError(
                GoogleWorkspaceErrorCode.GOOGLE_USER_UNDELETE_WINDOW_EXPIRED
            )
        self._ensure_address_unused(actor, organization_id, deleted.primary_email)
        unit: OrganizationalUnit | None = None
        if org_unit_id is not None:
            unit = self.orgunits.get_organizational_unit(
                actor=actor, organization_id=organization_id, org_unit_id=org_unit_id
            )
            if is_workspace_guests_organizational_unit_or_descendant(unit):
                raise GoogleWorkspaceError(GoogleWorkspaceErrorCode.GOOGLE_ORGUNIT_GUEST_PROTECTED)
        return _ResolvedRestore(
            organization=organization,
            connector=connector,
            google_customer_id=administrator.customer_id,
            deleted=deleted,
            org_unit=unit,
        )

    def _authorize(self, actor: User, organization_id: UUID) -> Organization:
        organization = authorize_locally(self.db, self.settings, actor, organization_id)
        # Owner decision 2026-12-19: restore requires the highest WGASuite role.
        if not is_platform_admin(actor):
            raise GoogleWorkspaceError(
                GoogleWorkspaceErrorCode.GOOGLE_USER_UNDELETE_PLATFORM_ADMIN_REQUIRED
            )
        return organization

    def _ensure_address_unused(self, actor: User, organization_id: UUID, email: str) -> None:
        try:
            self.user_updates.user_lookup.lookup(
                actor=actor, organization_id=organization_id, email=email
            )
        except GoogleWorkspaceError as error:
            if error.code == GoogleWorkspaceErrorCode.GOOGLE_USER_LOOKUP_MISMATCH:
                raise GoogleWorkspaceError(
                    GoogleWorkspaceErrorCode.GOOGLE_USER_UNDELETE_ADDRESS_CONFLICT
                ) from None
            if error.code != GoogleWorkspaceErrorCode.GOOGLE_USER_NOT_FOUND:
                raise
            self._ensure_no_group_uses_address(actor, organization_id, email)
            return
        # An active user (or alias) already answers to the deleted account's last address.
        raise GoogleWorkspaceError(GoogleWorkspaceErrorCode.GOOGLE_USER_UNDELETE_ADDRESS_CONFLICT)

    def _ensure_no_group_uses_address(
        self, actor: User, organization_id: UUID, email: str
    ) -> None:
        """A Google group or group alias on the last address also blocks the restore.

        Mirrors the DIR-002.1 group-alias collision check: one read-only ``groups.get`` with the
        group read-only scope and retries disabled; only a 404 means the address is free.
        """

        client: Any | None = None
        try:
            client = self.user_updates.client_factory.for_directory_groups(
                actor=actor,
                organization_id=organization_id,
                scopes=(DIRECTORY_GROUP_READONLY_SCOPE,),
            )
            client.groups().get(groupKey=email, fields="id").execute(num_retries=0)
        except HttpError as error:
            if error.resp.status == 404:
                return
            raise map_google_api_error(error) from None
        except GoogleWorkspaceError:
            raise
        except Exception as error:
            raise map_google_api_error(error) from None
        finally:
            _close(client, organization_id)
        raise GoogleWorkspaceError(GoogleWorkspaceErrorCode.GOOGLE_USER_UNDELETE_ADDRESS_CONFLICT)

    def _ensure_address_unclaimed(self, organization_id: UUID, email: str) -> None:
        key = email.strip().casefold()
        rename_or_alias = self.db.scalar(
            select(GoogleWorkspaceUserUpdateConfirmation).where(
                GoogleWorkspaceUserUpdateConfirmation.organization_id == organization_id,
                GoogleWorkspaceUserUpdateConfirmation.destination_email_key == key,
            )
        )
        if rename_or_alias is not None and confirmation_claim_is_active(
            rename_or_alias.status, rename_or_alias.expires_at
        ):
            raise GoogleWorkspaceError(
                GoogleWorkspaceErrorCode.GOOGLE_USER_UNDELETE_ADDRESS_CONFLICT
            )
        creation = self.db.scalar(
            select(GoogleWorkspaceUserCreationConfirmation).where(
                GoogleWorkspaceUserCreationConfirmation.organization_id == organization_id,
                GoogleWorkspaceUserCreationConfirmation.target_email_key == key,
            )
        )
        # Only an unresolved or fresh creation claim conflicts. An old, resolved creation of the
        # same address is not a claim on it; Google's live address check above is authoritative.
        if creation is not None and confirmation_claim_is_active(
            creation.status, creation.expires_at
        ):
            raise GoogleWorkspaceError(
                GoogleWorkspaceErrorCode.GOOGLE_USER_UNDELETE_ADDRESS_CONFLICT
            )
        # A group alias add/remove claim on the same address (DIR-002.1) also blocks restore.
        group_alias_claims = self.db.scalars(
            select(GoogleWorkspaceGroupAliasConfirmation).where(
                GoogleWorkspaceGroupAliasConfirmation.organization_id == organization_id,
                GoogleWorkspaceGroupAliasConfirmation.alias_key == key,
            )
        ).all()
        if any(
            confirmation_claim_is_active(row.status, row.expires_at) for row in group_alias_claims
        ) or group_creation_claim_exists(self.db, organization_id=organization_id, address=key):
            # A pending or unresolved group creation (DIR-002.2) on the address blocks it too.
            raise GoogleWorkspaceError(
                GoogleWorkspaceErrorCode.GOOGLE_USER_UNDELETE_ADDRESS_CONFLICT
            )

    def _pending_confirmation(
        self,
        actor: User,
        organization_id: UUID,
        token: str,
        reason: str,
        org_unit_id: str,
        restore_limits_acknowledged: bool,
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
            self._intent(reason, org_unit_id, restore_limits_acknowledged)
        ):
            raise GoogleWorkspaceError(
                GoogleWorkspaceErrorCode.GOOGLE_USER_UNDELETE_CONFIRMATION_INVALID
            )
        if confirmation.status != "pending":
            raise GoogleWorkspaceError(
                GoogleWorkspaceErrorCode.GOOGLE_USER_UNDELETE_CONFIRMATION_USED
            )
        if confirmation_is_expired(confirmation.expires_at):
            self._status(confirmation.id, "expired", confirmation_token_digest(token))
            raise GoogleWorkspaceError(
                GoogleWorkspaceErrorCode.GOOGLE_USER_UNDELETE_CONFIRMATION_EXPIRED
            )
        return confirmation

    def _validate_bound_state(
        self,
        confirmation: GoogleWorkspaceUserUpdateConfirmation,
        resolved: _ResolvedRestore,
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
            resolved.organization.customer_id != confirmation.customer_id
            or resolved.connector.id != confirmation.connector_config_id
            or resolved.connector.connection_config_revision
            != confirmation.connector_config_revision
            or resolved.deleted.id != confirmation.target_google_id
            or resolved.google_customer_id != confirmation.google_customer_id
            or resolved.deleted.primary_email.casefold()
            != confirmation.expected_primary_email.casefold()
            or self._state_fingerprint(resolved) != confirmation.state_fingerprint
            or grant is None
            or grant.purpose != UNDELETE_REAUTH_PURPOSE
            or grant.operation != OPERATION
            or grant.session_binding_digest != session_binding
        ):
            self._status(confirmation.id, "rejected", token_digest)
            raise GoogleWorkspaceError(
                GoogleWorkspaceErrorCode.GOOGLE_USER_UNDELETE_STATE_CHANGED
            )

    def _write(self, actor: User, organization_id: UUID, user_id: str, org_unit_path: str) -> None:
        client: Any | None = None
        try:
            client = self.user_updates.client_factory.for_directory_users(
                actor=actor,
                organization_id=organization_id,
                scopes=(DIRECTORY_USER_WRITE_SCOPE,),
            )
            client.users().undelete(
                userKey=user_id, body={"orgUnitPath": org_unit_path}
            ).execute(num_retries=0)
        except HttpError as error:
            if error.resp.status == 404:
                raise GoogleWorkspaceError(
                    GoogleWorkspaceErrorCode.GOOGLE_USER_UNDELETE_NOT_DELETED
                ) from None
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
    ) -> tuple[Literal["active", "deleted", "not_found"], str | None]:
        try:
            active = self.user_updates.user_lookup.lookup_by_id(
                actor=actor, organization_id=organization_id, user_id=confirmation.target_google_id
            )
        except GoogleWorkspaceError as error:
            if error.code != GoogleWorkspaceErrorCode.GOOGLE_USER_NOT_FOUND:
                raise
        else:
            if (
                active.deletion_time is None
                and active.customer_id == confirmation.google_customer_id
            ):
                return "active", active.org_unit_path
        deleted = self.deleted_users.find_deleted_user(
            actor=actor,
            organization_id=organization_id,
            google_customer_id=confirmation.google_customer_id,
            user_id=confirmation.target_google_id,
            primary_email=confirmation.expected_primary_email,
            request_timeout_seconds=RECONCILIATION_REQUEST_TIMEOUT_SECONDS,
        )
        return ("deleted" if deleted is not None else "not_found"), None

    @staticmethod
    def _state_fingerprint(resolved: _ResolvedRestore) -> str:
        deleted, unit = resolved.deleted, resolved.org_unit
        return canonical_digest(
            {
                "id": deleted.id,
                "customer_id": resolved.google_customer_id,
                "primary_email": deleted.primary_email.casefold(),
                "deletion_time": deleted.deletion_time.isoformat()
                if deleted.deletion_time
                else None,
                "previous_org_unit_path": deleted.org_unit_path,
                "was_super_admin": deleted.was_super_admin,
                "was_delegated_admin": deleted.was_delegated_admin,
                "org_unit_id": unit.id if unit else None,
                "org_unit_path": unit.path if unit else None,
            }
        )

    @staticmethod
    def _intent(reason: str, org_unit_id: str, restore_limits_acknowledged: bool) -> dict[str, Any]:
        return {
            "operation": OPERATION,
            "reason": reason,
            "org_unit_id": org_unit_id,
            "restore_limits_acknowledged": restore_limits_acknowledged,
        }

    @staticmethod
    def _validate_intent(reason: str, org_unit_id: str, restore_limits_acknowledged: bool) -> None:
        if (
            reason not in REASONS
            or restore_limits_acknowledged is not True
            or not isinstance(org_unit_id, str)
            or not ORGUNIT_ID_PATTERN.fullmatch(org_unit_id)
        ):
            raise GoogleWorkspaceError(
                GoogleWorkspaceErrorCode.GOOGLE_USER_UNDELETE_INPUT_INVALID
            )

    def _status(self, confirmation_id: UUID, status: str, token_digest: str) -> bool:
        return set_confirmation_status(
            self.db,
            GoogleWorkspaceUserUpdateConfirmation,
            confirmation_id,
            status,  # type: ignore[arg-type]
            token_digest=token_digest,
        )


# Failures that mean the previewed deleted record, its address or the selected unit no longer
# qualify. At execute they invalidate the approval (STATE_CHANGED) before any Google write.
STATE_DEPENDENT_CODES = frozenset(
    {
        GoogleWorkspaceErrorCode.GOOGLE_USER_UNDELETE_SUPER_ADMIN_REQUIRED,
        GoogleWorkspaceErrorCode.GOOGLE_USER_UNDELETE_NOT_DELETED,
        GoogleWorkspaceErrorCode.GOOGLE_USER_UNDELETE_TARGET_PROTECTED,
        GoogleWorkspaceErrorCode.GOOGLE_USER_UNDELETE_WINDOW_EXPIRED,
        GoogleWorkspaceErrorCode.GOOGLE_USER_UNDELETE_ADDRESS_CONFLICT,
        GoogleWorkspaceErrorCode.GOOGLE_ORGUNIT_NOT_FOUND,
        GoogleWorkspaceErrorCode.GOOGLE_ORGUNIT_GUEST_PROTECTED,
        GoogleWorkspaceErrorCode.GOOGLE_ORGUNIT_LOOKUP_MISMATCH,
        GoogleWorkspaceErrorCode.GOOGLE_USER_LOOKUP_MISMATCH,
        GoogleWorkspaceErrorCode.CONNECTOR_NOT_CONFIGURED,
    }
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
                "Closing user-restore write client failed organization_id=%s", organization_id
            )
