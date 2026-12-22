"""DIR-002.3 guarded deletion of one Google group.

Contract (``docs/MUTATION_SAFETY.md``, ``docs/DIR-0023_RECOVERY.md``):

* customer-administrator scope (the same role as the other group writes) and the recovery
  lockdown are checked locally before any Google client; the Google customer is verified through
  the delegated administrator and must match the connector;
* the group is resolved by immutable ID inside the verified customer. Deletion evidence is read
  fresh at the check, at the preview and again under the ``group:<id>`` claim lock immediately
  before the single write, and is part of the state fingerprint:

  1. identity: immutable ID, primary address, name, description and ``etag``;
  2. direct members: an exact, paginated ``members.list`` (no derived membership) with a bounded
     page budget; more members than the budget, or a failed read, is *unverifiable* and refuses
     the deletion. Owners, managers and nested groups are counted for the administrator;
  3. aliases (editable and non-editable): deleted together with the group, shown only;
  4. administrator role assignments held by the group (the DIR-004.6 role inventory, matched on
     the group's immutable ID, which also covers its aliases). Any assignment, or a failed read,
     refuses the deletion: deleting the group would silently revoke administrator rights;
  5. parent groups (reverse membership via ``groups.list(userKey=…)``): counted and shown, never
     blocking; a failed read is *unverifiable* and refuses;
  6. dynamic/special groups (the GW-007 ``membership_mutable`` guard) are refused, and so is a
     group with an executing or unknown WGASuite membership, member-role or alias change;

* the preview needs a purpose-scoped password reauthentication grant bound to session, connector
  revision and the group ID; the confirmation is digest-only, five minutes, single use and bound
  to actor, customer, organization, connector ID + revision, bearer session, grant, group and the
  evidence fingerprint;
* execution requires the typed acknowledgement ``DELETE GROUP <address>``, re-checks the local
  bindings before any Google client, takes the group claim lock, re-reads all evidence under it,
  atomically consumes the confirmation and sends exactly one ``groups.delete(groupKey=<immutable
  id>)`` with ``num_retries=0``. Timeouts, network errors and 5xx are ``unknown`` and only observed
  read-only (``GoogleWorkspaceGroupChangeService.reconcile``/``resolve_unknown``): 404 by
  immutable ID = deleted; still present = unknown within a minimum age (Google eventual
  consistency), not applied after it. Nothing is ever retried.

Google Groups deletion is not restorable through the Directory API; WGASuite offers no restore.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Literal
from uuid import UUID

from googleapiclient.errors import HttpError
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.connectors.google_workspace_client import GoogleWorkspaceClientFactory
from app.connectors.google_workspace_errors import (
    GoogleWorkspaceError,
    GoogleWorkspaceErrorCode,
    map_google_api_error,
)
from app.core.config import Settings, get_settings
from app.models import (
    GoogleWorkspaceGroupAliasConfirmation,
    GoogleWorkspaceGroupChangeConfirmation,
    GoogleWorkspaceGroupMembershipConfirmation,
    User,
)
from app.services.google_workspace_address_claims import close_directory_client
from app.services.google_workspace_admin_roles import (
    ORG_UNIT_PATH_CONTEXT_ERRORS,
    GoogleWorkspaceAdminRoles,
)
from app.services.google_workspace_domains import GoogleWorkspaceDomains
from app.services.google_workspace_group_changes import (
    GROUP_ID_PATTERN,
    GoogleWorkspaceGroupChangeService,
    GroupChangeAmbiguousError,
    GroupChangeReauthenticationResult,
    content_digest,
    delete_reauthentication_purpose,
    update_target_key,
)
from app.services.google_workspace_groups import (
    GoogleWorkspaceGroup,
    GoogleWorkspaceGroupsService,
)
from app.services.google_workspace_mutation_safety import (
    BoundedReconciliationWindow,
    acquire_mutation_claim_lock,
    confirmation_token_digest,
)
from app.services.google_workspace_user_lifecycle import (
    authorize_locally,
    canonical_digest,
    consume_reauthentication_grant,
    issue_reauthentication_grant,
    tenant_connector,
)
from app.services.google_workspace_user_lookup import GoogleWorkspaceUserLookup
from app.services.passwords import verify_password

logger = logging.getLogger(__name__)

DELETE_TYPED_VERB = "DELETE GROUP"
MEMBER_PAGE_SIZE = 200
# 10 pages x 200 = 2,000 direct members. A larger group cannot be proven exactly within one
# request and is permanently refused (delete it in Google Admin instead).
MEMBER_PAGE_BUDGET = 10
PARENT_PAGE_SIZE = 200
# 5 pages x 200 = 1,000 parent groups; more is permanently refused like the member budget.
PARENT_PAGE_BUDGET = 5
PARENT_DISPLAY_LIMIT = 50
DELETE_MEMBER_FIELDS = "members(id,email,role,type),nextPageToken"
PARENT_GROUP_FIELDS = "groups(id,email,name),nextPageToken"
# Tenant-context failures must never be downgraded to an "unverifiable" evidence item.
CONTEXT_ERRORS = ORG_UNIT_PATH_CONTEXT_ERRORS | frozenset(
    {GoogleWorkspaceErrorCode.GOOGLE_GROUP_NOT_FOUND}
)
# Pre-write identity failures that prove the approved group is no longer the same group.
TARGET_GONE_CODES = frozenset(
    {
        GoogleWorkspaceErrorCode.GOOGLE_GROUP_NOT_FOUND,
        GoogleWorkspaceErrorCode.GOOGLE_TENANT_MISMATCH,
        GoogleWorkspaceErrorCode.GOOGLE_GROUP_LOOKUP_MISMATCH,
    }
)
IN_FLIGHT_STATUSES = ("executing", "unknown")

RefusalCode = Literal[
    "admin_role_assignments",
    "parent_group_holds_admin_role",
    "group_too_large_to_verify",
    "admin_role_assignments_unverifiable",
    "members_unverifiable",
    "parent_groups_unverifiable",
    "special_group",
    "group_change_in_progress",
]
UNVERIFIABLE_CODES: frozenset[str] = frozenset(
    {"admin_role_assignments_unverifiable", "members_unverifiable", "parent_groups_unverifiable"}
)
KNOWN_LIMITATIONS = (
    "Google does not offer a restore through the Directory API and WGASuite cannot restore a "
    "deleted group. Google Admin may allow restoring a recently deleted group for a short "
    "period; do not rely on it.",
    "Group settings, the group's conversation archive, and shared drives, calendars, files or "
    "sites shared with the group address are not inspected; access granted through the group "
    "ends with the deletion.",
    "Parent groups are counted from Google's reverse-membership list and are not blocking.",
)


class _DeleteNotFoundOutcome(GoogleWorkspaceError):
    """``groups.delete`` answered 404: not attributable, recorded as an unknown outcome."""

    def __init__(self) -> None:
        super().__init__(GoogleWorkspaceErrorCode.GOOGLE_GROUP_NOT_FOUND)


@dataclass(frozen=True)
class GroupDeleteParent:
    id: str
    email: str
    name: str | None


@dataclass(frozen=True)
class GroupDeleteRefusal:
    code: RefusalCode
    detail: str


@dataclass(frozen=True)
class GroupDeleteEvidence:
    group_google_id: str
    primary_email: str
    name: str
    description: str | None
    aliases: list[str]
    non_editable_aliases: list[str]
    direct_member_count: int | None
    owner_count: int | None
    manager_count: int | None
    nested_group_count: int | None
    admin_role_assignment_count: int | None
    admin_role_names: list[str]
    parent_group_count: int | None
    parent_groups: list[GroupDeleteParent]
    refusals: list[GroupDeleteRefusal]
    state_fingerprint: str = field(repr=False)

    @property
    def deletable(self) -> bool:
        return not self.refusals

    @property
    def only_unverifiable(self) -> bool:
        return bool(self.refusals) and all(
            refusal.code in UNVERIFIABLE_CODES for refusal in self.refusals
        )


@dataclass(frozen=True)
class GroupDeleteCheck:
    evidence: GroupDeleteEvidence
    typed_confirmation: str
    known_limitations: list[str]


@dataclass(frozen=True)
class GroupDeletePreview:
    evidence: GroupDeleteEvidence
    typed_confirmation: str
    confirmation_token: str
    expires_at: datetime
    effect: str
    known_limitations: list[str]


@dataclass(frozen=True)
class GroupDeleteResult:
    group_google_id: str
    primary_email: str
    outcome: Literal["deleted"]
    message: str


@dataclass
class _MemberEvidence:
    entries: list[str]
    direct: int
    owners: int
    managers: int
    nested_groups: int


def delete_typed_confirmation(email: str) -> str:
    return f"{DELETE_TYPED_VERB} {email}"


def normalize_group_id(value: Any) -> str:
    if not isinstance(value, str) or not GROUP_ID_PATTERN.fullmatch(value.strip()):
        raise GoogleWorkspaceError(GoogleWorkspaceErrorCode.GOOGLE_RESOURCE_ID_INVALID)
    return value.strip()


class GoogleWorkspaceGroupDeleteService(GoogleWorkspaceGroupChangeService):
    """Guard the deletion of exactly one group; reconciliation is shared with DIR-002.2."""

    def __init__(
        self,
        db: Session,
        client_factory: GoogleWorkspaceClientFactory,
        groups_service: GoogleWorkspaceGroupsService,
        user_lookup: GoogleWorkspaceUserLookup,
        domains: GoogleWorkspaceDomains,
        settings: Settings,
        admin_roles: Any,
        *,
        reconciliation_window: Callable[[], BoundedReconciliationWindow] | None = None,
    ) -> None:
        super().__init__(
            db,
            client_factory,
            groups_service,
            user_lookup,
            domains,
            settings,
            reconciliation_window=reconciliation_window,
            admin_roles=admin_roles,
        )

    @classmethod
    def from_settings(cls, db: Session) -> GoogleWorkspaceGroupDeleteService:
        factory = GoogleWorkspaceClientFactory.from_settings(db)
        lookup = GoogleWorkspaceUserLookup(factory)
        return cls(
            db,
            factory,
            GoogleWorkspaceGroupsService(db, factory, lookup),
            lookup,
            GoogleWorkspaceDomains(db, factory, lookup),
            get_settings(),
            GoogleWorkspaceAdminRoles(db, factory, lookup),
        )

    # Check, reauthentication, preview ------------------------------------------------------

    def check_delete(
        self, *, actor: User, organization_id: UUID, group_google_id: str
    ) -> GroupDeleteCheck:
        """Read-only evidence for the administrator. Stores nothing and issues no approval."""

        group_id = normalize_group_id(group_google_id)
        _, _, customer_id = self._context(actor, organization_id)
        evidence = self._collect_evidence(actor, organization_id, customer_id, group_id)
        return GroupDeleteCheck(
            evidence=evidence,
            typed_confirmation=delete_typed_confirmation(evidence.primary_email.casefold()),
            known_limitations=list(KNOWN_LIMITATIONS),
        )

    def reauthenticate_delete(
        self,
        *,
        actor: User,
        organization_id: UUID,
        group_google_id: str,
        password: str,
        session_binding: str,
    ) -> GroupChangeReauthenticationResult:
        group_id = normalize_group_id(group_google_id)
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
            purpose=delete_reauthentication_purpose(group_id),
            operation="group_delete",
            organization=organization,
            connector=connector,
            target_google_id=update_target_key(group_id),
            session_binding=session_binding,
        )
        return GroupChangeReauthenticationResult(token, expires_at)

    def preview_delete(
        self,
        *,
        actor: User,
        organization_id: UUID,
        group_google_id: str,
        reauthentication_token: str,
        session_binding: str,
    ) -> GroupDeletePreview:
        group_id = normalize_group_id(group_google_id)
        if not reauthentication_token:
            raise GoogleWorkspaceError(
                GoogleWorkspaceErrorCode.GROUP_CHANGE_REAUTHENTICATION_REQUIRED
            )
        organization, connector, customer_id = self._context(actor, organization_id)
        # Refuse locally, before any Google read, while an earlier change of this group is
        # unresolved; the check is repeated under the claim lock below.
        self._raise_if_target_unresolved(organization_id, group_id)
        evidence = self._collect_evidence(actor, organization_id, customer_id, group_id)
        self._raise_if_refused(evidence)
        acquire_mutation_claim_lock(self.db, organization_id, f"group:{group_id}")
        existing = self._raise_if_target_unresolved(organization_id, group_id)
        grant = consume_reauthentication_grant(
            self.db,
            actor=actor,
            purpose=delete_reauthentication_purpose(group_id),
            operation="group_delete",
            organization=organization,
            connector=connector,
            target_google_id=update_target_key(group_id),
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
            operation="group_delete",
            target_key=update_target_key(group_id),
            group_google_id=group_id,
            group_email_key=evidence.primary_email.casefold(),
            reauthentication_grant_id=grant.id,
            requested_changes_digest=self._delete_digest(group_id),
            target_state_digest=canonical_digest({"group_google_id": group_id, "state": "absent"}),
            previous_state_digest=content_digest(evidence.name, evidence.description),
            state_fingerprint=evidence.state_fingerprint,
        )
        return GroupDeletePreview(
            evidence=evidence,
            typed_confirmation=delete_typed_confirmation(evidence.primary_email.casefold()),
            confirmation_token=token,
            expires_at=expires_at,
            effect=(
                "Google permanently deletes this group, its address and all its aliases. All "
                f"{evidence.direct_member_count} direct memberships end and the group leaves "
                f"{evidence.parent_group_count} parent group(s). Mail to the group's addresses "
                "bounces, and access granted through the group (shared drives, files, "
                "calendars, sites) ends. WGASuite cannot restore the group."
            ),
            known_limitations=list(KNOWN_LIMITATIONS),
        )

    # Execution ------------------------------------------------------------------------------

    def execute_delete(
        self,
        *,
        actor: User,
        organization_id: UUID,
        group_google_id: str,
        confirmation_token: str,
        typed_confirmation: str,
        session_binding: str,
    ) -> GroupDeleteResult:
        group_id = normalize_group_id(group_google_id)
        organization = authorize_locally(self.db, self.settings, actor, organization_id)
        confirmation = self._pending_confirmation(
            actor,
            organization_id,
            confirmation_token,
            "group_delete",
            self._delete_digest(group_id),
        )
        token_digest = confirmation_token_digest(confirmation_token)
        # Local bindings (tenant, connector id/revision, session, reauthentication grant) are
        # re-validated from the database before any Google client is constructed.
        connector = tenant_connector(self.db, organization_id)
        self._validate_local_bindings(
            confirmation, organization, connector, session_binding, token_digest
        )
        if typed_confirmation.strip().casefold() != (
            delete_typed_confirmation(confirmation.group_email_key).casefold()
        ):
            raise GoogleWorkspaceError(
                GoogleWorkspaceErrorCode.GROUP_CHANGE_TYPED_CONFIRMATION_INVALID
            )
        _, connector, customer_id = self._context(actor, organization_id)
        if customer_id != confirmation.google_customer_id:
            self._reject_pending(confirmation.id, token_digest)
            raise GoogleWorkspaceError(GoogleWorkspaceErrorCode.GROUP_CHANGE_STATE_CHANGED)
        # Take the group claim first, then re-read every piece of evidence under it immediately
        # before the write. Any difference from the previewed fingerprint refuses the deletion.
        acquire_mutation_claim_lock(self.db, organization_id, f"group:{group_id}")
        # A concurrent execute of the same approval may have consumed it while this request
        # waited for the lock: stop before any further Google read.
        self.db.refresh(confirmation)
        if confirmation.status != "pending" or confirmation.token_digest != token_digest:
            raise GoogleWorkspaceError(GoogleWorkspaceErrorCode.GROUP_CHANGE_CONFIRMATION_USED)
        try:
            evidence = self._collect_evidence(actor, organization_id, customer_id, group_id)
        except GoogleWorkspaceError as error:
            if error.code in TARGET_GONE_CODES:
                self._reject_pending(confirmation.id, token_digest)
            raise
        if evidence.refusals:
            if evidence.only_unverifiable:
                # A transient read failure leaves the approval pending for a retry within its
                # lifetime; nothing is sent to Google.
                raise GoogleWorkspaceError(
                    GoogleWorkspaceErrorCode.GROUP_DELETE_EVIDENCE_UNAVAILABLE
                )
            self._reject_pending(confirmation.id, token_digest)
            raise GoogleWorkspaceError(GoogleWorkspaceErrorCode.GROUP_DELETE_REFUSED)
        if (
            evidence.group_google_id != confirmation.group_google_id
            or evidence.primary_email.casefold() != confirmation.group_email_key
            or evidence.state_fingerprint != confirmation.state_fingerprint
        ):
            self._reject_pending(confirmation.id, token_digest)
            raise GoogleWorkspaceError(GoogleWorkspaceErrorCode.GROUP_CHANGE_STATE_CHANGED)
        self.db.refresh(connector)
        self._validate_local_bindings(
            confirmation, organization, connector, session_binding, token_digest
        )
        self._consume(confirmation, confirmation_token)
        try:
            self._write_delete(actor, organization_id, group_id)
        except _DeleteNotFoundOutcome as error:
            self._finish_execution(confirmation.id, "unknown", token_digest=token_digest)
            raise GroupChangeAmbiguousError(error.code, confirmation.id) from None
        except GoogleWorkspaceError as error:
            self._raise_write_outcome(confirmation.id, error, token_digest)
        self._finish_execution(confirmation.id, "succeeded", token_digest=token_digest)
        return GroupDeleteResult(
            group_google_id=group_id,
            primary_email=evidence.primary_email,
            outcome="deleted",
            message=(
                "Google accepted the deletion of the group. Its address and aliases stop "
                "receiving mail; Google can take a few minutes to remove it everywhere. "
                "WGASuite cannot restore it."
            ),
        )

    # Evidence -------------------------------------------------------------------------------

    def _collect_evidence(
        self, actor: User, organization_id: UUID, customer_id: str, group_id: str
    ) -> GroupDeleteEvidence:
        group, etag = self._read_group(actor, organization_id, customer_id, group_id)
        refusals: list[GroupDeleteRefusal] = []
        if not group.membership_mutable:
            refusals.append(
                GroupDeleteRefusal(
                    "special_group",
                    "Dynamic or special groups must be managed in Google Admin or their owning "
                    "service.",
                )
            )
        if self._group_change_in_flight(organization_id, group.id):
            refusals.append(
                GroupDeleteRefusal(
                    "group_change_in_progress",
                    "A WGASuite membership, member-role or alias change for this group has an "
                    "unresolved outcome. Resolve it first.",
                )
            )

        members: _MemberEvidence | None = None
        try:
            members = self._direct_members(actor, organization_id, group.id)
        except GoogleWorkspaceError as error:
            if error.code in CONTEXT_ERRORS:
                raise
            if error.code == GoogleWorkspaceErrorCode.GOOGLE_OPERATION_BUDGET_EXCEEDED:
                # A size limit is permanent: retrying cannot make the group verifiable.
                refusals.append(
                    GroupDeleteRefusal(
                        "group_too_large_to_verify",
                        f"The group has more than {MEMBER_PAGE_SIZE * MEMBER_PAGE_BUDGET:,} "
                        "direct members; WGASuite cannot verify it exactly. Delete it in Google "
                        "Admin.",
                    )
                )
            else:
                refusals.append(
                    GroupDeleteRefusal(
                        "members_unverifiable", "The direct members could not be read completely."
                    )
                )

        role_assignment_ids: list[str] | None = None
        role_names: list[str] = []
        role_principals: set[str] | None = None
        try:
            inventory = self.admin_roles.list_inventory_for_verified_customer(
                actor=actor, organization_id=organization_id, customer_id=customer_id
            )
            roles = {role.role_id: role.name for role in inventory.roles}
            role_principals = {item.assigned_to for item in inventory.assignments}
            held = [item for item in inventory.assignments if item.assigned_to == group.id]
            role_assignment_ids = sorted(item.assignment_id for item in held)
            role_names = sorted({roles.get(item.role_id, item.role_id) for item in held})
            if held:
                refusals.append(
                    GroupDeleteRefusal(
                        "admin_role_assignments",
                        "The group holds administrator role assignments. Deleting it would "
                        "silently revoke administrator rights from its members; remove the "
                        "assignments in Google Admin first.",
                    )
                )
        except GoogleWorkspaceError as error:
            if error.code in CONTEXT_ERRORS:
                raise
            refusals.append(
                GroupDeleteRefusal(
                    "admin_role_assignments_unverifiable",
                    "WGASuite could not verify that the group holds no administrator role "
                    "assignments (Role Management read access is required).",
                )
            )

        parents: list[GroupDeleteParent] | None = None
        try:
            parents = self._parent_groups(actor, organization_id, group)
        except GoogleWorkspaceError as error:
            if error.code in CONTEXT_ERRORS:
                raise
            if error.code == GoogleWorkspaceErrorCode.GOOGLE_OPERATION_BUDGET_EXCEEDED:
                refusals.append(
                    GroupDeleteRefusal(
                        "group_too_large_to_verify",
                        f"The group is a member of more than "
                        f"{PARENT_PAGE_SIZE * PARENT_PAGE_BUDGET:,} groups; WGASuite cannot "
                        "verify it exactly. Delete it in Google Admin.",
                    )
                )
            else:
                refusals.append(
                    GroupDeleteRefusal(
                        "parent_groups_unverifiable",
                        "The groups this group is a member of could not be read completely.",
                    )
                )
        if parents is not None and role_principals is not None:
            # Fail closed: WGASuite does not model whether Google extends a role assigned to a
            # parent group to the members of nested groups, so removing this group from a
            # role-holding parent could silently change administrator rights.
            if any(parent.id in role_principals for parent in parents):
                refusals.append(
                    GroupDeleteRefusal(
                        "parent_group_holds_admin_role",
                        "A group this group belongs to holds administrator role assignments. "
                        "Deleting it could change its members' administrator rights; review "
                        "the parent group's roles in Google Admin first.",
                    )
                )

        fingerprint = canonical_digest(
            {
                "id": group.id,
                "email": group.primary_email.casefold(),
                "name": group.name,
                "description": group.description,
                "etag": etag,
                "aliases": sorted(alias.casefold() for alias in group.aliases),
                "non_editable_aliases": sorted(
                    alias.casefold() for alias in group.non_editable_aliases
                ),
                "members": members.entries if members is not None else None,
                "role_assignments": role_assignment_ids,
                "parents": sorted(parent.id for parent in parents) if parents is not None else None,
                "membership_mutable": group.membership_mutable,
                "refusals": sorted(refusal.code for refusal in refusals),
            }
        )
        return GroupDeleteEvidence(
            group_google_id=group.id,
            primary_email=group.primary_email,
            name=group.name,
            description=group.description,
            aliases=sorted(group.aliases, key=str.casefold),
            non_editable_aliases=sorted(group.non_editable_aliases, key=str.casefold),
            direct_member_count=members.direct if members is not None else None,
            owner_count=members.owners if members is not None else None,
            manager_count=members.managers if members is not None else None,
            nested_group_count=members.nested_groups if members is not None else None,
            admin_role_assignment_count=(
                len(role_assignment_ids) if role_assignment_ids is not None else None
            ),
            admin_role_names=role_names,
            parent_group_count=len(parents) if parents is not None else None,
            parent_groups=(parents or [])[:PARENT_DISPLAY_LIMIT],
            refusals=refusals,
            state_fingerprint=fingerprint,
        )

    def _group_change_in_flight(self, organization_id: UUID, group_id: str) -> bool:
        membership = self.db.scalar(
            select(GoogleWorkspaceGroupMembershipConfirmation.id).where(
                GoogleWorkspaceGroupMembershipConfirmation.organization_id == organization_id,
                GoogleWorkspaceGroupMembershipConfirmation.group_google_id == group_id,
                GoogleWorkspaceGroupMembershipConfirmation.status.in_(IN_FLIGHT_STATUSES),
            )
        )
        if membership is not None:
            return True
        alias = self.db.scalar(
            select(GoogleWorkspaceGroupAliasConfirmation.id).where(
                GoogleWorkspaceGroupAliasConfirmation.organization_id == organization_id,
                GoogleWorkspaceGroupAliasConfirmation.group_google_id == group_id,
                GoogleWorkspaceGroupAliasConfirmation.status.in_(IN_FLIGHT_STATUSES),
            )
        )
        if alias is not None:
            return True
        # Another administrator's name/description update or deletion of this group that is
        # still executing or unknown (a pending one is replaced by a new preview).
        change = self.db.scalar(
            select(GoogleWorkspaceGroupChangeConfirmation.id).where(
                GoogleWorkspaceGroupChangeConfirmation.organization_id == organization_id,
                GoogleWorkspaceGroupChangeConfirmation.target_key == update_target_key(group_id),
                GoogleWorkspaceGroupChangeConfirmation.status.in_(IN_FLIGHT_STATUSES),
            )
        )
        return change is not None

    def _direct_members(self, actor: User, organization_id: UUID, group_id: str) -> _MemberEvidence:
        """Exact direct membership within the page budget; anything else raises."""

        client: Any | None = None
        entries: list[str] = []
        evidence = _MemberEvidence(entries=entries, direct=0, owners=0, managers=0, nested_groups=0)
        seen_ids: set[str] = set()
        seen_tokens: set[str] = set()
        page_token: str | None = None
        try:
            client = self._read_client(actor, organization_id)
            for _ in range(MEMBER_PAGE_BUDGET):
                arguments: dict[str, Any] = {
                    "groupKey": group_id,
                    "includeDerivedMembership": False,
                    "maxResults": MEMBER_PAGE_SIZE,
                    "fields": DELETE_MEMBER_FIELDS,
                }
                if page_token is not None:
                    arguments["pageToken"] = page_token
                response = client.members().list(**arguments).execute(num_retries=0)
                if not isinstance(response, dict):
                    raise GoogleWorkspaceError(GoogleWorkspaceErrorCode.GOOGLE_API_ERROR)
                values = response.get("members", [])
                if values is None:
                    values = []
                if not isinstance(values, list):
                    raise GoogleWorkspaceError(GoogleWorkspaceErrorCode.GOOGLE_API_ERROR)
                for value in values:
                    if not isinstance(value, dict):
                        raise GoogleWorkspaceError(GoogleWorkspaceErrorCode.GOOGLE_API_ERROR)
                    member_id = value.get("id")
                    if not isinstance(member_id, str) or not member_id or member_id in seen_ids:
                        raise GoogleWorkspaceError(GoogleWorkspaceErrorCode.GOOGLE_API_ERROR)
                    seen_ids.add(member_id)
                    role = value.get("role") if isinstance(value.get("role"), str) else "UNKNOWN"
                    kind = value.get("type") if isinstance(value.get("type"), str) else "UNKNOWN"
                    entries.append(f"{kind}:{member_id}:{role}")
                    evidence.direct += 1
                    if role == "OWNER":
                        evidence.owners += 1
                    elif role == "MANAGER":
                        evidence.managers += 1
                    if kind == "GROUP":
                        evidence.nested_groups += 1
                next_token = response.get("nextPageToken")
                if next_token is None:
                    entries.sort()
                    return evidence
                if not isinstance(next_token, str) or not next_token or next_token in seen_tokens:
                    raise GoogleWorkspaceError(GoogleWorkspaceErrorCode.GOOGLE_PAGE_TOKEN_INVALID)
                seen_tokens.add(next_token)
                page_token = next_token
            raise GoogleWorkspaceError(GoogleWorkspaceErrorCode.GOOGLE_OPERATION_BUDGET_EXCEEDED)
        except GoogleWorkspaceError:
            raise
        except HttpError as error:
            raise map_google_api_error(error) from None
        except Exception as error:
            raise map_google_api_error(error) from None
        finally:
            close_directory_client(client, organization_id)

    def _parent_groups(
        self, actor: User, organization_id: UUID, group: GoogleWorkspaceGroup
    ) -> list[GroupDeleteParent]:
        """Groups that list this group as a direct member (reverse membership, read-only)."""

        client: Any | None = None
        parents: dict[str, GroupDeleteParent] = {}
        seen_tokens: set[str] = set()
        page_token: str | None = None
        try:
            client = self._read_client(actor, organization_id)
            for _ in range(PARENT_PAGE_BUDGET):
                arguments: dict[str, Any] = {
                    "userKey": group.primary_email,
                    "maxResults": PARENT_PAGE_SIZE,
                    "fields": PARENT_GROUP_FIELDS,
                }
                if page_token is not None:
                    arguments["pageToken"] = page_token
                response = client.groups().list(**arguments).execute(num_retries=0)
                if not isinstance(response, dict):
                    raise GoogleWorkspaceError(GoogleWorkspaceErrorCode.GOOGLE_API_ERROR)
                values = response.get("groups", [])
                if values is None:
                    values = []
                if not isinstance(values, list):
                    raise GoogleWorkspaceError(GoogleWorkspaceErrorCode.GOOGLE_API_ERROR)
                for value in values:
                    if not isinstance(value, dict):
                        raise GoogleWorkspaceError(GoogleWorkspaceErrorCode.GOOGLE_API_ERROR)
                    parent_id, email = value.get("id"), value.get("email")
                    if not isinstance(parent_id, str) or not isinstance(email, str):
                        raise GoogleWorkspaceError(GoogleWorkspaceErrorCode.GOOGLE_API_ERROR)
                    if parent_id == group.id:
                        continue
                    name = value.get("name")
                    parents[parent_id] = GroupDeleteParent(
                        parent_id, email, name if isinstance(name, str) and name else None
                    )
                next_token = response.get("nextPageToken")
                if next_token is None:
                    return sorted(parents.values(), key=lambda item: item.email.casefold())
                if not isinstance(next_token, str) or not next_token or next_token in seen_tokens:
                    raise GoogleWorkspaceError(GoogleWorkspaceErrorCode.GOOGLE_PAGE_TOKEN_INVALID)
                seen_tokens.add(next_token)
                page_token = next_token
            raise GoogleWorkspaceError(GoogleWorkspaceErrorCode.GOOGLE_OPERATION_BUDGET_EXCEEDED)
        except GoogleWorkspaceError:
            raise
        except HttpError as error:
            raise map_google_api_error(error) from None
        except Exception as error:
            raise map_google_api_error(error) from None
        finally:
            close_directory_client(client, organization_id)

    def _raise_if_target_unresolved(
        self, organization_id: UUID, group_id: str
    ) -> GoogleWorkspaceGroupChangeConfirmation | None:
        existing = self._row_for_target(organization_id, update_target_key(group_id))
        if existing is not None and existing.status in IN_FLIGHT_STATUSES:
            raise GoogleWorkspaceError(GoogleWorkspaceErrorCode.GROUP_CHANGE_UNRESOLVED)
        return existing

    @staticmethod
    def _raise_if_refused(evidence: GroupDeleteEvidence) -> None:
        if not evidence.refusals:
            return
        if evidence.only_unverifiable:
            raise GoogleWorkspaceError(GoogleWorkspaceErrorCode.GROUP_DELETE_EVIDENCE_UNAVAILABLE)
        raise GoogleWorkspaceError(GoogleWorkspaceErrorCode.GROUP_DELETE_REFUSED)

    # Google write ---------------------------------------------------------------------------

    def _write_delete(self, actor: User, organization_id: UUID, group_id: str) -> None:
        client: Any | None = None
        try:
            client = self._write_client(actor, organization_id)
            client.groups().delete(groupKey=group_id).execute(num_retries=0)
        except GoogleWorkspaceError:
            raise
        except HttpError as error:
            if error.resp.status == 404:
                # The group was read under the lock milliseconds earlier. A 404 from the write
                # may be this very request (a lost first response, a front-end retry) or another
                # actor's delete: the outcome is not attributable, so it is unknown and only
                # observed read-only.
                raise _DeleteNotFoundOutcome() from None
            raise map_google_api_error(error) from None
        except Exception as error:
            raise map_google_api_error(error) from None
        finally:
            close_directory_client(client, organization_id)

    @staticmethod
    def _delete_digest(group_id: str) -> str:
        return canonical_digest({"operation": "group_delete", "group_google_id": group_id})
