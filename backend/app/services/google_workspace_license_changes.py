"""LIC-001.2 guarded single-user license assign, reassign and remove.

Contract (``docs/MUTATION_SAFETY.md``, ``docs/LIC-001_LICENSING.md`` §5):

* customer-administrator scope (the same role as other Directory user writes) checked locally
  before any Google client; the write client comes only from the admin-gated
  ``for_licensing_writes`` factory method, reads keep ``for_licensing_reads``;
* only reviewed, per-user SKUs of WGASuite's catalogue (``WRITABLE_SKUS``) can be written;
* the target is resolved by immutable ID inside the verified Google customer; the delegated
  administrator subject, the acting administrator, the connector service identity, guests,
  archived and deleted users are never eligible, and administrators are protected from remove
  and reassign;
* the preview reads the user's current assignments for the product (``licenseAssignments.get``
  per catalogued SKU of that one product) and returns a random five-minute confirmation whose
  SHA-256 digest is bound to actor, customer, organization, connector ID + configuration
  revision, bearer session, target ID + primary email, product/SKU(s), the intent and a state
  fingerprint of the observed assignments;
* remove and reassign drop a license and additionally require a purpose-scoped reauthentication
  grant (bound to session, connector revision, target and the exact product/SKU change) and a
  typed confirmation;
* execution re-checks the local bindings before any Google client, re-reads the state, atomically
  consumes the confirmation and sends exactly one ``insert``/``patch``/``delete`` with
  ``num_retries=0``. Timeouts, network errors and 5xx are ``unknown`` and are only observed through
  bounded read-only ``licenseAssignments.get`` reconciliation; nothing is ever retried.
"""

from __future__ import annotations

import json
import logging
import secrets
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Literal
from uuid import UUID

from googleapiclient.errors import HttpError
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.connectors.google_workspace_client import GoogleWorkspaceClientFactory
from app.connectors.google_workspace_credentials import LICENSING_SCOPE
from app.connectors.google_workspace_errors import (
    GoogleWorkspaceError,
    GoogleWorkspaceErrorCode,
    map_google_api_error,
)
from app.core.config import Settings, get_settings
from app.models import (
    ConnectorConfig,
    GoogleWorkspaceLicenseChangeConfirmation,
    Organization,
    User,
    WorkspaceTenantReauthenticationGrant,
)
from app.services.google_workspace_licensing import (
    CATALOGUE_BY_PRODUCT_ID,
    UNCHECKED_OUTCOME,
    GoogleWorkspaceLicensing,
    LicenseGetOutcome,
    LicenseLookupBudget,
    LicenseProduct,
    run_license_get_batches,
)
from app.services.google_workspace_mutation_safety import (
    BoundedReconciliationWindow,
    ConfirmationReissueConflict,
    acquire_mutation_claim_lock,
    conclude_unresolved_confirmation,
    confirmation_is_expired,
    confirmation_token_digest,
    conflicting_user_mutation_exists,
    consume_confirmation,
    finish_confirmation_execution,
    is_ambiguous_mutation_error,
    issue_confirmation,
    reissue_confirmation,
    reject_pending_confirmation,
)
from app.services.google_workspace_user_lifecycle import (
    authorize_locally,
    canonical_digest,
    confirmation_is_unresolved,
    consume_reauthentication_grant,
    issue_reauthentication_grant,
    tenant_connector,
)
from app.services.google_workspace_user_lookup import (
    GoogleWorkspaceUserLookup,
    GoogleWorkspaceUserLookupResult,
)
from app.services.passwords import verify_password

logger = logging.getLogger(__name__)

LicenseOperation = Literal["license_assign", "license_reassign", "license_remove"]
OPERATIONS: frozenset[str] = frozenset({"license_assign", "license_reassign", "license_remove"})
# Operations that drop a license and therefore need reauthentication and a typed confirmation.
DROPPING_OPERATIONS: frozenset[str] = frozenset({"license_reassign", "license_remove"})
REAUTH_PURPOSES = {
    "license_remove": "google_workspace_license_remove",
    "license_reassign": "google_workspace_license_reassign",
}
TYPED_CONFIRMATION_VERBS = {
    "license_remove": "REMOVE LICENSE",
    "license_reassign": "CHANGE LICENSE",
}
OUTCOMES = {
    "license_assign": "assigned",
    "license_reassign": "reassigned",
    "license_remove": "removed",
}

# Reviewed per-user SKUs that WGASuite may write (LIC-001.2 design §5.1). Everything else in the
# read catalogue stays read-only: legacy G Suite and education/nonprofit editions of the
# Google-Apps product, archived-user licenses (101034), education (101031/101037), Gemini add-ons
# (101047/101068) and the smaller add-ons. A SKU only becomes writable through an explicit,
# reviewed change of this table.
WRITABLE_SKUS: dict[str, frozenset[str]] = {
    "Google-Apps": frozenset(
        {
            "1010020027",  # Business Starter
            "1010020028",  # Business Standard
            "1010020025",  # Business Plus
            "1010060003",  # Enterprise Essentials
            "1010020029",  # Enterprise Starter
            "1010020026",  # Enterprise Standard
            "1010020020",  # Enterprise Plus
            "1010060001",  # Essentials
            "1010060005",  # Enterprise Essentials Plus
            "1010020030",  # Frontline Starter
            "1010020031",  # Frontline Standard
            "1010020034",  # Frontline Plus
        }
    ),
    "Google-Vault": frozenset({"Google-Vault", "Google-Vault-Former-Employee"}),
    "101033": frozenset(
        {"1010330003", "1010330004", "1010330002", "1010330005", "1010330006"}
    ),
    "101043": frozenset({"1010430002", "1010430003", "1010430001"}),
    "101001": frozenset({"1010010001"}),
    "101005": frozenset({"1010050001"}),
    "101038": frozenset({"1010380001", "1010380002", "1010380003"}),
    "101054": frozenset({"1010540001"}),
}

STATE_READ_TIMEOUT_SECONDS = 10.0
STATE_READ_MAX_SECONDS = 45.0
GET_FIELDS = "productId,skuId,userId"
TYPED_ACKNOWLEDGEMENT = "ACKNOWLEDGE UNKNOWN"

