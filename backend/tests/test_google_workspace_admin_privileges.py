"""DIR-004.8: privilege catalogue and OU-path enrichment of OU-scoped role assignments."""

from __future__ import annotations

from typing import Any
from unittest.mock import MagicMock, patch

import pytest
from fastapi.testclient import TestClient
from googleapiclient.errors import HttpError
from httplib2 import Response
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.connectors.google_workspace_credentials import (
    DIRECTORY_ORGUNIT_READONLY_SCOPE,
    DIRECTORY_ROLE_MANAGEMENT_READONLY_SCOPE,
)
from app.connectors.google_workspace_errors import GoogleWorkspaceError, GoogleWorkspaceErrorCode
from app.models import AuditEvent
from app.services.google_workspace_admin_roles import (
    MAX_PRIVILEGE_DEPTH,
    GoogleWorkspaceAdminRoles,
    WorkspaceAdminRole,
    WorkspaceAdminRoleInventory,
    WorkspacePrivilegeCatalog,
    WorkspacePrivilegeCatalogEntry,
    WorkspaceRoleAssignment,
)
from tests.test_customer_data_scoping import add_user, login_headers
from tests.test_google_workspace_admin_roles import FakeClient, selected_user
from tests.test_google_workspace_connection import create_connector
from tests.test_google_workspace_domains import FakeLookup

CUSTOMER_ID = "customer-immutable-1"
ROOT = {"orgUnitId": "id:03ph8a2z0root", "name": "Example", "orgUnitPath": "/"}
SALES = {
    "orgUnitId": "id:03ph8a2z1sales",
    "name": "Sales",
    "orgUnitPath": "/Sales",
    "parentOrgUnitId": "id:03ph8a2z0root",
    "parentOrgUnitPath": "/",
}
EMEA = {
    "orgUnitId": "id:03ph8a2z2emea",
    "name": "EMEA",
    "orgUnitPath": "/Sales/EMEA",
    "parentOrgUnitId": "id:03ph8a2z1sales",
    "parentOrgUnitPath": "/Sales",
}


def http_error(status: int) -> HttpError:
    return HttpError(Response({"status": str(status)}), b"{}")


class FakeRequest:
    def __init__(self, response: object) -> None:
        self.response = response
        self.execute_kwargs: dict[str, Any] | None = None

    def execute(self, **kwargs: Any) -> object:
        self.execute_kwargs = kwargs
        if isinstance(self.response, Exception):
            raise self.response
        return self.response


class PrivilegeResource:
    def __init__(self, response: object) -> None:
        self.response = response
        self.calls: list[dict[str, Any]] = []
        self.requests: list[FakeRequest] = []

    def list(self, **kwargs: Any) -> FakeRequest:
        self.calls.append(kwargs)
        request = FakeRequest(self.response)
        self.requests.append(request)
        return request


class RoleClient(FakeClient):
    def __init__(
        self,
        roles: list[object],
        assignments: list[object],
        assignment_detail: object | None = None,
        privileges: object | None = None,
    ) -> None:
        super().__init__(roles, assignments, None, assignment_detail)
        self.privileges_resource = PrivilegeResource(privileges)

    def privileges(self) -> PrivilegeResource:
        return self.privileges_resource


class OrgUnitResource:
    def __init__(self, response: object) -> None:
        self.response = response
        self.calls: list[dict[str, Any]] = []
        self.requests: list[FakeRequest] = []

    def list(self, **kwargs: Any) -> FakeRequest:
        self.calls.append(kwargs)
        request = FakeRequest(self.response)
        self.requests.append(request)
        return request


class OrgUnitClient:
    def __init__(self, response: object) -> None:
        self.resource = OrgUnitResource(response)

    def orgunits(self) -> OrgUnitResource:
        return self.resource


class Factory:
    def __init__(
        self,
        client: RoleClient,
        orgunits: object = None,
        orgunit_factory_error: GoogleWorkspaceError | None = None,
    ) -> None:
        self.client = client
        self.orgunit_client = OrgUnitClient(
            orgunits if orgunits is not None else {"organizationUnits": [ROOT, SALES, EMEA]}
        )
        self.orgunit_factory_error = orgunit_factory_error
        self.role_calls: list[dict[str, Any]] = []
        self.orgunit_calls: list[dict[str, Any]] = []

    def for_directory_role_management(self, **kwargs: Any) -> RoleClient:
        self.role_calls.append(kwargs)
        return self.client

    def for_directory_orgunits(self, **kwargs: Any) -> OrgUnitClient:
        self.orgunit_calls.append(kwargs)
        if self.orgunit_factory_error is not None:
            raise self.orgunit_factory_error
        return self.orgunit_client


