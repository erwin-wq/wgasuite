"""DIR-002.2 guarded creation of one Google group and name/description update of one group.

Contract (``docs/MUTATION_SAFETY.md``, ``docs/DIR-0022_RECOVERY.md``):

* customer-administrator scope (the same role as the other group writes) and the recovery
  lockdown are checked locally before any Google client; the Google customer is verified through
  the delegated administrator and must match the connector;
* creation accepts one address on a verified domain or verified domain alias of the tenant
  (DIR-004.1 domain inventory). The preview proves with read-only exact lookups that no user,
  user alias, group, group alias or recently deleted user uses the address and that no pending or
  unresolved WGASuite claim (user creation/rename/alias, group alias, other group creation) holds
  it. Creation needs a purpose-scoped password reauthentication grant bound to the exact
  address/name/description and a typed ``CREATE GROUP <address>`` confirmation;
* update changes only ``name`` and/or ``description`` of one group resolved by immutable ID inside
  the verified customer; the preview shows a before/after diff and binds a fingerprint of the
  group's id, address, name, description and ``etag``. It is non-destructive and confirmed by an
  impact acknowledgement (as LIC-001.2 assign). Address changes and deletion are out of scope;
* every confirmation is digest-only, five minutes, single use and bound to actor, customer,
  organization, connector ID + configuration revision, bearer session, target and state;
* execution re-checks the local bindings before any Google client and again under the claim lock,
  atomically consumes the confirmation and sends exactly one ``groups.insert`` or ``groups.patch``
  with ``num_retries=0`` using ``admin.directory.group``. Timeouts, network errors and 5xx are
  ``unknown`` and only observed read-only (``groups.get``/``groups.list``); nothing is retried.
"""

from __future__ import annotations

import logging
import re
import secrets
import unicodedata
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any, Literal, NoReturn
from uuid import UUID

from googleapiclient.errors import HttpError
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.connectors.google_workspace_client import GoogleWorkspaceClientFactory
from app.connectors.google_workspace_credentials import (
    DIRECTORY_GROUP_READONLY_SCOPE,
    DIRECTORY_GROUP_WRITE_SCOPE,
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
    GoogleWorkspaceGroupChangeConfirmation,
    GoogleWorkspaceUserCreationConfirmation,
    GoogleWorkspaceUserUpdateConfirmation,
    Organization,
    User,
    WorkspaceTenantReauthenticationGrant,
)
from app.services.google_workspace_address_claims import (
    close_directory_client,
    ensure_no_deleted_user_reserves_address,
    group_deletion_claim_exists,
)
from app.services.google_workspace_admin_roles import GoogleWorkspaceAdminRoles
from app.services.google_workspace_domains import GoogleWorkspaceDomains
from app.services.google_workspace_groups import (
    GROUP_FIELDS,
    GROUP_LIST_FIELDS,
    GoogleWorkspaceGroup,
    GoogleWorkspaceGroupsService,
)
from app.services.google_workspace_mutation_safety import (
    BoundedReconciliationWindow,
    ConfirmationReissueConflict,
    PostWriteStatus,
    acquire_mutation_claim_lock,
    aware_utc,
    conclude_unresolved_confirmation,
    confirmation_claim_is_active,
    confirmation_is_expired,
    confirmation_token_digest,
    consume_confirmation,
    finish_confirmation_execution,
    is_ambiguous_mutation_error,
    issue_confirmation,
    reissue_confirmation,
    reject_pending_confirmation,
)
from app.services.google_workspace_privilege_preflight import granted_customer_privileges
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

GroupChangeOperation = Literal["group_create", "group_update", "group_delete"]
OPERATIONS: frozenset[str] = frozenset({"group_create", "group_update", "group_delete"})
# Operations that need a consumed, purpose-scoped password reauthentication grant.
REAUTH_OPERATIONS: frozenset[str] = frozenset({"group_create", "group_delete"})
# Google Admin limits: a group name holds at most 73 characters and a description at most 4,096.
GROUP_NAME_MAX_LENGTH = 73
GROUP_DESCRIPTION_MAX_LENGTH = 4096
GROUP_LOCAL_PART_MAX_LENGTH = 64
# Google group addresses may contain letters, digits, dashes, underscores, apostrophes and
# periods; a period can neither start nor end the local part nor repeat.
GROUP_LOCAL_PART_PATTERN = re.compile(r"^[a-z0-9_'-]+(?:\.[a-z0-9_'-]+)*$")
GROUP_DOMAIN_PATTERN = re.compile(
    r"^(?=.{1,253}\Z)(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z0-9](?:[a-z0-9-]{0,61}"
    r"[a-z0-9])?$"
)
GROUP_ID_PATTERN = re.compile(r"^[A-Za-z0-9._-]{1,255}$")
GROUP_CHANGE_FIELDS = f"{GROUP_FIELDS},etag"
CREATE_REAUTH_PURPOSE = "google_workspace_group_create"
DELETE_REAUTH_PURPOSE = "google_workspace_group_delete"
CREATE_TYPED_VERB = "CREATE GROUP"
TYPED_ACKNOWLEDGEMENT = "RESOLVE UNKNOWN"
STATE_READ_TIMEOUT_SECONDS = 10.0
# Pre-write checks that prove the approved creation is no longer eligible. Any other error during
# those checks (timeouts, network, 5xx, rate limits) leaves the confirmation pending for a retry.
CREATE_INELIGIBLE_CODES = frozenset(
    {
        GoogleWorkspaceErrorCode.GROUP_CHANGE_DOMAIN_INVALID,
        GoogleWorkspaceErrorCode.GROUP_CHANGE_ADDRESS_CONFLICT,
        GoogleWorkspaceErrorCode.GROUP_CHANGE_DELETED_CONFLICT,
    }
)
# ``absent`` is only produced for a create whose address shows no group yet. Google can take
# minutes to show a new group, so absence alone never concludes a create as failed.
# ``present`` is only produced for a delete whose group is still readable. Google can keep
# showing a just-deleted group for a short while, so presence concludes a delete as not applied
# only once the write is older than the same minimum age.
Observation = Literal["applied", "not_applied", "conflicting", "absent", "present"]
CREATE_ABSENT_RESOLUTION_MIN_AGE = timedelta(minutes=10)
DELETE_PRESENT_RESOLUTION_MIN_AGE = timedelta(minutes=10)
# Customer-scoped Groups read privilege (or its parent) that lets the delegated subject see every
# group of the customer; a super-administrator role implies it.
DELETE_OBSERVER_PRIVILEGES = frozenset({"GROUPS_RETRIEVE", "GROUPS_ALL"})


@dataclass(frozen=True)
class GroupCreateIntent:
    email: str
    name: str
    description: str | None


@dataclass(frozen=True)
class GroupUpdateIntent:
    group_google_id: str
    name: str | None
    description: str | None


@dataclass(frozen=True)
class GroupChangeDomains:
    eligible_domains: list[str]


@dataclass(frozen=True)
class GroupChangeReauthenticationResult:
    reauthentication_token: str
    expires_at: datetime


@dataclass(frozen=True)
class GroupCreatePreview:
    operation: Literal["group_create"]
    email: str
    name: str
    description: str | None
    typed_confirmation: str
    confirmation_token: str
    expires_at: datetime
    effect: str
    checks: list[str] = field(default_factory=list)


@dataclass(frozen=True)
class GroupUpdatePreview:
    operation: Literal["group_update"]
    group_google_id: str
    primary_email: str
    before_name: str
    before_description: str | None
    after_name: str
    after_description: str | None
    changed_fields: list[str]
    confirmation_token: str
    expires_at: datetime
    effect: str


@dataclass(frozen=True)
class GroupChangeResult:
    operation: GroupChangeOperation
    group_google_id: str
    primary_email: str
    name: str
    description: str | None
    outcome: Literal["created", "updated"]
    message: str


