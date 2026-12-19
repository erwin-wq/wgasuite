"""DIR-003.6 OU occupancy and admin-coverage impact (mocked Google clients only)."""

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
    DIRECTORY_USER_READONLY_SCOPE,
)
from app.connectors.google_workspace_errors import GoogleWorkspaceError, GoogleWorkspaceErrorCode
from app.models import AuditEvent
from app.services.google_workspace_orgunit_occupancy import (
    GoogleWorkspaceOrgUnitOccupancy,
    OrgUnitAdminCoverage,
    OrgUnitOccupancy,
    OrgUnitOccupancyUsers,
    OrgUnitScopedAssignment,
    orgunit_path_query,
)
from tests.test_customer_data_scoping import add_user, login_headers
from tests.test_google_workspace_connection import create_connector
from tests.test_google_workspace_orgunits import FakeLookup, unit

CUSTOMER = "google-customer-1"
ROOT = unit("id:root", "Example Workspace", "/")
SALES = unit("id:sales", "Sales Team's EU", "/Sales Team's EU", "id:root", "/")
SALES_NORTH = unit("id:north", "North", "/Sales Team's EU/North", "id:sales", "/Sales Team's EU")
SALES_NORTH_DEEP = unit(
    "id:deep", "Deep", "/Sales Team's EU/North/Deep", "id:north", "/Sales Team's EU/North"
)
SUPPORT = unit("id:support", "Support", "/Support", "id:root", "/")
HIERARCHY = {"organizationUnits": [ROOT, SALES, SALES_NORTH, SALES_NORTH_DEEP, SUPPORT]}
ROLES = {
    "items": [
        {"roleId": "11", "roleName": "_SEED_ADMIN_ROLE", "isSuperAdminRole": True},
        {"roleId": "12", "roleName": "Help Desk Admin"},
        {"roleId": "13", "roleName": "User Management Admin"},
    ]
}


def assignment(
    assignment_id: str, role_id: str, scope: str, org_unit_id: str | None = None
) -> dict[str, object]:
    value: dict[str, object] = {
        "roleAssignmentId": assignment_id,
        "roleId": role_id,
        "assignedTo": f"10000000000000000000{assignment_id[-1]}",
        "assigneeType": "USER",
        "scopeType": scope,
    }
    if org_unit_id is not None:
        value["orgUnitId"] = org_unit_id
    return value


ASSIGNMENTS = {
    "items": [
        assignment("201", "11", "CUSTOMER"),
        assignment("202", "12", "ORG_UNIT", "root"),
        assignment("203", "13", "ORG_UNIT", "sales"),
        assignment("204", "12", "ORG_UNIT", "north"),
        assignment("205", "12", "ORG_UNIT", "deep"),
        assignment("206", "13", "ORG_UNIT", "support"),
    ]
}


def user(path: str, customer_id: str = CUSTOMER) -> dict[str, object]:
    return {"customerId": customer_id, "orgUnitPath": path}


class FakeRequest:
    def __init__(self, response: object) -> None:
        self.response = response
        self.execute_kwargs: dict[str, Any] | None = None

    def execute(self, **kwargs: Any) -> object:
        self.execute_kwargs = kwargs
        if isinstance(self.response, Exception):
            raise self.response
        return self.response


class Resource:
    def __init__(self, responses: list[object]) -> None:
        self.responses = responses
        self.calls: list[dict[str, Any]] = []
        self.requests: list[FakeRequest] = []

    def list(self, **kwargs: Any) -> FakeRequest:
        self.calls.append(kwargs)
        response = self.responses[min(len(self.calls) - 1, len(self.responses) - 1)]
        request = FakeRequest(response)
        self.requests.append(request)
        return request


class FakeClient:
    def __init__(self, **responses: list[object]) -> None:
        self.resources = {name: Resource(values) for name, values in responses.items()}
        self.closed = False

    def orgunits(self) -> Resource:
        return self.resources["orgunits"]

    def users(self) -> Resource:
        return self.resources["users"]

    def roles(self) -> Resource:
        return self.resources["roles"]

    def roleAssignments(self) -> Resource:  # noqa: N802
        return self.resources["assignments"]

    def close(self) -> None:
        self.closed = True


class FakeFactory:
    def __init__(self, client: FakeClient, role_error: Exception | None = None) -> None:
        self.client = client
        self.role_error = role_error
        self.calls: list[tuple[str, dict[str, Any]]] = []

    def for_directory_orgunits(self, **kwargs: Any) -> FakeClient:
        self.calls.append(("orgunits", kwargs))
        return self.client

    def for_directory_users(self, **kwargs: Any) -> FakeClient:
        self.calls.append(("users", kwargs))
        return self.client

    def for_directory_role_management(self, **kwargs: Any) -> FakeClient:
        self.calls.append(("roles", kwargs))
        if self.role_error is not None:
            raise self.role_error
        return self.client


