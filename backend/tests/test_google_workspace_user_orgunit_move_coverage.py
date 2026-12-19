"""DIR-003.6 follow-up: admin-coverage change in the user OU move preview (mocked clients only)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any
from unittest.mock import patch
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.connectors.google_workspace_credentials import (
    DIRECTORY_ORGUNIT_READONLY_SCOPE,
    DIRECTORY_ROLE_MANAGEMENT_READONLY_SCOPE,
)
from app.connectors.google_workspace_errors import GoogleWorkspaceError, GoogleWorkspaceErrorCode
from app.models import AuditEvent, GoogleWorkspaceUserOrgUnitConfirmation
from app.services.google_workspace_orgunit_occupancy import (
    GoogleWorkspaceOrgUnitOccupancy,
    OrgUnitMoveAdminCoverage,
    OrgUnitMoveCoverageAssignment,
)
from app.services.google_workspace_user_orgunit import (
    UserOrgUnitMovePreview,
    move_admin_coverage_audit_metadata,
)
from tests.orgunit_write_fakes import SESSION
from tests.test_customer_data_scoping import create_organization
from tests.test_google_workspace_connection import create_connector
from tests.test_google_workspace_orgunit_occupancy import (
    ASSIGNMENTS,
    CUSTOMER,
    HIERARCHY,
    ROLES,
    FakeClient,
    FakeFactory,
)
from tests.test_google_workspace_orgunits import FakeLookup
from tests.test_google_workspace_user_orgunit import (
    destination,
    service,
    user_response,
)


def coverage_service(
    db_session: Session,
    *,
    role_error: Exception | None = None,
    orgunits: list[object] | None = None,
) -> tuple[GoogleWorkspaceOrgUnitOccupancy, FakeFactory, Any, Any]:
    connector, actor = create_connector(db_session)
    client = FakeClient(
        orgunits=orgunits or [HIERARCHY],
        users=[{}],
        roles=[ROLES],
        assignments=[ASSIGNMENTS],
    )
    factory = FakeFactory(client, role_error)
    reader = GoogleWorkspaceOrgUnitOccupancy(
        db_session,
        factory,  # type: ignore[arg-type]
        FakeLookup(CUSTOMER),  # type: ignore[arg-type]
    )
    return reader, factory, connector.organization_id, actor


def ids(items: tuple[OrgUnitMoveCoverageAssignment, ...]) -> list[str]:
    return [item.assignment_id for item in items]


def test_move_to_sibling_branch_reports_gained_lost_and_unchanged(db_session: Session) -> None:
    reader, factory, organization_id, actor = coverage_service(db_session)

    result = reader.read_move_admin_coverage(
        actor=actor,
        organization_id=organization_id,
        customer_id=CUSTOMER,
        source_org_unit_path="/Sales Team's EU/North",
        destination_org_unit_id="id:support",
    )

    assert result.status == "complete"
    assert result.unavailable_reason is None
    assert ids(result.gained) == ["206"]
    assert ids(result.lost) == ["203", "204"]
    assert ids(result.unchanged) == ["202"]
    assert result.customer_scope_assignment_count == 1
    gained = result.gained[0]
    assert (gained.role_name, gained.assignee_type, gained.org_unit_path) == (
        "User Management Admin",
        "USER",
        "/Support",
    )
    # Only the OU hierarchy and role-management reads; no user listing for coverage.
    assert [(name, kwargs["scopes"]) for name, kwargs in factory.calls] == [
        ("orgunits", (DIRECTORY_ORGUNIT_READONLY_SCOPE,)),
        ("roles", (DIRECTORY_ROLE_MANAGEMENT_READONLY_SCOPE,)),
    ]
    assert factory.client.resources["users"].calls == []
    for resource in factory.client.resources.values():
        assert all(request.execute_kwargs == {"num_retries": 0} for request in resource.requests)


def test_move_to_descendant_only_gains_and_source_path_is_case_insensitive(
    db_session: Session,
) -> None:
    reader, _, organization_id, actor = coverage_service(db_session)

    result = reader.read_move_admin_coverage(
        actor=actor,
        organization_id=organization_id,
        customer_id=CUSTOMER,
        source_org_unit_path="/sales team's eu",
        destination_org_unit_id="id:north",
    )

    assert ids(result.gained) == ["204"]
    assert ids(result.lost) == []
    assert ids(result.unchanged) == ["202", "203"]


def test_move_to_root_loses_branch_scoped_assignments(db_session: Session) -> None:
    reader, _, organization_id, actor = coverage_service(db_session)

    result = reader.read_move_admin_coverage(
        actor=actor,
        organization_id=organization_id,
        customer_id=CUSTOMER,
        source_org_unit_path="/Sales Team's EU/North/Deep",
        destination_org_unit_id="id:root",
    )

    assert ids(result.gained) == []
    assert ids(result.lost) == ["203", "204", "205"]
    assert ids(result.unchanged) == ["202"]


@pytest.mark.parametrize(
    "code",
    [
        GoogleWorkspaceErrorCode.MISSING_SCOPE_OR_PERMISSION,
        # Unlike the occupancy panel, tenant-context errors are not raised here: the move is
        # verified independently and this informational read must never block it.
        GoogleWorkspaceErrorCode.GOOGLE_TENANT_MISMATCH,
    ],
)
def test_role_read_failure_is_unavailable_not_raised(
    db_session: Session, code: GoogleWorkspaceErrorCode
) -> None:
    reader, _, organization_id, actor = coverage_service(
        db_session, role_error=GoogleWorkspaceError(code)
    )

    result = reader.read_move_admin_coverage(
        actor=actor,
        organization_id=organization_id,
        customer_id=CUSTOMER,
        source_org_unit_path="/Support",
        destination_org_unit_id="id:sales",
    )

    assert result == OrgUnitMoveAdminCoverage.unavailable(code.value)


def test_unknown_source_or_destination_is_unavailable(db_session: Session) -> None:
    reader, _, organization_id, actor = coverage_service(db_session)

    missing_source = reader.read_move_admin_coverage(
        actor=actor,
        organization_id=organization_id,
        customer_id=CUSTOMER,
        source_org_unit_path="/Gone",
        destination_org_unit_id="id:support",
    )
    missing_destination = reader.read_move_admin_coverage(
        actor=actor,
        organization_id=organization_id,
        customer_id=CUSTOMER,
        source_org_unit_path="/Support",
        destination_org_unit_id="id:gone",
    )

    assert missing_source.unavailable_reason == "google_orgunit_not_found"
    assert missing_destination.unavailable_reason == "google_orgunit_not_found"


def test_unexpected_failure_is_unavailable(db_session: Session) -> None:
    reader, _, organization_id, actor = coverage_service(db_session, orgunits=["not-a-dict"])

    result = reader.read_move_admin_coverage(
        actor=actor,
        organization_id=organization_id,
        customer_id=CUSTOMER,
        source_org_unit_path="/Support",
        destination_org_unit_id="id:sales",
    )

    assert result.status == "unavailable"
    assert result.unavailable_reason == "google_api_error"


class FakeCoverageReader:
    def __init__(self, result: OrgUnitMoveAdminCoverage | Exception) -> None:
        self.result = result
        self.calls: list[dict[str, Any]] = []

    def read_move_admin_coverage(self, **kwargs: Any) -> OrgUnitMoveAdminCoverage:
        self.calls.append(kwargs)
        if isinstance(self.result, Exception):
            raise self.result
        return self.result


def coverage_item(assignment_id: str, path: str) -> OrgUnitMoveCoverageAssignment:
    return OrgUnitMoveCoverageAssignment(
        assignment_id=assignment_id,
        role_id="12",
        role_name="Help Desk Admin",
        is_super_admin_role=False,
        assignee_type="GROUP",
        assigned_to="group-1",
        org_unit_id=f"id:{assignment_id}",
        org_unit_path=path,
    )


COMPLETE = OrgUnitMoveAdminCoverage(
    status="complete",
    unavailable_reason=None,
    gained=(coverage_item("a1", "/Engineering"),),
    lost=(),
    unchanged=(coverage_item("a2", "/"),),
    customer_scope_assignment_count=2,
)


def preview_with(db_session: Session, reader: FakeCoverageReader) -> UserOrgUnitMovePreview:
    move, _, connector, actor, _ = service(db_session, user_response("/"))
    move.move_coverage = reader
    return move.preview_move(
        actor=actor,
        session_binding=SESSION,
        organization_id=connector.organization_id,
        user_id="user-1",
        destination_org_unit_id="id:engineering",
    )


def test_preview_includes_coverage_without_binding_it(db_session: Session) -> None:
    reader = FakeCoverageReader(COMPLETE)

    preview = preview_with(db_session, reader)

    assert preview.admin_coverage == COMPLETE
    assert reader.calls == [
        {
            "actor": reader.calls[0]["actor"],
            "organization_id": reader.calls[0]["organization_id"],
            "customer_id": "google-customer-1",
            "source_org_unit_path": "/",
            "destination_org_unit_id": "id:engineering",
        }
    ]
    confirmation = db_session.scalar(select(GoogleWorkspaceUserOrgUnitConfirmation))
    assert confirmation is not None
    columns = {column.name for column in GoogleWorkspaceUserOrgUnitConfirmation.__table__.columns}
    assert not any("coverage" in name or "role" in name for name in columns)


def test_preview_survives_a_raising_coverage_reader(db_session: Session) -> None:
    reader = FakeCoverageReader(
        GoogleWorkspaceError(GoogleWorkspaceErrorCode.MISSING_SCOPE_OR_PERMISSION)
    )

    preview = preview_with(db_session, reader)

    assert preview.confirmation_token
    assert preview.admin_coverage == OrgUnitMoveAdminCoverage.unavailable(
        "missing_scope_or_permission"
    )


def test_preview_without_reader_or_same_path_skips_coverage(db_session: Session) -> None:
    move, _, connector, actor, _ = service(db_session, user_response("/"))
    preview = move.preview_move(
        actor=actor,
        session_binding=SESSION,
        organization_id=connector.organization_id,
        user_id="user-1",
        destination_org_unit_id="id:engineering",
    )
    assert preview.admin_coverage is None

    reader = FakeCoverageReader(COMPLETE)
    move, _, connector, actor, _ = service(
        db_session, user_response("/"), target_destination=destination("id:root", "/")
    )
    move.move_coverage = reader
    with pytest.raises(GoogleWorkspaceError):
        move.preview_move(
            actor=actor,
            session_binding=SESSION,
            organization_id=connector.organization_id,
            user_id="user-1",
            destination_org_unit_id="id:root",
        )
    assert reader.calls == []


def test_audit_metadata_contains_counts_only() -> None:
    assert move_admin_coverage_audit_metadata(None) == {}
    assert move_admin_coverage_audit_metadata(COMPLETE) == {
        "admin_coverage_status": "complete",
        "admin_coverage_gained_count": 1,
        "admin_coverage_lost_count": 0,
        "admin_coverage_unchanged_count": 1,
        "admin_coverage_customer_scope_count": 2,
    }
    assert move_admin_coverage_audit_metadata(
        OrgUnitMoveAdminCoverage.unavailable("missing_scope_or_permission")
    ) == {
        "admin_coverage_status": "unavailable",
        "admin_coverage_unavailable_reason": "missing_scope_or_permission",
    }


def test_preview_endpoint_returns_coverage_and_audits_counts(
    client: TestClient,
    auth_headers: dict[str, str],
    db_session: Session,
) -> None:
    organization = create_organization(client, auth_headers, None, "OU Move Coverage Endpoint")
    preview = UserOrgUnitMovePreview(
        organization_id=UUID(organization["id"]),
        customer_id=uuid4(),
        target_google_id="immutable-user-2",
        target_primary_email="person@example.invalid",
        source_org_unit_path="/",
        destination_org_unit_id="id:engineering",
        destination_org_unit_path="/Engineering",
        confirmation_token="private-confirmation-token-123456789012345",
        expires_at=datetime.now(UTC) + timedelta(minutes=5),
        effect="Policies may change.",
        admin_coverage=COMPLETE,
    )
    fake = type("FakeMoveService", (), {"preview_move": lambda self, **kwargs: preview})()
    with patch(
        "app.api.v1.router.GoogleWorkspaceUserOrgUnitService.from_settings",
        return_value=fake,
    ):
        response = client.post(
            f"/api/v1/organizations/{organization['id']}"
            "/google-workspace/users/orgunit/preview",
            json={"user_id": "immutable-user-2", "destination_org_unit_id": "id:engineering"},
            headers=auth_headers,
        )

    assert response.status_code == 200
    assert response.headers["cache-control"].startswith("no-store")
    coverage = response.json()["admin_coverage"]
    assert coverage["status"] == "complete"
    assert [item["assignment_id"] for item in coverage["gained"]] == ["a1"]
    assert coverage["gained"][0]["org_unit_path"] == "/Engineering"
    assert coverage["lost"] == []
    assert [item["assignment_id"] for item in coverage["unchanged"]] == ["a2"]
    assert coverage["customer_scope_assignment_count"] == 2
    event = db_session.scalar(
        select(AuditEvent).where(AuditEvent.object_id == "immutable-user-2")
    )
    assert event is not None
    metadata = event.metadata_json or {}
    assert metadata["admin_coverage_gained_count"] == 1
    assert metadata["admin_coverage_customer_scope_count"] == 2
    assert "group-1" not in str(metadata)
    assert "Help Desk Admin" not in str(metadata)
