"""Guarded inventory, add and remove of editable Google Workspace group aliases.

The workflow mirrors the DIR-001.2 user-alias lifecycle: every preview binds a digest-only,
five-minute, single-use confirmation to the actor's exact session, the organization, customer,
connector id and connection revision, the immutable group id and the observed alias state.
Execution re-validates the local bindings before any Google request, re-reads the authoritative
group and alias inventory, then sends exactly one ``groups.aliases`` insert or delete with
client retries disabled.
"""

from __future__ import annotations

import hashlib
import json
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Literal
from uuid import UUID

from googleapiclient.errors import HttpError
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.api.deps import user_can_admin_customer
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
from app.models import (
    ConnectorConfig,
    GoogleWorkspaceGroupAliasConfirmation,
    GoogleWorkspaceUserCreationConfirmation,
    GoogleWorkspaceUserUpdateConfirmation,
    Organization,
    User,
)
from app.services.google_workspace_address_claims import (
    close_directory_client,
    eligible_alias_domains,
    ensure_no_deleted_user_reserves_address,
    group_alias_claim_exists,
    normalize_alias_address,
)
from app.services.google_workspace_domains import GoogleWorkspaceDomains
from app.services.google_workspace_groups import (
    GROUP_FIELDS,
    GROUP_LIST_FIELDS,
    GoogleWorkspaceGroup,
    GoogleWorkspaceGroupsService,
)
from app.services.google_workspace_mutation_safety import (
    CONFIRMATION_LIFETIME,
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
    is_ambiguous_mutation_error,
    issue_confirmation,
    reissue_confirmation,
    set_confirmation_status,
    transition_confirmation_status,
)
from app.services.google_workspace_user_lookup import GoogleWorkspaceUserLookup

GroupAliasOperation = Literal["group_alias_add", "group_alias_remove"]
GROUP_ALIAS_OPERATIONS: tuple[GroupAliasOperation, ...] = ("group_alias_add", "group_alias_remove")
GROUP_ALIAS_LIMIT = 30
GROUP_ALIAS_LIST_FIELDS = "etag,aliases(id,primaryEmail,alias,etag)"
GROUP_ALIAS_RESOURCE_FIELDS = "id,primaryEmail,alias,etag"
# Pre-write checks that prove the approved change is no longer eligible. Any other error during
# those checks (timeouts, network, 5xx, rate limits) leaves the confirmation pending for a retry.
GROUP_ALIAS_INELIGIBLE_CODES = frozenset(
    {
        GoogleWorkspaceErrorCode.GOOGLE_GROUP_ALIAS_QUOTA_EXCEEDED,
        GoogleWorkspaceErrorCode.GOOGLE_GROUP_ALIAS_DOMAIN_INVALID,
        GoogleWorkspaceErrorCode.GOOGLE_GROUP_ALIAS_ADDRESS_CONFLICT,
        GoogleWorkspaceErrorCode.GOOGLE_GROUP_ALIAS_ALREADY_EXISTS,
        GoogleWorkspaceErrorCode.GOOGLE_GROUP_ALIAS_DELETED_CONFLICT,
        GoogleWorkspaceErrorCode.GOOGLE_GROUP_ALIAS_STATE_CHANGED,
    }
)
UNRESOLVED_STATUSES = ("unknown", "executing")
# An executing row younger than this may still have its single write in flight.
STALE_EXECUTING_AFTER = CONFIRMATION_LIFETIME


@dataclass(frozen=True)
class GroupAliasInventory:
    group_google_id: str
    primary_email: str
    name: str
    editable_aliases: list[str]
    non_editable_aliases: list[str]
    eligible_domains: list[str]
    alias_limit: int = GROUP_ALIAS_LIMIT
    inventory_status: Literal["available"] = "available"


@dataclass(frozen=True)
class GroupAliasPreview:
    operation: GroupAliasOperation
    group_google_id: str
    primary_email: str
    alias: str
    editable_alias_count: int
    alias_limit: int
    typed_confirmation: str
    confirmation_token: str
    expires_at: datetime
    effect: str


@dataclass(frozen=True)
class GroupAliasMutationResult:
    operation: GroupAliasOperation
    group_google_id: str
    primary_email: str
    alias: str
    outcome: Literal["added", "removed"]
    message: str


@dataclass(frozen=True)
class GroupAliasReconciliationResult:
    operation: GroupAliasOperation
    status: Literal["observed_unattributed", "observed_not_applied", "unknown"]
    group_google_id: str
    alias: str
    alias_present: bool | None
    attempts: int
    correlation_id: str
    message: str


class GroupAliasAmbiguousError(GoogleWorkspaceError):
    def __init__(self, code: GoogleWorkspaceErrorCode, correlation_id: UUID):
        self.correlation_id = str(correlation_id)
        super().__init__(code)