ASSIGN_IMPACT_WARNINGS = (
    "Google may start billing for this license: on a Flexible Plan each assigned license is "
    "charged; on an Annual/Fixed-Term Plan an unused purchased seat must be available, "
    "otherwise Google refuses the assignment.",
    "The user gains access to the services included in this SKU, subject to the tenant's "
    "service settings for the user's organizational unit.",
    "Assigning a license does not change the user's password, organizational unit, groups or "
    "data.",
)
REASSIGN_IMPACT_WARNINGS = (
    "The current SKU is replaced by the selected SKU in one request. Services that are not "
    "included in the new SKU stop working for this user.",
    "Data the user created in services that are no longer licensed is kept by Google according "
    "to its own retention rules but may become inaccessible; export what the user still needs "
    "first. WGASuite does not move or back up data.",
    "Billing follows the new SKU's subscription and plan. On an Annual/Fixed-Term Plan the new "
    "SKU needs an available seat, and the old seat stays paid until the commitment ends.",
)
REMOVE_IMPACT_WARNINGS = (
    "The user loses access to the services of this SKU. Without any Google Workspace license the "
    "user can no longer use Gmail, Drive, Calendar, Meet and the other core services.",
    "Google keeps the account; how long service data of an unlicensed user stays available "
    "follows Google's current policy, and data can become inaccessible or be deleted. Transfer "
    "or export required data first. WGASuite does not move or back up data.",
    "Billing: on a Flexible Plan charges for this license stop; on an Annual/Fixed-Term Plan the "
    "seat remains paid and becomes available for another user.",
    "If the tenant uses automatic license assignment, Google can assign a license to this user "
    "again.",
)


@dataclass(frozen=True)
class LicenseChangeIntent:
    operation: LicenseOperation
    product_id: str
    sku_id: str
    new_sku_id: str | None


@dataclass(frozen=True)
class WritableSku:
    sku_id: str
    sku_name: str


@dataclass(frozen=True)
class WritableProduct:
    product_id: str
    product_name: str
    skus: tuple[WritableSku, ...]


@dataclass(frozen=True)
class LicenseChangeReauthenticationResult:
    reauthentication_token: str
    expires_at: datetime


@dataclass(frozen=True)
class LicenseChangePreview:
    operation: LicenseOperation
    target_google_id: str
    primary_email: str
    full_name: str | None
    product_id: str
    product_name: str
    sku_id: str
    sku_name: str
    new_sku_id: str | None
    new_sku_name: str | None
    current_sku_ids: list[str]
    requires_reauthentication: bool
    typed_confirmation: str | None
    confirmation_token: str
    expires_at: datetime
    effect: str
    impact_warnings: list[str] = field(default_factory=list)


@dataclass(frozen=True)
class LicenseChangeResult:
    operation: LicenseOperation
    target_google_id: str
    primary_email: str
    product_id: str
    sku_id: str
    new_sku_id: str | None
    outcome: Literal["assigned", "reassigned", "removed"]
    message: str


@dataclass(frozen=True)
class LicenseChangeReconciliationResult:
    operation: LicenseOperation
    status: Literal["observed_applied_unattributed", "observed_not_applied", "unknown"]
    target_google_id: str
    product_id: str
    sku_id: str
    new_sku_id: str | None
    attempts: int
    correlation_id: str
    previous_status: Literal["unknown", "executing"]
    resolved_by_original_actor: bool
    message: str


class LicenseChangeAmbiguousError(GoogleWorkspaceError):
    def __init__(self, code: GoogleWorkspaceErrorCode, correlation_id: UUID):
        self.correlation_id = str(correlation_id)
        super().__init__(code)


class _UnverifiedWriteResponse(GoogleWorkspaceError):
    """Google accepted the request but did not return the approved state: outcome unknown."""

    def __init__(self) -> None:
        super().__init__(GoogleWorkspaceErrorCode.GOOGLE_API_ERROR)


def writable_catalogue() -> tuple[WritableProduct, ...]:
    """The reviewed, writable subset of the read catalogue, in catalogue order."""

    products: list[WritableProduct] = []
    for product_id, sku_ids in WRITABLE_SKUS.items():
        product = CATALOGUE_BY_PRODUCT_ID[product_id]
        products.append(
            WritableProduct(
                product_id=product.product_id,
                product_name=product.name,
                skus=tuple(
                    WritableSku(sku_id=sku.sku_id, sku_name=sku.name)
                    for sku in product.skus
                    if sku.sku_id in sku_ids
                ),
            )
        )
    return tuple(products)


def reauthentication_purpose(intent: LicenseChangeIntent) -> str:
    """Bind the grant to the exact product/SKU change; the grant table has no SKU columns."""

    digest = canonical_digest(
        {
            "operation": intent.operation,
            "product_id": intent.product_id,
            "sku_id": intent.sku_id,
            "new_sku_id": intent.new_sku_id,
        }
    )
    return f"{REAUTH_PURPOSES[intent.operation]}:{digest[:32]}"


