from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import (
    AuditEvent,
    ConnectorConfig,
    Customer,
    CustomerMembership,
    HistoricalOrganizationAnchor,
    Organization,
    User,
    WorkspaceOnboardingDraft,
    WorkspaceTenantIdentityReservation,
)
from app.services.passwords import hash_password
from app.services.workspace_onboarding import WorkspaceOnboardingService


def login(client: TestClient, email: str, password: str) -> dict[str, str]:
    response = client.post("/api/v1/auth/login", json={"email": email, "password": password})
    assert response.status_code == 200
    return {"Authorization": f"Bearer {response.json()['access_token']}"}


def tenant(db: Session) -> tuple[Customer, Organization]:
    customer = Customer(name=f"Onboarding {uuid4()}", slug=f"onboarding-{uuid4().hex}")
    db.add(customer)
    db.flush()
    organization = Organization(name=f"Onboarding Org {uuid4()}", customer_id=customer.id)
    db.add(organization)
    db.commit()
    return customer, organization


def create_draft(
    client: TestClient,
    headers: dict[str, str],
    customer: Customer,
    organization: Organization,
) -> dict[str, object]:
    response = client.post(
        "/api/v1/workspace-onboarding/drafts",
        headers=headers,
        json={
            "setup_path": "quick",
            "customer_id": str(customer.id),
            "organization_id": str(organization.id),
        },
    )
    assert response.status_code == 201, response.text
    return response.json()


def test_manifest_is_backend_owned_and_separates_read_and_write_scopes(
    client: TestClient, auth_headers: dict[str, str]
) -> None:
    response = client.get("/api/v1/workspace-onboarding/manifest", headers=auth_headers)

    assert response.status_code == 200
    payload = response.json()
    assert payload["required_read_scopes"] == [
        "https://www.googleapis.com/auth/admin.directory.user.readonly"
    ]
    assert (
        "https://www.googleapis.com/auth/admin.directory.user" in payload["optional_write_scopes"]
    )
    assert any(item["required_for_activation"] for item in payload["capabilities"])


def test_draft_is_resumable_revision_guarded_and_secret_free(
    client: TestClient, auth_headers: dict[str, str], db_session: Session
) -> None:
    customer, organization = tenant(db_session)
    draft = create_draft(client, auth_headers, customer, organization)

    updated = client.patch(
        f"/api/v1/workspace-onboarding/drafts/{draft['id']}",
        headers=auth_headers,
        json={
            "revision": draft["revision"],
            "primary_domain": "example.invalid",
            "admin_subject_email": "admin@example.invalid",
            "dwd_acknowledged": True,
        },
    )
    stale = client.patch(
        f"/api/v1/workspace-onboarding/drafts/{draft['id']}",
        headers=auth_headers,
        json={"revision": draft["revision"], "display_name": "Stale"},
    )
    resumed = client.get(f"/api/v1/workspace-onboarding/drafts/{draft['id']}", headers=auth_headers)

    assert updated.status_code == 200
    assert updated.json()["revision"] == draft["revision"] + 1
    assert stale.status_code == 409
    assert stale.json()["detail"]["code"] == "stale_draft"
    assert resumed.json()["primary_domain"] == "example.invalid"
    serialized = resumed.text
    assert "private_key" not in serialized
    assert "candidate_credential_ref" not in serialized


def test_draft_owner_isolation_and_customer_admin_authorization(
    client: TestClient, auth_headers: dict[str, str], db_session: Session
) -> None:
    customer, organization = tenant(db_session)
    draft = create_draft(client, auth_headers, customer, organization)
    password = "CustomerAdminPassword123!"
    other = User(
        email=f"other-{uuid4().hex}@example.invalid",
        full_name="Other customer admin",
        hashed_password=hash_password(password),
        role="customer_admin",
        is_active=True,
    )
    db_session.add(other)
    db_session.flush()
    db_session.add(
        CustomerMembership(
            user_id=other.id, customer_id=customer.id, role="customer_admin", is_active=True
        )
    )
    db_session.commit()
    other_headers = login(client, other.email, password)

    assert (
        client.get(
            f"/api/v1/workspace-onboarding/drafts/{draft['id']}", headers=other_headers
        ).status_code
        == 404
    )
    assert client.get("/api/v1/workspace-onboarding/drafts", headers=other_headers).json() == []