def service_for(
    db_session: Session,
    *,
    roles: list[object] | None = None,
    assignments: list[object] | None = None,
    assignment_detail: object | None = None,
    privileges: object | None = None,
    orgunits: object = None,
    orgunit_factory_error: GoogleWorkspaceError | None = None,
) -> tuple[GoogleWorkspaceAdminRoles, Factory, Any, Any]:
    connector, actor = create_connector(db_session)
    factory = Factory(
        RoleClient(
            roles or [{"items": [{"roleId": "1001", "roleName": "Help Desk"}]}],
            assignments or [{"items": []}],
            assignment_detail,
            privileges,
        ),
        orgunits,
        orgunit_factory_error,
    )
    service = GoogleWorkspaceAdminRoles(
        db_session,
        factory,  # type: ignore[arg-type]
        FakeLookup(CUSTOMER_ID),  # type: ignore[arg-type]
    )
    return service, factory, connector, actor


def ou_assignment(assignment_id: str, org_unit_id: str) -> dict[str, object]:
    return {
        "roleAssignmentId": assignment_id,
        "roleId": "1001",
        "assignedTo": "107777777777777777777",
        "assigneeType": "USER",
        "scopeType": "ORG_UNIT",
        "orgUnitId": org_unit_id,
    }


CUSTOMER_ASSIGNMENT = {
    "roleAssignmentId": "2000",
    "roleId": "1001",
    "assignedTo": "107777777777777777777",
    "assigneeType": "USER",
    "scopeType": "CUSTOMER",
}


# --- privilege catalogue: service -------------------------------------------------------------


def test_privilege_catalogue_uses_verified_customer_readonly_scope_and_no_retries(
    db_session: Session,
) -> None:
    privileges = {
        "items": [
            {
                "serviceId": "00haapch16h1ysv",
                "serviceName": "Users",
                "privilegeName": "USERS_ALL",
                "isOuScopable": True,
                "childPrivileges": [
                    {
                        "serviceId": "00haapch16h1ysv",
                        "privilegeName": "USERS_UPDATE",
                        "isOuScopable": True,
                    },
                    {"privilegeName": "USERS_RETRIEVE", "isOuScopable": True},
                ],
            },
            {
                "serviceId": "01ci93xb3tmzyin",
                "serviceName": "Groups",
                "privilegeName": "GROUPS_ALL",
            },
        ]
    }
    service, factory, connector, actor = service_for(db_session, privileges=privileges)

    catalog = service.list_privileges(actor=actor, organization_id=connector.organization_id)

    assert factory.role_calls[0]["scopes"] == (DIRECTORY_ROLE_MANAGEMENT_READONLY_SCOPE,)
    resource = factory.client.privileges_resource
    assert resource.calls == [
        {
            "customer": CUSTOMER_ID,
            "fields": (
                "items(serviceId,serviceName,privilegeName,isOuScopable,childPrivileges)"
            ),
        }
    ]
    assert resource.requests[0].execute_kwargs == {"num_retries": 0}
    assert factory.client._http.closed is True
    assert catalog.service_count == 2
    assert [
        (entry.service_name, entry.privilege_name, entry.parent_privilege_name, entry.depth)
        for entry in catalog.privileges
    ] == [
        ("Groups", "GROUPS_ALL", None, 0),
        ("Users", "USERS_ALL", None, 0),
        ("Users", "USERS_RETRIEVE", "USERS_ALL", 1),
        ("Users", "USERS_UPDATE", "USERS_ALL", 1),
    ]
    groups = catalog.privileges[0]
    assert groups.is_ou_scopable is False
    inherited = catalog.privileges[2]
    assert inherited.service_id == "00haapch16h1ysv"
    assert inherited.is_ou_scopable is True
    assert factory.orgunit_calls == []


def test_empty_privilege_catalogue_is_valid(db_session: Session) -> None:
    service, _, connector, actor = service_for(db_session, privileges={})
    catalog = service.list_privileges(actor=actor, organization_id=connector.organization_id)
    assert catalog == WorkspacePrivilegeCatalog(privileges=(), service_count=0)


def _nested(depth: int) -> dict[str, object]:
    node: dict[str, object] = {"serviceId": "s", "privilegeName": f"P{depth}"}
    for level in range(depth - 1, -1, -1):
        node = {"serviceId": "s", "privilegeName": f"P{level}", "childPrivileges": [node]}
    return node


