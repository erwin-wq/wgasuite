from __future__ import annotations

import hashlib
import json
import logging
import time
from collections.abc import Callable, Mapping, Sequence
from copy import deepcopy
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
from app.services.google_workspace_admin_roles import GoogleWorkspaceAdminRoles
from app.services.google_workspace_domains import GoogleWorkspaceDomains
from app.services.google_workspace_mutation_safety import (
    RECONCILIATION_BACKOFF_SECONDS,
    RECONCILIATION_MAX_WAIT_SECONDS,
    BoundedReconciliationWindow,
    ConfirmationReissueConflict,
    acquire_mutation_claim_lock,
    conclude_unresolved_confirmation,
    confirmation_blocks_new_preview,
    confirmation_claim_is_active,
    confirmation_is_expired,
    confirmation_is_unresolved,
    confirmation_token_digest,
    conflicting_user_mutation_exists,
    consume_confirmation,
    is_ambiguous_mutation_error,
    issue_confirmation,
    reissue_confirmation,
    set_confirmation_status,
)
from app.services.google_workspace_user_creation import GoogleWorkspaceUserCreationService
from app.services.google_workspace_user_lookup import (
    GoogleWorkspaceUserLookup,
    GoogleWorkspaceUserLookupResult,
)

logger = logging.getLogger(__name__)
Operation = Literal["profile_update", "primary_email_rename"]
# The confirmation table is shared with other user-mutation families (for example password
# operations); this service may only reconcile its own operations.
USER_UPDATE_OPERATIONS: tuple[Operation, ...] = ("profile_update", "primary_email_rename")
RAW_USER_FIELDS = (
    "id,primaryEmail,customerId,name,aliases,nonEditableAliases,suspended,archived,"
    "isAdmin,isDelegatedAdmin,isGuestUser,deletionTime,organizations,relations,phones,emails"
)


@dataclass(frozen=True)
class ProfileFieldChange:
    field: str
    current: str | list[str] | None
    proposed: str | list[str] | None
    clearing: bool


@dataclass(frozen=True)
class ProfileUpdatePreview:
    target_google_id: str
    primary_email: str
    changes: list[ProfileFieldChange]
    confirmation_token: str
    expires_at: datetime
    effect: str
    # Audited at preview, so an interrupted request can still be resolved by correlation ID.
    correlation_id: str | None = None


@dataclass(frozen=True)
class ProfileUpdateResult:
    target_google_id: str
    primary_email: str
    changed_fields: list[str]
    outcome: Literal["updated"]
    message: str


@dataclass(frozen=True)
class RenamePreview:
    target_google_id: str
    current_primary_email: str
    new_primary_email: str
    destination_domain: str
    domain_verified: bool
    collision_check: Literal["no_directory_user_found"]
    typed_confirmation: str
    confirmation_token: str
    expires_at: datetime
    effect: str
    # Audited at preview, so an interrupted request can still be resolved by correlation ID.
    correlation_id: str | None = None


@dataclass(frozen=True)
class RenameResult:
    target_google_id: str
    previous_primary_email: str
    primary_email: str
    old_address_alias_observed: bool | None
    outcome: Literal["renamed"]
    message: str


@dataclass(frozen=True)
class UserUpdateReconciliationResult:
    operation: Operation
    status: Literal["verified", "observed_unattributed", "unknown"]
    target_google_id: str
    observed_primary_email: str | None
    attempts: int
    correlation_id: str
    message: str


class UserUpdateAmbiguousError(GoogleWorkspaceError):
    def __init__(self, code: GoogleWorkspaceErrorCode, correlation_id: UUID):
        self.correlation_id = str(correlation_id)
        super().__init__(code)


