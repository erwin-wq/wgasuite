from __future__ import annotations

import os
import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from uuid import UUID, uuid4

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.db.base import Base
from app.models import ConnectorConfig, Customer, Organization, User
from app.schemas.workspace_tenant_removal import BackupReadinessEvidence
from app.services.passwords import hash_password
from app.services.workspace_tenant_removal import WorkspaceTenantRemovalService

POSTGRES_TEST_URL = os.getenv("WGASUITE_TEST_POSTGRES_URL")
PASSWORD = "PostgresRemovalTest123!"


@pytest.mark.skipif(
    not POSTGRES_TEST_URL,
    reason="Set WGASUITE_TEST_POSTGRES_URL to a disposable PostgreSQL database.",
)
def test_postgres_serializes_and_idempotently_replays_permanent_removal() -> None:
    assert POSTGRES_TEST_URL is not None
    engine = create_engine(POSTGRES_TEST_URL, pool_pre_ping=True)
    session_local = sessionmaker(bind=engine, expire_on_commit=False)
    Base.metadata.create_all(engine)
    try:
        with session_local() as db:
            actor = User(
                email=f"removal-{uuid4().hex}@example.invalid",
                full_name="Removal concurrency administrator",
                hashed_password=hash_password(PASSWORD),
                role="platform_admin",
                is_active=True,
            )
            customer = Customer(name=f"Removal {uuid4()}", slug=f"removal-{uuid4().hex}")
            db.add_all([actor, customer])
            db.flush()
            organization = Organization(
                name=f"Removal organization {uuid4()}", customer_id=customer.id
            )
            db.add(organization)
            db.flush()
            connector = ConnectorConfig(
                organization_id=organization.id,
                status="not_configured",
                lifecycle_state="disconnected",
                connection_health="stale",
                identity_verification_status="verified",
                google_customer_id=f"C-removal-{uuid4().hex}",
                admin_subject_email="admin@example.invalid",
                credential_provider="managed_file",
                credential_ref=None,
            )
            db.add(connector)
            db.commit()
            actor_id: UUID = actor.id
            connector_id: UUID = connector.id
            service = WorkspaceTenantRemovalService(db)
            plan = service.create_plan(
                actor,
                connector.id,
                "connector_and_organization",
                BackupReadinessEvidence(
                    backup_set_id="postgres-isolated-recovery",
                    attestation_digest="a" * 64,
                    verified_at=datetime.now(UTC),
                    database_recovery_verified=True,
                    credential_recovery_verified=True,
                ),
            )
            reauth = service.reauthenticate(actor, PASSWORD)
            service.approve(
                actor,
                plan.plan_id,
                plan.manifest_digest,
                reauth.reauthentication_token,
                plan.target["typed_confirmation"],
            )

        barrier = threading.Barrier(2)
        idempotency_key = uuid4()

        def remove() -> tuple[UUID, bool]:
            with session_local() as db:
                actor = db.get(User, actor_id)
                assert actor is not None
                barrier.wait(timeout=10)
                result = WorkspaceTenantRemovalService(db).execute(
                    actor,
                    plan.plan_id,
                    plan.manifest_digest,
                    idempotency_key,
                    PASSWORD,
                    plan.target["typed_confirmation"],
                )
                return result.receipt_id, result.idempotent_replay

        with ThreadPoolExecutor(max_workers=2) as executor:
            results = list(executor.map(lambda _: remove(), range(2)))

        assert results[0][0] == results[1][0]
        assert sorted(replayed for _, replayed in results) == [False, True]
        with session_local() as db:
            assert db.get(ConnectorConfig, connector_id) is None
            assert db.get(Organization, organization.id) is None
            assert db.get(Customer, customer.id) is not None
    finally:
        Base.metadata.drop_all(engine)
        engine.dispose()