def occupancy_service(
    db_session: Session,
    *,
    users: list[object],
    roles: list[object] | None = None,
    assignments: list[object] | None = None,
    role_error: Exception | None = None,
    page_budget: int = 20,
) -> tuple[GoogleWorkspaceOrgUnitOccupancy, FakeFactory, Any, Any]:
    connector, actor = create_connector(db_session)
    client = FakeClient(
        orgunits=[HIERARCHY],
        users=users,
        roles=roles or [ROLES],
        assignments=assignments or [ASSIGNMENTS],
    )
    factory = FakeFactory(client, role_error)
    service = GoogleWorkspaceOrgUnitOccupancy(
        db_session,
        factory,  # type: ignore[arg-type]
        FakeLookup(CUSTOMER),  # type: ignore[arg-type]
        user_page_budget=page_budget,
    )
    return service, factory, connector.organization_id, actor


def test_query_always_quotes_and_escapes_orgunit_path() -> None:
    assert orgunit_path_query("/") == "orgUnitPath='/'"
    assert orgunit_path_query("/Sales Team's EU") == "orgUnitPath='/Sales Team\\'s EU'"
    assert orgunit_path_query("/a\\' isAdmin=true") == "orgUnitPath='/a\\\\\\' isAdmin=true'"


def test_occupancy_counts_direct_and_subtree_users_and_admin_coverage(
    db_session: Session,
) -> None:
    service, factory, organization_id, actor = occupancy_service(
        db_session,
        users=[
            {
                "users": [
                    user("/Sales Team's EU"),
                    user("/sales team's eu"),
                    user("/Sales Team's EU/North"),
                ],
                "nextPageToken": "page-2",
            },
            {
                "users": [
                    user("/Sales Team's EU/North/Deep"),
                    user("/Sales Team's EU Archive"),
                ]
            },
        ],
    )

    result = service.read_occupancy(
        actor=actor, organization_id=organization_id, org_unit_id="id:sales"
    )

    assert result.org_unit_id == "id:sales"
    assert result.path == "/Sales Team's EU"
    assert result.child_org_unit_count == 1
    assert result.descendant_org_unit_count == 2
    assert result.users == OrgUnitOccupancyUsers(
        status="complete",
        direct_user_count=2,
        subtree_user_count=4,
        excluded_user_count=1,
        pages_read=2,
        page_budget=20,
        page_size=500,
    )
    user_calls = factory.client.resources["users"].calls
    assert user_calls[0] == {
        "customer": CUSTOMER,
        "query": "orgUnitPath='/Sales Team\\'s EU'",
        "viewType": "admin_view",
        "projection": "basic",
        "maxResults": 500,
        "fields": "users(customerId,orgUnitPath),nextPageToken",
    }
    assert user_calls[1]["pageToken"] == "page-2"
    for resource in factory.client.resources.values():
        assert all(request.execute_kwargs == {"num_retries": 0} for request in resource.requests)
    assert [(name, kwargs["scopes"]) for name, kwargs in factory.calls] == [
        ("orgunits", (DIRECTORY_ORGUNIT_READONLY_SCOPE,)),
        ("users", (DIRECTORY_USER_READONLY_SCOPE,)),
        ("roles", (DIRECTORY_ROLE_MANAGEMENT_READONLY_SCOPE,)),
    ]

    coverage = result.admin_coverage
    assert coverage.status == "complete"
    assert coverage.customer_scope_assignment_count == 1
    assert coverage.descendant_scope_assignment_count == 2
    assert [
        (item.assignment_id, item.role_name, item.org_unit_path, item.inherited)
        for item in coverage.assignments
    ] == [
        ("202", "Help Desk Admin", "/", True),
        ("203", "User Management Admin", "/Sales Team's EU", False),
    ]


def test_root_occupancy_counts_all_users_directly_in_root(db_session: Session) -> None:
    service, factory, organization_id, actor = occupancy_service(
        db_session, users=[{"users": [user("/"), user("/Support")]}]
    )

    result = service.read_occupancy(
        actor=actor, organization_id=organization_id, org_unit_id="id:root"
    )

    assert factory.client.resources["users"].calls[0]["query"] == "orgUnitPath='/'"
    assert result.users.direct_user_count == 1
    assert result.users.subtree_user_count == 2
    assert result.child_org_unit_count == 2
    assert result.descendant_org_unit_count == 4
    assert [item.assignment_id for item in result.admin_coverage.assignments] == ["202"]
    assert result.admin_coverage.descendant_scope_assignment_count == 4


