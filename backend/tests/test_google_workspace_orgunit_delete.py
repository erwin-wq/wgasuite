"""DIR-003.7 guarded single OU delete with a proven-empty check. All Google calls are mocked."""

from __future__ import annotations

import json
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any
from unittest.mock import patch
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from googleapiclient.errors import HttpError
from httplib2 import Response
from sqlalchemy import select, update
from sqlalchemy.orm import Session

from app.api.deps import get_current_session_binding
from app.connectors.google_workspace_client import GoogleWorkspaceClientFactory
from app.connectors.google_workspace_credentials import (
    CHROMEOS_DEVICE_READONLY_SCOPE,
    DIRECTORY_ORGUNIT_READONLY_SCOPE,
    DIRECTORY_ORGUNIT_WRITE_SCOPE,
    CredentialProviderRegistry,
)
from app.connectors.google_workspace_errors import GoogleWorkspaceError, GoogleWorkspaceErrorCode
from app.main import app
from app.models import (
    AuditEvent,
    ConnectorConfig,
    CustomerMembership,
    GoogleWorkspaceOrgUnitCreationConfirmation,
    GoogleWorkspaceOrgUnitDeleteConfirmation,
    GoogleWorkspaceOrgUnitDescriptionConfirmation,
    GoogleWorkspaceUserCreationConfirmation,
    GoogleWorkspaceUserOrgUnitConfirmation,
    WorkspaceTenantReauthenticationGrant,
)
from app.services.google_workspace_admin_roles import (
    WorkspaceAdminRoleInventory,
    WorkspaceRoleAssignment,
)
from app.services.google_workspace_mutation_safety import (
    BoundedReconciliationWindow,
    conclude_unresolved_confirmation,
    confirmation_token_digest,
    finish_confirmation_execution,
    issue_confirmation,
    reject_pending_confirmation,
)
from app.services.google_workspace_orgunit_delete import (
    TYPED_ACKNOWLEDGEMENT,
    GoogleWorkspaceOrgUnitDeleteService,
    OrgUnitDeleteAmbiguousError,
    OrgUnitDeleteBlockedError,
    OrgUnitDeletePreview,
)
from app.services.google_workspace_orgunit_occupancy import OrgUnitOccupancyUsers
from app.services.google_workspace_orgunits import (
    OrganizationalUnit,
    OrganizationalUnitHierarchy,
    OrganizationalUnitTreeNode,
)
from app.services.google_workspace_user_lifecycle import EXECUTION_LEASE
from app.services.google_workspace_user_lookup import GoogleWorkspaceUserLookupResult
from tests.conftest import DEMO_PASSWORD
from tests.orgunit_write_fakes import FakeAdminRoles
from tests.test_customer_data_scoping import (
    add_membership,
    add_user,
    create_customer,
    create_organization,
    login_headers,
)
from tests.test_google_workspace_connection import create_connector
from tests.test_google_workspace_foundation import (
    FakeBaseCredentials,
    InMemoryCredentialProvider,
    create_tenant_data,
)

SESSION = "session-binding"
OTHER_SESSION = "other-session-binding"
CUSTOMER = "C0synthetic"
ADMIN_ID = "admin-1"
ROOT = OrganizationalUnit("id:00root", "example.com", None, "/", None, None)
TARGET = OrganizationalUnit("id:03target", "QA-Delete", "Synthetic", "/QA-Delete", "id:00root", "/")
CHILD = OrganizationalUnit(
    "id:04child", "Child", None, "/QA-Delete/Child", "id:03target", "/QA-Delete"
)
GUESTS = OrganizationalUnit(
    "id:05guests", "Workspace Guests", None, "/Workspace Guests", "id:00root", "/"
)
TYPED = "DELETE OU /QA-Delete"


def http_error(status: int, reason: str | None = None) -> HttpError:
    content = json.dumps({"error": {"errors": [{"reason": reason}]}}).encode() if reason else b"{}"
    return HttpError(Response({"status": str(status)}), content)


def users(direct: int = 0, *, status: str = "complete", excluded: int = 0) -> OrgUnitOccupancyUsers:
    return OrgUnitOccupancyUsers(
        status=status,  # type: ignore[arg-type]
        direct_user_count=direct,
        subtree_user_count=direct,
        excluded_user_count=excluded,
        pages_read=1,
        page_budget=20,
        page_size=500,
    )


def scoped_assignment(org_unit_id: str | None, scope: str = "ORG_UNIT") -> WorkspaceRoleAssignment:
    return WorkspaceRoleAssignment(
        assignment_id=f"assignment-{uuid4().hex[:6]}",
        role_id="role-9",
        assigned_to="100000000000000000077",
        assignee_type="USER",
        scope_type=scope,  # type: ignore[arg-type]
        org_unit_id=org_unit_id,
        condition=None,
    )


@dataclass
class OuState:
    units: dict[str, OrganizationalUnit] = field(
        default_factory=lambda: {unit.id: unit for unit in (ROOT, TARGET, GUESTS)}
    )
    users: OrgUnitOccupancyUsers | Exception = field(default_factory=users)
    device_pages: list[Any] = field(default_factory=lambda: [{"chromeosdevices": []}])
    device_factory_error: Exception | None = None
    role_assignments: tuple[WorkspaceRoleAssignment, ...] | Exception = ()
    delete_response: Any = ""
    get_error: Exception | None = None
    lookup_customer: str = CUSTOMER


class FakeOrgUnits:
    def __init__(self, state: OuState) -> None:
        self.state = state
        self.get_calls: list[dict[str, Any]] = []
        self.hierarchy_calls = 0

    def get_organizational_unit(self, **kwargs: Any) -> OrganizationalUnit:
        self.get_calls.append(kwargs)
        if self.state.get_error is not None:
            raise self.state.get_error
        unit = self.state.units.get(kwargs["org_unit_id"])
        if unit is None:
            raise GoogleWorkspaceError(GoogleWorkspaceErrorCode.GOOGLE_ORGUNIT_NOT_FOUND)
        return unit

    def list_hierarchy_for_verified_customer(self, **kwargs: Any) -> OrganizationalUnitHierarchy:
        assert kwargs["customer_id"] == CUSTOMER
        self.hierarchy_calls += 1
        units = list(self.state.units.values())

        def build(unit: OrganizationalUnit) -> OrganizationalUnitTreeNode:
            children = tuple(build(child) for child in units if child.parent_id == unit.id)
            return OrganizationalUnitTreeNode(**unit.__dict__, children=children)

        roots = tuple(build(unit) for unit in units if unit.parent_id is None)
        return OrganizationalUnitHierarchy(roots=roots, total=len(units))


class FakeOccupancy:
    def __init__(self, state: OuState) -> None:
        self.state = state
        self.calls: list[dict[str, Any]] = []

    def count_users(self, **kwargs: Any) -> OrgUnitOccupancyUsers:
        self.calls.append(kwargs)
        if isinstance(self.state.users, Exception):
            raise self.state.users
        return self.state.users


class FakeRoles(FakeAdminRoles):
    def __init__(self, state: OuState) -> None:
        super().__init__(ADMIN_ID)
        self.state = state

    def list_inventory_for_verified_customer(self, **kwargs: Any) -> WorkspaceAdminRoleInventory:
        assert kwargs["customer_id"] == CUSTOMER
        if isinstance(self.state.role_assignments, Exception):
            raise self.state.role_assignments
        return WorkspaceAdminRoleInventory(
            roles=(),
            assignments=(
                scoped_assignment(None, "CUSTOMER"),
                *self.state.role_assignments,
            ),
        )


class FakeRequest:
    def __init__(self, call: dict[str, Any], response: Any) -> None:
        self.call = call
        self.response = response

    def execute(self, **kwargs: Any) -> Any:
        self.call["execute_kwargs"] = kwargs
        if isinstance(self.response, Exception):
            raise self.response
        return self.response


