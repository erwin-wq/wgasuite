from datetime import UTC, datetime, timedelta
from uuid import uuid4

from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.models import (
    ConnectorConfig,
    Customer,
    CustomerMembership,
    GoogleWorkspaceCapabilityEvidence,
    Organization,
    User,
)
from app.services.passwords import hash_password


def create_tenant(
    db: Session,
    *,
    customer_name: str,
    google_customer_id: str | None,
    lifecycle_state: str = "active",
    connection_health: str = "healthy",
) -> tuple[Customer, Organization, ConnectorConfig]:
    customer = Customer(name=customer_name, slug=f"tenant-{uuid4().hex}", status="active")
    db.add(customer)
    db.flush()
    organization = Organization(
        customer_id=customer.id,
        name=f"{customer_name} Organization {uuid4().hex[:8]}",
    )
    db.add(organization)
    db.flush()
    connector = ConnectorConfig(
        organization_id=organization.id,
        status="connected",
        display_name=f"{customer_name} Workspace",
        primary_domain="configured.example.invalid",
        admin_subject_email="configured-admin@example.invalid",
        credential_provider="managed_file",
        credential_ref="opaque-reference",
        lifecycle_state=lifecycle_state,
        connection_health=connection_health,
        identity_verification_status=(
            "verified" if google_customer_id else "legacy_unverified"
        ),
        google_customer_id=google_customer_id,
        identity_verified_at=datetime.now(UTC) if google_customer_id else None,
        last_successful_verification_at=datetime.now(UTC) if google_customer_id else None,
    )
    db.add(connector)
    db.commit()
    return customer, organization, connector


def login(client: TestClient, email: str, password: str) -> dict[str, str]:
    response = client.post("/api/v1/auth/login", json={"email": email, "password": password})
    assert response.status_code == 200
    return {"Authorization": f"Bearer {response.json()['access_token']}"}


def test_workspace_tenant_inventory_is_local_sanitized_and_revision_aware(
    client: TestClient,
    auth_headers: dict[str, str],
    db_session: Session,
) -> None:
    customer, organization, connector = create_tenant(
        db_session,
        customer_name="Inventory Customer",
        google_customer_id="C-safe-inventory",
    )
    db_session.add(
        GoogleWorkspaceCapabilityEvidence(
            connector_config_id=connector.id,
            capability_key="directory.users.read",
            config_revision=connector.connection_config_revision - 1,
            status="verified",
            checked_at=datetime.now(UTC) - timedelta(days=1),
        )
    )
    db_session.commit()

    response = client.get("/api/v1/workspace-tenants", headers=auth_headers)

    assert response.status_code == 200
    tenant = next(item for item in response.json() if item["id"] == str(connector.id))
    assert tenant["customer_id"] == str(customer.id)
    assert tenant["organization_id"] == str(organization.id)
    assert tenant["google_customer_id"] == "C-safe-inventory"
    assert tenant["service_account_client_id"] == connector.service_account_client_id
    assert tenant["delegated_administrator_configured"] is True
    assert tenant["credential_ownership"] == "managed"
    assert tenant["available_actions"] == [
        "view_connection",
        "test_connection",
        "run_diagnostics",
        "replace_connection",
        "disable",
        "disconnect",
    ]
    assert tenant["lifecycle_revision"] == 1
    assert tenant["cleanup_status"] == "not_required"
    assert tenant["capabilities"][0]["status"] == "stale"
    serialized = str(tenant)
    assert "configured-admin@example.invalid" not in serialized
    assert "opaque-reference" not in serialized


def test_workspace_tenant_inventory_is_customer_scoped_and_redacts_identity_for_non_admin(
    client: TestClient,
    db_session: Session,
) -> None:
    own_customer, _, own_connector = create_tenant(
        db_session,
        customer_name="Scoped Own",
        google_customer_id="C-scoped-own",
    )
    _, _, other_connector = create_tenant(
        db_session,
        customer_name="Scoped Other",
        google_customer_id="C-scoped-other",
    )
    password = "ScopedPassword123!"
    user = User(
        email=f"scoped-{uuid4().hex}@example.invalid",
        full_name="Scoped User",
        hashed_password=hash_password(password),
        role="customer_user",
        is_active=True,
    )
    db_session.add(user)
    db_session.flush()
    db_session.add(
        CustomerMembership(
            user_id=user.id,
            customer_id=own_customer.id,
            role="customer_user",
            is_active=True,
        )
    )
    db_session.commit()
    headers = login(client, user.email, password)

    response = client.get("/api/v1/workspace-tenants", headers=headers)
    assert response.status_code == 200
    assert [item["id"] for item in response.json()] == [str(own_connector.id)]
    assert response.json()[0]["google_customer_id"] is None
    assert response.json()[0]["service_account_client_id"] is None
    assert (
        client.get(f"/api/v1/workspace-tenants/{other_connector.id}", headers=headers).status_code
        == 404
    )


def test_workspace_tenant_inventory_allows_inactive_local_inspection_but_not_testing(
    client: TestClient,
    auth_headers: dict[str, str],
    db_session: Session,
) -> None:
    customer, _, connector = create_tenant(
        db_session,
        customer_name="Inactive Inventory",
        google_customer_id="C-inactive-inventory",
    )
    customer.status = "inactive"
    db_session.commit()

    response = client.get(f"/api/v1/workspace-tenants/{connector.id}", headers=auth_headers)

    assert response.status_code == 200
    assert response.json()["customer_status"] == "inactive"
    assert response.json()["available_actions"] == ["view_connection"]


def test_customer_user_cannot_change_delegated_administrator(
    client: TestClient,
    db_session: Session,
) -> None:
    customer, _, connector = create_tenant(
        db_session,
        customer_name="Delegated Admin Guard",
        google_customer_id="C-delegated-admin-guard",
    )
    password = "GuardPassword123!"
    user = User(
        email=f"guard-{uuid4().hex}@example.invalid",
        full_name="Connector Operator",
        hashed_password=hash_password(password),
        role="customer_user",
        is_active=True,
    )
    db_session.add(user)
    db_session.flush()
    db_session.add(
        CustomerMembership(
            user_id=user.id,
            customer_id=customer.id,
            role="customer_user",
            is_active=True,
        )
    )
    db_session.commit()
    headers = login(client, user.email, password)

    denied = client.patch(
        f"/api/v1/connector-configs/{connector.id}",
        json={"admin_subject_email": "replacement@example.invalid"},
        headers=headers,
    )
    allowed = client.patch(
        f"/api/v1/connector-configs/{connector.id}",
        json={"display_name": "Renamed Workspace"},
        headers=headers,
    )

    assert denied.status_code == 403
    assert allowed.status_code == 200
    db_session.refresh(connector)
    assert connector.admin_subject_email == "configured-admin@example.invalid"
