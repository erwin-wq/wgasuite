"""Route-level tests for the DIR-001.3 password endpoints.

These exercise the real FastAPI router (dependencies, audit metadata validation, HTTP mapping
and response headers) with mocked Google clients only. No live Google request is made.
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from dataclasses import replace
from types import SimpleNamespace
from typing import Any
from unittest.mock import patch
from uuid import UUID

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.v1.router import password_http_error
from app.connectors.google_workspace_errors import GoogleWorkspaceError, GoogleWorkspaceErrorCode
from app.main import app
from app.models import AuditEvent, GoogleWorkspaceUserUpdateConfirmation
from app.services.google_workspace_user_password import (
    GoogleWorkspaceUserPasswordService,
    UserPasswordAmbiguousError,
)
from app.services.google_workspace_user_update import GoogleWorkspaceUserUpdateService
from tests.conftest import DEMO_PASSWORD
from tests.test_google_workspace_connection import create_connector
from tests.test_google_workspace_user_password import (
    FakeFactory,
    FakeLookup,
    FakeRoles,
    profile,
)

BASE = "/api/v1/organizations/{organization_id}/google-workspace/users/password"
NEW_PASSWORD = "Route-Only-Temporary-Password-41!"
NO_STORE = "no-store, max-age=0"
ACK = {"typed_acknowledgement": "ACKNOWLEDGE UNKNOWN"}


class Api:
    def __init__(self, client: TestClient, headers: dict[str, str], organization_id: UUID) -> None:
        self.client = client
        self.headers = headers
        self.base = BASE.format(organization_id=organization_id)
        self.factory = FakeFactory([])
        self.lookup = FakeLookup()
        self.roles = FakeRoles(self.lookup)
        self.settings = SimpleNamespace(
            google_workspace_recovery_lockdown=False,
            workspace_tenant_removal_reauthentication_minutes=5,
        )

    def build(self, db: Session) -> GoogleWorkspaceUserPasswordService:
        updates = GoogleWorkspaceUserUpdateService(
            db,
            self.factory,
            self.lookup,
            SimpleNamespace(),
            self.roles,  # type: ignore[arg-type]
        )
        return GoogleWorkspaceUserPasswordService(db, updates, self.settings)  # type: ignore[arg-type]

    def post(self, path: str, body: dict[str, Any]) -> Any:
        return self.client.post(f"{self.base}/{path}", json=body, headers=self.headers)

    def reauthenticate(self, operation: str = "password_reset") -> Any:
        return self.post(
            "reauthenticate",
            {"target_google_id": "user-1", "operation": operation, "password": DEMO_PASSWORD},
        )

    def preview(self, operation: str = "password_reset", flag: bool = True) -> dict[str, Any]:
        token = self.reauthenticate(operation).json()["reauthentication_token"]
        response = self.post(
            "preview",
            {
                "target_google_id": "user-1",
                "operation": operation,
                "reason": "account_recovery",
                "change_password_at_next_login": flag,
                "reauthentication_token": token,
            },
        )
        assert response.status_code == 200, response.text
        return response.json()

    def reset(self, preview: dict[str, Any], **overrides: Any) -> Any:
        return self.post(
            "reset",
            {
                "confirmation_token": preview["confirmation_token"],
                "typed_confirmation": preview["typed_confirmation"],
                "reason": "account_recovery",
                "change_password_at_next_login": True,
                "new_password": NEW_PASSWORD,
                **overrides,
            },
        )

    def setting(self, preview: dict[str, Any], **overrides: Any) -> Any:
        return self.post(
            "change-required",
            {
                "confirmation_token": preview["confirmation_token"],
                "typed_confirmation": preview["typed_confirmation"],
                "reason": "account_recovery",
                "change_password_at_next_login": True,
                **overrides,
            },
        )


@pytest.fixture
def api(client: TestClient, auth_headers: dict[str, str], db_session: Session) -> Iterator[Api]:
    connector, _ = create_connector(db_session)
    harness = Api(client, auth_headers, connector.organization_id)
    with patch(
        "app.api.v1.router.GoogleWorkspaceUserPasswordService.from_settings",
        side_effect=harness.build,
    ):
        yield harness


def audit_events(db: Session, action: str) -> list[AuditEvent]:
    db.expire_all()
    return list(
        db.scalars(
            select(AuditEvent)
            .where(AuditEvent.action == f"google_workspace.user_password.{action}")
            .order_by(AuditEvent.created_at)
        )
    )


def ok_response(flag: bool = True) -> dict[str, Any]:
    return {"id": "user-1", "customerId": "C-google-1", "changePasswordAtNextLogin": flag}


def assert_no_secrets(db: Session, *secrets: str) -> None:
    db.expire_all()
    serialized = json.dumps(
        [event.metadata_json for event in db.scalars(select(AuditEvent))], default=str
    )
    for secret in secrets:
        assert secret not in serialized


# Reauthenticate --------------------------------------------------------------------------


def test_reauthenticate_route_succeeds_and_audits(api: Api, db_session: Session) -> None:
    response = api.reauthenticate()

    assert response.status_code == 200
    assert response.headers["cache-control"] == NO_STORE
    body = response.json()
    assert set(body) == {"reauthentication_token", "expires_at"}
    [event] = audit_events(db_session, "reauthenticated")
    assert event.outcome == "success"
    assert event.metadata_json == {"operation": "password_reset", "recent_reauthentication": True}
    assert_no_secrets(db_session, body["reauthentication_token"], DEMO_PASSWORD)


def test_reauthenticate_route_wrong_password_is_401_and_audited(
    api: Api, db_session: Session
) -> None:
    response = api.post(
        "reauthenticate",
        {"target_google_id": "user-1", "operation": "password_reset", "password": "wrong"},
    )

    assert response.status_code == 401
    assert response.json()["detail"]["code"] == "google_user_password_reauthentication_failed"
    assert response.headers["cache-control"] == NO_STORE
    [event] = audit_events(db_session, "reauthenticated")
    assert event.outcome == "rejected"
    assert event.reason == "google_user_password_reauthentication_failed"
    assert event.metadata_json == {"operation": "password_reset"}


# Preview ---------------------------------------------------------------------------------


def test_preview_route_succeeds_and_audits(api: Api, db_session: Session) -> None:
    preview = api.preview()

    assert preview["typed_confirmation"] == "RESET casey@example.test"
    assert preview["operation"] == "password_reset"
    [event] = audit_events(db_session, "previewed")
    assert event.outcome == "success"
    assert event.metadata_json == {
        "operation": "password_reset",
        "reason_category": "account_recovery",
        "requested_next_login_change": True,
        "recent_reauthentication": True,
    }
    assert_no_secrets(db_session, preview["confirmation_token"])


def test_preview_route_without_reauthentication_is_401_and_audited(
    api: Api, db_session: Session
) -> None:
    response = api.post(
        "preview",
        {
            "target_google_id": "user-1",
            "operation": "password_change_required",
            "reason": "account_recovery",
            "change_password_at_next_login": True,
            "reauthentication_token": "x" * 43,
        },
    )

    assert response.status_code == 401
    assert response.json()["detail"]["code"] == "google_user_password_reauthentication_required"
    assert response.headers["cache-control"] == NO_STORE
    [event] = audit_events(db_session, "previewed")
    assert event.outcome == "failure"
    assert event.reason == "google_user_password_reauthentication_required"
    assert event.metadata_json["operation"] == "password_change_required"


# Reset -----------------------------------------------------------------------------------


def test_reset_route_succeeds_and_audits_without_password(api: Api, db_session: Session) -> None:
    preview = api.preview()
    api.factory.clients = FakeFactory([ok_response()]).clients
    client = api.factory.clients[0]

    response = api.reset(preview)

    assert response.status_code == 200, response.text
    assert response.headers["cache-control"] == NO_STORE
    body = response.json()
    assert body["outcome"] == "updated"
    assert body["target_google_id"] == "user-1"
    assert NEW_PASSWORD not in response.text
    assert len(client.calls) == 1
    [event] = audit_events(db_session, "reset")
    assert event.outcome == "success"
    assert event.metadata_json == {
        "operation": "password_reset",
        "reason_category": "account_recovery",
        "requested_next_login_change": True,
        "outcome": "updated",
        "confirmation_consumed": True,
    }
    assert_no_secrets(db_session, NEW_PASSWORD, preview["confirmation_token"])


def test_reset_route_rate_limit_is_429_and_audited_failure(api: Api, db_session: Session) -> None:
    preview = api.preview()
    api.factory.clients = FakeFactory(
        [GoogleWorkspaceError(GoogleWorkspaceErrorCode.GOOGLE_RATE_LIMITED)]
    ).clients

    response = api.reset(preview)

    assert response.status_code == 429
    assert response.json()["detail"]["code"] == "google_rate_limited"
    assert response.headers["cache-control"] == NO_STORE
    [event] = audit_events(db_session, "reset")
    assert event.outcome == "failure"
    assert event.reason == "google_rate_limited"
    assert event.metadata_json["confirmation_consumed"] is True
    assert_no_secrets(db_session, NEW_PASSWORD)


def test_reset_route_timeout_is_504_unknown_with_reconciliation_details(
    api: Api, db_session: Session
) -> None:
    preview = api.preview()
    api.factory.clients = FakeFactory([TimeoutError("simulated timeout")]).clients

    response = api.reset(preview)

    assert response.status_code == 504
    detail = response.json()["detail"]
    assert detail["code"] == "google_timeout"
    assert detail["reconciliation_available"] is True
    assert detail["correlation_id"]
    [event] = audit_events(db_session, "reset")
    assert event.outcome == "unknown"
    assert event.metadata_json["correlation_id"] == detail["correlation_id"]
    assert_no_secrets(db_session, NEW_PASSWORD)


def test_reset_route_wrong_typed_confirmation_is_409_without_write(
    api: Api, db_session: Session
) -> None:
    preview = api.preview()

    response = api.reset(preview, typed_confirmation="RESET someone-else@example.test")

    assert response.status_code == 409
    assert response.json()["detail"]["code"] == ("google_user_password_typed_confirmation_invalid")
    assert response.headers["cache-control"] == NO_STORE
    assert api.factory.calls == []
    [event] = audit_events(db_session, "reset")
    assert event.outcome == "failure"


# Change required -------------------------------------------------------------------------


def test_change_required_route_succeeds_and_audits(api: Api, db_session: Session) -> None:
    preview = api.preview("password_change_required")
    api.factory.clients = FakeFactory([ok_response()]).clients

    response = api.setting(preview)

    assert response.status_code == 200, response.text
    assert response.json()["outcome"] == "updated"
    [event] = audit_events(db_session, "change_required_updated")
    assert event.outcome == "success"
    assert event.metadata_json["operation"] == "password_change_required"


def test_change_required_route_replay_is_409_and_audited(api: Api, db_session: Session) -> None:
    preview = api.preview("password_change_required")
    api.factory.clients = FakeFactory([ok_response()]).clients
    assert api.setting(preview).status_code == 200

    replay = api.setting(preview)

    assert replay.status_code == 409
    assert replay.json()["detail"]["code"] == "google_user_password_confirmation_used"
    assert replay.headers["cache-control"] == NO_STORE
    events = audit_events(db_session, "change_required_updated")
    assert [event.outcome for event in events] == ["success", "failure"]


# Reconcile -------------------------------------------------------------------------------


def test_reconcile_route_reports_observed_unattributed_and_audits(
    api: Api, db_session: Session
) -> None:
    preview = api.preview("password_change_required")
    api.factory.clients = FakeFactory([TimeoutError("simulated timeout")]).clients
    assert api.setting(preview).status_code == 504
    api.lookup.target = replace(api.lookup.target, profile=profile(True))

    response = api.post(
        "reconcile",
        {
            "confirmation_token": preview["confirmation_token"],
            "reason": "account_recovery",
            "change_password_at_next_login": True,
        },
    )

    assert response.status_code == 200, response.text
    assert response.headers["cache-control"] == NO_STORE
    assert response.json()["status"] == "observed_unattributed"
    [event] = audit_events(db_session, "reconciled")
    assert event.outcome == "success"
    assert event.metadata_json["operation"] == "password_change_required"
    assert event.metadata_json["final_state"] == "observed_unattributed"


def test_reconcile_route_unavailable_is_409_and_audited(api: Api, db_session: Session) -> None:
    response = api.post(
        "reconcile",
        {
            "confirmation_token": "x" * 43,
            "reason": "account_recovery",
            "change_password_at_next_login": True,
        },
    )

    assert response.status_code == 409
    assert response.json()["detail"]["code"] == (
        "google_user_password_reconciliation_not_available"
    )
    assert response.headers["cache-control"] == NO_STORE
    [event] = audit_events(db_session, "reconciled")
    assert event.outcome == "rejected"
    assert event.reason == "google_user_password_reconciliation_not_available"
    assert "x" * 43 not in json.dumps(event.metadata_json)


# Resolve unknown -------------------------------------------------------------------------


def test_resolve_unknown_route_acknowledges_and_audits(api: Api, db_session: Session) -> None:
    preview = api.preview()
    api.factory.clients = FakeFactory([TimeoutError("simulated timeout")]).clients
    assert api.reset(preview).status_code == 504

    response = api.post(
        "resolve-unknown", {"confirmation_token": preview["confirmation_token"], **ACK}
    )

    assert response.status_code == 200, response.text
    assert response.headers["cache-control"] == NO_STORE
    assert response.json()["status"] == "acknowledged_unknown"
    [event] = audit_events(db_session, "unknown_acknowledged")
    assert event.outcome == "unknown"
    assert event.metadata_json == {
        "operation": "password_reset",
        "final_state": "acknowledged_unknown",
    }
    confirmation = db_session.scalars(select(GoogleWorkspaceUserUpdateConfirmation)).one()
    assert confirmation.status == "reconciled"


def test_resolve_unknown_route_unavailable_is_409_and_audited(
    api: Api, db_session: Session
) -> None:
    response = api.post("resolve-unknown", {"confirmation_token": "y" * 43, **ACK})

    assert response.status_code == 409
    assert response.headers["cache-control"] == NO_STORE
    [event] = audit_events(db_session, "unknown_acknowledged")
    assert event.outcome == "rejected"
    assert event.reason == "google_user_password_reconciliation_not_available"


# HTTP mapping ----------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("code", "expected"),
    [
        (GoogleWorkspaceErrorCode.GOOGLE_RATE_LIMITED, 429),
        (GoogleWorkspaceErrorCode.GOOGLE_TIMEOUT, 504),
        (GoogleWorkspaceErrorCode.GOOGLE_NETWORK_ERROR, 503),
        (GoogleWorkspaceErrorCode.GOOGLE_SERVICE_UNAVAILABLE, 503),
        (GoogleWorkspaceErrorCode.CONNECTOR_NOT_CONFIGURED, 409),
        (GoogleWorkspaceErrorCode.CREDENTIALS_NOT_FOUND, 409),
        (GoogleWorkspaceErrorCode.INVALID_CREDENTIALS, 409),
        (GoogleWorkspaceErrorCode.DELEGATION_REJECTED, 403),
        (GoogleWorkspaceErrorCode.ORGANIZATION_ACCESS_DENIED, 403),
        (GoogleWorkspaceErrorCode.GOOGLE_USER_PASSWORD_REAUTHENTICATION_REQUIRED, 401),
        (GoogleWorkspaceErrorCode.GOOGLE_USER_PASSWORD_PRIVILEGE_REQUIRED, 403),
        (GoogleWorkspaceErrorCode.GOOGLE_USER_PASSWORD_STATE_CHANGED, 409),
        # Recovery lockdown has no dedicated status in any sibling family; keep the fallback.
        (GoogleWorkspaceErrorCode.RECOVERY_LOCKDOWN, 502),
        (GoogleWorkspaceErrorCode.GOOGLE_API_ERROR, 502),
    ],
)
def test_password_http_error_uses_shared_directory_mapping(
    code: GoogleWorkspaceErrorCode, expected: int
) -> None:
    assert password_http_error(GoogleWorkspaceError(code)).status_code == expected


def test_password_http_error_preserves_reconciliation_details() -> None:
    error = UserPasswordAmbiguousError(
        GoogleWorkspaceErrorCode.GOOGLE_NETWORK_ERROR,
        UUID("00000000-0000-0000-0000-000000000001"),
    )
    raised = password_http_error(
        error,
        extra_detail={"correlation_id": error.correlation_id, "reconciliation_available": True},
    )
    assert raised.status_code == 503
    assert raised.detail == {
        "code": "google_network_error",
        "message": str(error),
        "correlation_id": "00000000-0000-0000-0000-000000000001",
        "reconciliation_available": True,
    }


# Cache-Control on error responses --------------------------------------------------------


def test_password_route_error_responses_are_never_cacheable(
    api: Api, client: TestClient, db_session: Session
) -> None:
    unauthenticated = client.post(
        f"{api.base}/reauthenticate",
        json={"target_google_id": "user-1", "operation": "password_reset", "password": "x"},
    )
    assert unauthenticated.status_code == 401
    assert unauthenticated.json() == {"detail": "Not authenticated."}
    assert unauthenticated.headers["www-authenticate"] == "Bearer"

    api.roles.admin_assignments = ()
    forbidden = api.reauthenticate()
    assert forbidden.status_code == 403
    api.roles = FakeRoles(api.lookup)

    missing = client.post(
        BASE.format(organization_id="00000000-0000-0000-0000-000000000000") + "/reauthenticate",
        json={"target_google_id": "user-1", "operation": "password_reset", "password": "x"},
        headers=api.headers,
    )
    assert missing.status_code == 404

    setting_preview = api.preview("password_change_required")
    api.factory.clients = FakeFactory(
        [GoogleWorkspaceError(GoogleWorkspaceErrorCode.GOOGLE_API_ERROR)]
    ).clients
    bad_gateway = api.setting(setting_preview)
    assert bad_gateway.status_code == 502

    reset_preview = api.preview()
    conflict = api.reset(reset_preview, typed_confirmation="wrong")
    assert conflict.status_code == 409

    for response in (unauthenticated, forbidden, missing, conflict, bad_gateway):
        assert response.headers["cache-control"] == NO_STORE
        assert response.headers["pragma"] == "no-cache"


def test_unhandled_server_errors_are_never_cacheable(
    api: Api, testing_session_local: Any, auth_headers: dict[str, str]
) -> None:
    with (
        TestClient(app, raise_server_exceptions=False) as raw_client,
        patch(
            "app.api.v1.router.GoogleWorkspaceUserPasswordService.from_settings",
            side_effect=RuntimeError("simulated defect"),
        ),
    ):
        response = raw_client.post(
            f"{api.base}/reauthenticate",
            json={
                "target_google_id": "user-1",
                "operation": "password_reset",
                "password": DEMO_PASSWORD,
            },
            headers=auth_headers,
        )

    assert response.status_code == 500
    assert response.text == "Internal Server Error"
    assert "simulated defect" not in response.text
    assert response.headers["cache-control"] == NO_STORE
    assert response.headers["pragma"] == "no-cache"