class FakeDirectoryClient:
    def __init__(self, factory: FakeFactory, kind: str) -> None:
        self.factory = factory
        self.kind = kind
        self.closed = False

    def chromeosdevices(self) -> Any:
        assert self.kind == "devices"
        factory = self.factory

        class Devices:
            def list(self, **kwargs: Any) -> FakeRequest:
                call = {"method": "chromeosdevices.list", "kwargs": kwargs}
                factory.calls.append(call)
                pages = factory.state.device_pages
                index = sum(1 for c in factory.calls if c["method"] == "chromeosdevices.list") - 1
                return FakeRequest(call, pages[min(index, len(pages) - 1)])

        return Devices()

    def orgunits(self) -> Any:
        assert self.kind == "write"
        factory = self.factory

        class OrgUnits:
            def delete(self, **kwargs: Any) -> FakeRequest:
                call = {"method": "orgunits.delete", "kwargs": kwargs}
                factory.calls.append(call)
                response = factory.state.delete_response
                if not isinstance(response, Exception):
                    factory.state.units.pop(kwargs["orgUnitPath"], None)
                return FakeRequest(call, response)

        return OrgUnits()

    def close(self) -> None:
        self.closed = True


class FakeFactory:
    def __init__(self, state: OuState) -> None:
        self.state = state
        self.calls: list[dict[str, Any]] = []
        self.check_factory_calls: list[dict[str, Any]] = []
        self.write_factory_calls: list[dict[str, Any]] = []

    def for_orgunit_delete_checks(self, **kwargs: Any) -> FakeDirectoryClient:
        self.check_factory_calls.append(kwargs)
        if self.state.device_factory_error is not None:
            raise self.state.device_factory_error
        return FakeDirectoryClient(self, "devices")

    def for_orgunit_delete(self, **kwargs: Any) -> FakeDirectoryClient:
        self.write_factory_calls.append(kwargs)
        return FakeDirectoryClient(self, "write")

    def deletes(self) -> list[dict[str, Any]]:
        return [call for call in self.calls if call["method"] == "orgunits.delete"]

    def device_lists(self) -> list[dict[str, Any]]:
        return [call for call in self.calls if call["method"] == "chromeosdevices.list"]


class FakeLookup:
    def __init__(self, state: OuState) -> None:
        self.state = state

    def lookup(self, **kwargs: Any) -> GoogleWorkspaceUserLookupResult:
        assert kwargs["email"] == "admin@example.com"
        return GoogleWorkspaceUserLookupResult(
            id=ADMIN_ID,
            customer_id=self.state.lookup_customer,
            full_name="Admin",
            primary_email="admin@example.com",
            aliases=[],
            non_editable_aliases=[],
            suspended=False,
            archived=False,
            org_unit_path="/",
            is_mailbox_setup=True,
            matched_by="primary_email",
            is_super_admin=True,
            is_delegated_admin=False,
            is_guest_user=False,
        )


@dataclass
class Setup:
    service: GoogleWorkspaceOrgUnitDeleteService
    state: OuState
    factory: FakeFactory
    orgunits: FakeOrgUnits
    occupancy: FakeOccupancy
    roles: FakeRoles
    actor: Any
    organization: Any
    connector: ConnectorConfig


def setup_service(db: Session, state: OuState | None = None) -> Setup:
    connector, actor = create_connector(db)
    state = state or OuState()
    factory = FakeFactory(state)
    orgunits = FakeOrgUnits(state)
    occupancy = FakeOccupancy(state)
    roles = FakeRoles(state)
    service = GoogleWorkspaceOrgUnitDeleteService(
        db,
        factory,  # type: ignore[arg-type]
        FakeLookup(state),  # type: ignore[arg-type]
        SimpleNamespace(
            google_workspace_recovery_lockdown=False,
            workspace_tenant_removal_reauthentication_minutes=5,
        ),  # type: ignore[arg-type]
        orgunits=orgunits,  # type: ignore[arg-type]
        occupancy=occupancy,  # type: ignore[arg-type]
        admin_roles=roles,  # type: ignore[arg-type]
        reconciliation_window=lambda: BoundedReconciliationWindow(
            poll_delays=(0.0, 0.5), sleeper=lambda _seconds: None
        ),
    )
    return Setup(
        service,
        state,
        factory,
        orgunits,
        occupancy,
        roles,
        actor,
        connector.organization,
        connector,
    )


def reauthenticate(setup: Setup, *, org_unit_id: str = TARGET.id, session: str = SESSION) -> str:
    return setup.service.reauthenticate(
        actor=setup.actor,
        organization_id=setup.organization.id,
        org_unit_id=org_unit_id,
        password=DEMO_PASSWORD,
        session_binding=session,
    ).reauthentication_token


def preview(
    setup: Setup, *, session: str = SESSION, token: str | None = None
) -> OrgUnitDeletePreview:
    return setup.service.preview(
        actor=setup.actor,
        organization_id=setup.organization.id,
        org_unit_id=TARGET.id,
        reauthentication_token=token
        if token is not None
        else reauthenticate(setup, session=session),
        session_binding=session,
    )


def execute(
    setup: Setup, result: OrgUnitDeletePreview, *, session: str = SESSION, typed: str = TYPED
) -> Any:
    return setup.service.execute(
        actor=setup.actor,
        organization_id=setup.organization.id,
        confirmation_token=result.confirmation_token,
        typed_confirmation=typed,
        session_binding=session,
    )


def check(setup: Setup, org_unit_id: str = TARGET.id) -> Any:
    return setup.service.check(
        actor=setup.actor, organization_id=setup.organization.id, org_unit_id=org_unit_id
    )


def confirmation(db: Session) -> GoogleWorkspaceOrgUnitDeleteConfirmation:
    return db.scalars(select(GoogleWorkspaceOrgUnitDeleteConfirmation)).one()


def statuses(result: Any) -> dict[str, str]:
    return {item.key: item.status for item in result.checks}


# --- emptiness check -----------------------------------------------------------------------


def test_check_proves_all_four_checks_empty_with_read_only_calls(db_session: Session) -> None:
    setup = setup_service(db_session)

    result = check(setup)

    assert result.deletable is True and result.blocking_code is None
    assert statuses(result) == {
        "users": "empty",
        "child_org_units": "empty",
        "chromeos_devices": "empty",
        "admin_role_assignments": "empty",
    }
    assert all(item.count == 0 and item.count_complete for item in result.checks)
    details = {item.key: item.detail for item in result.checks}
    assert details["admin_role_assignments"] == ("No admin role assignments scoped to this OU.")
    assert result.typed_confirmation == TYPED
    assert setup.occupancy.calls[0]["path"] == "/QA-Delete"
    assert setup.occupancy.calls[0]["customer_id"] == CUSTOMER
    [device_list] = setup.factory.device_lists()
    assert device_list["kwargs"]["customerId"] == CUSTOMER
    assert device_list["kwargs"]["orgUnitPath"] == TARGET.id
    assert device_list["kwargs"]["includeChildOrgunits"] is False
    assert device_list["execute_kwargs"] == {"num_retries": 0}
    assert setup.factory.check_factory_calls[0]["scopes"] == (CHROMEOS_DEVICE_READONLY_SCOPE,)
    assert setup.factory.deletes() == [] and setup.factory.write_factory_calls == []
    assert db_session.scalars(select(GoogleWorkspaceOrgUnitDeleteConfirmation)).all() == []


@pytest.mark.parametrize(
    "mutate, key, count",
    [
        (lambda s: setattr(s, "users", users(2)), "users", 2),
        (lambda s: s.units.__setitem__(CHILD.id, CHILD), "child_org_units", 1),
        (
            lambda s: setattr(
                s, "device_pages", [{"chromeosdevices": [{"deviceId": "d1"}, {"deviceId": "d2"}]}]
            ),
            "chromeos_devices",
            2,
        ),
        (
            lambda s: setattr(s, "role_assignments", (scoped_assignment("03target"),)),
            "admin_role_assignments",
            1,
        ),
    ],
)
def test_any_non_empty_check_blocks_the_delete(
    db_session: Session, mutate: Any, key: str, count: int
) -> None:
    setup = setup_service(db_session)
    mutate(setup.state)

    result = check(setup)

    assert result.deletable is False
    assert result.blocking_code == "google_orgunit_delete_not_empty"
    [item] = [item for item in result.checks if item.key == key]
    assert item.status == "not_empty" and item.count == count
    with pytest.raises(OrgUnitDeleteBlockedError) as raised:
        preview(setup)
    assert raised.value.code == GoogleWorkspaceErrorCode.GOOGLE_ORGUNIT_DELETE_NOT_EMPTY
    assert setup.factory.deletes() == []


