from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient
from googleapiclient.errors import HttpError
from httplib2 import Response
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.connectors.google_workspace_credentials import DIRECTORY_USER_READONLY_SCOPE
from app.connectors.google_workspace_errors import GoogleWorkspaceError, GoogleWorkspaceErrorCode
from app.models import AuditEvent
from app.services.google_workspace_deleted_users import (
    FALLBACK_PAGE_SIZE,
    GOOGLE_RESTORE_WINDOW,
    MAX_FALLBACK_PAGES,
    GoogleWorkspaceDeletedUser,
    GoogleWorkspaceDeletedUserInventory,
    GoogleWorkspaceDeletedUsers,
)
from app.services.google_workspace_user_lookup import GoogleWorkspaceUserLookupResult
from tests.test_customer_data_scoping import (
    add_membership,
    add_user,
    create_customer,
    create_organization,
    login_headers,
)
from tests.test_google_workspace_connection import create_connector

NOW = datetime(2026, 12, 18, 12, 0, tzinfo=UTC)


class FakeRequest:
    def __init__(self, client: FakeClient) -> None:
        self.client = client

    def execute(self, **kwargs: Any) -> Any:
        self.client.calls[-1]["execute_kwargs"] = kwargs
        if isinstance(self.client.response, Exception):
            raise self.client.response
        return self.client.response


class FakeUsers:
    def __init__(self, client: FakeClient) -> None:
        self.client = client

    def list(self, **kwargs: Any) -> FakeRequest:
        self.client.calls.append({"method": "list", "kwargs": kwargs})
        return FakeRequest(self.client)


class FakeClient:
    def __init__(self, response: Any) -> None:
        self.response = response
        self.calls: list[dict[str, Any]] = []
        self.closed = False

    def users(self) -> FakeUsers:
        return FakeUsers(self)

    def close(self) -> None:
        self.closed = True


class FakeFactory:
    def __init__(self, responses: list[Any]) -> None:
        self.clients = [FakeClient(response) for response in responses]
        self.used: list[FakeClient] = []
        self.calls: list[dict[str, Any]] = []

    def for_directory_users(self, **kwargs: Any) -> FakeClient:
        self.calls.append(kwargs)
        client = self.clients.pop(0)
        self.used.append(client)
        return client


class FakeLookup:
    def lookup(self, **kwargs: Any) -> GoogleWorkspaceUserLookupResult:
        return GoogleWorkspaceUserLookupResult(
            id="admin-1",
            customer_id="C-google-1",
            full_name="Administrator",
            primary_email="admin@example.com",
            aliases=[],
            non_editable_aliases=[],
            suspended=False,
            archived=False,
            org_unit_path="/",
            is_mailbox_setup=True,
            matched_by="primary_email",
            is_super_admin=True,
        )


def deleted_record(**overrides: Any) -> dict[str, Any]:
    value: dict[str, Any] = {
        "id": "deleted-1",
        "primaryEmail": "former@example.com",
        "customerId": "C-google-1",
        "name": {"fullName": "Former Employee"},
        "orgUnitPath": "/Sales",
        "deletionTime": "2026-12-10T09:00:00.000Z",
        "isAdmin": False,
        "isDelegatedAdmin": False,
    }
    value.update(overrides)
    return value


def service(db: Session, responses: list[Any]) -> tuple[GoogleWorkspaceDeletedUsers, FakeFactory]:
    factory = FakeFactory(responses)
    return GoogleWorkspaceDeletedUsers(db, factory, FakeLookup()), factory  # type: ignore[arg-type]


