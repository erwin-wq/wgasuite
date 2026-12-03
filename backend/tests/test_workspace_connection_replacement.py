from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import (
    AuditEvent,
    ConnectorConfig,
    Customer,
    CustomerMembership,
    GoogleWorkspaceCapabilityEvidence,
    Organization,
    User,
    WorkspaceConnectionCandidate,
    WorkspaceCredentialCleanupJob,
)
from app.services.google_workspace_credential_import import (
    CredentialImportError,
    ManagedCredentialStore,
)
from app.services.passwords import hash_password
from app.services.workspace_connection_replacement import (
    ReplacementError,
    WorkspaceConnectionReplacementService,
)
from tests.test_google_workspace_credential_import import service_account_key


class FakeRequest:
    def __init__(self, response: dict[str, object]) -> None:
        self.response = response
        self.num_retries: int | None = None

    def execute(self, *, num_retries: int) -> dict[str, object]:
        self.num_retries = num_retries
        return self.response


class FakeUsers:
    def __init__(self, response: dict[str, object]) -> None:
        self.response = response
        self.kwargs: dict[str, object] | None = None

    def get(self, **kwargs: object) -> FakeRequest:
        self.kwargs = kwargs
        return FakeRequest(self.response)


class FakeClient:
    def __init__(self, response: dict[str, object]) -> None:
        self.users_resource = FakeUsers(response)
        self.closed = False

    def users(self) -> FakeUsers:
        return self.users_resource

    def close(self) -> None:
        self.closed = True


def replacement_settings(tmp_path: Path) -> SimpleNamespace:
    return SimpleNamespace(
        google_workspace_managed_credentials_directory=tmp_path / "managed",
        google_workspace_credentials_directory=tmp_path / "external",
        google_workspace_request_timeout_seconds=20,
        google_workspace_credential_max_bytes=65_536,
    )


def active_tenant(
    db: Session, tmp_path: Path
) -> tuple[User, Customer, Organization, ConnectorConfig, dict[str, str]]:
    actor = db.scalar(select(User).where(User.email == "admin@example.local"))
    assert actor is not None
    customer = Customer(name=f"Rotation {uuid4()}", slug=f"rotation-{uuid4().hex}")
    db.add(customer)
    db.flush()
    organization = Organization(name=f"Rotation Org {uuid4()}", customer_id=customer.id)
    db.add(organization)
    db.flush()
    credential = service_account_key()
    ManagedCredentialStore(tmp_path / "managed").store(organization.id, credential)
    connector = ConnectorConfig(
        organization_id=organization.id,
        status="connected",
        lifecycle_state="active",
        connection_health="healthy",
        identity_verification_status="verified",
        google_customer_id="C-rotation",
        admin_subject_email="admin@example.invalid",
        credential_provider="managed_file",
        credential_ref="service-account",
        service_account_email=credential["client_email"],
        service_account_client_id=credential["client_id"],
    )
    db.add(connector)
    db.flush()
    db.add(
        GoogleWorkspaceCapabilityEvidence(
            connector_config_id=connector.id,
            capability_key="directory.users.read",
            config_revision=connector.connection_config_revision,
            status="verified",
        )
    )
    db.commit()
    return actor, customer, organization, connector, credential


def service(
    db: Session, tmp_path: Path, response: dict[str, object]
) -> WorkspaceConnectionReplacementService:
    with patch(
        "app.services.workspace_connection_replacement.get_settings",
        return_value=replacement_settings(tmp_path),
    ):
        return WorkspaceConnectionReplacementService(
            db, client_builder=lambda *args, **kwargs: FakeClient(response)
        )


def create_candidate(
    replacement: WorkspaceConnectionReplacementService,
    actor: User,
    connector: ConnectorConfig,
) -> WorkspaceConnectionCandidate:
    return replacement.create(
        actor,
        connector.id,
        SimpleNamespace(
            workflow="credential_rotation",
            expected_active_revision=connector.connection_config_revision,
            admin_subject_email=None,
            selected_capability_ids=["directory.users.read"],
        ),
    )


