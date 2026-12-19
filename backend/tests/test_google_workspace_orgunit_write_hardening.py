"""DIR-003.5: connector/session binding and privilege preflight for the three OU write flows."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any
from unittest.mock import patch
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.connectors.google_workspace_errors import GoogleWorkspaceError, GoogleWorkspaceErrorCode
from app.core.config import get_settings
from app.models import (
    GoogleWorkspaceOrgUnitCreationConfirmation,
    GoogleWorkspaceOrgUnitDescriptionConfirmation,
    GoogleWorkspaceUserOrgUnitConfirmation,
)
from app.services.google_workspace_mutation_safety import connector_session_binding_matches
from app.services.google_workspace_orgunit_creation import (
    GoogleWorkspaceOrgUnitCreationReconciliationService,
)
from app.services.google_workspace_orgunit_description import (
    GoogleWorkspaceOrgUnitDescriptionReconciliationService,
)
from app.services.google_workspace_privilege_preflight import (
    ORGUNIT_CREATE_PRIVILEGES,
    ORGUNIT_UPDATE_PRIVILEGES,
    USER_ORGUNIT_MOVE_PRIVILEGES,
)
from app.services.google_workspace_user_orgunit import (
    GoogleWorkspaceUserOrgUnitReconciliationService,
)
from app.services.tokens import access_token_session_binding
from tests import test_google_workspace_orgunit_creation as creation_tests
from tests import test_google_workspace_orgunit_description as description_tests
from tests import test_google_workspace_user_orgunit as move_tests
from tests.orgunit_write_fakes import OTHER_SESSION, SESSION, FakeAdminRoles
from tests.test_customer_data_scoping import create_organization
from tests.test_google_workspace_connection import create_connector


@dataclass
class Harness:
    service: Any
    factory: Any
    connector: Any
    actor: Any
    model: Any
    state_changed: GoogleWorkspaceErrorCode
    preview: Callable[[str], Any]
    execute: Callable[[str, str], Any]
    writes: Callable[[], int]

    @property
    def roles(self) -> FakeAdminRoles:
        return self.service.admin_roles


def creation_harness(db: Session) -> Harness:
    service, factory, _, connector, actor = creation_tests.service(db)

    def preview(session: str) -> Any:
        return service.preview_creation(
            actor=actor,
            session_binding=session,
            organization_id=connector.organization_id,
            parent_org_unit_id=creation_tests.ROOT.id,
            name="Security",
            description="Restricted test unit",
        )

    def execute(token: str, session: str) -> Any:
        return service.execute_creation(
            actor=actor,
            session_binding=session,
            organization_id=connector.organization_id,
            confirmation_token=token,
        )

    return Harness(
        service,
        factory,
        connector,
        actor,
        GoogleWorkspaceOrgUnitCreationConfirmation,
        GoogleWorkspaceErrorCode.GOOGLE_ORGUNIT_CREATE_STATE_CHANGED,
        preview,
        execute,
        lambda: len(factory.client.calls),
    )


def description_harness(db: Session) -> Harness:
    service, factory, _, connector, actor = description_tests.service(db)

    def preview(session: str) -> Any:
        return service.preview_update(
            actor=actor,
            session_binding=session,
            organization_id=connector.organization_id,
            org_unit_id=description_tests.TARGET.id,
            description="Updated",
        )

    def execute(token: str, session: str) -> Any:
        return service.execute_update(
            actor=actor,
            session_binding=session,
            organization_id=connector.organization_id,
            confirmation_token=token,
        )

    return Harness(
        service,
        factory,
        connector,
        actor,
        GoogleWorkspaceOrgUnitDescriptionConfirmation,
        GoogleWorkspaceErrorCode.GOOGLE_ORGUNIT_DESCRIPTION_STATE_CHANGED,
        preview,
        execute,
        lambda: len(factory.client.calls),
    )


def move_harness(db: Session) -> Harness:
    service, factory, connector, actor, _ = move_tests.service(
        db,
        move_tests.user_response("/"),
        move_tests.user_response("/"),
        move_tests.user_response("/Engineering"),
    )

    def preview(session: str) -> Any:
        return service.preview_move(
            actor=actor,
            session_binding=session,
            organization_id=connector.organization_id,
            user_id="user-1",
            destination_org_unit_id="id:engineering",
        )

    def execute(token: str, session: str) -> Any:
        return service.execute_move(
            actor=actor,
            session_binding=session,
            organization_id=connector.organization_id,
            confirmation_token=token,
        )

    def writes() -> int:
        return sum(
            1
            for client in factory.all_clients
            for call in client.calls
            if call["method"] == "update"
        )

    return Harness(
        service,
        factory,
        connector,
        actor,
        GoogleWorkspaceUserOrgUnitConfirmation,
        GoogleWorkspaceErrorCode.GOOGLE_ORGUNIT_STATE_CHANGED,
        preview,
        execute,
        writes,
    )


HARNESSES = {
    "orgunit_create": creation_harness,
    "orgunit_description": description_harness,
    "user_orgunit_move": move_harness,
}
REQUIRED = {
    "orgunit_create": ORGUNIT_CREATE_PRIVILEGES,
    "orgunit_description": ORGUNIT_UPDATE_PRIVILEGES,
    "user_orgunit_move": USER_ORGUNIT_MOVE_PRIVILEGES,
}
FLOWS = pytest.mark.parametrize("flow", sorted(HARNESSES))


def _row(db: Session, harness: Harness) -> Any:
    db.expire_all()
    return db.scalar(select(harness.model))


def _assert_refused(db: Session, harness: Harness, token: str, session: str = SESSION) -> None:
    with pytest.raises(GoogleWorkspaceError) as error:
        harness.execute(token, session)
    assert error.value.code == harness.state_changed
    row = _row(db, harness)
    assert row is not None and row.status == "rejected"
    assert harness.writes() == 0


@FLOWS
def test_preview_binds_connector_revision_and_session(db_session: Session, flow: str) -> None:
    harness = HARNESSES[flow](db_session)
    harness.preview(SESSION)
    row = _row(db_session, harness)
    assert row.connector_config_id == harness.connector.id
    assert row.connector_config_revision == harness.connector.connection_config_revision
    assert row.session_binding_digest == SESSION
    assert harness.writes() == 0


@FLOWS
def test_happy_path_sends_exactly_one_write(db_session: Session, flow: str) -> None:
    harness = HARNESSES[flow](db_session)
    preview = harness.preview(SESSION)
    harness.execute(preview.confirmation_token, SESSION)
    assert harness.writes() == 1
    assert _row(db_session, harness).status == "succeeded"


@FLOWS
def test_connector_revision_change_after_preview_is_rejected_without_write(
    db_session: Session, flow: str
) -> None:
    harness = HARNESSES[flow](db_session)
    preview = harness.preview(SESSION)
    harness.connector.connection_config_revision += 1
    db_session.add(harness.connector)
    db_session.commit()
    _assert_refused(db_session, harness, preview.confirmation_token)


@FLOWS
def test_connector_id_change_after_preview_is_rejected_without_write(
    db_session: Session, flow: str
) -> None:
    harness = HARNESSES[flow](db_session)
    preview = harness.preview(SESSION)
    other_connector, _ = create_connector(db_session)
    row = _row(db_session, harness)
    row.connector_config_id = other_connector.id
    db_session.add(row)
    db_session.commit()
    _assert_refused(db_session, harness, preview.confirmation_token)


@FLOWS
def test_different_bearer_session_is_rejected_without_write(
    db_session: Session, flow: str
) -> None:
    harness = HARNESSES[flow](db_session)
    preview = harness.preview(SESSION)
    _assert_refused(db_session, harness, preview.confirmation_token, OTHER_SESSION)
    # The refusal consumed the approval: the original session cannot use it afterwards.
    with pytest.raises(GoogleWorkspaceError):
        harness.execute(preview.confirmation_token, SESSION)
    assert harness.writes() == 0


@FLOWS
@pytest.mark.parametrize(
    "legacy",
    [
        {"connector_config_revision": None, "session_binding_digest": None},
        {"connector_config_revision": None},
        {"session_binding_digest": None},
    ],
)
def test_legacy_unbound_pending_row_is_refused_without_write(
    db_session: Session, flow: str, legacy: dict[str, None]
) -> None:
    harness = HARNESSES[flow](db_session)
    preview = harness.preview(SESSION)
    row = _row(db_session, harness)
    for field, value in legacy.items():
        setattr(row, field, value)
    db_session.add(row)
    db_session.commit()
    _assert_refused(db_session, harness, preview.confirmation_token)


@FLOWS
def test_missing_privilege_fails_preview_closed(db_session: Session, flow: str) -> None:
    harness = HARNESSES[flow](db_session)
    required = sorted(REQUIRED[flow])
    harness.roles.grant(*required[1:])
    with pytest.raises(GoogleWorkspaceError) as error:
        harness.preview(SESSION)
    assert error.value.code == GoogleWorkspaceErrorCode.GOOGLE_ORGUNIT_PRIVILEGE_REQUIRED
    assert _row(db_session, harness) is None
    assert harness.writes() == 0


@FLOWS
def test_privilege_revoked_after_preview_is_rejected_at_execute(
    db_session: Session, flow: str
) -> None:
    harness = HARNESSES[flow](db_session)
    preview = harness.preview(SESSION)
    harness.roles.grant()
    with pytest.raises(GoogleWorkspaceError) as error:
        harness.execute(preview.confirmation_token, SESSION)
    assert error.value.code == GoogleWorkspaceErrorCode.GOOGLE_ORGUNIT_PRIVILEGE_REQUIRED
    assert _row(db_session, harness).status == "rejected"
    assert harness.writes() == 0


@FLOWS
def test_org_unit_scoped_role_does_not_satisfy_the_preflight(
    db_session: Session, flow: str
) -> None:
    harness = HARNESSES[flow](db_session)
    harness.roles.grant(*REQUIRED[flow], scope_type="ORG_UNIT")
    with pytest.raises(GoogleWorkspaceError) as error:
        harness.preview(SESSION)
    assert error.value.code == GoogleWorkspaceErrorCode.GOOGLE_ORGUNIT_PRIVILEGE_REQUIRED
    assert harness.writes() == 0


@FLOWS
def test_delegated_customer_role_with_exact_privileges_passes(
    db_session: Session, flow: str
) -> None:
    harness = HARNESSES[flow](db_session)
    harness.roles.grant(*REQUIRED[flow])
    preview = harness.preview(SESSION)
    harness.execute(preview.confirmation_token, SESSION)
    assert harness.writes() == 1
    assert {call["user_id"] for call in harness.roles.calls} == {"admin-1"}


@FLOWS
def test_missing_role_reader_fails_closed(db_session: Session, flow: str) -> None:
    harness = HARNESSES[flow](db_session)
    harness.service.admin_roles = None
    with pytest.raises(GoogleWorkspaceError) as error:
        harness.preview(SESSION)
    assert error.value.code == GoogleWorkspaceErrorCode.GOOGLE_ORGUNIT_PRIVILEGE_REQUIRED


RECONCILERS = {
    "orgunit_create": (
        GoogleWorkspaceOrgUnitCreationReconciliationService,
        "reconcile_creation",
        GoogleWorkspaceErrorCode.GOOGLE_ORGUNIT_CREATE_RECONCILIATION_NOT_AVAILABLE,
    ),
    "orgunit_description": (
        GoogleWorkspaceOrgUnitDescriptionReconciliationService,
        "reconcile_update",
        GoogleWorkspaceErrorCode.GOOGLE_ORGUNIT_DESCRIPTION_RECONCILIATION_NOT_AVAILABLE,
    ),
    "user_orgunit_move": (
        GoogleWorkspaceUserOrgUnitReconciliationService,
        "reconcile_move",
        GoogleWorkspaceErrorCode.GOOGLE_ORGUNIT_RECONCILIATION_NOT_AVAILABLE,
    ),
}


@FLOWS
def test_reconciliation_refuses_a_different_connector(db_session: Session, flow: str) -> None:
    harness = HARNESSES[flow](db_session)
    preview = harness.preview(SESSION)
    other_connector, _ = create_connector(db_session)
    row = _row(db_session, harness)
    row.status = "unknown"
    row.connector_config_id = other_connector.id
    db_session.add(row)
    db_session.commit()
    reconciler_type, method, code = RECONCILERS[flow]
    reconciler = reconciler_type(db_session, harness.service, poll_delays=(0.0,))
    with pytest.raises(GoogleWorkspaceError) as error:
        getattr(reconciler, method)(
            actor=harness.actor,
            organization_id=harness.connector.organization_id,
            confirmation_token=preview.confirmation_token,
        )
    assert error.value.code == code
    assert harness.writes() == 0


def test_binding_helper_never_matches_missing_bindings() -> None:
    connector_id = uuid4()
    base = {
        "bound_connector_id": connector_id,
        "bound_revision": 3,
        "bound_session": SESSION,
        "connector_id": connector_id,
        "connector_revision": 3,
        "session_binding": SESSION,
    }
    assert connector_session_binding_matches(**base)
    for override in (
        {"bound_revision": None},
        {"bound_session": None},
        {"bound_session": ""},
        {"session_binding": ""},
        {"connector_revision": 4},
        {"connector_id": uuid4()},
        {"session_binding": OTHER_SESSION},
    ):
        assert not connector_session_binding_matches(**{**base, **override})


API_ROUTES = [
    (
        "GoogleWorkspaceOrgUnitCreationService",
        "preview_creation",
        "orgunits/create/preview",
        {"parent_org_unit_id": "id:root", "name": "Security"},
    ),
    (
        "GoogleWorkspaceOrgUnitCreationService",
        "execute_creation",
        "orgunits/create",
        {"confirmation_token": "t" * 43},
    ),
    (
        "GoogleWorkspaceOrgUnitDescriptionService",
        "preview_update",
        "orgunits/description/preview",
        {"org_unit_id": "id:target", "description": "Updated"},
    ),
    (
        "GoogleWorkspaceOrgUnitDescriptionService",
        "execute_update",
        "orgunits/description",
        {"confirmation_token": "t" * 43},
    ),
    (
        "GoogleWorkspaceUserOrgUnitService",
        "preview_move",
        "users/orgunit/preview",
        {"user_id": "user-1", "destination_org_unit_id": "id:engineering"},
    ),
    (
        "GoogleWorkspaceUserOrgUnitService",
        "execute_move",
        "users/orgunit",
        {"confirmation_token": "t" * 43},
    ),
]


@pytest.mark.parametrize(("service_name", "method", "path", "payload"), API_ROUTES)
def test_routes_bind_the_exact_bearer_session_and_map_missing_privilege_to_403(
    client: TestClient,
    auth_headers: dict[str, str],
    service_name: str,
    method: str,
    path: str,
    payload: dict[str, str],
) -> None:
    organization = create_organization(client, auth_headers, None, f"DIR-0035 {method}")
    captured: list[dict[str, Any]] = []

    def refuse(self: Any, **kwargs: Any) -> Any:
        captured.append(kwargs)
        raise GoogleWorkspaceError(GoogleWorkspaceErrorCode.GOOGLE_ORGUNIT_PRIVILEGE_REQUIRED)

    fake = type("FakeService", (), {method: refuse})()
    with patch(f"app.api.v1.router.{service_name}.from_settings", return_value=fake):
        response = client.post(
            f"/api/v1/organizations/{organization['id']}/google-workspace/{path}",
            json=payload,
            headers=auth_headers,
        )
    assert response.status_code == 403
    assert response.json()["detail"]["code"] == "google_orgunit_privilege_required"
    token = auth_headers["Authorization"].removeprefix("Bearer ")
    secret = get_settings().auth_secret_key.get_secret_value()
    assert captured[0]["session_binding"] == access_token_session_binding(token, secret)


def test_empty_description_preview_returns_typed_error_before_any_google_call(
    client: TestClient, auth_headers: dict[str, str], db_session: Session
) -> None:
    organization = create_organization(client, auth_headers, None, "DIR-0035 clear")
    with patch(
        "app.services.google_workspace_orgunit_description."
        "GoogleWorkspaceOrgUnitDescriptionService._resolve",
        side_effect=AssertionError("no tenant or Google resolution for a clear request"),
    ):
        response = client.post(
            f"/api/v1/organizations/{organization['id']}"
            "/google-workspace/orgunits/description/preview",
            json={"org_unit_id": "id:target", "description": "   "},
            headers=auth_headers,
        )
    assert response.status_code == 422
    assert response.json()["detail"]["code"] == "google_orgunit_description_clear_unsupported"
    assert db_session.scalar(select(GoogleWorkspaceOrgUnitDescriptionConfirmation)) is None
