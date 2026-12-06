from __future__ import annotations

import json
from types import SimpleNamespace
from unittest.mock import patch
from uuid import uuid4

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import (
    ConnectorConfig,
    Customer,
    Organization,
    User,
    WorkspaceTenantIdentityReservation,
    WorkspaceTenantRemovalReceipt,
)
from app.schemas.workspace_onboarding import (
    WorkspaceOnboardingDraftCreate,
    WorkspaceOnboardingDraftUpdate,
)
from app.services.workspace_connection_replacement import (
    ReplacementError,
    WorkspaceConnectionReplacementService,
)
from app.services.workspace_onboarding import OnboardingError, WorkspaceOnboardingService
from app.services.workspace_tenant_lifecycle import LifecycleError
from tests.test_google_workspace_credential_import import service_account_key
from tests.test_workspace_connection_replacement import FakeClient, replacement_settings
from tests.test_workspace_tenant_lifecycle import lifecycle_service, request
from tests.test_workspace_tenant_removal import approve, backup, execute, removal_service

GOOGLE_CUSTOMER_ID = "C-integrated-lifecycle"


def onboarding_service(db: Session, tmp_path, admin: str) -> WorkspaceOnboardingService:
    response = {
        "id": "fictional-admin-id",
        "primaryEmail": admin,
        "customerId": GOOGLE_CUSTOMER_ID,
    }
    settings = replacement_settings(tmp_path)
    settings.google_workspace_onboarding_draft_expires_hours = None
    with patch(
        "app.services.workspace_onboarding.get_settings",
        return_value=settings,
    ):
        return WorkspaceOnboardingService(
            db, client_builder=lambda *args, **kwargs: FakeClient(response)
        )


def activate(
    db: Session,
    tmp_path,
    actor,
    customer: Customer,
    organization: Organization | None,
    *,
    organization_name: str | None = None,
) -> ConnectorConfig:
    admin = "lifecycle-admin@example.invalid"
    service = onboarding_service(db, tmp_path, admin)
    draft = service.create(
        actor,
        WorkspaceOnboardingDraftCreate(
            customer_id=customer.id,
            organization_id=organization.id if organization else None,
            organization_name=organization_name,
            setup_path="guided",
        ),
    )
    draft = service.update(
        actor,
        draft.id,
        WorkspaceOnboardingDraftUpdate(
            revision=draft.revision,
            display_name="Fictional lifecycle tenant",
            primary_domain="example.invalid",
            admin_subject_email=admin,
            dwd_acknowledged=True,
        ),
    )
    draft = service.import_managed(
        actor,
        draft.id,
        draft.revision,
        json.dumps(service_account_key()).encode(),
    )
    draft = service.verify(actor, draft.id, draft.revision)
    reservation = db.scalar(
        select(WorkspaceTenantIdentityReservation).where(
            WorkspaceTenantIdentityReservation.google_customer_id == GOOGLE_CUSTOMER_ID
        )
    )
    kwargs = {}
    if reservation is not None and reservation.state == "reserved":
        kwargs = {
            "identity_reservation_revision": reservation.reservation_revision,
            "reregistration_confirmation": f"REREGISTER {GOOGLE_CUSTOMER_ID}",
        }
    _, connector = service.activate(actor, draft.id, draft.revision, **kwargs)
    return connector


def replacement_service(db: Session, tmp_path, admin: str, customer_id: str):
    response = {
        "id": "fictional-admin-id",
        "primaryEmail": admin,
        "customerId": customer_id,
    }
    with patch(
        "app.services.workspace_connection_replacement.get_settings",
        return_value=replacement_settings(tmp_path),
    ):
        return WorkspaceConnectionReplacementService(
            db, client_builder=lambda *args, **kwargs: FakeClient(response)
        )