def test_managed_rotation_preserves_active_until_verified_atomic_promotion_and_cleanup(
    db_session: Session, tmp_path: Path
) -> None:
    actor, _, organization, connector, old_credential = active_tenant(db_session, tmp_path)
    replacement = service(
        db_session,
        tmp_path,
        {
            "id": "admin-id",
            "primaryEmail": "admin@example.invalid",
            "customerId": "C-rotation",
        },
    )
    candidate = create_candidate(replacement, actor, connector)
    new_credential = service_account_key()
    new_credential["client_id"] = "987654321098765432109"
    candidate = replacement.import_managed(
        actor,
        connector.id,
        candidate.id,
        candidate.revision,
        json.dumps(new_credential).encode(),
    )

    db_session.refresh(connector)
    assert connector.credential_ref == "service-account"
    assert connector.service_account_client_id == old_credential["client_id"]
    assert (tmp_path / "managed" / str(candidate.id) / "service-account.json").exists()

    candidate = replacement.verify_identity(actor, connector.id, candidate.id, candidate.revision)
    promoted = replacement.promote(
        actor,
        connector.id,
        candidate.id,
        SimpleNamespace(
            revision=candidate.revision,
            expected_active_revision=connector.connection_config_revision,
            idempotency_key=uuid4(),
        ),
    )

    db_session.refresh(connector)
    assert promoted.status == "promoted"
    assert connector.service_account_client_id == new_credential["client_id"]
    assert connector.credential_ref == f"active-{candidate.id.hex}"
    assert not (tmp_path / "managed" / str(organization.id) / "service-account.json").exists()
    assert not (tmp_path / "managed" / str(candidate.id)).exists()
    assert (
        tmp_path / "managed" / str(organization.id) / f"active-{candidate.id.hex}.json"
    ).exists()
    cleanup_jobs = list(db_session.scalars(select(WorkspaceCredentialCleanupJob)).all())
    assert len(cleanup_jobs) == 2
    assert {item.status for item in cleanup_jobs} == {"completed"}
    assert {item.attempts for item in cleanup_jobs} == {1}
    event = db_session.scalar(
        select(AuditEvent).where(AuditEvent.action == "workspace_tenant.replacement_promoted")
    )
    assert event is not None
    assert "private_key" not in str(event.metadata_json)
    assert "credential_ref" not in str(event.metadata_json)


def test_wrong_google_customer_fails_closed_and_keeps_active_binding(
    db_session: Session, tmp_path: Path
) -> None:
    actor, _, organization, connector, credential = active_tenant(db_session, tmp_path)
    replacement = service(
        db_session,
        tmp_path,
        {
            "id": "admin-id",
            "primaryEmail": "admin@example.invalid",
            "customerId": "C-other",
        },
    )
    candidate = create_candidate(replacement, actor, connector)

    with pytest.raises(ReplacementError) as error:
        replacement.verify_identity(actor, connector.id, candidate.id, candidate.revision)

    assert error.value.code == "google_tenant_mismatch"
    db_session.refresh(connector)
    assert connector.credential_ref == "service-account"
    assert connector.service_account_client_id == credential["client_id"]
    assert (tmp_path / "managed" / str(organization.id) / "service-account.json").exists()


def test_stale_revision_and_cancellation_remove_only_candidate_material(
    db_session: Session, tmp_path: Path
) -> None:
    actor, _, organization, connector, _ = active_tenant(db_session, tmp_path)
    replacement = service(db_session, tmp_path, {})
    candidate = create_candidate(replacement, actor, connector)
    candidate = replacement.import_managed(
        actor,
        connector.id,
        candidate.id,
        candidate.revision,
        json.dumps(service_account_key()).encode(),
    )
    with pytest.raises(ReplacementError) as stale:
        replacement.cancel(actor, connector.id, candidate.id, candidate.revision - 1)
    assert stale.value.code == "stale_candidate_revision"

    cancelled = replacement.cancel(actor, connector.id, candidate.id, candidate.revision)
    assert cancelled.status == "cancelled"
    assert not (tmp_path / "managed" / str(candidate.id)).exists()
    assert (tmp_path / "managed" / str(organization.id) / "service-account.json").exists()


def test_active_verified_connector_legacy_replacement_paths_are_blocked(
    client: TestClient,
    auth_headers: dict[str, str],
    db_session: Session,
    tmp_path: Path,
) -> None:
    _, _, _, connector, _ = active_tenant(db_session, tmp_path)

    patch_response = client.patch(
        f"/api/v1/connector-configs/{connector.id}",
        headers=auth_headers,
        json={"admin_subject_email": "replacement@example.invalid"},
    )
    upload_response = client.put(
        f"/api/v1/connector-configs/{connector.id}/credentials",
        headers={**auth_headers, "Content-Type": "application/json"},
        content=json.dumps(service_account_key()),
    )
    external_response = client.put(
        f"/api/v1/connector-configs/{connector.id}/credentials/external",
        headers=auth_headers,
        json={"credential_ref": "replacement"},
    )
    metadata_response = client.patch(
        f"/api/v1/connector-configs/{connector.id}",
        headers=auth_headers,
        json={"notes": "Safe metadata update"},
    )

    assert patch_response.status_code == 409
    assert patch_response.json()["detail"]["code"] == "staged_replacement_required"
    assert upload_response.status_code == 409
    assert upload_response.json()["detail"]["code"] == "staged_replacement_required"
    assert external_response.status_code == 409
    assert external_response.json()["detail"]["code"] == "staged_replacement_required"
    assert metadata_response.status_code == 200