@pytest.mark.parametrize(
    "response",
    [
        [],
        {"items": {}},
        {"items": ["not-an-object"]},
        {"items": [{"serviceId": "s"}]},
        {"items": [{"privilegeName": "NO_SERVICE"}]},
        {"items": [{"serviceId": "s", "privilegeName": "P", "isOuScopable": "yes"}]},
        {"items": [{"serviceId": "s", "privilegeName": "P", "childPrivileges": {}}]},
        {"items": [{"serviceId": "s", "privilegeName": "bad\nname"}]},
        {
            "items": [
                {"serviceId": "s", "privilegeName": "DUP"},
                {"serviceId": "s", "privilegeName": "DUP"},
            ]
        },
        {"items": [_nested(MAX_PRIVILEGE_DEPTH + 1)]},
    ],
)
def test_invalid_privilege_catalogue_fails_closed(
    db_session: Session, response: object
) -> None:
    service, _, connector, actor = service_for(db_session, privileges=response)
    with pytest.raises(GoogleWorkspaceError) as error:
        service.list_privileges(actor=actor, organization_id=connector.organization_id)
    assert error.value.code == GoogleWorkspaceErrorCode.GOOGLE_API_ERROR


def test_privilege_catalogue_at_maximum_depth_is_accepted(db_session: Session) -> None:
    service, _, connector, actor = service_for(
        db_session, privileges={"items": [_nested(MAX_PRIVILEGE_DEPTH)]}
    )
    catalog = service.list_privileges(actor=actor, organization_id=connector.organization_id)
    assert catalog.privileges[-1].depth == MAX_PRIVILEGE_DEPTH


def test_privilege_catalogue_over_budget_fails_closed(db_session: Session) -> None:
    items = [{"serviceId": "s", "privilegeName": f"P{index}"} for index in range(10_001)]
    service, _, connector, actor = service_for(db_session, privileges={"items": items})
    with pytest.raises(GoogleWorkspaceError) as error:
        service.list_privileges(actor=actor, organization_id=connector.organization_id)
    assert error.value.code == GoogleWorkspaceErrorCode.GOOGLE_OPERATION_BUDGET_EXCEEDED


@pytest.mark.parametrize(
    ("status", "code"),
    [
        (403, GoogleWorkspaceErrorCode.GOOGLE_FORBIDDEN),
        (429, GoogleWorkspaceErrorCode.GOOGLE_RATE_LIMITED),
        (503, GoogleWorkspaceErrorCode.GOOGLE_SERVICE_UNAVAILABLE),
    ],
)
def test_privilege_catalogue_maps_google_errors_and_closes_client(
    db_session: Session, status: int, code: GoogleWorkspaceErrorCode
) -> None:
    service, factory, connector, actor = service_for(
        db_session, privileges=http_error(status)
    )
    with pytest.raises(GoogleWorkspaceError) as error:
        service.list_privileges(actor=actor, organization_id=connector.organization_id)
    assert error.value.code == code
    assert factory.client._http.closed is True


def test_privilege_catalogue_requires_configured_connector(db_session: Session) -> None:
    service, factory, connector, actor = service_for(db_session, privileges={"items": []})
    connector.admin_subject_email = None
    db_session.commit()
    with pytest.raises(GoogleWorkspaceError) as error:
        service.list_privileges(actor=actor, organization_id=connector.organization_id)
    assert error.value.code == GoogleWorkspaceErrorCode.CONNECTOR_NOT_CONFIGURED
    assert factory.role_calls == []


# --- OU path enrichment: service --------------------------------------------------------------


def test_inventory_resolves_ou_paths_with_one_bounded_orgunit_read(db_session: Session) -> None:
    assignments = [
        {
            "items": [
                CUSTOMER_ASSIGNMENT,
                ou_assignment("2001", "03ph8a2z2emea"),
                ou_assignment("2002", "id:03ph8a2z1sales"),
                ou_assignment("2003", "03ph8a2zgone"),
            ]
        }
    ]
    service, factory, connector, actor = service_for(db_session, assignments=assignments)

    inventory = service.list_inventory(actor=actor, organization_id=connector.organization_id)

    by_id = {item.assignment_id: item for item in inventory.assignments}
    assert by_id["2000"].org_unit_resolution == "not_applicable"
    assert by_id["2000"].org_unit_path is None
    assert by_id["2001"].org_unit_path == "/Sales/EMEA"
    assert by_id["2001"].org_unit_resolution == "resolved"
    assert by_id["2001"].org_unit_id == "03ph8a2z2emea"
    assert by_id["2002"].org_unit_path == "/Sales"
    assert by_id["2003"].org_unit_path is None
    assert by_id["2003"].org_unit_resolution == "unknown"
    assert len(factory.orgunit_calls) == 1
    assert factory.orgunit_calls[0]["scopes"] == (DIRECTORY_ORGUNIT_READONLY_SCOPE,)
    resource = factory.orgunit_client.resource
    assert resource.calls == [
        {
            "customerId": CUSTOMER_ID,
            "type": "allIncludingParent",
            "fields": (
                "organizationUnits(orgUnitId,name,description,orgUnitPath,"
                "parentOrgUnitId,parentOrgUnitPath)"
            ),
        }
    ]
    assert resource.requests[0].execute_kwargs == {"num_retries": 0}