class GoogleWorkspaceGroupAliasService:
    """Inventory and mutate one verified group's editable aliases, nothing else."""

    def __init__(
        self,
        db: Session,
        client_factory: GoogleWorkspaceClientFactory,
        groups_service: GoogleWorkspaceGroupsService,
        user_lookup: GoogleWorkspaceUserLookup,
        domains: GoogleWorkspaceDomains,
    ) -> None:
        self.db = db
        self.client_factory = client_factory
        self.groups_service = groups_service
        self.user_lookup = user_lookup
        self.domains = domains

    @classmethod
    def from_settings(cls, db: Session) -> GoogleWorkspaceGroupAliasService:
        factory = GoogleWorkspaceClientFactory.from_settings(db)
        lookup = GoogleWorkspaceUserLookup(factory)
        return cls(
            db,
            factory,
            GoogleWorkspaceGroupsService(db, factory, lookup),
            lookup,
            GoogleWorkspaceDomains(db, factory, lookup),
        )

    # Public workflow ------------------------------------------------------------------------

    def inventory(
        self, *, actor: User, organization_id: UUID, group_google_id: str
    ) -> GroupAliasInventory:
        _, _, group = self._resolve_target(actor, organization_id, group_google_id)
        editable = self._read_editable_aliases(actor, organization_id, group)
        return GroupAliasInventory(
            group_google_id=group.id,
            primary_email=group.primary_email,
            name=group.name,
            editable_aliases=editable,
            non_editable_aliases=sorted({value.casefold() for value in group.non_editable_aliases}),
            eligible_domains=eligible_alias_domains(
                self.domains, actor=actor, organization_id=organization_id
            ),
        )

    def preview_add(
        self,
        *,
        actor: User,
        organization_id: UUID,
        group_google_id: str,
        alias: str,
        session_binding: str,
    ) -> GroupAliasPreview:
        return self._preview(
            actor=actor,
            organization_id=organization_id,
            group_google_id=group_google_id,
            alias=alias,
            session_binding=session_binding,
            operation="group_alias_add",
        )

    def preview_remove(
        self,
        *,
        actor: User,
        organization_id: UUID,
        group_google_id: str,
        alias: str,
        session_binding: str,
    ) -> GroupAliasPreview:
        return self._preview(
            actor=actor,
            organization_id=organization_id,
            group_google_id=group_google_id,
            alias=alias,
            session_binding=session_binding,
            operation="group_alias_remove",
        )

    def execute(
        self,
        *,
        actor: User,
        organization_id: UUID,
        operation: GroupAliasOperation,
        confirmation_token: str,
        alias: str,
        typed_confirmation: str,
        session_binding: str,
    ) -> GroupAliasMutationResult:
        normalized = self._normalize(alias)
        if typed_confirmation.strip().casefold() != normalized:
            raise GoogleWorkspaceError(
                GoogleWorkspaceErrorCode.GOOGLE_GROUP_ALIAS_TYPED_CONFIRMATION_INVALID
            )
        # Every transition of this request is bound to the attempt its token belongs to.
        digest = confirmation_token_digest(confirmation_token)
        confirmation = self._confirmation(
            actor, organization_id, operation, confirmation_token, normalized
        )
        # Local bindings (tenant, connector id/revision, session) are re-validated from the
        # database before any Google client is constructed.
        organization, connector = self._local_context(actor, organization_id)
        self._validate_local_bindings(
            confirmation, organization, connector, session_binding, digest
        )
        organization, connector, group = self._resolve_target(
            actor, organization_id, confirmation.group_google_id
        )
        editable = self._read_editable_aliases(actor, organization_id, group)
        try:
            if operation == "group_alias_add":
                if len(editable) >= GROUP_ALIAS_LIMIT:
                    raise GoogleWorkspaceError(
                        GoogleWorkspaceErrorCode.GOOGLE_GROUP_ALIAS_QUOTA_EXCEEDED
                    )
                self._validate_domain(actor, organization_id, normalized)
                self._ensure_address_available(actor, organization_id, connector, group, normalized)
            elif normalized not in editable:
                raise GoogleWorkspaceError(
                    GoogleWorkspaceErrorCode.GOOGLE_GROUP_ALIAS_STATE_CHANGED
                )
        except GoogleWorkspaceError as error:
            # Only a proven eligibility change consumes the approval. Transient read failures
            # leave it pending so the operator can retry within its lifetime.
            if error.code in GROUP_ALIAS_INELIGIBLE_CODES:
                self._status(confirmation.id, "rejected", digest)
            raise
        self._validate_bound_state(
            confirmation,
            organization,
            connector,
            group,
            editable,
            normalized,
            session_binding,
            digest,
        )
        self._consume(confirmation, confirmation_token)
        confirmation_id = confirmation.id
        try:
            write_response = self._write(actor, organization_id, group.id, normalized, operation)
        except GoogleWorkspaceError as error:
            ambiguous = is_ambiguous_mutation_error(error)
            self._status(confirmation_id, "unknown" if ambiguous else "failed", digest)
            if ambiguous:
                raise GroupAliasAmbiguousError(error.code, confirmation_id) from None
            raise
        expected_present = operation == "group_alias_add"
        try:
            if expected_present and (
                not isinstance(write_response, dict)
                or write_response.get("id") != group.id
                or not isinstance(write_response.get("alias"), str)
                or write_response["alias"].casefold() != normalized
            ):
                raise GoogleWorkspaceError(GoogleWorkspaceErrorCode.GOOGLE_API_ERROR)
            observed = self._read_editable_aliases(
                actor, organization_id, group, verify_projection=False
            )
        except GoogleWorkspaceError:
            self._status(confirmation_id, "unknown", digest)
            raise GroupAliasAmbiguousError(
                GoogleWorkspaceErrorCode.GOOGLE_API_ERROR, confirmation_id
            ) from None
        if (normalized in observed) != expected_present:
            self._status(confirmation_id, "unknown", digest)
            raise GroupAliasAmbiguousError(
                GoogleWorkspaceErrorCode.GOOGLE_API_ERROR, confirmation_id
            )
        self._status(confirmation_id, "succeeded", digest)
        return GroupAliasMutationResult(
            operation=operation,
            group_google_id=group.id,
            primary_email=group.primary_email,
            alias=normalized,
            outcome="added" if expected_present else "removed",
            message=(
                "The editable group alias was added. Mail delivery can take up to 24 hours."
                if expected_present
                else (
                    "The editable group alias was removed. Removal can take up to 24 hours "
                    "to propagate."
                )
            ),
        )

    def reconcile(
        self,
        *,
        actor: User,
        organization_id: UUID,
        confirmation_token: str,
        alias: str,
        poll_delays: Sequence[float] = RECONCILIATION_BACKOFF_SECONDS,
        max_wait_seconds: float = RECONCILIATION_MAX_WAIT_SECONDS,
        sleeper: Callable[[float], None] = time.sleep,
        monotonic: Callable[[], float] = time.monotonic,
    ) -> GroupAliasReconciliationResult:
        normalized = self._normalize(alias)
        confirmation = self.db.scalar(
            select(GoogleWorkspaceGroupAliasConfirmation).where(
                GoogleWorkspaceGroupAliasConfirmation.token_digest
                == confirmation_token_digest(confirmation_token),
                GoogleWorkspaceGroupAliasConfirmation.organization_id == organization_id,
                GoogleWorkspaceGroupAliasConfirmation.actor_user_id == actor.id,
                GoogleWorkspaceGroupAliasConfirmation.operation.in_(GROUP_ALIAS_OPERATIONS),
            )
        )
        if (
            confirmation is None
            or confirmation.status not in UNRESOLVED_STATUSES
            or confirmation.alias_key != normalized
        ):
            raise GoogleWorkspaceError(
                GoogleWorkspaceErrorCode.GOOGLE_GROUP_ALIAS_RECONCILIATION_NOT_AVAILABLE
            )
        # Bind the conclusion to the attempt this reconcile read and checked.
        digest = confirmation.token_digest
        # Authorize (and verify the tenant) before revealing whether the window expired.
        _, _, group = self._resolve_target(actor, organization_id, confirmation.group_google_id)
        if confirmation_is_expired(confirmation.expires_at):
            raise GoogleWorkspaceError(
                GoogleWorkspaceErrorCode.GOOGLE_GROUP_ALIAS_RECONCILIATION_EXPIRED
            )
        expected = confirmation.operation == "group_alias_add"
        attempts = 0
        observed: bool | None = None
        for attempt in BoundedReconciliationWindow(
            poll_delays=poll_delays,
            max_wait_seconds=max_wait_seconds,
            sleeper=sleeper,
            monotonic=monotonic,
        ).attempts():
            attempts = attempt.number
            try:
                aliases = self._read_editable_aliases(
                    actor,
                    organization_id,
                    group,
                    timeout=attempt.request_timeout_seconds,
                    verify_projection=False,
                )
            except GoogleWorkspaceError as error:
                if error.retryable:
                    continue
                raise
            observed = normalized in aliases
            if observed == expected:
                return self._conclude(
                    confirmation, digest, group.id, normalized, observed, attempts
                )
        if observed is not None and self._write_settled(confirmation):
            # The bounded window ended with a successful read that still shows the opposite
            # state: the uncertain write is concluded as not applied, releasing the group.
            return self._conclude(confirmation, digest, group.id, normalized, observed, attempts)
        return GroupAliasReconciliationResult(
            operation=confirmation.operation,  # type: ignore[arg-type]
            status="unknown",
            group_google_id=group.id,
            alias=normalized,
            alias_present=observed,
            attempts=attempts,
            correlation_id=str(confirmation.id),
            message="The approved group alias state was not verified. Do not retry automatically.",
        )

    def acknowledge_unknown(
        self,
        *,
        actor: User,
        organization_id: UUID,
        correlation_id: UUID,
    ) -> GroupAliasReconciliationResult:
        """Close an unresolved group-alias outcome without its token after one fresh read.

        Any customer administrator of the tenant may do this, so a lost token or an expired
        reconciliation window cannot lock alias management for the group forever. The read is
        read-only and the outcome is recorded from the observed state only; nothing is resent.
        """

        self._local_context(actor, organization_id)
        confirmation = self.db.scalar(
            select(GoogleWorkspaceGroupAliasConfirmation).where(
                GoogleWorkspaceGroupAliasConfirmation.id == correlation_id,
                GoogleWorkspaceGroupAliasConfirmation.organization_id == organization_id,
                GoogleWorkspaceGroupAliasConfirmation.operation.in_(GROUP_ALIAS_OPERATIONS),
                GoogleWorkspaceGroupAliasConfirmation.status.in_(UNRESOLVED_STATUSES),
            )
        )
        if confirmation is None or not self._write_settled(confirmation):
            raise GoogleWorkspaceError(
                GoogleWorkspaceErrorCode.GOOGLE_GROUP_ALIAS_RECONCILIATION_NOT_AVAILABLE
            )
        alias = confirmation.alias_key
        digest = confirmation.token_digest
        try:
            _, _, group = self._resolve_target(
                actor, organization_id, confirmation.group_google_id
            )
        except GoogleWorkspaceError as error:
            if error.code != GoogleWorkspaceErrorCode.GOOGLE_GROUP_NOT_FOUND:
                raise
            # A deleted group no longer carries any alias.
            return self._conclude(
                confirmation, digest, confirmation.group_google_id, alias, False, 1
            )
        aliases = self._read_editable_aliases(
            actor, organization_id, group, verify_projection=False
        )
        return self._conclude(confirmation, digest, group.id, alias, alias in aliases, 1)

    @staticmethod
    def _write_settled(confirmation: GoogleWorkspaceGroupAliasConfirmation) -> bool:
        """Unknown rows are settled; an executing row only once its write cannot be running."""

        if confirmation.status == "unknown":
            return True
        return confirmation.consumed_at is not None and confirmation_is_expired(
            confirmation.consumed_at + STALE_EXECUTING_AFTER
        )

    def _conclude(
        self,
        confirmation: GoogleWorkspaceGroupAliasConfirmation,
        token_digest: str,
        group_google_id: str,
        alias: str,
        alias_present: bool,
        attempts: int,
    ) -> GroupAliasReconciliationResult:
        applied = alias_present == (confirmation.operation == "group_alias_add")
        # Compare-and-set on this attempt: a concurrent conclusion, or a later attempt that
        # re-issued the row, leaves it untouched and nothing is reported as concluded.
        if not transition_confirmation_status(
            self.db,
            GoogleWorkspaceGroupAliasConfirmation,
            confirmation.id,
            token_digest=token_digest,
            expected=UNRESOLVED_STATUSES,
            status="reconciled" if applied else "failed",
        ):
            raise GoogleWorkspaceError(
                GoogleWorkspaceErrorCode.GOOGLE_GROUP_ALIAS_RECONCILIATION_NOT_AVAILABLE
            )
        return GroupAliasReconciliationResult(
            operation=confirmation.operation,  # type: ignore[arg-type]
            status="observed_unattributed" if applied else "observed_not_applied",
            group_google_id=group_google_id,
            alias=alias,
            alias_present=alias_present,
            attempts=attempts,
            correlation_id=str(confirmation.id),
            message=(
                "The approved group alias state is visible, but the uncertain write cannot be "
                "conclusively attributed to WGASuite. Do not retry automatically."
                if applied
                else "Google does not show the approved group alias state, so the uncertain "
                "write is recorded as not applied. Review the current aliases before starting a "
                "new change."
            ),
        )

    # Preview --------------------------------------------------------------------------------

    def _preview(
        self,
        *,
        actor: User,
        organization_id: UUID,
        group_google_id: str,
        alias: str,
        session_binding: str,
        operation: GroupAliasOperation,
    ) -> GroupAliasPreview:
        normalized = self._normalize(alias)
        organization, connector, group = self._resolve_target(
            actor, organization_id, group_google_id
        )
        acquire_mutation_claim_lock(self.db, organization_id, f"group:{group.id}")
        acquire_mutation_claim_lock(self.db, organization_id, f"address:{normalized}")
        if self._group_claim_blocks(organization_id, group.id):
            raise GoogleWorkspaceError(
                GoogleWorkspaceErrorCode.GOOGLE_GROUP_ALIAS_CONFIRMATION_USED
            )
        editable = self._read_editable_aliases(actor, organization_id, group)
        non_editable = {value.casefold() for value in group.non_editable_aliases}
        if normalized == group.primary_email.casefold() or normalized in non_editable:
            raise GoogleWorkspaceError(
                GoogleWorkspaceErrorCode.GOOGLE_GROUP_ALIAS_ALREADY_EXISTS
                if operation == "group_alias_add"
                else GoogleWorkspaceErrorCode.GOOGLE_GROUP_ALIAS_NON_EDITABLE
            )
        if operation == "group_alias_add":
            if normalized in editable:
                raise GoogleWorkspaceError(
                    GoogleWorkspaceErrorCode.GOOGLE_GROUP_ALIAS_ALREADY_EXISTS
                )
            if len(editable) >= GROUP_ALIAS_LIMIT:
                raise GoogleWorkspaceError(
                    GoogleWorkspaceErrorCode.GOOGLE_GROUP_ALIAS_QUOTA_EXCEEDED
                )
            self._validate_domain(actor, organization_id, normalized)
            self._ensure_address_available(actor, organization_id, connector, group, normalized)
        elif normalized not in editable:
            raise GoogleWorkspaceError(GoogleWorkspaceErrorCode.GOOGLE_GROUP_ALIAS_NOT_FOUND)
        token, expires_at = self._issue(
            actor=actor,
            organization=organization,
            connector=connector,
            group=group,
            google_customer_id=connector.google_customer_id or "",
            operation=operation,
            alias=normalized,
            session_binding=session_binding,
            state_fingerprint=self._state_fingerprint(group, editable),
        )
        effect = (
            "Google will deliver mail for this alias to the group after propagation. The group's "
            "primary address, members, owners and settings are not changed."
            if operation == "group_alias_add"
            else "Removing this alias can stop mail delivery to the group for that address and "
            "break external systems that still use it. No other alias is promoted."
        )
        return GroupAliasPreview(
            operation=operation,
            group_google_id=group.id,
            primary_email=group.primary_email,
            alias=normalized,
            editable_alias_count=len(editable),
            alias_limit=GROUP_ALIAS_LIMIT,
            typed_confirmation=normalized,
            confirmation_token=token,
            expires_at=expires_at,
            effect=effect,
        )

    # Target resolution ----------------------------------------------------------------------

    def _local_context(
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

    def _resolve_target(
        self, actor: User, organization_id: UUID, group_google_id: str
    ) -> tuple[Organization, ConnectorConfig, GoogleWorkspaceGroup]:
        organization, connector = self._local_context(actor, organization_id)
        customer_id = self.groups_service.verified_customer_id(actor, organization_id)
        if not connector.google_customer_id or connector.google_customer_id != customer_id:
            raise GoogleWorkspaceError(GoogleWorkspaceErrorCode.GOOGLE_TENANT_MISMATCH)
        group = self._resolve_group_by_id(actor, organization_id, customer_id, group_google_id)
        return organization, connector, group

    def _resolve_group_by_id(
        self, actor: User, organization_id: UUID, customer_id: str, group_google_id: str
    ) -> GoogleWorkspaceGroup:
        """Resolve by immutable id and prove membership of the verified Google customer."""

        client: Any | None = None
        try:
            client = self._read_client(actor, organization_id)
            response = (
                client.groups()
                .get(groupKey=group_google_id, fields=GROUP_FIELDS)
                .execute(num_retries=0)
            )
            group = GoogleWorkspaceGroupsService._group_from_response(response)
            if group.id != group_google_id:
                raise GoogleWorkspaceError(GoogleWorkspaceErrorCode.GOOGLE_GROUP_LOOKUP_MISMATCH)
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
            return group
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

    def _read_editable_aliases(
        self,
        actor: User,
        organization_id: UUID,
        group: GoogleWorkspaceGroup,
        *,
        timeout: float | None = None,
        verify_projection: bool = True,
    ) -> list[str]:
        client: Any | None = None
        try:
            client = self._read_client(actor, organization_id, timeout=timeout)
            response = (
                client.groups()
                .aliases()
                .list(groupKey=group.id, fields=GROUP_ALIAS_LIST_FIELDS)
                .execute(num_retries=0)
            )
            values = response.get("aliases", []) if isinstance(response, dict) else None
            if not isinstance(values, list) or len(values) > GROUP_ALIAS_LIMIT:
                raise GoogleWorkspaceError(GoogleWorkspaceErrorCode.GOOGLE_API_ERROR)
            aliases: set[str] = set()
            for value in values:
                if (
                    not isinstance(value, dict)
                    or value.get("id") != group.id
                    or not isinstance(value.get("primaryEmail"), str)
                    or value["primaryEmail"].casefold() != group.primary_email.casefold()
                ):
                    raise GoogleWorkspaceError(
                        GoogleWorkspaceErrorCode.GOOGLE_GROUP_LOOKUP_MISMATCH
                    )
                aliases.add(self._normalize(value.get("alias")))
            if verify_projection and aliases != {value.casefold() for value in group.aliases}:
                raise GoogleWorkspaceError(
                    GoogleWorkspaceErrorCode.GOOGLE_GROUP_ALIAS_STATE_CHANGED
                )
            return sorted(aliases)
        except GoogleWorkspaceError:
            raise
        except Exception as error:
            raise map_google_api_error(error) from None
        finally:
            close_directory_client(client, organization_id)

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

    # Address eligibility --------------------------------------------------------------------

    def _validate_domain(self, actor: User, organization_id: UUID, alias: str) -> None:
        domains = eligible_alias_domains(self.domains, actor=actor, organization_id=organization_id)
        if alias.rsplit("@", 1)[1] not in domains:
            raise GoogleWorkspaceError(GoogleWorkspaceErrorCode.GOOGLE_GROUP_ALIAS_DOMAIN_INVALID)

    def _ensure_address_available(
        self,
        actor: User,
        organization_id: UUID,
        connector: ConnectorConfig,
        group: GoogleWorkspaceGroup,
        alias: str,
    ) -> None:
        if self._active_local_claim_exists(organization_id, group.id, alias):
            raise GoogleWorkspaceError(GoogleWorkspaceErrorCode.GOOGLE_GROUP_ALIAS_ADDRESS_CONFLICT)
        try:
            self.user_lookup.lookup(actor=actor, organization_id=organization_id, email=alias)
        except GoogleWorkspaceError as error:
            if error.code != GoogleWorkspaceErrorCode.GOOGLE_USER_NOT_FOUND:
                raise
        else:
            raise GoogleWorkspaceError(GoogleWorkspaceErrorCode.GOOGLE_GROUP_ALIAS_ADDRESS_CONFLICT)
        self._ensure_no_group_uses_address(actor, organization_id, group, alias)
        ensure_no_deleted_user_reserves_address(
            self.client_factory,
            actor=actor,
            organization_id=organization_id,
            google_customer_id=connector.google_customer_id or "",
            address=alias,
            conflict_code=GoogleWorkspaceErrorCode.GOOGLE_GROUP_ALIAS_DELETED_CONFLICT,
        )

    def _ensure_no_group_uses_address(
        self, actor: User, organization_id: UUID, group: GoogleWorkspaceGroup, alias: str
    ) -> None:
        client: Any | None = None
        try:
            client = self._read_client(actor, organization_id)
            response = client.groups().get(groupKey=alias, fields="id,email").execute(num_retries=0)
        except HttpError as error:
            if error.resp.status == 404:
                return
            raise map_google_api_error(error) from None
        except GoogleWorkspaceError:
            raise
        except Exception as error:
            raise map_google_api_error(error) from None
        finally:
            close_directory_client(client, organization_id)
        if isinstance(response, dict) and response.get("id") == group.id:
            raise GoogleWorkspaceError(GoogleWorkspaceErrorCode.GOOGLE_GROUP_ALIAS_ALREADY_EXISTS)
        raise GoogleWorkspaceError(GoogleWorkspaceErrorCode.GOOGLE_GROUP_ALIAS_ADDRESS_CONFLICT)

    def _active_local_claim_exists(
        self, organization_id: UUID, group_google_id: str, alias: str
    ) -> bool:
        """Coordinate with user creation, rename/user-alias and other group-alias claims."""

        creation = self.db.scalar(
            select(GoogleWorkspaceUserCreationConfirmation).where(
                GoogleWorkspaceUserCreationConfirmation.organization_id == organization_id,
                GoogleWorkspaceUserCreationConfirmation.target_email_key == alias,
            )
        )
        if creation and confirmation_claim_is_active(creation.status, creation.expires_at):
            return True
        user_update = self.db.scalar(
            select(GoogleWorkspaceUserUpdateConfirmation).where(
                GoogleWorkspaceUserUpdateConfirmation.organization_id == organization_id,
                GoogleWorkspaceUserUpdateConfirmation.destination_email_key == alias,
            )
        )
        if user_update and confirmation_claim_is_active(user_update.status, user_update.expires_at):
            return True
        return group_alias_claim_exists(
            self.db,
            organization_id=organization_id,
            address=alias,
            exclude_group_google_id=group_google_id,
        )

    # Confirmation lifecycle -----------------------------------------------------------------

    def _issue(
        self,
        *,
        actor: User,
        organization: Organization,
        connector: ConnectorConfig,
        group: GoogleWorkspaceGroup,
        google_customer_id: str,
        operation: GroupAliasOperation,
        alias: str,
        session_binding: str,
        state_fingerprint: str,
    ) -> tuple[str, datetime]:
        existing = self.db.scalar(
            select(GoogleWorkspaceGroupAliasConfirmation).where(
                GoogleWorkspaceGroupAliasConfirmation.organization_id == organization.id,
                GoogleWorkspaceGroupAliasConfirmation.group_google_id == group.id,
            )
        )
        if existing and self._blocks(existing):
            raise GoogleWorkspaceError(
                GoogleWorkspaceErrorCode.GOOGLE_GROUP_ALIAS_CONFIRMATION_USED
            )
        grant = issue_confirmation()
        values = {
            "customer_id": organization.customer_id,
            "connector_config_id": connector.id,
            "connector_config_revision": connector.connection_config_revision,
            "actor_user_id": actor.id,
            "session_binding_digest": session_binding,
            "google_customer_id": google_customer_id,
            "expected_group_email": group.primary_email,
            "alias_key": alias,
            "operation": operation,
            "requested_changes_digest": self._digest({"operation": operation, "alias": alias}),
            "state_fingerprint": state_fingerprint,
            "token_digest": grant.token_digest,
            "status": "pending",
            "expires_at": grant.expires_at,
            "consumed_at": None,
        }
        try:
            if existing is None:
                existing = GoogleWorkspaceGroupAliasConfirmation(
                    organization_id=organization.id,
                    group_google_id=group.id,
                    **values,
                )
                self.db.add(existing)
            else:
                reissue_confirmation(
                    self.db, GoogleWorkspaceGroupAliasConfirmation, existing, values
                )
            self.db.commit()
        except (IntegrityError, ConfirmationReissueConflict):
            self.db.rollback()
            raise GoogleWorkspaceError(
                GoogleWorkspaceErrorCode.GOOGLE_GROUP_ALIAS_CONFIRMATION_USED
            ) from None
        return grant.token, grant.expires_at

    def _confirmation(
        self,
        actor: User,
        organization_id: UUID,
        operation: GroupAliasOperation,
        token: str,
        alias: str,
    ) -> GoogleWorkspaceGroupAliasConfirmation:
        confirmation = self.db.scalar(
            select(GoogleWorkspaceGroupAliasConfirmation).where(
                GoogleWorkspaceGroupAliasConfirmation.token_digest
                == confirmation_token_digest(token),
                GoogleWorkspaceGroupAliasConfirmation.organization_id == organization_id,
                GoogleWorkspaceGroupAliasConfirmation.actor_user_id == actor.id,
                GoogleWorkspaceGroupAliasConfirmation.operation == operation,
            )
        )
        if (
            confirmation is None
            or confirmation.alias_key != alias
            or confirmation.requested_changes_digest
            != self._digest({"operation": operation, "alias": alias})
        ):
            raise GoogleWorkspaceError(
                GoogleWorkspaceErrorCode.GOOGLE_GROUP_ALIAS_CONFIRMATION_INVALID
            )
        if confirmation.status != "pending":
            raise GoogleWorkspaceError(
                GoogleWorkspaceErrorCode.GOOGLE_GROUP_ALIAS_CONFIRMATION_USED
            )
        if confirmation_is_expired(confirmation.expires_at):
            self._status(confirmation.id, "expired", confirmation_token_digest(token))
            raise GoogleWorkspaceError(
                GoogleWorkspaceErrorCode.GOOGLE_GROUP_ALIAS_CONFIRMATION_EXPIRED
            )
        return confirmation

    def _validate_local_bindings(
        self,
        confirmation: GoogleWorkspaceGroupAliasConfirmation,
        organization: Organization,
        connector: ConnectorConfig,
        session_binding: str,
        token_digest: str,
    ) -> None:
        if (
            organization.customer_id != confirmation.customer_id
            or connector.id != confirmation.connector_config_id
            or connector.connection_config_revision != confirmation.connector_config_revision
            or (connector.google_customer_id or "") != confirmation.google_customer_id
            or session_binding != confirmation.session_binding_digest
        ):
            self._status(confirmation.id, "rejected", token_digest)
            raise GoogleWorkspaceError(GoogleWorkspaceErrorCode.GOOGLE_GROUP_ALIAS_STATE_CHANGED)

    def _validate_bound_state(
        self,
        confirmation: GoogleWorkspaceGroupAliasConfirmation,
        organization: Organization,
        connector: ConnectorConfig,
        group: GoogleWorkspaceGroup,
        editable: list[str],
        alias: str,
        session_binding: str,
        token_digest: str,
    ) -> None:
        expected_present = confirmation.operation == "group_alias_remove"
        if (
            organization.customer_id != confirmation.customer_id
            or connector.id != confirmation.connector_config_id
            or connector.connection_config_revision != confirmation.connector_config_revision
            or (connector.google_customer_id or "") != confirmation.google_customer_id
            or session_binding != confirmation.session_binding_digest
            or group.id != confirmation.group_google_id
            or group.primary_email.casefold() != confirmation.expected_group_email.casefold()
            or self._state_fingerprint(group, editable) != confirmation.state_fingerprint
            or (alias in editable) != expected_present
        ):
            self._status(confirmation.id, "rejected", token_digest)
            raise GoogleWorkspaceError(GoogleWorkspaceErrorCode.GOOGLE_GROUP_ALIAS_STATE_CHANGED)

    def _consume(self, confirmation: GoogleWorkspaceGroupAliasConfirmation, token: str) -> None:
        if not consume_confirmation(
            self.db,
            GoogleWorkspaceGroupAliasConfirmation,
            confirmation_id=confirmation.id,
            token_digest=confirmation_token_digest(token),
        ):
            raise GoogleWorkspaceError(
                GoogleWorkspaceErrorCode.GOOGLE_GROUP_ALIAS_CONFIRMATION_USED
            )

    # Google write ---------------------------------------------------------------------------

    def _write(
        self,
        actor: User,
        organization_id: UUID,
        group_google_id: str,
        alias: str,
        operation: GroupAliasOperation,
    ) -> Any:
        client: Any | None = None
        try:
            client = self.client_factory.for_directory_groups(
                actor=actor,
                organization_id=organization_id,
                scopes=(DIRECTORY_GROUP_WRITE_SCOPE,),
            )
            aliases = client.groups().aliases()
            request = (
                aliases.insert(
                    groupKey=group_google_id,
                    body={"alias": alias},
                    fields=GROUP_ALIAS_RESOURCE_FIELDS,
                )
                if operation == "group_alias_add"
                else aliases.delete(groupKey=group_google_id, alias=alias)
            )
            return request.execute(num_retries=0)
        except GoogleWorkspaceError:
            raise
        except HttpError as error:
            if error.resp.status == 409 and operation == "group_alias_add":
                raise GoogleWorkspaceError(
                    GoogleWorkspaceErrorCode.GOOGLE_GROUP_ALIAS_ADDRESS_CONFLICT
                ) from None
            if error.resp.status == 404 and operation == "group_alias_remove":
                raise GoogleWorkspaceError(
                    GoogleWorkspaceErrorCode.GOOGLE_GROUP_ALIAS_NOT_FOUND
                ) from None
            raise map_google_api_error(error) from None
        except Exception as error:
            raise map_google_api_error(error) from None
        finally:
            close_directory_client(client, organization_id)

    # Helpers --------------------------------------------------------------------------------

    @classmethod
    def _state_fingerprint(cls, group: GoogleWorkspaceGroup, editable: Sequence[str]) -> str:
        return cls._digest(
            {
                "id": group.id,
                "primary_email": group.primary_email.casefold(),
                "editable_aliases": sorted(value.casefold() for value in editable),
                "non_editable_aliases": sorted(
                    value.casefold() for value in group.non_editable_aliases
                ),
            }
        )

    @staticmethod
    def _digest(value: Mapping[str, Any]) -> str:
        encoded = json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
        return hashlib.sha256(encoded.encode()).hexdigest()

    @staticmethod
    def _normalize(value: Any) -> str:
        return normalize_alias_address(
            value, invalid_code=GoogleWorkspaceErrorCode.GOOGLE_GROUP_ALIAS_INPUT_INVALID
        )

    def _group_claim_blocks(self, organization_id: UUID, group_google_id: str) -> bool:
        existing = self.db.scalar(
            select(GoogleWorkspaceGroupAliasConfirmation).where(
                GoogleWorkspaceGroupAliasConfirmation.organization_id == organization_id,
                GoogleWorkspaceGroupAliasConfirmation.group_google_id == group_google_id,
            )
        )
        # Like the user-alias claim, any active (pending, executing, unknown or fresh
        # succeeded) confirmation keeps the group exclusive until it resolves or expires.
        return existing is not None and (
            self._blocks(existing)
            or confirmation_claim_is_active(existing.status, existing.expires_at)
        )

    @staticmethod
    def _blocks(confirmation: GoogleWorkspaceGroupAliasConfirmation) -> bool:
        if confirmation.status in {"executing", "unknown"}:
            return True
        return confirmation_blocks_new_preview(confirmation.status, confirmation.expires_at)

    def _status(self, confirmation_id: UUID, status: str, token_digest: str) -> None:
        set_confirmation_status(
            self.db,
            GoogleWorkspaceGroupAliasConfirmation,
            confirmation_id,
            status,  # type: ignore[arg-type]
            token_digest=token_digest,
        )
