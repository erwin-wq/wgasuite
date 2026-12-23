"""DIR-003.7 guarded single Organizational Unit delete with a proven-empty check.

Owner decision: an OU can only be deleted when WGASuite has *proven* it is empty; "could not
check" is never treated as empty. Contract (``docs/MUTATION_SAFETY.md``,
``docs/DIR-0037_RECOVERY.md``):

* customer-administrator scope in WGASuite (as for every OU write) is checked locally before any
  Google client; Google-side, the delegated subject must hold a CUSTOMER-scoped super-admin role,
  because ``users.list`` and ``chromeosdevices.list`` only return what a delegated role can see
  and a restricted role could make a non-empty OU look empty;
* the root OU and the Workspace Guests OU (and its descendants) are never targets, exactly as in
  the DIR-003.5 OU write guard;
* emptiness evidence is gathered fresh at the check, at preview and again immediately before the
  single delete call:

  1. users directly in the OU (and in its subtree): exact, paginated, no-retry ``users.list``
     (reused from the DIR-003.6 occupancy service); over budget is *unverifiable*;
  2. child OUs: from one ``orgunits.list`` hierarchy read;
  3. ChromeOS devices in the OU: ``chromeosdevices.list`` with the OU path, through the separate
     read-only scope ``admin.directory.device.chromeos.readonly`` and the admin-gated
     ``for_orgunit_delete_checks`` factory. Any failure (scope not delegated, 403, timeout, …)
     makes the check *unverifiable* and blocks the delete;
  4. OU-scoped admin role assignments on the OU: from the role inventory; a failed read is
     *unverifiable*.

  Mobile devices are not checked: they carry no OU of their own and follow their user, so
  check 1 covers them (see the recovery document);
* the preview needs a purpose-scoped reauthentication grant bound to session, connector revision
  and the OU ID, and returns a random five-minute confirmation whose SHA-256 digest is bound to
  actor, customer, organization, connector ID + revision, bearer session, grant, OU identity and
  a state fingerprint that includes the emptiness evidence;
* execution requires the typed acknowledgement ``DELETE OU <path>``, re-checks the local
  bindings before any Google client, re-reads identity and evidence, atomically consumes the
  confirmation and sends exactly one ``orgunits.delete`` with ``num_retries=0``. Timeouts,
  network errors and 5xx are ``unknown`` and only observed read-only (OU absent ⇒ deleted, OU
  present ⇒ not deleted); nothing is ever retried. Google 400/409/412 rejections (for example
  dependencies WGASuite cannot see) are a structured ``google_orgunit_delete_rejected`` failure.
"""

from __future__ import annotations

import logging
import secrets
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Literal
from uuid import UUID

from googleapiclient.errors import HttpError
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.connectors.google_workspace_client import GoogleWorkspaceClientFactory
from app.connectors.google_workspace_credentials import (
    CHROMEOS_DEVICE_READONLY_SCOPE,
    DIRECTORY_ORGUNIT_WRITE_SCOPE,
)
from app.connectors.google_workspace_errors import (
    GoogleWorkspaceError,
    GoogleWorkspaceErrorCode,
    map_google_api_error,
)
from app.core.config import Settings, get_settings
from app.models import (
    ConnectorConfig,
    GoogleWorkspaceOrgUnitCreationConfirmation,
    GoogleWorkspaceOrgUnitDeleteConfirmation,
    GoogleWorkspaceOrgUnitDescriptionConfirmation,
    GoogleWorkspaceUserCreationConfirmation,
    GoogleWorkspaceUserOrgUnitConfirmation,
    Organization,
    User,
    WorkspaceTenantReauthenticationGrant,
)
from app.services.google_workspace_admin_roles import (
    ORG_UNIT_PATH_CONTEXT_ERRORS,
    GoogleWorkspaceAdminRoles,
)
from app.services.google_workspace_mutation_safety import (
    BoundedReconciliationWindow,
    ConfirmationReissueConflict,
    acquire_mutation_claim_lock,
    conclude_unresolved_confirmation,
    confirmation_claim_is_active,
    confirmation_is_expired,
    confirmation_is_stale_in_flight,
    confirmation_token_digest,
    consume_confirmation,
    finish_confirmation_execution,
    is_ambiguous_mutation_error,
    issue_confirmation,
    orgunit_claim,
    reissue_confirmation,
    reject_pending_confirmation,
)
from app.services.google_workspace_orgunit_occupancy import GoogleWorkspaceOrgUnitOccupancy
from app.services.google_workspace_orgunits import (
    ORGUNIT_ID_PATTERN,
    GoogleWorkspaceOrganizationalUnits,
    OrganizationalUnit,
    is_workspace_guests_organizational_unit_or_descendant,
    normalize_orgunit_id,
)
from app.services.google_workspace_privilege_preflight import require_customer_super_admin
from app.services.google_workspace_user_lifecycle import (
    authorize_locally,
    canonical_digest,
    confirmation_is_unresolved,
    consume_reauthentication_grant,
    issue_reauthentication_grant,
    tenant_connector,
)
from app.services.google_workspace_user_lookup import GoogleWorkspaceUserLookup
from app.services.passwords import verify_password

logger = logging.getLogger(__name__)

OPERATION = "orgunit_delete"
REAUTH_PURPOSE = "google_workspace_orgunit_delete"
TYPED_CONFIRMATION_PREFIX = "DELETE OU"
TYPED_ACKNOWLEDGEMENT = "ACKNOWLEDGE UNKNOWN"
DEVICE_FIELDS = "chromeosdevices(deviceId,orgUnitPath),nextPageToken"
DEVICE_PAGE_SIZE = 200
DEVICE_PAGE_BUDGET = 5