def test_user_count_is_incomplete_when_page_budget_is_exhausted(db_session: Session) -> None:
    service, factory, organization_id, actor = occupancy_service(
        db_session,
        users=[
            {"users": [user("/Support")], "nextPageToken": "page-2"},
            {"users": [user("/Support")], "nextPageToken": "page-3"},
            {"users": [user("/Support")]},
        ],
        page_budget=2,
    )

    result = service.read_occupancy(
        actor=actor, organization_id=organization_id, org_unit_id="id:support"
    )

    assert result.users.status == "incomplete"
    assert result.users.subtree_user_count == 2
    assert result.users.direct_user_count == 2
    assert result.users.pages_read == 2
    assert len(factory.client.resources["users"].calls) == 2


def test_repeated_user_page_token_fails_closed(db_session: Session) -> None:
    service, _, organization_id, actor = occupancy_service(
        db_session,
        users=[{"users": [], "nextPageToken": "same"}],
    )

    with pytest.raises(GoogleWorkspaceError) as error:
        service.read_occupancy(
            actor=actor, organization_id=organization_id, org_unit_id="id:support"
        )

    assert error.value.code == GoogleWorkspaceErrorCode.GOOGLE_PAGE_TOKEN_INVALID


def test_user_from_other_customer_fails_closed(db_session: Session) -> None:
    service, _, organization_id, actor = occupancy_service(
        db_session, users=[{"users": [user("/Support", customer_id="other-customer")]}]
    )

    with pytest.raises(GoogleWorkspaceError) as error:
        service.read_occupancy(
            actor=actor, organization_id=organization_id, org_unit_id="id:support"
        )

    assert error.value.code == GoogleWorkspaceErrorCode.GOOGLE_TENANT_MISMATCH


def test_unknown_orgunit_is_not_found_before_any_user_read(db_session: Session) -> None:
    service, factory, organization_id, actor = occupancy_service(db_session, users=[{}])

    with pytest.raises(GoogleWorkspaceError) as error:
        service.read_occupancy(
            actor=actor, organization_id=organization_id, org_unit_id="id:missing"
        )

    assert error.value.code == GoogleWorkspaceErrorCode.GOOGLE_ORGUNIT_NOT_FOUND
    assert [name for name, _ in factory.calls] == ["orgunits"]


def test_user_read_errors_are_sanitized(db_session: Session) -> None:
    service, _, organization_id, actor = occupancy_service(
        db_session,
        users=[
            HttpError(
                Response({"status": "403"}),
                b'{"error":{"errors":[{"reason":"insufficientPermissions"}],"message":"private"}}',
            )
        ],
    )

    with pytest.raises(GoogleWorkspaceError) as error:
        service.read_occupancy(
            actor=actor, organization_id=organization_id, org_unit_id="id:support"
        )

    assert error.value.code == GoogleWorkspaceErrorCode.MISSING_SCOPE_OR_PERMISSION
    assert "private" not in str(error.value)


def test_admin_coverage_failure_is_reported_as_unavailable(db_session: Session) -> None:
    service, _, organization_id, actor = occupancy_service(
        db_session,
        users=[{"users": [user("/Support")]}],
        role_error=GoogleWorkspaceError(GoogleWorkspaceErrorCode.MISSING_SCOPE_OR_PERMISSION),
    )

    result = service.read_occupancy(
        actor=actor, organization_id=organization_id, org_unit_id="id:support"
    )

    assert result.users.subtree_user_count == 1
    assert result.admin_coverage.status == "unavailable"
    assert result.admin_coverage.unavailable_reason == "missing_scope_or_permission"
    assert result.admin_coverage.assignments == ()


def test_admin_coverage_tenant_context_failure_is_not_downgraded(db_session: Session) -> None:
    service, _, organization_id, actor = occupancy_service(
        db_session,
        users=[{"users": []}],
        role_error=GoogleWorkspaceError(GoogleWorkspaceErrorCode.GOOGLE_TENANT_MISMATCH),
    )

    with pytest.raises(GoogleWorkspaceError) as error:
        service.read_occupancy(
            actor=actor, organization_id=organization_id, org_unit_id="id:support"
        )

    assert error.value.code == GoogleWorkspaceErrorCode.GOOGLE_TENANT_MISMATCH