@pytest.mark.parametrize(
    "device_factory_error, device_page, reason",
    [
        (
            GoogleWorkspaceError(GoogleWorkspaceErrorCode.DELEGATION_REJECTED),
            None,
            "delegation_rejected",
        ),
        (None, http_error(403, "insufficientPermissions"), "missing_scope_or_permission"),
        (None, http_error(403), "google_forbidden"),
        (None, http_error(503), "google_service_unavailable"),
        (None, TimeoutError("timed out"), "google_timeout"),
        (None, ["not", "a", "dict"], "google_api_error"),
    ],
)
def test_device_check_that_cannot_run_is_unverifiable_never_empty(
    db_session: Session, device_factory_error: Any, device_page: Any, reason: str
) -> None:
    setup = setup_service(db_session)
    setup.state.device_factory_error = device_factory_error
    if device_page is not None:
        setup.state.device_pages = [device_page]

    result = check(setup)

    [devices] = [item for item in result.checks if item.key == "chromeos_devices"]
    assert devices.status == "unverifiable"
    assert devices.count is None
    assert devices.unverifiable_reason == reason
    assert "admin.directory.device.chromeos.readonly" in devices.detail
    assert result.deletable is False
    assert result.blocking_code == "google_orgunit_delete_emptiness_unproven"
    reauth = reauthenticate(setup)
    with pytest.raises(OrgUnitDeleteBlockedError) as raised:
        preview(setup, token=reauth)
    assert raised.value.code == GoogleWorkspaceErrorCode.GOOGLE_ORGUNIT_DELETE_EMPTINESS_UNPROVEN
    # A refused preview does not burn the reauthentication grant.
    grant = db_session.scalars(select(WorkspaceTenantReauthenticationGrant)).one()
    assert grant.consumed_at is None
    assert setup.factory.deletes() == []


def test_device_pagination_counts_every_page_and_budget_is_a_lower_bound(
    db_session: Session,
) -> None:
    setup = setup_service(db_session)
    setup.state.device_pages = [
        {"chromeosdevices": [{"deviceId": "d1"}], "nextPageToken": "p2"},
        {"chromeosdevices": [{"deviceId": "d2"}]},
    ]
    result = check(setup)
    [devices] = [item for item in result.checks if item.key == "chromeos_devices"]
    assert (devices.status, devices.count, devices.count_complete) == ("not_empty", 2, True)
    assert setup.factory.device_lists()[1]["kwargs"]["pageToken"] == "p2"

    setup.service.device_page_budget = 1
    setup.state.device_pages = [{"chromeosdevices": [], "nextPageToken": "again"}]
    setup.factory.calls.clear()
    # An empty first page with more pages over budget is not proof of emptiness.
    result = check(setup)
    [devices] = [item for item in result.checks if item.key == "chromeos_devices"]
    assert (devices.status, devices.unverifiable_reason) == (
        "unverifiable",
        "device_count_incomplete",
    )
    assert result.deletable is False


def test_repeated_device_page_token_fails_closed(db_session: Session) -> None:
    setup = setup_service(db_session)
    setup.state.device_pages = [{"chromeosdevices": [], "nextPageToken": "same"}]
    result = check(setup)
    [devices] = [item for item in result.checks if item.key == "chromeos_devices"]
    assert devices.status == "unverifiable"
    assert devices.unverifiable_reason == "google_page_token_invalid"


def test_incomplete_or_failed_user_count_is_never_empty(db_session: Session) -> None:
    setup = setup_service(db_session)
    setup.state.users = users(0, status="incomplete")
    [user_check] = [item for item in check(setup).checks if item.key == "users"]
    assert (user_check.status, user_check.unverifiable_reason) == (
        "unverifiable",
        "user_count_incomplete",
    )

    setup.state.users = users(7, status="incomplete")
    [user_check] = [item for item in check(setup).checks if item.key == "users"]
    assert (user_check.status, user_check.count, user_check.count_complete) == (
        "not_empty",
        7,
        False,
    )

    setup.state.users = GoogleWorkspaceError(GoogleWorkspaceErrorCode.GOOGLE_TIMEOUT)
    [user_check] = [item for item in check(setup).checks if item.key == "users"]
    assert user_check.status == "unverifiable"

    setup.state.users = GoogleWorkspaceError(GoogleWorkspaceErrorCode.GOOGLE_TENANT_MISMATCH)
    with pytest.raises(GoogleWorkspaceError) as raised:
        check(setup)
    assert raised.value.code == GoogleWorkspaceErrorCode.GOOGLE_TENANT_MISMATCH


def test_role_check_failures_and_unattributable_scopes_are_unverifiable(
    db_session: Session,
) -> None:
    setup = setup_service(db_session)
    setup.state.role_assignments = GoogleWorkspaceError(
        GoogleWorkspaceErrorCode.MISSING_SCOPE_OR_PERMISSION
    )
    assert statuses(check(setup))["admin_role_assignments"] == "unverifiable"

    setup.state.role_assignments = (scoped_assignment(None, "UNKNOWN"),)
    assert statuses(check(setup))["admin_role_assignments"] == "unverifiable"

    # Assignments scoped to another OU do not block.
    setup.state.role_assignments = (scoped_assignment("id:other"),)
    assert statuses(check(setup))["admin_role_assignments"] == "empty"


@pytest.mark.parametrize("unit", [ROOT, GUESTS])
def test_root_and_workspace_guests_are_protected(db_session: Session, unit: Any) -> None:
    setup = setup_service(db_session)
    with pytest.raises(GoogleWorkspaceError) as raised:
        check(setup, unit.id)
    assert raised.value.code == GoogleWorkspaceErrorCode.GOOGLE_ORGUNIT_DELETE_TARGET_PROTECTED
    assert setup.orgunits.hierarchy_calls == 0
    assert setup.factory.check_factory_calls == []


def test_guests_descendant_is_protected(db_session: Session) -> None:
    descendant = OrganizationalUnit(
        "id:06g", "Sub", None, "/Workspace Guests/Sub", GUESTS.id, GUESTS.path
    )
    setup = setup_service(db_session)
    setup.state.units[descendant.id] = descendant
    with pytest.raises(GoogleWorkspaceError) as raised:
        check(setup, descendant.id)
    assert raised.value.code == GoogleWorkspaceErrorCode.GOOGLE_ORGUNIT_DELETE_TARGET_PROTECTED


def test_delegated_role_is_not_enough_super_admin_is_required(db_session: Session) -> None:
    setup = setup_service(db_session)
    setup.roles.grant("ORGANIZATION_UNITS_DELETE", "ORGANIZATION_UNITS_RETRIEVE", "USERS_RETRIEVE")
    with pytest.raises(GoogleWorkspaceError) as raised:
        check(setup)
    assert raised.value.code == GoogleWorkspaceErrorCode.GOOGLE_ORGUNIT_DELETE_PRIVILEGE_REQUIRED
    assert setup.orgunits.get_calls == []

    setup.service.admin_roles = None
    with pytest.raises(GoogleWorkspaceError) as raised:
        check(setup)
    assert raised.value.code == GoogleWorkspaceErrorCode.GOOGLE_ORGUNIT_DELETE_PRIVILEGE_REQUIRED


def test_invalid_org_unit_id_is_refused_before_google(db_session: Session) -> None:
    setup = setup_service(db_session)
    with pytest.raises(GoogleWorkspaceError) as raised:
        check(setup, "id:bad/../x")
    assert raised.value.code == GoogleWorkspaceErrorCode.GOOGLE_RESOURCE_ID_INVALID
    assert setup.orgunits.get_calls == []


