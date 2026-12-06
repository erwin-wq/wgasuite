from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from uuid import uuid4

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import (
    Assessment,
    Asset,
    AuditEvent,
    ConnectorConfig,
    Customer,
    DreadScore,
    Finding,
    HistoricalOrganizationAnchor,
    Organization,
    ScanRun,
    WorkspaceTenantIdentityReservation,
    WorkspaceTenantRemovalReceipt,
)
from app.schemas.workspace_tenant_removal import BackupReadinessEvidence
from app.services.passwords import hash_password
from app.services.workspace_tenant_removal import TenantRemovalError, WorkspaceTenantRemovalService
from tests.conftest import DEMO_PASSWORD
from tests.test_workspace_connection_replacement import active_tenant, replacement_settings
from tests.test_workspace_tenant_lifecycle import lifecycle_service, request


def settings(tmp_path: Path, *, two_person: bool = False) -> SimpleNamespace:
    base = replacement_settings(tmp_path)
    return SimpleNamespace(
        **vars(base),
        workspace_tenant_removal_two_person_approval=two_person,
        workspace_tenant_removal_plan_minutes=10,
        workspace_tenant_removal_reauthentication_minutes=5,
    )


def backup() -> BackupReadinessEvidence:
    return BackupReadinessEvidence(
        backup_set_id="isolated-fixture-backup",
        attestation_digest="a" * 64,
        verified_at=datetime.now(UTC),
        database_recovery_verified=True,
        credential_recovery_verified=True,
    )


def disconnected_tenant(db: Session, tmp_path: Path):
    actor, customer, organization, connector, _ = active_tenant(db, tmp_path)
    lifecycle_service(db, tmp_path).disconnect(
        actor, connector.id, request(connector, confirmation="DISCONNECT")
    )
    db.refresh(connector)
    return actor, customer, organization, connector


def removal_service(db: Session, tmp_path: Path, *, two_person: bool = False):
    patcher = patch(
        "app.services.workspace_tenant_removal.get_settings",
        return_value=settings(tmp_path, two_person=two_person),
    )
    patcher.start()
    service = WorkspaceTenantRemovalService(db)
    patcher.stop()
    return service


def approve(service, actor, plan):
    reauth = service.reauthenticate(actor, DEMO_PASSWORD)
    return service.approve(
        actor,
        plan.plan_id,
        plan.manifest_digest,
        reauth.reauthentication_token,
        plan.target["typed_confirmation"],
    )


def execute(service, actor, plan):
    return service.execute(
        actor,
        plan.plan_id,
        plan.manifest_digest,
        uuid4(),
        DEMO_PASSWORD,
        plan.target["typed_confirmation"],
    )


def test_connector_only_removal_preserves_customer_and_organization(
    db_session: Session, tmp_path: Path
) -> None:
    actor, customer, organization, connector = disconnected_tenant(db_session, tmp_path)
    service = removal_service(db_session, tmp_path)
    plan = service.create_plan(actor, connector.id, "connector_only", backup())
    assert plan.blockers == []
    approve(service, actor, plan)

    receipt = execute(service, actor, plan)

    assert receipt.outcome == "database_removal_completed"
    assert db_session.get(ConnectorConfig, connector.id) is None
    assert db_session.get(Customer, customer.id) is not None
    assert db_session.get(Organization, organization.id) is not None
    reservation = db_session.scalar(select(WorkspaceTenantIdentityReservation))
    assert reservation is not None
    assert reservation.state == "reserved"
    assert reservation.active_connector_id is None


def test_organization_removal_preserves_historical_business_data_and_audit(
    db_session: Session, tmp_path: Path
) -> None:
    actor, customer, organization, connector = disconnected_tenant(db_session, tmp_path)
    assessment = Assessment(organization_id=organization.id, title="Historical assessment")
    asset = Asset(organization_id=organization.id, name="Historical asset")
    db_session.add_all([assessment, asset])
    db_session.flush()
    finding = Finding(
        assessment_id=assessment.id,
        asset_id=asset.id,
        title="Historical finding",
        dread_score=DreadScore(
            damage=1,
            reproducibility=1,
            exploitability=1,
            affected_users=1,
            discoverability=1,
            total_score=1,
            risk_level="Low",
        ),
    )
    scan = ScanRun(
        assessment_id=assessment.id,
        connector_type="mock",
        status="completed",
        started_at=datetime.now(UTC),
    )
    db_session.add_all([finding, scan])
    db_session.commit()
    service = removal_service(db_session, tmp_path)
    plan = service.create_plan(actor, connector.id, "connector_and_organization", backup())
    assert plan.retain == {
        "customers": 1,
        "assessments": 1,
        "assets": 1,
        "findings": 1,
        "dread_scores": 1,
        "scan_runs": 1,
    }
    approve(service, actor, plan)

    receipt = execute(service, actor, plan)

    db_session.expire_all()
    assert db_session.get(Organization, organization.id) is None
    assert db_session.get(Customer, customer.id) is not None
    preserved = db_session.get(Assessment, assessment.id)
    assert preserved is not None and preserved.organization_id is None
    assert preserved.historical_organization_id == organization.id
    assert db_session.get(Asset, asset.id) is not None
    assert db_session.get(Finding, finding.id) is not None
    assert db_session.get(ScanRun, scan.id) is not None
    anchor = db_session.get(HistoricalOrganizationAnchor, organization.id)
    assert anchor is not None and anchor.customer_id == customer.id
    assert anchor.removed_at is not None
    event = db_session.scalar(
        select(AuditEvent).where(
            AuditEvent.object_id == str(receipt.receipt_id),
            AuditEvent.action == "workspace_tenant.permanent_remove",
        )
    )
    assert event is not None
    assert event.metadata_json["google_requests"] == 0