def test_managed_cleanup_refuses_symlink(tmp_path: Path) -> None:
    store = ManagedCredentialStore(tmp_path / "managed")
    owner = uuid4()
    owner_dir = tmp_path / "managed" / str(owner)
    owner_dir.mkdir(parents=True)
    target = tmp_path / "outside.json"
    target.write_text("preserve")
    (owner_dir / "unsafe.json").symlink_to(target)

    with pytest.raises(CredentialImportError):
        store.remove_reference(owner, "unsafe")

    assert target.read_text() == "preserve"


def test_promotion_blocks_loss_of_previously_verified_capability(
    db_session: Session, tmp_path: Path
) -> None:
    actor, _, _, connector, _ = active_tenant(db_session, tmp_path)
    db_session.add(
        GoogleWorkspaceCapabilityEvidence(
            connector_config_id=connector.id,
            capability_key="directory.groups.read",
            config_revision=connector.connection_config_revision,
            status="verified",
        )
    )
    db_session.commit()
    replacement = service(
        db_session,
        tmp_path,
        {
            "id": "admin-id",
            "primaryEmail": "admin@example.invalid",
            "customerId": "C-rotation",
        },
    )
    candidate = replacement.create(
        actor,
        connector.id,
        SimpleNamespace(
            workflow="administrator_change",
            expected_active_revision=connector.connection_config_revision,
            admin_subject_email="replacement@example.invalid",
            selected_capability_ids=["directory.users.read", "directory.groups.read"],
        ),
    )
    replacement.client_builder = lambda *args, **kwargs: FakeClient(
        {
            "id": "replacement-id",
            "primaryEmail": "replacement@example.invalid",
            "customerId": "C-rotation",
        }
    )
    candidate = replacement.verify_identity(actor, connector.id, candidate.id, candidate.revision)

    with pytest.raises(ReplacementError) as error:
        replacement.promote(
            actor,
            connector.id,
            candidate.id,
            SimpleNamespace(
                revision=candidate.revision,
                expected_active_revision=connector.connection_config_revision,
                idempotency_key=uuid4(),
            ),
        )

    assert error.value.code == "capability_degradation_blocked"
    db_session.refresh(connector)
    assert connector.admin_subject_email == "admin@example.invalid"


def test_successful_promotion_replay_is_idempotent(db_session: Session, tmp_path: Path) -> None:
    actor, _, _, connector, _ = active_tenant(db_session, tmp_path)
    replacement = service(
        db_session,
        tmp_path,
        {
            "id": "admin-id",
            "primaryEmail": "admin@example.invalid",
            "customerId": "C-rotation",
        },
    )
    candidate = create_candidate(replacement, actor, connector)
    candidate = replacement.verify_identity(actor, connector.id, candidate.id, candidate.revision)
    key = uuid4()
    payload = SimpleNamespace(
        revision=candidate.revision,
        expected_active_revision=connector.connection_config_revision,
        idempotency_key=key,
    )
    first = replacement.promote(actor, connector.id, candidate.id, payload)
    first_revision = first.promoted_active_revision
    replay = replacement.promote(actor, connector.id, candidate.id, payload)

    assert replay.id == first.id
    assert replay.promoted_active_revision == first_revision
    db_session.refresh(connector)
    assert connector.connection_config_revision == first_revision


def test_promotion_commit_failure_preserves_active_credential_and_removes_staged_copy(
    db_session: Session, tmp_path: Path
) -> None:
    actor, _, organization, connector, old_credential = active_tenant(db_session, tmp_path)
    replacement = service(
        db_session,
        tmp_path,
        {
            "id": "admin-id",
            "primaryEmail": "admin@example.invalid",
            "customerId": "C-rotation",
        },
    )
    candidate = create_candidate(replacement, actor, connector)
    new_credential = service_account_key()
    new_credential["client_id"] = "987654321098765432109"
    candidate = replacement.import_managed(
        actor,
        connector.id,
        candidate.id,
        candidate.revision,
        json.dumps(new_credential).encode(),
    )
    candidate = replacement.verify_identity(actor, connector.id, candidate.id, candidate.revision)

    with patch.object(db_session, "commit", side_effect=RuntimeError("database unavailable")):
        with pytest.raises(RuntimeError, match="database unavailable"):
            replacement.promote(
                actor,
                connector.id,
                candidate.id,
                SimpleNamespace(
                    revision=candidate.revision,
                    expected_active_revision=connector.connection_config_revision,
                    idempotency_key=uuid4(),
                ),
            )

    db_session.refresh(connector)
    db_session.refresh(candidate)
    assert connector.credential_ref == "service-account"
    assert connector.service_account_client_id == old_credential["client_id"]
    assert candidate.status == "verified"
    assert (tmp_path / "managed" / str(organization.id) / "service-account.json").exists()
    assert not (
        tmp_path / "managed" / str(organization.id) / f"active-{candidate.id.hex}.json"
    ).exists()
    assert (tmp_path / "managed" / str(candidate.id) / "service-account.json").exists()