def test_customer_user_cannot_use_the_service(db_session: Session) -> None:
    setup = setup_service(db_session)
    operator = add_user(db_session, "ou-delete-operator@example.test")
    add_membership(db_session, operator, str(setup.organization.customer_id), "customer_user")
    with pytest.raises(GoogleWorkspaceError) as raised:
        setup.service.check(
            actor=operator, organization_id=setup.organization.id, org_unit_id=TARGET.id
        )
    assert raised.value.code == GoogleWorkspaceErrorCode.ORGANIZATION_ACCESS_DENIED
    assert setup.orgunits.get_calls == []


# --- preview / execute ---------------------------------------------------------------------


def test_happy_path_sends_exactly_one_no_retry_delete_and_rejects_replay(
    db_session: Session,
) -> None:
    setup = setup_service(db_session)

    result = preview(setup)
    row = confirmation(db_session)
    assert row.token_digest != result.confirmation_token
    assert len(row.token_digest) == 64
    assert row.status == "pending"
    assert row.connector_config_revision == setup.connector.connection_config_revision
    assert row.session_binding_digest == SESSION
    assert row.reauthentication_grant_id is not None
    assert (row.target_org_unit_id, row.target_path, row.parent_path) == (
        TARGET.id,
        TARGET.path,
        "/",
    )
    assert result.typed_confirmation == TYPED
    assert setup.factory.deletes() == []

    outcome = execute(setup, result)

    assert outcome.outcome == "deleted" and outcome.path == TARGET.path
    [delete] = setup.factory.deletes()
    assert delete["kwargs"] == {"customerId": CUSTOMER, "orgUnitPath": TARGET.id}
    assert delete["execute_kwargs"] == {"num_retries": 0}
    assert setup.factory.write_factory_calls[0]["scopes"] == (DIRECTORY_ORGUNIT_WRITE_SCOPE,)
    # Evidence was gathered at preview and again immediately before the delete.
    assert len(setup.factory.device_lists()) == 2
    db_session.refresh(row)
    assert row.status == "succeeded" and row.consumed_at is not None

    with pytest.raises(GoogleWorkspaceError) as replay:
        execute(setup, result)
    assert replay.value.code == GoogleWorkspaceErrorCode.GOOGLE_ORGUNIT_DELETE_CONFIRMATION_USED
    assert len(setup.factory.deletes()) == 1


def test_preview_requires_a_reauthentication_grant_for_this_exact_ou(db_session: Session) -> None:
    setup = setup_service(db_session)
    with pytest.raises(GoogleWorkspaceError) as missing:
        setup.service.preview(
            actor=setup.actor,
            organization_id=setup.organization.id,
            org_unit_id=TARGET.id,
            reauthentication_token=None,
            session_binding=SESSION,
        )
    assert (
        missing.value.code
        == GoogleWorkspaceErrorCode.GOOGLE_ORGUNIT_DELETE_REAUTHENTICATION_REQUIRED
    )

    other = OrganizationalUnit("id:07other", "Other", None, "/Other", ROOT.id, "/")
    setup.state.units[other.id] = other
    other_grant = reauthenticate(setup, org_unit_id=other.id)
    with pytest.raises(GoogleWorkspaceError) as wrong_target:
        preview(setup, token=other_grant)
    assert (
        wrong_target.value.code
        == GoogleWorkspaceErrorCode.GOOGLE_ORGUNIT_DELETE_REAUTHENTICATION_REQUIRED
    )
    other_session = reauthenticate(setup, session=OTHER_SESSION)
    with pytest.raises(GoogleWorkspaceError):
        preview(setup, token=other_session)

    with pytest.raises(GoogleWorkspaceError) as bad_password:
        setup.service.reauthenticate(
            actor=setup.actor,
            organization_id=setup.organization.id,
            org_unit_id=TARGET.id,
            password="wrong-password",
            session_binding=SESSION,
        )
    assert (
        bad_password.value.code
        == GoogleWorkspaceErrorCode.GOOGLE_ORGUNIT_DELETE_REAUTHENTICATION_FAILED
    )


def test_reauthentication_grant_is_single_use(db_session: Session) -> None:
    setup = setup_service(db_session)
    token = reauthenticate(setup)
    preview(setup, token=token)
    with pytest.raises(GoogleWorkspaceError) as reused:
        preview(setup, token=token)
    assert (
        reused.value.code
        == GoogleWorkspaceErrorCode.GOOGLE_ORGUNIT_DELETE_REAUTHENTICATION_REQUIRED
    )


def test_typed_confirmation_must_match_the_path(db_session: Session) -> None:
    setup = setup_service(db_session)
    result = preview(setup)
    for typed in ("DELETE OU /qa-delete", "DELETE /QA-Delete", "", "DELETE OU /QA-Delete/x"):
        with pytest.raises(GoogleWorkspaceError) as raised:
            execute(setup, result, typed=typed)
        assert (
            raised.value.code
            == GoogleWorkspaceErrorCode.GOOGLE_ORGUNIT_DELETE_TYPED_CONFIRMATION_INVALID
        )
    assert setup.factory.deletes() == []
    assert confirmation(db_session).status == "pending"
    execute(setup, result, typed=f"  {TYPED} ")
    assert len(setup.factory.deletes()) == 1


@pytest.mark.parametrize(
    "mutate, code",
    [
        (
            lambda s: setattr(s, "device_pages", [{"chromeosdevices": [{"deviceId": "d1"}]}]),
            GoogleWorkspaceErrorCode.GOOGLE_ORGUNIT_DELETE_NOT_EMPTY,
        ),
        (
            lambda s: setattr(
                s,
                "device_factory_error",
                GoogleWorkspaceError(GoogleWorkspaceErrorCode.DELEGATION_REJECTED),
            ),
            GoogleWorkspaceErrorCode.GOOGLE_ORGUNIT_DELETE_EMPTINESS_UNPROVEN,
        ),
        (
            lambda s: setattr(s, "users", users(1)),
            GoogleWorkspaceErrorCode.GOOGLE_ORGUNIT_DELETE_NOT_EMPTY,
        ),
        (
            lambda s: s.units.__setitem__(CHILD.id, CHILD),
            GoogleWorkspaceErrorCode.GOOGLE_ORGUNIT_DELETE_NOT_EMPTY,
        ),
        (
            lambda s: s.units.__setitem__(
                TARGET.id, replace(TARGET, name="Renamed", path="/Renamed")
            ),
            GoogleWorkspaceErrorCode.GOOGLE_ORGUNIT_DELETE_STATE_CHANGED,
        ),
        (
            lambda s: s.units.pop(TARGET.id),
            GoogleWorkspaceErrorCode.GOOGLE_ORGUNIT_NOT_FOUND,
        ),
    ],
)
def test_emptiness_is_reverified_right_before_the_delete(
    db_session: Session, mutate: Any, code: GoogleWorkspaceErrorCode
) -> None:
    setup = setup_service(db_session)
    result = preview(setup)
    mutate(setup.state)

    with pytest.raises(GoogleWorkspaceError) as raised:
        execute(setup, result)

    assert raised.value.code == code
    assert setup.factory.deletes() == []
    assert setup.factory.write_factory_calls == []
    assert confirmation(db_session).status == "rejected"


def test_session_or_connector_change_rejects_before_any_google_client(db_session: Session) -> None:
    setup = setup_service(db_session)
    result = preview(setup)
    calls_before = (len(setup.orgunits.get_calls), len(setup.factory.check_factory_calls))

    with pytest.raises(GoogleWorkspaceError) as raised:
        execute(setup, result, session=OTHER_SESSION)
    assert raised.value.code == GoogleWorkspaceErrorCode.GOOGLE_ORGUNIT_DELETE_STATE_CHANGED
    assert (len(setup.orgunits.get_calls), len(setup.factory.check_factory_calls)) == calls_before
    assert confirmation(db_session).status == "rejected"

    second = setup_service(db_session)
    result = preview(second)
    second.connector.connection_config_revision += 1
    db_session.commit()
    with pytest.raises(GoogleWorkspaceError) as revision:
        execute(second, result)
    assert revision.value.code == GoogleWorkspaceErrorCode.GOOGLE_ORGUNIT_DELETE_STATE_CHANGED
    assert second.factory.deletes() == []