def test_inventory_is_one_read_only_bounded_list_with_restore_window_estimate(
    db_session: Session,
) -> None:
    connector, actor = create_connector(db_session)
    old = deleted_record(id="deleted-2", deletionTime="2026-11-01T00:00:00Z")
    inventory, factory = service(
        db_session, [{"users": [deleted_record(), old], "nextPageToken": "next-page"}]
    )

    result = inventory.list_deleted_users(
        actor=actor,
        organization_id=connector.organization_id,
        page_size=50,
        page_token=None,
        now=NOW,
    )

    assert factory.calls[0]["scopes"] == (DIRECTORY_USER_READONLY_SCOPE,)
    client = factory.used[0]
    assert client.calls == [
        {
            "method": "list",
            "kwargs": {
                "customer": "C-google-1",
                "showDeleted": "true",
                "maxResults": 50,
                "fields": (
                    "users(id,primaryEmail,customerId,name(fullName),orgUnitPath,deletionTime,"
                    "isAdmin,isDelegatedAdmin),nextPageToken"
                ),
            },
            "execute_kwargs": {"num_retries": 0},
        }
    ]
    assert client.closed is True
    assert result.next_page_token == "next-page"
    first, second = result.users
    assert first.deletion_time == datetime(2026, 12, 10, 9, 0, tzinfo=UTC)
    assert first.restore_window_ends_at == first.deletion_time + GOOGLE_RESTORE_WINDOW
    assert first.within_estimated_restore_window is True
    assert second.within_estimated_restore_window is False
    assert "estimate" in result.restore_window_notice
    assert "not necessarily all of its data" in result.restore_window_notice


def test_inventory_rejects_cross_customer_record(db_session: Session) -> None:
    connector, actor = create_connector(db_session)
    inventory, factory = service(
        db_session, [{"users": [deleted_record(customerId="C-other")]}]
    )

    with pytest.raises(GoogleWorkspaceError) as raised:
        inventory.list_deleted_users(
            actor=actor, organization_id=connector.organization_id, page_size=25, page_token=None
        )

    assert raised.value.code == GoogleWorkspaceErrorCode.GOOGLE_TENANT_MISMATCH
    assert factory.used[0].closed is True


def test_inventory_unknown_deletion_time_is_not_presented_as_restorable(
    db_session: Session,
) -> None:
    connector, actor = create_connector(db_session)
    inventory, _ = service(db_session, [{"users": [deleted_record(deletionTime=None)]}])

    result = inventory.list_deleted_users(
        actor=actor, organization_id=connector.organization_id, page_size=25, page_token=None
    )

    assert result.users[0].restore_window_ends_at is None
    assert result.users[0].within_estimated_restore_window is None


def test_invalid_page_token_maps_to_safe_error(db_session: Session) -> None:
    connector, actor = create_connector(db_session)
    error = HttpError(Response({"status": "400"}), b'{"error":{"message":"secret detail"}}')
    inventory, _ = service(db_session, [error])

    with pytest.raises(GoogleWorkspaceError) as raised:
        inventory.list_deleted_users(
            actor=actor,
            organization_id=connector.organization_id,
            page_size=25,
            page_token="stale-token",
        )

    assert raised.value.code == GoogleWorkspaceErrorCode.GOOGLE_PAGE_TOKEN_INVALID
    assert "secret detail" not in str(raised.value)


def test_exact_deleted_user_resolution_is_decided_by_immutable_id(db_session: Session) -> None:
    connector, actor = create_connector(db_session)
    other = deleted_record(id="deleted-other")
    inventory, factory = service(
        db_session,
        # Second lookup: the narrowed query misses the ID, so one fallback page is read.
        [{"users": [other, deleted_record()]}, {"users": [other]}, {"users": [other]}],
    )

    found = inventory.find_deleted_user(
        actor=actor,
        organization_id=connector.organization_id,
        google_customer_id="C-google-1",
        user_id="deleted-1",
        primary_email="Former@Example.com",
        now=NOW,
    )
    missing = inventory.find_deleted_user(
        actor=actor,
        organization_id=connector.organization_id,
        google_customer_id="C-google-1",
        user_id="deleted-1",
        primary_email="former@example.com",
        now=NOW,
    )

    assert found is not None and found.id == "deleted-1"
    assert missing is None
    assert factory.used[0].calls[0]["kwargs"]["query"] == "email='former@example.com'"
    assert factory.used[0].calls[0]["kwargs"]["showDeleted"] == "true"
    fallback = factory.used[2].calls[0]["kwargs"]
    assert "query" not in fallback
    assert fallback["maxResults"] == FALLBACK_PAGE_SIZE
    assert fallback["showDeleted"] == "true"
    assert fallback["customer"] == "C-google-1"