def test_complete_isolated_tenant_lifecycle_journey(db_session: Session, tmp_path) -> None:
    platform_admin = db_session.scalar(select(User).where(User.email == "admin@example.local"))
    assert platform_admin is not None
    customer = Customer(name="Integrated lifecycle customer", slug=f"integrated-{uuid4().hex}")
    organization = Organization(name="Integrated lifecycle organization", customer=customer)
    db_session.add_all([customer, organization])
    db_session.commit()

    connector = activate(db_session, tmp_path, platform_admin, customer, organization)
    assert connector.lifecycle_state == "active"
    assert connector.google_customer_id == GOOGLE_CUSTOMER_ID

    failed = replacement_service(
        db_session, tmp_path, "lifecycle-admin@example.invalid", "C-wrong-customer"
    )
    failed_candidate = failed.create(
        platform_admin,
        connector.id,
        SimpleNamespace(
            workflow="credential_rotation",
            expected_active_revision=connector.connection_config_revision,
            admin_subject_email=None,
            selected_capability_ids=["directory.users.read"],
        ),
    )
    failed_candidate = failed.import_managed(
        platform_admin,
        connector.id,
        failed_candidate.id,
        failed_candidate.revision,
        json.dumps(service_account_key()).encode(),
    )
    with pytest.raises(ReplacementError, match="different Google Workspace customer"):
        failed.verify_identity(
            platform_admin, connector.id, failed_candidate.id, failed_candidate.revision
        )
    failed.cancel(
        platform_admin, connector.id, failed_candidate.id, failed_candidate.revision
    )
    db_session.refresh(connector)
    original_revision = connector.connection_config_revision

    new_admin = "replacement-admin@example.invalid"
    replacement = replacement_service(db_session, tmp_path, new_admin, GOOGLE_CUSTOMER_ID)
    candidate = replacement.create(
        platform_admin,
        connector.id,
        SimpleNamespace(
            workflow="administrator_change",
            expected_active_revision=original_revision,
            admin_subject_email=new_admin,
            selected_capability_ids=["directory.users.read"],
        ),
    )
    rotated_key = service_account_key()
    rotated_key["client_id"] = "987654321098765432109"
    candidate = replacement.import_managed(
        platform_admin,
        connector.id,
        candidate.id,
        candidate.revision,
        json.dumps(rotated_key).encode(),
    )
    candidate = replacement.verify_identity(
        platform_admin, connector.id, candidate.id, candidate.revision
    )
    replacement.promote(
        platform_admin,
        connector.id,
        candidate.id,
        SimpleNamespace(
            revision=candidate.revision,
            expected_active_revision=original_revision,
            idempotency_key=uuid4(),
        ),
    )
    db_session.refresh(connector)
    assert connector.admin_subject_email == new_admin
    assert connector.service_account_client_id == rotated_key["client_id"]

    lifecycle = lifecycle_service(
        db_session,
        tmp_path,
        {"primaryEmail": new_admin, "customerId": GOOGLE_CUSTOMER_ID},
    )
    lifecycle.disable(platform_admin, connector.id, request(connector))
    db_session.refresh(connector)
    lifecycle.resume(platform_admin, connector.id, request(connector))
    db_session.refresh(connector)
    lifecycle.disconnect(
        platform_admin, connector.id, request(connector, confirmation="DISCONNECT")
    )
    db_session.refresh(connector)
    assert connector.lifecycle_state == "disconnected"

    reconnect = replacement_service(db_session, tmp_path, new_admin, GOOGLE_CUSTOMER_ID)
    reconnect_candidate = reconnect.create(
        platform_admin,
        connector.id,
        SimpleNamespace(
            workflow="reconnect",
            expected_active_revision=connector.connection_config_revision,
            admin_subject_email=new_admin,
            selected_capability_ids=["directory.users.read"],
        ),
    )
    reconnect_candidate = reconnect.import_managed(
        platform_admin,
        connector.id,
        reconnect_candidate.id,
        reconnect_candidate.revision,
        json.dumps(service_account_key()).encode(),
    )
    reconnect_candidate = reconnect.verify_identity(
        platform_admin,
        connector.id,
        reconnect_candidate.id,
        reconnect_candidate.revision,
    )
    reconnect.promote(
        platform_admin,
        connector.id,
        reconnect_candidate.id,
        SimpleNamespace(
            revision=reconnect_candidate.revision,
            expected_active_revision=connector.connection_config_revision,
            idempotency_key=uuid4(),
        ),
    )
    db_session.refresh(connector)
    assert connector.lifecycle_state == "active"

    lifecycle_service(db_session, tmp_path).disconnect(
        platform_admin, connector.id, request(connector, confirmation="DISCONNECT")
    )
    db_session.refresh(connector)
    removal = removal_service(db_session, tmp_path)
    plan = removal.create_plan(platform_admin, connector.id, "connector_only", backup())
    approve(removal, platform_admin, plan)
    connector_receipt = execute(removal, platform_admin, plan)
    assert connector_receipt.outcome == "database_removal_completed"
    assert db_session.get(Organization, organization.id) is not None

    connector = activate(db_session, tmp_path, platform_admin, customer, organization)
    lifecycle_service(db_session, tmp_path).disconnect(
        platform_admin, connector.id, request(connector, confirmation="DISCONNECT")
    )
    db_session.refresh(connector)
    removal = removal_service(db_session, tmp_path)
    plan = removal.create_plan(
        platform_admin, connector.id, "connector_and_organization", backup()
    )
    approve(removal, platform_admin, plan)
    organization_receipt = execute(removal, platform_admin, plan)
    db_session.expire_all()
    assert db_session.get(Organization, organization.id) is None
    assert db_session.get(Customer, customer.id) is not None
    assert db_session.get(WorkspaceTenantRemovalReceipt, connector_receipt.receipt_id) is not None
    assert (
        db_session.get(WorkspaceTenantRemovalReceipt, organization_receipt.receipt_id) is not None
    )

    final_connector = activate(
        db_session,
        tmp_path,
        platform_admin,
        customer,
        None,
        organization_name="Integrated lifecycle re-registration",
    )
    reservation = db_session.scalar(
        select(WorkspaceTenantIdentityReservation).where(
            WorkspaceTenantIdentityReservation.google_customer_id == GOOGLE_CUSTOMER_ID
        )
    )
    assert final_connector.lifecycle_state == "active"
    assert reservation is not None
    assert reservation.state == "claimed"
    assert reservation.active_connector_id == final_connector.id


