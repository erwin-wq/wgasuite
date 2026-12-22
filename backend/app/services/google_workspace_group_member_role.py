"""Guarded role changes for one existing direct Google group membership (GW-007.1).

The workflow reuses CORE-003 group/member resolution and the shared mutation-safety kernel.
It never inserts or deletes memberships: the only Google write is one ``members.patch`` with
the body ``{"role": <target>}`` and client retries disabled.

Ownership changes (granting or revoking ``OWNER``) are stricter than MEMBER <-> MANAGER:
they require a recent WGASuite password reauthentication grant bound to the exact bearer
session, tenant, connector revision, group/member pair and target role; a typed confirmation of
the member's primary address; and they protect the group's last direct owner from demotion.
"""

from __future__ import annotations

import hashlib
import json
import logging
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any, Literal
from uuid import UUID

from googleapiclient.errors import HttpError
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.api.deps import user_can_admin_customer
from app.connectors.google_workspace_credentials import DIRECTORY_GROUP_MEMBER_SCOPE
from app.connectors.google_workspace_errors import (
    GoogleWorkspaceError,
    GoogleWorkspaceErrorCode,
    map_google_api_error,
)
from app.connectors.google_workspace_recovery import require_google_workspace_recovery_unlocked
from app.core.config import Settings, get_settings
from app.models import (
    ConnectorConfig,
    GoogleWorkspaceGroupMembershipConfirmation,
    Organization,
    User,
    WorkspaceTenantReauthenticationGrant,
)
from app.services.google_workspace_groups import (
    GoogleWorkspaceGroup,
    GoogleWorkspaceGroupMember,
    GoogleWorkspaceGroupsService,
    group_member_mutation_in_flight,
)
from app.services.google_workspace_mutation_safety import (
    CONFIRMATION_LIFETIME,
    RECONCILIATION_BACKOFF_SECONDS,
    RECONCILIATION_MAX_WAIT_SECONDS,
    BoundedReconciliationWindow,
    ConfirmationReissueConflict,
    acquire_mutation_claim_lock,
    aware_utc,
    confirmation_blocks_preview_without_resolver,
    confirmation_is_expired,
    confirmation_token_digest,
    consume_confirmation,
    is_ambiguous_mutation_error,
    issue_confirmation,
    mark_confirmation_reconciled,
    reissue_confirmation,
    set_confirmation_status,
)
from app.services.google_workspace_user_lookup import GoogleWorkspaceUserLookupResult
from app.services.passwords import verify_password

logger = logging.getLogger(__name__)

GroupRole = Literal["MEMBER", "MANAGER", "OWNER"]
ROLES: frozenset[str] = frozenset({"MEMBER", "MANAGER", "OWNER"})
OPERATION = "role_change"
REAUTH_PURPOSE = "google_workspace_group_owner_role"
MEMBER_PATCH_FIELDS = "id,email,role,type"
# An owner demotion that WGASuite started (executing/unknown) or completed (succeeded/reconciled)
# this recently still counts against the group's direct owners, even when a lagging Directory
# listing shows the member as OWNER. After this window the Directory listing is authoritative.
OWNER_DEMOTION_SETTLE_WINDOW = CONFIRMATION_LIFETIME
OWNER_DEMOTION_LEDGER_STATUSES = ("executing", "unknown", "succeeded", "reconciled")


def is_owner_change(current_role: str, target_role: str) -> bool:
    return "OWNER" in {current_role, target_role}


def reauthentication_operation(target_role: str) -> str:
    return f"group_member_role:{target_role}"


@dataclass(frozen=True)
class GroupMemberRoleReauthenticationResult:
    reauthentication_token: str
    expires_at: datetime


@dataclass(frozen=True)
class GroupMemberRolePreview:
    group_primary_email: str
    member_primary_email: str
    current_role: GroupRole
    target_role: GroupRole
    owner_change: bool
    requires_reauthentication: bool
    typed_confirmation: str | None
    confirmation_token: str
    expires_at: datetime
    effect: str
    warnings: list[str]


@dataclass(frozen=True)
class GroupMemberRoleMutationResult:
    group_primary_email: str
    member_primary_email: str
    previous_role: GroupRole
    role: GroupRole
    outcome: Literal["updated"]
    message: str