def test_lookup_pages_the_deleted_listing_when_google_ignores_the_query(
    db_session: Session,
) -> None:
    """More than ten deleted users and an ignored query must not produce a false "not deleted"."""

    connector, actor = create_connector(db_session)
    others = [deleted_record(id=f"deleted-other-{index}") for index in range(10)]
    inventory, factory = service(
        db_session,
        [
            {"users": others},  # query ignored: the first ten unrelated deleted users
            {"users": others, "nextPageToken": "page-2"},
            {"users": [deleted_record(customerId=None)]},  # tenant-scoped, customerId omitted
        ],
    )

    found = inventory.find_deleted_user(
        actor=actor,
        organization_id=connector.organization_id,
        google_customer_id="C-google-1",
        user_id="deleted-1",
        primary_email="former@example.com",
        now=NOW,
    )

    assert found is not None and found.id == "deleted-1"
    assert factory.used[2].calls[0]["kwargs"]["pageToken"] == "page-2"
    assert all(
        call["execute_kwargs"] == {"num_retries": 0}
        for client in factory.used
        for call in client.calls
    )
    assert all(client.closed for client in factory.used)


def test_lookup_fails_closed_when_the_fallback_page_cap_is_reached(db_session: Session) -> None:
    connector, actor = create_connector(db_session)
    other = deleted_record(id="deleted-other")
    inventory, factory = service(
        db_session,
        [{"users": []}]
        + [{"users": [other], "nextPageToken": f"p{index}"} for index in range(MAX_FALLBACK_PAGES)],
    )

    with pytest.raises(GoogleWorkspaceError) as raised:
        inventory.find_deleted_user(
            actor=actor,
            organization_id=connector.organization_id,
            google_customer_id="C-google-1",
            user_id="deleted-1",
            primary_email="former@example.com",
        )

    assert raised.value.code == GoogleWorkspaceErrorCode.GOOGLE_DELETED_USER_LOOKUP_INCOMPLETE
    assert len(factory.used) == 1 + MAX_FALLBACK_PAGES


def test_fallback_lookup_still_rejects_a_record_of_another_customer(
    db_session: Session,
) -> None:
    connector, actor = create_connector(db_session)
    inventory, _ = service(
        db_session, [{"users": []}, {"users": [deleted_record(customerId="C-other")]}]
    )

    with pytest.raises(GoogleWorkspaceError) as raised:
        inventory.find_deleted_user(
            actor=actor,
            organization_id=connector.organization_id,
            google_customer_id="C-google-1",
            user_id="deleted-1",
            primary_email="former@example.com",
        )

    assert raised.value.code == GoogleWorkspaceErrorCode.GOOGLE_TENANT_MISMATCH


def test_inventory_accepts_a_tenant_scoped_record_without_customer_id(
    db_session: Session,
) -> None:
    connector, actor = create_connector(db_session)
    record = deleted_record()
    del record["customerId"]
    inventory, _ = service(db_session, [{"users": [record, deleted_record(id="deleted-2")]}])

    result = inventory.list_deleted_users(
        actor=actor, organization_id=connector.organization_id, page_size=25, page_token=None
    )

    assert [user.id for user in result.users] == ["deleted-1", "deleted-2"]


def test_duplicate_immutable_id_in_deleted_inventory_fails_closed(db_session: Session) -> None:
    connector, actor = create_connector(db_session)
    inventory, _ = service(db_session, [{"users": [deleted_record(), deleted_record()]}])

    with pytest.raises(GoogleWorkspaceError) as raised:
        inventory.find_deleted_user(
            actor=actor,
            organization_id=connector.organization_id,
            google_customer_id="C-google-1",
            user_id="deleted-1",
            primary_email="former@example.com",
        )

    assert raised.value.code == GoogleWorkspaceErrorCode.GOOGLE_USER_LOOKUP_MISMATCH


