"""Fail-closed tenant states must not surface as upstream (502) failures on group endpoints."""

from __future__ import annotations

from typing import Any
from unittest.mock import MagicMock, patch

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.api.v1.router import group_alias_http_error, group_http_error
from app.connectors.google_workspace_errors import GoogleWorkspaceError, GoogleWorkspaceErrorCode
from tests.test_google_workspace_connection import create_connector

TENANT_CODES = [
    (GoogleWorkspaceErrorCode.TENANT_LIFECYCLE_BLOCKED, 409),
    (GoogleWorkspaceErrorCode.CUSTOMER_INACTIVE, 409),
    (GoogleWorkspaceErrorCode.TENANT_IDENTITY_UNVERIFIED, 409),
    (GoogleWorkspaceErrorCode.TENANT_IDENTITY_DUPLICATE, 409),
    (GoogleWorkspaceErrorCode.CONNECTOR_NOT_CONFIGURED, 409),
    (GoogleWorkspaceErrorCode.CREDENTIAL_REFERENCE_MISSING, 409),
    (GoogleWorkspaceErrorCode.CREDENTIALS_NOT_FOUND, 409),
    (GoogleWorkspaceErrorCode.INVALID_CREDENTIALS, 409),
    (GoogleWorkspaceErrorCode.INVALID_ADMIN_SUBJECT, 409),
    (GoogleWorkspaceErrorCode.DELEGATION_FAILED, 409),
    (GoogleWorkspaceErrorCode.DELEGATION_REJECTED, 403),
    (GoogleWorkspaceErrorCode.RECOVERY_LOCKDOWN, 503),
    (GoogleWorkspaceErrorCode.ORGANIZATION_NOT_FOUND, 404),
    (GoogleWorkspaceErrorCode.ORGANIZATION_ACCESS_DENIED, 403),
]


@pytest.mark.parametrize(("code", "expected"), TENANT_CODES)
def test_group_and_alias_mappings_keep_tenant_states_out_of_502(
    code: GoogleWorkspaceErrorCode, expected: int
) -> None:
    assert group_http_error(GoogleWorkspaceError(code)).status_code == expected
    assert group_alias_http_error(GoogleWorkspaceError(code)).status_code == expected


def test_alias_reconciliation_expired_is_a_conflict() -> None:
    error = GoogleWorkspaceError(GoogleWorkspaceErrorCode.GOOGLE_GROUP_ALIAS_RECONCILIATION_EXPIRED)
    assert group_alias_http_error(error).status_code == 409


def test_upstream_failures_still_map_to_bad_gateway() -> None:
    error = GoogleWorkspaceError(GoogleWorkspaceErrorCode.GOOGLE_API_ERROR)
    assert group_http_error(error).status_code == 502
    assert group_alias_http_error(error).status_code == 502


def _blocked_service() -> Any:
    service = MagicMock()
    blocked = GoogleWorkspaceError(GoogleWorkspaceErrorCode.TENANT_LIFECYCLE_BLOCKED)
    service.preview.side_effect = blocked
    service.inventory.side_effect = blocked
    return service


def test_role_and_alias_endpoints_return_409_for_blocked_tenant_lifecycle(
    client: TestClient, auth_headers: dict[str, str], db_session: Session
) -> None:
    connector, _ = create_connector(db_session)
    base = f"/api/v1/organizations/{connector.organization_id}/google-workspace/groups"
    with (
        patch(
            "app.api.v1.router.GoogleWorkspaceGroupMemberRoleService.from_settings",
            return_value=_blocked_service(),
        ),
        patch(
            "app.api.v1.router.GoogleWorkspaceGroupAliasService.from_settings",
            return_value=_blocked_service(),
        ),
    ):
        role = client.post(
            f"{base}/members/role/preview",
            headers=auth_headers,
            json={
                "group_email": "team@primary.example",
                "member_email": "person@primary.example",
                "target_role": "MANAGER",
            },
        )
        alias = client.post(
            f"{base}/aliases/inventory",
            headers=auth_headers,
            json={"group_google_id": "group-1"},
        )

    assert role.status_code == 409
    assert role.json()["detail"]["code"] == "tenant_lifecycle_blocked"
    assert alias.status_code == 409
    assert alias.json()["detail"]["code"] == "tenant_lifecycle_blocked"