def test_customer_admin_cannot_create_customer_but_can_use_authorized_customer(
    client: TestClient, db_session: Session
) -> None:
    customer, organization = tenant(db_session)
    password = "ScopedAdminPassword123!"
    actor = User(
        email=f"scoped-{uuid4().hex}@example.invalid",
        full_name="Scoped administrator",
        hashed_password=hash_password(password),
        role="customer_admin",
        is_active=True,
    )
    db_session.add(actor)
    db_session.flush()
    db_session.add(
        CustomerMembership(
            user_id=actor.id, customer_id=customer.id, role="customer_admin", is_active=True
        )
    )
    db_session.commit()
    headers = login(client, actor.email, password)

    allowed = client.post(
        "/api/v1/workspace-onboarding/drafts",
        headers=headers,
        json={"customer_id": str(customer.id), "organization_id": str(organization.id)},
    )
    denied = client.post(
        "/api/v1/workspace-onboarding/drafts",
        headers=headers,
        json={
            "customer_name": "Unauthorized customer",
            "customer_slug": "unauthorized-customer",
            "organization_name": "Unauthorized organization",
        },
    )

    assert allowed.status_code == 201
    assert denied.status_code == 403
    assert denied.json()["detail"]["code"] == "platform_admin_required"


def test_activation_requires_fresh_verification_and_cancellation_is_terminal(
    client: TestClient, auth_headers: dict[str, str], db_session: Session
) -> None:
    customer, organization = tenant(db_session)
    draft = create_draft(client, auth_headers, customer, organization)
    activation = client.post(
        f"/api/v1/workspace-onboarding/drafts/{draft['id']}/activate",
        headers=auth_headers,
        json={"revision": draft["revision"]},
    )
    cancelled = client.post(
        f"/api/v1/workspace-onboarding/drafts/{draft['id']}/cancel",
        headers=auth_headers,
        json={"revision": draft["revision"]},
    )
    replay = client.patch(
        f"/api/v1/workspace-onboarding/drafts/{draft['id']}",
        headers=auth_headers,
        json={"revision": cancelled.json()["revision"], "display_name": "Replay"},
    )

    assert activation.status_code == 409
    assert activation.json()["detail"]["code"] == "fresh_verification_required"
    assert cancelled.status_code == 200
    assert cancelled.json()["status"] == "cancelled"
    assert replay.status_code == 409
    assert replay.json()["detail"]["code"] == "draft_not_editable"
    event = db_session.scalar(
        select(AuditEvent)
        .where(AuditEvent.action == "workspace_tenant.onboarding_cancelled")
        .order_by(AuditEvent.created_at.desc())
    )
    assert event is not None
    assert event.metadata_json == {"managed_candidate_removed": False}


def test_expired_draft_is_fail_closed_but_can_be_cancelled(
    client: TestClient, auth_headers: dict[str, str], db_session: Session
) -> None:
    customer, organization = tenant(db_session)
    created = create_draft(client, auth_headers, customer, organization)
    draft = db_session.get(WorkspaceOnboardingDraft, UUID(str(created["id"])))
    assert draft is not None
    draft.expires_at = datetime.now(UTC) - timedelta(minutes=1)
    db_session.commit()

    read = client.get(f"/api/v1/workspace-onboarding/drafts/{created['id']}", headers=auth_headers)
    cancelled = client.post(
        f"/api/v1/workspace-onboarding/drafts/{created['id']}/cancel",
        headers=auth_headers,
        json={"revision": created["revision"]},
    )

    assert read.status_code == 410
    assert read.json()["detail"]["code"] == "draft_expired"
    assert cancelled.status_code == 200
    assert cancelled.json()["status"] == "cancelled"