def occupancy_result() -> OrgUnitOccupancy:
    return OrgUnitOccupancy(
        org_unit_id="id:sales",
        name="Sales",
        path="/Sales",
        child_org_unit_count=1,
        descendant_org_unit_count=2,
        users=OrgUnitOccupancyUsers(
            status="incomplete",
            direct_user_count=3,
            subtree_user_count=7,
            excluded_user_count=0,
            pages_read=20,
            page_budget=20,
            page_size=500,
        ),
        admin_coverage=OrgUnitAdminCoverage(
            status="complete",
            unavailable_reason=None,
            assignments=(
                OrgUnitScopedAssignment(
                    assignment_id="203",
                    role_id="13",
                    role_name="User Management Admin",
                    is_super_admin_role=False,
                    assignee_type="USER",
                    assigned_to="100000000000000000003",
                    org_unit_id="sales",
                    org_unit_path="/Sales",
                    inherited=False,
                ),
            ),
            customer_scope_assignment_count=1,
            descendant_scope_assignment_count=2,
        ),
    )


def occupancy_url(organization_id: object) -> str:
    return f"/api/v1/organizations/{organization_id}/google-workspace/orgunits/occupancy"


def test_occupancy_endpoint_returns_counts_no_store_and_aggregate_audit(
    client: TestClient, db_session: Session, auth_headers: dict[str, str]
) -> None:
    connector, _ = create_connector(db_session)
    service = MagicMock()
    service.read_occupancy.return_value = occupancy_result()

    with patch(
        "app.api.v1.orgunit_occupancy.GoogleWorkspaceOrgUnitOccupancy.from_settings",
        return_value=service,
    ):
        response = client.post(
            occupancy_url(connector.organization_id),
            json={"org_unit_id": " id:sales "},
            headers=auth_headers,
        )

    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-store, max-age=0"
    body = response.json()
    assert body["read_only"] is True
    assert body["users"]["status"] == "incomplete"
    assert body["users"]["subtree_user_count"] == 7
    assert body["admin_coverage"]["assignments"][0]["role_name"] == "User Management Admin"
    assert "users" not in body["users"]
    service.read_occupancy.assert_called_once()
    assert service.read_occupancy.call_args.kwargs["org_unit_id"] == "id:sales"

    event = db_session.scalar(
        select(AuditEvent).where(AuditEvent.action == "google_workspace.orgunit.occupancy_viewed")
    )
    assert event is not None
    assert event.outcome == "success"
    assert event.object_id == "id:sales"
    assert event.metadata_json == {
        "read_only": True,
        "user_count_status": "incomplete",
        "direct_user_count": 3,
        "subtree_user_count": 7,
        "excluded_user_count": 0,
        "user_pages_read": 20,
        "child_org_unit_count": 1,
        "descendant_org_unit_count": 2,
        "admin_coverage_status": "complete",
        "ou_scoped_assignment_count": 1,
        "customer_scope_assignment_count": 1,
        "descendant_scope_assignment_count": 2,
    }


def test_occupancy_endpoint_validates_identifier_and_maps_not_found(
    client: TestClient, db_session: Session, auth_headers: dict[str, str]
) -> None:
    connector, _ = create_connector(db_session)
    service = MagicMock()
    service.read_occupancy.side_effect = GoogleWorkspaceError(
        GoogleWorkspaceErrorCode.GOOGLE_ORGUNIT_NOT_FOUND
    )

    with patch(
        "app.api.v1.orgunit_occupancy.GoogleWorkspaceOrgUnitOccupancy.from_settings",
        return_value=service,
    ):
        invalid = client.post(
            occupancy_url(connector.organization_id),
            json={"org_unit_id": "/Sales' OR x"},
            headers=auth_headers,
        )
        missing = client.post(
            occupancy_url(connector.organization_id),
            json={"org_unit_id": "id:missing"},
            headers=auth_headers,
        )

    assert invalid.status_code == 422
    assert missing.status_code == 404
    assert missing.json()["detail"]["code"] == "google_orgunit_not_found"
    assert missing.headers["cache-control"] == "no-store, max-age=0"
    event = db_session.scalar(
        select(AuditEvent).where(
            AuditEvent.action == "google_workspace.orgunit.occupancy_viewed",
            AuditEvent.outcome == "failure",
        )
    )
    assert event is not None
    assert event.reason == "google_orgunit_not_found"


def test_occupancy_endpoint_denies_other_customers_before_google(
    client: TestClient, db_session: Session
) -> None:
    connector, _ = create_connector(db_session)
    add_user(db_session, "occupancy-outsider@example.local")
    headers = login_headers(client, "occupancy-outsider@example.local")

    with patch(
        "app.api.v1.orgunit_occupancy.GoogleWorkspaceOrgUnitOccupancy.from_settings"
    ) as factory:
        response = client.post(
            occupancy_url(connector.organization_id),
            json={"org_unit_id": "id:sales"},
            headers=headers,
        )

    assert response.status_code == 403
    factory.assert_not_called()
    event = db_session.scalar(
        select(AuditEvent).where(AuditEvent.action == "google_workspace.orgunit.occupancy_viewed")
    )
    assert event is not None
    assert event.outcome == "rejected"
