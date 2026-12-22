"""DIR-001.5 guarded single-item user-security writes.

Two operations, each on exactly one item of one verified Directory user (immutable user ID):

* ``oauth_app_revoke``: ``tokens.delete(userKey, clientId)`` removes the OAuth grant one
  connected app holds for this user;
* ``app_password_delete``: ``asps.delete(userKey, codeId)`` deletes one app-specific password.

Contract (``docs/MUTATION_SAFETY.md``, ``docs/DIR-0015_RECOVERY.md``):

* WGASuite customer-administrator access (as for the sibling password and status writes) is
  checked locally before any Google client. Google-side, the delegated subject must hold a
  CUSTOMER-scoped super-admin role (fail closed on missing role evidence);
* protected targets: the connector's delegated subject, the acting WGASuite user's own account,
  the service account, guest, archived and deleted users are always refused. A target that holds
  any administrator role (super admin, delegated admin, or any role assignment) is refused unless
  the acting WGASuite user holds the highest WGASuite role (platform administrator);
* the preview needs a purpose-scoped reauthentication grant bound to session, connector revision,
  user ID and operation, and returns a random five-minute confirmation whose SHA-256 digest is
  bound to actor, customer, organization, connector ID + revision, bearer session, grant, user
  identity, item and a state fingerprint (user identity and admin flags; for a token: client ID
  and a digest of its scopes; for an app password: code ID, name and creation time);
* execution requires the typed acknowledgement ``REVOKE APP <clientId>`` or
  ``DELETE APP PASSWORD <codeId>``, re-checks the local bindings before any Google client, takes
  the advisory lock on ``user:<id>``, re-reads the item immediately before the write, atomically
  consumes the confirmation and sends exactly one delete with ``num_retries=0`` through the
  separate ``for_user_security_writes`` factory. Timeouts, network errors and 5xx are
  ``unknown`` and only observed read-only (item absent ⇒ observed applied, present ⇒ not
  applied); nothing is ever retried.

Revoking a token is not an app block: the user can authorize the app again, and apps that use
domain-wide delegation do not depend on the user's grant. Blocking an app is an Admin console
app-access-control setting and is out of scope here.

No token value, app password value or backup code is ever read, stored, returned or audited:
Google's list responses carry only identifiers and metadata, and the field masks ask for nothing
else.
"""

from __future__ import annotations

import hashlib
import logging
import re
import secrets
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Literal
from uuid import UUID

from googleapiclient.errors import HttpError
from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.api.deps import is_platform_admin
from app.connectors.google_workspace_client import GoogleWorkspaceClientFactory
from app.connectors.google_workspace_credentials import DIRECTORY_USER_SECURITY_SCOPE
from app.connectors.google_workspace_errors import (
    GoogleWorkspaceError,
    GoogleWorkspaceErrorCode,
    map_google_api_error,
)
from app.core.config import Settings, get_settings
from app.models import (
    ConnectorConfig,
    GoogleWorkspaceUserSecurityConfirmation,
    Organization,
    User,
    WorkspaceTenantReauthenticationGrant,
)
from app.services.google_workspace_admin_roles import GoogleWorkspaceAdminRoles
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
from app.services.google_workspace_privilege_preflight import require_customer_super_admin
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
from app.services.google_workspace_user_security import ASP_FIELDS, TOKEN_FIELDS
from app.services.passwords import verify_password

logger = logging.getLogger(__name__)

SecurityOperation = Literal["oauth_app_revoke", "app_password_delete"]
OPERATIONS: frozenset[str] = frozenset({"oauth_app_revoke", "app_password_delete"})
REAUTH_PURPOSE = "google_workspace_user_security_write"
TYPED_PREFIXES: dict[str, str] = {
    "oauth_app_revoke": "REVOKE APP",
    "app_password_delete": "DELETE APP PASSWORD",
}
TYPED_ACKNOWLEDGEMENT = "ACKNOWLEDGE UNKNOWN"
# Final rows a new preview moves to a history claim instead of overwriting (as DIR-002.2).
HISTORY_STATUSES = frozenset({"succeeded", "reconciled"})
# The only Google methods this module may call. Asserted by tests (dynamic and static guards).
ALLOWED_GOOGLE_METHODS = frozenset({"tokens.list", "asps.list", "tokens.delete", "asps.delete"})
# OAuth client IDs are printable ASCII without whitespace (``123-abc.apps.googleusercontent.com``
# or a bare numeric/project ID). Anything else is refused before Google is called.
CLIENT_ID_PATTERN = re.compile(r"[\x21-\x7e]{1,500}")
MAX_CODE_ID = 2**63 - 1
MAX_LABEL_LENGTH = 500

TOKEN_WARNINGS = (
    "Revoking removes the OAuth grant this app holds for this user only. The app loses the "
    "access it obtained through that grant; the user stays signed in to Google.",
    "Revoking does not block the app. The user can authorize it again, and apps that use "
    "domain-wide delegation or a domain-wide install do not depend on this grant. Blocking an "
    "app is an app access control setting in the Google Admin console (Security > API "
    "controls), which WGASuite does not change.",
    "WGASuite sends exactly one tokens.delete request and never retries it.",
)
ASP_WARNINGS = (
    "Deleting this app password cannot be undone. The app or device that uses it can no longer "
    "sign in with it; the user has to create a new app password if it is still needed.",
    "WGASuite sends exactly one asps.delete request and never retries it.",
)