def test_inventory_without_ou_scoped_assignments_skips_orgunit_read(db_session: Session) -> None:
    service, factory, connector, actor = service_for(
        db_session, assignments=[{"items": [CUSTOMER_ASSIGNMENT]}]
    )
    service.list_inventory(actor=actor, organization_id=connector.organization_id)
    assert factory.orgunit_calls == []


@pytest.mark.parametrize(
    "orgunits",
    [
        http_error(403),
        http_error(503),
        {"organizationUnits": [SALES]},
        {"organizationUnits": "invalid"},
    ],
)
def test_ou_lookup_failures_degrade_to_unavailable_without_hiding_assignments(
    db_session: Session, orgunits: object
) -> None:
    service, _, connector, actor = service_for(
        db_session,
        assignments=[{"items": [ou_assignment("2001", "03ph8a2z2emea")]}],
        orgunits=orgunits,
    )
    inventory = service.list_inventory(actor=actor, organization_id=connector.organization_id)
    assert inventory.assignments[0].org_unit_resolution == "unavailable"
    assert inventory.assignments[0].org_unit_path is None
    assert inventory.assignments[0].org_unit_id == "03ph8a2z2emea"


@pytest.mark.parametrize(
    "code",
    [
        GoogleWorkspaceErrorCode.RECOVERY_LOCKDOWN,
        GoogleWorkspaceErrorCode.TENANT_LIFECYCLE_BLOCKED,
        GoogleWorkspaceErrorCode.ORGANIZATION_ACCESS_DENIED,
        GoogleWorkspaceErrorCode.GOOGLE_TENANT_MISMATCH,
    ],
)
def test_ou_lookup_tenant_context_failures_are_not_downgraded(
    db_session: Session, code: GoogleWorkspaceErrorCode
) -> None:
    service, _, connector, actor = service_for(
        db_session,
        assignments=[{"items": [ou_assignment("2001", "03ph8a2z2emea")]}],
        orgunit_factory_error=GoogleWorkspaceError(code),
    )
    with pytest.raises(GoogleWorkspaceError) as error:
        service.list_inventory(actor=actor, organization_id=connector.organization_id)
    assert error.value.code == code


def test_assignment_detail_and_principal_resolution_include_ou_path(db_session: Session) -> None:
    detail = ou_assignment("2001", "03ph8a2z1sales")
    detail["assigneeType"] = "SERVICE_ACCOUNT"
    service, factory, connector, actor = service_for(db_session, assignment_detail=detail)

    assignment = service.get_assignment(
        actor=actor, organization_id=connector.organization_id, assignment_id="2001"
    )
    resolved, principal = service.get_assignment_principal(
        actor=actor, organization_id=connector.organization_id, assignment_id="2001"
    )

    assert assignment.org_unit_path == "/Sales"
    assert resolved.org_unit_path == "/Sales"
    assert resolved.org_unit_resolution == "resolved"
    assert principal.outcome == "unsupported"
    assert len(factory.orgunit_calls) == 2


def test_per_user_assignments_include_ou_path(db_session: Session) -> None:
    raw = ou_assignment("2001", "03ph8a2z2emea")
    raw["assignedTo"] = "109999999999999999999"
    customer_wide = {**CUSTOMER_ASSIGNMENT, "assignedTo": raw["assignedTo"]}
    service, factory, connector, actor = service_for(
        db_session, assignments=[{"items": [raw, customer_wide]}]
    )
    service.user_lookup.lookup_by_id = MagicMock(return_value=selected_user())  # type: ignore[attr-defined]

    result = service.list_user_assignments(
        actor=actor,
        organization_id=connector.organization_id,
        user_id="109999999999999999999",
    )

    by_id = {item.assignment.assignment_id: item for item in result.assignments}
    assert by_id["2001"].assignment.org_unit_path == "/Sales/EMEA"
    assert by_id["2001"].provenance == "DIRECT"
    assert by_id["2000"].assignment.org_unit_resolution == "not_applicable"
    assert [item.assignment.assignment_id for item in result.assignments] == ["2000", "2001"]
    assert len(factory.orgunit_calls) == 1