def test_expired_and_unknown_tokens_never_write(db_session: Session) -> None:
    setup = setup_service(db_session)
    result = preview(setup)
    db_session.execute(
        update(GoogleWorkspaceOrgUnitDeleteConfirmation).values(
            expires_at=datetime.now(UTC) - timedelta(seconds=1)
        )
    )
    db_session.commit()
    with pytest.raises(GoogleWorkspaceError) as expired:
        execute(setup, result)
    assert expired.value.code == GoogleWorkspaceErrorCode.GOOGLE_ORGUNIT_DELETE_CONFIRMATION_EXPIRED
    assert confirmation(db_session).status == "expired"

    with pytest.raises(GoogleWorkspaceError) as invalid:
        setup.service.execute(
            actor=setup.actor,
            organization_id=setup.organization.id,
            confirmation_token=issue_confirmation().token,
            typed_confirmation=TYPED,
            session_binding=SESSION,
        )
    assert invalid.value.code == GoogleWorkspaceErrorCode.GOOGLE_ORGUNIT_DELETE_CONFIRMATION_INVALID
    assert setup.factory.deletes() == []


@pytest.mark.parametrize(
    "response, code, status",
    [
        (http_error(400), GoogleWorkspaceErrorCode.GOOGLE_ORGUNIT_DELETE_REJECTED, "failed"),
        (http_error(412), GoogleWorkspaceErrorCode.GOOGLE_ORGUNIT_DELETE_REJECTED, "failed"),
        (http_error(404), GoogleWorkspaceErrorCode.GOOGLE_ORGUNIT_NOT_FOUND, "failed"),
        (http_error(403), GoogleWorkspaceErrorCode.GOOGLE_FORBIDDEN, "failed"),
        (http_error(429), GoogleWorkspaceErrorCode.GOOGLE_RATE_LIMITED, "failed"),
    ],
)
def test_definitive_delete_rejections_fail_without_retry(
    db_session: Session, response: Any, code: GoogleWorkspaceErrorCode, status: str
) -> None:
    setup = setup_service(db_session)
    setup.state.delete_response = response
    result = preview(setup)
    with pytest.raises(GoogleWorkspaceError) as raised:
        execute(setup, result)
    assert raised.value.code == code
    assert not isinstance(raised.value, OrgUnitDeleteAmbiguousError)
    assert len(setup.factory.deletes()) == 1
    assert confirmation(db_session).status == status


@pytest.mark.parametrize("response", [http_error(503), TimeoutError("timed out"), OSError("reset")])
def test_ambiguous_delete_is_unknown_with_correlation_and_never_retried(
    db_session: Session, response: Any
) -> None:
    setup = setup_service(db_session)
    setup.state.delete_response = response
    result = preview(setup)
    with pytest.raises(OrgUnitDeleteAmbiguousError) as raised:
        execute(setup, result)
    row = confirmation(db_session)
    assert raised.value.correlation_id == str(row.id)
    assert row.status == "unknown"
    assert len(setup.factory.deletes()) == 1

    # An unresolved delete blocks a new preview of the same OU.
    with pytest.raises(GoogleWorkspaceError) as blocked:
        preview(setup)
    assert blocked.value.code == GoogleWorkspaceErrorCode.GOOGLE_ORGUNIT_DELETE_UNRESOLVED


def test_active_ou_write_into_the_target_blocks_the_delete(db_session: Session) -> None:
    setup = setup_service(db_session)
    move = GoogleWorkspaceUserOrgUnitConfirmation(
        organization_id=setup.organization.id,
        customer_id=setup.organization.customer_id,
        connector_config_id=setup.connector.id,
        actor_user_id=setup.actor.id,
        google_customer_id=CUSTOMER,
        target_google_id="100000000000000000005",
        target_primary_email="synthetic.user@example.com",
        expected_source_path="/",
        destination_org_unit_id="03target",
        destination_path=TARGET.path,
        token_digest=uuid4().hex + uuid4().hex,
        status="pending",
        expires_at=datetime.now(UTC) + timedelta(minutes=5),
    )
    db_session.add(move)
    db_session.commit()
    with pytest.raises(GoogleWorkspaceError) as raised:
        preview(setup)
    assert raised.value.code == GoogleWorkspaceErrorCode.GOOGLE_ORGUNIT_DELETE_IN_PROGRESS
    move.status = "failed"
    db_session.commit()
    preview(setup)


def _in_flight_ou_write(setup: Setup, kind: str, status: str, *, aged: bool) -> Any:
    """An executing/unknown OU write into the delete target, fresh or past its recovery age."""

    now = datetime.now(UTC)
    # unknown recovers once its 5-minute window expired; executing once past the lease.
    expires_at = now - timedelta(seconds=1) if aged else now + timedelta(minutes=5)
    consumed_at = (
        now - EXECUTION_LEASE - timedelta(seconds=1) if aged else now - timedelta(seconds=5)
    )
    common: dict[str, Any] = {
        "organization_id": setup.organization.id,
        "customer_id": setup.organization.customer_id,
        "connector_config_id": setup.connector.id,
        "actor_user_id": setup.actor.id,
        "google_customer_id": CUSTOMER,
        "token_digest": uuid4().hex + uuid4().hex,
        "status": status,
        "expires_at": expires_at,
        "consumed_at": consumed_at,
    }
    if kind == "move":
        return GoogleWorkspaceUserOrgUnitConfirmation(
            target_google_id="100000000000000000005",
            target_primary_email="synthetic.user@example.com",
            expected_source_path="/",
            destination_org_unit_id=TARGET.id,
            destination_path=TARGET.path,
            **common,
        )
    if kind == "create":
        return GoogleWorkspaceOrgUnitCreationConfirmation(
            parent_org_unit_id=TARGET.id,
            parent_path=TARGET.path,
            requested_name="Synthetic child",
            expected_path=f"{TARGET.path}/Synthetic child",
            expected_path_key=f"{TARGET.path}/synthetic child".casefold(),
            **common,
        )
    return GoogleWorkspaceOrgUnitDescriptionConfirmation(
        target_org_unit_id=TARGET.id,
        target_name=TARGET.name,
        target_path=TARGET.path,
        requested_description="Synthetic description",
        **common,
    )


@pytest.mark.parametrize("kind", ["move", "create", "description"])
@pytest.mark.parametrize("status", ["unknown", "executing"])
def test_fresh_in_flight_ou_write_blocks_the_delete_but_an_aged_one_does_not(
    db_session: Session, kind: str, status: str
) -> None:
    setup = setup_service(db_session)
    fresh = _in_flight_ou_write(setup, kind, status, aged=False)
    db_session.add(fresh)
    db_session.commit()
    with pytest.raises(GoogleWorkspaceError) as raised:
        preview(setup)
    assert raised.value.code == GoogleWorkspaceErrorCode.GOOGLE_ORGUNIT_DELETE_IN_PROGRESS

    # The owning family recovers such a row by a new preview once it is stale in flight, so
    # the delete must agree and no longer treat it as active forever.
    aged = _in_flight_ou_write(setup, kind, status, aged=True)
    fresh.expires_at = aged.expires_at
    fresh.consumed_at = aged.consumed_at
    db_session.commit()
    assert preview(setup).org_unit_id == TARGET.id


@pytest.mark.parametrize("status", ["unknown", "executing"])
def test_user_creation_in_flight_row_stays_strict_for_the_delete(
    db_session: Session, status: str
) -> None:
    setup = setup_service(db_session)
    now = datetime.now(UTC)
    creation = GoogleWorkspaceUserCreationConfirmation(
        organization_id=setup.organization.id,
        customer_id=setup.organization.customer_id,
        connector_config_id=setup.connector.id,
        connector_config_revision=setup.connector.connection_config_revision,
        actor_user_id=setup.actor.id,
        google_customer_id=CUSTOMER,
        target_primary_email="synthetic.new@example.com",
        target_email_key="synthetic.new@example.com",
        given_name="Synthetic",
        family_name="User",
        domain_name="example.com",
        org_unit_id=TARGET.id,
        org_unit_path=TARGET.path,
        token_digest=uuid4().hex + uuid4().hex,
        status=status,
        expires_at=now - timedelta(seconds=1),
        consumed_at=now - EXECUTION_LEASE - timedelta(seconds=1),
    )
    db_session.add(creation)
    db_session.commit()
    with pytest.raises(GoogleWorkspaceError) as raised:
        preview(setup)
    assert raised.value.code == GoogleWorkspaceErrorCode.GOOGLE_ORGUNIT_DELETE_IN_PROGRESS