CheckKey = Literal["users", "child_org_units", "chromeos_devices", "admin_role_assignments"]
CheckStatus = Literal["empty", "not_empty", "unverifiable"]
CHECK_ORDER: tuple[CheckKey, ...] = (
    "users",
    "child_org_units",
    "chromeos_devices",
    "admin_role_assignments",
)
UNVERIFIABLE_HINTS: dict[str, str] = {
    "chromeos_devices": (
        "Authorize https://www.googleapis.com/auth/admin.directory.device.chromeos.readonly for "
        "this connector's Domain-Wide Delegation client, then check again."
    ),
    "users": "The user count could not be completed. Check again later.",
    "admin_role_assignments": (
        "The admin role assignments could not be read. Verify "
        "https://www.googleapis.com/auth/admin.directory.rolemanagement.readonly is delegated."
    ),
}
KNOWN_LIMITATIONS = (
    "Mobile devices are not checked separately: they have no organizational unit of their own "
    "and follow their user, so the user check covers them.",
    "Enrolled Chrome browsers, shared drives assigned to this organizational unit and settings "
    "applied directly to it are not read by WGASuite. Google may still refuse the delete; "
    "directly applied settings are lost when it succeeds.",
)
DELETE_WARNINGS = (
    "Deleting an organizational unit cannot be undone. Re-creating an organizational unit with "
    "the same name produces a new ID; settings applied directly to this organizational unit "
    "are not restored.",
    "WGASuite sends exactly one orgunits.delete request and never retries it.",
)


@dataclass(frozen=True)
class EmptinessCheck:
    key: CheckKey
    status: CheckStatus
    count: int | None
    count_complete: bool
    unverifiable_reason: str | None
    detail: str


@dataclass(frozen=True)
class OrgUnitDeleteCheck:
    org_unit_id: str
    name: str
    path: str
    parent_org_unit_id: str
    parent_path: str
    checks: tuple[EmptinessCheck, ...]
    deletable: bool
    blocking_code: str | None
    typed_confirmation: str
    known_limitations: tuple[str, ...]


@dataclass(frozen=True)
class OrgUnitDeleteReauthenticationResult:
    reauthentication_token: str
    expires_at: datetime


@dataclass(frozen=True)
class OrgUnitDeletePreview:
    org_unit_id: str
    name: str
    path: str
    parent_path: str
    checks: tuple[EmptinessCheck, ...]
    typed_confirmation: str
    confirmation_token: str
    expires_at: datetime
    effect: str
    impact_warnings: tuple[str, ...]
    known_limitations: tuple[str, ...]


@dataclass(frozen=True)
class OrgUnitDeleteResult:
    org_unit_id: str
    path: str
    outcome: Literal["deleted"]
    message: str


@dataclass(frozen=True)
class OrgUnitDeleteReconciliationResult:
    status: Literal["observed_deleted_unattributed", "observed_present", "unknown"]
    org_unit_id: str
    path: str
    attempts: int
    correlation_id: str
    previous_status: Literal["unknown", "executing"]
    resolved_by_original_actor: bool
    message: str


class OrgUnitDeleteBlockedError(GoogleWorkspaceError):
    """The OU is not proven empty; carries the evidence so the UI can show every check."""

    def __init__(self, code: GoogleWorkspaceErrorCode, check: OrgUnitDeleteCheck) -> None:
        self.check = check
        super().__init__(code)


class OrgUnitDeleteAmbiguousError(GoogleWorkspaceError):
    def __init__(
        self,
        code: GoogleWorkspaceErrorCode,
        correlation_id: UUID,
        *,
        google_reason: str | None = None,
    ) -> None:
        self.correlation_id = str(correlation_id)
        super().__init__(code, google_reason=google_reason)


def typed_confirmation_for(path: str) -> str:
    return f"{TYPED_CONFIRMATION_PREFIX} {path}"