def test_per_user_assignments_reject_cross_tenant_user_before_ou_lookup(
    db_session: Session,
) -> None:
    service, factory, connector, actor = service_for(db_session)
    service.user_lookup.lookup_by_id = MagicMock(  # type: ignore[attr-defined]
        return_value=selected_user("other-customer")
    )
    with pytest.raises(GoogleWorkspaceError) as error:
        service.list_user_assignments(
            actor=actor,
            organization_id=connector.organization_id,
            user_id="109999999999999999999",
        )
    assert error.value.code == GoogleWorkspaceErrorCode.GOOGLE_TENANT_MISMATCH
    assert factory.orgunit_calls == []
    assert factory.role_calls == []


# --- endpoints --------------------------------------------------------------------------------

PRIVILEGES_PATH = "admin-privileges/list"


def test_privilege_endpoint_returns_catalogue_with_count_only_audit(
    client: TestClient,
    db_session: Session,
    auth_headers: dict[str, str],
) -> None:
    connector, _ = create_connector(db_session)
    service = MagicMock()
    service.list_privileges.return_value = WorkspacePrivilegeCatalog(
        privileges=(
            WorkspacePrivilegeCatalogEntry(
                "private-service-id", "Users", "USERS_ALL", True, None, 0
            ),
            WorkspacePrivilegeCatalogEntry(
                "private-service-id", "Users", "USERS_RETRIEVE", True, "USERS_ALL", 1
            ),
        ),
        service_count=1,
    )
    with patch("app.api.v1.router.GoogleWorkspaceAdminRoles.from_settings", return_value=service):
        response = client.post(
            f"/api/v1/organizations/{connector.organization_id}/google-workspace/"
            f"{PRIVILEGES_PATH}",
            headers=auth_headers,
        )
    assert response.status_code == 200
    body = response.json()
    assert body["read_only"] is True
    assert body["privilege_count"] == 2
    assert body["service_count"] == 1
    assert body["privileges"][1] == {
        "service_id": "private-service-id",
        "service_name": "Users",
        "privilege_name": "USERS_RETRIEVE",
        "is_ou_scopable": True,
        "parent_privilege_name": "USERS_ALL",
        "depth": 1,
    }
    event = db_session.scalar(
        select(AuditEvent).where(
            AuditEvent.action == "google_workspace.admin_privilege_catalog.listed"
        )
    )
    assert event is not None
    assert event.outcome == "success"
    assert event.metadata_json == {"read_only": True, "privilege_count": 2, "service_count": 1}
    assert "private-service-id" not in str(event.metadata_json)


def test_cross_customer_actor_cannot_read_privilege_catalogue(
    client: TestClient, db_session: Session
) -> None:
    connector, _ = create_connector(db_session)
    add_user(db_session, "privilege-outsider@example.local")
    headers = login_headers(client, "privilege-outsider@example.local")
    with patch("app.api.v1.router.GoogleWorkspaceAdminRoles.from_settings") as factory:
        response = client.post(
            f"/api/v1/organizations/{connector.organization_id}/google-workspace/"
            f"{PRIVILEGES_PATH}",
            headers=headers,
        )
    assert response.status_code == 403
    factory.assert_not_called()
    event = db_session.scalar(
        select(AuditEvent).where(
            AuditEvent.action == "google_workspace.admin_privilege_catalog.listed"
        )
    )
    assert event is not None
    assert event.outcome == "rejected"
    assert event.metadata_json == {"read_only": True}