@dataclass(frozen=True)
class GroupMemberRoleReconciliationResult:
    group_primary_email: str
    member_primary_email: str
    target_role: GroupRole
    status: Literal["verified", "unknown"]
    observed_role: Literal["MEMBER", "MANAGER", "OWNER", "UNKNOWN", "absent"]
    attempts: int
    correlation_id: str
    message: str


class GroupMemberRoleAmbiguousError(GoogleWorkspaceError):
    def __init__(self, code: GoogleWorkspaceErrorCode, correlation_id: UUID) -> None:
        self.correlation_id = str(correlation_id)
        super().__init__(code)


class GroupMemberRoleReconciliationError(GoogleWorkspaceError):
    def __init__(
        self,
        code: GoogleWorkspaceErrorCode,
        correlation_id: UUID,
        attempts: int,
        *,
        retryable: bool = False,
    ) -> None:
        self.correlation_id = str(correlation_id)
        self.attempts = attempts
        super().__init__(code, retryable=retryable)


@dataclass(frozen=True)
class _ResolvedMembership:
    organization: Organization
    connector: ConnectorConfig
    group: GoogleWorkspaceGroup
    member: GoogleWorkspaceUserLookupResult
    membership: GoogleWorkspaceGroupMember | None
    direct_owner_count: int
    direct_owner_ids: frozenset[str] = frozenset()