# --- reconciliation ------------------------------------------------------------------------


def _unknown(setup: Setup) -> OrgUnitDeletePreview:
    setup.state.delete_response = TimeoutError("timed out")
    result = preview(setup)
    with pytest.raises(OrgUnitDeleteAmbiguousError):
        execute(setup, result)
    return result


def test_reconcile_observes_absence_read_only(db_session: Session) -> None:
    setup = setup_service(db_session)
    result = _unknown(setup)
    setup.state.units.pop(TARGET.id)

    outcome = setup.service.reconcile(
        actor=setup.actor,
        organization_id=setup.organization.id,
        confirmation_token=result.confirmation_token,
    )

    assert outcome.status == "observed_deleted_unattributed"
    assert outcome.previous_status == "unknown"
    assert confirmation(db_session).status == "reconciled"
    assert len(setup.factory.deletes()) == 1


def test_reconcile_present_after_window_is_failed_not_retried(db_session: Session) -> None:
    setup = setup_service(db_session)
    result = _unknown(setup)
    outcome = setup.service.reconcile(
        actor=setup.actor,
        organization_id=setup.organization.id,
        confirmation_token=result.confirmation_token,
    )
    assert outcome.status == "observed_present"
    assert outcome.attempts == 2
    assert confirmation(db_session).status == "failed"
    assert len(setup.factory.deletes()) == 1


def test_reconcile_without_observation_stays_unknown(db_session: Session) -> None:
    setup = setup_service(db_session)
    result = _unknown(setup)
    setup.state.get_error = GoogleWorkspaceError(
        GoogleWorkspaceErrorCode.GOOGLE_TIMEOUT, retryable=True
    )
    outcome = setup.service.reconcile(
        actor=setup.actor,
        organization_id=setup.organization.id,
        confirmation_token=result.confirmation_token,
    )
    assert outcome.status == "unknown"
    assert confirmation(db_session).status == "unknown"

    with pytest.raises(GoogleWorkspaceError) as not_available:
        setup.service.reconcile(
            actor=setup.actor,
            organization_id=setup.organization.id,
            confirmation_token=issue_confirmation().token,
        )
    assert (
        not_available.value.code
        == GoogleWorkspaceErrorCode.GOOGLE_ORGUNIT_DELETE_RECONCILIATION_NOT_AVAILABLE
    )


def test_resolve_unknown_by_another_admin_with_one_read(db_session: Session) -> None:
    setup = setup_service(db_session)
    _unknown(setup)
    row = confirmation(db_session)
    other_admin = add_user(db_session, "ou-delete-second-admin@example.test")
    add_membership(db_session, other_admin, str(setup.organization.customer_id), "customer_admin")

    with pytest.raises(GoogleWorkspaceError):
        setup.service.resolve_unknown(
            actor=other_admin,
            organization_id=setup.organization.id,
            correlation_id=row.id,
            typed_acknowledgement="acknowledge unknown",
        )
    setup.state.units.pop(TARGET.id)
    gets_before = len(setup.orgunits.get_calls)
    outcome = setup.service.resolve_unknown(
        actor=other_admin,
        organization_id=setup.organization.id,
        correlation_id=row.id,
        typed_acknowledgement=TYPED_ACKNOWLEDGEMENT,
    )
    assert outcome.status == "observed_deleted_unattributed"
    assert outcome.resolved_by_original_actor is False
    assert len(setup.orgunits.get_calls) == gets_before + 1
    db_session.refresh(row)
    assert row.status == "reconciled"


def test_resolve_unknown_handles_stale_executing_but_not_live_ones(db_session: Session) -> None:
    setup = setup_service(db_session)
    preview(setup)
    row = confirmation(db_session)
    row.status = "executing"
    row.consumed_at = datetime.now(UTC)
    db_session.commit()
    with pytest.raises(GoogleWorkspaceError):
        setup.service.resolve_unknown(
            actor=setup.actor,
            organization_id=setup.organization.id,
            correlation_id=row.id,
            typed_acknowledgement=TYPED_ACKNOWLEDGEMENT,
        )
    row.consumed_at = datetime.now(UTC) - EXECUTION_LEASE - timedelta(seconds=1)
    db_session.commit()
    outcome = setup.service.resolve_unknown(
        actor=setup.actor,
        organization_id=setup.organization.id,
        correlation_id=row.id,
        typed_acknowledgement=TYPED_ACKNOWLEDGEMENT,
    )
    assert outcome.status == "observed_present"
    assert outcome.previous_status == "executing"


# --- HTTP layer ----------------------------------------------------------------------------

BASE = "/api/v1/organizations/{org}/google-workspace/orgunits/delete"


def test_endpoints_bind_the_bearer_session_and_audit_ids_only(
    client: TestClient, db_session: Session
) -> None:
    setup = setup_service(db_session)
    headers = login_headers(client, setup.actor.email, DEMO_PASSWORD)
    url = BASE.format(org=setup.organization.id)

    with patch(
        "app.api.v1.orgunit_delete.GoogleWorkspaceOrgUnitDeleteService.from_settings",
        return_value=setup.service,
    ):
        checked = client.post(url + "/check", json={"org_unit_id": TARGET.id}, headers=headers)
        assert checked.status_code == 200, checked.text
        assert checked.headers["cache-control"] == "no-store, max-age=0"
        assert checked.json()["deletable"] is True
        reauth = client.post(
            url + "/reauthenticate",
            json={"org_unit_id": TARGET.id, "password": DEMO_PASSWORD},
            headers=headers,
        )
        assert reauth.status_code == 200, reauth.text
        previewed = client.post(
            url + "/preview",
            json={
                "org_unit_id": TARGET.id,
                "reauthentication_token": reauth.json()["reauthentication_token"],
            },
            headers=headers,
        )
        assert previewed.status_code == 200, previewed.text
        assert previewed.headers["cache-control"] == "no-store, max-age=0"
        token = previewed.json()["confirmation_token"]
        assert [item["status"] for item in previewed.json()["checks"]] == ["empty"] * 4
        app.dependency_overrides[get_current_session_binding] = lambda: OTHER_SESSION
        try:
            other_session = client.post(
                url + "/execute",
                json={"confirmation_token": token, "typed_confirmation": TYPED},
                headers=headers,
            )
        finally:
            app.dependency_overrides.pop(get_current_session_binding, None)

    assert other_session.status_code == 409
    assert other_session.json()["detail"]["code"] == "google_orgunit_delete_state_changed"
    assert setup.factory.deletes() == []
    events = db_session.scalars(
        select(AuditEvent).where(AuditEvent.action.like("google_workspace.orgunit.delete%"))
    ).all()
    assert {event.action for event in events} >= {
        "google_workspace.orgunit.delete_checked",
        "google_workspace.orgunit.delete_reauthenticated",
        "google_workspace.orgunit.delete_previewed",
    }
    for event in events:
        assert token not in str(event.metadata_json)
        assert DEMO_PASSWORD not in str(event.metadata_json)
    checked_event = next(e for e in events if e.action.endswith("delete_checked"))
    assert checked_event.metadata_json["chromeos_devices_status"] == "empty"
    assert checked_event.metadata_json["users_count"] == 0


