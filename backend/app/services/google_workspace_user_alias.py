from __future__ import annotations

import hashlib
import json
import logging
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Literal
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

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
from app.services.google_workspace_domains import GoogleWorkspaceDomains
from app.services.google_workspace_mutation_safety import (
    RECONCILIATION_BACKOFF_SECONDS,
    RECONCILIATION_MAX_WAIT_SECONDS,
    BoundedReconciliationWindow,
    acquire_mutation_claim_lock,
    confirmation_blocks_new_preview,
    confirmation_claim_is_active,
    confirmation_is_expired,
    confirmation_token_digest,
    conflicting_user_mutation_exists,
    consume_confirmation,
    is_ambiguous_mutation_error,
    issue_confirmation,
    set_confirmation_status,
)
from app.services.google_workspace_user_lookup import GoogleWorkspaceUserLookupResult
from app.services.google_workspace_user_update import GoogleWorkspaceUserUpdateService

logger = logging.getLogger(__name__)

AliasOperation = Literal["user_alias_add", "user_alias_remove"]
ALIAS_LIMIT = 30
ALIAS_LIST_FIELDS = "etag,aliases(id,primaryEmail,alias,etag)"
ALIAS_RESOURCE_FIELDS = "id,primaryEmail,alias,etag"
DELETED_USER_FIELDS = "users(id,primaryEmail,customerId,aliases,nonEditableAliases,deletionTime)"


@dataclass(frozen=True)
class AliasInventory:
    target_google_id: str
    primary_email: str
    editable_aliases: list[str]
    non_editable_aliases: list[str]
    eligible_domains: list[str]
    alias_limit: int = ALIAS_LIMIT
    inventory_status: Literal["available"] = "available"


@dataclass(frozen=True)
class AliasPreview:
    operation: AliasOperation
    target_google_id: str
    primary_email: str
    alias: str
    editable_alias_count: int
    alias_limit: int
    typed_confirmation: str
    confirmation_token: str
    expires_at: datetime
    effect: str


@dataclass(frozen=True)
class AliasMutationResult:
    operation: AliasOperation
    target_google_id: str
    primary_email: str
    alias: str
    outcome: Literal["added", "removed"]
    message: str


@dataclass(frozen=True)
class AliasReconciliationResult:
    operation: AliasOperation
    status: Literal["observed_unattributed", "unknown"]
    target_google_id: str
    alias: str
    alias_present: bool | None
    attempts: int
    correlation_id: str
    message: str


class UserAliasAmbiguousError(GoogleWorkspaceError):
    def __init__(self, code: GoogleWorkspaceErrorCode, correlation_id: UUID):
        self.correlation_id = str(correlation_id)
        super().__init__(code)