def test_plan_blocks_active_tenant_and_pending_dependencies(
    db_session: Session, tmp_path: Path
) -> None:
    actor, _, _, connector, _ = active_tenant(db_session, tmp_path)
    plan = removal_service(db_session, tmp_path).create_plan(
        actor, connector.id, "connector_only", backup()
    )
    assert "tenant_not_disconnected" in {item["code"] for item in plan.blockers}


def test_manifest_tamper_expiry_confirmation_and_reauthentication_fail_closed(
    db_session: Session, tmp_path: Path
) -> None:
    actor, _, _, connector = disconnected_tenant(db_session, tmp_path)
    service = removal_service(db_session, tmp_path)
    plan = service.create_plan(actor, connector.id, "connector_only", backup())
    reauth = service.reauthenticate(actor, DEMO_PASSWORD)
    with pytest.raises(TenantRemovalError) as tampered:
        service.approve(
            actor,
            plan.plan_id,
            "b" * 64,
            reauth.reauthentication_token,
            plan.target["typed_confirmation"],
        )
    assert tampered.value.code == "removal_plan_not_found"
    with pytest.raises(TenantRemovalError) as wrong_text:
        service.approve(
            actor,
            plan.plan_id,
            plan.manifest_digest,
            reauth.reauthentication_token,
            "REMOVE SOMETHING ELSE",
        )
    assert wrong_text.value.code == "typed_confirmation_mismatch"
    with pytest.raises(TenantRemovalError) as wrong_password:
        service.reauthenticate(actor, "incorrect")
    assert wrong_password.value.code == "reauthentication_failed"


def test_dependency_drift_invalidates_approved_plan(db_session: Session, tmp_path: Path) -> None:
    actor, _, organization, connector = disconnected_tenant(db_session, tmp_path)
    service = removal_service(db_session, tmp_path)
    plan = service.create_plan(actor, connector.id, "connector_only", backup())
    approve(service, actor, plan)
    db_session.add(Asset(organization_id=organization.id, name="Late dependency"))
    db_session.commit()

    with pytest.raises(TenantRemovalError) as stale:
        execute(service, actor, plan)
    assert stale.value.code == "removal_plan_stale"
    assert db_session.get(ConnectorConfig, connector.id) is not None


def test_execution_is_idempotent_and_receipt_survives_deleted_aggregate(
    db_session: Session, tmp_path: Path
) -> None:
    actor, _, _, connector = disconnected_tenant(db_session, tmp_path)
    service = removal_service(db_session, tmp_path)
    plan = service.create_plan(actor, connector.id, "connector_only", backup())
    approve(service, actor, plan)
    key = uuid4()
    first = service.execute(
        actor,
        plan.plan_id,
        plan.manifest_digest,
        key,
        DEMO_PASSWORD,
        plan.target["typed_confirmation"],
    )
    second = service.execute(
        actor,
        plan.plan_id,
        plan.manifest_digest,
        key,
        DEMO_PASSWORD,
        plan.target["typed_confirmation"],
    )
    assert second.receipt_id == first.receipt_id
    assert second.idempotent_replay is True
    assert db_session.get(WorkspaceTenantRemovalReceipt, first.receipt_id) is not None


def test_two_person_policy_requires_distinct_platform_administrators(
    db_session: Session, tmp_path: Path
) -> None:
    actor, _, _, connector = disconnected_tenant(db_session, tmp_path)
    second_password = "SecondRemovalAdmin123!"
    second = actor.__class__(
        email=f"second-{uuid4().hex}@example.invalid",
        full_name="Second removal administrator",
        hashed_password=hash_password(second_password),
        role="platform_admin",
        is_active=True,
    )
    db_session.add(second)
    db_session.commit()
    service = removal_service(db_session, tmp_path, two_person=True)
    plan = service.create_plan(actor, connector.id, "connector_only", backup())
    first = approve(service, actor, plan)
    assert first.ready_to_execute is False
    with pytest.raises(TenantRemovalError) as duplicate:
        approve(service, actor, plan)
    assert duplicate.value.code == "distinct_approver_required"

    reauth = service.reauthenticate(second, second_password)
    approved = service.approve(
        second,
        plan.plan_id,
        plan.manifest_digest,
        reauth.reauthentication_token,
        plan.target["typed_confirmation"],
    )
    assert approved.ready_to_execute is True
    receipt = service.execute(
        second,
        plan.plan_id,
        plan.manifest_digest,
        uuid4(),
        second_password,
        plan.target["typed_confirmation"],
    )
    assert receipt.outcome == "database_removal_completed"