def test_blocked_preview_returns_every_check_as_structured_evidence(
    client: TestClient, db_session: Session
) -> None:
    setup = setup_service(db_session)
    setup.state.device_factory_error = GoogleWorkspaceError(
        GoogleWorkspaceErrorCode.DELEGATION_REJECTED
    )
    headers = login_headers(client, setup.actor.email, DEMO_PASSWORD)
    url = BASE.format(org=setup.organization.id)
    with patch(
        "app.api.v1.orgunit_delete.GoogleWorkspaceOrgUnitDeleteService.from_settings",
        return_value=setup.service,
    ):
        reauth = client.post(
            url + "/reauthenticate",
            json={"org_unit_id": TARGET.id, "password": DEMO_PASSWORD},
            headers=headers,
        ).json()["reauthentication_token"]
        response = client.post(
            url + "/preview",
            json={"org_unit_id": TARGET.id, "reauthentication_token": reauth},
            headers=headers,
        )
    assert response.status_code == 409
    detail = response.json()["detail"]
    assert detail["code"] == "google_orgunit_delete_emptiness_unproven"
    devices = next(item for item in detail["checks"] if item["key"] == "chromeos_devices")
    assert devices["status"] == "unverifiable"
    assert devices["unverifiable_reason"] == "delegation_rejected"
    event = db_session.scalar(
        select(AuditEvent).where(AuditEvent.action == "google_workspace.orgunit.delete_previewed")
    )
    assert event is not None and event.outcome == "rejected"
    assert event.metadata_json["chromeos_devices_unverifiable_reason"] == "delegation_rejected"


def test_execute_endpoint_reports_ambiguous_outcome_with_correlation(
    client: TestClient, auth_headers: dict[str, str], db_session: Session
) -> None:
    organization = create_organization(client, auth_headers, None, "OU Delete Unknown Org")
    correlation = uuid4()

    def raise_ambiguous(self: Any, **kwargs: Any) -> None:
        raise OrgUnitDeleteAmbiguousError(GoogleWorkspaceErrorCode.GOOGLE_TIMEOUT, correlation)

    fake = type("FakeService", (), {"execute": raise_ambiguous})()
    with patch(
        "app.api.v1.orgunit_delete.GoogleWorkspaceOrgUnitDeleteService.from_settings",
        return_value=fake,
    ):
        response = client.post(
            BASE.format(org=organization["id"]) + "/execute",
            json={"confirmation_token": "x" * 40, "typed_confirmation": TYPED},
            headers=auth_headers,
        )
    assert response.status_code == 504
    assert response.json()["detail"]["reconciliation_available"] is True
    assert response.json()["detail"]["correlation_id"] == str(correlation)
    event = db_session.scalar(
        select(AuditEvent).where(AuditEvent.action == "google_workspace.orgunit.deleted")
    )
    assert event is not None and event.outcome == "unknown"


@pytest.mark.parametrize(
    "path, body",
    [
        ("/check", {"org_unit_id": TARGET.id}),
        ("/reauthenticate", {"org_unit_id": TARGET.id, "password": "x"}),
        ("/preview", {"org_unit_id": TARGET.id, "reauthentication_token": "x" * 40}),
        ("/execute", {"confirmation_token": "x" * 40, "typed_confirmation": TYPED}),
        ("/reconcile", {"confirmation_token": "x" * 40}),
        (
            "/resolve-unknown",
            {"correlation_id": str(uuid4()), "typed_acknowledgement": TYPED_ACKNOWLEDGEMENT},
        ),
    ],
)
def test_endpoints_require_customer_admin(
    client: TestClient,
    auth_headers: dict[str, str],
    db_session: Session,
    path: str,
    body: dict[str, Any],
) -> None:
    customer = create_customer(client, auth_headers, f"OU Delete RBAC {path.strip('/')}")
    organization = create_organization(client, auth_headers, customer["id"], "OU Delete RBAC")
    operator = add_user(db_session, f"ou-delete-operator{path.replace('/', '-')}@example.test")
    add_membership(db_session, operator, customer["id"], "customer_user")
    with patch(
        "app.api.v1.orgunit_delete.GoogleWorkspaceOrgUnitDeleteService.from_settings"
    ) as from_settings:
        response = client.post(
            BASE.format(org=organization["id"]) + path,
            json=body,
            headers=login_headers(client, operator.email),
        )
    assert response.status_code == 403
    from_settings.assert_not_called()


def test_reauthentication_validation_never_reflects_password(
    client: TestClient, auth_headers: dict[str, str]
) -> None:
    organization = create_organization(client, auth_headers, None, "OU Delete Validation Org")
    marker = "fictional-ou-delete-password-marker"
    response = client.post(
        BASE.format(org=organization["id"]) + "/reauthenticate",
        json={"org_unit_id": TARGET.id, "password": {"n": marker}},
        headers=auth_headers,
    )
    assert response.status_code == 422
    assert marker not in response.text


# --- client factories ----------------------------------------------------------------------


@pytest.mark.parametrize(
    "method, scope",
    [
        ("for_orgunit_delete_checks", CHROMEOS_DEVICE_READONLY_SCOPE),
        ("for_orgunit_delete", DIRECTORY_ORGUNIT_WRITE_SCOPE),
    ],
)
def test_delete_factories_require_customer_admin(
    db_session: Session, method: str, scope: str
) -> None:
    organization, _, actor = create_tenant_data(db_session)
    builder_calls: list[tuple[tuple, dict]] = []

    def client_builder(*args: Any, **kwargs: Any) -> object:
        builder_calls.append((args, kwargs))
        return object()

    factory = GoogleWorkspaceClientFactory(
        db_session,
        CredentialProviderRegistry([InMemoryCredentialProvider()]),
        client_builder=client_builder,
    )
    with patch(
        "app.connectors.google_workspace_credentials."
        "service_account.Credentials.from_service_account_info",
        side_effect=[FakeBaseCredentials()],
    ) as constructor:
        getattr(factory, method)(actor=actor, organization_id=organization.id, scopes=(scope,))
    assert [call[0] for call in builder_calls] == [("admin", "directory_v1")]
    assert constructor.call_args_list[0].kwargs["scopes"] == (scope,)

    membership = db_session.scalars(
        select(CustomerMembership).where(CustomerMembership.user_id == actor.id)
    ).one()
    membership.role = "customer_user"
    db_session.commit()
    db_session.refresh(actor)
    with pytest.raises(GoogleWorkspaceError) as denied:
        getattr(factory, method)(actor=actor, organization_id=organization.id, scopes=(scope,))
    assert denied.value.code == GoogleWorkspaceErrorCode.ORGANIZATION_ACCESS_DENIED


def test_device_check_factory_refuses_any_other_scope(db_session: Session) -> None:
    organization, _, actor = create_tenant_data(db_session)
    factory = GoogleWorkspaceClientFactory(
        db_session,
        CredentialProviderRegistry([InMemoryCredentialProvider()]),
        client_builder=lambda *args, **kwargs: object(),
    )
    for scopes in (
        ("https://www.googleapis.com/auth/admin.directory.device.chromeos",),
        (DIRECTORY_ORGUNIT_READONLY_SCOPE,),
        (CHROMEOS_DEVICE_READONLY_SCOPE, DIRECTORY_ORGUNIT_READONLY_SCOPE),
    ):
        with pytest.raises(GoogleWorkspaceError) as raised:
            factory.for_orgunit_delete_checks(
                actor=actor, organization_id=organization.id, scopes=scopes
            )
        assert raised.value.code == GoogleWorkspaceErrorCode.MISSING_SCOPE_OR_PERMISSION


# --- review follow-ups ---------------------------------------------------------------------


def test_device_check_filters_by_immutable_ou_id_not_path(db_session: Session) -> None:
    setup = setup_service(db_session)
    check(setup)
    [call] = setup.factory.device_lists()
    # Discovery doc: orgUnitPath is "the full path ... (minus the leading /) or its unique ID".
    assert call["kwargs"]["orgUnitPath"] == TARGET.id == "id:03target"
    assert call["kwargs"]["includeChildOrgunits"] is False
    assert "QA-Delete" not in call["kwargs"]["orgUnitPath"]

    # A bare ID (without Google's id: prefix) is sent in the same canonical id: form.
    bare = OrganizationalUnit("03bare", "Bare", None, "/Bare", "id:00root", "/")
    setup.state.units[bare.id] = bare
    setup.factory.calls.clear()
    check(setup, bare.id)
    assert setup.factory.device_lists()[0]["kwargs"]["orgUnitPath"] == "id:03bare"