@dataclass(frozen=True)
class SecurityItem:
    """One observed item. Identifiers and metadata only; never secret material."""

    operation: SecurityOperation
    key: str
    label: str | None
    scopes: tuple[str, ...]
    scopes_digest: str | None
    name: str | None
    creation_time: str | None

    def fingerprint_fields(self) -> dict[str, Any]:
        if self.operation == "oauth_app_revoke":
            return {"client_id": self.key, "scopes_digest": self.scopes_digest}
        return {"code_id": self.key, "name": self.name, "creation_time": self.creation_time}


@dataclass(frozen=True)
class SecurityWriteReauthenticationResult:
    reauthentication_token: str
    expires_at: datetime


@dataclass(frozen=True)
class SecurityWritePreview:
    operation: SecurityOperation
    user_id: str
    primary_email: str
    item_key: str
    item_label: str | None
    scopes: tuple[str, ...]
    creation_time: str | None
    typed_confirmation: str
    confirmation_token: str
    expires_at: datetime
    effect: str
    impact_warnings: tuple[str, ...]


@dataclass(frozen=True)
class SecurityWriteResult:
    operation: SecurityOperation
    user_id: str
    item_key: str
    outcome: Literal["revoked", "deleted"]
    message: str


@dataclass(frozen=True)
class SecurityWriteReconciliationResult:
    operation: SecurityOperation
    status: Literal["observed_absent_unattributed", "observed_present", "unknown"]
    user_id: str
    item_key: str
    attempts: int
    correlation_id: str
    previous_status: Literal["unknown", "executing"]
    resolved_by_original_actor: bool
    message: str


class SecurityWriteAmbiguousError(GoogleWorkspaceError):
    def __init__(
        self,
        code: GoogleWorkspaceErrorCode,
        correlation_id: UUID,
        *,
        google_reason: str | None = None,
    ) -> None:
        self.correlation_id = str(correlation_id)
        super().__init__(code, google_reason=google_reason)


class _InvalidListResponse(Exception):
    """A malformed list response; never carries response content."""


def history_item_claim(item_key: str, confirmation_id: UUID) -> str:
    return f"{item_key}#{confirmation_id}"


def typed_confirmation_for(operation: str, item_key: str) -> str:
    return f"{TYPED_PREFIXES[operation]} {item_key}"


def normalize_item_key(operation: str, item_key: Any) -> str:
    """Validate the item identifier for one operation; raise ``INPUT_INVALID`` otherwise."""

    if operation not in OPERATIONS:
        raise GoogleWorkspaceError(GoogleWorkspaceErrorCode.USER_SECURITY_WRITE_INPUT_INVALID)
    if operation == "oauth_app_revoke":
        value = item_key.strip() if isinstance(item_key, str) else ""
        if not CLIENT_ID_PATTERN.fullmatch(value):
            raise GoogleWorkspaceError(GoogleWorkspaceErrorCode.USER_SECURITY_WRITE_INPUT_INVALID)
        return value
    if isinstance(item_key, bool):
        raise GoogleWorkspaceError(GoogleWorkspaceErrorCode.USER_SECURITY_WRITE_INPUT_INVALID)
    if isinstance(item_key, int):
        code_id = item_key
    elif isinstance(item_key, str) and item_key.strip().isdigit() and len(item_key.strip()) <= 19:
        code_id = int(item_key.strip())
    else:
        raise GoogleWorkspaceError(GoogleWorkspaceErrorCode.USER_SECURITY_WRITE_INPUT_INVALID)
    if not 0 < code_id <= MAX_CODE_ID:
        raise GoogleWorkspaceError(GoogleWorkspaceErrorCode.USER_SECURITY_WRITE_INPUT_INVALID)
    return str(code_id)