class GoogleWorkspaceLicenseChangeService:
    """Guard one license write for one verified user, nothing else."""

    def __init__(
        self,
        db: Session,
        client_factory: GoogleWorkspaceClientFactory,
        user_lookup: GoogleWorkspaceUserLookup,
        settings: Settings,
        *,
        reconciliation_window: Callable[[], BoundedReconciliationWindow] | None = None,
        monotonic: Callable[[], float] = time.monotonic,
    ) -> None:
        self.db = db
        self.client_factory = client_factory
        self.user_lookup = user_lookup
        self.settings = settings
        self.reconciliation_window = reconciliation_window or BoundedReconciliationWindow
        self.monotonic = monotonic

    @classmethod
    def from_settings(cls, db: Session) -> GoogleWorkspaceLicenseChangeService:
        factory = GoogleWorkspaceClientFactory.from_settings(db)
        return cls(db, factory, GoogleWorkspaceUserLookup(factory), get_settings())

    # Public workflow ------------------------------------------------------------------------

    def reauthenticate(
        self,
        *,
        actor: User,
        organization_id: UUID,
        target_google_id: str,
        operation: str,
        product_id: str,
        sku_id: str,
        new_sku_id: str | None,
        password: str,
        session_binding: str,
    ) -> LicenseChangeReauthenticationResult:
        intent = self._intent(operation, product_id, sku_id, new_sku_id)
        if intent.operation not in DROPPING_OPERATIONS:
            raise GoogleWorkspaceError(GoogleWorkspaceErrorCode.LICENSE_CHANGE_INPUT_INVALID)
        authorize_locally(self.db, self.settings, actor, organization_id)
        if not verify_password(password, actor.hashed_password):
            raise GoogleWorkspaceError(
                GoogleWorkspaceErrorCode.LICENSE_CHANGE_REAUTHENTICATION_FAILED
            )
        organization, connector, target = self._resolve_target(
            actor, organization_id, target_google_id, intent.operation
        )
        token, expires_at = issue_reauthentication_grant(
            self.db,
            self.settings,
            actor=actor,
            purpose=reauthentication_purpose(intent),
            operation=intent.operation,
            organization=organization,
            connector=connector,
            target_google_id=target.id,
            session_binding=session_binding,
        )
        return LicenseChangeReauthenticationResult(token, expires_at)

    def preview(
        self,
        *,
        actor: User,
        organization_id: UUID,
        target_google_id: str,
        operation: str,
        product_id: str,
        sku_id: str,
        new_sku_id: str | None,
        impact_acknowledged: bool,
        reauthentication_token: str | None,
        session_binding: str,
    ) -> LicenseChangePreview:
        intent = self._intent(operation, product_id, sku_id, new_sku_id)
        self._require_acknowledged(impact_acknowledged)
        if (intent.operation in DROPPING_OPERATIONS) != bool(reauthentication_token):
            raise GoogleWorkspaceError(
                GoogleWorkspaceErrorCode.LICENSE_CHANGE_REAUTHENTICATION_REQUIRED
                if intent.operation in DROPPING_OPERATIONS
                else GoogleWorkspaceErrorCode.LICENSE_CHANGE_INPUT_INVALID
            )
        product = CATALOGUE_BY_PRODUCT_ID[intent.product_id]
        organization, connector, target = self._resolve_target(
            actor, organization_id, target_google_id, intent.operation
        )
        held = self._read_product_state(actor, organization_id, product, target.primary_email)
        self._require_eligible(intent, held)
        acquire_mutation_claim_lock(self.db, organization_id, f"user:{target.id}")
        existing = self.db.scalar(
            select(GoogleWorkspaceLicenseChangeConfirmation).where(
                GoogleWorkspaceLicenseChangeConfirmation.organization_id == organization_id,
                GoogleWorkspaceLicenseChangeConfirmation.target_google_id == target.id,
            )
        )
        if existing is not None and existing.status in {"executing", "unknown"}:
            raise GoogleWorkspaceError(GoogleWorkspaceErrorCode.LICENSE_CHANGE_UNRESOLVED)
        if conflicting_user_mutation_exists(
            self.db, organization_id=organization_id, target_google_id=target.id
        ):
            raise GoogleWorkspaceError(
                GoogleWorkspaceErrorCode.LICENSE_CHANGE_CONFIRMATION_USED
            )
        grant_id: UUID | None = None
        if intent.operation in DROPPING_OPERATIONS:
            assert reauthentication_token is not None
            grant = consume_reauthentication_grant(
                self.db,
                actor=actor,
                purpose=reauthentication_purpose(intent),
                operation=intent.operation,
                organization=organization,
                connector=connector,
                target_google_id=target.id,
                token=reauthentication_token,
                session_binding=session_binding,
                error_code=GoogleWorkspaceErrorCode.LICENSE_CHANGE_REAUTHENTICATION_REQUIRED,
            )
            grant_id = grant.id
        confirmation_grant = issue_confirmation()
        values: dict[str, Any] = {
            "customer_id": organization.customer_id,
            "connector_config_id": connector.id,
            "connector_config_revision": connector.connection_config_revision,
            "actor_user_id": actor.id,
            "session_binding_digest": session_binding,
            "reauthentication_grant_id": grant_id,
            "google_customer_id": target.customer_id,
            "expected_primary_email": target.primary_email,
            "operation": intent.operation,
            "product_id": intent.product_id,
            "sku_id": intent.sku_id,
            "new_sku_id": intent.new_sku_id,
            "requested_changes_digest": self._intent_digest(intent, impact_acknowledged),
            "state_fingerprint": self._state_fingerprint(target, product, held),
            "token_digest": confirmation_grant.token_digest,
            "status": "pending",
            "expires_at": confirmation_grant.expires_at,
            "consumed_at": None,
        }
        try:
            if existing is None:
                existing = GoogleWorkspaceLicenseChangeConfirmation(
                    organization_id=organization_id, target_google_id=target.id, **values
                )
                self.db.add(existing)
            else:
                reissue_confirmation(
                    self.db, GoogleWorkspaceLicenseChangeConfirmation, existing, values
                )
            self.db.commit()
        except (IntegrityError, ConfirmationReissueConflict):
            self.db.rollback()
            raise GoogleWorkspaceError(
                GoogleWorkspaceErrorCode.LICENSE_CHANGE_CONFIRMATION_USED
            ) from None
        sku_names = {sku.sku_id: sku.name for sku in product.skus}
        return LicenseChangePreview(
            operation=intent.operation,
            target_google_id=target.id,
            primary_email=target.primary_email,
            full_name=target.full_name,
            product_id=product.product_id,
            product_name=product.name,
            sku_id=intent.sku_id,
            sku_name=sku_names[intent.sku_id],
            new_sku_id=intent.new_sku_id,
            new_sku_name=sku_names[intent.new_sku_id] if intent.new_sku_id else None,
            current_sku_ids=list(held),
            requires_reauthentication=intent.operation in DROPPING_OPERATIONS,
            typed_confirmation=self.typed_confirmation(intent.operation, target.primary_email),
            confirmation_token=confirmation_grant.token,
            expires_at=confirmation_grant.expires_at,
            effect=self._effect(intent),
            impact_warnings=list(self._warnings(intent.operation)),
        )

    def execute(
        self,
        *,
        actor: User,
        organization_id: UUID,
        confirmation_token: str,
        typed_confirmation: str | None,
        operation: str,
        product_id: str,
        sku_id: str,
        new_sku_id: str | None,
        impact_acknowledged: bool,
        session_binding: str,
    ) -> LicenseChangeResult:
        intent = self._intent(operation, product_id, sku_id, new_sku_id)
        self._require_acknowledged(impact_acknowledged)
        organization = authorize_locally(self.db, self.settings, actor, organization_id)
        # Every transition of this request is bound to the attempt its token belongs to.
        digest = confirmation_token_digest(confirmation_token)
        confirmation = self._pending_confirmation(
            actor, organization_id, confirmation_token, intent, impact_acknowledged
        )
        # Local bindings (tenant, connector id/revision, session, reauthentication grant) are
        # re-validated from the database before any Google client is constructed.
        connector = tenant_connector(self.db, organization_id)
        self._validate_local_bindings(
            confirmation, organization, connector, session_binding, digest
        )
        expected_typed = self.typed_confirmation(
            intent.operation, confirmation.expected_primary_email
        )
        if expected_typed is not None and (
            typed_confirmation is None
            or typed_confirmation.strip().casefold() != expected_typed.casefold()
        ):
            raise GoogleWorkspaceError(
                GoogleWorkspaceErrorCode.LICENSE_CHANGE_TYPED_CONFIRMATION_INVALID
            )
        product = CATALOGUE_BY_PRODUCT_ID[intent.product_id]
        _, connector, target = self._resolve_target(
            actor, organization_id, confirmation.target_google_id, intent.operation
        )
        held = self._read_product_state(actor, organization_id, product, target.primary_email)
        if (
            target.id != confirmation.target_google_id
            or target.customer_id != confirmation.google_customer_id
            or target.primary_email.casefold() != confirmation.expected_primary_email.casefold()
            or self._state_fingerprint(target, product, held) != confirmation.state_fingerprint
        ):
            self._reject_pending(confirmation.id, "rejected", digest)
            raise GoogleWorkspaceError(GoogleWorkspaceErrorCode.LICENSE_CHANGE_STATE_CHANGED)
        acquire_mutation_claim_lock(self.db, organization_id, f"user:{target.id}")
        # Repeat the local binding check under the claim lock, in the consuming transaction.
        self.db.refresh(connector)
        self._validate_local_bindings(
            confirmation, organization, connector, session_binding, digest
        )
        if not consume_confirmation(
            self.db,
            GoogleWorkspaceLicenseChangeConfirmation,
            confirmation_id=confirmation.id,
            token_digest=digest,
        ):
            raise GoogleWorkspaceError(
                GoogleWorkspaceErrorCode.LICENSE_CHANGE_CONFIRMATION_USED
            )
        confirmation_id = confirmation.id
        try:
            self._write(actor, organization_id, intent, target.primary_email)
        except GoogleWorkspaceError as error:
            if is_ambiguous_mutation_error(error) or isinstance(error, _UnverifiedWriteResponse):
                self._finish_execution(confirmation_id, "unknown", digest)
                raise LicenseChangeAmbiguousError(error.code, confirmation_id) from None
            self._finish_execution(confirmation_id, "failed", digest)
            raise
        self._finish_execution(confirmation_id, "succeeded", digest)
        return LicenseChangeResult(
            operation=intent.operation,
            target_google_id=target.id,
            primary_email=target.primary_email,
            product_id=intent.product_id,
            sku_id=intent.sku_id,
            new_sku_id=intent.new_sku_id,
            outcome=OUTCOMES[intent.operation],  # type: ignore[arg-type]
            message=self._success_message(intent.operation),
        )

    def reconcile(
        self,
        *,
        actor: User,
        organization_id: UUID,
        confirmation_token: str,
    ) -> LicenseChangeReconciliationResult:
        """Original actor: bounded read-only observation of an unresolved write by its token."""

        authorize_locally(self.db, self.settings, actor, organization_id)
        confirmation = self.db.scalar(
            select(GoogleWorkspaceLicenseChangeConfirmation).where(
                GoogleWorkspaceLicenseChangeConfirmation.token_digest
                == confirmation_token_digest(confirmation_token),
                GoogleWorkspaceLicenseChangeConfirmation.organization_id == organization_id,
                GoogleWorkspaceLicenseChangeConfirmation.actor_user_id == actor.id,
            )
        )
        if confirmation is None or not confirmation_is_unresolved(
            confirmation.status, confirmation.consumed_at
        ):
            raise GoogleWorkspaceError(
                GoogleWorkspaceErrorCode.LICENSE_CHANGE_RECONCILIATION_NOT_AVAILABLE
            )
        # Bind the conclusion to the attempt this reconcile read and checked.
        digest = confirmation.token_digest
        self._require_same_connector(confirmation, organization_id)
        previous = "unknown" if confirmation.status == "unknown" else "executing"
        attempts = 0
        applied: bool | None = None
        for attempt in self.reconciliation_window().attempts():
            attempts = attempt.number
            try:
                applied = self.observe(
                    actor, organization_id, confirmation, timeout=attempt.request_timeout_seconds
                )
            except GoogleWorkspaceError as error:
                if error.retryable or is_ambiguous_mutation_error(error):
                    continue
                raise
            if applied:
                break
        return self._conclude(confirmation, digest, actor, applied, attempts, previous)

    def resolve_unknown(
        self,
        *,
        actor: User,
        organization_id: UUID,
        correlation_id: UUID,
        typed_acknowledgement: str,
    ) -> LicenseChangeReconciliationResult:
        """Any customer administrator: close a stale unresolved write after one fresh read.

        Needs no token, so a lost token or an absent actor cannot lock license changes for the
        user forever. It never writes to Google and never claims causation.
        """

        authorize_locally(self.db, self.settings, actor, organization_id)
        if typed_acknowledgement != TYPED_ACKNOWLEDGEMENT:
            raise GoogleWorkspaceError(
                GoogleWorkspaceErrorCode.LICENSE_CHANGE_RECONCILIATION_NOT_AVAILABLE
            )
        confirmation = self.db.scalar(
            select(GoogleWorkspaceLicenseChangeConfirmation).where(
                GoogleWorkspaceLicenseChangeConfirmation.id == correlation_id,
                GoogleWorkspaceLicenseChangeConfirmation.organization_id == organization_id,
            )
        )
        if confirmation is None or not confirmation_is_unresolved(
            confirmation.status, confirmation.consumed_at
        ):
            raise GoogleWorkspaceError(
                GoogleWorkspaceErrorCode.LICENSE_CHANGE_RECONCILIATION_NOT_AVAILABLE
            )
        digest = confirmation.token_digest
        self._require_same_connector(confirmation, organization_id)
        previous = "unknown" if confirmation.status == "unknown" else "executing"
        applied = self.observe(actor, organization_id, confirmation)
        return self._conclude(confirmation, digest, actor, applied, 1, previous)

    @staticmethod
    def typed_confirmation(operation: str, primary_email: str) -> str | None:
        verb = TYPED_CONFIRMATION_VERBS.get(operation)
        return f"{verb} {primary_email}" if verb else None

    # Observation ----------------------------------------------------------------------------

    def observe(
        self,
        actor: User,
        organization_id: UUID,
        confirmation: GoogleWorkspaceLicenseChangeConfirmation,
        *,
        timeout: float = STATE_READ_TIMEOUT_SECONDS,
    ) -> bool:
        """Return whether the approved end state is visible. Read-only ``get`` calls only."""

        product = CATALOGUE_BY_PRODUCT_ID[confirmation.product_id]
        email = confirmation.expected_primary_email
        client: Any | None = None
        try:
            client = self._read_client(actor, organization_id, timeout)

            def holds(sku_id: str) -> bool:
                # Observation is strict: any 400/403 on a written (reviewed) SKU is treated as
                # "product not available" and leaves the outcome unresolved, never as "not held".
                return self._holds(client, product, sku_id, email, first_sku=True)

            if confirmation.operation == "license_assign":
                return holds(confirmation.sku_id)
            if confirmation.operation == "license_remove":
                return not holds(confirmation.sku_id)
            assert confirmation.new_sku_id is not None
            return holds(confirmation.new_sku_id) and not holds(confirmation.sku_id)
        finally:
            _close(client, organization_id)

    def _conclude(
        self,
        confirmation: GoogleWorkspaceLicenseChangeConfirmation,
        token_digest: str,
        actor: User,
        applied: bool | None,
        attempts: int,
        previous: str,
    ) -> LicenseChangeReconciliationResult:
        base: dict[str, Any] = {
            "operation": confirmation.operation,
            "target_google_id": confirmation.target_google_id,
            "product_id": confirmation.product_id,
            "sku_id": confirmation.sku_id,
            "new_sku_id": confirmation.new_sku_id,
            "attempts": attempts,
            "correlation_id": str(confirmation.id),
            "previous_status": previous,
            "resolved_by_original_actor": confirmation.actor_user_id == actor.id,
        }
        if applied is None:
            return LicenseChangeReconciliationResult(
                status="unknown",
                message=(
                    "No observation was possible. The outcome remains unknown; WGASuite does not "
                    "retry the license change."
                ),
                **base,
            )
        # Conclusive, never a retry: the approved state visible closes the row as reconciled;
        # otherwise it closes as failed so the user is no longer blocked.
        if not conclude_unresolved_confirmation(
            self.db,
            GoogleWorkspaceLicenseChangeConfirmation,
            confirmation.id,
            "reconciled" if applied else "failed",
            token_digest=token_digest,
        ):
            raise GoogleWorkspaceError(
                GoogleWorkspaceErrorCode.LICENSE_CHANGE_RECONCILIATION_NOT_AVAILABLE
            )
        if applied:
            return LicenseChangeReconciliationResult(
                status="observed_applied_unattributed",
                message=(
                    "Google now shows the approved license state, but the uncertain request "
                    "cannot be conclusively attributed to WGASuite."
                ),
                **base,
            )
        return LicenseChangeReconciliationResult(
            status="observed_not_applied",
            message=(
                "Google does not show the approved license state, so the uncertain change is "
                "recorded as not applied. Nothing was retried; review the user's licenses before "
                "starting a new change."
            ),
            **base,
        )

    def _require_same_connector(
        self, confirmation: GoogleWorkspaceLicenseChangeConfirmation, organization_id: UUID
    ) -> None:
        # Reconciliation needs the same connector record but not the same revision, so a
        # configuration change cannot strand an unknown outcome.
        connector = tenant_connector(self.db, organization_id)
        if connector.id != confirmation.connector_config_id:
            raise GoogleWorkspaceError(
                GoogleWorkspaceErrorCode.LICENSE_CHANGE_RECONCILIATION_NOT_AVAILABLE
            )

    # Validation -----------------------------------------------------------------------------

    @staticmethod
    def _intent(
        operation: str, product_id: str, sku_id: str, new_sku_id: str | None
    ) -> LicenseChangeIntent:
        if operation not in OPERATIONS:
            raise GoogleWorkspaceError(GoogleWorkspaceErrorCode.LICENSE_CHANGE_INPUT_INVALID)
        if product_id not in CATALOGUE_BY_PRODUCT_ID:
            raise GoogleWorkspaceError(GoogleWorkspaceErrorCode.LICENSING_PRODUCT_UNSUPPORTED)
        if (operation == "license_reassign") != (new_sku_id is not None) or (
            new_sku_id is not None and new_sku_id == sku_id
        ):
            raise GoogleWorkspaceError(GoogleWorkspaceErrorCode.LICENSE_CHANGE_INPUT_INVALID)
        writable = WRITABLE_SKUS.get(product_id, frozenset())
        for value in (sku_id, new_sku_id):
            if value is not None and value not in writable:
                raise GoogleWorkspaceError(GoogleWorkspaceErrorCode.LICENSE_SKU_NOT_WRITABLE)
        return LicenseChangeIntent(operation, product_id, sku_id, new_sku_id)  # type: ignore[arg-type]

    @staticmethod
    def _require_acknowledged(impact_acknowledged: bool) -> None:
        if impact_acknowledged is not True:
            raise GoogleWorkspaceError(GoogleWorkspaceErrorCode.LICENSE_CHANGE_INPUT_INVALID)

    @staticmethod
    def _require_eligible(intent: LicenseChangeIntent, held: tuple[str, ...]) -> None:
        if intent.operation == "license_assign":
            if held:
                raise GoogleWorkspaceError(GoogleWorkspaceErrorCode.LICENSE_ALREADY_ASSIGNED)
            return
        if intent.sku_id not in held:
            raise GoogleWorkspaceError(GoogleWorkspaceErrorCode.LICENSE_ASSIGNMENT_NOT_FOUND)
        if intent.new_sku_id is not None and intent.new_sku_id in held:
            raise GoogleWorkspaceError(GoogleWorkspaceErrorCode.LICENSE_ALREADY_ASSIGNED)

    def _resolve_target(
        self, actor: User, organization_id: UUID, target_google_id: str, operation: str
    ) -> tuple[Organization, ConnectorConfig, GoogleWorkspaceUserLookupResult]:
        organization = authorize_locally(self.db, self.settings, actor, organization_id)
        connector = tenant_connector(self.db, organization_id)
        normalized = target_google_id.strip()
        if not normalized.isdigit() or len(normalized) > 30:
            raise GoogleWorkspaceError(GoogleWorkspaceErrorCode.GOOGLE_RESOURCE_ID_INVALID)
        target = self.user_lookup.lookup_by_id(
            actor=actor, organization_id=organization_id, user_id=normalized
        )
        assert connector.admin_subject_email is not None
        administrator = self.user_lookup.lookup(
            actor=actor, organization_id=organization_id, email=connector.admin_subject_email
        )
        if target.customer_id != administrator.customer_id:
            raise GoogleWorkspaceError(GoogleWorkspaceErrorCode.GOOGLE_TENANT_MISMATCH)
        identities = {
            target.primary_email.casefold(),
            *(value.casefold() for value in target.aliases),
            *(value.casefold() for value in target.non_editable_aliases),
        }
        if (
            target.id == administrator.id
            or connector.admin_subject_email.casefold() in identities
        ):
            raise GoogleWorkspaceError(GoogleWorkspaceErrorCode.GOOGLE_USER_ADMIN_PROTECTED)
        if actor.email.casefold() in identities:
            raise GoogleWorkspaceError(GoogleWorkspaceErrorCode.GOOGLE_USER_SELF_PROTECTED)
        if (
            connector.service_account_email
            and connector.service_account_email.casefold() in identities
        ):
            raise GoogleWorkspaceError(
                GoogleWorkspaceErrorCode.GOOGLE_USER_SERVICE_ACCOUNT_PROTECTED
            )
        if target.is_guest_user is not False:
            raise GoogleWorkspaceError(GoogleWorkspaceErrorCode.GOOGLE_USER_GUEST_PROTECTED)
        if target.archived is True:
            raise GoogleWorkspaceError(GoogleWorkspaceErrorCode.GOOGLE_USER_ARCHIVED)
        if target.deletion_time is not None:
            raise GoogleWorkspaceError(GoogleWorkspaceErrorCode.GOOGLE_USER_DELETED)
        if operation in DROPPING_OPERATIONS and (
            target.is_super_admin is not False or target.is_delegated_admin is not False
        ):
            raise GoogleWorkspaceError(GoogleWorkspaceErrorCode.LICENSE_TARGET_PROTECTED)
        return organization, connector, target

    def _pending_confirmation(
        self,
        actor: User,
        organization_id: UUID,
        token: str,
        intent: LicenseChangeIntent,
        impact_acknowledged: bool,
    ) -> GoogleWorkspaceLicenseChangeConfirmation:
        confirmation = self.db.scalar(
            select(GoogleWorkspaceLicenseChangeConfirmation).where(
                GoogleWorkspaceLicenseChangeConfirmation.token_digest
                == confirmation_token_digest(token),
                GoogleWorkspaceLicenseChangeConfirmation.organization_id == organization_id,
                GoogleWorkspaceLicenseChangeConfirmation.actor_user_id == actor.id,
                GoogleWorkspaceLicenseChangeConfirmation.operation == intent.operation,
            )
        )
        if confirmation is None or not secrets.compare_digest(
            confirmation.requested_changes_digest,
            self._intent_digest(intent, impact_acknowledged),
        ):
            raise GoogleWorkspaceError(
                GoogleWorkspaceErrorCode.LICENSE_CHANGE_CONFIRMATION_INVALID
            )
        if confirmation.status != "pending":
            raise GoogleWorkspaceError(
                GoogleWorkspaceErrorCode.LICENSE_CHANGE_CONFIRMATION_USED
            )
        if confirmation_is_expired(confirmation.expires_at):
            self._reject_pending(confirmation.id, "expired", confirmation_token_digest(token))
            raise GoogleWorkspaceError(
                GoogleWorkspaceErrorCode.LICENSE_CHANGE_CONFIRMATION_EXPIRED
            )
        return confirmation

    def _validate_local_bindings(
        self,
        confirmation: GoogleWorkspaceLicenseChangeConfirmation,
        organization: Organization,
        connector: ConnectorConfig,
        session_binding: str,
        token_digest: str,
    ) -> None:
        grant_ok = True
        if confirmation.operation in DROPPING_OPERATIONS:
            grant = (
                self.db.get(
                    WorkspaceTenantReauthenticationGrant, confirmation.reauthentication_grant_id
                )
                if confirmation.reauthentication_grant_id
                else None
            )
            intent = LicenseChangeIntent(
                confirmation.operation,  # type: ignore[arg-type]
                confirmation.product_id,
                confirmation.sku_id,
                confirmation.new_sku_id,
            )
            grant_ok = (
                grant is not None
                and grant.consumed_at is not None
                and grant.actor_user_id == confirmation.actor_user_id
                and grant.purpose == reauthentication_purpose(intent)
                and grant.operation == confirmation.operation
                and grant.target_google_id == confirmation.target_google_id
                and grant.session_binding_digest is not None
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
            self._reject_pending(confirmation.id, "rejected", token_digest)
            raise GoogleWorkspaceError(GoogleWorkspaceErrorCode.LICENSE_CHANGE_STATE_CHANGED)

    # Google reads ---------------------------------------------------------------------------

    def _read_client(self, actor: User, organization_id: UUID, timeout: float) -> Any:
        try:
            return self.client_factory.for_licensing_reads(
                actor=actor,
                organization_id=organization_id,
                scopes=(LICENSING_SCOPE,),
                request_timeout_seconds=timeout,
            )
        except GoogleWorkspaceError as error:
            raise _licensing_error(error) from None

    def _read_product_state(
        self, actor: User, organization_id: UUID, product: LicenseProduct, primary_email: str
    ) -> tuple[str, ...]:
        """Return the catalogued SKUs of one product the user holds; fail closed when partial.

        All catalogued SKUs of the product are read with the LIC-001.1 batch helper (one
        License Manager batch round trip instead of one ``get`` per SKU) and classified
        identically: 404 or a 400 on a later SKU is "not held"; a 400/403 on the first SKU means
        the tenant lacks the product; a 403, rate limit, 5xx or timeout on a later SKU, a budget
        or deadline overrun, or a missing batch item is incomplete evidence. Writes never proceed
        on incomplete evidence: preview and execute refuse with ``license_state_incomplete``.
        """

        client: Any | None = None
        held: list[str] = []
        outcomes: dict[tuple[int, int], LicenseGetOutcome] = {}
        keys = [(0, index) for index in range(len(product.skus))]
        budget = LicenseLookupBudget(
            deadline=self.monotonic() + STATE_READ_MAX_SECONDS, remaining_requests=len(keys)
        )
        try:
            client = self._read_client(actor, organization_id, STATE_READ_TIMEOUT_SECONDS)
            run_license_get_batches(
                client, (product,), keys, primary_email, budget, outcomes, monotonic=self.monotonic
            )
        except GoogleWorkspaceError as error:
            raise _licensing_error(error) from None
        except Exception as error:
            raise _licensing_error(map_google_api_error(error)) from None
        finally:
            _close(client, organization_id)
        if outcomes.get((0, 0), UNCHECKED_OUTCOME).state == "unavailable":
            raise GoogleWorkspaceError(GoogleWorkspaceErrorCode.LICENSE_PRODUCT_NOT_AVAILABLE)
        for key, sku in zip(keys, product.skus, strict=True):
            outcome = outcomes.get(key, UNCHECKED_OUTCOME)
            if outcome.state in {"unchecked", "unavailable"}:
                # Never read missing evidence as "not held".
                raise GoogleWorkspaceError(GoogleWorkspaceErrorCode.LICENSE_STATE_INCOMPLETE)
            if outcome.state == "assigned":
                GoogleWorkspaceLicensing._verify_assignment(
                    outcome.response, product, sku, primary_email
                )
                held.append(sku.sku_id)
        return tuple(sorted(held))

    def _holds(
        self,
        client: Any,
        product: LicenseProduct,
        sku_id: str,
        primary_email: str,
        *,
        first_sku: bool,
    ) -> bool:
        """Whether the user holds one SKU; same classification as the read family.

        404 means not held. A 400 or 403 on the product's first catalogued SKU means the tenant
        lacks the product. On a later SKU a 400 means that SKU is not assignable in this tenant
        (not held), while a 403 may be a permission problem and fails closed as incomplete; it
        is never treated as "not held".
        """

        try:
            response = (
                client.licenseAssignments()
                .get(
                    productId=product.product_id,
                    skuId=sku_id,
                    userId=primary_email,
                    fields=GET_FIELDS,
                )
                .execute(num_retries=0)
            )
        except HttpError as error:
            status_code = getattr(error.resp, "status", None)
            if status_code == 404:
                return False
            if status_code == 400:
                if not first_sku:
                    return False
                raise GoogleWorkspaceError(
                    GoogleWorkspaceErrorCode.LICENSE_PRODUCT_NOT_AVAILABLE
                ) from None
            mapped = map_google_api_error(error)
            if mapped.code == GoogleWorkspaceErrorCode.GOOGLE_FORBIDDEN:
                raise GoogleWorkspaceError(
                    GoogleWorkspaceErrorCode.LICENSE_PRODUCT_NOT_AVAILABLE
                    if first_sku
                    else GoogleWorkspaceErrorCode.LICENSE_STATE_INCOMPLETE
                ) from None
            raise _licensing_error(mapped) from None
        except GoogleWorkspaceError:
            raise
        except Exception as error:
            raise _licensing_error(map_google_api_error(error)) from None
        if (
            not isinstance(response, dict)
            or response.get("productId") != product.product_id
            or response.get("skuId") != sku_id
            or not isinstance(response.get("userId"), str)
            or response["userId"].strip().casefold() != primary_email.casefold()
        ):
            raise GoogleWorkspaceError(GoogleWorkspaceErrorCode.GOOGLE_API_ERROR)
        return True

    # Google write ---------------------------------------------------------------------------

    def _write(
        self,
        actor: User,
        organization_id: UUID,
        intent: LicenseChangeIntent,
        primary_email: str,
    ) -> None:
        client: Any | None = None
        try:
            try:
                client = self.client_factory.for_licensing_writes(
                    actor=actor, organization_id=organization_id, scopes=(LICENSING_SCOPE,)
                )
            except GoogleWorkspaceError as error:
                raise _licensing_error(error) from None
            assignments = client.licenseAssignments()
            if intent.operation == "license_assign":
                request = assignments.insert(
                    productId=intent.product_id,
                    skuId=intent.sku_id,
                    body={"userId": primary_email},
                )
            elif intent.operation == "license_reassign":
                request = assignments.patch(
                    productId=intent.product_id,
                    skuId=intent.sku_id,
                    userId=primary_email,
                    body={"skuId": intent.new_sku_id},
                )
            else:
                request = assignments.delete(
                    productId=intent.product_id, skuId=intent.sku_id, userId=primary_email
                )
            response = request.execute(num_retries=0)
        except HttpError as error:
            raise _write_error(error, intent.operation) from None
        except GoogleWorkspaceError:
            raise
        except Exception as error:
            raise _licensing_error(map_google_api_error(error)) from None
        finally:
            _close(client, organization_id)
        if intent.operation != "license_remove":
            expected_sku = intent.new_sku_id or intent.sku_id
            if (
                not isinstance(response, dict)
                or response.get("productId") != intent.product_id
                or response.get("skuId") != expected_sku
            ):
                raise _UnverifiedWriteResponse()

    # Presentation ---------------------------------------------------------------------------

    @staticmethod
    def _effect(intent: LicenseChangeIntent) -> str:
        if intent.operation == "license_assign":
            return (
                "Assign this license to the user with one licenseAssignments.insert request. "
                "WGASuite does not retry."
            )
        if intent.operation == "license_reassign":
            return (
                "Replace the user's current SKU with the selected SKU of the same product with "
                "one licenseAssignments.patch request. WGASuite does not retry."
            )
        return (
            "Remove this license from the user with one licenseAssignments.delete request. "
            "WGASuite does not retry and does not reassign the license automatically."
        )

    @staticmethod
    def _warnings(operation: str) -> tuple[str, ...]:
        if operation == "license_assign":
            return ASSIGN_IMPACT_WARNINGS
        if operation == "license_reassign":
            return REASSIGN_IMPACT_WARNINGS
        return REMOVE_IMPACT_WARNINGS

    @staticmethod
    def _success_message(operation: str) -> str:
        if operation == "license_assign":
            return "Google accepted the license assignment. Service access can take a few minutes."
        if operation == "license_reassign":
            return (
                "Google accepted the license change. Services that are not in the new SKU are no "
                "longer available to the user."
            )
        return (
            "Google accepted the license removal. The user no longer has the services of this "
            "SKU; data retention follows Google's policy."
        )

    # Fingerprints and status ----------------------------------------------------------------

    @staticmethod
    def _state_fingerprint(
        target: GoogleWorkspaceUserLookupResult, product: LicenseProduct, held: tuple[str, ...]
    ) -> str:
        return canonical_digest(
            {
                "id": target.id,
                "customer_id": target.customer_id,
                "primary_email": target.primary_email.casefold(),
                "archived": target.archived,
                "guest": target.is_guest_user,
                "super_admin": target.is_super_admin,
                "delegated_admin": target.is_delegated_admin,
                "product_id": product.product_id,
                "held_sku_ids": sorted(held),
            }
        )

    @staticmethod
    def _intent_digest(intent: LicenseChangeIntent, impact_acknowledged: bool) -> str:
        return canonical_digest(
            {
                "operation": intent.operation,
                "product_id": intent.product_id,
                "sku_id": intent.sku_id,
                "new_sku_id": intent.new_sku_id,
                "impact_acknowledged": impact_acknowledged,
            }
        )

    def _reject_pending(
        self,
        confirmation_id: UUID,
        status: Literal["rejected", "expired"],
        token_digest: str,
    ) -> None:
        # Compare-and-set from this attempt's pending: a duplicate execute whose checks fail
        # must never overwrite a confirmation another request already consumed or re-issued.
        reject_pending_confirmation(
            self.db,
            GoogleWorkspaceLicenseChangeConfirmation,
            confirmation_id,
            status,
            token_digest=token_digest,
        )

    def _finish_execution(
        self,
        confirmation_id: UUID,
        status: Literal["unknown", "failed", "succeeded"],
        token_digest: str,
    ) -> None:
        # Only the consuming request moves its own executing row; a stale-lease resolution
        # that already concluded the row, or a later attempt, is not overwritten.
        finish_confirmation_execution(
            self.db,
            GoogleWorkspaceLicenseChangeConfirmation,
            confirmation_id,
            status,
            token_digest=token_digest,
        )


def _licensing_error(error: GoogleWorkspaceError) -> GoogleWorkspaceError:
    """Translate scope/enablement failures into the licensing-specific codes."""

    if error.code in {
        GoogleWorkspaceErrorCode.DELEGATION_REJECTED,
        GoogleWorkspaceErrorCode.MISSING_SCOPE_OR_PERMISSION,
        GoogleWorkspaceErrorCode.GOOGLE_UNAUTHORIZED,
    }:
        return GoogleWorkspaceError(
            GoogleWorkspaceErrorCode.LICENSING_SCOPE_NOT_GRANTED,
            google_reason=error.google_reason,
        )
    if error.code == GoogleWorkspaceErrorCode.GOOGLE_API_UNAVAILABLE:
        return GoogleWorkspaceError(
            GoogleWorkspaceErrorCode.LICENSING_API_NOT_ENABLED,
            google_reason=error.google_reason,
        )
    return error


SEAT_LIMIT_REASONS = frozenset({"limitExceeded"})


def _write_error(error: HttpError, operation: str) -> GoogleWorkspaceError:
    """Map one write rejection. Only timeouts, network errors and 5xx stay ambiguous."""

    status_code = getattr(error.resp, "status", None)
    reasons = _reasons(error)
    if status_code == 412 or (status_code in {400, 403} and reasons & SEAT_LIMIT_REASONS):
        return GoogleWorkspaceError(GoogleWorkspaceErrorCode.LICENSE_SEATS_UNAVAILABLE)
    if status_code == 409:
        return GoogleWorkspaceError(GoogleWorkspaceErrorCode.LICENSE_ALREADY_ASSIGNED)
    if status_code == 404:
        return GoogleWorkspaceError(
            GoogleWorkspaceErrorCode.LICENSE_PRODUCT_NOT_AVAILABLE
            if operation == "license_assign"
            else GoogleWorkspaceErrorCode.LICENSE_ASSIGNMENT_NOT_FOUND
        )
    if status_code == 400:
        return GoogleWorkspaceError(GoogleWorkspaceErrorCode.LICENSE_CHANGE_REJECTED)
    return _licensing_error(map_google_api_error(error))


def _reasons(error: HttpError) -> set[str]:
    try:
        content = json.loads(error.content.decode("utf-8"))
        items = content.get("error", {}).get("errors", [])
        return {
            item["reason"]
            for item in items
            if isinstance(item, dict) and isinstance(item.get("reason"), str)
        }
    except (AttributeError, ValueError, UnicodeError):
        return set()


def _close(client: Any | None, organization_id: UUID) -> None:
    if client is None:
        return
    close = getattr(client, "close", None)
    if callable(close):
        try:
            close()
        except Exception:
            logger.warning(
                "Closing License Manager client failed organization_id=%s", organization_id
            )