def test_device_check_with_an_unusable_ou_id_is_unverifiable_without_a_call(
    db_session: Session,
) -> None:
    setup = setup_service(db_session)
    odd = OrganizationalUnit("id:id:odd", "Odd", None, "/Odd", "id:00root", "/")
    setup.state.units[odd.id] = odd
    result = check(setup, odd.id)
    [devices] = [item for item in result.checks if item.key == "chromeos_devices"]
    assert (devices.status, devices.unverifiable_reason) == (
        "unverifiable",
        "google_resource_id_invalid",
    )
    assert result.deletable is False
    assert setup.factory.device_lists() == []


def test_excluded_users_make_the_user_check_unverifiable(db_session: Session) -> None:
    setup = setup_service(db_session)
    setup.state.users = users(0, excluded=2)
    result = check(setup)
    [user_check] = [item for item in result.checks if item.key == "users"]
    assert (user_check.status, user_check.count, user_check.unverifiable_reason) == (
        "unverifiable",
        None,
        "user_attribution_incomplete",
    )
    assert "could not attribute" in user_check.detail
    assert result.deletable is False
    assert result.blocking_code == "google_orgunit_delete_emptiness_unproven"
    reauth = reauthenticate(setup)
    with pytest.raises(OrgUnitDeleteBlockedError):
        preview(setup, token=reauth)

    # Also refused at execute when the exclusion appears after the preview.
    setup.state.users = users(0)
    result = preview(setup, token=reauthenticate(setup))
    setup.state.users = users(0, excluded=1)
    with pytest.raises(GoogleWorkspaceError):
        execute(setup, result)
    assert setup.factory.deletes() == []


@pytest.mark.parametrize("path", ["reconcile", "resolve"])
def test_reconciliation_refuses_another_google_customer(db_session: Session, path: str) -> None:
    setup = setup_service(db_session)
    result = _unknown(setup)
    setup.state.units.pop(TARGET.id)
    setup.state.lookup_customer = "C0other"
    gets_before = len(setup.orgunits.get_calls)

    with pytest.raises(GoogleWorkspaceError) as raised:
        _reconcile_or_resolve(setup, path, result)

    assert (
        raised.value.code
        == GoogleWorkspaceErrorCode.GOOGLE_ORGUNIT_DELETE_RECONCILIATION_NOT_AVAILABLE
    )
    assert len(setup.orgunits.get_calls) == gets_before
    assert confirmation(db_session).status == "unknown"


@pytest.mark.parametrize("path", ["reconcile", "resolve"])
def test_reconciliation_requires_the_super_admin_preflight(db_session: Session, path: str) -> None:
    setup = setup_service(db_session)
    result = _unknown(setup)
    setup.state.units.pop(TARGET.id)
    setup.roles.grant("ORGANIZATION_UNITS_RETRIEVE")
    gets_before = len(setup.orgunits.get_calls)

    with pytest.raises(GoogleWorkspaceError) as raised:
        _reconcile_or_resolve(setup, path, result)

    assert (
        raised.value.code
        == GoogleWorkspaceErrorCode.GOOGLE_ORGUNIT_DELETE_RECONCILIATION_NOT_AVAILABLE
    )
    assert len(setup.orgunits.get_calls) == gets_before
    assert confirmation(db_session).status == "unknown"

    # With the privilege restored the same row can still be concluded.
    setup.roles.assignments = FakeRoles(setup.state).assignments
    outcome = _reconcile_or_resolve(setup, path, result)
    assert outcome.status == "observed_deleted_unattributed"
    assert confirmation(db_session).status == "reconciled"


def _reconcile_or_resolve(setup: Setup, path: str, result: OrgUnitDeletePreview) -> Any:
    if path == "reconcile":
        return setup.service.reconcile(
            actor=setup.actor,
            organization_id=setup.organization.id,
            confirmation_token=result.confirmation_token,
        )
    return setup.service.resolve_unknown(
        actor=setup.actor,
        organization_id=setup.organization.id,
        correlation_id=confirmation(setup.service.db).id,
        typed_acknowledgement=TYPED_ACKNOWLEDGEMENT,
    )


# --- attempt binding ------------------------------------------------------------------------


def test_late_outcome_reconcile_and_reject_of_an_earlier_attempt_never_close_a_later_one(
    db_session: Session,
) -> None:
    """The row is reused per OU; every transition is bound to its own attempt's digest."""

    setup = setup_service(db_session)
    first = _unknown(setup)
    first_digest = confirmation_token_digest(first.confirmation_token)
    row = confirmation(db_session)
    row_id = row.id
    # Attempt 1 is concluded (Google still shows the OU), then attempt 2 re-issues the row
    # and consumes it.
    setup.service.reconcile(
        actor=setup.actor,
        organization_id=setup.organization.id,
        confirmation_token=first.confirmation_token,
    )
    assert confirmation(db_session).status == "failed"
    second = preview(setup)
    second_digest = confirmation_token_digest(second.confirmation_token)
    db_session.expire_all()
    assert confirmation(db_session).token_digest == second_digest

    # Stale rejection of attempt 1 against the pending attempt 2.
    assert not reject_pending_confirmation(
        db_session,
        GoogleWorkspaceOrgUnitDeleteConfirmation,
        row_id,
        "rejected",
        token_digest=first_digest,
    )
    db_session.expire_all()
    assert confirmation(db_session).status == "pending"

    row = confirmation(db_session)
    row.status = "executing"
    row.consumed_at = datetime.now(UTC) - EXECUTION_LEASE - timedelta(seconds=1)
    db_session.commit()
    # Late post-write outcome of attempt 1.
    assert not finish_confirmation_execution(
        db_session,
        GoogleWorkspaceOrgUnitDeleteConfirmation,
        row_id,
        "succeeded",
        token_digest=first_digest,
    )
    # Late reconcile of attempt 1 (by its token) is refused, not reported as concluded.
    with pytest.raises(GoogleWorkspaceError) as refused:
        setup.service.reconcile(
            actor=setup.actor,
            organization_id=setup.organization.id,
            confirmation_token=first.confirmation_token,
        )
    assert (
        refused.value.code
        == GoogleWorkspaceErrorCode.GOOGLE_ORGUNIT_DELETE_RECONCILIATION_NOT_AVAILABLE
    )
    assert not conclude_unresolved_confirmation(
        db_session,
        GoogleWorkspaceOrgUnitDeleteConfirmation,
        row_id,
        "failed",
        token_digest=first_digest,
    )
    db_session.expire_all()
    current = confirmation(db_session)
    assert (current.status, current.token_digest) == ("executing", second_digest)
    # The later attempt's own conclusion still applies.
    assert conclude_unresolved_confirmation(
        db_session,
        GoogleWorkspaceOrgUnitDeleteConfirmation,
        row_id,
        "failed",
        token_digest=second_digest,
    )


def test_resolve_unknown_reports_nothing_when_a_later_attempt_reissued_the_row(
    db_session: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A resolver binds to the attempt it read; a re-issue in between makes it a no-op."""

    setup = setup_service(db_session)
    _unknown(setup)
    row = confirmation(db_session)
    service = setup.service
    original_observe = service.observe_absent

    def reissue_while_observing(*args: Any, **kwargs: Any) -> bool:
        absent = original_observe(*args, **kwargs)
        # Another request concluded attempt 1 and a new preview re-issued the row.
        db_session.execute(
            update(GoogleWorkspaceOrgUnitDeleteConfirmation)
            .where(GoogleWorkspaceOrgUnitDeleteConfirmation.id == row.id)
            .values(status="unknown", token_digest=uuid4().hex + uuid4().hex)
        )
        return absent

    monkeypatch.setattr(service, "observe_absent", reissue_while_observing)
    with pytest.raises(GoogleWorkspaceError) as raised:
        service.resolve_unknown(
            actor=setup.actor,
            organization_id=setup.organization.id,
            correlation_id=row.id,
            typed_acknowledgement=TYPED_ACKNOWLEDGEMENT,
        )
    assert (
        raised.value.code
        == GoogleWorkspaceErrorCode.GOOGLE_ORGUNIT_DELETE_RECONCILIATION_NOT_AVAILABLE
    )
    db_session.expire_all()
    assert confirmation(db_session).status == "unknown"
