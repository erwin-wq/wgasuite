from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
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
    CustomerMembership,
    GoogleWorkspaceUserStatusConfirmation,
    User,
    WorkspaceCredentialCleanupJob,
    WorkspaceTenantLifecycleOperation,
)
from app.services.passwords import hash_password
from app.services.workspace_connection_replacement import WorkspaceConnectionReplacementService
from app.services.workspace_tenant_lifecycle import (
    LifecycleError,
    WorkspaceTenantLifecycleService,
)
from tests.test_google_workspace_credential_import import service_account_key
from tests.test_workspace_connection_replacement import active_tenant, replacement_settings
from tests.test_workspace_tenants import login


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

    def get(self, **_: object) -> FakeRequest:
        return FakeRequest(self.response)


class FakeClient:
    def __init__(self, response: dict[str, object]) -> None:
        self.response = response
        self.closed = False

    def users(self) -> FakeUsers:
        return FakeUsers(self.response)

    def close(self) -> None:
        self.closed = True


def lifecycle_service(
    db: Session, tmp_path: Path, response: dict[str, object] | None = None
) -> WorkspaceTenantLifecycleService:
    with patch(
        "app.services.workspace_tenant_lifecycle.get_settings",
        return_value=replacement_settings(tmp_path),
    ):
        return WorkspaceTenantLifecycleService(
            db,
            client_builder=lambda *args, **kwargs: FakeClient(response or {}),
        )


def request(connector: ConnectorConfig, **values: object) -> SimpleNamespace:
    return SimpleNamespace(
        expected_config_revision=connector.connection_config_revision,
        expected_lifecycle_revision=connector.lifecycle_revision,
        idempotency_key=values.get("idempotency_key", uuid4()),
        reason=values.get("reason", "Lifecycle acceptance fixture"),
        confirmation=values.get("confirmation"),
    )


def test_disable_is_revision_checked_idempotent_and_preserves_binding(
    db_session: Session, tmp_path: Path
) -> None:
    actor, _, organization, connector, _ = active_tenant(db_session, tmp_path)
    service = lifecycle_service(db_session, tmp_path)
    payload = request(connector)

    result = service.disable(actor, connector.id, payload)
    replay = service.disable(actor, connector.id, payload)

    db_session.refresh(connector)
    assert result.lifecycle_state == "disabled"
    assert replay.idempotent_replay is True
    assert connector.lifecycle_revision == 2
    assert connector.connection_config_revision == 1
    assert connector.credential_ref == "service-account"
    assert (tmp_path / "managed" / str(organization.id) / "service-account.json").exists()
    assert db_session.scalar(select(WorkspaceTenantLifecycleOperation)) is not None


def test_disable_invalidates_pending_confirmation_without_google_request(
    db_session: Session, tmp_path: Path
) -> None:
    actor, customer, organization, connector, _ = active_tenant(db_session, tmp_path)
    confirmation = GoogleWorkspaceUserStatusConfirmation(
        organization_id=organization.id,
        customer_id=customer.id,
        connector_config_id=connector.id,
        google_customer_id=connector.google_customer_id,
        actor_user_id=actor.id,
        operation="suspend",
        target_google_id="synthetic-user",
        target_primary_email="fixture@example.invalid",
        expected_suspended=False,
        requested_suspended=True,
        token_digest="a" * 64,
        expires_at=connector.created_at,
    )
    db_session.add(confirmation)
    db_session.commit()

    lifecycle_service(db_session, tmp_path).disable(actor, connector.id, request(connector))

    db_session.refresh(confirmation)
    assert confirmation.status == "invalidated"
    assert confirmation.consumed_at is not None


def test_resume_requires_one_matching_read_and_preserves_disabled_on_failure(
    db_session: Session, tmp_path: Path
) -> None:
    actor, _, _, connector, _ = active_tenant(db_session, tmp_path)
    initial = lifecycle_service(db_session, tmp_path)
    initial.disable(actor, connector.id, request(connector))
    db_session.refresh(connector)

    failed = lifecycle_service(
        db_session,
        tmp_path,
        {"primaryEmail": "admin@example.invalid", "customerId": "C-other"},
    )
    with pytest.raises(LifecycleError) as mismatch:
        failed.resume(actor, connector.id, request(connector))
    assert mismatch.value.code == "google_tenant_mismatch"
    db_session.refresh(connector)
    assert connector.lifecycle_state == "disabled"

    success = lifecycle_service(
        db_session,
        tmp_path,
        {"primaryEmail": "admin@example.invalid", "customerId": "C-rotation"},
    )
    result = success.resume(actor, connector.id, request(connector))
    db_session.refresh(connector)
    assert result.google_requests == 1
    assert connector.lifecycle_state == "active"
    assert connector.connection_health == "healthy"