class GoogleWorkspaceGroupMemberRoleService:
    """Preview, execute and reconcile one direct-member role change."""

    def __init__(
        self,
        db: Session,
        groups: GoogleWorkspaceGroupsService,
        settings: Settings,
        *,
        poll_delays: Sequence[float] = RECONCILIATION_BACKOFF_SECONDS,
        max_wait_seconds: float = RECONCILIATION_MAX_WAIT_SECONDS,
        sleeper: Callable[[float], None] = time.sleep,
        monotonic: Callable[[], float] = time.monotonic,
    ) -> None:
        if not poll_delays or poll_delays[0] != 0:
            raise ValueError("reconciliation polling must start without a delay")
        self.db = db
        self.groups = groups
        self.settings = settings
        self.poll_delays = tuple(poll_delays)
        self.max_wait_seconds = max_wait_seconds
        self.sleeper = sleeper
        self.monotonic = monotonic

    @classmethod
    def from_settings(cls, db: Session) -> GoogleWorkspaceGroupMemberRoleService:
        return cls(db, GoogleWorkspaceGroupsService.from_settings(db), get_settings())

    # ------------------------------------------------------------------ public API

    def reauthenticate(
        self,
        *,
        actor: User,
        organization_id: UUID,
        group_email: str,
        member_email: str,
        target_role: str,
        password: str,
        session_binding: str,
    ) -> GroupMemberRoleReauthenticationResult:
        role = self._validate_role(target_role)
        organization = self._authorize_locally(actor, organization_id)
        if not verify_password(password, actor.hashed_password):
            raise GoogleWorkspaceError(GoogleWorkspaceErrorCode.GROUP_ROLE_REAUTHENTICATION_FAILED)
        resolved = self._resolve(actor, organization_id, group_email, member_email)
        current = self._eligible_current_role(actor, resolved, role)
        if not is_owner_change(current, role):
            # Only ownership changes accept a reauthentication grant; never mint unused grants.
            raise GoogleWorkspaceError(GoogleWorkspaceErrorCode.GROUP_ROLE_INPUT_INVALID)
        token = issue_confirmation().token
        now = datetime.now(UTC)
        grant = WorkspaceTenantReauthenticationGrant(
            actor_user_id=actor.id,
            purpose=REAUTH_PURPOSE,
            customer_id=organization.customer_id,
            organization_id=organization.id,
            connector_config_id=resolved.connector.id,
            connector_config_revision=resolved.connector.connection_config_revision,
            target_google_id=self._pair(resolved.group.id, resolved.member.id),
            operation=reauthentication_operation(role),
            session_binding_digest=session_binding,
            token_digest=confirmation_token_digest(token),
            created_at=now,
            expires_at=now
            + timedelta(minutes=self.settings.workspace_tenant_removal_reauthentication_minutes),
        )
        self.db.add(grant)
        self.db.commit()
        return GroupMemberRoleReauthenticationResult(token, grant.expires_at)

    def preview(
        self,
        *,
        actor: User,
        organization_id: UUID,
        group_email: str,
        member_email: str,
        target_role: str,
        session_binding: str,
        reauthentication_token: str | None,
    ) -> GroupMemberRolePreview:
        role = self._validate_role(target_role)
        self._authorize_locally(actor, organization_id)
        resolved = self._resolve(actor, organization_id, group_email, member_email)
        current = self._eligible_current_role(actor, resolved, role)
        owner_change = is_owner_change(current, role)
        group, member = resolved.group, resolved.member
        acquire_mutation_claim_lock(
            self.db, organization_id, f"group-member:{group.id}:{member.id}"
        )
        statement = select(GoogleWorkspaceGroupMembershipConfirmation).where(
            GoogleWorkspaceGroupMembershipConfirmation.organization_id == organization_id,
            GoogleWorkspaceGroupMembershipConfirmation.operation == OPERATION,
            GoogleWorkspaceGroupMembershipConfirmation.group_google_id == group.id,
            GoogleWorkspaceGroupMembershipConfirmation.member_google_id == member.id,
        )
        existing = self.db.scalar(statement)
        if existing is not None and self._blocks(existing):
            raise GoogleWorkspaceError(GoogleWorkspaceErrorCode.GROUP_CONFIRMATION_USED)
        if group_member_mutation_in_flight(
            self.db,
            organization_id=organization_id,
            group_google_id=group.id,
            member_google_id=member.id,
            exclude_operation=OPERATION,
        ):
            raise GoogleWorkspaceError(GoogleWorkspaceErrorCode.GROUP_CONFIRMATION_USED)
        grant_id: UUID | None = None
        if owner_change:
            if not reauthentication_token:
                raise GoogleWorkspaceError(
                    GoogleWorkspaceErrorCode.GROUP_ROLE_REAUTHENTICATION_REQUIRED
                )
            grant = self._consume_reauthentication(
                actor=actor,
                resolved=resolved,
                target_role=role,
                token=reauthentication_token,
                session_binding=session_binding,
            )
            grant_id = grant.id
        confirmation_grant = issue_confirmation()
        values: dict[str, Any] = {
            "actor_user_id": actor.id,
            "group_primary_email": group.primary_email,
            "member_primary_email": member.primary_email,
            "customer_id": resolved.organization.customer_id,
            "connector_config_id": resolved.connector.id,
            "connector_config_revision": resolved.connector.connection_config_revision,
            "google_customer_id": member.customer_id,
            "expected_role": current,
            "target_role": role,
            "state_fingerprint": self._state_fingerprint(resolved, current, owner_change),
            "session_binding_digest": session_binding,
            "reauthentication_grant_id": grant_id,
            "token_digest": confirmation_grant.token_digest,
            "status": "pending",
            "expires_at": confirmation_grant.expires_at,
            "consumed_at": None,
        }
        try:
            if existing is None:
                existing = GoogleWorkspaceGroupMembershipConfirmation(
                    organization_id=organization_id,
                    operation=OPERATION,
                    group_google_id=group.id,
                    member_google_id=member.id,
                    **values,
                )
                self.db.add(existing)
            else:
                reissue_confirmation(
                    self.db,
                    GoogleWorkspaceGroupMembershipConfirmation,
                    existing,
                    values,
                    recover_stale_in_flight=True,
                )
            self.db.commit()
        except (IntegrityError, ConfirmationReissueConflict):
            self.db.rollback()
            raise GoogleWorkspaceError(GoogleWorkspaceErrorCode.GROUP_CONFIRMATION_USED) from None
        return GroupMemberRolePreview(
            group_primary_email=group.primary_email,
            member_primary_email=member.primary_email,
            current_role=current,
            target_role=role,
            owner_change=owner_change,
            requires_reauthentication=owner_change,
            typed_confirmation=member.primary_email if owner_change else None,
            confirmation_token=confirmation_grant.token,
            expires_at=confirmation_grant.expires_at,
            effect=self._effect(current, role),
            warnings=self._warnings(current, role, resolved.direct_owner_count),
        )

    def execute(
        self,
        *,
        actor: User,
        organization_id: UUID,
        confirmation_token: str,
        target_role: str,
        typed_confirmation: str | None,
        session_binding: str,
    ) -> GroupMemberRoleMutationResult:
        role = self._validate_role(target_role)
        digest = confirmation_token_digest(confirmation_token)
        confirmation = self.db.scalar(
            select(GoogleWorkspaceGroupMembershipConfirmation).where(
                GoogleWorkspaceGroupMembershipConfirmation.token_digest == digest,
                GoogleWorkspaceGroupMembershipConfirmation.organization_id == organization_id,
                GoogleWorkspaceGroupMembershipConfirmation.operation == OPERATION,
                GoogleWorkspaceGroupMembershipConfirmation.actor_user_id == actor.id,
            )
        )
        if confirmation is None or confirmation.target_role != role:
            raise GoogleWorkspaceError(GoogleWorkspaceErrorCode.GROUP_CONFIRMATION_INVALID)
        if confirmation.status != "pending":
            raise GoogleWorkspaceError(GoogleWorkspaceErrorCode.GROUP_CONFIRMATION_USED)
        if confirmation_is_expired(confirmation.expires_at):
            self._status(confirmation.id, "expired", digest)
            raise GoogleWorkspaceError(GoogleWorkspaceErrorCode.GROUP_CONFIRMATION_EXPIRED)
        self._authorize_locally(actor, organization_id)
        expected_role = str(confirmation.expected_role)
        owner_change = is_owner_change(expected_role, role)
        try:
            resolved = self._resolve(
                actor,
                organization_id,
                confirmation.group_primary_email,
                confirmation.member_primary_email,
            )
        except GoogleWorkspaceError as error:
            if error.code in {
                GoogleWorkspaceErrorCode.GOOGLE_USER_NOT_FOUND,
                GoogleWorkspaceErrorCode.GOOGLE_GROUP_NOT_FOUND,
                GoogleWorkspaceErrorCode.GROUP_MEMBER_NOT_FOUND,
                GoogleWorkspaceErrorCode.GROUP_MEMBER_UNSUPPORTED,
                GoogleWorkspaceErrorCode.GROUP_MEMBERSHIP_UNSUPPORTED,
                GoogleWorkspaceErrorCode.GOOGLE_TENANT_MISMATCH,
                GoogleWorkspaceErrorCode.CONNECTOR_NOT_CONFIGURED,
            }:
                self._status(confirmation.id, "rejected", digest)
                raise GoogleWorkspaceError(
                    GoogleWorkspaceErrorCode.GROUP_ROLE_STATE_CHANGED
                ) from None
            raise
        current_role = resolved.membership.role if resolved.membership else None
        self._validate_bound_state(
            confirmation, resolved, current_role, owner_change, session_binding, digest
        )
        try:
            self._eligible_current_role(actor, resolved, role)
        except GoogleWorkspaceError:
            self._status(confirmation.id, "rejected", digest)
            raise
        if owner_change and (
            typed_confirmation is None
            or typed_confirmation.strip().casefold()
            != resolved.member.primary_email.casefold()
        ):
            raise GoogleWorkspaceError(
                GoogleWorkspaceErrorCode.GROUP_ROLE_TYPED_CONFIRMATION_INVALID
            )
        # The advisory locks and the ledger checks run in the same transaction as the
        # pending -> executing transition below; consume_confirmation's commit releases them.
        self._claim_execution(confirmation, resolved, expected_role, role, digest)
        if not consume_confirmation(
            self.db,
            GoogleWorkspaceGroupMembershipConfirmation,
            confirmation_id=confirmation.id,
            token_digest=digest,
        ):
            raise GoogleWorkspaceError(GoogleWorkspaceErrorCode.GROUP_CONFIRMATION_USED)
        try:
            response = self._write(actor, organization_id, resolved, role)
        except GoogleWorkspaceError as error:
            if is_ambiguous_mutation_error(error):
                self._status(confirmation.id, "unknown", digest)
                raise GroupMemberRoleAmbiguousError(error.code, confirmation.id) from None
            self._status(confirmation.id, "failed", digest)
            raise
        if (
            not isinstance(response, dict)
            or response.get("id") != resolved.member.id
            or response.get("role") != role
        ):
            self._status(confirmation.id, "unknown", digest)
            raise GroupMemberRoleAmbiguousError(
                GoogleWorkspaceErrorCode.GOOGLE_API_ERROR, confirmation.id
            )
        self._status(confirmation.id, "succeeded", digest)
        previous: GroupRole = expected_role  # type: ignore[assignment]
        return GroupMemberRoleMutationResult(
            group_primary_email=resolved.group.primary_email,
            member_primary_email=resolved.member.primary_email,
            previous_role=previous,
            role=role,
            outcome="updated",
            message=(
                f"{resolved.member.primary_email} is now {role} of "
                f"{resolved.group.primary_email}."
            ),
        )

    def reconcile(
        self,
        *,
        actor: User,
        organization_id: UUID,
        confirmation_token: str,
        target_role: str,
    ) -> GroupMemberRoleReconciliationResult:
        role = self._validate_role(target_role)
        digest = confirmation_token_digest(confirmation_token)
        confirmation = self.db.scalar(
            select(GoogleWorkspaceGroupMembershipConfirmation).where(
                GoogleWorkspaceGroupMembershipConfirmation.token_digest == digest,
                GoogleWorkspaceGroupMembershipConfirmation.organization_id == organization_id,
                GoogleWorkspaceGroupMembershipConfirmation.operation == OPERATION,
                GoogleWorkspaceGroupMembershipConfirmation.actor_user_id == actor.id,
            )
        )
        if confirmation is None or confirmation.target_role != role:
            raise GoogleWorkspaceError(GoogleWorkspaceErrorCode.GROUP_RECONCILIATION_NOT_AVAILABLE)
        # Authorize before revealing any confirmation state, including the reconciled shortcut.
        self._authorize_locally(actor, organization_id)
        if confirmation_is_expired(confirmation.expires_at):
            raise GroupMemberRoleReconciliationError(
                GoogleWorkspaceErrorCode.GROUP_RECONCILIATION_EXPIRED, confirmation.id, 0
            )
        if confirmation.status == "reconciled":
            return self._reconciliation_result(confirmation, "verified", role, 0)
        if confirmation.status != "unknown":
            raise GroupMemberRoleReconciliationError(
                GoogleWorkspaceErrorCode.GROUP_RECONCILIATION_NOT_AVAILABLE, confirmation.id, 0
            )
        # Read-only, so the bearer session is not required to match (a re-login must still be
        # able to observe an unknown outcome), but an observation through a replaced or
        # reconfigured connector would not describe the approved change. Role confirmations are
        # always bound (ck_google_group_membership_role_change). The row stays unknown.
        try:
            current = self.groups._local_binding(organization_id)
        except GoogleWorkspaceError:
            current = None
        if (
            current is None
            or current.connector_config_id != confirmation.connector_config_id
            or current.connector_config_revision != confirmation.connector_config_revision
            or current.customer_id != confirmation.customer_id
        ):
            raise GroupMemberRoleReconciliationError(
                GoogleWorkspaceErrorCode.GROUP_CONFIRMATION_INVALID, confirmation.id, 0
            )
        group, member = self.groups._resolve_change_identities(
            actor,
            organization_id,
            confirmation.group_primary_email,
            confirmation.member_primary_email,
            operation=OPERATION,
        )
        if group.id != confirmation.group_google_id or member.id != confirmation.member_google_id:
            raise GroupMemberRoleReconciliationError(
                GoogleWorkspaceErrorCode.GROUP_CONFIRMATION_INVALID, confirmation.id, 0
            )
        attempts = 0
        observed: Literal["MEMBER", "MANAGER", "OWNER", "UNKNOWN", "absent"] = "absent"
        window = BoundedReconciliationWindow(
            poll_delays=self.poll_delays,
            max_wait_seconds=self.max_wait_seconds,
            sleeper=self.sleeper,
            monotonic=self.monotonic,
        )
        for attempt in window.attempts():
            attempts = attempt.number
            try:
                members = self.groups._all_direct_members(
                    actor,
                    organization_id,
                    group,
                    request_timeout_seconds=attempt.request_timeout_seconds,
                )
            except GoogleWorkspaceError as error:
                if error.retryable and attempts < len(self.poll_delays):
                    continue
                raise GroupMemberRoleReconciliationError(
                    error.code, confirmation.id, attempts, retryable=error.retryable
                ) from None
            found = self.groups._find_member(
                members, confirmation.member_google_id, confirmation.member_primary_email
            )
            observed = found.role if found is not None else "absent"
            if observed == role:
                if not mark_confirmation_reconciled(
                    self.db,
                    GoogleWorkspaceGroupMembershipConfirmation,
                    confirmation.id,
                    token_digest=digest,
                ):
                    self.db.refresh(confirmation)
                    # Only a concurrent reconcile of this same attempt counts as concluded.
                    if confirmation.status != "reconciled" or confirmation.token_digest != digest:
                        raise GroupMemberRoleReconciliationError(
                            GoogleWorkspaceErrorCode.GROUP_RECONCILIATION_NOT_AVAILABLE,
                            confirmation.id,
                            attempts,
                        )
                return self._reconciliation_result(confirmation, "verified", role, attempts)
        return self._reconciliation_result(
            confirmation, "unknown", observed, attempts
        )

    # ------------------------------------------------------------------ helpers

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

    def _connector(self, organization_id: UUID) -> ConnectorConfig:
        connector = self.db.scalar(
            select(ConnectorConfig).where(
                ConnectorConfig.organization_id == organization_id,
                ConnectorConfig.connector_type == "google_workspace",
            )
        )
        if connector is None or not connector.admin_subject_email:
            raise GoogleWorkspaceError(GoogleWorkspaceErrorCode.CONNECTOR_NOT_CONFIGURED)
        return connector

    def _resolve(
        self, actor: User, organization_id: UUID, group_email: str, member_email: str
    ) -> _ResolvedMembership:
        organization = self.db.get(Organization, organization_id)
        assert organization is not None
        connector = self._connector(organization_id)
        group, member = self.groups._resolve_change_identities(
            actor, organization_id, group_email, member_email, operation=OPERATION
        )
        members = self.groups._all_direct_members(actor, organization_id, group)
        membership = self.groups._find_member(members, member.id, member.primary_email)
        owner_ids = [item.id for item in members if item.role == "OWNER"]
        return _ResolvedMembership(
            organization=organization,
            connector=connector,
            group=group,
            member=member,
            membership=membership,
            direct_owner_count=len(owner_ids),
            direct_owner_ids=frozenset(owner_ids),
        )

    def _eligible_current_role(
        self, actor: User, resolved: _ResolvedMembership, target_role: GroupRole
    ) -> GroupRole:
        membership = resolved.membership
        if membership is None:
            raise GoogleWorkspaceError(GoogleWorkspaceErrorCode.GROUP_MEMBER_NOT_FOUND)
        if membership.type != "USER" or membership.role not in ROLES:
            raise GoogleWorkspaceError(GoogleWorkspaceErrorCode.GROUP_MEMBER_UNSUPPORTED)
        member = resolved.member
        identities = {
            member.primary_email.casefold(),
            *(value.casefold() for value in member.aliases),
            *(value.casefold() for value in member.non_editable_aliases),
        }
        connector = resolved.connector
        protected = {actor.email.casefold()}
        if connector.admin_subject_email:
            protected.add(connector.admin_subject_email.casefold())
        if connector.service_account_email:
            protected.add(connector.service_account_email.casefold())
        if identities & protected:
            raise GoogleWorkspaceError(GoogleWorkspaceErrorCode.GROUP_ROLE_MEMBER_PROTECTED)
        current: GroupRole = membership.role  # type: ignore[assignment]
        if current == target_role:
            raise GoogleWorkspaceError(GoogleWorkspaceErrorCode.GROUP_ROLE_UNCHANGED)
        if current == "OWNER" and resolved.direct_owner_count <= 1:
            raise GoogleWorkspaceError(GoogleWorkspaceErrorCode.GROUP_ROLE_LAST_OWNER_PROTECTED)
        return current

    def _consume_reauthentication(
        self,
        *,
        actor: User,
        resolved: _ResolvedMembership,
        target_role: GroupRole,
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
            or grant.customer_id != resolved.organization.customer_id
            or grant.organization_id != resolved.organization.id
            or grant.connector_config_id != resolved.connector.id
            or grant.connector_config_revision != resolved.connector.connection_config_revision
            or grant.target_google_id != self._pair(resolved.group.id, resolved.member.id)
            or grant.operation != reauthentication_operation(target_role)
            or grant.session_binding_digest != session_binding
            or grant.consumed_at is not None
            or aware_utc(grant.expires_at) <= now
        ):
            raise GoogleWorkspaceError(
                GoogleWorkspaceErrorCode.GROUP_ROLE_REAUTHENTICATION_REQUIRED
            )
        grant.consumed_at = now
        return grant

    def _claim_execution(
        self,
        confirmation: GoogleWorkspaceGroupMembershipConfirmation,
        resolved: _ResolvedMembership,
        expected_role: str,
        target_role: GroupRole,
        digest: str,
    ) -> None:
        """Serialize execution against other operations using the local ledger.

        Lock order is always membership, then group owners, so concurrent executions cannot
        deadlock. The Directory listing read before the lock may lag; the ledger rows committed
        by earlier lock holders are visible to the queries below (READ COMMITTED).
        """

        organization_id = confirmation.organization_id
        group_id, member_id = resolved.group.id, resolved.member.id
        acquire_mutation_claim_lock(
            self.db, organization_id, f"group-member:{group_id}:{member_id}"
        )
        if group_member_mutation_in_flight(
            self.db,
            organization_id=organization_id,
            group_google_id=group_id,
            member_google_id=member_id,
            exclude_operation=OPERATION,
        ):
            self._status(confirmation.id, "rejected", digest)
            raise GoogleWorkspaceError(GoogleWorkspaceErrorCode.GROUP_CONFIRMATION_USED)
        if expected_role != "OWNER" or target_role == "OWNER":
            return
        acquire_mutation_claim_lock(self.db, organization_id, f"group-owners:{group_id}")
        recently_demoted = self._recent_owner_demotions(confirmation, group_id)
        remaining = resolved.direct_owner_ids - recently_demoted - {member_id}
        if not remaining:
            self._status(confirmation.id, "rejected", digest)
            raise GoogleWorkspaceError(GoogleWorkspaceErrorCode.GROUP_ROLE_LAST_OWNER_PROTECTED)

    def _recent_owner_demotions(
        self, confirmation: GoogleWorkspaceGroupMembershipConfirmation, group_id: str
    ) -> set[str]:
        """Members whose OWNER demotion WGASuite started or completed in the settle window."""

        since = datetime.now(UTC) - OWNER_DEMOTION_SETTLE_WINDOW
        model = GoogleWorkspaceGroupMembershipConfirmation
        rows = self.db.execute(
            select(model.member_google_id).where(
                model.organization_id == confirmation.organization_id,
                model.operation == OPERATION,
                model.group_google_id == group_id,
                model.id != confirmation.id,
                model.expected_role == "OWNER",
                model.target_role != "OWNER",
                model.status.in_(OWNER_DEMOTION_LEDGER_STATUSES),
                model.consumed_at.is_not(None),
                model.consumed_at > since,
            )
        ).scalars()
        return set(rows)

    def _validate_bound_state(
        self,
        confirmation: GoogleWorkspaceGroupMembershipConfirmation,
        resolved: _ResolvedMembership,
        current_role: str | None,
        owner_change: bool,
        session_binding: str,
        digest: str,
    ) -> None:
        grant_ok = True
        if owner_change:
            grant = (
                self.db.get(
                    WorkspaceTenantReauthenticationGrant, confirmation.reauthentication_grant_id
                )
                if confirmation.reauthentication_grant_id
                else None
            )
            grant_ok = (
                grant is not None
                and grant.session_binding_digest == session_binding
                and grant.connector_config_revision
                == resolved.connector.connection_config_revision
            )
        fingerprint = (
            self._state_fingerprint(resolved, current_role, owner_change)
            if current_role is not None
            else None
        )
        if (
            resolved.organization.customer_id != confirmation.customer_id
            or resolved.connector.id != confirmation.connector_config_id
            or resolved.connector.connection_config_revision
            != confirmation.connector_config_revision
            or resolved.group.id != confirmation.group_google_id
            or resolved.member.id != confirmation.member_google_id
            or resolved.member.customer_id != confirmation.google_customer_id
            or resolved.group.primary_email.casefold()
            != confirmation.group_primary_email.casefold()
            or resolved.member.primary_email.casefold()
            != confirmation.member_primary_email.casefold()
            or current_role != confirmation.expected_role
            or fingerprint != confirmation.state_fingerprint
            or confirmation.session_binding_digest != session_binding
            or not grant_ok
        ):
            self._status(confirmation.id, "rejected", digest)
            raise GoogleWorkspaceError(GoogleWorkspaceErrorCode.GROUP_ROLE_STATE_CHANGED)

    def _write(
        self,
        actor: User,
        organization_id: UUID,
        resolved: _ResolvedMembership,
        target_role: GroupRole,
    ) -> Any:
        client: Any | None = None
        try:
            client = self.groups.client_factory.for_directory_groups(
                actor=actor,
                organization_id=organization_id,
                scopes=(DIRECTORY_GROUP_MEMBER_SCOPE,),
            )
            return (
                client.members()
                .patch(
                    groupKey=resolved.group.id,
                    memberKey=resolved.member.id,
                    body={"role": target_role},
                    fields=MEMBER_PATCH_FIELDS,
                )
                .execute(num_retries=0)
            )
        except GoogleWorkspaceError:
            raise
        except HttpError as error:
            if error.resp.status == 404:
                raise GoogleWorkspaceError(
                    GoogleWorkspaceErrorCode.GROUP_MEMBER_NOT_FOUND
                ) from None
            if error.resp.status == 400:
                raise GoogleWorkspaceError(
                    GoogleWorkspaceErrorCode.GROUP_MEMBERSHIP_UNSUPPORTED
                ) from None
            raise map_google_api_error(error) from None
        except Exception as error:
            raise map_google_api_error(error) from None
        finally:
            self.groups._close_client(client, organization_id)

    @staticmethod
    def _state_fingerprint(
        resolved: _ResolvedMembership, current_role: str, owner_change: bool
    ) -> str:
        membership = resolved.membership
        state = {
            "group_id": resolved.group.id,
            "group_email": resolved.group.primary_email.casefold(),
            "group_mutable": resolved.group.membership_mutable,
            "member_id": resolved.member.id,
            "member_email": resolved.member.primary_email.casefold(),
            "member_customer_id": resolved.member.customer_id,
            "member_type": membership.type if membership else None,
            "member_status": membership.status if membership else None,
            "role": current_role,
            # Ownership changes also bind the number of direct owners, so a concurrent owner
            # change cannot turn an approved demotion into removal of the last owner.
            "direct_owner_count": resolved.direct_owner_count if owner_change else None,
        }
        return hashlib.sha256(
            json.dumps(state, separators=(",", ":"), sort_keys=True).encode("utf-8")
        ).hexdigest()

    @staticmethod
    def _effect(current: GroupRole, target: GroupRole) -> str:
        if target == "OWNER":
            return (
                f"The direct {current} membership becomes OWNER. Owners can manage the group's "
                "members, roles and settings. No member is added or removed."
            )
        if current == "OWNER":
            return (
                f"The direct OWNER membership becomes {target}. The user loses ownership of this "
                "group. No member is added or removed."
            )
        return (
            f"The direct {current} membership becomes {target}. Only the role field is changed; "
            "no member is added or removed."
        )

    @staticmethod
    def _warnings(current: GroupRole, target: GroupRole, owners: int) -> list[str]:
        warnings: list[str] = []
        if target == "OWNER":
            warnings.append(
                "Ownership is a privileged group role. Confirm the user should be able to "
                "manage this group."
            )
        if current == "OWNER":
            warnings.append(
                f"This group currently has {owners} direct owners; after the change it will "
                f"have {owners - 1}."
            )
        return warnings

    @staticmethod
    def _reconciliation_result(
        confirmation: GoogleWorkspaceGroupMembershipConfirmation,
        status: Literal["verified", "unknown"],
        observed: Any,
        attempts: int,
    ) -> GroupMemberRoleReconciliationResult:
        return GroupMemberRoleReconciliationResult(
            group_primary_email=confirmation.group_primary_email,
            member_primary_email=confirmation.member_primary_email,
            target_role=confirmation.target_role,  # type: ignore[arg-type]
            status=status,
            observed_role=observed,
            attempts=attempts,
            correlation_id=str(confirmation.id),
            message=(
                "The requested role is now visible in Google. This verifies the current state "
                "but does not prove which request caused it."
                if status == "verified"
                else "The requested role was not observed within the bounded check. The original "
                "change was not resubmitted; refresh members before taking another action."
            ),
        )

    @staticmethod
    def _validate_role(value: str) -> GroupRole:
        if value not in ROLES:
            raise GoogleWorkspaceError(GoogleWorkspaceErrorCode.GROUP_ROLE_INPUT_INVALID)
        return value  # type: ignore[return-value]

    @staticmethod
    def _pair(group_id: str, member_id: str) -> str:
        return f"{group_id}:{member_id}"

    @staticmethod
    def _blocks(confirmation: GoogleWorkspaceGroupMembershipConfirmation) -> bool:
        # No resolver exists for this family: an aged in-flight row is recoverable by a new
        # preview, a fresh one blocks (same rule as reissue_confirmation's opt-in).
        return confirmation_blocks_preview_without_resolver(
            confirmation.status, confirmation.expires_at, confirmation.consumed_at
        )

    def _status(self, confirmation_id: UUID, status: str, digest: str) -> None:
        # Bound to this attempt; a stale transition is a no-op.
        set_confirmation_status(
            self.db,
            GoogleWorkspaceGroupMembershipConfirmation,
            confirmation_id,
            status,  # type: ignore[arg-type]
            token_digest=digest,
        )