@dataclass(frozen=True)
class GroupChangeReconciliationResult:
    operation: GroupChangeOperation
    status: Literal[
        "observed_applied_unattributed", "observed_not_applied", "observed_conflicting", "unknown"
    ]
    group_google_id: str | None
    primary_email: str
    attempts: int
    correlation_id: str
    previous_status: Literal["unknown", "executing"]
    resolved_by_original_actor: bool
    message: str


class GroupChangeAmbiguousError(GoogleWorkspaceError):
    def __init__(self, code: GoogleWorkspaceErrorCode, correlation_id: UUID):
        self.correlation_id = str(correlation_id)
        super().__init__(code)


class _UnverifiedWriteResponse(GoogleWorkspaceError):
    """Google accepted the request but did not return the approved state: outcome unknown."""

    def __init__(self) -> None:
        super().__init__(GoogleWorkspaceErrorCode.GOOGLE_API_ERROR)


# Validation ---------------------------------------------------------------------------------


def _invalid() -> GoogleWorkspaceError:
    return GoogleWorkspaceError(GoogleWorkspaceErrorCode.GROUP_CHANGE_INPUT_INVALID)


def normalize_group_email(value: Any) -> str:
    if not isinstance(value, str):
        raise _invalid()
    normalized = value.strip().casefold()
    if normalized.count("@") != 1 or len(normalized) > 254:
        raise _invalid()
    local, domain = normalized.split("@")
    if (
        not local
        or len(local) > GROUP_LOCAL_PART_MAX_LENGTH
        or not GROUP_LOCAL_PART_PATTERN.fullmatch(local)
        or not GROUP_DOMAIN_PATTERN.fullmatch(domain)
    ):
        raise _invalid()
    return normalized


def _has_control_characters(value: str, *, allow_line_breaks: bool) -> bool:
    allowed = {"\n", "\t"} if allow_line_breaks else set()
    return any(
        unicodedata.category(character) in {"Cc", "Cf", "Cs", "Co", "Cn"}
        and character not in allowed
        for character in value
    )


def normalize_group_name(value: Any) -> str:
    if not isinstance(value, str):
        raise _invalid()
    normalized = value.strip()
    if (
        not normalized
        or len(normalized) > GROUP_NAME_MAX_LENGTH
        or _has_control_characters(normalized, allow_line_breaks=False)
    ):
        raise _invalid()
    return normalized


def normalize_group_description(value: Any) -> str | None:
    """Return the trimmed description; ``""`` means an explicit empty value (clear request)."""

    if value is None:
        return None
    if not isinstance(value, str):
        raise _invalid()
    normalized = value.strip().replace("\r\n", "\n")
    if len(normalized) > GROUP_DESCRIPTION_MAX_LENGTH or _has_control_characters(
        normalized, allow_line_breaks=True
    ):
        raise _invalid()
    return normalized


def create_reauthentication_purpose(intent: GroupCreateIntent) -> str:
    """Bind the grant to the exact address, name and description of the creation."""

    digest = canonical_digest(
        {"email": intent.email, "name": intent.name, "description": intent.description}
    )
    return f"{CREATE_REAUTH_PURPOSE}:{digest[:32]}"


def delete_reauthentication_purpose(group_google_id: str) -> str:
    """Bind the grant to the immutable ID of the one group that may be deleted."""

    digest = canonical_digest({"operation": "group_delete", "group_google_id": group_google_id})
    return f"{DELETE_REAUTH_PURPOSE}:{digest[:32]}"


def create_target_key(email: str) -> str:
    return f"email:{email}"


def update_target_key(group_google_id: str) -> str:
    return f"group:{group_google_id}"


HISTORY_STATUSES = frozenset({"succeeded", "reconciled"})


def history_target_key(target_key: str, confirmation_id: UUID) -> str:
    """Unique key for a retained succeeded/reconciled row (at most 298 characters)."""

    return f"{target_key}#{confirmation_id}"


def _comparable_name(value: str | None) -> str:
    return (value or "").strip()


def _comparable_description(value: str | None) -> str | None:
    # Same normalisation as ``normalize_group_description``: trim and CRLF -> LF. An empty
    # description and a missing one are the same state.
    return (value or "").strip().replace("\r\n", "\n") or None


def content_digest(name: str | None, description: str | None) -> str:
    """Digest of a group's name/description after the input normalisation.

    Both the approved values (already normalised by input validation) and every value Google
    returns go through the same trim/CRLF normalisation, so harmless whitespace normalisation by
    Google does not turn a verified success into an unknown outcome or a mismatch.
    """

    return canonical_digest(
        {"name": _comparable_name(name), "description": _comparable_description(description)}
    )


def group_eligible_domains(inventory: Any) -> list[str]:
    """Verified primary/secondary domains only.

    Domain aliases are deliberately excluded: Google documents that every user and group
    automatically receives an address on each domain alias, and the Admin console only offers
    primary and secondary domains for a new group's primary address. WGASuite does not create
    group primary addresses on alias domains until that is proven against a live tenant.
    """

    return sorted(
        {
            domain.name.casefold()
            for domain in inventory.domains
            if domain.kind in {"primary", "secondary"} and domain.verified is True
        }
    )