class GoogleWorkspaceOrgUnitDeleteService:
    """Guard one ``orgunits.delete`` of one proven-empty, non-protected OU."""

    def __init__(
        self,
        db: Session,
        client_factory: GoogleWorkspaceClientFactory,
        user_lookup: GoogleWorkspaceUserLookup,
        settings: Settings,
        *,
        orgunits: GoogleWorkspaceOrganizationalUnits,
        occupancy: GoogleWorkspaceOrgUnitOccupancy,
        admin_roles: GoogleWorkspaceAdminRoles | None,
        reconciliation_window: Callable[[], BoundedReconciliationWindow] | None = None,
        device_page_budget: int = DEVICE_PAGE_BUDGET,
        device_page_size: int = DEVICE_PAGE_SIZE,
    ) -> None:
        self.db = db
        self.client_factory = client_factory
        self.user_lookup = user_lookup
        self.settings = settings
        self.orgunits = orgunits
        self.occupancy = occupancy
        # Without role evidence the privilege preflight and the role check fail closed.
        self.admin_roles = admin_roles
        self.reconciliation_window = reconciliation_window or BoundedReconciliationWindow
        self.device_page_budget = device_page_budget
        self.device_page_size = device_page_size

    @classmethod
    def from_settings(cls, db: Session) -> GoogleWorkspaceOrgUnitDeleteService:
        factory = GoogleWorkspaceClientFactory.from_settings(db)
        lookup = GoogleWorkspaceUserLookup(factory)
        orgunits = GoogleWorkspaceOrganizationalUnits(db, factory, lookup)
        admin_roles = GoogleWorkspaceAdminRoles(db, factory, lookup, orgunits)
        occupancy = GoogleWorkspaceOrgUnitOccupancy(
            db, factory, lookup, orgunits=orgunits, admin_roles=admin_roles
        )
        return cls(
            db,
            factory,
            lookup,
            get_settings(),
            orgunits=orgunits,
            occupancy=occupancy,
            admin_roles=admin_roles,
        )

    # Public workflow ------------------------------------------------------------------------

    def check(self, *, actor: User, organization_id: UUID, org_unit_id: str) -> OrgUnitDeleteCheck:
        """Read-only: gather fresh emptiness evidence. Issues no confirmation, writes nothing."""

        _, _, customer_id, target = self._resolve(actor, organization_id, org_unit_id)
        return self._gather(actor, organization_id, customer_id, target)

    def reauthenticate(
        self,
        *,
        actor: User,
        organization_id: UUID,
        org_unit_id: str,
        password: str,
        session_binding: str,
    ) -> OrgUnitDeleteReauthenticationResult:
        authorize_locally(self.db, self.settings, actor, organization_id)
        if not verify_password(password, actor.hashed_password):
            raise GoogleWorkspaceError(
                GoogleWorkspaceErrorCode.GOOGLE_ORGUNIT_DELETE_REAUTHENTICATION_FAILED
            )
        organization, connector, _, target = self._resolve(actor, organization_id, org_unit_id)
        token, expires_at = issue_reauthentication_grant(
            self.db,
            self.settings,
            actor=actor,
            purpose=REAUTH_PURPOSE,
            operation=OPERATION,
            organization=organization,
            connector=connector,
            target_google_id=target.id,
            session_binding=session_binding,
        )
        return OrgUnitDeleteReauthenticationResult(token, expires_at)

    def preview(
        self,
        *,
        actor: User,
        organization_id: UUID,
        org_unit_id: str,
        reauthentication_token: str | None,
        session_binding: str,
    ) -> OrgUnitDeletePreview:
        if not reauthentication_token:
            raise GoogleWorkspaceError(
                GoogleWorkspaceErrorCode.GOOGLE_ORGUNIT_DELETE_REAUTHENTICATION_REQUIRED
            )
        organization, connector, customer_id, target = self._resolve(
            actor, organization_id, org_unit_id
        )
        # Evidence first: a refused preview must not burn the reauthentication grant.
        evidence = self._gather(actor, organization_id, customer_id, target)
        self._require_deletable(evidence)
        acquire_mutation_claim_lock(self.db, organization_id, orgunit_claim(target.id))
        existing = self.db.scalar(
            select(GoogleWorkspaceOrgUnitDeleteConfirmation).where(
                GoogleWorkspaceOrgUnitDeleteConfirmation.organization_id == organization_id,
                GoogleWorkspaceOrgUnitDeleteConfirmation.target_org_unit_id == target.id,
            )
        )
        if existing is not None and existing.status in {"executing", "unknown"}:
            raise GoogleWorkspaceError(GoogleWorkspaceErrorCode.GOOGLE_ORGUNIT_DELETE_UNRESOLVED)
        if self._conflicting_orgunit_write_exists(organization_id, target.id):
            raise GoogleWorkspaceError(GoogleWorkspaceErrorCode.GOOGLE_ORGUNIT_DELETE_IN_PROGRESS)
        grant = consume_reauthentication_grant(
            self.db,
            actor=actor,
            purpose=REAUTH_PURPOSE,
            operation=OPERATION,
            organization=organization,
            connector=connector,
            target_google_id=target.id,
            token=reauthentication_token,
            session_binding=session_binding,
            error_code=GoogleWorkspaceErrorCode.GOOGLE_ORGUNIT_DELETE_REAUTHENTICATION_REQUIRED,
        )
        confirmation_grant = issue_confirmation()
        assert target.parent_id is not None and target.parent_path is not None
        values: dict[str, Any] = {
            "customer_id": organization.customer_id,
            "connector_config_id": connector.id,
            "connector_config_revision": connector.connection_config_revision,
            "actor_user_id": actor.id,
            "session_binding_digest": session_binding,
            "reauthentication_grant_id": grant.id,
            "google_customer_id": customer_id,
            "target_name": target.name,
            "target_path": target.path,
            "parent_org_unit_id": target.parent_id,
            "parent_path": target.parent_path,
            "state_fingerprint": self._state_fingerprint(customer_id, target, evidence),
            "token_digest": confirmation_grant.token_digest,
            "status": "pending",
            "expires_at": confirmation_grant.expires_at,
            "consumed_at": None,
        }
        try:
            if existing is None:
                existing = GoogleWorkspaceOrgUnitDeleteConfirmation(
                    organization_id=organization_id, target_org_unit_id=target.id, **values
                )
                self.db.add(existing)
            else:
                reissue_confirmation(
                    self.db, GoogleWorkspaceOrgUnitDeleteConfirmation, existing, values
                )
            self.db.commit()
        except (IntegrityError, ConfirmationReissueConflict):
            self.db.rollback()
            raise GoogleWorkspaceError(
                GoogleWorkspaceErrorCode.GOOGLE_ORGUNIT_DELETE_CONFIRMATION_USED
            ) from None
        return OrgUnitDeletePreview(
            org_unit_id=target.id,
            name=target.name,
            path=target.path,
            parent_path=target.parent_path,
            checks=evidence.checks,
            typed_confirmation=typed_confirmation_for(target.path),
            confirmation_token=confirmation_grant.token,
            expires_at=confirmation_grant.expires_at,
            effect=(
                f"Delete the empty organizational unit {target.path} with one orgunits.delete "
                "request. Its emptiness is checked again immediately before the request."
            ),
            impact_warnings=DELETE_WARNINGS,
            known_limitations=KNOWN_LIMITATIONS,
        )

    def execute(
        self,
        *,
        actor: User,
        organization_id: UUID,
        confirmation_token: str,
        typed_confirmation: str,
        session_binding: str,
    ) -> OrgUnitDeleteResult:
        organization = authorize_locally(self.db, self.settings, actor, organization_id)
        # Every transition of this request is bound to the attempt its token belongs to.
        digest = confirmation_token_digest(confirmation_token)
        confirmation = self._pending_confirmation(actor, organization_id, confirmation_token)
        # Local bindings (tenant, connector id/revision, session, reauthentication grant) are
        # re-validated from the database before any Google client is constructed.
        connector = tenant_connector(self.db, organization_id)
        self._validate_local_bindings(
            confirmation, organization, connector, session_binding, digest
        )
        if not isinstance(
            typed_confirmation, str
        ) or typed_confirmation.strip() != typed_confirmation_for(confirmation.target_path):
            raise GoogleWorkspaceError(
                GoogleWorkspaceErrorCode.GOOGLE_ORGUNIT_DELETE_TYPED_CONFIRMATION_INVALID
            )
        try:
            _, _, customer_id, target = self._resolve(
                actor, organization_id, confirmation.target_org_unit_id
            )
        except GoogleWorkspaceError:
            self._reject_pending(confirmation.id, digest)
            raise
        if customer_id != confirmation.google_customer_id or not self._identity_matches(
            target, confirmation
        ):
            self._reject_pending(confirmation.id, digest)
            raise GoogleWorkspaceError(GoogleWorkspaceErrorCode.GOOGLE_ORGUNIT_DELETE_STATE_CHANGED)
        # Emptiness is proven again immediately before the single delete call.
        try:
            evidence = self._gather(actor, organization_id, customer_id, target)
        except GoogleWorkspaceError:
            self._reject_pending(confirmation.id, digest)
            raise
        if not evidence.deletable:
            self._reject_pending(confirmation.id, digest)
            self._require_deletable(evidence)
        if not secrets.compare_digest(
            self._state_fingerprint(customer_id, target, evidence), confirmation.state_fingerprint
        ):
            self._reject_pending(confirmation.id, digest)
            raise GoogleWorkspaceError(GoogleWorkspaceErrorCode.GOOGLE_ORGUNIT_DELETE_STATE_CHANGED)
        acquire_mutation_claim_lock(self.db, organization_id, orgunit_claim(target.id))
        if self._conflicting_orgunit_write_exists(organization_id, target.id):
            self._reject_pending(confirmation.id, digest)
            raise GoogleWorkspaceError(GoogleWorkspaceErrorCode.GOOGLE_ORGUNIT_DELETE_IN_PROGRESS)
        # Repeat the local binding check under the claim lock, in the consuming transaction.
        self.db.refresh(connector)
        self._validate_local_bindings(
            confirmation, organization, connector, session_binding, digest
        )
        if not consume_confirmation(
            self.db,
            GoogleWorkspaceOrgUnitDeleteConfirmation,
            confirmation_id=confirmation.id,
            token_digest=digest,
        ):
            raise GoogleWorkspaceError(
                GoogleWorkspaceErrorCode.GOOGLE_ORGUNIT_DELETE_CONFIRMATION_USED
            )
        confirmation_id = confirmation.id
        try:
            self._write_delete(actor, organization_id, customer_id, target)
        except GoogleWorkspaceError as error:
            if is_ambiguous_mutation_error(error):
                self._finish_execution(confirmation_id, "unknown", digest)
                raise OrgUnitDeleteAmbiguousError(
                    error.code, confirmation_id, google_reason=error.google_reason
                ) from None
            self._finish_execution(confirmation_id, "failed", digest)
            raise
        self._finish_execution(confirmation_id, "succeeded", digest)
        return OrgUnitDeleteResult(
            org_unit_id=target.id,
            path=target.path,
            outcome="deleted",
            message=f"Google accepted the delete of the empty organizational unit {target.path}.",
        )

    def reconcile(
        self, *, actor: User, organization_id: UUID, confirmation_token: str
    ) -> OrgUnitDeleteReconciliationResult:
        """Original actor: bounded read-only observation of an unresolved delete by its token."""

        authorize_locally(self.db, self.settings, actor, organization_id)
        confirmation = self.db.scalar(
            select(GoogleWorkspaceOrgUnitDeleteConfirmation).where(
                GoogleWorkspaceOrgUnitDeleteConfirmation.token_digest
                == confirmation_token_digest(confirmation_token),
                GoogleWorkspaceOrgUnitDeleteConfirmation.organization_id == organization_id,
                GoogleWorkspaceOrgUnitDeleteConfirmation.actor_user_id == actor.id,
            )
        )
        if confirmation is None or not confirmation_is_unresolved(
            confirmation.status, confirmation.consumed_at
        ):
            raise GoogleWorkspaceError(
                GoogleWorkspaceErrorCode.GOOGLE_ORGUNIT_DELETE_RECONCILIATION_NOT_AVAILABLE
            )
        # Bind the conclusion to the attempt this request read and checked.
        digest = confirmation.token_digest
        self._require_same_connector(confirmation, organization_id)
        self._require_verified_observer(actor, organization_id, confirmation)
        previous = "unknown" if confirmation.status == "unknown" else "executing"
        attempts = 0
        absent: bool | None = None
        for attempt in self.reconciliation_window().attempts():
            attempts = attempt.number
            try:
                absent = self.observe_absent(
                    actor, organization_id, confirmation, timeout=attempt.request_timeout_seconds
                )
            except GoogleWorkspaceError as error:
                if error.retryable or is_ambiguous_mutation_error(error):
                    continue
                raise
            if absent:
                break
        return self._conclude(confirmation, digest, actor, absent, attempts, previous)

    def resolve_unknown(
        self,
        *,
        actor: User,
        organization_id: UUID,
        correlation_id: UUID,
        typed_acknowledgement: str,
    ) -> OrgUnitDeleteReconciliationResult:
        """Any customer administrator: close a stale unresolved delete after one fresh read.

        Needs no token, so a lost token or an absent actor cannot block the OU forever. It never
        writes to Google and never claims causation.
        """

        authorize_locally(self.db, self.settings, actor, organization_id)
        if typed_acknowledgement != TYPED_ACKNOWLEDGEMENT:
            raise GoogleWorkspaceError(
                GoogleWorkspaceErrorCode.GOOGLE_ORGUNIT_DELETE_RECONCILIATION_NOT_AVAILABLE
            )
        confirmation = self.db.scalar(
            select(GoogleWorkspaceOrgUnitDeleteConfirmation).where(
                GoogleWorkspaceOrgUnitDeleteConfirmation.id == correlation_id,
                GoogleWorkspaceOrgUnitDeleteConfirmation.organization_id == organization_id,
            )
        )
        if confirmation is None or not confirmation_is_unresolved(
            confirmation.status, confirmation.consumed_at
        ):
            raise GoogleWorkspaceError(
                GoogleWorkspaceErrorCode.GOOGLE_ORGUNIT_DELETE_RECONCILIATION_NOT_AVAILABLE
            )
        # Bind the conclusion to the attempt this request read and checked.
        digest = confirmation.token_digest
        self._require_same_connector(confirmation, organization_id)
        self._require_verified_observer(actor, organization_id, confirmation)
        previous = "unknown" if confirmation.status == "unknown" else "executing"
        absent = self.observe_absent(actor, organization_id, confirmation)
        return self._conclude(confirmation, digest, actor, absent, 1, previous)

    # Observation ----------------------------------------------------------------------------

    def observe_absent(
        self,
        actor: User,
        organization_id: UUID,
        confirmation: GoogleWorkspaceOrgUnitDeleteConfirmation,
        *,
        timeout: float | None = None,
    ) -> bool:
        """Whether the OU ID is gone. Read-only ``orgunits.get``; anything else raises."""

        try:
            self.orgunits.get_organizational_unit(
                actor=actor,
                organization_id=organization_id,
                org_unit_id=confirmation.target_org_unit_id,
                request_timeout_seconds=timeout,
            )
        except GoogleWorkspaceError as error:
            if error.code == GoogleWorkspaceErrorCode.GOOGLE_ORGUNIT_NOT_FOUND:
                return True
            raise
        return False

    def _conclude(
        self,
        confirmation: GoogleWorkspaceOrgUnitDeleteConfirmation,
        token_digest: str,
        actor: User,
        absent: bool | None,
        attempts: int,
        previous: str,
    ) -> OrgUnitDeleteReconciliationResult:
        base: dict[str, Any] = {
            "org_unit_id": confirmation.target_org_unit_id,
            "path": confirmation.target_path,
            "attempts": attempts,
            "correlation_id": str(confirmation.id),
            "previous_status": previous,
            "resolved_by_original_actor": confirmation.actor_user_id == actor.id,
        }
        if absent is None:
            return OrgUnitDeleteReconciliationResult(
                status="unknown",
                message=(
                    "No observation was possible. The outcome remains unknown; WGASuite does not "
                    "retry the delete."
                ),
                **base,
            )
        # Conclusive, never a retry: absent closes the row as reconciled; present closes it as
        # failed so the OU is no longer blocked.
        if not conclude_unresolved_confirmation(
            self.db,
            GoogleWorkspaceOrgUnitDeleteConfirmation,
            confirmation.id,
            "reconciled" if absent else "failed",
            token_digest=token_digest,
        ):
            raise GoogleWorkspaceError(
                GoogleWorkspaceErrorCode.GOOGLE_ORGUNIT_DELETE_RECONCILIATION_NOT_AVAILABLE
            )
        if absent:
            return OrgUnitDeleteReconciliationResult(
                status="observed_deleted_unattributed",
                message=(
                    "Google no longer returns this organizational unit, but the uncertain request "
                    "cannot be conclusively attributed to WGASuite."
                ),
                **base,
            )
        return OrgUnitDeleteReconciliationResult(
            status="observed_present",
            message=(
                "Google still returns this organizational unit, so the uncertain delete is "
                "recorded as not applied. Nothing was retried; check again before a new delete."
            ),
            **base,
        )

    def _require_same_connector(
        self, confirmation: GoogleWorkspaceOrgUnitDeleteConfirmation, organization_id: UUID
    ) -> None:
        # Reconciliation needs the same connector record but not the same revision, so a
        # configuration change cannot strand an unknown outcome.
        connector = tenant_connector(self.db, organization_id)
        if connector.id != confirmation.connector_config_id:
            raise GoogleWorkspaceError(
                GoogleWorkspaceErrorCode.GOOGLE_ORGUNIT_DELETE_RECONCILIATION_NOT_AVAILABLE
            )

    def _require_verified_observer(
        self,
        actor: User,
        organization_id: UUID,
        confirmation: GoogleWorkspaceOrgUnitDeleteConfirmation,
    ) -> None:
        """Before an observation may close a row: same Google customer, same privilege bar.

        An "absent" read through a delegated admin of another customer, or one who cannot see
        the whole tenant, proves nothing about the deleted OU. On any mismatch the row stays
        unresolved; errors propagate and nothing is concluded.
        """

        connector = tenant_connector(self.db, organization_id)
        assert connector.admin_subject_email is not None
        administrator = self.user_lookup.lookup(
            actor=actor, organization_id=organization_id, email=connector.admin_subject_email
        )
        if administrator.customer_id != confirmation.google_customer_id:
            raise GoogleWorkspaceError(
                GoogleWorkspaceErrorCode.GOOGLE_ORGUNIT_DELETE_RECONCILIATION_NOT_AVAILABLE
            )
        require_customer_super_admin(
            self.admin_roles,
            actor=actor,
            organization_id=organization_id,
            administrator_id=administrator.id,
            error_code=GoogleWorkspaceErrorCode.GOOGLE_ORGUNIT_DELETE_RECONCILIATION_NOT_AVAILABLE,
        )

    # Target resolution and validation -------------------------------------------------------

    def _resolve(
        self, actor: User, organization_id: UUID, org_unit_id: str
    ) -> tuple[Organization, ConnectorConfig, str, OrganizationalUnit]:
        organization = authorize_locally(self.db, self.settings, actor, organization_id)
        connector = tenant_connector(self.db, organization_id)
        normalized = org_unit_id.strip() if isinstance(org_unit_id, str) else ""
        if not normalized or len(normalized) > 256 or not ORGUNIT_ID_PATTERN.fullmatch(normalized):
            raise GoogleWorkspaceError(GoogleWorkspaceErrorCode.GOOGLE_RESOURCE_ID_INVALID)
        assert connector.admin_subject_email is not None
        administrator = self.user_lookup.lookup(
            actor=actor, organization_id=organization_id, email=connector.admin_subject_email
        )
        require_customer_super_admin(
            self.admin_roles,
            actor=actor,
            organization_id=organization_id,
            administrator_id=administrator.id,
            error_code=GoogleWorkspaceErrorCode.GOOGLE_ORGUNIT_DELETE_PRIVILEGE_REQUIRED,
        )
        target = self.orgunits.get_organizational_unit(
            actor=actor, organization_id=organization_id, org_unit_id=normalized
        )
        if (
            target.path == "/"
            or not target.parent_id
            or not target.parent_path
            or is_workspace_guests_organizational_unit_or_descendant(target)
        ):
            raise GoogleWorkspaceError(
                GoogleWorkspaceErrorCode.GOOGLE_ORGUNIT_DELETE_TARGET_PROTECTED
            )
        return organization, connector, administrator.customer_id, target

    @staticmethod
    def _require_deletable(evidence: OrgUnitDeleteCheck) -> None:
        if evidence.deletable:
            return
        code = (
            GoogleWorkspaceErrorCode.GOOGLE_ORGUNIT_DELETE_NOT_EMPTY
            if any(check.status == "not_empty" for check in evidence.checks)
            else GoogleWorkspaceErrorCode.GOOGLE_ORGUNIT_DELETE_EMPTINESS_UNPROVEN
        )
        raise OrgUnitDeleteBlockedError(code, evidence)

    def _conflicting_orgunit_write_exists(self, organization_id: UUID, org_unit_id: str) -> bool:
        """Another OU write that would add to, describe or move into this OU is still active.

        User restores bind their destination OU only inside an intent digest, so they are not
        listed here; the restore side refuses while this delete is active instead (both sides
        serialize on ``orgunit_claim``) and Google refuses to delete a non-empty OU.
        """

        wanted = normalize_orgunit_id(org_unit_id)
        for model, column, recover_by_preview in (
            (GoogleWorkspaceUserOrgUnitConfirmation, "destination_org_unit_id", True),
            (GoogleWorkspaceOrgUnitCreationConfirmation, "parent_org_unit_id", True),
            (GoogleWorkspaceOrgUnitDescriptionConfirmation, "target_org_unit_id", True),
            (GoogleWorkspaceUserCreationConfirmation, "org_unit_id", False),
        ):
            rows = self.db.execute(
                select(
                    getattr(model, column), model.status, model.expires_at, model.consumed_at
                ).where(
                    model.organization_id == organization_id,
                    model.status.in_(("pending", "executing", "unknown")),
                )
            ).all()
            for value, status, expires_at, consumed_at in rows:
                if not (
                    isinstance(value, str)
                    and normalize_orgunit_id(value) == wanted
                    and confirmation_claim_is_active(status, expires_at)
                ):
                    continue
                # Families without a resolver recover a stale in-flight row by a new preview
                # (``reissue_confirmation(recover_stale_in_flight=True)``); such a row no longer
                # blocks this delete either. Google still refuses to delete a non-empty OU.
                if recover_by_preview and confirmation_is_stale_in_flight(
                    status, expires_at, consumed_at
                ):
                    continue
                return True
        return False

    def _pending_confirmation(
        self, actor: User, organization_id: UUID, token: str
    ) -> GoogleWorkspaceOrgUnitDeleteConfirmation:
        confirmation = self.db.scalar(
            select(GoogleWorkspaceOrgUnitDeleteConfirmation).where(
                GoogleWorkspaceOrgUnitDeleteConfirmation.token_digest
                == confirmation_token_digest(token),
                GoogleWorkspaceOrgUnitDeleteConfirmation.organization_id == organization_id,
                GoogleWorkspaceOrgUnitDeleteConfirmation.actor_user_id == actor.id,
            )
        )
        if confirmation is None:
            raise GoogleWorkspaceError(
                GoogleWorkspaceErrorCode.GOOGLE_ORGUNIT_DELETE_CONFIRMATION_INVALID
            )
        if confirmation.status != "pending":
            raise GoogleWorkspaceError(
                GoogleWorkspaceErrorCode.GOOGLE_ORGUNIT_DELETE_CONFIRMATION_USED
            )
        if confirmation_is_expired(confirmation.expires_at):
            reject_pending_confirmation(
                self.db,
                GoogleWorkspaceOrgUnitDeleteConfirmation,
                confirmation.id,
                "expired",
                token_digest=confirmation_token_digest(token),
            )
            raise GoogleWorkspaceError(
                GoogleWorkspaceErrorCode.GOOGLE_ORGUNIT_DELETE_CONFIRMATION_EXPIRED
            )
        return confirmation

    def _validate_local_bindings(
        self,
        confirmation: GoogleWorkspaceOrgUnitDeleteConfirmation,
        organization: Organization,
        connector: ConnectorConfig,
        session_binding: str,
        digest: str,
    ) -> None:
        grant = self.db.get(
            WorkspaceTenantReauthenticationGrant, confirmation.reauthentication_grant_id
        )
        grant_ok = (
            grant is not None
            and grant.consumed_at is not None
            and grant.actor_user_id == confirmation.actor_user_id
            and grant.purpose == REAUTH_PURPOSE
            and grant.operation == OPERATION
            and grant.target_google_id == confirmation.target_org_unit_id
            and grant.session_binding_digest is not None
            and bool(session_binding)
            and secrets.compare_digest(grant.session_binding_digest, session_binding)
        )
        if (
            organization.customer_id != confirmation.customer_id
            or connector.id != confirmation.connector_config_id
            or connector.connection_config_revision != confirmation.connector_config_revision
            or not session_binding
            or not secrets.compare_digest(confirmation.session_binding_digest, session_binding)
            or not grant_ok
        ):
            self._reject_pending(confirmation.id, digest)
            raise GoogleWorkspaceError(GoogleWorkspaceErrorCode.GOOGLE_ORGUNIT_DELETE_STATE_CHANGED)

    @staticmethod
    def _identity_matches(
        unit: OrganizationalUnit, confirmation: GoogleWorkspaceOrgUnitDeleteConfirmation
    ) -> bool:
        return (
            unit.id == confirmation.target_org_unit_id
            and unit.name == confirmation.target_name
            and unit.path == confirmation.target_path
            and unit.parent_id == confirmation.parent_org_unit_id
            and unit.parent_path == confirmation.parent_path
        )

    # Emptiness evidence ---------------------------------------------------------------------

    def _gather(
        self,
        actor: User,
        organization_id: UUID,
        customer_id: str,
        target: OrganizationalUnit,
    ) -> OrgUnitDeleteCheck:
        hierarchy = self.orgunits.list_hierarchy_for_verified_customer(
            actor=actor, organization_id=organization_id, customer_id=customer_id
        )
        node, _ = GoogleWorkspaceOrgUnitOccupancy.locate(hierarchy.roots, target.id)
        if node.path != target.path or node.parent_id != target.parent_id:
            raise GoogleWorkspaceError(GoogleWorkspaceErrorCode.GOOGLE_ORGUNIT_LOOKUP_MISMATCH)
        checks = (
            self._user_check(actor, organization_id, customer_id, target),
            self._count_check("child_org_units", len(node.children), "child organizational unit"),
            self._device_check(actor, organization_id, customer_id, target),
            self._role_check(actor, organization_id, customer_id, target),
        )
        deletable = all(check.status == "empty" for check in checks)
        blocking: str | None = None
        if not deletable:
            blocking = (
                GoogleWorkspaceErrorCode.GOOGLE_ORGUNIT_DELETE_NOT_EMPTY.value
                if any(check.status == "not_empty" for check in checks)
                else GoogleWorkspaceErrorCode.GOOGLE_ORGUNIT_DELETE_EMPTINESS_UNPROVEN.value
            )
        assert target.parent_id is not None and target.parent_path is not None
        return OrgUnitDeleteCheck(
            org_unit_id=target.id,
            name=target.name,
            path=target.path,
            parent_org_unit_id=target.parent_id,
            parent_path=target.parent_path,
            checks=checks,
            deletable=deletable,
            blocking_code=blocking,
            typed_confirmation=typed_confirmation_for(target.path),
            known_limitations=KNOWN_LIMITATIONS,
        )

    @staticmethod
    def _count_check(
        key: CheckKey, count: int, noun: str, *, complete: bool = True, suffix: str = ""
    ) -> EmptinessCheck:
        if count == 0 and complete:
            return EmptinessCheck(key, "empty", 0, True, None, f"No {noun}s{suffix}.")
        bound = "" if complete else "at least "
        plural = noun if count == 1 and complete else f"{noun}s"
        detail = f"{bound}{count} {plural}{suffix}."
        return EmptinessCheck(key, "not_empty", count, complete, None, detail)

    @staticmethod
    def _unverifiable(key: CheckKey, reason: str) -> EmptinessCheck:
        if reason == "user_attribution_incomplete":
            hint = (
                "Google returned users for this organizational unit that WGASuite could not "
                "attribute to it. Check the users in the Admin console, then check again."
            )
        elif reason.endswith("_incomplete"):
            hint = "The count could not be completed within WGASuite's read budget."
        else:
            hint = UNVERIFIABLE_HINTS[key]
        return EmptinessCheck(key, "unverifiable", None, False, reason, f"Not verifiable. {hint}")

    def _user_check(
        self, actor: User, organization_id: UUID, customer_id: str, target: OrganizationalUnit
    ) -> EmptinessCheck:
        try:
            users = self.occupancy.count_users(
                actor=actor,
                organization_id=organization_id,
                customer_id=customer_id,
                path=target.path,
            )
        except GoogleWorkspaceError as error:
            if error.code in ORG_UNIT_PATH_CONTEXT_ERRORS:
                raise
            return self._unverifiable("users", error.code.value)
        if users.excluded_user_count > 0:
            # Google returned users for this OU's query that WGASuite could not attribute to the
            # OU or its subtree. They cannot be dropped from an emptiness proof.
            return self._unverifiable("users", "user_attribution_incomplete")
        count = max(users.direct_user_count, users.subtree_user_count)
        if users.status != "complete":
            if count > 0:
                return self._count_check("users", count, "user", complete=False)
            return self._unverifiable("users", "user_count_incomplete")
        return self._count_check("users", count, "user")

    def _role_check(
        self, actor: User, organization_id: UUID, customer_id: str, target: OrganizationalUnit
    ) -> EmptinessCheck:
        if self.admin_roles is None:
            return self._unverifiable("admin_role_assignments", "role_reader_unavailable")
        try:
            inventory = self.admin_roles.list_inventory_for_verified_customer(
                actor=actor, organization_id=organization_id, customer_id=customer_id
            )
        except GoogleWorkspaceError as error:
            if error.code in ORG_UNIT_PATH_CONTEXT_ERRORS:
                raise
            return self._unverifiable("admin_role_assignments", error.code.value)
        scoped = [
            assignment
            for assignment in inventory.assignments
            if assignment.scope_type != "CUSTOMER"
        ]
        if any(
            assignment.scope_type != "ORG_UNIT" or assignment.org_unit_id is None
            for assignment in scoped
        ):
            # An assignment whose scope cannot be attributed cannot prove "none on this OU".
            return self._unverifiable("admin_role_assignments", "role_scope_unrecognized")
        wanted = normalize_orgunit_id(target.id)
        count = sum(
            1
            for assignment in scoped
            if assignment.org_unit_id is not None
            and normalize_orgunit_id(assignment.org_unit_id) == wanted
        )
        return self._count_check(
            "admin_role_assignments",
            count,
            "admin role assignment",
            suffix=" scoped to this OU",
        )

    def _device_check(
        self, actor: User, organization_id: UUID, customer_id: str, target: OrganizationalUnit
    ) -> EmptinessCheck:
        try:
            count, complete = self._count_chromeos_devices(
                actor, organization_id, customer_id, target.id
            )
        except GoogleWorkspaceError as error:
            if error.code in ORG_UNIT_PATH_CONTEXT_ERRORS:
                raise
            return self._unverifiable("chromeos_devices", error.code.value)
        except Exception as error:  # pragma: no cover - defensive: never treat as empty
            mapped = map_google_api_error(error)
            return self._unverifiable("chromeos_devices", mapped.code.value)
        if not complete and count == 0:
            return self._unverifiable("chromeos_devices", "device_count_incomplete")
        return self._count_check("chromeos_devices", count, "ChromeOS device", complete=complete)

    def _count_chromeos_devices(
        self, actor: User, organization_id: UUID, customer_id: str, org_unit_id: str
    ) -> tuple[int, bool]:
        """Count ChromeOS devices directly in one OU; ``(count, complete)``. Read-only.

        The OU is addressed by its immutable ID, never by its path: the Directory discovery
        document (admin directory_v1, ``chromeosdevices.list``) documents ``orgUnitPath`` as "The
        full path of the organizational unit (minus the leading ``/``) or its unique ID". A path
        filter could silently match nothing after a rename or an encoding difference and report a
        false zero; the ID cannot drift. Google returns OU IDs as ``id:<id>``, the same form the
        delete itself sends.
        """

        bare_id = normalize_orgunit_id(org_unit_id)
        if not bare_id or not ORGUNIT_ID_PATTERN.fullmatch(bare_id) or ":" in bare_id:
            raise GoogleWorkspaceError(GoogleWorkspaceErrorCode.GOOGLE_RESOURCE_ID_INVALID)
        device_filter = f"id:{bare_id}"

        client: Any | None = None
        count = 0
        pages = 0
        page_token: str | None = None
        seen_tokens: set[str] = set()
        try:
            client = self.client_factory.for_orgunit_delete_checks(
                actor=actor,
                organization_id=organization_id,
                scopes=(CHROMEOS_DEVICE_READONLY_SCOPE,),
            )
            while True:
                if pages >= self.device_page_budget:
                    return count, False
                request: dict[str, Any] = {
                    "customerId": customer_id,
                    # Immutable OU ID (see the docstring), never the path.
                    "orgUnitPath": device_filter,
                    "includeChildOrgunits": False,
                    "maxResults": self.device_page_size,
                    "projection": "BASIC",
                    "fields": DEVICE_FIELDS,
                }
                if page_token is not None:
                    request["pageToken"] = page_token
                response = client.chromeosdevices().list(**request).execute(num_retries=0)
                pages += 1
                if not isinstance(response, dict):
                    raise GoogleWorkspaceError(GoogleWorkspaceErrorCode.GOOGLE_API_ERROR)
                devices = response.get("chromeosdevices") or []
                if not isinstance(devices, list) or any(
                    not isinstance(device, dict) for device in devices
                ):
                    raise GoogleWorkspaceError(GoogleWorkspaceErrorCode.GOOGLE_API_ERROR)
                # Every returned device counts, whatever path Google reports: a false "not
                # empty" only blocks a delete, a false "empty" could not be undone.
                count += len(devices)
                next_token = response.get("nextPageToken")
                if next_token is None or next_token == "":
                    return count, True
                if not isinstance(next_token, str) or next_token in seen_tokens:
                    raise GoogleWorkspaceError(GoogleWorkspaceErrorCode.GOOGLE_PAGE_TOKEN_INVALID)
                seen_tokens.add(next_token)
                page_token = next_token
        except GoogleWorkspaceError:
            raise
        except Exception as error:
            raise map_google_api_error(error) from None
        finally:
            _close(client, organization_id)

    @staticmethod
    def _state_fingerprint(
        customer_id: str, target: OrganizationalUnit, evidence: OrgUnitDeleteCheck
    ) -> str:
        return canonical_digest(
            {
                "customer_id": customer_id,
                "id": target.id,
                "name": target.name,
                "path": target.path,
                "parent_id": target.parent_id,
                "parent_path": target.parent_path,
                "checks": [
                    {"key": check.key, "status": check.status, "count": check.count}
                    for check in evidence.checks
                ],
            }
        )

    # Google write ---------------------------------------------------------------------------

    def _write_delete(
        self,
        actor: User,
        organization_id: UUID,
        customer_id: str,
        target: OrganizationalUnit,
    ) -> None:
        client: Any | None = None
        try:
            client = self.client_factory.for_orgunit_delete(
                actor=actor,
                organization_id=organization_id,
                scopes=(DIRECTORY_ORGUNIT_WRITE_SCOPE,),
            )
            client.orgunits().delete(customerId=customer_id, orgUnitPath=target.id).execute(
                num_retries=0
            )
        except HttpError as error:
            raise _delete_error(error) from None
        except GoogleWorkspaceError:
            raise
        except Exception as error:
            raise map_google_api_error(error) from None
        finally:
            _close(client, organization_id)

    # Status helpers -------------------------------------------------------------------------

    def _reject_pending(self, confirmation_id: UUID, token_digest: str) -> None:
        # Compare-and-set from this attempt's pending: a duplicate execute whose checks fail
        # must never overwrite a confirmation another request already consumed or re-issued.
        reject_pending_confirmation(
            self.db,
            GoogleWorkspaceOrgUnitDeleteConfirmation,
            confirmation_id,
            "rejected",
            token_digest=token_digest,
        )

    def _finish_execution(
        self,
        confirmation_id: UUID,
        status: Literal["unknown", "failed", "succeeded"],
        token_digest: str,
    ) -> None:
        finish_confirmation_execution(
            self.db,
            GoogleWorkspaceOrgUnitDeleteConfirmation,
            confirmation_id,
            status,
            token_digest=token_digest,
        )