class GoogleWorkspaceUserUpdateService:
    """Guard allowlisted profile updates and primary-email rename by immutable user ID."""

    def __init__(
        self,
        db: Session,
        client_factory: GoogleWorkspaceClientFactory,
        user_lookup: GoogleWorkspaceUserLookup,
        domains: GoogleWorkspaceDomains,
        admin_roles: GoogleWorkspaceAdminRoles,
    ) -> None:
        self.db = db
        self.client_factory = client_factory
        self.user_lookup = user_lookup
        self.domains = domains
        self.admin_roles = admin_roles

    @classmethod
    def from_settings(cls, db: Session) -> "GoogleWorkspaceUserUpdateService":
        factory = GoogleWorkspaceClientFactory.from_settings(db)
        lookup = GoogleWorkspaceUserLookup(factory)
        return cls(
            db,
            factory,
            lookup,
            GoogleWorkspaceDomains(db, factory, lookup),
            GoogleWorkspaceAdminRoles(db, factory, lookup),
        )

    def preview_profile(
        self,
        *,
        actor: User,
        organization_id: UUID,
        target_google_id: str,
        changes: Mapping[str, Any],
    ) -> ProfileUpdatePreview:
        normalized = self._normalize_changes(changes)
        organization, connector, target = self._resolve_target(
            actor, organization_id, target_google_id
        )
        acquire_mutation_claim_lock(self.db, organization_id, f"user:{target.id}")
        if conflicting_user_mutation_exists(
            self.db,
            organization_id=organization_id,
            target_google_id=target.id,
        ):
            raise GoogleWorkspaceError(
                GoogleWorkspaceErrorCode.GOOGLE_USER_UPDATE_CONFIRMATION_USED
            )
        raw = self._read_raw(actor, organization_id, target.id)
        payload, visible = self._build_profile_payload(raw, normalized, actor, organization_id)
        if not payload:
            raise GoogleWorkspaceError(GoogleWorkspaceErrorCode.GOOGLE_USER_UPDATE_UNCHANGED)
        confirmation, token, expires_at = self._issue(
            actor=actor,
            organization=organization,
            connector=connector,
            target=target,
            operation="profile_update",
            changes=normalized,
            changed_fields=sorted(payload),
            state_fingerprint=self._state_fingerprint(raw),
        )
        return ProfileUpdatePreview(
            target_google_id=target.id,
            primary_email=target.primary_email,
            changes=visible,
            confirmation_token=token,
            expires_at=expires_at,
            effect=(
                "Only the listed work-profile fields will change. Hidden personal and unrelated "
                "Google profile entries are preserved from an authoritative server-side read."
            ),
            correlation_id=str(confirmation.id),
        )

    def execute_profile(
        self,
        *,
        actor: User,
        organization_id: UUID,
        confirmation_token: str,
        changes: Mapping[str, Any],
    ) -> ProfileUpdateResult:
        normalized = self._normalize_changes(changes)
        digest = confirmation_token_digest(confirmation_token)
        confirmation = self._confirmation(
            actor, organization_id, "profile_update", confirmation_token, normalized
        )
        organization, connector, target = self._resolve_target(
            actor, organization_id, confirmation.target_google_id
        )
        raw = self._read_raw(actor, organization_id, target.id)
        payload, _ = self._build_profile_payload(raw, normalized, actor, organization_id)
        self._validate_bound_state(
            confirmation, organization, connector, target, raw, payload, token_digest=digest
        )
        self._consume(confirmation, confirmation_token)
        response = self._guarded_write(
            actor, organization_id, target.id, payload, confirmation, token_digest=digest
        )
        self._validate_response_identity(response, confirmation, token_digest=digest)
        if not self._profile_matches(response, normalized):
            self._status(confirmation.id, "unknown", digest)
            raise UserUpdateAmbiguousError(
                GoogleWorkspaceErrorCode.GOOGLE_API_ERROR, confirmation.id
            )
        self._status(confirmation.id, "succeeded", digest)
        return ProfileUpdateResult(
            target_google_id=target.id,
            primary_email=self._required_text(response.get("primaryEmail")),
            changed_fields=json.loads(confirmation.changed_fields),
            outcome="updated",
            message="The Google Workspace work profile was updated.",
        )

    def preview_rename(
        self,
        *,
        actor: User,
        organization_id: UUID,
        target_google_id: str,
        new_primary_email: str,
    ) -> RenamePreview:
        email = new_primary_email.strip().casefold()
        organization, connector, target = self._resolve_target(
            actor, organization_id, target_google_id
        )
        acquire_mutation_claim_lock(self.db, organization_id, f"user:{target.id}")
        acquire_mutation_claim_lock(self.db, organization_id, f"address:{email}")
        if conflicting_user_mutation_exists(
            self.db,
            organization_id=organization_id,
            target_google_id=target.id,
        ):
            raise GoogleWorkspaceError(
                GoogleWorkspaceErrorCode.GOOGLE_USER_UPDATE_CONFIRMATION_USED
            )
        if email == target.primary_email.casefold():
            raise GoogleWorkspaceError(GoogleWorkspaceErrorCode.GOOGLE_USER_UPDATE_UNCHANGED)
        domain = self._validated_domain(actor, organization_id, email)
        self._ensure_address_available(actor, organization_id, target.customer_id, email)
        raw = self._read_raw(actor, organization_id, target.id)
        confirmation, token, expires_at = self._issue(
            actor=actor,
            organization=organization,
            connector=connector,
            target=target,
            operation="primary_email_rename",
            changes={"new_primary_email": email},
            changed_fields=["primary_email"],
            state_fingerprint=self._state_fingerprint(raw),
            destination_email=email,
        )
        return RenamePreview(
            target_google_id=target.id,
            current_primary_email=target.primary_email,
            new_primary_email=email,
            destination_domain=domain,
            domain_verified=True,
            collision_check="no_directory_user_found",
            typed_confirmation=email,
            confirmation_token=token,
            expires_at=expires_at,
            effect=(
                "The primary sign-in address changes while the immutable user ID remains. Google "
                "normally retains the old address as an alias; propagation can take up to 10 "
                "minutes and external SSO, HR or ITSM integrations may require attention."
            ),
            correlation_id=str(confirmation.id),
        )

    def execute_rename(
        self,
        *,
        actor: User,
        organization_id: UUID,
        confirmation_token: str,
        new_primary_email: str,
        typed_confirmation: str,
    ) -> RenameResult:
        email = new_primary_email.strip().casefold()
        if typed_confirmation.strip().casefold() != email:
            raise GoogleWorkspaceError(
                GoogleWorkspaceErrorCode.GOOGLE_USER_RENAME_TYPED_CONFIRMATION_INVALID
            )
        changes = {"new_primary_email": email}
        digest = confirmation_token_digest(confirmation_token)
        confirmation = self._confirmation(
            actor, organization_id, "primary_email_rename", confirmation_token, changes
        )
        organization, connector, target = self._resolve_target(
            actor, organization_id, confirmation.target_google_id
        )
        self._validated_domain(actor, organization_id, email)
        self._ensure_address_available(actor, organization_id, target.customer_id, email)
        raw = self._read_raw(actor, organization_id, target.id)
        self._validate_bound_state(
            confirmation,
            organization,
            connector,
            target,
            raw,
            {"primaryEmail": email},
            token_digest=digest,
        )
        self._consume(confirmation, confirmation_token)
        response = self._guarded_write(
            actor,
            organization_id,
            target.id,
            {"primaryEmail": email},
            confirmation,
            token_digest=digest,
        )
        self._validate_response_identity(
            response, confirmation, expected_email=email, token_digest=digest
        )
        aliases = response.get("aliases")
        alias_observed = (
            any(
                isinstance(value, str)
                and value.casefold() == confirmation.expected_primary_email.casefold()
                for value in aliases
            )
            if isinstance(aliases, list)
            else None
        )
        self._status(confirmation.id, "succeeded", digest)
        return RenameResult(
            target_google_id=target.id,
            previous_primary_email=confirmation.expected_primary_email,
            primary_email=email,
            old_address_alias_observed=alias_observed,
            outcome="renamed",
            message=(
                "The primary email was renamed. Google service propagation may still be "
                "in progress."
            ),
        )

    def reconcile(
        self,
        *,
        actor: User,
        organization_id: UUID,
        confirmation_token: str,
        changes: Mapping[str, Any] | None,
        new_primary_email: str | None,
        poll_delays: Sequence[float] = RECONCILIATION_BACKOFF_SECONDS,
        max_wait_seconds: float = RECONCILIATION_MAX_WAIT_SECONDS,
        sleeper: Callable[[float], None] = time.sleep,
        monotonic: Callable[[], float] = time.monotonic,
    ) -> UserUpdateReconciliationResult:
        digest = confirmation_token_digest(confirmation_token)
        confirmation = self.db.scalar(
            select(GoogleWorkspaceUserUpdateConfirmation).where(
                GoogleWorkspaceUserUpdateConfirmation.token_digest == digest,
                GoogleWorkspaceUserUpdateConfirmation.organization_id == organization_id,
                GoogleWorkspaceUserUpdateConfirmation.actor_user_id == actor.id,
                GoogleWorkspaceUserUpdateConfirmation.operation.in_(USER_UPDATE_OPERATIONS),
            )
        )
        # An executing row inside its lease may belong to a live request and is never closed here.
        if confirmation is None or not confirmation_is_unresolved(
            confirmation.status, confirmation.consumed_at
        ):
            raise GoogleWorkspaceError(
                GoogleWorkspaceErrorCode.GOOGLE_USER_UPDATE_RECONCILIATION_NOT_AVAILABLE
            )
        supplied = (
            self._normalize_changes(changes or {})
            if confirmation.operation == "profile_update"
            else {"new_primary_email": (new_primary_email or "").strip().casefold()}
        )
        if self._changes_digest(supplied) != confirmation.requested_changes_digest:
            raise GoogleWorkspaceError(
                GoogleWorkspaceErrorCode.GOOGLE_USER_UPDATE_CONFIRMATION_INVALID
            )
        operation: Operation = confirmation.operation  # type: ignore[assignment]
        attempts = 0
        observed_email: str | None = None
        for attempt in BoundedReconciliationWindow(
            poll_delays=poll_delays,
            max_wait_seconds=max_wait_seconds,
            sleeper=sleeper,
            monotonic=monotonic,
        ).attempts():
            attempts = attempt.number
            raw = self._read_raw(
                actor,
                organization_id,
                confirmation.target_google_id,
                timeout=attempt.request_timeout_seconds,
            )
            if raw.get("customerId") != confirmation.google_customer_id:
                raise GoogleWorkspaceError(GoogleWorkspaceErrorCode.GOOGLE_TENANT_MISMATCH)
            observed_email = self._required_text(raw.get("primaryEmail"))
            matches = (
                self._profile_matches(raw, supplied)
                if operation == "profile_update"
                else observed_email.casefold() == supplied["new_primary_email"]
            )
            if matches:
                # Compare-and-set on this attempt; without it the user would stay locked for
                # every other workflow after a successful observation.
                if not conclude_unresolved_confirmation(
                    self.db,
                    GoogleWorkspaceUserUpdateConfirmation,
                    confirmation.id,
                    "reconciled",
                    token_digest=digest,
                ):
                    raise GoogleWorkspaceError(
                        GoogleWorkspaceErrorCode.GOOGLE_USER_UPDATE_RECONCILIATION_NOT_AVAILABLE
                    )
                return UserUpdateReconciliationResult(
                    operation=operation,
                    status="observed_unattributed",
                    target_google_id=confirmation.target_google_id,
                    observed_primary_email=observed_email,
                    attempts=attempts,
                    correlation_id=str(confirmation.id),
                    message=(
                        "The approved state is visible, but the timed-out write cannot be "
                        "conclusively attributed to WGASuite. Do not retry automatically."
                    ),
                )
        return UserUpdateReconciliationResult(
            operation=operation,
            status="unknown",
            target_google_id=confirmation.target_google_id,
            observed_primary_email=observed_email,
            attempts=attempts,
            correlation_id=str(confirmation.id),
            message="The approved state was not verified. Do not retry automatically.",
        )

    def _resolve_target(
        self, actor: User, organization_id: UUID, target_google_id: str
    ) -> tuple[Organization, ConnectorConfig, GoogleWorkspaceUserLookupResult]:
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
        target = self.user_lookup.lookup_by_id(
            actor=actor, organization_id=organization_id, user_id=target_google_id
        )
        administrator = self.user_lookup.lookup(
            actor=actor,
            organization_id=organization_id,
            email=connector.admin_subject_email,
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
            or target.is_super_admin is not False
            or target.is_delegated_admin is not False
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
        role_inventory = self.admin_roles.list_user_assignments(
            actor=actor, organization_id=organization_id, user_id=target.id
        )
        if role_inventory.assignments:
            raise GoogleWorkspaceError(GoogleWorkspaceErrorCode.GOOGLE_USER_ADMIN_PROTECTED)
        return organization, connector, target

    def resolve_mutable_target(
        self, actor: User, organization_id: UUID, target_google_id: str
    ) -> tuple[Organization, ConnectorConfig, GoogleWorkspaceUserLookupResult]:
        """Apply the shared protected-standard-user policy for another guarded workflow."""

        return self._resolve_target(actor, organization_id, target_google_id)

    def _read_raw(
        self, actor: User, organization_id: UUID, user_id: str, *, timeout: float | None = None
    ) -> dict[str, Any]:
        client: Any | None = None
        try:
            kwargs: dict[str, Any] = {
                "actor": actor,
                "organization_id": organization_id,
                "scopes": (DIRECTORY_USER_READONLY_SCOPE,),
            }
            if timeout is not None:
                kwargs["request_timeout_seconds"] = timeout
            client = self.client_factory.for_directory_users(**kwargs)
            response = (
                client.users()
                .get(
                    userKey=user_id,
                    projection="full",
                    viewType="admin_view",
                    fields=RAW_USER_FIELDS,
                )
                .execute(num_retries=0)
            )
            if not isinstance(response, dict) or response.get("id") != user_id:
                raise GoogleWorkspaceError(GoogleWorkspaceErrorCode.GOOGLE_USER_LOOKUP_MISMATCH)
            self.client_factory.assert_verified_customer_id(
                organization_id=organization_id,
                observed_customer_id=self._required_text(response.get("customerId")),
            )
            return response
        except GoogleWorkspaceError:
            raise
        except Exception as error:
            raise map_google_api_error(error) from None
        finally:
            self._close(client, organization_id)

    def _build_profile_payload(
        self,
        raw: dict[str, Any],
        changes: Mapping[str, Any],
        actor: User,
        organization_id: UUID,
    ) -> tuple[dict[str, Any], list[ProfileFieldChange]]:
        payload: dict[str, Any] = {}
        visible: list[ProfileFieldChange] = []
        name = self._dict(raw.get("name"))
        for field, google_field in (("given_name", "givenName"), ("family_name", "familyName")):
            if field not in changes:
                continue
            current = self._optional_text(name.get(google_field))
            proposed = changes[field]
            if current != proposed:
                updated_name = deepcopy(name)
                updated_name[google_field] = proposed
                payload["name"] = updated_name
                visible.append(ProfileFieldChange(field, current, proposed, False))

        organization_fields = {
            "job_title": "title",
            "department": "department",
            "organization_name": "name",
            "work_location": "location",
        }
        requested_org_fields = [field for field in organization_fields if field in changes]
        if requested_org_fields:
            organizations = self._record_list(raw.get("organizations"))
            selected_index = self._select_single_record(organizations, "primary")
            selected = (
                deepcopy(organizations[selected_index])
                if selected_index is not None
                else {"primary": True}
            )
            changed = False
            for field in requested_org_fields:
                google_field = organization_fields[field]
                current = self._optional_text(selected.get(google_field))
                proposed = changes[field]
                if current != proposed:
                    changed = True
                    if proposed is None:
                        selected.pop(google_field, None)
                    else:
                        selected[google_field] = proposed
                    visible.append(ProfileFieldChange(field, current, proposed, proposed is None))
            if changed:
                if selected_index is None:
                    organizations.append(selected)
                else:
                    organizations[selected_index] = selected
                payload["organizations"] = organizations

        if "manager_email" in changes:
            relations = self._record_list(raw.get("relations"))
            manager_indices = [
                index
                for index, value in enumerate(relations)
                if str(value.get("type", "")).casefold() == "manager"
            ]
            if len(manager_indices) > 1:
                raise GoogleWorkspaceError(
                    GoogleWorkspaceErrorCode.GOOGLE_USER_UPDATE_AMBIGUOUS_PROFILE
                )
            current = (
                self._optional_text(relations[manager_indices[0]].get("value"))
                if manager_indices
                else None
            )
            proposed = changes["manager_email"]
            if proposed is not None:
                manager = self.user_lookup.lookup(
                    actor=actor, organization_id=organization_id, email=proposed
                )
                if manager.id == raw.get("id"):
                    raise GoogleWorkspaceError(
                        GoogleWorkspaceErrorCode.GOOGLE_USER_UPDATE_INPUT_INVALID
                    )
                proposed = manager.primary_email.casefold()
            if (current.casefold() if current else None) != proposed:
                if manager_indices:
                    if proposed is None:
                        relations.pop(manager_indices[0])
                    else:
                        relations[manager_indices[0]]["value"] = proposed
                elif proposed is not None:
                    relations.append({"type": "manager", "value": proposed})
                payload["relations"] = relations
                visible.append(
                    ProfileFieldChange("manager_email", current, proposed, proposed is None)
                )

        for field, google_field, value_field in (
            ("work_phones", "phones", "value"),
            ("work_emails", "emails", "address"),
        ):
            if field not in changes:
                continue
            records = self._record_list(raw.get(google_field))
            selected = [
                value
                for value in records
                if str(value.get("type", "")).casefold() == "work"
                and not (google_field == "emails" and value.get("primary") is True)
            ]
            current_values = [self._required_text(value.get(value_field)) for value in selected]
            proposed_values = list(changes[field])
            if google_field == "emails":
                primary = self._required_text(raw.get("primaryEmail")).casefold()
                if any(value.casefold() == primary for value in proposed_values):
                    raise GoogleWorkspaceError(
                        GoogleWorkspaceErrorCode.GOOGLE_USER_UPDATE_INPUT_INVALID
                    )
            if current_values != proposed_values:
                iterator = iter(proposed_values)
                rebuilt: list[dict[str, Any]] = []
                selected_position = 0
                for value in records:
                    is_selected = str(value.get("type", "")).casefold() == "work" and not (
                        google_field == "emails" and value.get("primary") is True
                    )
                    if not is_selected:
                        rebuilt.append(value)
                        continue
                    try:
                        replacement = next(iterator)
                    except StopIteration:
                        continue
                    copied = deepcopy(selected[selected_position])
                    copied[value_field] = replacement
                    rebuilt.append(copied)
                    selected_position += 1
                for replacement in iterator:
                    rebuilt.append({"type": "work", value_field: replacement})
                payload[google_field] = rebuilt
                visible.append(
                    ProfileFieldChange(field, current_values, proposed_values, not proposed_values)
                )
        return payload, visible

    @staticmethod
    def _select_single_record(records: list[dict[str, Any]], marker: str) -> int | None:
        primary = [index for index, value in enumerate(records) if value.get(marker) is True]
        if len(primary) > 1 or (not primary and len(records) > 1):
            raise GoogleWorkspaceError(
                GoogleWorkspaceErrorCode.GOOGLE_USER_UPDATE_AMBIGUOUS_PROFILE
            )
        return primary[0] if primary else (0 if len(records) == 1 else None)

    def _issue(
        self,
        *,
        actor: User,
        organization: Organization,
        connector: ConnectorConfig,
        target: GoogleWorkspaceUserLookupResult,
        operation: Operation,
        changes: Mapping[str, Any],
        changed_fields: list[str],
        state_fingerprint: str,
        destination_email: str | None = None,
    ) -> tuple[GoogleWorkspaceUserUpdateConfirmation, str, datetime]:
        existing = self.db.scalar(
            select(GoogleWorkspaceUserUpdateConfirmation).where(
                GoogleWorkspaceUserUpdateConfirmation.organization_id == organization.id,
                GoogleWorkspaceUserUpdateConfirmation.target_google_id == target.id,
            )
        )
        if existing and self._blocks(existing):
            raise GoogleWorkspaceError(
                GoogleWorkspaceErrorCode.GOOGLE_USER_UPDATE_CONFIRMATION_USED
            )
        if destination_email:
            create_claim = self.db.scalar(
                select(GoogleWorkspaceUserCreationConfirmation).where(
                    GoogleWorkspaceUserCreationConfirmation.organization_id == organization.id,
                    GoogleWorkspaceUserCreationConfirmation.target_email_key == destination_email,
                )
            )
            if (
                create_claim
                and (
                    confirmation_claim_is_active(create_claim.status, create_claim.expires_at)
                    or GoogleWorkspaceUserCreationService._confirmation_blocks_new_preview(
                        create_claim
                    )
                )
            ) or group_alias_claim_exists(
                self.db, organization_id=organization.id, address=destination_email
            ):
                raise GoogleWorkspaceError(
                    GoogleWorkspaceErrorCode.GOOGLE_USER_RENAME_ADDRESS_CONFLICT
                )
        grant = issue_confirmation()
        values = {
            "customer_id": organization.customer_id,
            "connector_config_id": connector.id,
            "connector_config_revision": connector.connection_config_revision,
            "actor_user_id": actor.id,
            "google_customer_id": target.customer_id,
            "expected_primary_email": target.primary_email,
            "destination_email_key": destination_email,
            "operation": operation,
            "changed_fields": json.dumps(changed_fields, separators=(",", ":")),
            "requested_changes_digest": self._changes_digest(changes),
            "state_fingerprint": state_fingerprint,
            "token_digest": grant.token_digest,
            "status": "pending",
            "expires_at": grant.expires_at,
            "consumed_at": None,
        }
        try:
            if existing is None:
                existing = GoogleWorkspaceUserUpdateConfirmation(
                    organization_id=organization.id,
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
                GoogleWorkspaceErrorCode.GOOGLE_USER_UPDATE_CONFIRMATION_USED
            ) from None
        return existing, grant.token, grant.expires_at

    def _confirmation(
        self,
        actor: User,
        organization_id: UUID,
        operation: Operation,
        token: str,
        changes: Mapping[str, Any],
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
        if confirmation is None or confirmation.requested_changes_digest != self._changes_digest(
            changes
        ):
            raise GoogleWorkspaceError(
                GoogleWorkspaceErrorCode.GOOGLE_USER_UPDATE_CONFIRMATION_INVALID
            )
        if confirmation.status != "pending":
            raise GoogleWorkspaceError(
                GoogleWorkspaceErrorCode.GOOGLE_USER_UPDATE_CONFIRMATION_USED
            )
        if confirmation_is_expired(confirmation.expires_at):
            self._status(confirmation.id, "expired", confirmation_token_digest(token))
            raise GoogleWorkspaceError(
                GoogleWorkspaceErrorCode.GOOGLE_USER_UPDATE_CONFIRMATION_EXPIRED
            )
        return confirmation

    def _validate_bound_state(
        self,
        confirmation: GoogleWorkspaceUserUpdateConfirmation,
        organization: Organization,
        connector: ConnectorConfig,
        target: GoogleWorkspaceUserLookupResult,
        raw: dict[str, Any],
        payload: Mapping[str, Any],
        *,
        token_digest: str,
    ) -> None:
        if (
            organization.customer_id != confirmation.customer_id
            or connector.id != confirmation.connector_config_id
            or connector.connection_config_revision != confirmation.connector_config_revision
            or target.id != confirmation.target_google_id
            or target.customer_id != confirmation.google_customer_id
            or target.primary_email.casefold() != confirmation.expected_primary_email.casefold()
            or self._state_fingerprint(raw) != confirmation.state_fingerprint
            or not payload
        ):
            self._status(confirmation.id, "rejected", token_digest)
            raise GoogleWorkspaceError(GoogleWorkspaceErrorCode.GOOGLE_USER_UPDATE_STATE_CHANGED)

    def _consume(self, confirmation: GoogleWorkspaceUserUpdateConfirmation, token: str) -> None:
        if not consume_confirmation(
            self.db,
            GoogleWorkspaceUserUpdateConfirmation,
            confirmation_id=confirmation.id,
            token_digest=confirmation_token_digest(token),
        ):
            raise GoogleWorkspaceError(
                GoogleWorkspaceErrorCode.GOOGLE_USER_UPDATE_CONFIRMATION_USED
            )

    def _write(
        self, actor: User, organization_id: UUID, user_id: str, payload: Mapping[str, Any]
    ) -> dict[str, Any]:
        client: Any | None = None
        try:
            client = self.client_factory.for_directory_users(
                actor=actor,
                organization_id=organization_id,
                scopes=(DIRECTORY_USER_WRITE_SCOPE,),
            )
            response = (
                client.users()
                .update(userKey=user_id, body=dict(payload), fields=RAW_USER_FIELDS)
                .execute(num_retries=0)
            )
            if not isinstance(response, dict):
                raise UserUpdateAmbiguousError(
                    GoogleWorkspaceErrorCode.GOOGLE_API_ERROR, UUID(int=0)
                )
            return response
        except UserUpdateAmbiguousError:
            raise
        except GoogleWorkspaceError as error:
            raise error
        except Exception as error:
            raise map_google_api_error(error) from None
        finally:
            self._close(client, organization_id)

    def _guarded_write(
        self,
        actor: User,
        organization_id: UUID,
        user_id: str,
        payload: Mapping[str, Any],
        confirmation: GoogleWorkspaceUserUpdateConfirmation,
        *,
        token_digest: str,
    ) -> dict[str, Any]:
        try:
            return self._write(actor, organization_id, user_id, payload)
        except GoogleWorkspaceError as error:
            if is_ambiguous_mutation_error(error) or isinstance(error, UserUpdateAmbiguousError):
                self._status(confirmation.id, "unknown", token_digest)
                raise UserUpdateAmbiguousError(error.code, confirmation.id) from None
            self._status(confirmation.id, "failed", token_digest)
            raise

    def _validate_response_identity(
        self,
        response: dict[str, Any],
        confirmation: GoogleWorkspaceUserUpdateConfirmation,
        *,
        expected_email: str | None = None,
        token_digest: str,
    ) -> None:
        if (
            response.get("id") != confirmation.target_google_id
            or response.get("customerId") != confirmation.google_customer_id
            or self._required_text(response.get("primaryEmail")).casefold()
            != (expected_email or confirmation.expected_primary_email).casefold()
        ):
            self._status(confirmation.id, "unknown", token_digest)
            raise UserUpdateAmbiguousError(
                GoogleWorkspaceErrorCode.GOOGLE_API_ERROR, confirmation.id
            )

    def _validated_domain(self, actor: User, organization_id: UUID, email: str) -> str:
        domain = email.rsplit("@", 1)[-1]
        inventory = self.domains.list_inventory(actor=actor, organization_id=organization_id)
        match = next((item for item in inventory.domains if item.name.casefold() == domain), None)
        if (
            match is None
            or match.verified is not True
            or match.kind not in {"primary", "secondary"}
        ):
            raise GoogleWorkspaceError(GoogleWorkspaceErrorCode.GOOGLE_USER_RENAME_DOMAIN_INVALID)
        return match.name

    def _ensure_address_available(
        self, actor: User, organization_id: UUID, customer_id: str, email: str
    ) -> None:
        creation = GoogleWorkspaceUserCreationService(
            self.db,
            self.client_factory,
            self.user_lookup,
            self.domains,
            orgunits=None,  # type: ignore[arg-type]
        )
        try:
            creation._ensure_address_available(actor, organization_id, customer_id, email)
        except GoogleWorkspaceError as error:
            if error.code in {
                GoogleWorkspaceErrorCode.GOOGLE_USER_CREATE_ADDRESS_CONFLICT,
                GoogleWorkspaceErrorCode.GOOGLE_USER_CREATE_DELETED_CONFLICT,
            }:
                raise GoogleWorkspaceError(
                    GoogleWorkspaceErrorCode.GOOGLE_USER_RENAME_ADDRESS_CONFLICT
                ) from None
            raise

    @staticmethod
    def _normalize_changes(changes: Mapping[str, Any]) -> dict[str, Any]:
        allowed = {
            "given_name",
            "family_name",
            "job_title",
            "department",
            "organization_name",
            "work_location",
            "manager_email",
            "work_phones",
            "work_emails",
        }
        if not changes or set(changes) - allowed:
            raise GoogleWorkspaceError(GoogleWorkspaceErrorCode.GOOGLE_USER_UPDATE_INPUT_INVALID)
        normalized: dict[str, Any] = {}
        for field, value in changes.items():
            if field in {"work_phones", "work_emails"}:
                normalized[field] = list(value or [])
            elif field in {"given_name", "family_name"}:
                if not isinstance(value, str) or not value.strip():
                    raise GoogleWorkspaceError(
                        GoogleWorkspaceErrorCode.GOOGLE_USER_UPDATE_INPUT_INVALID
                    )
                normalized[field] = value.strip()
            else:
                normalized[field] = (
                    value.strip() if isinstance(value, str) and value.strip() else None
                )
                if field == "manager_email" and normalized[field]:
                    normalized[field] = normalized[field].casefold()
        return normalized

    @classmethod
    def _profile_matches(cls, raw: Mapping[str, Any], changes: Mapping[str, Any]) -> bool:
        try:
            name = cls._dict(raw.get("name"))
            scalar = {"given_name": "givenName", "family_name": "familyName"}
            for field, google_field in scalar.items():
                if (
                    field in changes
                    and cls._optional_text(name.get(google_field)) != changes[field]
                ):
                    return False
            org_fields = {
                "job_title": "title",
                "department": "department",
                "organization_name": "name",
                "work_location": "location",
            }
            if any(field in changes for field in org_fields):
                organizations = cls._record_list(raw.get("organizations"))
                index = cls._select_single_record(organizations, "primary")
                selected = organizations[index] if index is not None else {}
                for field, google_field in org_fields.items():
                    if (
                        field in changes
                        and cls._optional_text(selected.get(google_field)) != changes[field]
                    ):
                        return False
            if "manager_email" in changes:
                managers = [
                    value
                    for value in cls._record_list(raw.get("relations"))
                    if str(value.get("type", "")).casefold() == "manager"
                ]
                observed = (
                    cls._optional_text(managers[0].get("value")) if len(managers) == 1 else None
                )
                if (observed.casefold() if observed else None) != changes["manager_email"]:
                    return False
            for field, google_field, value_field in (
                ("work_phones", "phones", "value"),
                ("work_emails", "emails", "address"),
            ):
                if field not in changes:
                    continue
                observed = [
                    cls._required_text(value.get(value_field))
                    for value in cls._record_list(raw.get(google_field))
                    if str(value.get("type", "")).casefold() == "work"
                    and not (google_field == "emails" and value.get("primary") is True)
                ]
                if observed != list(changes[field]):
                    return False
            return True
        except GoogleWorkspaceError:
            return False

    @staticmethod
    def _changes_digest(changes: Mapping[str, Any]) -> str:
        encoded = json.dumps(changes, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
        return hashlib.sha256(encoded.encode()).hexdigest()

    @classmethod
    def _state_fingerprint(cls, raw: Mapping[str, Any]) -> str:
        state = {
            key: raw.get(key)
            for key in (
                "id",
                "primaryEmail",
                "customerId",
                "name",
                "aliases",
                "nonEditableAliases",
                "suspended",
                "archived",
                "isAdmin",
                "isDelegatedAdmin",
                "isGuestUser",
                "deletionTime",
                "organizations",
                "relations",
                "phones",
                "emails",
            )
        }
        return cls._changes_digest(state)

    @staticmethod
    def _dict(value: Any) -> dict[str, Any]:
        if value is None:
            return {}
        if not isinstance(value, dict):
            raise GoogleWorkspaceError(GoogleWorkspaceErrorCode.GOOGLE_API_ERROR)
        return deepcopy(value)

    @staticmethod
    def _record_list(value: Any) -> list[dict[str, Any]]:
        if value is None:
            return []
        if not isinstance(value, list) or any(not isinstance(item, dict) for item in value):
            raise GoogleWorkspaceError(GoogleWorkspaceErrorCode.GOOGLE_API_ERROR)
        return deepcopy(value)

    @staticmethod
    def _required_text(value: Any) -> str:
        if not isinstance(value, str) or not value.strip():
            raise GoogleWorkspaceError(GoogleWorkspaceErrorCode.GOOGLE_API_ERROR)
        return value.strip()

    @staticmethod
    def _optional_text(value: Any) -> str | None:
        return value.strip() if isinstance(value, str) and value.strip() else None

    @staticmethod
    def _blocks(confirmation: GoogleWorkspaceUserUpdateConfirmation) -> bool:
        if confirmation.status in {"executing", "unknown"}:
            return True
        return confirmation_blocks_new_preview(confirmation.status, confirmation.expires_at)

    def _status(self, confirmation_id: UUID, status: str, token_digest: str) -> bool:
        return set_confirmation_status(
            self.db,
            GoogleWorkspaceUserUpdateConfirmation,
            confirmation_id,
            status,  # type: ignore[arg-type]
            token_digest=token_digest,
        )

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
                    "Closing Directory user-update client failed organization_id=%s",
                    organization_id,
                )