def test_recovery_lockdown_blocks_direct_lifecycle_client_paths(
    db_session: Session, tmp_path
) -> None:
    platform_admin = db_session.scalar(select(User).where(User.email == "admin@example.local"))
    assert platform_admin is not None
    customer = Customer(name="Recovery fixture", slug=f"recovery-{uuid4().hex}")
    organization = Organization(name="Recovery fixture organization", customer=customer)
    db_session.add_all([customer, organization])
    db_session.commit()
    connector = activate(db_session, tmp_path, platform_admin, customer, organization)

    replacement = replacement_service(
        db_session, tmp_path, "lifecycle-admin@example.invalid", GOOGLE_CUSTOMER_ID
    )
    candidate = replacement.create(
        platform_admin,
        connector.id,
        SimpleNamespace(
            workflow="credential_rotation",
            expected_active_revision=connector.connection_config_revision,
            admin_subject_email=None,
            selected_capability_ids=["directory.users.read"],
        ),
    )
    replacement.settings.google_workspace_recovery_lockdown = True
    with pytest.raises(ReplacementError) as replacement_error:
        replacement.verify_identity(
            platform_admin, connector.id, candidate.id, candidate.revision
        )
    assert replacement_error.value.code == "recovery_lockdown"
    replacement.cancel(platform_admin, connector.id, candidate.id, candidate.revision)

    lifecycle = lifecycle_service(db_session, tmp_path)
    lifecycle.disable(platform_admin, connector.id, request(connector))
    db_session.refresh(connector)
    lifecycle.settings.google_workspace_recovery_lockdown = True
    with pytest.raises(LifecycleError) as lifecycle_error:
        lifecycle.resume(platform_admin, connector.id, request(connector))
    assert lifecycle_error.value.code == "recovery_lockdown"
    db_session.refresh(connector)
    assert connector.lifecycle_state == "disabled"

    other_customer = Customer(name="Recovery draft", slug=f"recovery-draft-{uuid4().hex}")
    other_organization = Organization(name="Recovery draft organization", customer=other_customer)
    db_session.add_all([other_customer, other_organization])
    db_session.commit()
    onboarding = onboarding_service(
        db_session, tmp_path, "second-lifecycle-admin@example.invalid"
    )
    draft = onboarding.create(
        platform_admin,
        WorkspaceOnboardingDraftCreate(
            customer_id=other_customer.id,
            organization_id=other_organization.id,
        ),
    )
    draft = onboarding.update(
        platform_admin,
        draft.id,
        WorkspaceOnboardingDraftUpdate(
            revision=draft.revision,
            admin_subject_email="second-lifecycle-admin@example.invalid",
            dwd_acknowledged=True,
        ),
    )
    draft = onboarding.import_managed(
        platform_admin,
        draft.id,
        draft.revision,
        json.dumps(service_account_key()).encode(),
    )
    onboarding.settings.google_workspace_recovery_lockdown = True
    with pytest.raises(OnboardingError) as onboarding_error:
        onboarding.verify(platform_admin, draft.id, draft.revision)
    assert onboarding_error.value.code == "recovery_lockdown"