def test_pending_resume_blocks_duplicate_verification_and_stale_record_recovers(
    db_session: Session, tmp_path: Path
) -> None:
    actor, customer, organization, connector, _ = active_tenant(db_session, tmp_path)
    lifecycle_service(db_session, tmp_path).disable(actor, connector.id, request(connector))
    db_session.refresh(connector)
    pending = WorkspaceTenantLifecycleOperation(
        connector_config_id=connector.id,
        customer_id=customer.id,
        organization_id=organization.id,
        actor_user_id=actor.id,
        operation="resume",
        from_state="disabled",
        to_state="active",
        expected_config_revision=connector.connection_config_revision,
        idempotency_key=uuid4(),
    )
    db_session.add(pending)
    db_session.commit()

    with pytest.raises(LifecycleError) as in_progress:
        lifecycle_service(db_session, tmp_path).resume(actor, connector.id, request(connector))
    assert in_progress.value.code == "tenant_lifecycle_operation_in_progress"

    pending.created_at = datetime.now(UTC) - timedelta(minutes=3)
    db_session.add(pending)
    db_session.commit()
    result = lifecycle_service(
        db_session,
        tmp_path,
        {"primaryEmail": "admin@example.invalid", "customerId": "C-rotation"},
    ).resume(actor, connector.id, request(connector))

    db_session.refresh(pending)
    assert pending.status == "failed"
    assert pending.failure_code == "lifecycle_operation_abandoned"
    assert result.lifecycle_state == "active"


def test_disconnect_clears_binding_and_cleans_only_managed_file_after_commit(
    db_session: Session, tmp_path: Path
) -> None:
    actor, _, organization, connector, _ = active_tenant(db_session, tmp_path)
    service = lifecycle_service(db_session, tmp_path)

    result = service.disconnect(actor, connector.id, request(connector, confirmation="DISCONNECT"))

    db_session.refresh(connector)
    assert connector.lifecycle_state == "disconnected"
    assert connector.google_customer_id == "C-rotation"
    assert connector.credential_ref is None
    assert connector.service_account_email is None
    assert connector.admin_subject_email == "admin@example.invalid"
    assert result.cleanup_status == "completed"
    assert not (tmp_path / "managed" / str(organization.id) / "service-account.json").exists()
    cleanup = db_session.scalar(select(WorkspaceCredentialCleanupJob))
    assert cleanup is not None
    assert cleanup.candidate_id is None
    assert cleanup.lifecycle_operation_id == result.operation_id
    event = db_session.scalar(
        select(AuditEvent).where(AuditEvent.action == "workspace_tenant.disconnect")
    )
    assert event is not None
    assert "credential_ref" not in str(event.metadata_json)


def test_disconnect_external_forgets_reference_without_deleting_file(
    db_session: Session, tmp_path: Path
) -> None:
    actor, _, organization, connector, credential = active_tenant(db_session, tmp_path)
    external = tmp_path / "external" / str(organization.id)
    external.mkdir(parents=True)
    path = external / "operator.json"
    path.write_text(json.dumps(credential))
    connector.credential_provider = "file"
    connector.credential_ref = "operator.json"
    db_session.commit()

    result = lifecycle_service(db_session, tmp_path).disconnect(
        actor, connector.id, request(connector, confirmation="DISCONNECT")
    )

    assert result.cleanup_status == "not_required"
    assert path.exists()
    assert db_session.scalar(select(WorkspaceCredentialCleanupJob)) is None


def test_reconnect_uses_isolated_candidate_and_restores_active_state(
    db_session: Session, tmp_path: Path
) -> None:
    actor, _, organization, connector, _ = active_tenant(db_session, tmp_path)
    lifecycle_service(db_session, tmp_path).disconnect(
        actor, connector.id, request(connector, confirmation="DISCONNECT")
    )
    db_session.refresh(connector)
    response = {
        "id": "admin-id",
        "primaryEmail": "admin@example.invalid",
        "customerId": "C-rotation",
    }
    with patch(
        "app.services.workspace_connection_replacement.get_settings",
        return_value=replacement_settings(tmp_path),
    ):
        replacement = WorkspaceConnectionReplacementService(
            db_session, client_builder=lambda *args, **kwargs: FakeClient(response)
        )
    candidate = replacement.create(
        actor,
        connector.id,
        SimpleNamespace(
            workflow="reconnect",
            expected_active_revision=connector.connection_config_revision,
            admin_subject_email="admin@example.invalid",
            selected_capability_ids=["directory.users.read"],
        ),
    )
    assert replacement.read(candidate).credentials_configured is False
    candidate = replacement.import_managed(
        actor,
        connector.id,
        candidate.id,
        candidate.revision,
        json.dumps(service_account_key()).encode(),
    )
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
    assert connector.lifecycle_state == "active"
    assert connector.credential_ref == f"active-{candidate.id.hex}"
    assert (
        tmp_path / "managed" / str(organization.id) / f"active-{candidate.id.hex}.json"
    ).exists()
    operation = db_session.scalar(
        select(WorkspaceTenantLifecycleOperation).where(
            WorkspaceTenantLifecycleOperation.operation == "reconnect"
        )
    )
    assert operation is not None
    assert operation.status == "completed"


def test_customer_user_cannot_manage_lifecycle(
    client: TestClient, db_session: Session, tmp_path: Path
) -> None:
    _, customer, _, connector, _ = active_tenant(db_session, tmp_path)
    password = "LifecycleUserPassword123!"
    user = User(
        email=f"lifecycle-{uuid4().hex}@example.invalid",
        full_name="Lifecycle ordinary user",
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

    response = client.post(
        f"/api/v1/workspace-tenants/{connector.id}/disable",
        headers=headers,
        json={
            "expected_config_revision": connector.connection_config_revision,
            "expected_lifecycle_revision": connector.lifecycle_revision,
            "idempotency_key": str(uuid4()),
        },
    )

    assert response.status_code == 404
    db_session.refresh(connector)
    assert connector.lifecycle_state == "active"