def _delete_error(error: HttpError) -> GoogleWorkspaceError:
    """Map one delete rejection. Only timeouts, network errors and 5xx stay ambiguous."""

    status_code = getattr(error.resp, "status", None)
    if status_code in {400, 409, 412}:
        mapped = map_google_api_error(error)
        return GoogleWorkspaceError(
            GoogleWorkspaceErrorCode.GOOGLE_ORGUNIT_DELETE_REJECTED,
            google_reason=mapped.google_reason,
        )
    if status_code == 404:
        return GoogleWorkspaceError(GoogleWorkspaceErrorCode.GOOGLE_ORGUNIT_NOT_FOUND)
    return map_google_api_error(error)


def _close(client: Any | None, organization_id: UUID) -> None:
    if client is None:
        return
    close = getattr(client, "close", None)
    if callable(close):
        try:
            close()
        except Exception:
            logger.warning(
                "Closing Google OU delete client failed organization_id=%s", organization_id
            )


__all__ = [
    "CHECK_ORDER",
    "TYPED_ACKNOWLEDGEMENT",
    "GoogleWorkspaceOrgUnitDeleteService",
    "OrgUnitDeleteAmbiguousError",
    "OrgUnitDeleteBlockedError",
    "OrgUnitDeleteCheck",
    "OrgUnitDeletePreview",
    "OrgUnitDeleteReconciliationResult",
    "OrgUnitDeleteResult",
    "typed_confirmation_for",
]
