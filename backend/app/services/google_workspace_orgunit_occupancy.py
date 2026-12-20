"""DIR-003.6: read-only OU occupancy and admin-coverage impact for one organizational unit.

Only counts and identifiers leave this module. User records returned by Google are reduced to a
count immediately; no user list is returned or persisted. Every Google call is bounded and made
without retries, using only the existing read-only scopes:

- ``admin.directory.orgunit.readonly``: one ``orgunits.list`` (hierarchy, child counts, ancestors);
- ``admin.directory.user.readonly``: paged ``users.list`` with ``query=orgUnitPath='…'``
  (Google returns the whole subtree; direct members are filtered client-side);
- ``admin.directory.rolemanagement.readonly``: ``roles.list`` and ``roleAssignments.list``.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Any, Literal
from uuid import UUID

from googleapiclient.errors import HttpError
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.connectors.google_workspace_client import GoogleWorkspaceClientFactory
from app.connectors.google_workspace_credentials import DIRECTORY_USER_READONLY_SCOPE
from app.connectors.google_workspace_errors import (
    GoogleWorkspaceError,
    GoogleWorkspaceErrorCode,
    map_google_api_error,
)
from app.models import ConnectorConfig, User
from app.services.google_workspace_admin_roles import (
    ORG_UNIT_PATH_CONTEXT_ERRORS,
    GoogleWorkspaceAdminRoles,
)
from app.services.google_workspace_orgunits import (
    GoogleWorkspaceOrganizationalUnits,
    OrganizationalUnitTreeNode,
    normalize_orgunit_id,
)
from app.services.google_workspace_user_directory import GoogleWorkspaceUserDirectory
from app.services.google_workspace_user_lookup import GoogleWorkspaceUserLookup

logger = logging.getLogger(__name__)

OCCUPANCY_USER_FIELDS = "users(customerId,orgUnitPath),nextPageToken"
OCCUPANCY_USER_PAGE_SIZE = 500
# 20 pages x 500 users = 10,000 users before the count is reported as incomplete.
OCCUPANCY_USER_PAGE_BUDGET = 20

CountStatus = Literal["complete", "incomplete"]
CoverageStatus = Literal["complete", "unavailable"]


@dataclass(frozen=True)
class OrgUnitOccupancyUsers:
    status: CountStatus
    direct_user_count: int
    subtree_user_count: int
    excluded_user_count: int
    pages_read: int
    page_budget: int
    page_size: int


@dataclass(frozen=True)
class OrgUnitScopedAssignment:
    assignment_id: str
    role_id: str
    role_name: str | None
    is_super_admin_role: bool
    assignee_type: str
    assigned_to: str
    org_unit_id: str
    org_unit_path: str
    inherited: bool


@dataclass(frozen=True)
class OrgUnitAdminCoverage:
    status: CoverageStatus
    unavailable_reason: str | None
    assignments: tuple[OrgUnitScopedAssignment, ...]
    customer_scope_assignment_count: int
    descendant_scope_assignment_count: int


@dataclass(frozen=True)
class OrgUnitMoveCoverageAssignment:
    assignment_id: str
    role_id: str
    role_name: str | None
    is_super_admin_role: bool
    assignee_type: str
    assigned_to: str
    org_unit_id: str
    org_unit_path: str


@dataclass(frozen=True)
class OrgUnitMoveAdminCoverage:
    """Which OU-scoped admin role assignments cover a user before and after an OU move.

    ``gained``: scoped to the destination OU or an ancestor, not to the source chain.
    ``lost``: scoped to the source OU or an ancestor, not to the destination chain.
    ``unchanged``: scoped to an OU on both chains (a common ancestor).
    Customer-wide assignments are unaffected by a move and are only counted.
    """

    status: CoverageStatus
    unavailable_reason: str | None
    gained: tuple[OrgUnitMoveCoverageAssignment, ...]
    lost: tuple[OrgUnitMoveCoverageAssignment, ...]
    unchanged: tuple[OrgUnitMoveCoverageAssignment, ...]
    customer_scope_assignment_count: int

    @classmethod
    def unavailable(cls, reason: str) -> OrgUnitMoveAdminCoverage:
        return cls(
            status="unavailable",
            unavailable_reason=reason,
            gained=(),
            lost=(),
            unchanged=(),
            customer_scope_assignment_count=0,
        )


@dataclass(frozen=True)
class OrgUnitOccupancy:
    org_unit_id: str
    name: str
    path: str
    child_org_unit_count: int
    descendant_org_unit_count: int
    users: OrgUnitOccupancyUsers
    admin_coverage: OrgUnitAdminCoverage


def orgunit_path_query(path: str) -> str:
    """Build the ``users.list`` query for one OU path with Google's quoting rules.

    Google: surround values containing whitespace with single quotes and escape a single quote
    as ``\\'``. The value is always quoted (and backslashes escaped first) so names with spaces,
    quotes or backslashes cannot terminate the value or inject further query clauses.
    """

    return f"orgUnitPath={GoogleWorkspaceUserDirectory._quote_query_value(path)}"


def _path_key(path: str) -> str:
    return path.casefold()


def _in_subtree(user_path: str, target_path: str) -> bool:
    if target_path == "/":
        return user_path.startswith("/")
    user_key = _path_key(user_path)
    target_key = _path_key(target_path)
    return user_key == target_key or user_key.startswith(f"{target_key}/")


class GoogleWorkspaceOrgUnitOccupancy:
    """Count users and OU-scoped admin coverage for one verified customer's OU."""

    def __init__(
        self,
        db: Session,
        client_factory: GoogleWorkspaceClientFactory,
        user_lookup: GoogleWorkspaceUserLookup,
        *,
        orgunits: GoogleWorkspaceOrganizationalUnits | None = None,
        admin_roles: GoogleWorkspaceAdminRoles | None = None,
        user_page_budget: int = OCCUPANCY_USER_PAGE_BUDGET,
        user_page_size: int = OCCUPANCY_USER_PAGE_SIZE,
    ) -> None:
        self.db = db
        self.client_factory = client_factory
        self.user_lookup = user_lookup
        self.orgunits = orgunits or GoogleWorkspaceOrganizationalUnits(
            db, client_factory, user_lookup
        )
        self.admin_roles = admin_roles or GoogleWorkspaceAdminRoles(
            db, client_factory, user_lookup, self.orgunits
        )
        self.user_page_budget = user_page_budget
        self.user_page_size = user_page_size

    @classmethod
    def from_settings(cls, db: Session) -> GoogleWorkspaceOrgUnitOccupancy:
        factory = GoogleWorkspaceClientFactory.from_settings(db)
        return cls(db, factory, GoogleWorkspaceUserLookup(factory))

    def read_occupancy(
        self,
        *,
        actor: User,
        organization_id: UUID,
        org_unit_id: str,
        request_timeout_seconds: float | None = None,
    ) -> OrgUnitOccupancy:
        customer_id = self._verified_customer_id(actor, organization_id)
        hierarchy = self.orgunits.list_hierarchy_for_verified_customer(
            actor=actor,
            organization_id=organization_id,
            customer_id=customer_id,
            request_timeout_seconds=request_timeout_seconds,
        )
        target, chain, path_by_id = self._locate(hierarchy.roots, org_unit_id)
        descendant_ids = self._descendant_ids(target)
        users = self._count_users(
            actor=actor,
            organization_id=organization_id,
            customer_id=customer_id,
            path=target.path,
            request_timeout_seconds=request_timeout_seconds,
        )
        coverage = self._admin_coverage(
            actor=actor,
            organization_id=organization_id,
            customer_id=customer_id,
            chain=chain,
            descendant_ids=descendant_ids,
            path_by_id=path_by_id,
            request_timeout_seconds=request_timeout_seconds,
        )
        return OrgUnitOccupancy(
            org_unit_id=target.id,
            name=target.name,
            path=target.path,
            child_org_unit_count=len(target.children),
            descendant_org_unit_count=len(descendant_ids),
            users=users,
            admin_coverage=coverage,
        )

    def count_users(
        self,
        *,
        actor: User,
        organization_id: UUID,
        customer_id: str,
        path: str,
        request_timeout_seconds: float | None = None,
    ) -> OrgUnitOccupancyUsers:
        """Exact, paginated user count for one OU path of an already verified customer.

        Public entry for the DIR-003.7 delete emptiness check; same bounded, no-retry
        ``users.list`` reads as the occupancy view. Over budget the result is ``incomplete``.
        """

        return self._count_users(
            actor=actor,
            organization_id=organization_id,
            customer_id=customer_id,
            path=path,
            request_timeout_seconds=request_timeout_seconds,
        )

    @classmethod
    def locate(
        cls, roots: tuple[OrganizationalUnitTreeNode, ...], org_unit_id: str
    ) -> tuple[OrganizationalUnitTreeNode, tuple[OrganizationalUnitTreeNode, ...]]:
        """Return the hierarchy node for an OU ID and its chain (root … node)."""

        node, chain, _ = cls._locate(roots, org_unit_id)
        return node, chain

    def read_move_admin_coverage(
        self,
        *,
        actor: User,
        organization_id: UUID,
        customer_id: str,
        source_org_unit_path: str,
        destination_org_unit_id: str,
        request_timeout_seconds: float | None = None,
    ) -> OrgUnitMoveAdminCoverage:
        """Compare OU-scoped admin coverage of a user's current and destination OU chains.

        Informational only and never raises: any failure (missing role-management scope,
        Google error, OU not found in the hierarchy) returns ``status="unavailable"`` with the
        error code, so a guarded move preview is never blocked by this read. ``customer_id``
        must already be verified for this organization by the caller. No user is read.
        """

        try:
            return self._move_admin_coverage(
                actor=actor,
                organization_id=organization_id,
                customer_id=customer_id,
                source_org_unit_path=source_org_unit_path,
                destination_org_unit_id=destination_org_unit_id,
                request_timeout_seconds=request_timeout_seconds,
            )
        except GoogleWorkspaceError as error:
            return OrgUnitMoveAdminCoverage.unavailable(error.code.value)
        except Exception as error:
            mapped = map_google_api_error(error)
            logger.warning(
                "OU move admin coverage unavailable organization_id=%s code=%s",
                organization_id,
                mapped.code.value,
            )
            return OrgUnitMoveAdminCoverage.unavailable(mapped.code.value)

    def _move_admin_coverage(
        self,
        *,
        actor: User,
        organization_id: UUID,
        customer_id: str,
        source_org_unit_path: str,
        destination_org_unit_id: str,
        request_timeout_seconds: float | None,
    ) -> OrgUnitMoveAdminCoverage:
        hierarchy = self.orgunits.list_hierarchy_for_verified_customer(
            actor=actor,
            organization_id=organization_id,
            customer_id=customer_id,
            request_timeout_seconds=request_timeout_seconds,
        )
        _, destination_chain, path_by_id = self._locate(
            hierarchy.roots, destination_org_unit_id
        )
        source_chain = self._locate_path(hierarchy.roots, source_org_unit_path)
        inventory = self.admin_roles.list_inventory_for_verified_customer(
            actor=actor,
            organization_id=organization_id,
            customer_id=customer_id,
            request_timeout_seconds=request_timeout_seconds,
        )
        roles = {role.role_id: role for role in inventory.roles}
        source_ids = {normalize_orgunit_id(node.id) for node in source_chain}
        destination_ids = {normalize_orgunit_id(node.id) for node in destination_chain}
        gained: list[OrgUnitMoveCoverageAssignment] = []
        lost: list[OrgUnitMoveCoverageAssignment] = []
        unchanged: list[OrgUnitMoveCoverageAssignment] = []
        customer_scope = 0
        for assignment in inventory.assignments:
            if assignment.scope_type == "CUSTOMER":
                customer_scope += 1
                continue
            if assignment.scope_type != "ORG_UNIT" or assignment.org_unit_id is None:
                continue
            scoped_id = normalize_orgunit_id(assignment.org_unit_id)
            in_source = scoped_id in source_ids
            in_destination = scoped_id in destination_ids
            if not in_source and not in_destination:
                continue
            role = roles.get(assignment.role_id)
            item = OrgUnitMoveCoverageAssignment(
                assignment_id=assignment.assignment_id,
                role_id=assignment.role_id,
                role_name=role.name if role else None,
                is_super_admin_role=bool(role and role.is_super_admin_role),
                assignee_type=assignment.assignee_type,
                assigned_to=assignment.assigned_to,
                org_unit_id=assignment.org_unit_id,
                org_unit_path=path_by_id[scoped_id],
            )
            if in_source and in_destination:
                unchanged.append(item)
            elif in_destination:
                gained.append(item)
            else:
                lost.append(item)

        def ordered(
            items: list[OrgUnitMoveCoverageAssignment],
        ) -> tuple[OrgUnitMoveCoverageAssignment, ...]:
            return tuple(
                sorted(
                    items,
                    key=lambda item: (
                        _path_key(item.org_unit_path),
                        (item.role_name or "").casefold(),
                        item.assignment_id,
                    ),
                )
            )

        return OrgUnitMoveAdminCoverage(
            status="complete",
            unavailable_reason=None,
            gained=ordered(gained),
            lost=ordered(lost),
            unchanged=ordered(unchanged),
            customer_scope_assignment_count=customer_scope,
        )

    @staticmethod
    def _locate_path(
        roots: tuple[OrganizationalUnitTreeNode, ...], path: str
    ) -> tuple[OrganizationalUnitTreeNode, ...]:
        """Return the chain (root … node) for an OU path, compared case-insensitively."""

        wanted = _path_key(path)
        stack: list[tuple[OrganizationalUnitTreeNode, tuple[OrganizationalUnitTreeNode, ...]]] = [
            (root, (root,)) for root in roots
        ]
        while stack:
            node, chain = stack.pop()
            if _path_key(node.path) == wanted:
                return chain
            stack.extend((child, (*chain, child)) for child in node.children)
        raise GoogleWorkspaceError(GoogleWorkspaceErrorCode.GOOGLE_ORGUNIT_NOT_FOUND)

    @staticmethod
    def _locate(
        roots: tuple[OrganizationalUnitTreeNode, ...], org_unit_id: str
    ) -> tuple[OrganizationalUnitTreeNode, tuple[OrganizationalUnitTreeNode, ...], dict[str, str]]:
        """Return the target node, its chain (root … target) and an ID → path index."""

        wanted = normalize_orgunit_id(org_unit_id)
        path_by_id: dict[str, str] = {}
        found: tuple[OrganizationalUnitTreeNode, ...] | None = None
        stack: list[tuple[OrganizationalUnitTreeNode, tuple[OrganizationalUnitTreeNode, ...]]] = [
            (root, (root,)) for root in roots
        ]
        while stack:
            node, chain = stack.pop()
            normalized = normalize_orgunit_id(node.id)
            path_by_id[normalized] = node.path
            if normalized == wanted:
                found = chain
            stack.extend((child, (*chain, child)) for child in node.children)
        if found is None:
            raise GoogleWorkspaceError(GoogleWorkspaceErrorCode.GOOGLE_ORGUNIT_NOT_FOUND)
        return found[-1], found, path_by_id

    @staticmethod
    def _descendant_ids(target: OrganizationalUnitTreeNode) -> set[str]:
        result: set[str] = set()
        stack = list(target.children)
        while stack:
            node = stack.pop()
            result.add(normalize_orgunit_id(node.id))
            stack.extend(node.children)
        return result

    def _count_users(
        self,
        *,
        actor: User,
        organization_id: UUID,
        customer_id: str,
        path: str,
        request_timeout_seconds: float | None,
    ) -> OrgUnitOccupancyUsers:
        arguments: dict[str, Any] = {
            "actor": actor,
            "organization_id": organization_id,
            "scopes": (DIRECTORY_USER_READONLY_SCOPE,),
        }
        if request_timeout_seconds is not None:
            arguments["request_timeout_seconds"] = request_timeout_seconds
        client: Any | None = None
        direct = 0
        subtree = 0
        excluded = 0
        pages = 0
        page_token: str | None = None
        seen_tokens: set[str] = set()
        target_key = _path_key(path)
        try:
            client = self.client_factory.for_directory_users(**arguments)
            while True:
                if pages >= self.user_page_budget:
                    return OrgUnitOccupancyUsers(
                        status="incomplete",
                        direct_user_count=direct,
                        subtree_user_count=subtree,
                        excluded_user_count=excluded,
                        pages_read=pages,
                        page_budget=self.user_page_budget,
                        page_size=self.user_page_size,
                    )
                request: dict[str, Any] = {
                    "customer": customer_id,
                    "query": orgunit_path_query(path),
                    "viewType": "admin_view",
                    "projection": "basic",
                    "maxResults": self.user_page_size,
                    "fields": OCCUPANCY_USER_FIELDS,
                }
                if page_token is not None:
                    request["pageToken"] = page_token
                response = client.users().list(**request).execute(num_retries=0)
                pages += 1
                if not isinstance(response, dict):
                    raise GoogleWorkspaceError(GoogleWorkspaceErrorCode.GOOGLE_API_ERROR)
                raw_users = response.get("users", [])
                if raw_users is None:
                    raw_users = []
                if not isinstance(raw_users, list):
                    raise GoogleWorkspaceError(GoogleWorkspaceErrorCode.GOOGLE_API_ERROR)
                for value in raw_users:
                    if not isinstance(value, dict):
                        raise GoogleWorkspaceError(GoogleWorkspaceErrorCode.GOOGLE_API_ERROR)
                    if value.get("customerId") != customer_id:
                        raise GoogleWorkspaceError(GoogleWorkspaceErrorCode.GOOGLE_TENANT_MISMATCH)
                    user_path = value.get("orgUnitPath")
                    if not isinstance(user_path, str) or not _in_subtree(user_path, path):
                        # Never count a user Google returned outside the requested subtree.
                        excluded += 1
                        continue
                    subtree += 1
                    if _path_key(user_path) == target_key:
                        direct += 1
                next_token = response.get("nextPageToken")
                if next_token is None or next_token == "":
                    return OrgUnitOccupancyUsers(
                        status="complete",
                        direct_user_count=direct,
                        subtree_user_count=subtree,
                        excluded_user_count=excluded,
                        pages_read=pages,
                        page_budget=self.user_page_budget,
                        page_size=self.user_page_size,
                    )
                if not isinstance(next_token, str) or next_token in seen_tokens:
                    raise GoogleWorkspaceError(GoogleWorkspaceErrorCode.GOOGLE_PAGE_TOKEN_INVALID)
                seen_tokens.add(next_token)
                page_token = next_token
        except GoogleWorkspaceError:
            raise
        except HttpError as error:
            raise map_google_api_error(error) from None
        except Exception as error:
            raise map_google_api_error(error) from None
        finally:
            self._close_client(client, organization_id)

    def _admin_coverage(
        self,
        *,
        actor: User,
        organization_id: UUID,
        customer_id: str,
        chain: tuple[OrganizationalUnitTreeNode, ...],
        descendant_ids: set[str],
        path_by_id: dict[str, str],
        request_timeout_seconds: float | None,
    ) -> OrgUnitAdminCoverage:
        try:
            inventory = self.admin_roles.list_inventory_for_verified_customer(
                actor=actor,
                organization_id=organization_id,
                customer_id=customer_id,
                request_timeout_seconds=request_timeout_seconds,
            )
        except GoogleWorkspaceError as error:
            # Tenant-context failures are never downgraded to a partial result.
            if error.code in ORG_UNIT_PATH_CONTEXT_ERRORS:
                raise
            return OrgUnitAdminCoverage(
                status="unavailable",
                unavailable_reason=error.code.value,
                assignments=(),
                customer_scope_assignment_count=0,
                descendant_scope_assignment_count=0,
            )

        roles = {role.role_id: role for role in inventory.roles}
        target_id = normalize_orgunit_id(chain[-1].id)
        chain_ids = {normalize_orgunit_id(node.id) for node in chain}
        assignments: list[OrgUnitScopedAssignment] = []
        customer_scope = 0
        descendant_scope = 0
        for assignment in inventory.assignments:
            if assignment.scope_type == "CUSTOMER":
                customer_scope += 1
                continue
            if assignment.scope_type != "ORG_UNIT" or assignment.org_unit_id is None:
                continue
            scoped_id = normalize_orgunit_id(assignment.org_unit_id)
            if scoped_id in descendant_ids:
                descendant_scope += 1
                continue
            if scoped_id not in chain_ids:
                continue
            role = roles.get(assignment.role_id)
            assignments.append(
                OrgUnitScopedAssignment(
                    assignment_id=assignment.assignment_id,
                    role_id=assignment.role_id,
                    role_name=role.name if role else None,
                    is_super_admin_role=bool(role and role.is_super_admin_role),
                    assignee_type=assignment.assignee_type,
                    assigned_to=assignment.assigned_to,
                    org_unit_id=assignment.org_unit_id,
                    org_unit_path=path_by_id[scoped_id],
                    inherited=scoped_id != target_id,
                )
            )
        depth = {normalize_orgunit_id(node.id): index for index, node in enumerate(chain)}
        assignments.sort(
            key=lambda item: (
                depth[normalize_orgunit_id(item.org_unit_id)],
                (item.role_name or "").casefold(),
                item.assignment_id,
            )
        )
        return OrgUnitAdminCoverage(
            status="complete",
            unavailable_reason=None,
            assignments=tuple(assignments),
            customer_scope_assignment_count=customer_scope,
            descendant_scope_assignment_count=descendant_scope,
        )

    def _verified_customer_id(self, actor: User, organization_id: UUID) -> str:
        connector = self.db.scalar(
            select(ConnectorConfig).where(
                ConnectorConfig.organization_id == organization_id,
                ConnectorConfig.connector_type == "google_workspace",
            )
        )
        if connector is None or not connector.admin_subject_email:
            raise GoogleWorkspaceError(GoogleWorkspaceErrorCode.CONNECTOR_NOT_CONFIGURED)
        administrator = self.user_lookup.lookup(
            actor=actor,
            organization_id=organization_id,
            email=connector.admin_subject_email,
        )
        return administrator.customer_id

    @staticmethod
    def _close_client(client: Any | None, organization_id: UUID) -> None:
        if client is None:
            return
        close = getattr(client, "close", None)
        if callable(close):
            try:
                close()
            except Exception:
                logger.warning(
                    "Closing Google OU occupancy users client failed organization_id=%s",
                    organization_id,
                )