def _inventory_result() -> GoogleWorkspaceDeletedUserInventory:
    deleted_at = NOW - timedelta(days=2)
    return GoogleWorkspaceDeletedUserInventory(
        users=[
            GoogleWorkspaceDeletedUser(
                id="deleted-1",
                primary_email="former@example.com",
                full_name="Former Employee",
                org_unit_path="/Sales",
                deletion_time=deleted_at,
                restore_window_ends_at=deleted_at + GOOGLE_RESTORE_WINDOW,
                within_estimated_restore_window=True,
                was_super_admin=False,
                was_delegated_admin=False,
            )
        ],
        next_page_token=None,
    )


def test_deleted_inventory_endpoint_audits_counts_without_identities(
    client: TestClient, auth_headers: dict[str, str], db_session: Session
) -> None:
    organization = create_organization(client, auth_headers, None, "Deleted Inventory Org")
    fake = type(
        "FakeInventory", (), {"list_deleted_users": lambda self, **kwargs: _inventory_result()}
    )()

    with patch(
        "app.api.v1.user_lifecycle.GoogleWorkspaceDeletedUsers.from_settings",
        return_value=fake,
    ):
        response = client.post(
            f"/api/v1/organizations/{organization['id']}/google-workspace/users/deleted/list",
            json={"page_size": 25},
            headers=auth_headers,
        )

    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-store, max-age=0"
    body = response.json()
    assert body["read_only"] is True
    assert body["users"][0]["id"] == "deleted-1"
    assert body["users"][0]["within_estimated_restore_window"] is True
    event = db_session.scalar(
        select(AuditEvent).where(AuditEvent.action == "google_workspace.deleted_users.listed")
    )
    assert event is not None
    assert event.metadata_json == {
        "result_count": 1,
        "has_next_page": False,
        "page_requested": False,
        "page_size": 25,
    }
    assert "former@example.com" not in str(event.metadata_json)


@pytest.mark.parametrize("role", ["customer_user", "customer_viewer"])
def test_deleted_inventory_requires_customer_admin(
    client: TestClient, auth_headers: dict[str, str], db_session: Session, role: str
) -> None:
    customer = create_customer(client, auth_headers, f"Deleted RBAC {role}")
    organization = create_organization(client, auth_headers, customer["id"], "Deleted RBAC")
    operator = add_user(db_session, f"deleted-{role}@example.test")
    add_membership(db_session, operator, customer["id"], role)

    with patch(
        "app.api.v1.user_lifecycle.GoogleWorkspaceDeletedUsers.from_settings"
    ) as from_settings:
        response = client.post(
            f"/api/v1/organizations/{organization['id']}/google-workspace/users/deleted/list",
            json={},
            headers=login_headers(client, operator.email),
        )

    assert response.status_code == 403
    from_settings.assert_not_called()


def test_deleted_inventory_is_tenant_isolated(
    client: TestClient, auth_headers: dict[str, str], db_session: Session
) -> None:
    own = create_customer(client, auth_headers, "Deleted Own Customer")
    other = create_customer(client, auth_headers, "Deleted Other Customer")
    other_organization = create_organization(client, auth_headers, other["id"], "Other Org")
    admin = add_user(db_session, "deleted-own-admin@example.test")
    add_membership(db_session, admin, own["id"], "customer_admin")

    with patch(
        "app.api.v1.user_lifecycle.GoogleWorkspaceDeletedUsers.from_settings"
    ) as from_settings:
        response = client.post(
            f"/api/v1/organizations/{other_organization['id']}"
            "/google-workspace/users/deleted/list",
            json={},
            headers=login_headers(client, admin.email),
        )

    assert response.status_code in {403, 404}
    from_settings.assert_not_called()


def test_deleted_inventory_rejects_unexpected_fields(
    client: TestClient, auth_headers: dict[str, str]
) -> None:
    organization = create_organization(client, auth_headers, None, "Deleted Strict Org")

    response = client.post(
        f"/api/v1/organizations/{organization['id']}/google-workspace/users/deleted/list",
        json={"page_size": 25, "query": "email:*"},
        headers=auth_headers,
    )

    assert response.status_code == 422