def test_post_commit_cleanup_failure_is_visible_and_retryable_after_restart(
    db_session: Session, tmp_path: Path
) -> None:
    actor, _, organization, connector, _ = active_tenant(db_session, tmp_path)
    replacement = service(
        db_session,
        tmp_path,
        {
            "id": "admin-id",
            "primaryEmail": "admin@example.invalid",
            "customerId": "C-rotation",
        },
    )
    candidate = create_candidate(replacement, actor, connector)
    new_credential = service_account_key()
    new_credential["client_id"] = "987654321098765432109"
    candidate = replacement.import_managed(
        actor,
        connector.id,
        candidate.id,
        candidate.revision,
        json.dumps(new_credential).encode(),
    )
    candidate = replacement.verify_identity(actor, connector.id, candidate.id, candidate.revision)

    with patch.object(
        replacement.store,
        "remove_reference",
        side_effect=CredentialImportError("storage_cleanup_failed", "cleanup failed"),
    ):
        promoted = replacement.promote(
            actor,
            connector.id,
            candidate.id,
            SimpleNamespace(
                revision=candidate.revision,
                expected_active_revision=connector.connection_config_revision,
                idempotency_key=uuid4(),
            ),
        )

    db_session.refresh(connector)
    assert promoted.status == "promoted"
    assert connector.credential_ref == f"active-{candidate.id.hex}"
    failed_jobs = list(
        db_session.scalars(
            select(WorkspaceCredentialCleanupJob).where(
                WorkspaceCredentialCleanupJob.candidate_id == candidate.id
            )
        ).all()
    )
    assert len(failed_jobs) == 2
    assert {job.status for job in failed_jobs} == {"failed"}
    assert {job.attempts for job in failed_jobs} == {1}
    assert (tmp_path / "managed" / str(organization.id) / "service-account.json").exists()
    assert (tmp_path / "managed" / str(candidate.id) / "service-account.json").exists()

    restarted = service(db_session, tmp_path, {})
    retried = restarted.retry_cleanup(actor, connector.id, candidate.id)

    assert len(retried) == 2
    assert {job.status for job in retried} == {"completed"}
    assert {job.attempts for job in retried} == {2}
    assert not (tmp_path / "managed" / str(organization.id) / "service-account.json").exists()
    assert not (tmp_path / "managed" / str(candidate.id)).exists()
    assert (
        tmp_path / "managed" / str(organization.id) / f"active-{candidate.id.hex}.json"
    ).exists()


def test_customer_user_cannot_create_or_read_replacement_candidate(
    client: TestClient,
    db_session: Session,
    tmp_path: Path,
) -> None:
    _, customer, _, connector, _ = active_tenant(db_session, tmp_path)
    password = "CustomerUserPassword123!"
    actor = User(
        email=f"customer-user-{uuid4().hex}@example.invalid",
        full_name="Customer user",
        hashed_password=hash_password(password),
        role="customer_user",
        is_active=True,
    )
    db_session.add(actor)
    db_session.flush()
    db_session.add(
        CustomerMembership(
            user_id=actor.id,
            customer_id=customer.id,
            role="customer_user",
            is_active=True,
        )
    )
    db_session.commit()
    token = client.post(
        "/api/v1/auth/login", json={"email": actor.email, "password": password}
    ).json()["access_token"]
    headers = {"Authorization": f"Bearer {token}"}

    response = client.post(
        f"/api/v1/workspace-tenants/{connector.id}/replacement-candidates",
        headers=headers,
        json={
            "workflow": "credential_rotation",
            "expected_active_revision": connector.connection_config_revision,
            "selected_capability_ids": ["directory.users.read"],
        },
    )

    assert response.status_code == 404
    assert response.json()["detail"]["code"] == "workspace_tenant_not_found"
    upload_response = client.put(
        f"/api/v1/connector-configs/{connector.id}/credentials",
        headers={**headers, "Content-Type": "application/json"},
        content=json.dumps(service_account_key()),
    )
    external_response = client.put(
        f"/api/v1/connector-configs/{connector.id}/credentials/external",
        headers=headers,
        json={"credential_ref": "replacement"},
    )
    assert upload_response.status_code == 403
    assert external_response.status_code == 403