@pytest.mark.parametrize(
    ("code", "status_code"),
    [
        (GoogleWorkspaceErrorCode.MISSING_SCOPE_OR_PERMISSION, 403),
        (GoogleWorkspaceErrorCode.GOOGLE_RATE_LIMITED, 429),
        (GoogleWorkspaceErrorCode.GOOGLE_SERVICE_UNAVAILABLE, 503),
        # Same shared mapping as the sibling admin-role reads (not in the lookup status map).
        (GoogleWorkspaceErrorCode.RECOVERY_LOCKDOWN, 502),
        (GoogleWorkspaceErrorCode.GOOGLE_OPERATION_BUDGET_EXCEEDED, 502),
        (GoogleWorkspaceErrorCode.GOOGLE_API_ERROR, 502),
    ],
)
def test_privilege_endpoint_maps_sanitized_errors(
    client: TestClient,
    db_session: Session,
    auth_headers: dict[str, str],
    code: GoogleWorkspaceErrorCode,
    status_code: int,
) -> None:
    connector, _ = create_connector(db_session)
    service = MagicMock()
    service.list_privileges.side_effect = GoogleWorkspaceError(code)
    with patch("app.api.v1.router.GoogleWorkspaceAdminRoles.from_settings", return_value=service):
        response = client.post(
            f"/api/v1/organizations/{connector.organization_id}/google-workspace/"
            f"{PRIVILEGES_PATH}",
            headers=auth_headers,
        )
    assert response.status_code == status_code
    assert response.json()["detail"]["code"] == code.value
    event = db_session.scalar(
        select(AuditEvent).where(
            AuditEvent.action == "google_workspace.admin_privilege_catalog.listed"
        )
    )
    assert event is not None
    assert event.outcome == "failure"
    assert event.reason == code.value


def test_inventory_endpoint_returns_ou_path_and_audits_counts_only(
    client: TestClient,
    db_session: Session,
    auth_headers: dict[str, str],
) -> None:
    connector, _ = create_connector(db_session)
    service = MagicMock()
    service.list_inventory.return_value = WorkspaceAdminRoleInventory(
        roles=(WorkspaceAdminRole("1001", "Help Desk", None, True, False, ()),),
        assignments=(
            WorkspaceRoleAssignment(
                "2001",
                "1001",
                "private-user",
                "USER",
                "ORG_UNIT",
                "private-ou-id",
                None,
                org_unit_path="/Private/Path",
                org_unit_resolution="resolved",
            ),
            WorkspaceRoleAssignment(
                "2002",
                "1001",
                "private-user",
                "USER",
                "ORG_UNIT",
                "private-unknown-ou",
                None,
                org_unit_resolution="unknown",
            ),
        ),
    )
    with patch("app.api.v1.router.GoogleWorkspaceAdminRoles.from_settings", return_value=service):
        response = client.post(
            f"/api/v1/organizations/{connector.organization_id}/google-workspace/admin-roles/list",
            headers=auth_headers,
        )
    assert response.status_code == 200
    assignments = response.json()["assignments"]
    assert assignments[0]["org_unit_path"] == "/Private/Path"
    assert assignments[0]["org_unit_resolution"] == "resolved"
    assert assignments[1]["org_unit_path"] is None
    assert assignments[1]["org_unit_resolution"] == "unknown"
    event = db_session.scalar(
        select(AuditEvent).where(
            AuditEvent.action == "google_workspace.admin_role_inventory.listed"
        )
    )
    assert event is not None
    assert event.metadata_json["org_unit_paths_resolved"] == 1
    assert event.metadata_json["org_unit_paths_unknown"] == 1
    assert event.metadata_json["org_unit_paths_unavailable"] == 0
    serialized = str(event.metadata_json)
    assert "/Private/Path" not in serialized
    assert "private-ou-id" not in serialized


def test_assignment_detail_endpoint_returns_ou_path_without_logging_it(
    client: TestClient,
    db_session: Session,
    auth_headers: dict[str, str],
) -> None:
    connector, _ = create_connector(db_session)
    service = MagicMock()
    service.get_assignment.return_value = WorkspaceRoleAssignment(
        "2001",
        "1001",
        "private-user",
        "USER",
        "ORG_UNIT",
        "private-ou-id",
        None,
        org_unit_path="/Private/Path",
        org_unit_resolution="resolved",
    )
    with patch("app.api.v1.router.GoogleWorkspaceAdminRoles.from_settings", return_value=service):
        response = client.post(
            f"/api/v1/organizations/{connector.organization_id}/google-workspace/"
            "admin-role-assignments/get",
            headers=auth_headers,
            json={"id": "2001"},
        )
    assert response.status_code == 200
    assert response.json()["assignment"]["org_unit_path"] == "/Private/Path"
    event = db_session.scalar(
        select(AuditEvent).where(
            AuditEvent.action == "google_workspace.admin_role_assignment.viewed"
        )
    )
    assert event is not None
    assert event.metadata_json["org_unit_resolution"] == "resolved"
    assert "/Private/Path" not in str(event.metadata_json)