class GoogleWorkspaceUserAliasService:
    """Inventory and mutate one verified standard user's aliases without updating User."""

    def __init__(
        self,
        db: Session,
        client_factory: GoogleWorkspaceClientFactory,
        update_service: GoogleWorkspaceUserUpdateService,
        domains: GoogleWorkspaceDomains,
    ) -> None:
        self.db = db
        self.client_factory = client_factory
        self.update_service = update_service
        self.domains = domains

    @classmethod
    def from_settings(cls, db: Session) -> "GoogleWorkspaceUserAliasService":
        update_service = GoogleWorkspaceUserUpdateService.from_settings(db)
        return cls(db, update_service.client_factory, update_service, update_service.domains)

    def inventory(
        self, *, actor: User, organization_id: UUID, target_google_id: str
    ) -> AliasInventory:
        _, _, target = self.update_service.resolve_mutable_target(
            actor, organization_id, target_google_id
        )
        editable = self._read_editable_aliases(actor, organization_id, target)
        eligible_domains = self._eligible_domains(actor, organization_id)
        return AliasInventory(
            target_google_id=target.id,
            primary_email=target.primary_email,
            editable_aliases=editable,
            non_editable_aliases=sorted(
                {value.casefold() for value in target.non_editable_aliases}
            ),
            eligible_domains=eligible_domains,
        )

    def preview_add(
        self, *, actor: User, organization_id: UUID, target_google_id: str, alias: str
    ) -> AliasPreview:
        return self._preview(
            actor=actor,
            organization_id=organization_id,
            target_google_id=target_google_id,
            alias=alias,
            operation="user_alias_add",
        )

    def preview_remove(
        self, *, actor: User, organization_id: UUID, target_google_id: str, alias: str
    ) -> AliasPreview:
        return self._preview(
            actor=actor,
            organization_id=organization_id,
            target_google_id=target_google_id,
            alias=alias,
            operation="user_alias_remove",
        )

    def _preview(
        self,
        *,
        actor: User,
        organization_id: UUID,
        target_google_id: str,
        alias: str,
        operation: AliasOperation,
    ) -> AliasPreview:
        normalized = self._normalize_alias(alias)
        organization, connector, target = self.update_service.resolve_mutable_target(
            actor, organization_id, target_google_id
        )
        acquire_mutation_claim_lock(self.db, organization_id, f"user:{target.id}")
        acquire_mutation_claim_lock(self.db, organization_id, f"address:{normalized}")
        if conflicting_user_mutation_exists(
            self.db, organization_id=organization_id, target_google_id=target.id
        ):
            raise GoogleWorkspaceError(GoogleWorkspaceErrorCode.GOOGLE_USER_ALIAS_CONFIRMATION_USED)
        editable = self._read_editable_aliases(actor, organization_id, target)
        non_editable = {value.casefold() for value in target.non_editable_aliases}
        if normalized == target.primary_email.casefold() or normalized in non_editable:
            code = (
                GoogleWorkspaceErrorCode.GOOGLE_USER_ALIAS_ALREADY_EXISTS
                if operation == "user_alias_add"
                else GoogleWorkspaceErrorCode.GOOGLE_USER_ALIAS_NON_EDITABLE
            )
            raise GoogleWorkspaceError(code)
        if operation == "user_alias_add":
            if normalized in editable:
                raise GoogleWorkspaceError(
                    GoogleWorkspaceErrorCode.GOOGLE_USER_ALIAS_ALREADY_EXISTS
                )
            if len(editable) >= ALIAS_LIMIT:
                raise GoogleWorkspaceError(
                    GoogleWorkspaceErrorCode.GOOGLE_USER_ALIAS_QUOTA_EXCEEDED
                )
            self._validate_domain(actor, organization_id, normalized)
            self._ensure_address_available(
                actor, organization_id, target.customer_id, target.id, normalized
            )
        elif normalized not in editable:
            raise GoogleWorkspaceError(GoogleWorkspaceErrorCode.GOOGLE_USER_ALIAS_NOT_FOUND)
        token, expires_at = self._issue(
            actor=actor,
            organization=organization,
            connector=connector,
            target=target,
            operation=operation,
            alias=normalized,
            state_fingerprint=self._state_fingerprint(target, editable),
        )
        effect = (
            "Google will route mail for this alias to the existing mailbox after propagation. "
            "No primary address, profile field, forwarding rule, or group is changed."
            if operation == "user_alias_add"
            else "Removing this alias can interrupt mail delivery and external systems that use "
            "the address. No replacement alias is promoted automatically."
        )
        return AliasPreview(
            operation=operation,
            target_google_id=target.id,
            primary_email=target.primary_email,
            alias=normalized,
            editable_alias_count=len(editable),
            alias_limit=ALIAS_LIMIT,
            typed_confirmation=normalized,
            confirmation_token=token,
            expires_at=expires_at,
            effect=effect,
        )

    def execute(
        self,
        *,
        actor: User,
        organization_id: UUID,
        operation: AliasOperation,
        confirmation_token: str,
        alias: str,
        typed_confirmation: str,
    ) -> AliasMutationResult:
        normalized = self._normalize_alias(alias)
        if typed_confirmation.strip().casefold() != normalized:
            raise GoogleWorkspaceError(
                GoogleWorkspaceErrorCode.GOOGLE_USER_ALIAS_TYPED_CONFIRMATION_INVALID
            )
        confirmation = self._confirmation(
            actor, organization_id, operation, confirmation_token, normalized
        )
        organization, connector, target = self.update_service.resolve_mutable_target(
            actor, organization_id, confirmation.target_google_id
        )
        editable = self._read_editable_aliases(actor, organization_id, target)
        if operation == "user_alias_add":
            self._validate_domain(actor, organization_id, normalized)
            self._ensure_address_available(
                actor, organization_id, target.customer_id, target.id, normalized
            )
            if len(editable) >= ALIAS_LIMIT:
                raise GoogleWorkspaceError(
                    GoogleWorkspaceErrorCode.GOOGLE_USER_ALIAS_QUOTA_EXCEEDED
                )
        elif normalized not in editable:
            self._status(confirmation.id, "rejected")
            raise GoogleWorkspaceError(GoogleWorkspaceErrorCode.GOOGLE_USER_ALIAS_STATE_CHANGED)
        self._validate_bound_state(
            confirmation, organization, connector, target, editable, normalized
        )
        self._consume(confirmation, confirmation_token)
        try:
            write_response = self._write(
                actor, organization_id, target.id, normalized, operation
            )
        except GoogleWorkspaceError as error:
            self._status(
                confirmation.id, "unknown" if is_ambiguous_mutation_error(error) else "failed"
            )
            if is_ambiguous_mutation_error(error):
                raise UserAliasAmbiguousError(error.code, confirmation.id) from None
            if error.code == GoogleWorkspaceErrorCode.GOOGLE_CONFLICT:
                raise GoogleWorkspaceError(
                    GoogleWorkspaceErrorCode.GOOGLE_USER_ALIAS_ADDRESS_CONFLICT
                ) from None
            raise
        try:
            if operation == "user_alias_add" and (
                not isinstance(write_response, dict)
                or write_response.get("id") != target.id
                or not isinstance(write_response.get("primaryEmail"), str)
                or write_response["primaryEmail"].casefold()
                != target.primary_email.casefold()
                or not isinstance(write_response.get("alias"), str)
                or write_response["alias"].casefold() != normalized
            ):
                raise GoogleWorkspaceError(GoogleWorkspaceErrorCode.GOOGLE_API_ERROR)
            observed = self._read_editable_aliases(
                actor, organization_id, target, verify_projection=False
            )
        except GoogleWorkspaceError:
            self._status(confirmation.id, "unknown")
            raise UserAliasAmbiguousError(
                GoogleWorkspaceErrorCode.GOOGLE_API_ERROR, confirmation.id
            ) from None
        expected_present = operation == "user_alias_add"
        if (normalized in observed) != expected_present:
            self._status(confirmation.id, "unknown")
            raise UserAliasAmbiguousError(
                GoogleWorkspaceErrorCode.GOOGLE_API_ERROR, confirmation.id
            )
        self._status(confirmation.id, "succeeded")
        return AliasMutationResult(
            operation=operation,
            target_google_id=target.id,
            primary_email=target.primary_email,
            alias=normalized,
            outcome="added" if expected_present else "removed",
            message=(
                "The editable user alias was added. Mail delivery can take up to 24 hours."
                if expected_present
                else (
                    "The editable user alias was removed. Removal can take up to 24 hours "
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
    ) -> AliasReconciliationResult:
        normalized = self._normalize_alias(alias)
        confirmation = self.db.scalar(
            select(GoogleWorkspaceUserUpdateConfirmation).where(
                GoogleWorkspaceUserUpdateConfirmation.token_digest
                == confirmation_token_digest(confirmation_token),
                GoogleWorkspaceUserUpdateConfirmation.organization_id == organization_id,
                GoogleWorkspaceUserUpdateConfirmation.actor_user_id == actor.id,
                GoogleWorkspaceUserUpdateConfirmation.operation.in_(
                    ("user_alias_add", "user_alias_remove")
                ),
            )
        )
        if (
            confirmation is None
            or confirmation.status not in {"unknown", "executing"}
            or confirmation.destination_email_key != normalized
        ):
            raise GoogleWorkspaceError(
                GoogleWorkspaceErrorCode.GOOGLE_USER_ALIAS_RECONCILIATION_NOT_AVAILABLE
            )
        _, _, target = self.update_service.resolve_mutable_target(
            actor, organization_id, confirmation.target_google_id
        )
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
                    target,
                    timeout=attempt.request_timeout_seconds,
                )
            except GoogleWorkspaceError as error:
                if error.retryable:
                    continue
                raise
            observed = normalized in aliases
            expected = confirmation.operation == "user_alias_add"
            if observed == expected:
                self._status(confirmation.id, "reconciled")
                return AliasReconciliationResult(
                    operation=confirmation.operation,  # type: ignore[arg-type]
                    status="observed_unattributed",
                    target_google_id=target.id,
                    alias=normalized,
                    alias_present=observed,
                    attempts=attempts,
                    correlation_id=str(confirmation.id),
                    message=(
                        "The approved alias state is visible, but the timed-out write cannot be "
                        "conclusively attributed to WGASuite. Do not retry automatically."
                    ),
                )
        return AliasReconciliationResult(
            operation=confirmation.operation,  # type: ignore[arg-type]
            status="unknown",
            target_google_id=target.id,
            alias=normalized,
            alias_present=observed,
            attempts=attempts,
            correlation_id=str(confirmation.id),
            message="The approved alias state was not verified. Do not retry automatically.",
        )

    def _read_editable_aliases(
        self,
        actor: User,
        organization_id: UUID,
        target: GoogleWorkspaceUserLookupResult,
        *,
        timeout: float | None = None,
        verify_projection: bool = True,
    ) -> list[str]:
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
                .aliases()
                .list(userKey=target.id, fields=ALIAS_LIST_FIELDS)
                .execute(num_retries=0)
            )
            values = response.get("aliases", []) if isinstance(response, dict) else None
            if not isinstance(values, list) or len(values) > ALIAS_LIMIT:
                raise GoogleWorkspaceError(GoogleWorkspaceErrorCode.GOOGLE_API_ERROR)
            aliases: set[str] = set()
            for value in values:
                if (
                    not isinstance(value, dict)
                    or value.get("id") != target.id
                    or not isinstance(value.get("primaryEmail"), str)
                    or value["primaryEmail"].casefold() != target.primary_email.casefold()
                ):
                    raise GoogleWorkspaceError(
                        GoogleWorkspaceErrorCode.GOOGLE_USER_LOOKUP_MISMATCH
                    )
                alias = self._normalize_alias(value.get("alias"))
                aliases.add(alias)
            target_aliases = {value.casefold() for value in target.aliases}
            if verify_projection and aliases != target_aliases:
                raise GoogleWorkspaceError(GoogleWorkspaceErrorCode.GOOGLE_USER_ALIAS_STATE_CHANGED)
            return sorted(aliases)
        except GoogleWorkspaceError:
            raise
        except Exception as error:
            raise map_google_api_error(error) from None
        finally:
            self._close(client, organization_id)

    def _eligible_domains(self, actor: User, organization_id: UUID) -> list[str]:
        inventory = self.domains.list_inventory(actor=actor, organization_id=organization_id)
        return sorted(
            domain.name.casefold()
            for domain in inventory.domains
            if domain.kind in {"primary", "secondary"} and domain.verified is True
        )

    def _validate_domain(self, actor: User, organization_id: UUID, alias: str) -> None:
        if alias.rsplit("@", 1)[1] not in self._eligible_domains(actor, organization_id):
            raise GoogleWorkspaceError(GoogleWorkspaceErrorCode.GOOGLE_USER_ALIAS_DOMAIN_INVALID)

    def _ensure_address_available(
        self,
        actor: User,
        organization_id: UUID,
        google_customer_id: str,
        target_google_id: str,
        alias: str,
    ) -> Any:
        try:
            existing = self.update_service.user_lookup.lookup(
                actor=actor, organization_id=organization_id, email=alias
            )
        except GoogleWorkspaceError as error:
            if error.code != GoogleWorkspaceErrorCode.GOOGLE_USER_NOT_FOUND:
                raise
        else:
            code = (
                GoogleWorkspaceErrorCode.GOOGLE_USER_ALIAS_ALREADY_EXISTS
                if existing.id == target_google_id
                else GoogleWorkspaceErrorCode.GOOGLE_USER_ALIAS_ADDRESS_CONFLICT
            )
            raise GoogleWorkspaceError(code)
        self._ensure_no_deleted_user(actor, organization_id, google_customer_id, alias)

    def _ensure_no_deleted_user(
        self, actor: User, organization_id: UUID, google_customer_id: str, alias: str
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
                    query=f"email='{alias}'",
                    maxResults=2,
                    fields=DELETED_USER_FIELDS,
                )
                .execute(num_retries=0)
            )
            values = response.get("users", []) if isinstance(response, dict) else None
            if not isinstance(values, list):
                raise GoogleWorkspaceError(GoogleWorkspaceErrorCode.GOOGLE_API_ERROR)
            for value in values:
                if not isinstance(value, dict) or value.get("customerId") != google_customer_id:
                    raise GoogleWorkspaceError(GoogleWorkspaceErrorCode.GOOGLE_TENANT_MISMATCH)
                addresses = [
                    value.get("primaryEmail"),
                    *value.get("aliases", []),
                    *value.get("nonEditableAliases", []),
                ]
                if any(isinstance(item, str) and item.casefold() == alias for item in addresses):
                    raise GoogleWorkspaceError(
                        GoogleWorkspaceErrorCode.GOOGLE_USER_ALIAS_DELETED_CONFLICT
                    )
        except GoogleWorkspaceError:
            raise
        except Exception as error:
            raise map_google_api_error(error) from None
        finally:
            self._close(client, organization_id)

    def _issue(
        self,
        *,
        actor: User,
        organization: Organization,
        connector: ConnectorConfig,
        target: GoogleWorkspaceUserLookupResult,
        operation: AliasOperation,
        alias: str,
        state_fingerprint: str,
    ) -> tuple[str, datetime]:
        existing = self.db.scalar(
            select(GoogleWorkspaceUserUpdateConfirmation).where(
                GoogleWorkspaceUserUpdateConfirmation.organization_id == organization.id,
                GoogleWorkspaceUserUpdateConfirmation.target_google_id == target.id,
            )
        )
        if existing and self._blocks(existing):
            raise GoogleWorkspaceError(GoogleWorkspaceErrorCode.GOOGLE_USER_ALIAS_CONFIRMATION_USED)
        create_claim = self.db.scalar(
            select(GoogleWorkspaceUserCreationConfirmation).where(
                GoogleWorkspaceUserCreationConfirmation.organization_id == organization.id,
                GoogleWorkspaceUserCreationConfirmation.target_email_key == alias,
            )
        )
        if create_claim and confirmation_claim_is_active(
            create_claim.status, create_claim.expires_at
        ):
            raise GoogleWorkspaceError(GoogleWorkspaceErrorCode.GOOGLE_USER_ALIAS_ADDRESS_CONFLICT)
        grant = issue_confirmation()
        values = {
            "customer_id": organization.customer_id,
            "connector_config_id": connector.id,
            "connector_config_revision": connector.connection_config_revision,
            "actor_user_id": actor.id,
            "google_customer_id": target.customer_id,
            "expected_primary_email": target.primary_email,
            "destination_email_key": alias,
            "operation": operation,
            "changed_fields": '["aliases"]',
            "requested_changes_digest": self._digest({"operation": operation, "alias": alias}),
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
                for key, value in values.items():
                    setattr(existing, key, value)
            self.db.commit()
        except IntegrityError:
            self.db.rollback()
            raise GoogleWorkspaceError(
                GoogleWorkspaceErrorCode.GOOGLE_USER_ALIAS_CONFIRMATION_USED
            ) from None
        return grant.token, grant.expires_at

    def _confirmation(
        self,
        actor: User,
        organization_id: UUID,
        operation: AliasOperation,
        token: str,
        alias: str,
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
        if (
            confirmation is None
            or confirmation.destination_email_key != alias
            or confirmation.requested_changes_digest
            != self._digest({"operation": operation, "alias": alias})
        ):
            raise GoogleWorkspaceError(
                GoogleWorkspaceErrorCode.GOOGLE_USER_ALIAS_CONFIRMATION_INVALID
            )
        if confirmation.status != "pending":
            raise GoogleWorkspaceError(GoogleWorkspaceErrorCode.GOOGLE_USER_ALIAS_CONFIRMATION_USED)
        if confirmation_is_expired(confirmation.expires_at):
            self._status(confirmation.id, "expired")
            raise GoogleWorkspaceError(
                GoogleWorkspaceErrorCode.GOOGLE_USER_ALIAS_CONFIRMATION_EXPIRED
            )
        return confirmation

    def _validate_bound_state(
        self,
        confirmation: GoogleWorkspaceUserUpdateConfirmation,
        organization: Organization,
        connector: ConnectorConfig,
        target: GoogleWorkspaceUserLookupResult,
        editable: list[str],
        alias: str,
    ) -> None:
        expected_present = confirmation.operation == "user_alias_remove"
        if (
            organization.customer_id != confirmation.customer_id
            or connector.id != confirmation.connector_config_id
            or connector.connection_config_revision != confirmation.connector_config_revision
            or target.id != confirmation.target_google_id
            or target.customer_id != confirmation.google_customer_id
            or target.primary_email.casefold() != confirmation.expected_primary_email.casefold()
            or self._state_fingerprint(target, editable) != confirmation.state_fingerprint
            or (alias in editable) != expected_present
        ):
            self._status(confirmation.id, "rejected")
            raise GoogleWorkspaceError(GoogleWorkspaceErrorCode.GOOGLE_USER_ALIAS_STATE_CHANGED)

    def _consume(
        self, confirmation: GoogleWorkspaceUserUpdateConfirmation, token: str
    ) -> None:
        if not consume_confirmation(
            self.db,
            GoogleWorkspaceUserUpdateConfirmation,
            confirmation_id=confirmation.id,
            token_digest=confirmation_token_digest(token),
        ):
            raise GoogleWorkspaceError(GoogleWorkspaceErrorCode.GOOGLE_USER_ALIAS_CONFIRMATION_USED)

    def _write(
        self,
        actor: User,
        organization_id: UUID,
        user_id: str,
        alias: str,
        operation: AliasOperation,
    ) -> None:
        client: Any | None = None
        try:
            client = self.client_factory.for_directory_users(
                actor=actor,
                organization_id=organization_id,
                scopes=(DIRECTORY_USER_WRITE_SCOPE,),
            )
            aliases = client.users().aliases()
            request = (
                aliases.insert(
                    userKey=user_id,
                    body={"alias": alias},
                    fields=ALIAS_RESOURCE_FIELDS,
                )
                if operation == "user_alias_add"
                else aliases.delete(userKey=user_id, alias=alias)
            )
            return request.execute(num_retries=0)
        except GoogleWorkspaceError:
            raise
        except Exception as error:
            raise map_google_api_error(error) from None
        finally:
            self._close(client, organization_id)

    @classmethod
    def _state_fingerprint(
        cls, target: GoogleWorkspaceUserLookupResult, editable: Sequence[str]
    ) -> str:
        return cls._digest(
            {
                "id": target.id,
                "customer_id": target.customer_id,
                "primary_email": target.primary_email.casefold(),
                "editable_aliases": sorted(value.casefold() for value in editable),
                "non_editable_aliases": sorted(
                    value.casefold() for value in target.non_editable_aliases
                ),
                "suspended": target.suspended,
                "archived": target.archived,
                "super_admin": target.is_super_admin,
                "delegated_admin": target.is_delegated_admin,
                "guest": target.is_guest_user,
                "deletion_time": (
                    target.deletion_time.isoformat() if target.deletion_time else None
                ),
            }
        )

    @staticmethod
    def _digest(value: Mapping[str, Any]) -> str:
        encoded = json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
        return hashlib.sha256(encoded.encode()).hexdigest()

    @staticmethod
    def _normalize_alias(value: Any) -> str:
        if not isinstance(value, str):
            raise GoogleWorkspaceError(GoogleWorkspaceErrorCode.GOOGLE_USER_ALIAS_INPUT_INVALID)
        normalized = value.strip().casefold()
        if (
            not normalized
            or len(normalized) > 254
            or normalized.count("@") != 1
            or not normalized.rsplit("@", 1)[0]
            or "." not in normalized.rsplit("@", 1)[1]
            or any(character.isspace() for character in normalized)
        ):
            raise GoogleWorkspaceError(GoogleWorkspaceErrorCode.GOOGLE_USER_ALIAS_INPUT_INVALID)
        return normalized

    @staticmethod
    def _blocks(confirmation: GoogleWorkspaceUserUpdateConfirmation) -> bool:
        if confirmation.status in {"executing", "unknown"}:
            return True
        return confirmation_blocks_new_preview(confirmation.status, confirmation.expires_at)

    def _status(self, confirmation_id: UUID, status: str) -> None:
        set_confirmation_status(
            self.db,
            GoogleWorkspaceUserUpdateConfirmation,
            confirmation_id,
            status,  # type: ignore[arg-type]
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
                    "Closing Directory user-alias client failed organization_id=%s",
                    organization_id,
                )