def test_activation_is_idempotent_after_a_fresh_verified_draft(
    client: TestClient,
    auth_headers: dict[str, str],
    db_session: Session,
) -> None:
    customer, organization = tenant(db_session)
    created = create_draft(client, auth_headers, customer, organization)
    actor = db_session.scalar(select(User).where(User.email == "admin@example.local"))
    draft = db_session.get(WorkspaceOnboardingDraft, UUID(str(created["id"])))
    assert actor is not None
    assert draft is not None
    draft.admin_subject_email = "admin@example.invalid"
    draft.credential_provider = "file"
    draft.candidate_credential_ref = "provisioned-test-reference"
    draft.service_account_email = "service-account@example.invalid"
    draft.service_account_client_id = "123456789012345678901"
    draft.dwd_acknowledged = True
    draft.verified_google_customer_id = f"C{uuid4().hex}"
    draft.verified_at = datetime.now(UTC)
    draft.verified_revision = draft.revision
    db_session.commit()

    service = WorkspaceOnboardingService(db_session)
    first_draft, first_connector = service.activate(actor, draft.id, draft.revision)
    second_draft, second_connector = service.activate(actor, draft.id, draft.revision)

    assert first_draft.status == "activated"
    assert second_draft.id == first_draft.id
    assert second_connector.id == first_connector.id
    assert (
        db_session.query(ConnectorConfig)
        .filter(ConnectorConfig.organization_id == organization.id)
        .count()
        == 1
    )


def test_reserved_identity_requires_current_revision_and_exact_reregistration_confirmation(
    client: TestClient,
    auth_headers: dict[str, str],
    db_session: Session,
) -> None:
    customer, organization = tenant(db_session)
    created = create_draft(client, auth_headers, customer, organization)
    draft = db_session.get(WorkspaceOnboardingDraft, UUID(str(created["id"])))
    assert draft is not None
    google_customer_id = f"C{uuid4().hex}"
    draft.admin_subject_email = "admin@example.invalid"
    draft.credential_provider = "file"
    draft.candidate_credential_ref = "fresh-provisioned-reference"
    draft.service_account_email = "fresh-service-account@example.invalid"
    draft.service_account_client_id = "123456789012345678902"
    draft.dwd_acknowledged = True
    draft.verified_google_customer_id = google_customer_id
    draft.verified_at = datetime.now(UTC)
    draft.verified_revision = draft.revision
    anchor = HistoricalOrganizationAnchor(
        id=organization.id,
        customer_id=customer.id,
        original_organization_id=organization.id,
        original_name=organization.name,
        removed_at=datetime.now(UTC),
    )
    reservation = WorkspaceTenantIdentityReservation(
        google_customer_id=google_customer_id,
        customer_id=customer.id,
        historical_organization_id=anchor.id,
        active_connector_id=None,
        state="reserved",
        reservation_revision=3,
        removed_at=datetime.now(UTC),
    )
    db_session.add_all([anchor, reservation])
    db_session.commit()

    service = WorkspaceOnboardingService(db_session)
    read = service.read(draft)
    assert read["reregistration_required"] is True
    assert read["identity_reservation_revision"] == 3

    for revision, confirmation in (
        (2, f"REREGISTER {google_customer_id}"),
        (3, "REREGISTER another-tenant"),
    ):
        response = client.post(
            f"/api/v1/workspace-onboarding/drafts/{draft.id}/activate",
            headers=auth_headers,
            json={
                "revision": draft.revision,
                "identity_reservation_revision": revision,
                "reregistration_confirmation": confirmation,
            },
        )
        assert response.status_code == 409
        assert response.json()["detail"]["code"] == "reregistration_authorization_required"

    activated = client.post(
        f"/api/v1/workspace-onboarding/drafts/{draft.id}/activate",
        headers=auth_headers,
        json={
            "revision": draft.revision,
            "identity_reservation_revision": 3,
            "reregistration_confirmation": f"REREGISTER {google_customer_id}",
        },
    )
    assert activated.status_code == 200, activated.text
    db_session.refresh(reservation)
    assert reservation.state == "claimed"
    assert reservation.reservation_revision == 4
    assert reservation.active_connector_id == UUID(activated.json()["connector_id"])