class GoogleWorkspaceUserSecurityWriteService:
    """Guard one ``tokens.delete`` or ``asps.delete`` for one item of one verified user."""

    def __init__(
        self,
        db: Session,
        client_factory: GoogleWorkspaceClientFactory,
        user_lookup: GoogleWorkspaceUserLookup,
        settings: Settings,
        *,
        admin_roles: GoogleWorkspaceAdminRoles | None,
        reconciliation_window: Callable[[], BoundedReconciliationWindow] | None = None,
    ) -> None:
        self.db = db
        self.client_factory = client_factory
        self.user_lookup = user_lookup
        self.settings = settings
        # Without role evidence the privilege preflight and the target role check fail closed.
        self.admin_roles = admin_roles
        self.reconciliation_window = reconciliation_window or BoundedReconciliationWindow

    @classmethod
    def from_settings(cls, db: Session) -> GoogleWorkspaceUserSecurityWriteService:
        factory = GoogleWorkspaceClientFactory.from_settings(db)
        lookup = GoogleWorkspaceUserLookup(factory)
        return cls(
            db,
            factory,
            lookup,
            get_settings(),
            admin_roles=GoogleWorkspaceAdminRoles(db, factory, lookup),
        )

    # Public workflow ------------------------------------------------------------------------

    def reauthenticate(
        self,
        *,
        actor: User,
        organization_id: UUID,
        user_id: str,
        operation: str,
        password: str,
        session_binding: str,
    ) -> SecurityWriteReauthenticationResult:
        if operation not in OPERATIONS:
            raise GoogleWorkspaceError(GoogleWorkspaceErrorCode.USER_SECURITY_WRITE_INPUT_INVALID)
        authorize_locally(self.db, self.settings, actor, organization_id)
        if not verify_password(password, actor.hashed_password):
            raise GoogleWorkspaceError(
                GoogleWorkspaceErrorCode.USER_SECURITY_WRITE_REAUTHENTICATION_FAILED
            )
        organization, connector, _, target = self._resolve(actor, organization_id, user_id)
        token, expires_at = issue_reauthentication_grant(
            self.db,
            self.settings,
            actor=actor,
            purpose=REAUTH_PURPOSE,
            operation=operation,
            organization=organization,
            connector=connector,
            target_google_id=target.id,
            session_binding=session_binding,
        )
        return SecurityWriteReauthenticationResult(token, expires_at)

    def preview(
        self,
        *,
        actor: User,
        organization_id: UUID,
        user_id: str,
        operation: str,
        item_key: Any,
        reauthentication_token: str | None,
        session_binding: str,
    ) -> SecurityWritePreview:
        key = normalize_item_key(operation, item_key)
        if not reauthentication_token:
            raise GoogleWorkspaceError(
                GoogleWorkspaceErrorCode.USER_SECURITY_WRITE_REAUTHENTICATION_REQUIRED
            )
        organization, connector, customer_id, target = self._resolve(
            actor, organization_id, user_id
        )
        # Item first: a refused preview must not burn the reauthentication grant.
        item = self._require_item(actor, organization_id, target.id, operation, key)
        acquire_mutation_claim_lock(self.db, organization_id, f"user:{target.id}")
        model = GoogleWorkspaceUserSecurityConfirmation
        existing = self.db.scalar(
            select(model).where(
                model.organization_id == organization_id,
                model.target_google_id == target.id,
                model.operation == operation,
                model.item_claim == key,
            )
        )
        if existing is not None and existing.status in {"executing", "unknown"}:
            raise GoogleWorkspaceError(GoogleWorkspaceErrorCode.USER_SECURITY_WRITE_UNRESOLVED)
        # The state this preview read; a history move is conditional on it, like the re-issue.
        read_state = (
            (existing.id, existing.status, existing.token_digest) if existing is not None else None
        )
        if (
            existing is not None
            and existing.status == "pending"
            and existing.actor_user_id != actor.id
            and not confirmation_is_expired(existing.expires_at)
        ):
            # Another admin's unexpired preview owns this item; never silently replace it.
            raise GoogleWorkspaceError(GoogleWorkspaceErrorCode.USER_SECURITY_WRITE_IN_PROGRESS)
        if conflicting_user_mutation_exists(
            self.db,
            organization_id=organization_id,
            target_google_id=target.id,
            include_user_security=False,
        ):
            raise GoogleWorkspaceError(GoogleWorkspaceErrorCode.USER_SECURITY_WRITE_IN_PROGRESS)
        grant = consume_reauthentication_grant(
            self.db,
            actor=actor,
            purpose=REAUTH_PURPOSE,
            operation=operation,
            organization=organization,
            connector=connector,
            target_google_id=target.id,
            token=reauthentication_token,
            session_binding=session_binding,
            error_code=GoogleWorkspaceErrorCode.USER_SECURITY_WRITE_REAUTHENTICATION_REQUIRED,
        )
        confirmation_grant = issue_confirmation()
        values: dict[str, Any] = {
            "customer_id": organization.customer_id,
            "connector_config_id": connector.id,
            "connector_config_revision": connector.connection_config_revision,
            "actor_user_id": actor.id,
            "session_binding_digest": session_binding,
            "reauthentication_grant_id": grant.id,
            "google_customer_id": customer_id,
            "expected_primary_email": target.primary_email,
            "item_label": item.label,
            "state_fingerprint": self._state_fingerprint(customer_id, target, item),
            "token_digest": confirmation_grant.token_digest,
            "status": "pending",
            "expires_at": confirmation_grant.expires_at,
            "consumed_at": None,
        }
        try:
            if read_state is not None and read_state[1] in HISTORY_STATUSES:
                # Keep the completed write as history (same pattern as DIR-002.2): move it off
                # the live claim and start a fresh row for the new preview.
                # Conditional on the status and digest this preview read, like the re-issue.
                moved = self.db.execute(
                    update(model)
                    .where(
                        model.id == read_state[0],
                        model.status == read_state[1],
                        model.token_digest == read_state[2],
                        model.item_claim == key,
                    )
                    .values(item_claim=history_item_claim(key, read_state[0]))
                    .returning(model.id)
                    .execution_options(synchronize_session=False)
                ).scalar_one_or_none()
                if moved is None:
                    raise ConfirmationReissueConflict
                existing = None
            if existing is None:
                existing = model(
                    organization_id=organization_id,
                    target_google_id=target.id,
                    operation=operation,
                    item_key=key,
                    item_claim=key,
                    **values,
                )
                self.db.add(existing)
            else:
                reissue_confirmation(self.db, model, existing, values)
            self.db.commit()
        except (IntegrityError, ConfirmationReissueConflict):
            self.db.rollback()
            raise GoogleWorkspaceError(
                GoogleWorkspaceErrorCode.USER_SECURITY_WRITE_CONFIRMATION_USED
            ) from None
        if operation == "oauth_app_revoke":
            label = item.label or key
            effect = (
                f"Revoke the OAuth grant of the connected app {label} for "
                f"{target.primary_email} with one tokens.delete request. The grant is read "
                "again immediately before the request."
            )
            warnings = TOKEN_WARNINGS
        else:
            label = item.label or f"code ID {key}"
            effect = (
                f"Delete the app password {label} of {target.primary_email} with one "
                "asps.delete request. The app password is read again immediately before the "
                "request."
            )
            warnings = ASP_WARNINGS
        return SecurityWritePreview(
            operation=operation,  # type: ignore[arg-type]
            user_id=target.id,
            primary_email=target.primary_email,
            item_key=key,
            item_label=item.label,
            scopes=item.scopes,
            creation_time=item.creation_time,
            typed_confirmation=typed_confirmation_for(operation, key),
            confirmation_token=confirmation_grant.token,
            expires_at=confirmation_grant.expires_at,
            effect=effect,
            impact_warnings=warnings,
        )

    def execute(
        self,
        *,
        actor: User,
        organization_id: UUID,
        confirmation_token: str,
        typed_confirmation: str,
        session_binding: str,
    ) -> SecurityWriteResult:
        organization = authorize_locally(self.db, self.settings, actor, organization_id)
        attempt_digest = confirmation_token_digest(confirmation_token)
        confirmation = self._pending_confirmation(actor, organization_id, confirmation_token)
        # Local bindings (tenant, connector id/revision, session, reauthentication grant) are
        # re-validated from the database before any Google client is constructed.
        connector = tenant_connector(self.db, organization_id)
        self._validate_local_bindings(
            confirmation, organization, connector, session_binding, confirmation_token
        )
        if not isinstance(typed_confirmation, str) or typed_confirmation.strip() != (
            typed_confirmation_for(confirmation.operation, confirmation.item_key)
        ):
            raise GoogleWorkspaceError(
                GoogleWorkspaceErrorCode.USER_SECURITY_WRITE_TYPED_CONFIRMATION_INVALID
            )
        try:
            _, _, customer_id, target = self._resolve(
                actor, organization_id, confirmation.target_google_id
            )
        except GoogleWorkspaceError:
            self._reject_pending(confirmation.id, confirmation_token)
            raise
        if (
            customer_id != confirmation.google_customer_id
            or target.id != confirmation.target_google_id
            or target.primary_email.casefold() != confirmation.expected_primary_email.casefold()
        ):
            self._reject_pending(confirmation.id, confirmation_token)
            raise GoogleWorkspaceError(GoogleWorkspaceErrorCode.USER_SECURITY_WRITE_STATE_CHANGED)
        operation: SecurityOperation = confirmation.operation  # type: ignore[assignment]
        # Serialize on the user, then re-read the item immediately before the single write.
        acquire_mutation_claim_lock(self.db, organization_id, f"user:{target.id}")
        if conflicting_user_mutation_exists(
            self.db,
            organization_id=organization_id,
            target_google_id=target.id,
            include_user_security=False,
        ):
            # Another user write family holds this user; leave the preview pending for a retry.
            raise GoogleWorkspaceError(GoogleWorkspaceErrorCode.USER_SECURITY_WRITE_IN_PROGRESS)
        try:
            item = self._require_item(
                actor, organization_id, target.id, operation, confirmation.item_key
            )
        except GoogleWorkspaceError:
            self._reject_pending(confirmation.id, confirmation_token)
            raise
        if not secrets.compare_digest(
            self._state_fingerprint(customer_id, target, item), confirmation.state_fingerprint
        ):
            self._reject_pending(confirmation.id, confirmation_token)
            raise GoogleWorkspaceError(GoogleWorkspaceErrorCode.USER_SECURITY_WRITE_STATE_CHANGED)
        # Repeat the local binding check under the claim lock, in the consuming transaction.
        self.db.refresh(connector)
        self._validate_local_bindings(
            confirmation, organization, connector, session_binding, confirmation_token
        )
        if not consume_confirmation(
            self.db,
            GoogleWorkspaceUserSecurityConfirmation,
            confirmation_id=confirmation.id,
            token_digest=attempt_digest,
        ):
            raise GoogleWorkspaceError(
                GoogleWorkspaceErrorCode.USER_SECURITY_WRITE_CONFIRMATION_USED
            )
        try:
            self._write_delete(actor, organization_id, target.id, operation, confirmation.item_key)
        except GoogleWorkspaceError as error:
            if is_ambiguous_mutation_error(error):
                self._finish_execution(confirmation.id, "unknown", attempt_digest)
                raise SecurityWriteAmbiguousError(
                    error.code, confirmation.id, google_reason=error.google_reason
                ) from None
            self._finish_execution(confirmation.id, "failed", attempt_digest)
            raise
        self._finish_execution(confirmation.id, "succeeded", attempt_digest)
        if operation == "oauth_app_revoke":
            return SecurityWriteResult(
                operation=operation,
                user_id=target.id,
                item_key=confirmation.item_key,
                outcome="revoked",
                message=(
                    "Google accepted the revocation of this connected app's OAuth grant. The "
                    "app is not blocked: the user can authorize it again."
                ),
            )
        return SecurityWriteResult(
            operation=operation,
            user_id=target.id,
            item_key=confirmation.item_key,
            outcome="deleted",
            message="Google accepted the delete of this app password.",
        )

    def reconcile(
        self, *, actor: User, organization_id: UUID, confirmation_token: str
    ) -> SecurityWriteReconciliationResult:
        """Original actor: bounded read-only observation of an unresolved write by its token."""

        authorize_locally(self.db, self.settings, actor, organization_id)
        model = GoogleWorkspaceUserSecurityConfirmation
        attempt_digest = confirmation_token_digest(confirmation_token)
        confirmation = self.db.scalar(
            select(model).where(
                model.token_digest == attempt_digest,
                model.organization_id == organization_id,
                model.actor_user_id == actor.id,
            )
        )
        if confirmation is None or not confirmation_is_unresolved(
            confirmation.status, confirmation.consumed_at
        ):
            raise GoogleWorkspaceError(
                GoogleWorkspaceErrorCode.USER_SECURITY_WRITE_RECONCILIATION_NOT_AVAILABLE
            )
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
        return self._conclude(confirmation, actor, absent, attempts, previous, attempt_digest)

    def resolve_unknown(
        self,
        *,
        actor: User,
        organization_id: UUID,
        correlation_id: UUID,
        typed_acknowledgement: str,
    ) -> SecurityWriteReconciliationResult:
        """Any customer administrator: close a stale unresolved write after one fresh read.

        Needs no token, so a lost token or an absent actor cannot block the item forever. It
        never writes to Google and never claims causation.
        """

        authorize_locally(self.db, self.settings, actor, organization_id)
        if typed_acknowledgement != TYPED_ACKNOWLEDGEMENT:
            raise GoogleWorkspaceError(
                GoogleWorkspaceErrorCode.USER_SECURITY_WRITE_RECONCILIATION_NOT_AVAILABLE
            )
        model = GoogleWorkspaceUserSecurityConfirmation
        confirmation = self.db.scalar(
            select(model).where(
                model.id == correlation_id,
                model.organization_id == organization_id,
            )
        )
        if confirmation is None or not confirmation_is_unresolved(
            confirmation.status, confirmation.consumed_at
        ):
            raise GoogleWorkspaceError(
                GoogleWorkspaceErrorCode.USER_SECURITY_WRITE_RECONCILIATION_NOT_AVAILABLE
            )
        # Bind the conclusion to the attempt read here, before any commit can reload the row.
        attempt_digest = confirmation.token_digest
        self._require_same_connector(confirmation, organization_id)
        self._require_verified_observer(actor, organization_id, confirmation)
        previous = "unknown" if confirmation.status == "unknown" else "executing"
        absent = self.observe_absent(actor, organization_id, confirmation)
        return self._conclude(confirmation, actor, absent, 1, previous, attempt_digest)

    # Observation ----------------------------------------------------------------------------

    def observe_absent(
        self,
        actor: User,
        organization_id: UUID,
        confirmation: GoogleWorkspaceUserSecurityConfirmation,
        *,
        timeout: float | None = None,
    ) -> bool:
        """Whether the item is gone. One read-only list call; anything else raises."""

        items = self._list_items(
            actor,
            organization_id,
            confirmation.target_google_id,
            confirmation.operation,  # type: ignore[arg-type]
            timeout=timeout,
        )
        return confirmation.item_key not in items

    def _conclude(
        self,
        confirmation: GoogleWorkspaceUserSecurityConfirmation,
        actor: User,
        absent: bool | None,
        attempts: int,
        previous: str,
        attempt_digest: str,
    ) -> SecurityWriteReconciliationResult:
        base: dict[str, Any] = {
            "operation": confirmation.operation,
            "user_id": confirmation.target_google_id,
            "item_key": confirmation.item_key,
            "attempts": attempts,
            "correlation_id": str(confirmation.id),
            "previous_status": previous,
            "resolved_by_original_actor": confirmation.actor_user_id == actor.id,
        }
        noun = "connected app grant" if confirmation.operation == "oauth_app_revoke" else (
            "app password"
        )
        if absent is None:
            return SecurityWriteReconciliationResult(
                status="unknown",
                message=(
                    "No observation was possible. The outcome remains unknown; WGASuite does not "
                    "retry the request."
                ),
                **base,
            )
        # Conclusive, never a retry: absent closes the row as reconciled; present closes it as
        # failed so the item is no longer blocked.
        if not self._finalize(
            confirmation.id, "reconciled" if absent else "failed", attempt_digest
        ):
            raise GoogleWorkspaceError(
                GoogleWorkspaceErrorCode.USER_SECURITY_WRITE_RECONCILIATION_NOT_AVAILABLE
            )
        if absent:
            return SecurityWriteReconciliationResult(
                status="observed_absent_unattributed",
                message=(
                    f"Google no longer returns this {noun} for the user, but the uncertain "
                    "request cannot be conclusively attributed to WGASuite."
                ),
                **base,
            )
        present_note = (
            " The app may also have been authorized again in the meantime."
            if confirmation.operation == "oauth_app_revoke"
            else ""
        )
        return SecurityWriteReconciliationResult(
            status="observed_present",
            message=(
                f"Google still returns this {noun} for the user, so the uncertain request is "
                f"recorded as not applied.{present_note} Nothing was retried; review the panel "
                "before a new request."
            ),
            **base,
        )

    def _finalize(
        self,
        confirmation_id: UUID,
        final_status: Literal["reconciled", "failed"],
        token_digest: str,
    ) -> bool:
        # This attempt's unknown row, or its executing row past the lease; never a later
        # attempt that re-issued the row, never a live request.
        return conclude_unresolved_confirmation(
            self.db,
            GoogleWorkspaceUserSecurityConfirmation,
            confirmation_id,
            final_status,
            token_digest=token_digest,
        )

    def _require_same_connector(
        self, confirmation: GoogleWorkspaceUserSecurityConfirmation, organization_id: UUID
    ) -> None:
        # Reconciliation needs the same connector record but not the same revision, so a
        # configuration change cannot strand an unknown outcome.
        connector = tenant_connector(self.db, organization_id)
        if connector.id != confirmation.connector_config_id:
            raise GoogleWorkspaceError(
                GoogleWorkspaceErrorCode.USER_SECURITY_WRITE_RECONCILIATION_NOT_AVAILABLE
            )

    def _require_verified_observer(
        self,
        actor: User,
        organization_id: UUID,
        confirmation: GoogleWorkspaceUserSecurityConfirmation,
    ) -> None:
        """Before an observation may close a row: same Google customer, same user, same bar.

        An "absent" read through a delegated admin of another customer, or for a user that is no
        longer the bound user, proves nothing. On any mismatch the row stays unresolved; errors
        propagate and nothing is concluded.
        """

        connector = tenant_connector(self.db, organization_id)
        assert connector.admin_subject_email is not None
        administrator = self.user_lookup.lookup(
            actor=actor, organization_id=organization_id, email=connector.admin_subject_email
        )
        target = self.user_lookup.lookup_by_id(
            actor=actor, organization_id=organization_id, user_id=confirmation.target_google_id
        )
        if (
            administrator.customer_id != confirmation.google_customer_id
            or target.customer_id != confirmation.google_customer_id
            or target.id != confirmation.target_google_id
        ):
            raise GoogleWorkspaceError(
                GoogleWorkspaceErrorCode.USER_SECURITY_WRITE_RECONCILIATION_NOT_AVAILABLE
            )
        require_customer_super_admin(
            self.admin_roles,
            actor=actor,
            organization_id=organization_id,
            administrator_id=administrator.id,
            error_code=GoogleWorkspaceErrorCode.USER_SECURITY_WRITE_RECONCILIATION_NOT_AVAILABLE,
        )

    # Target resolution and validation -------------------------------------------------------

    def _resolve(
        self, actor: User, organization_id: UUID, user_id: str
    ) -> tuple[Organization, ConnectorConfig, str, GoogleWorkspaceUserLookupResult]:
        organization = authorize_locally(self.db, self.settings, actor, organization_id)
        connector = tenant_connector(self.db, organization_id)
        normalized = user_id.strip() if isinstance(user_id, str) else ""
        if not normalized.isdigit() or len(normalized) > 30:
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
            error_code=GoogleWorkspaceErrorCode.USER_SECURITY_WRITE_PRIVILEGE_REQUIRED,
        )
        target = self.user_lookup.lookup_by_id(
            actor=actor, organization_id=organization_id, user_id=normalized
        )
        if target.id != normalized:
            raise GoogleWorkspaceError(GoogleWorkspaceErrorCode.GOOGLE_USER_LOOKUP_MISMATCH)
        if target.customer_id != administrator.customer_id:
            raise GoogleWorkspaceError(GoogleWorkspaceErrorCode.GOOGLE_TENANT_MISMATCH)
        self._require_eligible(actor, organization_id, connector, administrator, target)
        return organization, connector, administrator.customer_id, target

    def _require_eligible(
        self,
        actor: User,
        organization_id: UUID,
        connector: ConnectorConfig,
        administrator: GoogleWorkspaceUserLookupResult,
        target: GoogleWorkspaceUserLookupResult,
    ) -> None:
        """Shared protected-user policy (as DIR-001.2/GW-006 user writes), plus the admin rule.

        The delegated subject, the actor's own account, the service account, guests, archived and
        deleted users are always protected. Administrators are protected unless the acting
        WGASuite user holds the highest WGASuite role.
        """

        identities = {
            target.primary_email.casefold(),
            *(value.casefold() for value in target.aliases),
            *(value.casefold() for value in target.non_editable_aliases),
        }
        assert connector.admin_subject_email is not None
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
        if is_platform_admin(actor):
            return
        protected = GoogleWorkspaceErrorCode.USER_SECURITY_WRITE_TARGET_PROTECTED
        if target.is_super_admin is not False or target.is_delegated_admin is not False:
            raise GoogleWorkspaceError(protected)
        if self.admin_roles is None:
            raise GoogleWorkspaceError(protected)
        inventory = self.admin_roles.list_user_assignments(
            actor=actor, organization_id=organization_id, user_id=target.id
        )
        if inventory.assignments:
            raise GoogleWorkspaceError(protected)

    def _pending_confirmation(
        self, actor: User, organization_id: UUID, token: str
    ) -> GoogleWorkspaceUserSecurityConfirmation:
        model = GoogleWorkspaceUserSecurityConfirmation
        confirmation = self.db.scalar(
            select(model).where(
                model.token_digest == confirmation_token_digest(token),
                model.organization_id == organization_id,
                model.actor_user_id == actor.id,
            )
        )
        if confirmation is None:
            raise GoogleWorkspaceError(
                GoogleWorkspaceErrorCode.USER_SECURITY_WRITE_CONFIRMATION_INVALID
            )
        if confirmation.status != "pending":
            raise GoogleWorkspaceError(
                GoogleWorkspaceErrorCode.USER_SECURITY_WRITE_CONFIRMATION_USED
            )
        if confirmation_is_expired(confirmation.expires_at):
            self._reject_pending(confirmation.id, token, status="expired")
            raise GoogleWorkspaceError(
                GoogleWorkspaceErrorCode.USER_SECURITY_WRITE_CONFIRMATION_EXPIRED
            )
        return confirmation

    def _validate_local_bindings(
        self,
        confirmation: GoogleWorkspaceUserSecurityConfirmation,
        organization: Organization,
        connector: ConnectorConfig,
        session_binding: str,
        confirmation_token: str,
    ) -> None:
        grant = self.db.get(
            WorkspaceTenantReauthenticationGrant, confirmation.reauthentication_grant_id
        )
        grant_ok = (
            grant is not None
            and grant.consumed_at is not None
            and grant.actor_user_id == confirmation.actor_user_id
            and grant.purpose == REAUTH_PURPOSE
            and grant.operation == confirmation.operation
            and grant.target_google_id == confirmation.target_google_id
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
            self._reject_pending(confirmation.id, confirmation_token)
            raise GoogleWorkspaceError(GoogleWorkspaceErrorCode.USER_SECURITY_WRITE_STATE_CHANGED)

    @staticmethod
    def _state_fingerprint(
        customer_id: str, target: GoogleWorkspaceUserLookupResult, item: SecurityItem
    ) -> str:
        return canonical_digest(
            {
                "customer_id": customer_id,
                "user_id": target.id,
                "primary_email": target.primary_email.casefold(),
                "super_admin": target.is_super_admin,
                "delegated_admin": target.is_delegated_admin,
                "operation": item.operation,
                "item": item.fingerprint_fields(),
            }
        )

    # Google reads -----------------------------------------------------------------------------

    def _require_item(
        self,
        actor: User,
        organization_id: UUID,
        user_id: str,
        operation: SecurityOperation | str,
        key: str,
    ) -> SecurityItem:
        items = self._list_items(actor, organization_id, user_id, operation)  # type: ignore[arg-type]
        item = items.get(key)
        if item is None:
            raise GoogleWorkspaceError(GoogleWorkspaceErrorCode.USER_SECURITY_WRITE_ITEM_NOT_FOUND)
        return item

    def _list_items(
        self,
        actor: User,
        organization_id: UUID,
        user_id: str,
        operation: SecurityOperation,
        *,
        timeout: float | None = None,
    ) -> dict[str, SecurityItem]:
        """One read-only, no-retry list call; returns every item by key (never truncated)."""

        client: Any | None = None
        try:
            client = self.client_factory.for_user_security_reads(
                actor=actor,
                organization_id=organization_id,
                scopes=(DIRECTORY_USER_SECURITY_SCOPE,),
                request_timeout_seconds=timeout,
            )
            if operation == "oauth_app_revoke":
                response = (
                    client.tokens()
                    .list(userKey=user_id, fields=TOKEN_FIELDS)
                    .execute(num_retries=0)
                )
            else:
                response = (
                    client.asps().list(userKey=user_id, fields=ASP_FIELDS).execute(num_retries=0)
                )
            return _parse_items(operation, response)
        except _InvalidListResponse:
            raise GoogleWorkspaceError(GoogleWorkspaceErrorCode.GOOGLE_API_ERROR) from None
        except GoogleWorkspaceError:
            raise
        except Exception as error:
            raise map_google_api_error(error) from None
        finally:
            _close(client, organization_id)

    # Google write ---------------------------------------------------------------------------

    def _write_delete(
        self,
        actor: User,
        organization_id: UUID,
        user_id: str,
        operation: SecurityOperation,
        item_key: str,
    ) -> None:
        client: Any | None = None
        try:
            client = self.client_factory.for_user_security_writes(
                actor=actor,
                organization_id=organization_id,
                scopes=(DIRECTORY_USER_SECURITY_SCOPE,),
            )
            if operation == "oauth_app_revoke":
                request = client.tokens().delete(userKey=user_id, clientId=item_key)
            else:
                request = client.asps().delete(userKey=user_id, codeId=int(item_key))
            request.execute(num_retries=0)
        except HttpError as error:
            raise _delete_error(error) from None
        except GoogleWorkspaceError:
            raise
        except Exception as error:
            raise map_google_api_error(error) from None
        finally:
            _close(client, organization_id)

    # Status helpers -------------------------------------------------------------------------

    def _reject_pending(
        self,
        confirmation_id: UUID,
        confirmation_token: str,
        status: Literal["rejected", "expired"] = "rejected",
    ) -> None:
        # Compare-and-set from pending *for the presented token*: a duplicate execute whose
        # checks fail must never overwrite a confirmation another request already consumed
        # (executing/unknown/...), and a stale execute must never reject a newer preview that
        # reused the same row.
        reject_pending_confirmation(
            self.db,
            GoogleWorkspaceUserSecurityConfirmation,
            confirmation_id,
            status,
            token_digest=confirmation_token_digest(confirmation_token),
        )

    def _finish_execution(
        self,
        confirmation_id: UUID,
        status: Literal["unknown", "failed", "succeeded"],
        token_digest: str,
    ) -> bool:
        # Only this attempt's executing row; a no-op if a resolver already concluded it. The
        # caller still reports what Google answered to its own request.
        return finish_confirmation_execution(
            self.db,
            GoogleWorkspaceUserSecurityConfirmation,
            confirmation_id,
            status,
            token_digest=token_digest,
        )


def _parse_items(operation: SecurityOperation, response: Any) -> dict[str, SecurityItem]:
    if not isinstance(response, dict):
        raise _InvalidListResponse()
    raw_items = response.get("items", [])
    if raw_items is None:
        raw_items = []
    if not isinstance(raw_items, list):
        raise _InvalidListResponse()
    items: dict[str, SecurityItem] = {}
    for raw in raw_items:
        item = _token_item(raw) if operation == "oauth_app_revoke" else _asp_item(raw)
        if item.key in items:
            # Two entries with one identifier cannot be fingerprinted unambiguously.
            raise _InvalidListResponse()
        items[item.key] = item
    return items


def _token_item(raw: Any) -> SecurityItem:
    if not isinstance(raw, dict):
        raise _InvalidListResponse()
    client_id = raw.get("clientId")
    if not isinstance(client_id, str) or not client_id.strip():
        raise _InvalidListResponse()
    scopes = raw.get("scopes", [])
    if scopes is None:
        scopes = []
    if not isinstance(scopes, list) or not all(isinstance(scope, str) for scope in scopes):
        raise _InvalidListResponse()
    digest = hashlib.sha256("\n".join(sorted(set(scopes))).encode("utf-8")).hexdigest()
    return SecurityItem(
        operation="oauth_app_revoke",
        key=client_id.strip(),
        label=_label(raw.get("displayText")),
        scopes=tuple(sorted(set(scopes)))[:200],
        scopes_digest=digest,
        name=None,
        creation_time=None,
    )


def _asp_item(raw: Any) -> SecurityItem:
    if not isinstance(raw, dict):
        raise _InvalidListResponse()
    code_id = raw.get("codeId")
    if isinstance(code_id, bool) or not isinstance(code_id, int):
        raise _InvalidListResponse()
    creation = raw.get("creationTime")
    if creation is not None and (isinstance(creation, bool) or not isinstance(creation, int | str)):
        raise _InvalidListResponse()
    name = _label(raw.get("name"))
    return SecurityItem(
        operation="app_password_delete",
        key=str(code_id),
        label=name,
        scopes=(),
        scopes_digest=None,
        name=name,
        creation_time=None if creation is None else str(creation),
    )


def _label(value: Any) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str):
        raise _InvalidListResponse()
    stripped = value.strip()
    return stripped[:MAX_LABEL_LENGTH] if stripped else None


def _delete_error(error: HttpError) -> GoogleWorkspaceError:
    """Map one delete rejection. Only timeouts, network errors and 5xx stay ambiguous."""

    status_code = getattr(error.resp, "status", None)
    if status_code == 404:
        return GoogleWorkspaceError(GoogleWorkspaceErrorCode.USER_SECURITY_WRITE_ITEM_NOT_FOUND)
    if status_code in {400, 409, 412}:
        mapped = map_google_api_error(error)
        return GoogleWorkspaceError(
            GoogleWorkspaceErrorCode.USER_SECURITY_WRITE_REJECTED,
            google_reason=mapped.google_reason,
        )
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
                "Closing Google user-security write client failed organization_id=%s",
                organization_id,
            )


__all__ = [
    "ALLOWED_GOOGLE_METHODS",
    "TYPED_ACKNOWLEDGEMENT",
    "GoogleWorkspaceUserSecurityWriteService",
    "SecurityWriteAmbiguousError",
    "SecurityWritePreview",
    "SecurityWriteReconciliationResult",
    "SecurityWriteResult",
    "normalize_item_key",
    "typed_confirmation_for",
]