class GoogleWorkspaceGroupChangeService:
    """Guard one group creation or one name/description update, nothing else."""

    def __init__(
        self,
        db: Session,
        client_factory: GoogleWorkspaceClientFactory,
        groups_service: GoogleWorkspaceGroupsService,
        user_lookup: GoogleWorkspaceUserLookup,
        domains: GoogleWorkspaceDomains,
        settings: Settings,
        *,
        reconciliation_window: Callable[[], BoundedReconciliationWindow] | None = None,
        admin_roles: Any | None = None,
    ) -> None:
        self.db = db
        self.client_factory = client_factory
        self.groups_service = groups_service
        self.user_lookup = user_lookup
        self.domains = domains
        self.settings = settings
        self.reconciliation_window = reconciliation_window or BoundedReconciliationWindow
        # Role reader used to prove the delegated subject's authority before a deletion
        # observation may close a row (and, in DIR-002.3, for the deletion evidence).
        self.admin_roles = admin_roles

    @classmethod
    def from_settings(cls, db: Session) -> GoogleWorkspaceGroupChangeService:
        factory = GoogleWorkspaceClientFactory.from_settings(db)
        lookup = GoogleWorkspaceUserLookup(factory)
        return cls(
            db,
            factory,
            GoogleWorkspaceGroupsService(db, factory, lookup),
            lookup,
            GoogleWorkspaceDomains(db, factory, lookup),
            get_settings(),
            admin_roles=GoogleWorkspaceAdminRoles(db, factory, lookup),
        )

    # Domains --------------------------------------------------------------------------------

    def eligible_domains(self, *, actor: User, organization_id: UUID) -> GroupChangeDomains:
        self._context(actor, organization_id)
        return GroupChangeDomains(self._eligible_domains(actor, organization_id))

    # Creation -------------------------------------------------------------------------------

    def reauthenticate_create(
        self,
        *,
        actor: User,
        organization_id: UUID,
        email: str,
        name: str,
        description: str | None,
        password: str,
        session_binding: str,
    ) -> GroupChangeReauthenticationResult:
        intent = self._create_intent(email, name, description)
        authorize_locally(self.db, self.settings, actor, organization_id)
        if not verify_password(password, actor.hashed_password):
            raise GoogleWorkspaceError(
                GoogleWorkspaceErrorCode.GROUP_CHANGE_REAUTHENTICATION_FAILED
            )
        organization, connector, _ = self._context(actor, organization_id)
        token, expires_at = issue_reauthentication_grant(
            self.db,
            self.settings,
            actor=actor,
            purpose=create_reauthentication_purpose(intent),
            operation="group_create",
            organization=organization,
            connector=connector,
            target_google_id=create_target_key(intent.email),
            session_binding=session_binding,
        )
        return GroupChangeReauthenticationResult(token, expires_at)

    def preview_create(
        self,
        *,
        actor: User,
        organization_id: UUID,
        email: str,
        name: str,
        description: str | None,
        reauthentication_token: str,
        session_binding: str,
    ) -> GroupCreatePreview:
        intent = self._create_intent(email, name, description)
        if not reauthentication_token:
            raise GoogleWorkspaceError(
                GoogleWorkspaceErrorCode.GROUP_CHANGE_REAUTHENTICATION_REQUIRED
            )
        organization, connector, customer_id = self._context(actor, organization_id)
        self._validate_domain(actor, organization_id, intent.email)
        acquire_mutation_claim_lock(self.db, organization_id, f"address:{intent.email}")
        existing = self._row_for_target(organization_id, create_target_key(intent.email))
        if existing is not None and existing.status in {"executing", "unknown"}:
            raise GoogleWorkspaceError(GoogleWorkspaceErrorCode.GROUP_CHANGE_UNRESOLVED)
        self._ensure_address_available(actor, organization_id, customer_id, intent.email)
        grant = consume_reauthentication_grant(
            self.db,
            actor=actor,
            purpose=create_reauthentication_purpose(intent),
            operation="group_create",
            organization=organization,
            connector=connector,
            target_google_id=create_target_key(intent.email),
            token=reauthentication_token,
            session_binding=session_binding,
            error_code=GoogleWorkspaceErrorCode.GROUP_CHANGE_REAUTHENTICATION_REQUIRED,
        )
        token, expires_at = self._store(
            existing,
            organization=organization,
            connector=connector,
            actor=actor,
            session_binding=session_binding,
            google_customer_id=customer_id,
            operation="group_create",
            target_key=create_target_key(intent.email),
            group_google_id=None,
            group_email_key=intent.email,
            reauthentication_grant_id=grant.id,
            requested_changes_digest=self._create_digest(intent),
            target_state_digest=content_digest(intent.name, intent.description),
            previous_state_digest=None,
            state_fingerprint=self._absent_fingerprint(intent.email),
        )
        return GroupCreatePreview(
            operation="group_create",
            email=intent.email,
            name=intent.name,
            description=intent.description,
            typed_confirmation=self.create_typed_confirmation(intent.email),
            confirmation_token=token,
            expires_at=expires_at,
            effect=(
                "Google creates one new, empty group with this address, name and description. "
                "Google applies the tenant's default group settings (who can join, post and view "
                "members); review them in Google Admin after creation. No members, owners or "
                "aliases are added."
            ),
            checks=[
                "The domain is a verified primary or secondary domain of this tenant.",
                "No user, user alias, group or group alias uses the address.",
                "No recently deleted user reserves the address.",
                "No pending or unresolved WGASuite change claims the address.",
            ],
        )

    def execute_create(
        self,
        *,
        actor: User,
        organization_id: UUID,
        confirmation_token: str,
        email: str,
        name: str,
        description: str | None,
        typed_confirmation: str,
        session_binding: str,
    ) -> GroupChangeResult:
        intent = self._create_intent(email, name, description)
        organization = authorize_locally(self.db, self.settings, actor, organization_id)
        confirmation = self._pending_confirmation(
            actor,
            organization_id,
            confirmation_token,
            "group_create",
            self._create_digest(intent),
        )
        token_digest = confirmation_token_digest(confirmation_token)
        # Local bindings (tenant, connector id/revision, session, reauthentication grant) are
        # re-validated from the database before any Google client is constructed.
        connector = tenant_connector(self.db, organization_id)
        self._validate_local_bindings(
            confirmation, organization, connector, session_binding, token_digest, intent=intent
        )
        if typed_confirmation.strip().casefold() != (
            self.create_typed_confirmation(intent.email).casefold()
        ):
            raise GoogleWorkspaceError(
                GoogleWorkspaceErrorCode.GROUP_CHANGE_TYPED_CONFIRMATION_INVALID
            )
        _, connector, customer_id = self._context(actor, organization_id)
        if customer_id != confirmation.google_customer_id:
            self._reject_pending(confirmation.id, token_digest)
            raise GoogleWorkspaceError(GoogleWorkspaceErrorCode.GROUP_CHANGE_STATE_CHANGED)
        try:
            self._validate_domain(actor, organization_id, intent.email)
            self._ensure_address_available(actor, organization_id, customer_id, intent.email)
        except GoogleWorkspaceError as error:
            # Only a proven eligibility change consumes the approval. Transient read failures
            # leave it pending so the operator can retry within its lifetime.
            if error.code in CREATE_INELIGIBLE_CODES:
                self._reject_pending(confirmation.id, token_digest)
            raise
        acquire_mutation_claim_lock(self.db, organization_id, f"address:{intent.email}")
        # Repeat the local binding check under the claim lock, in the consuming transaction.
        self.db.refresh(connector)
        self._validate_local_bindings(
            confirmation, organization, connector, session_binding, token_digest, intent=intent
        )
        self._consume(confirmation, confirmation_token)
        try:
            response = self._write_insert(actor, organization_id, intent)
            created = self._verified_write_response(
                response, email=intent.email, name=intent.name, description=intent.description
            )
        except GoogleWorkspaceError as error:
            self._raise_write_outcome(confirmation.id, error, token_digest)
        self._finish_execution(
            confirmation.id, "succeeded", token_digest=token_digest, group_google_id=created.id
        )
        return GroupChangeResult(
            operation="group_create",
            group_google_id=created.id,
            primary_email=created.primary_email,
            name=created.name,
            description=created.description,
            outcome="created",
            message=(
                "The group was created. It has no members yet; Google can take a few minutes to "
                "show it everywhere. Review its access settings in Google Admin."
            ),
        )

    # Update ---------------------------------------------------------------------------------

    def preview_update(
        self,
        *,
        actor: User,
        organization_id: UUID,
        group_google_id: str,
        name: str | None,
        description: str | None,
        impact_acknowledged: bool,
        session_binding: str,
    ) -> GroupUpdatePreview:
        intent = self._update_intent(group_google_id, name, description)
        self._require_acknowledged(impact_acknowledged)
        organization, connector, customer_id = self._context(actor, organization_id)
        group, etag = self._read_group(actor, organization_id, customer_id, intent.group_google_id)
        after_name, after_description, changed = self._diff(group, intent)
        acquire_mutation_claim_lock(self.db, organization_id, f"group:{group.id}")
        existing = self._row_for_target(organization_id, update_target_key(group.id))
        if existing is not None and existing.status in {"executing", "unknown"}:
            raise GoogleWorkspaceError(GoogleWorkspaceErrorCode.GROUP_CHANGE_UNRESOLVED)
        token, expires_at = self._store(
            existing,
            organization=organization,
            connector=connector,
            actor=actor,
            session_binding=session_binding,
            google_customer_id=customer_id,
            operation="group_update",
            target_key=update_target_key(group.id),
            group_google_id=group.id,
            group_email_key=group.primary_email.casefold(),
            reauthentication_grant_id=None,
            requested_changes_digest=self._update_digest(intent, impact_acknowledged),
            target_state_digest=content_digest(after_name, after_description),
            previous_state_digest=content_digest(group.name, group.description),
            state_fingerprint=self._group_fingerprint(group, etag),
        )
        return GroupUpdatePreview(
            operation="group_update",
            group_google_id=group.id,
            primary_email=group.primary_email,
            before_name=group.name,
            before_description=group.description,
            after_name=after_name,
            after_description=after_description,
            changed_fields=changed,
            confirmation_token=token,
            expires_at=expires_at,
            effect=(
                "Only the group's display name and/or description change. The address, aliases, "
                "members, owners and settings are not changed."
            ),
        )

    def execute_update(
        self,
        *,
        actor: User,
        organization_id: UUID,
        confirmation_token: str,
        group_google_id: str,
        name: str | None,
        description: str | None,
        impact_acknowledged: bool,
        session_binding: str,
    ) -> GroupChangeResult:
        intent = self._update_intent(group_google_id, name, description)
        self._require_acknowledged(impact_acknowledged)
        organization = authorize_locally(self.db, self.settings, actor, organization_id)
        confirmation = self._pending_confirmation(
            actor,
            organization_id,
            confirmation_token,
            "group_update",
            self._update_digest(intent, impact_acknowledged),
        )
        token_digest = confirmation_token_digest(confirmation_token)
        connector = tenant_connector(self.db, organization_id)
        self._validate_local_bindings(
            confirmation, organization, connector, session_binding, token_digest
        )
        _, connector, customer_id = self._context(actor, organization_id)
        # Take the group claim first, then re-read the group (etag, name, description) under it
        # immediately before the write. Any mismatch with the previewed fingerprint refuses the
        # change. The residual window between this read and groups.patch (Directory patch is
        # not etag-conditional) is documented in DIR-0022_RECOVERY.md.
        acquire_mutation_claim_lock(self.db, organization_id, f"group:{intent.group_google_id}")
        try:
            group, etag = self._read_group(
                actor, organization_id, customer_id, intent.group_google_id
            )
        except GoogleWorkspaceError as error:
            if error.code in {
                GoogleWorkspaceErrorCode.GOOGLE_GROUP_NOT_FOUND,
                GoogleWorkspaceErrorCode.GOOGLE_TENANT_MISMATCH,
                GoogleWorkspaceErrorCode.GOOGLE_GROUP_LOOKUP_MISMATCH,
            }:
                self._reject_pending(confirmation.id, token_digest)
            raise
        if (
            customer_id != confirmation.google_customer_id
            or group.id != confirmation.group_google_id
            or self._group_fingerprint(group, etag) != confirmation.state_fingerprint
        ):
            self._reject_pending(confirmation.id, token_digest)
            raise GoogleWorkspaceError(GoogleWorkspaceErrorCode.GROUP_CHANGE_STATE_CHANGED)
        after_name, after_description, changed = self._diff(group, intent)
        self.db.refresh(connector)
        self._validate_local_bindings(
            confirmation, organization, connector, session_binding, token_digest
        )
        self._consume(confirmation, confirmation_token)
        body: dict[str, str] = {}
        if "name" in changed:
            body["name"] = after_name
        if "description" in changed:
            assert after_description is not None
            body["description"] = after_description
        try:
            response = self._write_patch(actor, organization_id, group.id, body)
            updated = self._verified_write_response(
                response,
                email=group.primary_email.casefold(),
                name=after_name,
                description=after_description,
                group_google_id=group.id,
            )
        except GoogleWorkspaceError as error:
            self._raise_write_outcome(confirmation.id, error, token_digest)
        self._finish_execution(confirmation.id, "succeeded", token_digest=token_digest)
        return GroupChangeResult(
            operation="group_update",
            group_google_id=updated.id,
            primary_email=updated.primary_email,
            name=updated.name,
            description=updated.description,
            outcome="updated",
            message="The group's details were updated. Nothing else about the group changed.",
        )

    # Reconciliation -------------------------------------------------------------------------

    def reconcile(
        self, *, actor: User, organization_id: UUID, confirmation_token: str
    ) -> GroupChangeReconciliationResult:
        """Original actor: bounded read-only observation of an unresolved write by its token."""

        authorize_locally(self.db, self.settings, actor, organization_id)
        confirmation = self.db.scalar(
            select(GoogleWorkspaceGroupChangeConfirmation).where(
                GoogleWorkspaceGroupChangeConfirmation.token_digest
                == confirmation_token_digest(confirmation_token),
                GoogleWorkspaceGroupChangeConfirmation.organization_id == organization_id,
                GoogleWorkspaceGroupChangeConfirmation.actor_user_id == actor.id,
            )
        )
        if confirmation is None or not confirmation_is_unresolved(
            confirmation.status, confirmation.consumed_at
        ):
            raise GoogleWorkspaceError(
                GoogleWorkspaceErrorCode.GROUP_CHANGE_RECONCILIATION_NOT_AVAILABLE
            )
        self._require_same_connector(confirmation, organization_id)
        if confirmation.operation == "group_delete":
            self._require_verified_delete_observer(actor, organization_id, confirmation)
        previous = "unknown" if confirmation.status == "unknown" else "executing"
        attempts = 0
        observed: tuple[Observation, str | None] | None = None
        for attempt in self.reconciliation_window().attempts():
            attempts = attempt.number
            try:
                observed = self._observe(
                    actor, organization_id, confirmation, timeout=attempt.request_timeout_seconds
                )
            except GoogleWorkspaceError as error:
                if error.retryable or is_ambiguous_mutation_error(error):
                    # A failed read must not let an earlier, older observation decide.
                    observed = None
                    continue
                raise
            if observed[0] == "applied":
                break
        # A conflicting observation (the address or group shows neither the approved nor the
        # previous values) needs a person, and an absent group after a create may simply not be
        # visible yet: the bounded reconciliation leaves both unknown, so the address claim
        # stays active. Only resolve-unknown can close an absent create, after a minimum age.
        if observed is not None and observed[0] in {"conflicting", "absent"}:
            observed = None
        if observed is not None and observed[0] == "present":
            # A deleted group can stay readable for a short while; only an old enough write
            # whose group is still present is concluded as not applied.
            observed = (
                ("not_applied", observed[1]) if self._older_than_min_age(confirmation) else None
            )
        return self._conclude(confirmation, actor, observed, attempts, previous)

    @staticmethod
    def _older_than_min_age(confirmation: GoogleWorkspaceGroupChangeConfirmation) -> bool:
        consumed_at = confirmation.consumed_at
        minimum = (
            DELETE_PRESENT_RESOLUTION_MIN_AGE
            if confirmation.operation == "group_delete"
            else CREATE_ABSENT_RESOLUTION_MIN_AGE
        )
        return (
            consumed_at is not None
            and aware_utc(datetime.now(UTC)) - aware_utc(consumed_at) >= minimum
        )

    def resolve_unknown(
        self,
        *,
        actor: User,
        organization_id: UUID,
        correlation_id: UUID,
        typed_acknowledgement: str,
    ) -> GroupChangeReconciliationResult:
        """Any customer administrator: close an unresolved write after one fresh read.

        Needs no token, so a lost token or an absent actor cannot lock the address or group
        forever. It never writes to Google and never claims causation. A conflicting observation
        is closed as reviewed (``observed_conflicting``) because the administrator explicitly
        acknowledged it; the message points to Google Admin.
        """

        authorize_locally(self.db, self.settings, actor, organization_id)
        if typed_acknowledgement != TYPED_ACKNOWLEDGEMENT:
            raise GoogleWorkspaceError(
                GoogleWorkspaceErrorCode.GROUP_CHANGE_TYPED_CONFIRMATION_INVALID
            )
        confirmation = self.db.scalar(
            select(GoogleWorkspaceGroupChangeConfirmation).where(
                GoogleWorkspaceGroupChangeConfirmation.id == correlation_id,
                GoogleWorkspaceGroupChangeConfirmation.organization_id == organization_id,
            )
        )
        if confirmation is None or not confirmation_is_unresolved(
            confirmation.status, confirmation.consumed_at
        ):
            raise GoogleWorkspaceError(
                GoogleWorkspaceErrorCode.GROUP_CHANGE_RECONCILIATION_NOT_AVAILABLE
            )
        self._require_same_connector(confirmation, organization_id)
        if confirmation.operation == "group_delete":
            self._require_verified_delete_observer(actor, organization_id, confirmation)
        previous = "unknown" if confirmation.status == "unknown" else "executing"
        observed = self._observe(actor, organization_id, confirmation)
        if observed[0] in {"absent", "present"}:
            # Google can take minutes to show a new group, and can keep showing a just-deleted
            # one briefly. An absent create or a still-present delete may only be closed as not
            # applied once enough time has passed since the write was submitted.
            if not self._older_than_min_age(confirmation):
                raise GoogleWorkspaceError(
                    GoogleWorkspaceErrorCode.GROUP_CHANGE_RESOLUTION_TOO_EARLY
                )
            observed = ("not_applied", observed[1] if observed[0] == "present" else None)
        return self._conclude(confirmation, actor, observed, 1, previous)

    @staticmethod
    def create_typed_confirmation(email: str) -> str:
        return f"{CREATE_TYPED_VERB} {email}"

    def _observe(
        self,
        actor: User,
        organization_id: UUID,
        confirmation: GoogleWorkspaceGroupChangeConfirmation,
        *,
        timeout: float = STATE_READ_TIMEOUT_SECONDS,
    ) -> tuple[Observation, str | None]:
        """Return the observation and the observed group ID. Read-only calls only."""

        _, _, customer_id = self._context(actor, organization_id)
        if confirmation.operation == "group_create":
            group = self._read_group_by_address(
                actor, organization_id, customer_id, confirmation.group_email_key, timeout=timeout
            )
            if group is None:
                return "absent", None
            if group.primary_email.casefold() != confirmation.group_email_key:
                return "conflicting", group.id
            if content_digest(group.name, group.description) == confirmation.target_state_digest:
                return "applied", group.id
            return "conflicting", group.id
        assert confirmation.group_google_id is not None
        if confirmation.operation == "group_delete":
            # By immutable ID inside the verified customer: 404 means the group is gone. A group
            # that is still readable may be Google's eventual consistency after a delete, so it
            # is reported as ``present`` and never immediately as not applied.
            try:
                self._read_group(
                    actor,
                    organization_id,
                    customer_id,
                    confirmation.group_google_id,
                    timeout=timeout,
                )
            except GoogleWorkspaceError as error:
                if error.code == GoogleWorkspaceErrorCode.GOOGLE_GROUP_NOT_FOUND:
                    return "applied", confirmation.group_google_id
                raise
            return "present", confirmation.group_google_id
        try:
            group, _ = self._read_group(
                actor, organization_id, customer_id, confirmation.group_google_id, timeout=timeout
            )
        except GoogleWorkspaceError as error:
            if error.code == GoogleWorkspaceErrorCode.GOOGLE_GROUP_NOT_FOUND:
                return "conflicting", confirmation.group_google_id
            raise
        observed = content_digest(group.name, group.description)
        if observed == confirmation.target_state_digest:
            return "applied", group.id
        if observed == confirmation.previous_state_digest:
            return "not_applied", group.id
        return "conflicting", group.id

    def _conclude(
        self,
        confirmation: GoogleWorkspaceGroupChangeConfirmation,
        actor: User,
        observed: tuple[Observation, str | None] | None,
        attempts: int,
        previous: str,
    ) -> GroupChangeReconciliationResult:
        base: dict[str, Any] = {
            "operation": confirmation.operation,
            "primary_email": confirmation.group_email_key,
            "attempts": attempts,
            "correlation_id": str(confirmation.id),
            "previous_status": previous,
            "resolved_by_original_actor": confirmation.actor_user_id == actor.id,
        }
        if observed is None:
            message = (
                "The approved group state was not verified. The outcome remains unknown; "
                "WGASuite does not retry the change. A customer administrator can resolve it "
                "by its reference after reviewing the group."
            )
            if confirmation.operation == "group_create":
                message = (
                    "The approved group was not verified; Google can take several minutes to show "
                    "a new group. The outcome remains unknown and the address stays reserved. "
                    "Reconcile again later, or resolve it by its reference at least 10 minutes "
                    "after submission. WGASuite does not retry the creation."
                )
            elif confirmation.operation == "group_delete":
                message = (
                    "Google still shows the group, or it could not be read. Google can keep "
                    "showing a just-deleted group for a few minutes, so the outcome remains "
                    "unknown and the group and its address stay locked. Reconcile again later, or "
                    "resolve it by its reference at least 10 minutes after submission. WGASuite "
                    "does not retry the deletion."
                )
            return GroupChangeReconciliationResult(
                status="unknown",
                group_google_id=confirmation.group_google_id,
                message=message,
                **base,
            )
        observation, group_google_id = observed
        final_status: Literal["reconciled", "failed"] = (
            "failed" if observation == "not_applied" else "reconciled"
        )
        if not self._finalize(confirmation, final_status, group_google_id, observation):
            raise GoogleWorkspaceError(
                GoogleWorkspaceErrorCode.GROUP_CHANGE_RECONCILIATION_NOT_AVAILABLE
            )
        if confirmation.operation == "group_delete":
            return self._conclude_delete(observation, group_google_id, base)
        if observation == "applied":
            return GroupChangeReconciliationResult(
                status="observed_applied_unattributed",
                group_google_id=group_google_id,
                message=(
                    "Google now shows the approved group state, but the uncertain request cannot "
                    "be conclusively attributed to WGASuite."
                ),
                **base,
            )
        if observation == "not_applied":
            return GroupChangeReconciliationResult(
                status="observed_not_applied",
                group_google_id=group_google_id,
                message=(
                    "Google does not show the approved group state, so the uncertain change is "
                    "recorded as not applied. Nothing was retried; review the group before "
                    "starting a new change."
                ),
                **base,
            )
        return GroupChangeReconciliationResult(
            status="observed_conflicting",
            group_google_id=group_google_id,
            message=(
                "Google shows a group state that matches neither the approved nor the previous "
                "values. The change was closed as reviewed without attribution; check the group "
                "in Google Admin."
            ),
            **base,
        )

    @staticmethod
    def _conclude_delete(
        observation: Observation, group_google_id: str | None, base: dict[str, Any]
    ) -> GroupChangeReconciliationResult:
        if observation == "applied":
            return GroupChangeReconciliationResult(
                status="observed_applied_unattributed",
                group_google_id=group_google_id,
                message=(
                    "Google no longer shows the group, so it is recorded as deleted. The uncertain "
                    "request cannot be conclusively attributed to WGASuite. The address is free "
                    "again."
                ),
                **base,
            )
        return GroupChangeReconciliationResult(
            status="observed_not_applied",
            group_google_id=group_google_id,
            message=(
                "Google still shows the group more than 10 minutes after the request, so the "
                "deletion is recorded as not applied. Nothing was retried; check the group "
                "before starting a new deletion."
            ),
            **base,
        )

    def _finalize(
        self,
        confirmation: GoogleWorkspaceGroupChangeConfirmation,
        final_status: Literal["reconciled", "failed"],
        group_google_id: str | None,
        observation: Observation,
    ) -> bool:
        """Close the attempt that was read (its token digest), only if it is still unresolved."""

        values: dict[str, Any] = {}
        if observation == "applied" and group_google_id is not None:
            values["group_google_id"] = group_google_id
        return conclude_unresolved_confirmation(
            self.db,
            GoogleWorkspaceGroupChangeConfirmation,
            confirmation.id,
            final_status,
            token_digest=confirmation.token_digest,
            values=values or None,
        )

    def _require_verified_delete_observer(
        self,
        actor: User,
        organization_id: UUID,
        confirmation: GoogleWorkspaceGroupChangeConfirmation,
    ) -> None:
        """Before a "404 = deleted" observation may close a deletion row.

        A missing group seen through a delegated administrator of another Google customer, or
        one whose role cannot see every group of the customer, proves nothing. The verified
        customer must equal the one bound at preview, and the delegated subject must hold a
        CUSTOMER-scoped super-administrator role or a customer-scoped role with the Groups read
        privilege (``GROUPS_RETRIEVE`` or its parent ``GROUPS_ALL``); OU-scoped roles never
        count. Otherwise the row stays unresolved (mirrors DIR-003.7 OU delete reconciliation).
        """

        unavailable = GoogleWorkspaceErrorCode.GROUP_CHANGE_RECONCILIATION_NOT_AVAILABLE
        _, connector, customer_id = self._context(actor, organization_id)
        if customer_id != confirmation.google_customer_id or self.admin_roles is None:
            raise GoogleWorkspaceError(unavailable)
        assert connector.admin_subject_email is not None
        administrator = self.user_lookup.lookup(
            actor=actor, organization_id=organization_id, email=connector.admin_subject_email
        )
        if administrator.customer_id != confirmation.google_customer_id:
            raise GoogleWorkspaceError(unavailable)
        inventory = self.admin_roles.list_user_assignments(
            actor=actor, organization_id=organization_id, user_id=administrator.id
        )
        granted, super_admin = granted_customer_privileges(inventory, ())
        if not super_admin and not granted & DELETE_OBSERVER_PRIVILEGES:
            raise GoogleWorkspaceError(unavailable)

    def _require_same_connector(
        self, confirmation: GoogleWorkspaceGroupChangeConfirmation, organization_id: UUID
    ) -> None:
        # Reconciliation needs the same connector record but not the same revision, so a
        # configuration change cannot strand an unknown outcome.
        connector = tenant_connector(self.db, organization_id)
        if connector.id != confirmation.connector_config_id:
            raise GoogleWorkspaceError(
                GoogleWorkspaceErrorCode.GROUP_CHANGE_RECONCILIATION_NOT_AVAILABLE
            )

    # Input validation -----------------------------------------------------------------------

    @staticmethod
    def _create_intent(email: Any, name: Any, description: Any) -> GroupCreateIntent:
        normalized_description = normalize_group_description(description)
        return GroupCreateIntent(
            email=normalize_group_email(email),
            name=normalize_group_name(name),
            description=normalized_description or None,
        )

    @staticmethod
    def _update_intent(group_google_id: Any, name: Any, description: Any) -> GroupUpdateIntent:
        if not isinstance(group_google_id, str) or not GROUP_ID_PATTERN.fullmatch(
            group_google_id.strip()
        ):
            raise GoogleWorkspaceError(GoogleWorkspaceErrorCode.GOOGLE_RESOURCE_ID_INVALID)
        normalized_name = normalize_group_name(name) if name is not None else None
        normalized_description = normalize_group_description(description)
        if normalized_name is None and normalized_description is None:
            raise _invalid()
        if normalized_description == "":
            # Google was live-observed to ignore an empty OU description (DIR-003.5); a group
            # description clear is not verified either, so it is refused instead of ending as an
            # unknown outcome.
            raise GoogleWorkspaceError(
                GoogleWorkspaceErrorCode.GROUP_CHANGE_DESCRIPTION_CLEAR_UNSUPPORTED
            )
        return GroupUpdateIntent(group_google_id.strip(), normalized_name, normalized_description)

    @staticmethod
    def _require_acknowledged(impact_acknowledged: bool) -> None:
        if impact_acknowledged is not True:
            raise _invalid()

    @staticmethod
    def _diff(
        group: GoogleWorkspaceGroup, intent: GroupUpdateIntent
    ) -> tuple[str, str | None, list[str]]:
        after_name = intent.name if intent.name is not None else group.name
        after_description = (
            intent.description if intent.description is not None else group.description
        )
        changed: list[str] = []
        if after_name != group.name:
            changed.append("name")
        if (after_description or None) != (group.description or None):
            changed.append("description")
        if not changed:
            raise GoogleWorkspaceError(GoogleWorkspaceErrorCode.GROUP_CHANGE_UNCHANGED)
        return after_name, after_description, changed

    # Context and Google reads ---------------------------------------------------------------

    def _context(
        self, actor: User, organization_id: UUID
    ) -> tuple[Organization, ConnectorConfig, str]:
        organization = authorize_locally(self.db, self.settings, actor, organization_id)
        connector = tenant_connector(self.db, organization_id)
        customer_id = self.groups_service.verified_customer_id(actor, organization_id)
        if not connector.google_customer_id or connector.google_customer_id != customer_id:
            raise GoogleWorkspaceError(GoogleWorkspaceErrorCode.GOOGLE_TENANT_MISMATCH)
        return organization, connector, customer_id

    def _eligible_domains(self, actor: User, organization_id: UUID) -> list[str]:
        return group_eligible_domains(
            self.domains.list_inventory(actor=actor, organization_id=organization_id)
        )

    def _validate_domain(self, actor: User, organization_id: UUID, email: str) -> None:
        if email.rsplit("@", 1)[1] not in self._eligible_domains(actor, organization_id):
            raise GoogleWorkspaceError(GoogleWorkspaceErrorCode.GROUP_CHANGE_DOMAIN_INVALID)

    def _read_client(
        self, actor: User, organization_id: UUID, *, timeout: float | None = None
    ) -> Any:
        kwargs: dict[str, Any] = {
            "actor": actor,
            "organization_id": organization_id,
            "scopes": (DIRECTORY_GROUP_READONLY_SCOPE,),
        }
        if timeout is not None:
            kwargs["request_timeout_seconds"] = timeout
        return self.client_factory.for_directory_groups(**kwargs)

    def _read_group(
        self,
        actor: User,
        organization_id: UUID,
        customer_id: str,
        group_google_id: str,
        *,
        timeout: float | None = None,
    ) -> tuple[GoogleWorkspaceGroup, str | None]:
        """Resolve by immutable ID and prove membership of the verified Google customer."""

        client: Any | None = None
        try:
            client = self._read_client(actor, organization_id, timeout=timeout)
            response = (
                client.groups()
                .get(groupKey=group_google_id, fields=GROUP_CHANGE_FIELDS)
                .execute(num_retries=0)
            )
            group = GoogleWorkspaceGroupsService._group_from_response(response)
            if group.id != group_google_id:
                raise GoogleWorkspaceError(GoogleWorkspaceErrorCode.GOOGLE_GROUP_LOOKUP_MISMATCH)
            self._verify_in_customer(client, customer_id, group)
            etag = response.get("etag")
            return group, etag if isinstance(etag, str) and etag else None
        except GoogleWorkspaceError:
            raise
        except HttpError as error:
            if error.resp.status == 404:
                raise GoogleWorkspaceError(
                    GoogleWorkspaceErrorCode.GOOGLE_GROUP_NOT_FOUND
                ) from None
            raise map_google_api_error(error) from None
        except Exception as error:
            raise map_google_api_error(error) from None
        finally:
            close_directory_client(client, organization_id)

    def _read_group_by_address(
        self,
        actor: User,
        organization_id: UUID,
        customer_id: str,
        email: str,
        *,
        timeout: float | None = None,
    ) -> GoogleWorkspaceGroup | None:
        """Exact read-only lookup of a group (or group alias) address; ``None`` when absent."""

        client: Any | None = None
        try:
            client = self._read_client(actor, organization_id, timeout=timeout)
            response = (
                client.groups()
                .get(groupKey=email, fields=GROUP_CHANGE_FIELDS)
                .execute(num_retries=0)
            )
            group = GoogleWorkspaceGroupsService._group_from_response(response)
            self._verify_in_customer(client, customer_id, group)
            return group
        except GoogleWorkspaceError:
            raise
        except HttpError as error:
            if error.resp.status == 404:
                return None
            raise map_google_api_error(error) from None
        except Exception as error:
            raise map_google_api_error(error) from None
        finally:
            close_directory_client(client, organization_id)

    @staticmethod
    def _verify_in_customer(client: Any, customer_id: str, group: GoogleWorkspaceGroup) -> None:
        quoted = GoogleWorkspaceGroupsService._quote_query_value(group.primary_email)
        verification = (
            client.groups()
            .list(
                customer=customer_id,
                query=f"email={quoted}",
                maxResults=10,
                fields=GROUP_LIST_FIELDS,
            )
            .execute(num_retries=0)
        )
        verified = GoogleWorkspaceGroupsService._group_search_result(verification).groups
        if not any(item.id == group.id for item in verified):
            raise GoogleWorkspaceError(GoogleWorkspaceErrorCode.GOOGLE_TENANT_MISMATCH)

    def _ensure_address_available(
        self, actor: User, organization_id: UUID, customer_id: str, email: str
    ) -> None:
        if self._address_claimed_elsewhere(organization_id, email):
            raise GoogleWorkspaceError(GoogleWorkspaceErrorCode.GROUP_CHANGE_ADDRESS_CONFLICT)
        try:
            self.user_lookup.lookup(actor=actor, organization_id=organization_id, email=email)
        except GoogleWorkspaceError as error:
            if error.code != GoogleWorkspaceErrorCode.GOOGLE_USER_NOT_FOUND:
                raise
        else:
            raise GoogleWorkspaceError(GoogleWorkspaceErrorCode.GROUP_CHANGE_ADDRESS_CONFLICT)
        client: Any | None = None
        try:
            client = self._read_client(actor, organization_id)
            client.groups().get(groupKey=email, fields="id,email").execute(num_retries=0)
        except HttpError as error:
            if error.resp.status != 404:
                raise map_google_api_error(error) from None
        except GoogleWorkspaceError:
            raise
        except Exception as error:
            raise map_google_api_error(error) from None
        else:
            raise GoogleWorkspaceError(GoogleWorkspaceErrorCode.GROUP_CHANGE_ADDRESS_CONFLICT)
        finally:
            close_directory_client(client, organization_id)
        ensure_no_deleted_user_reserves_address(
            self.client_factory,
            actor=actor,
            organization_id=organization_id,
            google_customer_id=customer_id,
            address=email,
            conflict_code=GoogleWorkspaceErrorCode.GROUP_CHANGE_DELETED_CONFLICT,
        )

    def _address_claimed_elsewhere(self, organization_id: UUID, email: str) -> bool:
        """User creation, rename/user-alias and group-alias claims on the address.

        The caller's own creation row is the only group-creation row for the address (the
        target key is unique per address), so it is not consulted here.
        """

        creation = self.db.scalar(
            select(GoogleWorkspaceUserCreationConfirmation).where(
                GoogleWorkspaceUserCreationConfirmation.organization_id == organization_id,
                GoogleWorkspaceUserCreationConfirmation.target_email_key == email,
            )
        )
        if creation and confirmation_claim_is_active(creation.status, creation.expires_at):
            return True
        user_update = self.db.scalar(
            select(GoogleWorkspaceUserUpdateConfirmation).where(
                GoogleWorkspaceUserUpdateConfirmation.organization_id == organization_id,
                GoogleWorkspaceUserUpdateConfirmation.destination_email_key == email,
            )
        )
        if user_update and confirmation_claim_is_active(user_update.status, user_update.expires_at):
            return True
        alias_rows = self.db.scalars(
            select(GoogleWorkspaceGroupAliasConfirmation).where(
                GoogleWorkspaceGroupAliasConfirmation.organization_id == organization_id,
                GoogleWorkspaceGroupAliasConfirmation.alias_key == email,
            )
        ).all()
        if any(confirmation_claim_is_active(row.status, row.expires_at) for row in alias_rows):
            return True
        # An unresolved deletion of the group that held this address keeps it reserved.
        return group_deletion_claim_exists(self.db, organization_id=organization_id, address=email)

    # Confirmation lifecycle -----------------------------------------------------------------

    def _row_for_target(
        self, organization_id: UUID, target_key: str
    ) -> GoogleWorkspaceGroupChangeConfirmation | None:
        return self.db.scalar(
            select(GoogleWorkspaceGroupChangeConfirmation).where(
                GoogleWorkspaceGroupChangeConfirmation.organization_id == organization_id,
                GoogleWorkspaceGroupChangeConfirmation.target_key == target_key,
            )
        )

    def _store(
        self,
        existing: GoogleWorkspaceGroupChangeConfirmation | None,
        *,
        organization: Organization,
        connector: ConnectorConfig,
        actor: User,
        session_binding: str,
        google_customer_id: str,
        operation: GroupChangeOperation,
        target_key: str,
        group_google_id: str | None,
        group_email_key: str,
        reauthentication_grant_id: UUID | None,
        requested_changes_digest: str,
        target_state_digest: str,
        previous_state_digest: str | None,
        state_fingerprint: str,
    ) -> tuple[str, datetime]:
        grant = issue_confirmation()
        values: dict[str, Any] = {
            "customer_id": organization.customer_id,
            "connector_config_id": connector.id,
            "connector_config_revision": connector.connection_config_revision,
            "actor_user_id": actor.id,
            "session_binding_digest": session_binding,
            "reauthentication_grant_id": reauthentication_grant_id,
            "google_customer_id": google_customer_id,
            "operation": operation,
            "group_google_id": group_google_id,
            "group_email_key": group_email_key,
            "requested_changes_digest": requested_changes_digest,
            "target_state_digest": target_state_digest,
            "previous_state_digest": previous_state_digest,
            "state_fingerprint": state_fingerprint,
            "token_digest": grant.token_digest,
            "status": "pending",
            "expires_at": grant.expires_at,
            "consumed_at": None,
        }
        try:
            if existing is not None and existing.status in HISTORY_STATUSES:
                # A succeeded or reconciled row is evidence of a change that reached Google. It is
                # never overwritten: it moves to a unique history key and a new row takes the
                # target. Only pending/failed/rejected/expired rows (no write evidence) are
                # reused in place. Executing and unknown rows are refused by the callers.
                existing.target_key = history_target_key(target_key, existing.id)
                self.db.flush()
                existing = None
            if existing is None:
                existing = GoogleWorkspaceGroupChangeConfirmation(
                    organization_id=organization.id, target_key=target_key, **values
                )
                self.db.add(existing)
            else:
                # Conditional re-issue: only while the row still has the status and token digest
                # this preview read. Groups have a reconcile/resolve path, so in-flight rows are
                # never recovered here (no ``recover_stale_in_flight``).
                reissue_confirmation(
                    self.db, GoogleWorkspaceGroupChangeConfirmation, existing, values
                )
            self.db.commit()
        except ConfirmationReissueConflict:
            self.db.rollback()
            raise GoogleWorkspaceError(
                GoogleWorkspaceErrorCode.GROUP_CHANGE_CONFIRMATION_USED
            ) from None
        except IntegrityError:
            self.db.rollback()
            raise GoogleWorkspaceError(
                GoogleWorkspaceErrorCode.GROUP_CHANGE_CONFIRMATION_USED
            ) from None
        return grant.token, grant.expires_at

    def _pending_confirmation(
        self,
        actor: User,
        organization_id: UUID,
        token: str,
        operation: GroupChangeOperation,
        requested_changes_digest: str,
    ) -> GoogleWorkspaceGroupChangeConfirmation:
        confirmation = self.db.scalar(
            select(GoogleWorkspaceGroupChangeConfirmation).where(
                GoogleWorkspaceGroupChangeConfirmation.token_digest
                == confirmation_token_digest(token),
                GoogleWorkspaceGroupChangeConfirmation.organization_id == organization_id,
                GoogleWorkspaceGroupChangeConfirmation.actor_user_id == actor.id,
                GoogleWorkspaceGroupChangeConfirmation.operation == operation,
            )
        )
        if confirmation is None or not secrets.compare_digest(
            confirmation.requested_changes_digest, requested_changes_digest
        ):
            raise GoogleWorkspaceError(GoogleWorkspaceErrorCode.GROUP_CHANGE_CONFIRMATION_INVALID)
        if confirmation.status != "pending":
            raise GoogleWorkspaceError(GoogleWorkspaceErrorCode.GROUP_CHANGE_CONFIRMATION_USED)
        if confirmation_is_expired(confirmation.expires_at):
            self._reject_pending(confirmation.id, confirmation_token_digest(token), "expired")
            raise GoogleWorkspaceError(GoogleWorkspaceErrorCode.GROUP_CHANGE_CONFIRMATION_EXPIRED)
        return confirmation

    def _validate_local_bindings(
        self,
        confirmation: GoogleWorkspaceGroupChangeConfirmation,
        organization: Organization,
        connector: ConnectorConfig,
        session_binding: str,
        token_digest: str,
        *,
        intent: GroupCreateIntent | None = None,
    ) -> None:
        grant_ok = True
        if confirmation.operation in REAUTH_OPERATIONS:
            expected_purpose: str | None = None
            if confirmation.operation == "group_create" and intent is not None:
                expected_purpose = create_reauthentication_purpose(intent)
            elif confirmation.operation == "group_delete" and confirmation.group_google_id:
                expected_purpose = delete_reauthentication_purpose(confirmation.group_google_id)
            grant = (
                self.db.get(
                    WorkspaceTenantReauthenticationGrant, confirmation.reauthentication_grant_id
                )
                if confirmation.reauthentication_grant_id
                else None
            )
            grant_ok = (
                expected_purpose is not None
                and grant is not None
                and grant.consumed_at is not None
                and grant.actor_user_id == confirmation.actor_user_id
                and grant.purpose == expected_purpose
                and grant.operation == confirmation.operation
                and grant.target_google_id == confirmation.target_key
                and grant.session_binding_digest is not None
                and bool(session_binding)
                and secrets.compare_digest(grant.session_binding_digest, session_binding)
            )
        if (
            organization.customer_id != confirmation.customer_id
            or connector.id != confirmation.connector_config_id
            or connector.connection_config_revision != confirmation.connector_config_revision
            or (connector.google_customer_id or "") != confirmation.google_customer_id
            or not session_binding
            or not secrets.compare_digest(confirmation.session_binding_digest, session_binding)
            or not grant_ok
        ):
            self._reject_pending(confirmation.id, token_digest)
            raise GoogleWorkspaceError(GoogleWorkspaceErrorCode.GROUP_CHANGE_STATE_CHANGED)

    def _consume(self, confirmation: GoogleWorkspaceGroupChangeConfirmation, token: str) -> None:
        if not consume_confirmation(
            self.db,
            GoogleWorkspaceGroupChangeConfirmation,
            confirmation_id=confirmation.id,
            token_digest=confirmation_token_digest(token),
        ):
            raise GoogleWorkspaceError(GoogleWorkspaceErrorCode.GROUP_CHANGE_CONFIRMATION_USED)

    def _reject_pending(
        self,
        confirmation_id: UUID,
        token_digest: str,
        status: Literal["rejected", "expired"] = "rejected",
    ) -> None:
        """Reject the caller's own still-pending confirmation.

        Rows are reused per target, so the update also matches the caller's token digest: a
        failing execute with an old token can never reject another administrator's newer
        pending preview on the same row.
        """

        reject_pending_confirmation(
            self.db,
            GoogleWorkspaceGroupChangeConfirmation,
            confirmation_id,
            status,
            token_digest=token_digest,
        )

    def _finish_execution(
        self,
        confirmation_id: UUID,
        status: PostWriteStatus,
        *,
        token_digest: str,
        group_google_id: str | None = None,
    ) -> bool:
        """Record this attempt's write outcome; only its own ``executing`` row moves.

        If a resolver already concluded the row (or a later attempt re-issued it) this is a
        logged no-op; the caller still reports what Google answered to its own request.
        """

        return finish_confirmation_execution(
            self.db,
            GoogleWorkspaceGroupChangeConfirmation,
            confirmation_id,
            status,
            token_digest=token_digest,
            values={"group_google_id": group_google_id} if group_google_id is not None else None,
        )

    def _raise_write_outcome(
        self, confirmation_id: UUID, error: GoogleWorkspaceError, token_digest: str
    ) -> NoReturn:
        if is_ambiguous_mutation_error(error) or isinstance(error, _UnverifiedWriteResponse):
            self._finish_execution(confirmation_id, "unknown", token_digest=token_digest)
            raise GroupChangeAmbiguousError(error.code, confirmation_id) from None
        self._finish_execution(confirmation_id, "failed", token_digest=token_digest)
        raise error

    # Google writes --------------------------------------------------------------------------

    def _write_client(self, actor: User, organization_id: UUID) -> Any:
        return self.client_factory.for_directory_groups(
            actor=actor,
            organization_id=organization_id,
            scopes=(DIRECTORY_GROUP_WRITE_SCOPE,),
        )

    def _write_insert(self, actor: User, organization_id: UUID, intent: GroupCreateIntent) -> Any:
        body: dict[str, str] = {"email": intent.email, "name": intent.name}
        if intent.description:
            body["description"] = intent.description
        client: Any | None = None
        try:
            client = self._write_client(actor, organization_id)
            return client.groups().insert(body=body, fields=GROUP_FIELDS).execute(num_retries=0)
        except GoogleWorkspaceError:
            raise
        except HttpError as error:
            if error.resp.status == 409:
                raise GoogleWorkspaceError(
                    GoogleWorkspaceErrorCode.GROUP_CHANGE_ADDRESS_CONFLICT
                ) from None
            raise map_google_api_error(error) from None
        except Exception as error:
            raise map_google_api_error(error) from None
        finally:
            close_directory_client(client, organization_id)

    def _write_patch(
        self, actor: User, organization_id: UUID, group_google_id: str, body: dict[str, str]
    ) -> Any:
        client: Any | None = None
        try:
            client = self._write_client(actor, organization_id)
            return (
                client.groups()
                .patch(groupKey=group_google_id, body=body, fields=GROUP_FIELDS)
                .execute(num_retries=0)
            )
        except GoogleWorkspaceError:
            raise
        except HttpError as error:
            if error.resp.status == 404:
                raise GoogleWorkspaceError(
                    GoogleWorkspaceErrorCode.GOOGLE_GROUP_NOT_FOUND
                ) from None
            raise map_google_api_error(error) from None
        except Exception as error:
            raise map_google_api_error(error) from None
        finally:
            close_directory_client(client, organization_id)

    @staticmethod
    def _verified_write_response(
        response: Any,
        *,
        email: str,
        name: str,
        description: str | None,
        group_google_id: str | None = None,
    ) -> GoogleWorkspaceGroup:
        try:
            group = GoogleWorkspaceGroupsService._group_from_response(response)
        except GoogleWorkspaceError:
            raise _UnverifiedWriteResponse() from None
        if (
            (group_google_id is not None and group.id != group_google_id)
            or group.primary_email.casefold() != email
            or content_digest(group.name, group.description) != content_digest(name, description)
        ):
            raise _UnverifiedWriteResponse()
        return group

    # Digests --------------------------------------------------------------------------------

    @staticmethod
    def _create_digest(intent: GroupCreateIntent) -> str:
        return canonical_digest(
            {
                "operation": "group_create",
                "email": intent.email,
                "name": intent.name,
                "description": intent.description,
            }
        )

    @staticmethod
    def _update_digest(intent: GroupUpdateIntent, impact_acknowledged: bool) -> str:
        return canonical_digest(
            {
                "operation": "group_update",
                "group_google_id": intent.group_google_id,
                "name": intent.name,
                "description": intent.description,
                "impact_acknowledged": impact_acknowledged,
            }
        )

    @staticmethod
    def _absent_fingerprint(email: str) -> str:
        return canonical_digest({"email": email, "state": "absent"})

    @staticmethod
    def _group_fingerprint(group: GoogleWorkspaceGroup, etag: str | None) -> str:
        return canonical_digest(
            {
                "id": group.id,
                "email": group.primary_email.casefold(),
                "name": group.name,
                "description": group.description,
                "etag": etag,
            }
        )
